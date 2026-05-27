import cv2
import time
import threading
from app.utils.logger import logger


class StreamReader:
    """
    Read RTSP/camera frames in a background thread.

    Only the newest frame is kept, and each frame is delivered once. If the
    source disconnects, the cached frame is cleared so downstream processors
    cannot keep working on stale pixels.
    """

    def __init__(self, source: str):
        try:
            self.source = int(source)
        except ValueError:
            self.source = source

        self.cap = None
        self._latest_frame = None
        self._lock = threading.Lock()
        self._thread = None
        self._running = False
        self._connected = False
        self._status_changed = False
        self._frame_count = 0
        self._latest_frame_id = 0
        self._last_read_frame_id = 0

    def connect(self) -> bool:
        """Open the camera source and start the background reader thread."""
        self.cap = self._open_capture()

        if not self.cap.isOpened():
            logger.error(f"Failed to open camera source: {self.source}")
            return False

        logger.info(f"Successfully connected to camera: {self.source}")
        self._set_connected()
        self._running = True

        self._thread = threading.Thread(
            target=self._reader_loop,
            name=f"StreamReader-{self.source}",
            daemon=True,
        )
        self._thread.start()
        logger.info(f"Background reader thread started for: {self.source}")
        return True

    def _open_capture(self):
        if isinstance(self.source, str) and self.source.startswith("rtsp"):
            import os

            os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = "rtsp_transport;tcp"
            return cv2.VideoCapture(self.source, cv2.CAP_FFMPEG)
        return cv2.VideoCapture(self.source)

    def _reader_loop(self):
        reconnect_delay = 1.0
        while self._running:
            if self.cap is None or not self.cap.isOpened():
                self._set_disconnected(clear_capture=False)
                logger.warning(f"Stream disconnected, reconnecting in {reconnect_delay}s...")
                time.sleep(reconnect_delay)
                self._reconnect()
                continue

            ret, frame = self.cap.read()
            if ret and frame is not None:
                with self._lock:
                    self._latest_frame = frame
                    self._latest_frame_id += 1
                self._frame_count += 1
                continue

            logger.warning(f"Failed to read frame from: {self.source}")
            self._set_disconnected(clear_capture=True)
            time.sleep(reconnect_delay)
            self._reconnect()

    def _reconnect(self):
        """Try to reconnect to the source."""
        if self.cap:
            self.cap.release()

        self.cap = self._open_capture()

        if self.cap.isOpened():
            with self._lock:
                self._latest_frame = None
                self._latest_frame_id += 1
                self._last_read_frame_id = self._latest_frame_id
            self._set_connected()
            logger.info(f"Reconnected to: {self.source}")
        else:
            self._set_disconnected(clear_capture=False)
            logger.error(f"Reconnect failed for: {self.source}")

    def read_frame(self):
        """
        Return the latest frame once. Returning None can mean either no frame
        is available yet or the latest frame was already consumed.
        """
        with self._lock:
            if self._latest_frame is None:
                return None
            if self._latest_frame_id == self._last_read_frame_id:
                return None
            self._last_read_frame_id = self._latest_frame_id
            return self._latest_frame.copy()

    def consume_status_change(self):
        with self._lock:
            if not self._status_changed:
                return None
            self._status_changed = False
            return "connected" if self._connected else "disconnected"

    def _set_connected(self):
        with self._lock:
            if not self._connected:
                self._status_changed = True
            self._connected = True

    def _set_disconnected(self, clear_capture: bool):
        cap = None
        with self._lock:
            if self._connected:
                self._status_changed = True
            self._connected = False
            self._latest_frame = None
            self._latest_frame_id += 1
            self._last_read_frame_id = self._latest_frame_id
            if clear_capture:
                cap = self.cap
                self.cap = None
        if cap:
            cap.release()

    def release(self):
        """Stop the reader thread and release resources."""
        self._running = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        if self.cap:
            self.cap.release()
        logger.info(f"Released camera source: {self.source}")
