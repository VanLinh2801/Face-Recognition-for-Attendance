import cv2
import uuid
import base64
import asyncio
import hashlib
import time
from datetime import datetime, timezone
from typing import Optional
import numpy as np
from app.clients.storage_client import storage_client
from app.clients.redis.stream_client import redis_stream_client
from app.processors.motion import MotionProcessor
from app.processors.face_detector import SCRFDFaceDetector
from app.processors.face_tracker import FaceTracker
from app.processors.face_cropper import FaceCropper
from app.processors.face_quality_filter import FaceQualityFilter
from app.core.config import settings
from app.utils.logger import logger
from app.utils.metrics_collector import metrics_collector

class PipelineService:
    def __init__(self):
        self.motion_processor = MotionProcessor()
        self.face_detector = SCRFDFaceDetector()
        self.face_tracker = FaceTracker()
        self.face_quality_filter = FaceQualityFilter()
        self.face_cropper = FaceCropper()
        self.frame_count = 0
        self.track_frame_refs = {}
        self._no_face_streak = 0
        self._last_detector_scan = 0.0
        self._motion_skip_streak = 0
        self._incomplete_track_ids: set = set()

    async def handle_stream_status(self, source_id: str, status: str):
        if status == "disconnected":
            logger.warning("[PIPELINE] Camera source disconnected: %s. Clearing realtime state.", source_id)
            await self._reset_realtime_state(source_id, "stream_disconnected")
        elif status == "connected":
            logger.info("[PIPELINE] Camera source connected: %s", source_id)

    async def _reset_realtime_state(self, source_id: str, reason: str):
        self.face_tracker.reset()
        self.motion_processor.reset()
        self.track_frame_refs.clear()
        self._incomplete_track_ids.clear()
        self._no_face_streak = 0
        self._motion_skip_streak = 0
        self._last_detector_scan = 0.0

        await self._broadcast_clear(source_id, reason)

    async def handle_realtime_frame(self, source_id: str, frame):
        capture_perf = time.perf_counter()
        captured_at_ms = time.time() * 1000.0
        self.frame_count += 1
        h, w = frame.shape[:2]

        # Record input frame
        metrics_collector.record_input_frame()
        self.face_tracker.prune_expired()

        if self.frame_count % 100 == 0:
            logger.info(f"[PIPELINE] ♥ Heartbeat frame={self.frame_count} res={w}x{h}")

        context = {
            "source_id": source_id,
            "frame": frame,
            "frame_width": w,
            "frame_height": h,
            "frame_sequence": self.frame_count,
            "captured_at": datetime.utcnow().isoformat(),
            "captured_at_ms": captured_at_ms,
            "latency": {
                "capture_to_detector_done_ms": None,
            },
            "full_frame_ref": None
        }

        # 1. Phát hiện chuyển động
        context = self.motion_processor.process(context)
        motion = context.get('motion_detected')
        has_active_tracks = len(self.face_tracker.tracks) > 0
        incomplete_tracks_exist = bool(self._incomplete_track_ids)
        now = time.time()
        idle_scan_due = (now - self._last_detector_scan) >= settings.DETECTOR_IDLE_SCAN_INTERVAL
        if not motion and not has_active_tracks and not incomplete_tracks_exist and not idle_scan_due:
            self._motion_skip_streak += 1
            if self._motion_skip_streak % 100 == 1:
                logger.debug(
                    "[PIPELINE] Detector skipped motion=False active_tracks=0 streak=%s motion_ratio=%.5f",
                    self._motion_skip_streak,
                    float(context.get('motion_ratio') or 0.0),
                )
            return
        self._motion_skip_streak = 0
        self._last_detector_scan = now

        # 2. Phát hiện khuôn mặt
        context = self.face_detector.process(context)
        context["latency"]["capture_to_detector_done_ms"] = round(
            (time.perf_counter() - capture_perf) * 1000.0,
            2,
        )
        detections = context.get('detections', [])
        if not detections:
            context = self.face_tracker.process(context)
            await self._broadcast_bboxes(context)
            if has_active_tracks or incomplete_tracks_exist:
                if not context.get('all_tracked_detections'):
                    await self._broadcast_clear(source_id, "no_detections")
            self._no_face_streak += 1
            if self._no_face_streak % 30 == 1:
                logger.debug(f"[DETECTOR] No face x{self._no_face_streak}")
            return
        self._no_face_streak = 0
        logger.debug(f"[DETECTOR] {len(detections)} face(s) detected")

        # 3. Tracking — gán track_id cho mỗi detection
        context = self.face_tracker.process(context)

        # 3.5 Broadcast bbox trực tiếp đến FE
        await self._broadcast_bboxes(context)

        # 4. Quality filter — chạy SAU tracker để có track_id, set _filter_passed_track_ids
        context = self.face_quality_filter.process(context)

        # Tracker đọc filter feedback để biết frame nào đã pass
        self.face_tracker.sync_filter_passed(context.get('_filter_passed_track_ids', {}))

        # Cập nhật incomplete tracks TRƯỚC sync_filter_rejected (vì nó có thể pop tracks)
        for track_id, track in list(self.face_tracker.tracks.items()):
            passed = track.get("passed_photos", 0)
            if passed >= settings.MAX_INITIAL_SNAPSHOTS:
                if track_id in self._incomplete_track_ids:
                    self._incomplete_track_ids.discard(track_id)
                    logger.info(f"[PIPELINE] Track {track_id} completed {passed} frames")
            elif track_id not in self._incomplete_track_ids:
                self._incomplete_track_ids.add(track_id)
                logger.debug(f"[PIPELINE] Tracking incomplete: {track_id}")

        self.face_tracker.sync_filter_rejected(context.get('_filter_rejected_track_ids', {}))

        # Dọn _incomplete_track_ids cho tracks đã bị drop bởi sync_filter_rejected
        self._incomplete_track_ids &= set(self.face_tracker.tracks.keys())

        filtered_faces = context.get('filtered_faces', [])

        # 5. Upload ảnh gốc — chỉ khi có face pass quality filter mới cần upload
        needs_upload = bool(filtered_faces) and any(face['type'] in ['NEW', 'PERIODIC'] for face in filtered_faces)
        full_frame_ref = None
        if needs_upload:
            full_frame_ref = self._dispatch_background_upload(source_id, frame)
            for face in filtered_faces:
                self.track_frame_refs[face['track_id']] = full_frame_ref

        # 6. Cắt mặt và publish — chỉ với face đã pass quality
        context['faces_to_emit'] = filtered_faces
        context = self.face_cropper.process(context)
        processed_faces = context.get('processed_faces', [])

        for face in processed_faces:
            cached_ref = self.track_frame_refs.get(face['track_id'])
            context['full_frame_ref'] = cached_ref

            # Record payload size
            if face.get('image_b64'):
                payload_size_kb = len(face['image_b64'].encode('utf-8')) / 1024
                metrics_collector.record_payload_size(payload_size_kb)

            # Record aspect ratio distortion if available
            distortion = face.get('_metrics_aspect_ratio_distortion', 0)
            if distortion > 0:
                metrics_collector.record_aspect_ratio_distortion(distortion)

            await self._publish_to_ai_service(context, face)

            # Record frame sent for detection-to-send latency
            track_id = face.get('track_id')
            if track_id:
                metrics_collector.record_track_change()
                completed = metrics_collector.record_frame_sent(track_id)
                if completed:
                    logger.debug(f"[DETECTION_LATENCY] track={track_id} completed_5_frames")

        # Record processed frame
        if processed_faces:
            metrics_collector.record_processed_frame()

        # Log metrics summary periodically
        metrics_collector.log_summary()

    async def handle_registration(self, envelope: dict):
        payload = envelope.get("payload", {})
        correlation_id = envelope.get("correlation_id") or str(uuid.uuid4())
        person_id = payload["person_id"]
        registration_id = payload["registration_id"]
        source_media_asset = payload["source_media_asset"]
        source_media_asset_id = source_media_asset.get("media_asset_id")

        logger.info(
            "[REGISTRATION] Start registration_id=%s person_id=%s",
            registration_id,
            person_id,
        )

        try:
            image_bytes = await asyncio.to_thread(
                storage_client.download_image,
                source_media_asset["object_key"],
                source_media_asset.get("bucket_name"),
            )
            if not image_bytes:
                await self._publish_registration_input_validated(
                    person_id=person_id,
                    registration_id=registration_id,
                    correlation_id=correlation_id,
                    status="rejected",
                    failure_code="IMAGE_DOWNLOAD_FAILED",
                    failure_message="Could not download source image from MinIO",
                    source_media_asset_id=source_media_asset_id,
                )
                return

            frame = self._decode_image(image_bytes)
            if frame is None:
                await self._publish_registration_input_validated(
                    person_id=person_id,
                    registration_id=registration_id,
                    correlation_id=correlation_id,
                    status="rejected",
                    failure_code="IMAGE_DECODE_FAILED",
                    failure_message="Could not decode source image",
                    source_media_asset_id=source_media_asset_id,
                )
                return

            frame_h, frame_w = frame.shape[:2]
            logger.info(
                "[REGISTRATION] Decoded image registration_id=%s size=%sx%s bytes=%s",
                registration_id,
                frame_w,
                frame_h,
                len(image_bytes),
            )

            context = {"frame": frame}
            context = self.face_detector.process(context)
            detections = context.get("detections", [])
            logger.info(
                "[REGISTRATION] Detector result registration_id=%s detections=%s",
                registration_id,
                len(detections),
            )

            if not detections:
                await self._publish_registration_input_validated(
                    person_id=person_id,
                    registration_id=registration_id,
                    correlation_id=correlation_id,
                    status="rejected",
                    failure_code="NO_FACE",
                    failure_message="No face detected in registration image",
                    source_media_asset_id=source_media_asset_id,
                    pipeline_metadata={"detections_count": 0},
                )
                return

            if len(detections) > 1:
                await self._publish_registration_input_validated(
                    person_id=person_id,
                    registration_id=registration_id,
                    correlation_id=correlation_id,
                    status="rejected",
                    failure_code="MULTIPLE_FACES",
                    failure_message="Multiple faces detected in registration image",
                    source_media_asset_id=source_media_asset_id,
                    pipeline_metadata={"detections_count": len(detections)},
                )
                return

            detection = detections[0]
            face = {
                "track_id": registration_id,
                "bbox": detection["bbox"],
                "score": detection["score"],
                "kpss": detection.get("kpss"),
                "type": "REGISTRATION",
            }

            quality_context = {
                "frame": frame,
                "frame_width": frame_w,
                "frame_height": frame_h,
                "frame_sequence": 0,
                "faces_to_emit": [face],
            }
            quality_context = self.face_quality_filter.process(quality_context)
            filtered_faces = quality_context.get("filtered_faces", [])
            if not filtered_faces:
                quality_reasons = self.face_quality_filter._collect_reasons(face)
                await self._publish_registration_input_validated(
                    person_id=person_id,
                    registration_id=registration_id,
                    correlation_id=correlation_id,
                    status="rejected",
                    failure_code="QUALITY_FAILED",
                    failure_message=(
                        "Registration image did not pass face quality checks: "
                        + ", ".join(quality_reasons)
                    ),
                    source_media_asset_id=source_media_asset_id,
                    quality_status="failed",
                    pipeline_metadata={
                        "detections_count": len(detections),
                        "bbox": detection["bbox"],
                        "quality_reasons": quality_reasons,
                    },
                )
                return

            face = filtered_faces[0]
            crop_context = {
                "frame": frame,
                "faces_to_emit": [face],
            }
            crop_context = self.face_cropper.process(crop_context)
            processed_faces = crop_context.get("processed_faces", [])
            if not processed_faces or not processed_faces[0].get("image_b64"):
                await self._publish_registration_input_validated(
                    person_id=person_id,
                    registration_id=registration_id,
                    correlation_id=correlation_id,
                    status="rejected",
                    failure_code="CROP_FAILED",
                    failure_message="Could not crop face from registration image",
                    source_media_asset_id=source_media_asset_id,
                    pipeline_metadata={"bbox": detection["bbox"]},
                )
                return

            processed_face = processed_faces[0]
            crop_bytes = base64.b64decode(processed_face["image_b64"])
            face_media_asset = await self._upload_registration_face_crop(
                person_id=person_id,
                registration_id=registration_id,
                crop_bytes=crop_bytes,
            )
            if face_media_asset is None:
                await self._publish_registration_input_validated(
                    person_id=person_id,
                    registration_id=registration_id,
                    correlation_id=correlation_id,
                    status="rejected",
                    failure_code="UPLOAD_FAILED",
                    failure_message="Could not upload prepared face crop",
                    source_media_asset_id=source_media_asset_id,
                    pipeline_metadata={"bbox": detection["bbox"]},
                )
                return

            pipeline_metadata = {
                "bbox": [float(v) for v in detection["bbox"]],
                "detection_confidence": float(detection["score"]),
                "kpss": processed_face.get("kpss"),
                "crop_scale": processed_face.get("crop_scale"),
                "quality": {
                    "face_width": face.get("_quality_face_width"),
                    "face_height": face.get("_quality_face_height"),
                    "side": face.get("_quality_side"),
                    "sharpness": face.get("_quality_sharpness"),
                    "yaw_deg": face.get("_quality_yaw_deg"),
                    "roll_deg": face.get("_quality_roll_deg"),
                    "crop_pixel_area": face.get("_quality_crop_area"),
                },
                "detector": "scrfd",
            }
            await self._publish_registration_input_validated(
                person_id=person_id,
                registration_id=registration_id,
                correlation_id=correlation_id,
                status="accepted",
                source_media_asset_id=source_media_asset_id,
                prepared_face_media_asset=face_media_asset,
                quality_status="passed",
                pipeline_metadata=pipeline_metadata,
            )
            await self._publish_registration_to_ai_service(
                person_id=person_id,
                registration_id=registration_id,
                correlation_id=correlation_id,
                face_media_asset=face_media_asset,
                source_media_asset_id=source_media_asset_id,
                quality_status="passed",
                pipeline_metadata=pipeline_metadata,
                kpss=processed_face.get("kpss"),
            )
            logger.info(
                "[REGISTRATION] Published prepared face registration_id=%s to AI",
                registration_id,
            )

        except Exception as exc:
            logger.error(
                "[REGISTRATION] Failed registration_id=%s: %s",
                registration_id,
                exc,
                exc_info=True,
            )
            await self._publish_registration_input_validated(
                person_id=person_id,
                registration_id=registration_id,
                correlation_id=correlation_id,
                status="rejected",
                failure_code="PROCESSING_ERROR",
                failure_message=str(exc),
                source_media_asset_id=source_media_asset_id,
            )

    async def _broadcast_bboxes(self, context: dict):
        from app.websocket.bbox_broadcaster import bbox_broadcaster
        await bbox_broadcaster.broadcast_detections(context)

    async def _broadcast_clear(self, source_id: str, reason: str):
        from app.websocket.bbox_broadcaster import bbox_broadcaster
        await bbox_broadcaster.broadcast_clear(source_id, reason)

    def _dispatch_background_upload(self, source_id, frame):
        safe_source_id = str(source_id).replace("://", "_").replace("/", "_").replace(":", "_").replace(".", "_")
        object_key = f"full_frames/{safe_source_id}/{datetime.utcnow().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}.jpg"
        _, buffer = cv2.imencode('.jpg', frame)
        image_bytes = buffer.tobytes()

        # Measure dispatch time
        dispatch_start = time.perf_counter()
        task = asyncio.create_task(asyncio.to_thread(storage_client.upload_image, object_key, image_bytes))
        dispatch_end = time.perf_counter()

        dispatch_ms = (dispatch_end - dispatch_start) * 1000
        metrics_collector.record_upload_dispatch(dispatch_ms)

        return {"bucket_name": settings.MINIO_BUCKET_NAME, "object_key": object_key}

    async def _publish_to_ai_service(self, context, face):
        try:
            raw_bbox = face.get('bbox') or []
            bbox = [float(v) for v in raw_bbox]

            payload = {
                "event_name": "recognition.requested",
                "event_version": "1.0.0",
                "message_id": str(uuid.uuid4()),
                "correlation_id": str(uuid.uuid4()),
                "producer": "pipeline",
                "occurred_at": context['captured_at'],
                "payload": {
                    "stream_id": context.get('source_id', 'default_cam'),
                    "frame_id": f"frame_{context['frame_sequence']}",
                    "frame_sequence": context['frame_sequence'],
                    "frame_width": context['frame_width'],
                    "frame_height": context['frame_height'],
                    "captured_at": context['captured_at'],
                    "faces": [{
                        "track_id": face['track_id'],
                        "face_media_asset": context.get('full_frame_ref'),
                        "bbox": bbox,
                        "kpss": face.get('kpss'),
                        "detection_confidence": float(face['score']),
                        "cropped_face_b64": face['image_b64'],
                        "full_frame_b64": base64.b64encode(cv2.imencode('.jpg', context['frame'])[1]).decode('utf-8') if settings.DEBUG else None,
                        "quality_status": "good",
                        "crop_pixel_area": face.get('_quality_crop_area', 0)
                    }]
                }
            }
            await asyncio.wait_for(
                redis_stream_client.send_event(settings.STREAM_VISION_PROCESS, payload),
                timeout=2.0
            )
            det_conf = face.get('score', 0)
            logger.info(
                f"==> [SUCCESS] Published {face['track_id']} to AI Service | "
                f"SCRFD det_conf={det_conf:.4f}"
            )
        except asyncio.TimeoutError:
            logger.error(f"==> [TIMEOUT] Redis unreachable for track {face.get('track_id')}!")
        except Exception as e:
            logger.error(f"==> [ERROR] Failed to publish {face.get('track_id')}: {e}")

    @staticmethod
    def _decode_image(image_bytes: bytes):
        nparr = np.frombuffer(image_bytes, np.uint8)
        return cv2.imdecode(nparr, cv2.IMREAD_COLOR)

    async def _upload_registration_face_crop(
        self,
        *,
        person_id: str,
        registration_id: str,
        crop_bytes: bytes,
    ) -> Optional[dict]:
        object_key = (
            "registration_faces/"
            f"{person_id}/{registration_id}_{datetime.utcnow().strftime('%Y%m%d_%H%M%S')}.jpg"
        )
        uploaded = await asyncio.to_thread(
            storage_client.upload_image,
            object_key,
            crop_bytes,
            "image/jpeg",
            settings.MINIO_BUCKET_NAME,
        )
        if not uploaded:
            return None

        return {
            "media_asset_id": None,
            "storage_provider": "minio",
            "bucket_name": settings.MINIO_BUCKET_NAME,
            "object_key": object_key,
            "original_filename": f"registration_{registration_id}.jpg",
            "mime_type": "image/jpeg",
            "file_size": len(crop_bytes),
            "checksum": hashlib.sha256(crop_bytes).hexdigest(),
            "asset_type": "registration_face",
        }

    async def _publish_registration_input_validated(
        self,
        *,
        person_id: str,
        registration_id: str,
        correlation_id: str,
        status: str,
        failure_code: Optional[str] = None,
        failure_message: Optional[str] = None,
        source_media_asset_id: Optional[str] = None,
        prepared_face_media_asset: Optional[dict] = None,
        quality_status: Optional[str] = None,
        pipeline_metadata: Optional[dict] = None,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        envelope = {
            "event_name": "registration_input.validated",
            "event_version": "1.0.0",
            "message_id": str(uuid.uuid4()),
            "correlation_id": correlation_id,
            "causation_id": None,
            "producer": "pipeline",
            "occurred_at": now,
            "payload": {
                "person_id": person_id,
                "registration_id": registration_id,
                "status": status,
                "validated_at": now,
                "event_source": "pipeline",
                "failure_code": failure_code,
                "failure_message": failure_message,
                "source_media_asset_id": source_media_asset_id,
                "prepared_face_media_asset": prepared_face_media_asset,
                "quality_status": quality_status,
                "validation_notes": failure_message,
                "pipeline_metadata": pipeline_metadata,
            },
        }
        try:
            await asyncio.wait_for(
                redis_stream_client.send_event(settings.STREAM_PIPELINE_EVENTS, envelope),
                timeout=2.0,
            )
        except asyncio.TimeoutError:
            logger.error(
                "[REGISTRATION] Timeout publishing validation event registration_id=%s stream=%s",
                registration_id,
                settings.STREAM_PIPELINE_EVENTS,
            )
            return

        if status == "rejected":
            logger.warning(
                "[REGISTRATION] Rejected registration_id=%s code=%s message=%s metadata=%s",
                registration_id,
                failure_code,
                failure_message,
                pipeline_metadata,
            )
        else:
            logger.info(
                "[REGISTRATION] Validated registration_id=%s status=%s quality=%s metadata=%s",
                registration_id,
                status,
                quality_status,
                pipeline_metadata,
            )

    async def _publish_registration_to_ai_service(
        self,
        *,
        person_id: str,
        registration_id: str,
        correlation_id: str,
        face_media_asset: dict,
        source_media_asset_id: Optional[str],
        quality_status: str,
        pipeline_metadata: dict,
        kpss: Optional[list] = None,
    ) -> None:
        envelope = {
            "event_name": "registration.requested",
            "event_version": "1.0.0",
            "message_id": str(uuid.uuid4()),
            "correlation_id": correlation_id,
            "causation_id": None,
            "producer": "pipeline",
            "occurred_at": datetime.now(timezone.utc).isoformat(),
            "payload": {
                "person_id": person_id,
                "registration_id": registration_id,
                "face_media_asset": face_media_asset,
                "source_media_asset_id": source_media_asset_id,
                "quality_status": quality_status,
                "kpss": kpss,
                "captured_at": datetime.now(timezone.utc).isoformat(),
                "pipeline_metadata": pipeline_metadata,
            },
        }
        try:
            await asyncio.wait_for(
                redis_stream_client.send_event(settings.STREAM_VISION_PROCESS, envelope),
                timeout=2.0,
            )
        except asyncio.TimeoutError:
            logger.error(
                "[REGISTRATION] Timeout publishing AI request registration_id=%s stream=%s",
                registration_id,
                settings.STREAM_VISION_PROCESS,
            )

pipeline_service = PipelineService()
