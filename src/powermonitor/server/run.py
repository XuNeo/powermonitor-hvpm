"""HTTP process startup; importing this module does not touch USB."""

import ipaddress
import secrets
import sys

from ..device.hvpm import MAX_VOLTS


def serve(args):
    import uvicorn

    from .app import create_app

    try:
        local = ipaddress.ip_address(args.host).is_loopback
    except ValueError:
        local = args.host == "localhost"
    token = None if local or args.no_auth else secrets.token_urlsafe(24)
    if token:
        print(f"powermonitor: access key: {token}", file=sys.stderr)
    if args.no_auth:
        print(
            "powermonitor: WARNING authentication disabled; trusted networks only", file=sys.stderr
        )
    print(
        f"powermonitor: data directory: {args.data_dir.resolve()}; output limit: {MAX_VOLTS:.1f} V",
        file=sys.stderr,
    )
    uvicorn.run(
        create_app(args.data_dir, args.serial, token),
        host=args.host,
        port=args.port,
        workers=1,
        access_log=False,
        ws_max_size=8192,
        ws_max_queue=1,
    )
    return 0
