"""Run hardware-free Python validation from any working directory."""

import subprocess
import sys
from pathlib import Path


def main():
    root = Path(__file__).resolve().parents[1]
    for args in (
        ["-m", "ruff", "check", "src", "tests", "tools", "setup.py"],
        ["-W", "error", "-m", "unittest", "discover", "-s", "tests", "-q"],
    ):
        result = subprocess.run([sys.executable, *args], cwd=root, check=False)
        if result.returncode:
            return result.returncode
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
