"""
watering.py — Soil moisture-based irrigation controller.

Enforces:
  - Dry/wet threshold hysteresis (avoids rapid pump cycling)
  - Minimum interval between watering runs
  - Maximum total pump runtime per day (safety cap)
  - E-STOP awareness: never runs pump if estop is active
"""

import logging
import time
from datetime import date
from typing import Optional

from config import CFG
from arduino_bridge import ArduinoBridge

log = logging.getLogger(__name__)


class WateringController:
    """
    State machine for irrigation control.

    States:
      IDLE      — monitoring moisture, pump off
      PUMPING   — pump active, accumulating runtime
      COOLDOWN  — pump recently ran, waiting before next allowed cycle

    Call update(moisture_pct, estop) periodically (every check_interval_s).
    """

    def __init__(self, bridge: ArduinoBridge):
        self._bridge       = bridge
        self._pumping      = False
        self._pump_start:   Optional[float] = None
        self._last_stop:    float = 0.0
        self._daily_s:      float = 0.0
        self._daily_cycles: int   = 0
        self._day:          date  = date.today()
        self._total_pump_s: float = 0.0    # session total (for status reporting)

    # ── Public interface ──────────────────────────────────────────────────────

    def update(self, moisture_pct: float, estop: bool) -> str:
        """
        Evaluate current moisture and control pump accordingly.
        Returns a one-line status string.
        Call this every CFG.watering.check_interval_s seconds.
        """
        self._reset_daily_if_needed()
        cfg = CFG.watering
        now = time.time()

        # E-STOP takes absolute priority
        if estop:
            if self._pumping:
                self._record_pump_stop()
            return "SKIP — E-STOP active"

        # Daily runtime cap
        if self._daily_s >= cfg.max_daily_s:
            if self._pumping:
                return self._stop_pump()
            return f"SKIP — daily cap {cfg.max_daily_s:.0f}s reached ({self._daily_s:.0f}s used)"

        # Cooldown check (only applies when pump is off)
        if not self._pumping and self._last_stop > 0:
            remaining = cfg.min_interval_s - (now - self._last_stop)
            if remaining > 0:
                return f"IDLE — cooldown {remaining:.0f}s"

        # Accumulate runtime tick (called once per check interval)
        if self._pumping and self._pump_start:
            elapsed = now - self._pump_start
            self._daily_s        += elapsed
            self._total_pump_s   += elapsed
            self._pump_start      = now     # reset for next tick

        # State transitions
        if moisture_pct < cfg.dry_pct and not self._pumping:
            return self._start_pump(moisture_pct)

        if moisture_pct >= cfg.wet_pct and self._pumping:
            return self._stop_pump()

        if self._pumping:
            elapsed = now - (self._pump_start or now)
            return (
                f"PUMPING — {moisture_pct:.1f}% moisture | "
                f"running {elapsed:.0f}s | daily {self._daily_s:.0f}s/{cfg.max_daily_s:.0f}s"
            )

        return f"IDLE — moisture {moisture_pct:.1f}%"

    # ── Internal state transitions ────────────────────────────────────────────

    def _start_pump(self, moisture: float) -> str:
        if self._bridge.pump(on=True):
            self._pumping       = True
            self._pump_start    = time.time()
            self._daily_cycles += 1
            log.info(
                f"Pump ON — moisture {moisture:.1f}% < threshold {CFG.watering.dry_pct}% "
                f"(cycle #{self._daily_cycles} today)"
            )
            return f"PUMP ON — {moisture:.1f}% below dry threshold"
        else:
            log.error("Pump ON command failed")
            return "ERROR — pump ON command rejected by Arduino"

    def _stop_pump(self) -> str:
        success = self._bridge.pump(on=False)
        if not success:
            log.error("Pump OFF command failed — retrying once")
            time.sleep(0.5)
            success = self._bridge.pump(on=False)

        self._record_pump_stop()

        if success:
            log.info(
                f"Pump OFF — daily runtime {self._daily_s:.0f}s | "
                f"session total {self._total_pump_s:.0f}s"
            )
            return f"PUMP OFF — target moisture reached"
        else:
            log.critical("Pump OFF command failed twice — hardware issue?")
            return "ERROR — pump OFF failed (check relay)"

    def _record_pump_stop(self):
        """Update state when pump stops (regardless of success)."""
        self._pumping     = False
        self._last_stop   = time.time()
        self._pump_start  = None

    def _reset_daily_if_needed(self):
        today = date.today()
        if today != self._day:
            log.info(
                f"New day — resetting daily counters "
                f"(yesterday: {self._daily_s:.0f}s pump, {self._daily_cycles} cycles)"
            )
            self._daily_s      = 0.0
            self._daily_cycles = 0
            self._day          = today

    # ── Properties ────────────────────────────────────────────────────────────

    @property
    def is_pumping(self) -> bool:
        return self._pumping

    @property
    def daily_runtime_s(self) -> float:
        return self._daily_s

    @property
    def daily_cycles(self) -> int:
        return self._daily_cycles
