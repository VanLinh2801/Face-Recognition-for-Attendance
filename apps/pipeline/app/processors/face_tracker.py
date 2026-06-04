import logging
import time
import uuid

import cv2
import numpy as np
from norfair import Detection, Tracker

from app.core.config import settings
from app.processors.base import BaseProcessor
from app.utils.logger import logger
from app.utils.metrics_collector import metrics_collector


class FaceTracker(BaseProcessor):
    def __init__(self):
        self.tracks = {}
        self.cooldown = settings.FACE_TRACKER_COOLDOWN
        self.max_age = settings.FACE_TRACKER_MAX_AGE
        self.no_pass_max_age = settings.FACE_TRACKER_NO_PASS_MAX_AGE
        self.max_initial = settings.MAX_INITIAL_SNAPSHOTS

        self.max_match_cost = 0.85
        self.min_iou_for_match = 0.03
        self.max_normalized_centroid_dist = 1.35
        self.max_normalized_kps_dist = 1.60
        self.reacquire_max_age = 2.0
        self.optical_max_age = 1.5
        self.min_optical_points = 6
        self.max_optical_points = 24
        self._lk_params = {
            "winSize": (21, 21),
            "maxLevel": 3,
            "criteria": (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 20, 0.03),
        }

        self._tracker = self._create_tracker()
        self._norfair_to_track_id = {}
        self._filter_passed = {}
        self._previous_track_ids: set = set()
        self._prev_gray = None

    def process(self, context: dict):
        detections = context.get("detections", [])
        frame = context.get("frame")
        gray = self._to_gray(frame)
        frame_sequence = context.get("frame_sequence")
        frame_token = object()
        current_time = time.time()
        self._cleanup_tracks(current_time)

        norfair_detections = self._to_norfair_detections(
            detections,
            current_time,
            frame_sequence,
            frame_token,
        )
        tracked_objects = self._tracker.update(detections=norfair_detections)

        faces_to_emit = []
        current_track_ids = set()
        tracked_for_broadcast = []

        for obj in tracked_objects:
            if obj.id is None or obj.last_detection is None:
                continue

            det = obj.last_detection.data
            if det.get("frame_token") is not frame_token:
                continue

            norfair_id = int(obj.id)
            track_id = self._norfair_to_track_id.get(norfair_id)
            is_new = track_id is None or track_id not in self.tracks
            if is_new:
                track_id = self._find_reusable_track_id(det, current_time, current_track_ids)
                is_new = track_id is None
                if is_new:
                    track_id = str(uuid.uuid4())[:8]
                    self.tracks[track_id] = self._new_track_state(det, current_time)
                    logger.debug(f"[TRACKER] NEW track {track_id}")
                else:
                    self._update_track_state(track_id, det, current_time, obj.estimate)
                    logger.debug(f"[TRACKER] REACQUIRE track {track_id}")
                self._norfair_to_track_id[norfair_id] = track_id
            else:
                self._update_track_state(track_id, det, current_time, obj.estimate)

            current_track_ids.add(track_id)
            track = self.tracks[track_id]
            self._refresh_optical_points(track_id, gray)

            face_type = None
            if track["passed_photos"] == 0:
                face_type = "NEW"
            elif track["passed_photos"] < self.max_initial:
                face_type = "INITIAL"
            elif (current_time - track["last_snapshot"]) >= self.cooldown:
                face_type = "PERIODIC"

            if face_type:
                faces_to_emit.append(
                    {
                        "track_id": track_id,
                        "bbox": det["bbox"],
                        "score": det.get("score"),
                        "kpss": det.get("kpss"),
                        "type": face_type,
                    }
                )

            if not is_new:
                tracked_for_broadcast.append(
                    {
                        "track_id": track_id,
                        "bbox": det["bbox"],
                        "score": det.get("score"),
                        "velocity": self.tracks[track_id]["velocity"],
                    }
                )

        visual_tracks = self._update_visual_tracks(current_track_ids, gray, current_time)
        tracked_for_broadcast.extend(visual_tracks)

        self._record_id_switches(current_track_ids, current_time)
        self._record_expired_detection_latency(current_track_ids)

        self._previous_track_ids = current_track_ids
        self._cleanup_tracks(current_time)
        self._prev_gray = gray

        context["faces_to_emit"] = faces_to_emit
        context["all_tracked_detections"] = tracked_for_broadcast
        return context

    def prune_expired(self):
        self._tracker.update(detections=None)
        self._cleanup_tracks(time.time())

    def reset(self):
        self.tracks.clear()
        self._norfair_to_track_id.clear()
        self._filter_passed.clear()
        self._previous_track_ids.clear()
        self._prev_gray = None
        self._tracker = self._create_tracker()

    def sync_filter_passed(self, filter_result: dict):
        current_time = time.time()
        for track_id in filter_result.keys():
            if track_id in self.tracks:
                track = self.tracks[track_id]
                track["passed_photos"] += 1
                track["initial_count"] += 1
                track["rejected_photos"] = 0
                track["first_rejected_at"] = None

                if track["passed_photos"] == 1 or track["passed_photos"] > self.max_initial:
                    track["last_snapshot"] = current_time

                logger.debug(f"[TRACKER] {track_id} passed. Total passed={track['passed_photos']}")

    def sync_filter_rejected(self, filter_result: dict):
        current_time = time.time()
        for track_id in filter_result.keys():
            if track_id not in self.tracks:
                continue

            track = self.tracks[track_id]
            track["rejected_photos"] = track.get("rejected_photos", 0) + 1
            if track.get("first_rejected_at") is None:
                track["first_rejected_at"] = current_time

            if (
                track.get("passed_photos", 0) == 0
                and track.get("first_rejected_at") is not None
                and current_time - track["first_rejected_at"] >= self.no_pass_max_age
            ):
                self._drop_track(track_id)
                logger.debug(f"[TRACKER] DROP no-pass track {track_id}")

    def _create_tracker(self):
        previous_disable_level = logging.root.manager.disable
        logging.disable(logging.WARNING)
        try:
            return Tracker(
                distance_function=self._norfair_distance,
                distance_threshold=self.max_match_cost,
                hit_counter_max=45,
                initialization_delay=0,
                past_detections_length=4,
            )
        finally:
            logging.disable(previous_disable_level)

    def _to_norfair_detections(self, detections, current_time, frame_sequence, frame_token):
        norfair_detections = []
        for det_index, det in enumerate(detections):
            bbox = det.get("bbox")
            if not self._valid_bbox(bbox):
                continue

            kpss = det.get("kpss")
            points = self._detection_points(bbox)
            score = float(det.get("score") or 1.0)
            norfair_detections.append(
                Detection(
                    points=points,
                    scores=np.full(points.shape[0], score, dtype=float),
                    data={
                        "det_index": det_index,
                        "frame_sequence": frame_sequence,
                        "frame_token": frame_token,
                        "seen_at": current_time,
                        "bbox": list(bbox),
                        "score": det.get("score"),
                        "kpss": kpss,
                    },
                    label="face",
                )
            )
        return norfair_detections

    def _norfair_distance(self, detection, tracked_object):
        det_data = detection.data
        previous_data = tracked_object.last_detection.data if tracked_object.last_detection else {}
        bbox = det_data.get("bbox")
        previous_bbox = previous_data.get("bbox")
        if not self._valid_bbox(bbox) or not self._valid_bbox(previous_bbox):
            return self.max_match_cost + 1.0

        predicted_bbox = self._bbox_from_points(tracked_object.estimate)
        iou = self._bbox_iou(bbox, predicted_bbox if self._valid_bbox(predicted_bbox) else previous_bbox)
        centroid_dist = self._normalized_centroid_distance(
            bbox,
            self._centroid(predicted_bbox if self._valid_bbox(predicted_bbox) else previous_bbox),
        )
        kps_dist = self._normalized_kps_distance(
            det_data.get("kpss"),
            previous_data.get("kpss"),
            bbox,
        )

        if iou < self.min_iou_for_match and centroid_dist > self.max_normalized_centroid_dist:
            return self.max_match_cost + 1.0
        if centroid_dist > self.max_normalized_centroid_dist * 1.5:
            return self.max_match_cost + 1.0
        if kps_dist is not None and kps_dist > self.max_normalized_kps_dist:
            return self.max_match_cost + 1.0

        if kps_dist is None:
            return (1.0 - iou) * 0.50 + centroid_dist * 0.50
        return (1.0 - iou) * 0.45 + centroid_dist * 0.40 + kps_dist * 0.15

    def _new_track_state(self, det, current_time):
        bbox = det.get("bbox")
        return {
            "first_seen": current_time,
            "last_seen": current_time,
            "last_snapshot": 0.0,
            "initial_count": 0,
            "passed_photos": 0,
            "rejected_photos": 0,
            "first_rejected_at": None,
            "bbox": list(bbox),
            "kpss": det.get("kpss"),
            "centroid": self._centroid(bbox),
            "velocity": [0.0, 0.0],
            "last_detection_seen": current_time,
            "optical_points": None,
            "optical_started_at": None,
        }

    def _update_track_state(self, track_id, det, current_time, estimate):
        track = self.tracks[track_id]
        bbox = det.get("bbox")
        prev_centroid = track.get("centroid", self._centroid(bbox))
        prev_time = track.get("last_seen", current_time)
        smoothed_bbox = self._bbox_from_points(estimate)
        curr_centroid = self._centroid(smoothed_bbox if self._valid_bbox(smoothed_bbox) else bbox)
        dt = current_time - prev_time

        track["last_seen"] = current_time
        track["last_detection_seen"] = current_time
        track["optical_started_at"] = None
        track["bbox"] = list(bbox)
        track["kpss"] = det.get("kpss")
        track["centroid"] = curr_centroid
        if dt > 0.01:
            track["velocity"] = [
                round((curr_centroid[0] - prev_centroid[0]) / dt, 1),
                round((curr_centroid[1] - prev_centroid[1]) / dt, 1),
            ]
        else:
            track["velocity"] = [0.0, 0.0]

    def _update_visual_tracks(self, current_track_ids, gray, current_time):
        if gray is None or self._prev_gray is None:
            return []

        visual_tracks = []
        for track_id, track in list(self.tracks.items()):
            if track_id in current_track_ids:
                continue

            last_detection_seen = track.get("last_detection_seen", track.get("last_seen", 0.0))
            if current_time - last_detection_seen > self.optical_max_age:
                continue

            points = track.get("optical_points")
            if points is None or len(points) < self.min_optical_points:
                continue

            next_points, status, _err = cv2.calcOpticalFlowPyrLK(
                self._prev_gray,
                gray,
                points,
                None,
                **self._lk_params,
            )
            if next_points is None or status is None:
                continue

            status = status.reshape(-1).astype(bool)
            prev_good = points.reshape(-1, 2)[status]
            next_good = next_points.reshape(-1, 2)[status]
            if len(next_good) < self.min_optical_points:
                track["optical_points"] = None
                continue

            movement = np.median(next_good - prev_good, axis=0)
            if not np.isfinite(movement).all():
                continue

            bbox = self._shift_bbox(track.get("bbox"), movement, gray.shape)
            if not self._valid_bbox(bbox):
                continue

            prev_centroid = track.get("centroid", self._centroid(bbox))
            prev_time = track.get("last_seen", current_time)
            curr_centroid = self._centroid(bbox)
            dt = current_time - prev_time

            track["bbox"] = bbox
            track["centroid"] = curr_centroid
            track["last_seen"] = current_time
            if track.get("optical_started_at") is None:
                track["optical_started_at"] = current_time
            if dt > 0.01:
                track["velocity"] = [
                    round((curr_centroid[0] - prev_centroid[0]) / dt, 1),
                    round((curr_centroid[1] - prev_centroid[1]) / dt, 1),
                ]
            else:
                track["velocity"] = [0.0, 0.0]
            track["optical_points"] = next_good.reshape(-1, 1, 2).astype(np.float32)

            visual_tracks.append(
                {
                    "track_id": track_id,
                    "bbox": bbox,
                    "score": 0.0,
                    "velocity": track["velocity"],
                    "tracking_state": "visual_tracking",
                }
            )
        return visual_tracks

    def _refresh_optical_points(self, track_id, gray):
        if gray is None or track_id not in self.tracks:
            return

        track = self.tracks[track_id]
        bbox = track.get("bbox")
        if not self._valid_bbox(bbox):
            return

        x1, y1, x2, y2 = self._clip_bbox_int(bbox, gray.shape)
        if x2 - x1 < 8 or y2 - y1 < 8:
            return

        roi = gray[y1:y2, x1:x2]
        points = cv2.goodFeaturesToTrack(
            roi,
            maxCorners=self.max_optical_points,
            qualityLevel=0.01,
            minDistance=5,
            blockSize=7,
        )
        if points is None or len(points) < self.min_optical_points:
            track["optical_points"] = None
            return

        points[:, 0, 0] += x1
        points[:, 0, 1] += y1
        track["optical_points"] = points.astype(np.float32)

    def _record_id_switches(self, current_track_ids, current_time):
        for new_tid in current_track_ids:
            if new_tid not in self._previous_track_ids:
                for old_tid in self._previous_track_ids:
                    if old_tid in self.tracks and old_tid not in current_track_ids:
                        old_track = self.tracks[old_tid]
                        if current_time - old_track.get("last_seen", 0) < self.max_age:
                            if new_tid in self.tracks:
                                new_centroid = self.tracks[new_tid].get("centroid", (0, 0))
                                old_centroid = old_track.get("centroid", (0, 0))
                                dist = np.sqrt(
                                    (new_centroid[0] - old_centroid[0]) ** 2
                                    + (new_centroid[1] - old_centroid[1]) ** 2
                                )
                                if dist < 100:
                                    metrics_collector.record_id_switch()
                                    logger.debug(
                                        f"[TRACKER] ID SWITCH: {old_tid} -> {new_tid} "
                                        f"(dist={dist:.1f})"
                                    )

    def _record_expired_detection_latency(self, current_track_ids):
        for old_tid in self._previous_track_ids:
            if old_tid not in current_track_ids and old_tid in self.tracks:
                latency = metrics_collector.check_track_expired(old_tid)
                if latency is not None:
                    logger.debug(
                        f"[DETECTION_LATENCY] track={old_tid} latency_ms={latency:.0f} expired"
                    )

    def _to_gray(self, frame):
        if frame is None:
            return None
        if len(frame.shape) == 2:
            return frame
        return cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)

    def _find_reusable_track_id(self, det, current_time, current_track_ids):
        best_track_id = None
        best_cost = self.max_match_cost
        for track_id, track in self.tracks.items():
            if track_id in current_track_ids:
                continue
            if current_time - track.get("last_seen", 0.0) > self.reacquire_max_age:
                continue

            cost = self._state_match_cost(det, track)
            if cost is not None and cost < best_cost:
                best_cost = cost
                best_track_id = track_id
        return best_track_id

    def _state_match_cost(self, det, track):
        bbox = det.get("bbox")
        track_bbox = track.get("bbox")
        if not self._valid_bbox(bbox) or not self._valid_bbox(track_bbox):
            return None

        iou = self._bbox_iou(bbox, track_bbox)
        centroid_dist = self._normalized_centroid_distance(bbox, self._centroid(track_bbox))
        kps_dist = self._normalized_kps_distance(det.get("kpss"), track.get("kpss"), bbox)
        if iou < self.min_iou_for_match and centroid_dist > self.max_normalized_centroid_dist:
            return None
        if kps_dist is None:
            return (1.0 - iou) * 0.50 + centroid_dist * 0.50
        if kps_dist > self.max_normalized_kps_dist:
            return None
        return (1.0 - iou) * 0.45 + centroid_dist * 0.40 + kps_dist * 0.15

    def _detection_points(self, bbox):
        x1, y1, x2, y2 = bbox
        return np.asarray([[x1, y1], [x2, y2]], dtype=float)

    def _bbox_from_points(self, points):
        if points is None:
            return None

        arr = np.asarray(points, dtype=float)
        if arr.shape[0] < 2 or arr.shape[1] != 2:
            return None

        x1, y1 = arr[0]
        x2, y2 = arr[1]
        return [float(x1), float(y1), float(x2), float(y2)]

    def _centroid(self, bbox):
        x1, y1, x2, y2 = bbox
        return ((x1 + x2) / 2.0, (y1 + y2) / 2.0)

    def _normalized_centroid_distance(self, bbox, other_centroid):
        cx, cy = self._centroid(bbox)
        dist = np.sqrt((cx - other_centroid[0]) ** 2 + (cy - other_centroid[1]) ** 2)
        return dist / max(self._bbox_diag(bbox), 1.0)

    def _normalized_kps_distance(self, kpss, previous_kpss, bbox):
        current = self._valid_kps_array(kpss)
        previous = self._valid_kps_array(previous_kpss)
        if current is None or previous is None:
            return None

        distances = np.linalg.norm(current - previous, axis=1)
        return float(np.mean(distances) / max(self._bbox_diag(bbox), 1.0))

    def _valid_kps_array(self, kpss):
        if kpss is None:
            return None

        kps = np.asarray(kpss, dtype=float)
        if kps.shape != (5, 2):
            return None
        if not np.isfinite(kps).all():
            return None
        return kps

    def _bbox_iou(self, a, b):
        ax1, ay1, ax2, ay2 = a
        bx1, by1, bx2, by2 = b
        ix1 = max(ax1, bx1)
        iy1 = max(ay1, by1)
        ix2 = min(ax2, bx2)
        iy2 = min(ay2, by2)
        iw = max(0.0, ix2 - ix1)
        ih = max(0.0, iy2 - iy1)
        intersection = iw * ih
        area_a = max(0.0, ax2 - ax1) * max(0.0, ay2 - ay1)
        area_b = max(0.0, bx2 - bx1) * max(0.0, by2 - by1)
        union = area_a + area_b - intersection
        if union <= 0.0:
            return 0.0
        return intersection / union

    def _bbox_diag(self, bbox):
        x1, y1, x2, y2 = bbox
        return float(np.sqrt(max(0.0, x2 - x1) ** 2 + max(0.0, y2 - y1) ** 2))

    def _shift_bbox(self, bbox, movement, frame_shape):
        if not self._valid_bbox(bbox):
            return None

        dx, dy = float(movement[0]), float(movement[1])
        x1, y1, x2, y2 = bbox
        h, w = frame_shape[:2]
        bw = x2 - x1
        bh = y2 - y1
        nx1 = max(0.0, min(x1 + dx, w - bw))
        ny1 = max(0.0, min(y1 + dy, h - bh))
        return [nx1, ny1, nx1 + bw, ny1 + bh]

    def _clip_bbox_int(self, bbox, frame_shape):
        h, w = frame_shape[:2]
        x1, y1, x2, y2 = bbox
        return (
            max(0, min(int(round(x1)), w - 1)),
            max(0, min(int(round(y1)), h - 1)),
            max(1, min(int(round(x2)), w)),
            max(1, min(int(round(y2)), h)),
        )

    def _valid_bbox(self, bbox):
        if bbox is None or len(bbox) != 4:
            return False

        x1, y1, x2, y2 = bbox
        return x2 > x1 and y2 > y1

    def _drop_track(self, track_id):
        self.tracks.pop(track_id, None)
        for norfair_id, mapped_track_id in list(self._norfair_to_track_id.items()):
            if mapped_track_id == track_id:
                self._norfair_to_track_id.pop(norfair_id, None)

    def _cleanup_tracks(self, current_time):
        expired_track_ids = [
            track_id
            for track_id, track in self.tracks.items()
            if current_time - track["last_seen"] >= self.max_age
        ]
        for track_id in expired_track_ids:
            self._drop_track(track_id)
