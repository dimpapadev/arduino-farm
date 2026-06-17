"""
dry_run.py — Hardware simulator for testing without an Arduino or camera.

Drop-in replacements for ArduinoBridge and VisionPipeline that simulate
realistic behavior: moisture drifting, temperature variation, scheduled pest
detections, and full command/ack protocol.

Usage:
    python main.py --dry-run

MockArduinoBridge maintains a virtual hardware state and responds to all
commands exactly as the real firmware would, including E-STOP enforcement and
laser auto-off timing.

MockVisionPipeline injects fake pest detections on a random schedule so the
full detection → aim → fire pipeline can be exercised end-to-end.
"""

import logging
import math
import random
import threading
import time
from typing import Callable, Dict, List, Optional

from config import CFG

log = logging.getLogger("dry_run")

# ─── Simulation constants ─────────────────────────────────────────────────────

_TELEMETRY_INTERVAL_S   = 1.0    # matches firmware TELEMETRY_MS=1000
_DRAIN_PCT_PER_S        = 0.15   # moisture drains at this rate (no pump)
_FILL_PCT_PER_S         = 2.5    # moisture fills at this rate (pump on)
_TEMP_DRIFT_STD         = 0.015  # °C std-dev per tick (random walk)
_DETECTION_MEAN_S       = 25.0   # mean seconds between pest appearances
_DETECTION_STD_S        = 8.0    # std-dev for detection interval


# ═════════════════════════════════════════════════════════════════════════════
# MOCK ARDUINO BRIDGE
# ═════════════════════════════════════════════════════════════════════════════

class MockArduinoBridge:
    """
    Simulates the Arduino firmware without hardware.

    Compatible with ArduinoBridge's public API — FarmSystem uses it
    transparently when launched with --dry-run.

    Hardware state:
      - Moisture drains slowly and fills quickly when pump is on
      - Temperature follows a slow random walk
      - Laser auto-cuts itself after the requested duration
      - E-STOP blocks pump and laser, requires explicit reset
    """

    PING_INTERVAL_S   = 5.0
    CONNECT_TIMEOUT   = 1.0
    ACK_TIMEOUT       = 1.0
    RECONNECT_DELAY_S = 0.5

    def __init__(self):
        self._hw_lock   = threading.Lock()    # protects all _hw_* fields
        self._tele_lock = threading.Lock()    # protects _telemetry
        self._running   = False
        self._thread:   Optional[threading.Thread] = None

        # Simulated hardware registers
        self._hw_moisture      = 50.0
        self._hw_temp          = 22.0 + random.uniform(-1, 1)
        self._hw_pump          = False
        self._hw_laser         = False
        self._hw_laser_off_at  = 0.0
        self._hw_pan           = CFG.turret.center_pan
        self._hw_tilt          = CFG.turret.center_tilt
        self._hw_estop         = False
        self._hw_start_time    = 0.0

        from arduino_bridge import Telemetry
        self._Telemetry  = Telemetry
        self._telemetry  = Telemetry()
        self._tele_cbs:  List[Callable] = []
        self._event_cbs: List[Callable] = []

    # ── Connection ─────────────────────────────────────────────────────────────

    def connect(self) -> bool:
        log.info("[SIM] MockArduinoBridge starting — no hardware required")
        self._hw_start_time = time.time()
        self._running = True
        self._thread = threading.Thread(
            target=self._sim_loop, daemon=True, name="arduino-sim"
        )
        self._thread.start()
        # Give the sim loop one cycle to push first telemetry
        time.sleep(_TELEMETRY_INTERVAL_S + 0.1)
        log.info("[SIM] MockArduinoBridge online ✓")
        return True

    def disconnect(self):
        self._running = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        log.info("[SIM] MockArduinoBridge disconnected")

    def reconnect(self) -> bool:
        self.disconnect()
        time.sleep(self.RECONNECT_DELAY_S)
        return self.connect()

    def is_connected(self) -> bool:
        return self._running

    # ── Simulation loop ─────────────────────────────────────────────────────────

    def _sim_loop(self):
        last_tele = 0.0
        dt = 0.05   # 20 Hz physics tick

        while self._running:
            t0 = time.time()
            with self._hw_lock:
                self._physics(dt)

            if t0 - last_tele >= _TELEMETRY_INTERVAL_S:
                last_tele = t0
                self._broadcast_telemetry()

            elapsed = time.time() - t0
            time.sleep(max(0.0, dt - elapsed))

    def _physics(self, dt: float):
        """Advance hardware state by dt seconds. Called under _hw_lock."""
        # Moisture
        if self._hw_pump:
            self._hw_moisture = min(100.0, self._hw_moisture + _FILL_PCT_PER_S * dt)
        else:
            self._hw_moisture = max(0.0,   self._hw_moisture - _DRAIN_PCT_PER_S * dt)

        # Temperature random walk
        self._hw_temp += random.gauss(0, _TEMP_DRIFT_STD)
        self._hw_temp  = max(5.0, min(55.0, self._hw_temp))

        # Laser auto-off
        if self._hw_laser and time.time() >= self._hw_laser_off_at:
            self._hw_laser = False
            # Fire event outside lock (copy name for thread safety)
            threading.Thread(
                target=self._fire_event, args=("laser_auto_off",), daemon=True
            ).start()

    def _broadcast_telemetry(self):
        with self._hw_lock:
            tele = self._Telemetry(
                moisture_pct=round(self._hw_moisture, 1),
                temp_c=round(self._hw_temp, 2),
                pump=self._hw_pump,
                laser=self._hw_laser,
                pan=round(self._hw_pan, 1),
                tilt=round(self._hw_tilt, 1),
                estop=self._hw_estop,
                uptime_s=int(time.time() - self._hw_start_time),
                rx_time=time.time(),
            )
        with self._tele_lock:
            self._telemetry = tele
        for cb in self._tele_cbs:
            try:
                cb(tele)
            except Exception as exc:
                log.warning(f"[SIM] Telemetry callback error: {exc}")

    def _fire_event(self, name: str):
        for cb in self._event_cbs:
            try:
                cb(name, {"event": name, "ms": int((time.time() - self._hw_start_time) * 1000)})
            except Exception as exc:
                log.warning(f"[SIM] Event callback error: {exc}")

    # ── Public command API (mirrors ArduinoBridge exactly) ─────────────────────

    def pump(self, on: bool) -> bool:
        with self._hw_lock:
            if self._hw_estop:
                log.warning("[SIM] pump rejected — E-STOP active")
                return False
            changed = on != self._hw_pump
            self._hw_pump = on
        if changed:
            event = "pump_on" if on else "pump_off"
            log.info(f"[SIM] Pump → {'ON' if on else 'OFF'}")
            threading.Thread(target=self._fire_event, args=(event,), daemon=True).start()
        return True

    def servo(self, pan: float, tilt: float) -> bool:
        with self._hw_lock:
            if self._hw_estop:
                return False
            self._hw_pan  = max(CFG.turret.pan_min,  min(CFG.turret.pan_max,  pan))
            self._hw_tilt = max(CFG.turret.tilt_min, min(CFG.turret.tilt_max, tilt))
        log.debug(f"[SIM] Servo → pan={self._hw_pan:.1f}° tilt={self._hw_tilt:.1f}°")
        return True

    def laser_fire(self, duration_ms: int) -> bool:
        with self._hw_lock:
            if self._hw_estop:
                log.warning("[SIM] laser rejected — E-STOP active")
                return False
            duration_ms = max(1, min(300, duration_ms))
            self._hw_laser = True
            self._hw_laser_off_at = time.time() + duration_ms / 1000.0
        log.info(f"[SIM] Laser FIRE → {duration_ms}ms")
        threading.Thread(target=self._fire_event, args=("laser_fire",), daemon=True).start()
        return True

    def laser_off(self) -> bool:
        with self._hw_lock:
            self._hw_laser = False
        return True

    def estop(self) -> bool:
        with self._hw_lock:
            self._hw_estop  = True
            self._hw_pump   = False
            self._hw_laser  = False
        log.critical("[SIM] E-STOP TRIGGERED")
        threading.Thread(target=self._fire_event, args=("estop_triggered",), daemon=True).start()
        return True

    def reset_estop(self) -> bool:
        with self._hw_lock:
            self._hw_estop = False
        log.info("[SIM] E-STOP cleared")
        threading.Thread(target=self._fire_event, args=("estop_cleared",), daemon=True).start()
        return True

    def on_telemetry(self, cb: Callable):
        self._tele_cbs.append(cb)

    def on_event(self, cb: Callable):
        self._event_cbs.append(cb)

    @property
    def telemetry(self):
        with self._tele_lock:
            return self._telemetry


# ═════════════════════════════════════════════════════════════════════════════
# MOCK VISION PIPELINE
# ═════════════════════════════════════════════════════════════════════════════

class MockVisionPipeline:
    """
    Simulates the YOLOv8 pest detection pipeline with scheduled fake detections.

    Detections are random pest classes at random normalized positions.
    The detection interval follows a Gaussian distribution around
    _DETECTION_MEAN_S seconds so the pipeline exercises varied timing.
    """

    _PEST_CLASSES = ["aphid", "whitefly", "spider_mite", "thrip", "fungus_gnat"]

    def __init__(self):
        self._running   = False
        self._thread:   Optional[threading.Thread] = None
        self._det_lock  = threading.Lock()
        self._detections: list = []
        self._next_det  = 0.0
        self._fps       = 5.0
        self._shot_count = 0

    def start(self) -> bool:
        from vision import Detection
        self._Detection = Detection
        self._running   = True
        self._next_det  = time.time() + max(
            5.0, random.gauss(_DETECTION_MEAN_S, _DETECTION_STD_S)
        )
        self._thread = threading.Thread(
            target=self._loop, daemon=True, name="vision-sim"
        )
        self._thread.start()
        log.info(
            f"[SIM] MockVisionPipeline running — "
            f"first pest in ~{self._next_det - time.time():.0f}s"
        )
        return True

    def stop(self):
        self._running = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        log.info("[SIM] MockVisionPipeline stopped")

    def _loop(self):
        while self._running:
            now = time.time()
            if now >= self._next_det:
                self._inject_detection()
                interval = max(5.0, random.gauss(_DETECTION_MEAN_S, _DETECTION_STD_S))
                self._next_det = now + interval
            time.sleep(0.5)

    def _inject_detection(self):
        det = self._Detection(
            cls_name=random.choice(self._PEST_CLASSES),
            confidence=round(random.uniform(0.81, 0.99), 2),
            norm_cx=round(random.uniform(0.15, 0.85), 3),
            norm_cy=round(random.uniform(0.15, 0.85), 3),
            norm_w=round(random.uniform(0.02, 0.08), 3),
            norm_h=round(random.uniform(0.02, 0.08), 3),
            frame_w=640,
            frame_h=480,
        )
        log.info(f"[SIM] Pest injected: {det}")
        with self._det_lock:
            self._detections.append(det)

    @property
    def latest_detections(self) -> list:
        stale_s = max(2.0 * CFG.vision.scan_interval_s, 5.0)
        with self._det_lock:
            fresh = [d for d in self._detections if d.age_s < stale_s]
            self._detections = fresh
            return list(fresh)

    def clear_detections(self):
        with self._det_lock:
            self._detections = []

    def capture_frame(self):
        return None

    @property
    def fps(self) -> float:
        return self._fps

    @property
    def is_running(self) -> bool:
        return self._running
