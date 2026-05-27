import time
import uuid
import inspect
from pathlib import Path
import numpy as np
from app.core.config import settings
from app.processors.base import BaseProcessor
from app.utils.logger import logger
from app.utils.metrics_collector import metrics_collector


class FaceTracker(BaseProcessor):
    def __init__(self):
        # tracks: {track_id: {"last_seen": timestamp, "first_seen": timestamp, "last_snapshot": timestamp,
        #                     "initial_count": int, "passed_photos": int}}
        self.tracks = {}
        self.cooldown = settings.FACE_TRACKER_COOLDOWN
        self.max_age = settings.FACE_TRACKER_MAX_AGE
        self.no_pass_max_age = settings.FACE_TRACKER_NO_PASS_MAX_AGE
        self.max_initial = settings.MAX_INITIAL_SNAPSHOTS
        # {track_id: [frame_sequence_1, frame_sequence_2, ...]} — các frame đã pass quality
        self._filter_passed = {}
        # Track IDs từ frame trước để detect ID switches
        self._previous_track_ids: set = set()
        self.backend = str(getattr(settings, "FACE_TRACKER_BACKEND", "centroid")).lower()
        self._botsort = None
        self._botsort_available = False
        self._external_track_map = {}
        if self.backend == "botsort":
            self._init_botsort()

    def _init_botsort(self):
        try:
            from boxmot import BotSort

            kwargs = {
                "track_high_thresh": float(settings.FACE_DETECTION_THRESHOLD),
                "track_low_thresh": 0.1,
                "new_track_thresh": float(settings.FACE_DETECTION_THRESHOLD),
                "track_buffer": int(settings.BOTSORT_TRACK_BUFFER),
                "match_thresh": float(settings.BOTSORT_MATCH_THRESH),
                "proximity_thresh": float(settings.BOTSORT_PROXIMITY_THRESH),
                "appearance_thresh": float(settings.BOTSORT_APPEARANCE_THRESH),
                "cmc_method": str(settings.BOTSORT_CMC_METHOD),
                "frame_rate": int(settings.FACE_TRACKER_FRAME_RATE),
                "with_reid": bool(settings.BOTSORT_WITH_REID),
                "det_thresh": float(settings.FACE_DETECTION_THRESHOLD),
                "per_class": False,
            }
            if bool(settings.BOTSORT_WITH_REID):
                kwargs.update(
                    {
                        "reid_weights": Path(str(settings.BOTSORT_REID_WEIGHTS)),
                        "device": str(settings.BOTSORT_DEVICE),
                        "half": bool(settings.BOTSORT_HALF),
                    }
                )
            params = inspect.signature(BotSort.__init__).parameters
            kwargs = {
                key: value
                for key, value in kwargs.items()
                if key in params or any(param.kind == inspect.Parameter.VAR_KEYWORD for param in params.values())
            }
            self._botsort = BotSort(**kwargs)
            self._botsort_available = True
            logger.info("[TRACKER] BoT-SORT backend enabled")
        except Exception as exc:
            self._botsort = None
            self._botsort_available = False
            self.backend = "centroid"
            logger.warning("[TRACKER] BoT-SORT unavailable, falling back to centroid: %s", exc)

    def process(self, context: dict):
        detections = context.get('detections', [])
        frame = context.get('frame')
        current_time = time.time()
        self._cleanup_tracks(current_time)

        faces_to_emit = []
        current_track_ids = set()
        tracked_for_broadcast = []

        associated_detections = self._associate_detections(detections, frame)

        for det in associated_detections:
            bbox = det.get('bbox')
            score = det.get('score')
            kpss = det.get('kpss')

            track_id = det.get('_track_id')
            is_new = det.get('_is_new', track_id not in self.tracks)
            prev_centroid = det.get('_prev_centroid')
            prev_time = det.get('_prev_time')

            if is_new:
                x1, y1, x2, y2 = bbox
                self.tracks[track_id] = {
                    "first_seen": current_time,
                    "last_seen": current_time,
                    "last_snapshot": 0.0,
                    "initial_count": 0,
                    "passed_photos": 0,
                    "rejected_photos": 0,
                    "first_rejected_at": None,
                    "centroid": ((x1+x2)/2.0, (y1+y2)/2.0),
                    "velocity": [0.0, 0.0],
                }
                logger.debug(f"[TRACKER] NEW track {track_id}")
            else:
                x1, y1, x2, y2 = bbox
                self.tracks[track_id]["last_seen"] = current_time
                self.tracks[track_id]["centroid"] = ((x1+x2)/2.0, (y1+y2)/2.0)
                # Tính velocity từ prev đã capture ở trên
                curr = self.tracks[track_id]["centroid"]
                dt = current_time - prev_time if prev_time is not None else 0.0
                if dt > 0.01:
                    self.tracks[track_id]["velocity"] = [
                        round((curr[0] - prev_centroid[0]) / dt, 1),
                        round((curr[1] - prev_centroid[1]) / dt, 1),
                    ]
                else:
                    self.tracks[track_id]["velocity"] = [0.0, 0.0]
                # Chỉ broadcast track đã tồn tại ≥1 frame (tránh jitter frame đầu)
                tracked_for_broadcast.append({
                    "track_id": track_id,
                    "bbox": bbox,
                    "score": score,
                    "velocity": self.tracks[track_id]["velocity"],
                })

            current_track_ids.add(track_id)

            track = self.tracks[track_id]

            face_type = None
            if track["passed_photos"] == 0:
                face_type = "NEW"
            elif track["passed_photos"] < self.max_initial:
                face_type = "INITIAL"
            elif (current_time - track["last_snapshot"]) >= self.cooldown:
                face_type = "PERIODIC"

            if face_type:
                faces_to_emit.append({
                    "track_id": track_id,
                    "bbox": bbox,
                    "score": score,
                    "kpss": kpss,
                    "type": face_type
                })

        # Detect ID switches: track mới xuất hiện khi có track cũ active
        for new_tid in current_track_ids:
            if new_tid not in self._previous_track_ids:
                # Track mới - kiểm tra xem có phải switch hay là người mới hoàn toàn
                for old_tid in self._previous_track_ids:
                    if old_tid in self.tracks and old_tid not in current_track_ids:
                        # Track cũ không còn trong frame hiện tại
                        old_track = self.tracks[old_tid]
                        if current_time - old_track.get('last_seen', 0) < self.max_age:
                            # Track cũ vẫn active (chưa expire) nhưng xuất hiện track mới
                            # Kiểm tra khoảng cách centroid
                            if new_tid in self.tracks and old_tid in self.tracks:
                                new_centroid = self.tracks[new_tid].get('centroid', (0, 0))
                                old_centroid = old_track.get('centroid', (0, 0))
                                dist = np.sqrt((new_centroid[0] - old_centroid[0])**2 + (new_centroid[1] - old_centroid[1])**2)
                                if dist < 100:  # Cùng vị trí nhưng ID khác = switch
                                    metrics_collector.record_id_switch()
                                    logger.debug(f"[TRACKER] ID SWITCH: {old_tid} -> {new_tid} (dist={dist:.1f})")

        # Check for expired tracks and record detection-to-send latency
        for old_tid in self._previous_track_ids:
            if old_tid not in current_track_ids and old_tid in self.tracks:
                latency = metrics_collector.check_track_expired(old_tid)
                if latency is not None:
                    logger.debug(f"[DETECTION_LATENCY] track={old_tid} latency_ms={latency:.0f} expired")

        # Update previous track IDs
        self._previous_track_ids = current_track_ids

        # Dọn dẹp các track đã biến mất quá lâu
        self._cleanup_tracks(current_time)

        context['faces_to_emit'] = faces_to_emit
        context['all_tracked_detections'] = tracked_for_broadcast
        return context

    def prune_expired(self):
        self._cleanup_tracks(time.time())

    def reset(self):
        self.tracks.clear()
        self._filter_passed.clear()
        self._previous_track_ids.clear()
        self._external_track_map.clear()
        if self.backend == "botsort":
            self._init_botsort()

    def sync_filter_passed(self, filter_result: dict):
        """
        Được gọi SAU quality filter.
        filter_result = {track_id: frame_sequence} — track nào pass quality ở frame nào.
        """
        current_time = time.time()
        for track_id in filter_result.keys():
            if track_id in self.tracks:
                track = self.tracks[track_id]
                track["passed_photos"] += 1
                track["initial_count"] += 1
                track["rejected_photos"] = 0
                track["first_rejected_at"] = None
                
                # Update snapshot time for NEW or PERIODIC
                if track["passed_photos"] == 1 or track["passed_photos"] > self.max_initial:
                    track["last_snapshot"] = current_time
                
                logger.debug(f"[TRACKER] {track_id} passed. Total passed={track['passed_photos']}")

    def sync_filter_rejected(self, filter_result: dict):
        current_time = time.time()
        expired_track_ids = []
        for track_id in filter_result.keys():
            if track_id not in self.tracks:
                continue

            track = self.tracks[track_id]
            track["rejected_photos"] = track.get("rejected_photos", 0) + 1
            if track.get("first_rejected_at") is None:
                track["first_rejected_at"] = current_time

            # Disabled: do NOT auto-drop tracks due to quality rejections.
            # The pipeline uses _incomplete_track_ids to force detector runs
            # until a track reaches MAX_INITIAL_SNAPSHOTS. A track that
            # repeatedly fails quality will keep being detected until it
            # either passes or disappears from the camera (natural expiry
            # via _cleanup_tracks / max_age).

    def _associate_detections(self, detections, frame):
        if self._botsort_available and frame is not None:
            try:
                return self._associate_botsort(detections, frame)
            except Exception as exc:
                self._botsort_available = False
                self.backend = "centroid"
                logger.warning("[TRACKER] BoT-SORT failed, falling back to centroid: %s", exc)
        return self._associate_centroid(detections)

    def _associate_centroid(self, detections):
        associated = []
        for det in detections:
            item = dict(det)
            bbox = item.get("bbox")
            existing_tid, prev_centroid, prev_time = self._find_track_candidate(bbox)
            track_id = self._match_track(bbox)
            item["_track_id"] = track_id
            item["_is_new"] = existing_tid is None
            item["_prev_centroid"] = prev_centroid
            item["_prev_time"] = prev_time
            associated.append(item)
        return associated

    def _associate_botsort(self, detections, frame):
        if not detections:
            self._botsort.update(np.empty((0, 6), dtype=np.float32), frame)
            return []

        det_array = np.array(
            [[*det["bbox"], float(det.get("score", 0.0)), 0.0] for det in detections],
            dtype=np.float32,
        )
        tracks = self._botsort.update(det_array, frame)
        associated_by_index = {}

        for row in np.asarray(tracks):
            if len(row) < 8:
                continue
            det_ind = int(row[7])
            if det_ind < 0 or det_ind >= len(detections):
                continue

            bbox = [float(row[0]), float(row[1]), float(row[2]), float(row[3])]
            external_id = f"botsort:{int(row[4])}"
            track_id = self._resolve_external_track_id(external_id, bbox)
            associated_by_index[det_ind] = self._build_associated_detection(
                detections[det_ind],
                track_id,
                bbox,
            )

        associated = []
        for idx, det in enumerate(detections):
            if idx in associated_by_index:
                associated.append(associated_by_index[idx])
            else:
                associated.extend(self._associate_centroid([det]))

        return associated

    def _build_associated_detection(self, det, track_id, bbox):
        item = dict(det)
        existing = self.tracks.get(track_id)
        item["bbox"] = bbox
        item["_track_id"] = track_id
        item["_is_new"] = existing is None
        item["_prev_centroid"] = existing.get("centroid") if existing else None
        item["_prev_time"] = existing.get("last_seen") if existing else None
        return item

    def _resolve_external_track_id(self, external_id, bbox):
        if external_id in self._external_track_map:
            return self._external_track_map[external_id]

        candidate_id, _, _ = self._find_track_candidate(bbox)
        track_id = candidate_id or str(uuid.uuid4())[:8]
        self._external_track_map[external_id] = track_id
        return track_id

    def _find_track_candidate(self, bbox):
        """Tìm track candidate gần nhất — không update centroid. Trả về (track_id, prev_centroid, prev_time) hoặc (None, None, None)."""
        x1, y1, x2, y2 = bbox
        cx = (x1 + x2) / 2.0
        cy = (y1 + y2) / 2.0
        best_track_id = None
        best_prev = None
        best_prev_time = None
        min_dist = float('inf')
        for tid, t_data in self.tracks.items():
            lc = t_data.get('centroid', (0, 0))
            dist = np.sqrt((cx - lc[0])**2 + (cy - lc[1])**2)
            if dist < min_dist and dist < 200.0:
                min_dist = dist
                best_track_id = tid
                best_prev = lc
                best_prev_time = t_data.get('last_seen')
        return best_track_id, best_prev, best_prev_time

    def _match_track(self, bbox):
        x1, y1, x2, y2 = bbox
        cx = (x1 + x2) / 2.0
        cy = (y1 + y2) / 2.0

        best_track_id = None
        min_dist = float('inf')
        dist_threshold = 200.0

        for tid, t_data in self.tracks.items():
            last_cx, last_cy = t_data.get('centroid', (0, 0))
            dist = np.sqrt((cx - last_cx)**2 + (cy - last_cy)**2)
            if dist < min_dist and dist < dist_threshold:
                min_dist = dist
                best_track_id = tid

        if best_track_id:
            self.tracks[best_track_id]['centroid'] = (cx, cy)
            return best_track_id

        new_id = str(uuid.uuid4())[:8]
        return new_id

    def _cleanup_tracks(self, current_time):
        self.tracks = {tid: t for tid, t in self.tracks.items() if current_time - t["last_seen"] < self.max_age}
        active_track_ids = set(self.tracks.keys())
        self._external_track_map = {
            external_id: track_id
            for external_id, track_id in self._external_track_map.items()
            if track_id in active_track_ids
        }
