"""
arduino_bridge.py — Thread-safe serial bridge to the Arduino firmware.

A background reader thread receives JSON lines from the Arduino and:
  - Updates a Telemetry object on every "data" message
  - Fires registered callbacks for events
  - Handles acks for commands sent from the main thread

All public command methods block until an ack is received (or timeout).
The Telemetry property is always readable from any thread (lock-protected).
"""

import json
import logging
import queue
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

import serial

from config import CFG

log = logging.getLogger(__name__)


# ─── Data types ──────────────────────────────────────────────────────────────

@dataclass
class Telemetry:
    moisture_pct: float = 0.0
    temp_c: float       = 0.0
    pump: bool          = False
    laser: bool         = False
    pan: float          = 90.0
    tilt: float         = 90.0
    estop: bool         = False
    uptime_s: int       = 0
    rx_time: float      = 0.0       # time.time() when this was received

    @property
    def age_s(self) -> float:
        return time.time() - self.rx_time if self.rx_time else 999.0

    @property
    def is_stale(self) -> bool:
        return self.age_s > 5.0

    @classmethod
    def from_dict(cls, d: Dict) -> "Telemetry":
        t = cls()
        t.moisture_pct = float(d.get("moisture", 0))
        t.temp_c       = float(d.get("temp_c",  0))
        t.pump         = bool(d.get("pump",  False))
        t.laser        = bool(d.get("laser", False))
        t.pan          = float(d.get("pan",  90))
        t.tilt         = float(d.get("tilt", 90))
        t.estop        = bool(d.get("estop", False))
        t.uptime_s     = int(d.get("uptime_s", 0))
        t.rx_time      = time.time()
        return t


# ─── Bridge ──────────────────────────────────────────────────────────────────

class ArduinoBridge:
    """
    Manages the serial connection to the Arduino firmware.

    Usage:
        bridge = ArduinoBridge()
        bridge.on_telemetry(my_callback)
        bridge.on_event(my_event_handler)
        if bridge.connect():
            bridge.pump(on=True)
            tele = bridge.telemetry
            bridge.disconnect()
    """

    PING_INTERVAL_S  = 5.0    # keepalive ping interval
    CONNECT_TIMEOUT  = 12.0   # seconds to wait for first telemetry on connect
    ACK_TIMEOUT      = 2.5    # seconds to wait for command ack
    RECONNECT_DELAY_S = 5.0   # wait between reconnect attempts
    MAX_READ_BUF     = 2048   # discard input buffer if it grows this large without a newline

    def __init__(self):
        self._serial:  Optional[serial.Serial] = None
        self._lock     = threading.Lock()          # guards _serial writes
        self._tele_lock = threading.Lock()         # guards _telemetry
        self._reader:  Optional[threading.Thread] = None
        self._running  = False

        self._telemetry     = Telemetry()
        self._tele_cbs:  List[Callable[[Telemetry], None]] = []
        self._event_cbs: List[Callable[[str, Dict], None]] = []

        self._ack_event = threading.Event()
        self._last_ack: Optional[Dict] = None
        self._last_ping = 0.0

    # ── Connection ─────────────────────────────────────────────────────────────

    def connect(self) -> bool:
        """
        Open serial port and wait for Arduino to send its first telemetry frame.
        Returns True on success.
        """
        cfg = CFG.serial
        for attempt in range(cfg.max_retries):
            try:
                log.info(f"Connecting to Arduino on {cfg.port} (attempt {attempt+1})")
                self._serial = serial.Serial(
                    port=cfg.port, baudrate=cfg.baud,
                    timeout=cfg.timeout, write_timeout=1.0,
                )
                # Arduino resets on DTR toggle — give it time to boot
                time.sleep(2.2)
                self._running = True
                self._reader = threading.Thread(
                    target=self._read_loop, daemon=True, name="arduino-reader"
                )
                self._reader.start()

                if self._wait_for_telemetry():
                    tele = self.telemetry
                    log.info(
                        f"Arduino online — uptime {tele.uptime_s}s | "
                        f"estop={tele.estop} | moisture={tele.moisture_pct:.1f}%"
                    )
                    return True

                log.warning("Timed out waiting for telemetry")
                self._cleanup()

            except serial.SerialException as exc:
                log.warning(f"Serial error: {exc}")

            time.sleep(cfg.retry_delay)

        log.error(f"Failed to connect after {cfg.max_retries} attempts")
        return False

    def disconnect(self):
        """Close the serial connection cleanly."""
        self._running = False
        self._cleanup()
        log.info("Arduino bridge disconnected")

    def is_connected(self) -> bool:
        return bool(self._serial and self._serial.is_open and self._running)

    def reconnect(self) -> bool:
        """Attempt to reconnect after a serial drop. Safe to call when already disconnected."""
        log.warning("Reconnecting to Arduino...")
        self._cleanup()
        time.sleep(self.RECONNECT_DELAY_S)
        return self.connect()

    def _cleanup(self):
        self._running = False
        try:
            if self._serial and self._serial.is_open:
                self._serial.close()
        except Exception:
            pass

    def _wait_for_telemetry(self) -> bool:
        deadline = time.time() + self.CONNECT_TIMEOUT
        while time.time() < deadline:
            with self._tele_lock:
                if self._telemetry.rx_time > 0:
                    return True
            time.sleep(0.1)
        return False

    # ── Background reader ──────────────────────────────────────────────────────

    def _read_loop(self):
        buf = b""
        while self._running:
            try:
                if not (self._serial and self._serial.is_open):
                    time.sleep(0.5)
                    continue

                chunk = self._serial.read(self._serial.in_waiting or 1)
                if chunk:
                    buf += chunk
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        raw = line.decode("utf-8", errors="ignore").strip()
                        if raw:
                            self._dispatch(raw)

                    # Guard against unbounded buffer growth (e.g. firmware sending garbage)
                    if len(buf) > self.MAX_READ_BUF:
                        log.warning(
                            f"Serial input buffer overflow ({len(buf)}B without newline) — discarding"
                        )
                        buf = b""

                self._maybe_ping()
                time.sleep(0.005)

            except serial.SerialException as exc:
                log.error(f"Serial read error: {exc}")
                self._running = False
                break
            except Exception as exc:
                log.warning(f"Reader loop error: {exc}", exc_info=True)

    def _dispatch(self, raw: str):
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError:
            log.debug(f"Non-JSON from Arduino: {raw!r}")
            return

        t = msg.get("t", "")

        if t == "data":
            tele = Telemetry.from_dict(msg)
            with self._tele_lock:
                self._telemetry = tele
            for cb in self._tele_cbs:
                try:
                    cb(tele)
                except Exception as exc:
                    log.warning(f"Telemetry callback error: {exc}")

        elif t == "ack":
            self._last_ack = msg
            self._ack_event.set()

        elif t == "event":
            event_name = msg.get("event", "unknown")
            log.info(f"Arduino event: {event_name}")
            for cb in self._event_cbs:
                try:
                    cb(event_name, msg)
                except Exception as exc:
                    log.warning(f"Event callback error: {exc}")

        elif t == "ready":
            log.info(f"Arduino firmware ready: {msg.get('fw')} | caps: {msg.get('caps')}")

        elif t == "pong":
            log.debug("Pong received")

        elif t == "error":
            log.warning(f"Arduino error: {msg.get('msg')}")

        else:
            log.debug(f"Unknown message type '{t}': {msg}")

    def _maybe_ping(self):
        if time.time() - self._last_ping > self.PING_INTERVAL_S:
            self._send_raw({"cmd": "ping"})
            self._last_ping = time.time()

    # ── Serial write ───────────────────────────────────────────────────────────

    def _send_raw(self, payload: Dict) -> bool:
        if not self.is_connected():
            log.error("Send failed: not connected")
            return False
        try:
            line = json.dumps(payload, separators=(",", ":")) + "\n"
            with self._lock:
                self._serial.write(line.encode("utf-8"))
                self._serial.flush()
            return True
        except serial.SerialException as exc:
            log.error(f"Serial write error: {exc}")
            return False

    def _cmd(self, payload: Dict, timeout: float = None) -> bool:
        """
        Send a command and block until the correct ack arrives (or timeout).

        Verifies the ack's 'cmd' field matches what was sent so that a late ack
        from a previously timed-out command cannot be mistaken for a fresh one.
        """
        if timeout is None:
            timeout = self.ACK_TIMEOUT
        expected_cmd = payload.get("cmd")
        self._ack_event.clear()
        self._last_ack = None
        if not self._send_raw(payload):
            return False
        deadline = time.time() + timeout
        while True:
            remaining = deadline - time.time()
            if remaining <= 0:
                log.warning(f"Timeout waiting for ack on command '{expected_cmd}'")
                return False
            if not self._ack_event.wait(remaining):
                log.warning(f"Timeout waiting for ack on command '{expected_cmd}'")
                return False
            self._ack_event.clear()
            ack = self._last_ack or {}
            if ack.get("cmd") == expected_cmd:
                ok = bool(ack.get("ok", False))
                if not ok:
                    log.warning(f"Command {expected_cmd} NACK — {ack.get('msg', 'no reason')}")
                return ok
            # Ack is for a different (previously timed-out) command — discard and keep waiting
            log.debug(
                f"Discarding stale ack for '{ack.get('cmd')}' while waiting for '{expected_cmd}'"
            )

    # ── Public command API ─────────────────────────────────────────────────────

    def pump(self, on: bool) -> bool:
        """Turn water pump on or off. Returns True if Arduino acknowledged."""
        log.info(f"Pump → {'ON' if on else 'OFF'}")
        return self._cmd({"cmd": "pump", "on": on})

    def servo(self, pan: float, tilt: float) -> bool:
        """Move pan/tilt servos. pan and tilt in degrees (hardware clamped)."""
        log.debug(f"Servo → pan={pan:.1f}° tilt={tilt:.1f}°")
        return self._cmd({"cmd": "servo", "pan": round(pan, 2), "tilt": round(tilt, 2)})

    def laser_fire(self, duration_ms: int) -> bool:
        """Fire laser for duration_ms milliseconds. Arduino hard-caps at 300ms."""
        log.info(f"Laser fire → {duration_ms}ms")
        return self._cmd({"cmd": "laser", "on": True, "ms": int(duration_ms)})

    def laser_off(self) -> bool:
        """Immediately stop laser output."""
        return self._cmd({"cmd": "laser", "on": False})

    def estop(self) -> bool:
        """Send software emergency stop. Does NOT require ack — fire-and-forget."""
        log.critical("SOFTWARE E-STOP SENT TO ARDUINO")
        return self._send_raw({"cmd": "estop"})

    def reset_estop(self) -> bool:
        """Clear E-STOP state (only succeeds if hardware button is released)."""
        log.info("Requesting E-STOP reset")
        return self._cmd({"cmd": "reset_estop"})

    # ── Callbacks & Properties ─────────────────────────────────────────────────

    def on_telemetry(self, cb: Callable[[Telemetry], None]):
        """Register a callback that fires on every telemetry packet received."""
        self._tele_cbs.append(cb)

    def on_event(self, cb: Callable[[str, Dict], None]):
        """Register a callback for Arduino hardware events (estop, pump_on, etc.)."""
        self._event_cbs.append(cb)

    @property
    def telemetry(self) -> Telemetry:
        with self._tele_lock:
            return self._telemetry
