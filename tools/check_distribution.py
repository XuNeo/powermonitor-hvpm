"""Verify a wheel ships browser assets and one private SDK, without Qt or old UI."""

import sys
from pathlib import Path
from zipfile import ZipFile

wheels = list(Path(sys.argv[1] if len(sys.argv) > 1 else "dist").glob("*.whl"))
if not wheels:
    raise SystemExit("No wheel found")
for path in wheels:
    with ZipFile(path) as wheel:
        names = wheel.namelist()
        for name in (
            "powermonitor/cli.py",
            "powermonitor/server/static/index.html",
            "powermonitor/_vendor/pymonsoon/LICENSE.txt",
        ):
            if name not in names:
                raise SystemExit(f"{path}: missing {name}")
        if not any(
            n.startswith("powermonitor/server/static/assets/") and n.endswith(".js") for n in names
        ):
            raise SystemExit(f"{path}: missing compiled frontend")
        if any(
            n.startswith(("Monsoon/", "powermonitor/ui/", "powermonitor/hardware_lock"))
            for n in names
        ):
            raise SystemExit(f"{path}: legacy code in wheel")
    print(f"{path.name}: private SDK and web assets verified")
