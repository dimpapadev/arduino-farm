"""
serial_test.py — Interactive command shell for the Wokwi simulation.

Connects to the Arduino (real or Wokwi virtual) over serial and lets you
send commands by typing shortcuts.  The background thread prints every JSON
line the Arduino sends so you can see telemetry, acks, and events in real time.

Usage:
    python wokwi/serial_test.py              # auto-detect port
    python wokwi/serial_test.py COM5         # explicit port
    python wokwi/serial_test.py /dev/pts/3   # Linux Wokwi virtual port

Commands (type at the prompt):
    laser [ms]     — fire laser for <ms> milliseconds (default 200, max 300)
    laser off      — turn laser off immediately
    pump on        — turn pump on
    pump off       — turn pump off
    servo <pan> <tilt>  — move pan/tilt servos (degrees, 0-180)
    home           — return servos to 90/90
    estop          — trigger software E-STOP
    reset          — clear E-STOP (button must be released first)
    ping           — send ping, expect pong
    help           — show this list
    q / quit       — exit
"""

import json
import sys
import threading
import time

try:
    import serial
    import serial.tools.list_ports
except ImportError:
    print("pyserial not installed — run:  pip install pyserial")
    sys.exit(1)

BAUD = 115200
TIMEOUT = 0.1


# ── port detection ────────────────────────────────────────────────────────────

def _find_port():
    candidates = []
    for p in serial.tools.list_ports.comports():
        desc = (p.description or "").lower()
        mfr  = (p.manufacturer or "").lower()
        if any(k in desc or k in mfr for k in ("wokwi", "arduino", "usb serial", "cdc", "ch340", "cp210")):
            candidates.append(p)
    return candidates


def pick_port(argv):
    if len(argv) > 1:
        return argv[1]

    candidates = _find_port()
    if not candidates:
        print(
            "\nNo Arduino/Wokwi port found automatically.\n"
            "Make sure the Wokwi simulator is running, then either:\n"
            "  • Pass the port as an argument:  python serial_test.py COM5\n"
            "  • Check Device Manager (Windows) or  ls /dev/pts  (Linux)\n"
        )
        sys.exit(1)

    if len(candidates) == 1:
        port = candidates[0].device
        print(f"Auto-detected port: {port}  ({candidates[0].description})")
        return port

    print("\nMultiple ports found:")
    for i, p in enumerate(candidates):
        print(f"  [{i}] {p.device:12s}  {p.description}")
    idx = int(input("Select [0]: ").strip() or "0")
    return candidates[idx].device


# ── background reader ─────────────────────────────────────────────────────────

def _reader(ser, stop_ev):
    buf = b""
    while not stop_ev.is_set():
        try:
            chunk = ser.read(256)
        except serial.SerialException:
            print("\n[serial] connection lost")
            stop_ev.set()
            break
        if not chunk:
            continue
        buf += chunk
        while b"\n" in buf:
            line, buf = buf.split(b"\n", 1)
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                _pretty_print(obj)
            except json.JSONDecodeError:
                print(f"[raw] {line.decode(errors='replace')}")


def _pretty_print(obj):
    t = obj.get("t", "")
    if t == "data":
        m  = obj.get("moisture", "?")
        tc = obj.get("temp_c", "?")
        p  = "ON " if obj.get("pump") else "off"
        l  = "ON " if obj.get("laser") else "off"
        es = " *** E-STOP ***" if obj.get("estop") else ""
        pan  = obj.get("pan", "?")
        tilt = obj.get("tilt", "?")
        print(
            f"\r[data] moisture={float(m):5.1f}%  temp={float(tc):5.1f}°C  "
            f"pump={p}  laser={l}  pan={pan}  tilt={tilt}{es}"
        )
    elif t == "ack":
        ok  = "OK" if obj.get("ok") else "FAIL"
        msg = f"  ({obj['msg']})" if "msg" in obj else ""
        print(f"\r[ack]  {obj.get('cmd','?')} → {ok}{msg}")
    elif t == "event":
        print(f"\r[event] {obj.get('event','?')}  @ {obj.get('ms','?')}ms")
    elif t == "ready":
        print(f"\r[ready] firmware {obj.get('fw','?')}  caps: {obj.get('caps','?')}")
    elif t == "pong":
        print("\r[pong] Arduino is alive")
    elif t == "error":
        print(f"\r[ERROR] {obj.get('msg','?')}")
    else:
        print(f"\r[json] {json.dumps(obj)}")
    # re-draw prompt
    print("cmd> ", end="", flush=True)


# ── command builder ───────────────────────────────────────────────────────────

def _send(ser, payload):
    line = json.dumps(payload) + "\n"
    ser.write(line.encode())


def parse_and_send(ser, text):
    parts = text.strip().split()
    if not parts:
        return True

    cmd = parts[0].lower()

    if cmd in ("q", "quit", "exit"):
        return False

    if cmd == "help":
        print(__doc__)
        return True

    if cmd == "laser":
        if len(parts) >= 2 and parts[1].lower() == "off":
            _send(ser, {"cmd": "laser", "on": False})
        else:
            ms = int(parts[1]) if len(parts) >= 2 else 200
            ms = max(1, min(ms, 300))
            _send(ser, {"cmd": "laser", "on": True, "ms": ms})

    elif cmd == "pump":
        if len(parts) < 2:
            print("Usage: pump on | pump off")
        else:
            on = parts[1].lower() == "on"
            _send(ser, {"cmd": "pump", "on": on})

    elif cmd == "servo":
        if len(parts) < 3:
            print("Usage: servo <pan_deg> <tilt_deg>")
        else:
            pan  = float(parts[1])
            tilt = float(parts[2])
            _send(ser, {"cmd": "servo", "pan": pan, "tilt": tilt})

    elif cmd == "home":
        _send(ser, {"cmd": "servo", "pan": 90, "tilt": 90})

    elif cmd == "estop":
        _send(ser, {"cmd": "estop"})

    elif cmd == "reset":
        _send(ser, {"cmd": "reset_estop"})

    elif cmd == "ping":
        _send(ser, {"cmd": "ping"})

    else:
        print(f"Unknown command '{cmd}' — type 'help' for the list")

    return True


# ── main ──────────────────────────────────────────────────────────────────────

def main():
    port = pick_port(sys.argv)

    print(f"\nConnecting to {port} at {BAUD} baud...")
    try:
        ser = serial.Serial(port, BAUD, timeout=TIMEOUT)
    except serial.SerialException as e:
        print(f"Failed to open {port}: {e}")
        sys.exit(1)

    time.sleep(0.5)  # let Arduino reset after DTR toggle
    ser.reset_input_buffer()

    stop_ev = threading.Event()
    t = threading.Thread(target=_reader, args=(ser, stop_ev), daemon=True)
    t.start()

    print("Connected. Type 'help' for commands, 'q' to quit.\n")
    print("Tip: turn the potentiometer in Wokwi to change moisture.")
    print("     The red LED (D11) lights up when laser fires.\n")

    try:
        while not stop_ev.is_set():
            try:
                print("cmd> ", end="", flush=True)
                text = input()
            except EOFError:
                break
            if not parse_and_send(ser, text):
                break
    except KeyboardInterrupt:
        pass
    finally:
        stop_ev.set()
        ser.close()
        print("\nDisconnected.")


if __name__ == "__main__":
    main()
