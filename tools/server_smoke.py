"""Offline installed-wheel smoke. Mock discovery to avoid all USB access."""

import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

http = urllib.request.build_opener(urllib.request.ProxyHandler({}))
with socket.socket() as probe:
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
with tempfile.TemporaryDirectory() as directory:
    process = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "from unittest.mock import patch; from powermonitor.cli import main; "
            "patch('powermonitor.server.owner.devices', return_value=[]).start(); "
            "raise SystemExit(main())",
            "serve",
            "--port",
            str(port),
            "--data-dir",
            directory,
        ],
        stdout=subprocess.DEVNULL,
    )
    try:
        for _ in range(100):
            if process.poll() is not None:
                raise RuntimeError("server exited")
            try:
                with http.open(f"http://127.0.0.1:{port}/", timeout=1) as response:
                    html = response.read().decode()
                if '<div id="root">' not in html:
                    raise RuntimeError("frontend not packaged")
                break
            except urllib.error.HTTPError:
                raise
            except OSError:
                time.sleep(0.1)
        else:
            raise RuntimeError("server did not start")
        print("Offline installed web UI: PASS")
    finally:
        process.terminate()
        process.wait(timeout=20)
