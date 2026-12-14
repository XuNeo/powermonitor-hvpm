"""Small terminal interface and browser-server entry point."""

import argparse
import json
import math
import sys
from contextlib import redirect_stdout
from pathlib import Path

from .device.hvpm import MAX_VOLTS, Instrument, devices, validate_settings


def positive(value):
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("must be finite and positive")
    return number


def parser():
    root = argparse.ArgumentParser(
        prog="powermonitor", description="HVPM terminal and web instrument"
    )
    sub = root.add_subparsers(dest="command", required=True)
    scan = sub.add_parser("scan", help="list attached instruments")
    scan.add_argument("--json", action="store_true")
    status = sub.add_parser("status", help="read instrument settings")
    output = sub.add_parser("output", help="set main output")
    actions = output.add_subparsers(dest="action", required=True)
    on = actions.add_parser("on", help="enable output at the requested voltage")
    on.add_argument(
        "--voltage", required=True, type=float, help=f"0.80..{MAX_VOLTS:.2f} V, 0.01 V steps"
    )
    off = actions.add_parser("off", help="disable main output")
    live = sub.add_parser("live", help="display current and a terminal waveform; no recording")
    live.add_argument("--interval", type=positive, default=0.2, help="display interval, seconds")
    live.add_argument("--seconds", type=positive, help="duration including initial calibration")
    live.add_argument("--plain", action="store_true", help="numbers only, no waveform")
    for cmd in (status, on, off, live):
        cmd.add_argument("--serial", help="omit when exactly one instrument is attached")
        cmd.add_argument("--json", action="store_true", help="machine-readable stdout")
    serve = sub.add_parser("serve", help="start the browser UI; no automatic acquisition")
    serve.add_argument(
        "--serial", help="omit to auto-connect when exactly one instrument is attached"
    )
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8080)
    serve.add_argument("--data-dir", type=Path, default=Path.cwd())
    serve.add_argument("--no-auth", action="store_true", help="trusted network only; no access key")
    return root


def emit(value, machine):
    if machine:
        print(json.dumps(value, ensure_ascii=False, allow_nan=False))
    elif "devices" in value:
        if not value["devices"]:
            print("No devices found.")
        for device in value["devices"]:
            print(f"{device['serial']}  {device['product']}")
    else:
        for key, item in value.items():
            print(f"{key}: {item}")


def main(argv=None):
    root = parser()
    args = root.parse_args(argv)
    if args.command == "serve":
        if not 1 <= args.port <= 65535:
            root.error("port must be 1..65535")
        from .server.run import serve

        return serve(args)
    if args.command == "output":
        voltage = args.voltage if args.action == "on" else 0
        try:
            validate_settings({"voltage_v": voltage})
            if args.action == "on" and voltage == 0:
                raise ValueError("output on requires at least 0.80 V; use output off for zero")
        except ValueError as exc:
            root.error(str(exc))
    instrument = None
    result = 0
    try:
        with redirect_stdout(sys.stderr):
            if args.command == "scan":
                found = devices()
            else:
                serial = args.serial
                if serial is None:
                    found = devices()
                    if len(found) != 1:
                        raise ValueError(
                            "exactly one instrument required without --serial; use scan"
                        )
                    serial = found[0]["serial"]
                instrument = Instrument(serial)
                config = instrument.connect()
        if args.command == "scan":
            emit({"devices": found}, args.json)
        elif args.command == "status":
            emit(config, args.json)
        elif args.command == "output":
            with redirect_stdout(sys.stderr):
                config = instrument.configure({"voltage_v": voltage})
            emit(config, args.json)
        else:
            from .live import monitor

            result = monitor(instrument, args.interval, args.seconds, args.plain, args.json)
    except KeyboardInterrupt:
        result = 130
    except Exception as exc:
        print(f"powermonitor: {exc}", file=sys.stderr)
        result = 1
    finally:
        if instrument is not None:
            try:
                with redirect_stdout(sys.stderr):
                    instrument.close()
            except Exception as exc:
                print(f"powermonitor: cleanup failed: {exc}", file=sys.stderr)
                result = 1
    return result
