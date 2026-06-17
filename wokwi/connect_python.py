"""
connect_python.py — Bridge between the Python stack and Wokwi simulation.

Wokwi exposes the simulated Arduino's serial port as a real virtual COM port
when you run via the VS Code extension. This script finds that port and points
the Python stack at it so the real main.py talks to the simulated hardware.

Usage (after starting the Wokwi simulator in VS Code):
    python wokwi/connect_python.py

What it does:
    1. Scans COM ports for one that looks like a Wokwi virtual port
    2. Prints the port name
    3. Launches main.py with that port patched into config.py
       (or you can just copy-paste the port into config.py yourself)

On Linux/Mac the virtual port appears as /dev/pts/N — run:
    ls /dev/pts/
before and after starting the simulator to find the new entry.
"""

import sys
import subprocess

try:
    import serial.tools.list_ports
except ImportError:
    print("pyserial not installed — run: pip install pyserial")
    sys.exit(1)


def find_wokwi_port():
    """Return the most likely Wokwi virtual serial port, or None."""
    candidates = []
    for port in serial.tools.list_ports.comports():
        desc = (port.description or "").lower()
        mfr  = (port.manufacturer or "").lower()
        # Wokwi virtual ports show up as USB CDC devices on Windows
        if any(k in desc for k in ("wokwi", "arduino", "usb serial", "cdc")):
            candidates.append(port)
    return candidates


def main():
    ports = find_wokwi_port()

    if not ports:
        print(
            "\nNo Wokwi/Arduino virtual port found.\n"
            "\nMake sure:\n"
            "  1. The Wokwi VS Code extension is installed\n"
            "  2. The simulator is running (F1 → 'Wokwi: Start Simulator')\n"
            "  3. The firmware compiled successfully\n"
            "\nThen re-run this script, or check Device Manager (Windows)\n"
            "/ ls /dev/pts (Linux) for the new virtual port and set it\n"
            "manually in config.py → SerialCfg.port\n"
        )
        sys.exit(1)

    print("\nFound virtual serial port(s):")
    for i, p in enumerate(ports):
        print(f"  [{i}] {p.device:12s}  {p.description}")

    choice = 0
    if len(ports) > 1:
        choice = int(input("\nSelect port number: ").strip())

    port = ports[choice].device
    print(f"\nSelected: {port}")
    print(f"\nTo use it, either:")
    print(f"  A) Edit config.py → SerialCfg.port = \"{port}\"")
    print(f"  B) Run:  python main.py  (after editing config.py)")
    print(f"\nOr run the Python stack directly against Wokwi now? [y/N] ", end="")

    if input().strip().lower() == "y":
        # Patch the port in config and launch main.py
        import os, importlib, sys as _sys
        _sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

        import config
        config.CFG.serial.port = port
        print(f"\nLaunching main.py with port={port} ...\n")

        import main
        main.main()


if __name__ == "__main__":
    main()
