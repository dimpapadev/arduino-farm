"""
pest_control.py — Pest elimination pipeline.

Takes a Detection from the vision pipeline and executes:
  1. Transform image coordinates → servo angles
  2. Move pan/tilt turret to target position
  3. Wait for servo mechanical settle time
  4. Fire laser for configured duration
  5. Return turret to home position
  6. Enforce cooldown before next shot

The CoordTransformer maps the camera's field of view to servo angles.
Calibration: adjust CFG.laser.pan_offset and CFG.laser.tilt_offset
after measuring where the laser spot lands vs where the camera points.
"""

import logging
import time
from dataclasses import dataclass, field
from datetime import date
from typing import Optional

from config import CFG
from arduino_bridge import ArduinoBridge
from vision import Detection

log = logging.getLogger(__name__)


# ─── Data types ───────────────────────────────────────────────────────────────

@dataclass
class EliminationEvent:
    """Record of a single pest elimination attempt."""
    cls_name:   str
    confidence: float
    norm_cx:    float
    norm_cy:    float
    pan_deg:    float
    tilt_deg:   float
    fired:      bool
    timestamp:  float = field(default_factory=time.time)

    def __str__(self) -> str:
        result = "FIRED" if self.fired else "MISSED"
        return (
            f"[{result}] {self.cls_name} {self.confidence:.0%} "
            f"→ pan={self.pan_deg:.1f}° tilt={self.tilt_deg:.1f}°"
        )


# ─── Coordinate transformer ───────────────────────────────────────────────────

class CoordTransformer:
    """
    Maps normalized image coordinates (0–1, 0–1) to servo angles (degrees).

    Assumes:
      - Image center (0.5, 0.5) maps to servo home (center_pan, center_tilt)
      - Linear mapping across the camera's field of view
      - Laser offset accounts for physical gap between camera lens and laser

    Calibration procedure:
      1. Aim camera at a target at the center of frame
      2. Fire laser with pan_offset=0, tilt_offset=0
      3. Measure how far off the laser spot lands
      4. Adjust pan_offset and tilt_offset in CFG.laser to compensate
    """

    def __init__(self):
        tc = CFG.turret
        lc = CFG.laser
        self.h_fov        = tc.h_fov
        self.v_fov        = tc.v_fov
        self.center_pan   = tc.center_pan
        self.center_tilt  = tc.center_tilt
        self.pan_min      = tc.pan_min
        self.pan_max      = tc.pan_max
        self.tilt_min     = tc.tilt_min
        self.tilt_max     = tc.tilt_max
        self.pan_offset   = lc.pan_offset
        self.tilt_offset  = lc.tilt_offset

    def to_servo_angles(self, norm_x: float, norm_y: float) -> tuple[float, float]:
        """
        Convert normalized image position to servo degrees.

        Args:
            norm_x: horizontal position in frame, 0=left, 1=right
            norm_y: vertical position in frame, 0=top, 1=bottom

        Returns:
            (pan_deg, tilt_deg) clamped to hardware limits
        """
        pan_delta  = (norm_x - 0.5) * self.h_fov
        tilt_delta = (norm_y - 0.5) * self.v_fov

        pan_deg  = self.center_pan  + pan_delta  + self.pan_offset
        tilt_deg = self.center_tilt + tilt_delta + self.tilt_offset

        pan_deg  = max(self.pan_min,  min(self.pan_max,  pan_deg))
        tilt_deg = max(self.tilt_min, min(self.tilt_max, tilt_deg))

        return round(pan_deg, 2), round(tilt_deg, 2)

    def is_in_range(self, norm_x: float, norm_y: float) -> bool:
        """Return True if target is within turret reach."""
        pan, tilt = self.to_servo_angles(norm_x, norm_y)
        return (self.pan_min <= pan <= self.pan_max and
                self.tilt_min <= tilt <= self.tilt_max)


# ─── Pest controller ──────────────────────────────────────────────────────────

class PestController:
    """
    Orchestrates the detection → aim → fire → reset pipeline.

    Thread safety: process() is non-reentrant; if already targeting,
    subsequent calls return None immediately. The caller should check
    in_cooldown before calling.
    """

    _HISTORY_CAP = 1000   # maximum events retained in memory

    def __init__(self, bridge: ArduinoBridge):
        self._bridge      = bridge
        self._xfm         = CoordTransformer()
        self._busy        = False
        self._last_fire   = 0.0
        self._shots_today = 0
        self._shot_day    = date.today()
        self._history:    list[EliminationEvent] = []

    # ── Properties ────────────────────────────────────────────────────────────

    @property
    def in_cooldown(self) -> bool:
        return time.time() - self._last_fire < CFG.laser.cooldown_s

    @property
    def daily_limit_reached(self) -> bool:
        return self._shots_today >= CFG.laser.max_daily_shots

    @property
    def is_busy(self) -> bool:
        return self._busy

    @property
    def shots_today(self) -> int:
        return self._shots_today

    @property
    def history(self) -> list[EliminationEvent]:
        return list(self._history)

    # ── Main entry point ──────────────────────────────────────────────────────

    def _reset_daily_if_needed(self):
        today = date.today()
        if today != self._shot_day:
            log.info(
                f"New day — resetting shot counter "
                f"(yesterday: {self._shots_today} shots)"
            )
            self._shots_today = 0
            self._shot_day    = today

    def process(self, detection: Detection, estop: bool) -> Optional[EliminationEvent]:
        """
        Attempt to eliminate a detected pest.

        Returns an EliminationEvent if the sequence was executed,
        or None if skipped (busy, cooldown, estop, limit reached).
        """
        self._reset_daily_if_needed()
        if estop:
            log.warning("Elimination skipped — E-STOP active")
            return None
        if self._busy:
            log.debug("Elimination skipped — already targeting")
            return None
        if self.in_cooldown:
            remaining = CFG.laser.cooldown_s - (time.time() - self._last_fire)
            log.debug(f"Elimination skipped — cooldown {remaining:.1f}s")
            return None
        if self.daily_limit_reached:
            log.warning(f"Daily shot limit {CFG.laser.max_daily_shots} reached")
            return None
        if not self._xfm.is_in_range(detection.norm_cx, detection.norm_cy):
            log.warning(f"Target {detection} is outside turret range")
            return None

        self._busy = True
        event: Optional[EliminationEvent] = None
        try:
            event = self._execute(detection)
            if event:
                self._history.append(event)
                if len(self._history) > self._HISTORY_CAP:
                    self._history = self._history[-self._HISTORY_CAP:]
                log.info(str(event))
        except Exception as exc:
            log.error(f"Elimination pipeline error: {exc}", exc_info=True)
            # Safety: guarantee outputs are off after any exception
            self._bridge.laser_off()
            self._bridge.servo(CFG.turret.center_pan, CFG.turret.center_tilt)
        finally:
            self._busy = False

        return event

    def return_home(self):
        """Move turret to center position (call on startup and shutdown)."""
        self._bridge.servo(CFG.turret.center_pan, CFG.turret.center_tilt)

    # ── Elimination sequence ──────────────────────────────────────────────────

    def _execute(self, det: Detection) -> EliminationEvent:
        pan_deg, tilt_deg = self._xfm.to_servo_angles(det.norm_cx, det.norm_cy)

        log.info(
            f"Targeting {det.cls_name} {det.confidence:.0%} "
            f"at ({det.norm_cx:.3f},{det.norm_cy:.3f}) "
            f"→ pan={pan_deg:.1f}° tilt={tilt_deg:.1f}°"
        )

        # ── Step 1: Move turret ────────────────────────────────────────────────
        if not self._bridge.servo(pan_deg, tilt_deg):
            log.error("Servo command failed — aborting elimination")
            return EliminationEvent(
                det.cls_name, det.confidence,
                det.norm_cx, det.norm_cy,
                pan_deg, tilt_deg, fired=False,
            )

        # ── Step 2: Wait for mechanical settle ────────────────────────────────
        time.sleep(CFG.turret.settle_ms / 1000.0)

        # ── Step 3: Fire laser ────────────────────────────────────────────────
        fired = self._bridge.laser_fire(CFG.laser.fire_duration_ms)

        if fired:
            self._last_fire    = time.time()
            self._shots_today += 1
        else:
            log.error("Laser fire command failed")

        # ── Step 4: Wait for laser to complete, then return home ──────────────
        # Firmware will auto-cut laser after fire_duration_ms.
        # We add a small buffer before returning servos to avoid jerking.
        time.sleep(CFG.laser.fire_duration_ms / 1000.0 + 0.08)
        self._bridge.servo(CFG.turret.center_pan, CFG.turret.center_tilt)

        return EliminationEvent(
            det.cls_name, det.confidence,
            det.norm_cx, det.norm_cy,
            pan_deg, tilt_deg, fired=fired,
        )
