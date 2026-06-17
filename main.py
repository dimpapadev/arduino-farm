#!/usr/bin/env python3
"""
main.py — Laser Farm: main orchestration loop.

Entry point. Starts all subsystems, runs the control loop,
handles shutdown gracefully on SIGINT/SIGTERM.

Usage:
    python main.py
    python main.py --dry-run   # run without hardware (simulation mode)

Setup (first time):
    pip install -r requirements.txt --break-system-packages
    # Edit config.py (serial port, thresholds, model path)
    # Flash laser_farm_controller.ino to Arduino
    # Copy trained YOLOv8n weights to models/best.pt

Run as a service (Phase 8):
    sudo cp laserfarm.service /etc/systemd/system/
    sudo systemctl enable laserfarm
    sudo systemctl start laserfarm
"""

import argparse
import logging
import logging.handlers
import signal
import sys
import time
from pathlib import Path
from typing import Optional

from config import CFG
from arduino_bridge import ArduinoBridge, Telemetry
from vision import VisionPipeline
from watering import WateringController
from pest_control import PestController


# ─── Logging ──────────────────────────────────────────────────────────────────

def setup_logging():
    CFG.log_dir.mkdir(parents=True, exist_ok=True)
    CFG.data_dir.mkdir(parents=True, exist_ok=True)

    fmt     = "%(asctime)s %(levelname)-8s [%(name)-22s] %(message)s"
    datefmt = "%Y-%m-%d %H:%M:%S"

    file_handler = logging.handlers.RotatingFileHandler(
        CFG.log_dir / "farm.log",
        maxBytes=5_000_000,
        backupCount=10,
        encoding="utf-8",
    )
    file_handler.setFormatter(logging.Formatter(fmt, datefmt))

    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(logging.Formatter(fmt, datefmt))

    root = logging.getLogger()
    root.setLevel(getattr(logging, CFG.log_level.upper(), logging.INFO))
    root.addHandler(file_handler)
    root.addHandler(console_handler)

    # Quiet down noisy library loggers
    for noisy in ("ultralytics", "picamera2", "libcamera"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


# ─── Main system class ────────────────────────────────────────────────────────

class FarmSystem:
    """
    Top-level coordinator.

    Lifecycle:
        farm = FarmSystem()
        farm.start()   # returns True on success
        farm.run()     # blocks until stop() called
        farm.stop()    # safe shutdown
    """

    STATUS_LOG_INTERVAL_S = 30.0    # how often to log a one-line system status

    def __init__(self, dry_run: bool = False):
        self._log      = logging.getLogger("farm.main")
        self._running  = False
        self._stopped  = False   # idempotency guard for stop()
        self._dry_run  = dry_run

        self._bridge:   Optional[ArduinoBridge]      = None
        self._vision:   Optional[VisionPipeline]     = None
        self._watering: Optional[WateringController] = None
        self._pest:     Optional[PestController]     = None

        self._last_water_check  = 0.0
        self._last_status_log   = 0.0
        self._session_start     = time.time()
        self._tick_count        = 0

    # ── Startup ───────────────────────────────────────────────────────────────

    def start(self) -> bool:
        self._log.info("╔══════════════════════════════════╗")
        self._log.info("║     LASER FARM  STARTING UP      ║")
        self._log.info("╚══════════════════════════════════╝")

        # 1. Arduino bridge
        if self._dry_run:
            from dry_run import MockArduinoBridge
            self._bridge = MockArduinoBridge()
        else:
            self._bridge = ArduinoBridge()
        self._bridge.on_telemetry(self._on_telemetry)
        self._bridge.on_event(self._on_arduino_event)

        if not self._bridge.connect():
            self._log.critical("Cannot connect to Arduino — check cable and port in config.py")
            return False

        tele = self._bridge.telemetry
        if tele.estop:
            self._log.critical(
                "E-STOP is active on startup.\n"
                "  → Clear the hardware button, then call bridge.reset_estop() or restart."
            )
            self._bridge.disconnect()
            return False

        # 2. Vision pipeline
        if self._dry_run:
            from dry_run import MockVisionPipeline
            self._vision = MockVisionPipeline()
        else:
            self._vision = VisionPipeline()
        if not self._vision.start():
            self._log.critical(
                "Vision pipeline failed.\n"
                "  → Check camera connection and model path in config.py"
            )
            self._bridge.disconnect()
            return False

        # 3. Controllers
        self._watering = WateringController(self._bridge)
        self._pest     = PestController(self._bridge)

        # Return turret to home position on start
        self._pest.return_home()

        self._running = True
        self._log.info("All subsystems online ✓")
        return True

    # ── Shutdown ──────────────────────────────────────────────────────────────

    def stop(self):
        if self._stopped:
            return
        self._stopped = True

        self._log.info("Shutting down...")
        self._running = False

        # Cut all outputs before closing serial
        if self._bridge and self._bridge.is_connected():
            try:
                self._bridge.pump(on=False)
                self._bridge.laser_off()
                self._bridge.servo(CFG.turret.center_pan, CFG.turret.center_tilt)
            except Exception as exc:
                self._log.error(f"Shutdown safety commands failed: {exc}")
            finally:
                self._bridge.disconnect()

        if self._vision:
            self._vision.stop()

        uptime = time.time() - self._session_start
        shots  = self._pest.shots_today if self._pest else 0
        water  = self._watering.daily_runtime_s if self._watering else 0

        self._log.info(
            f"╔══════════════════════════════════╗\n"
            f"  Session summary\n"
            f"  Uptime:        {uptime:.0f}s\n"
            f"  Ticks:         {self._tick_count}\n"
            f"  Pest shots:    {shots}\n"
            f"  Pump runtime:  {water:.0f}s\n"
            f"╚══════════════════════════════════╝"
        )

    # ── Main control loop ─────────────────────────────────────────────────────

    def run(self):
        """Block until stop() is called. Run in main thread."""
        self._log.info("Entering main control loop (Ctrl+C to stop)")
        while self._running:
            try:
                self._tick()
                time.sleep(0.25)    # 4 Hz control loop
            except KeyboardInterrupt:
                self._log.info("KeyboardInterrupt — stopping")
                break
            except Exception as exc:
                self._log.error(f"Main loop error: {exc}", exc_info=True)
                time.sleep(2.0)     # brief pause before retry

    def _tick(self):
        self._tick_count += 1
        now  = time.time()

        # ── Guard: reconnect if bridge dropped ────────────────────────────────
        if not self._bridge.is_connected():
            self._log.error("Arduino bridge disconnected — attempting reconnect")
            if not self._bridge.reconnect():
                self._log.critical("Reconnect failed — stopping system")
                self._running = False
            return

        tele = self._bridge.telemetry

        # ── Guard: stale telemetry ────────────────────────────────────────────
        if tele.is_stale:
            self._log.warning(f"Telemetry stale ({tele.age_s:.0f}s) — Arduino may be unresponsive")

        # ── Watering ──────────────────────────────────────────────────────────
        if now - self._last_water_check >= CFG.watering.check_interval_s:
            self._last_water_check = now
            status = self._watering.update(tele.moisture_pct, tele.estop)
            self._log.debug(f"Watering: {status}")

        # ── Pest control ──────────────────────────────────────────────────────
        if (self._pest
                and not self._pest.in_cooldown
                and not self._pest.is_busy
                and not tele.estop):

            detections = self._vision.latest_detections
            if detections:
                # Target highest-confidence detection
                best = max(detections, key=lambda d: d.confidence)
                self._log.info(f"Processing detection: {best}")

                event = self._pest.process(best, tele.estop)
                if event and event.fired:
                    # Clear so we don't re-target the same detection
                    self._vision.clear_detections()

        # ── Periodic status log ───────────────────────────────────────────────
        if now - self._last_status_log >= self.STATUS_LOG_INTERVAL_S:
            self._last_status_log = now
            self._log.info(
                f"STATUS │ moisture={tele.moisture_pct:.1f}% "
                f"│ temp={tele.temp_c:.1f}°C "
                f"│ pump={'ON' if tele.pump else 'off'} "
                f"│ estop={'⚠ YES' if tele.estop else 'no'} "
                f"│ shots={self._pest.shots_today if self._pest else 0} "
                f"│ vision={self._vision.fps:.1f}fps"
            )

    # ── Hardware event callbacks ──────────────────────────────────────────────

    def _on_telemetry(self, tele: Telemetry):
        """Called on every telemetry packet from Arduino (background thread)."""
        # Nothing needed here — _tick() reads bridge.telemetry directly.
        # This hook is available for MQTT publishing (Phase 8).
        pass

    def _on_arduino_event(self, event: str, msg: dict):
        """Handle hardware events from the Arduino firmware."""
        if event in ("estop_triggered", "estop"):
            self._log.critical("HARDWARE E-STOP TRIGGERED — all outputs cut by Arduino")

        elif event == "watchdog_safestop":
            self._log.error(
                "Arduino WATCHDOG fired — it stopped all outputs because "
                "the Pi was silent for too long. Check the serial connection."
            )

        elif event == "pump_timeout_safestop":
            self._log.error(
                f"Arduino cut the pump after hitting its MAX_PUMP_MS limit. "
                "Check for a stuck relay or flow obstruction."
            )

        elif event == "laser_auto_off":
            self._log.debug("Laser auto-off (firmware duration cap)")

        elif event in ("pump_on", "pump_off", "laser_fire", "estop_cleared"):
            self._log.info(f"Arduino hardware event: {event}")

        else:
            self._log.debug(f"Arduino event: {event}")


# ─── Entry point ──────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Laser Farm controller")
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Run in simulation mode without physical Arduino or camera"
    )
    args = parser.parse_args()

    setup_logging()
    log = logging.getLogger("farm.main")

    if args.dry_run:
        log.info("DRY-RUN mode — using simulated hardware")

    farm = FarmSystem(dry_run=args.dry_run)

    # Graceful shutdown on SIGTERM (systemd) and SIGINT (Ctrl+C).
    # farm.stop() is idempotent — the finally block below is safe even if
    # the signal handler fires first and calls stop() before sys.exit().
    def _shutdown(signum, frame):
        log.info(f"Signal {signum} received — initiating shutdown")
        farm.stop()
        sys.exit(0)

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT,  _shutdown)

    if not farm.start():
        log.critical("Startup failed — see errors above")
        sys.exit(1)

    try:
        farm.run()
    finally:
        farm.stop()


if __name__ == "__main__":
    main()
