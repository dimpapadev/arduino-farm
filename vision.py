"""
vision.py — Camera capture and YOLOv8 pest detection pipeline.

Runs in a dedicated background thread. The main loop reads
.latest_detections at any time without blocking.

Detection produces normalized coordinates (0–1) so the coordinate
transformer in pest_control.py can convert them to servo angles
independently of frame resolution.
"""

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

import numpy as np

from config import CFG

log = logging.getLogger(__name__)


# ─── Detection data type ─────────────────────────────────────────────────────

@dataclass
class Detection:
    """One YOLO-detected object in a camera frame."""
    cls_name:   str
    confidence: float
    # Bounding box in normalized image coordinates (0–1)
    norm_cx:    float   # center x
    norm_cy:    float   # center y
    norm_w:     float   # width
    norm_h:     float   # height
    # Frame dimensions at time of detection
    frame_w:    int
    frame_h:    int
    timestamp:  float = field(default_factory=time.time)

    @property
    def pixel_cx(self) -> int:
        return int(self.norm_cx * self.frame_w)

    @property
    def pixel_cy(self) -> int:
        return int(self.norm_cy * self.frame_h)

    @property
    def age_s(self) -> float:
        return time.time() - self.timestamp

    def __repr__(self) -> str:
        return (
            f"Detection({self.cls_name} {self.confidence:.0%} "
            f"@ ({self.norm_cx:.3f},{self.norm_cy:.3f}) "
            f"age={self.age_s:.1f}s)"
        )


# ─── Pipeline ─────────────────────────────────────────────────────────────────

class VisionPipeline:
    """
    Picamera2 + YOLOv8n inference running in a background thread.

    Call start() once. Read .latest_detections from any thread.
    Call stop() on shutdown.

    The detection interval is controlled by CFG.vision.scan_interval_s.
    Between scans the camera is still capturing (for potential preview
    streaming) but inference is skipped to conserve CPU.
    """

    # Detections older than 2× the scan interval are not acted upon.
    # An insect moves unpredictably in a few seconds; stale coordinates waste a shot.
    @property
    def _stale_s(self) -> float:
        return max(2.0 * CFG.vision.scan_interval_s, 5.0)

    def __init__(self):
        self._model  = None
        self._camera = None
        self._thread: Optional[threading.Thread] = None
        self._running  = False
        self._det_lock = threading.Lock()
        self._detections: List[Detection] = []
        self._last_scan  = 0.0
        self._frame_count = 0
        self._fps_acc  = 0.0
        self._fps_time = 0.0
        self._fps      = 0.0

    # ── Startup ───────────────────────────────────────────────────────────────

    def start(self) -> bool:
        """Load model, initialise camera, start background thread."""
        if not self._load_model():
            return False
        if not self._start_camera():
            return False
        self._running  = True
        self._fps_time = time.time()
        self._thread   = threading.Thread(
            target=self._loop, daemon=True, name="vision"
        )
        self._thread.start()
        log.info("Vision pipeline running")
        return True

    def stop(self):
        self._running = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3.0)
        if self._camera:
            try:
                self._camera.stop()
            except Exception:
                pass
        log.info("Vision pipeline stopped")

    def _load_model(self) -> bool:
        path = CFG.vision.model_path
        try:
            from ultralytics import YOLO
            log.info(f"Loading YOLO model: {path}")
            self._model = YOLO(path)
            # Warm-up pass — eliminates first-frame latency
            dummy = np.zeros((CFG.vision.frame_h, CFG.vision.frame_w, 3), dtype=np.uint8)
            self._model.predict(dummy, verbose=False, device=CFG.vision.device)
            classes = list(self._model.names.values())
            log.info(f"Model loaded — {len(classes)} classes: {classes}")
            return True
        except FileNotFoundError:
            log.error(
                f"Model file not found: {path}\n"
                "Download a pre-trained model or copy your fine-tuned weights here."
            )
            return False
        except Exception as exc:
            log.error(f"Model load failed: {exc}", exc_info=True)
            return False

    def _start_camera(self) -> bool:
        try:
            from picamera2 import Picamera2
            self._camera = Picamera2()
            config = self._camera.create_preview_configuration(
                main={
                    "size":   (CFG.vision.frame_w, CFG.vision.frame_h),
                    "format": "RGB888",
                },
                controls={"FrameRate": 30},
            )
            self._camera.configure(config)
            self._camera.start()
            time.sleep(0.8)   # camera AGC/AWB stabilisation
            log.info(f"Camera: {CFG.vision.frame_w}×{CFG.vision.frame_h} RGB888")
            return True
        except Exception as exc:
            log.error(f"Camera init failed: {exc}", exc_info=True)
            return False

    # ── Background loop ───────────────────────────────────────────────────────

    def _loop(self):
        while self._running:
            try:
                now = time.time()
                if now - self._last_scan < CFG.vision.scan_interval_s:
                    time.sleep(0.05)
                    continue

                frame = self._capture()
                if frame is None:
                    time.sleep(0.2)
                    continue

                dets = self._infer(frame)
                with self._det_lock:
                    self._detections = dets

                if dets:
                    log.info(f"Detected {len(dets)}: {dets}")

                self._last_scan = time.time()
                self._update_fps()

            except Exception as exc:
                log.error(f"Vision loop error: {exc}", exc_info=True)
                time.sleep(1.0)

    def _capture(self) -> Optional[np.ndarray]:
        try:
            return self._camera.capture_array()
        except Exception as exc:
            log.warning(f"Frame capture error: {exc}")
            return None

    def _infer(self, frame: np.ndarray) -> List[Detection]:
        try:
            results = self._model.predict(
                frame,
                conf=CFG.vision.confidence,
                iou=CFG.vision.iou_threshold,
                device=CFG.vision.device,
                verbose=False,
            )
            dets: List[Detection] = []
            h, w = frame.shape[:2]
            for r in results:
                for box in r.boxes:
                    cls_id = int(box.cls.item())
                    conf   = float(box.conf.item())
                    # xywhn = [center_x, center_y, width, height] normalized
                    cx, cy, bw, bh = (float(v) for v in box.xywhn[0].tolist())
                    dets.append(Detection(
                        cls_name=self._model.names[cls_id],
                        confidence=conf,
                        norm_cx=cx, norm_cy=cy,
                        norm_w=bw,  norm_h=bh,
                        frame_w=w,  frame_h=h,
                    ))
            return dets
        except Exception as exc:
            log.error(f"Inference error: {exc}", exc_info=True)
            return []

    def _update_fps(self):
        self._frame_count += 1
        elapsed = time.time() - self._fps_time
        if elapsed >= 10.0:
            self._fps      = self._frame_count / elapsed
            self._frame_count = 0
            self._fps_time = time.time()
            log.debug(f"Vision FPS: {self._fps:.2f}")

    # ── Public interface ──────────────────────────────────────────────────────

    @property
    def latest_detections(self) -> List[Detection]:
        """Thread-safe snapshot of most recent detections."""
        with self._det_lock:
            threshold = self._stale_s
            fresh = [d for d in self._detections if d.age_s < threshold]
            self._detections = fresh
            return list(fresh)

    def clear_detections(self):
        """Clear detection list — call after processing a target."""
        with self._det_lock:
            self._detections = []

    def capture_frame(self) -> Optional[np.ndarray]:
        """Capture a single frame synchronously (for preview/debug)."""
        return self._capture()

    @property
    def fps(self) -> float:
        return self._fps

    @property
    def is_running(self) -> bool:
        return self._running and (self._thread is not None) and self._thread.is_alive()
