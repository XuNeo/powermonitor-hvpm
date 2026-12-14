"""Ship built browser assets; Node is needed only when building releases."""

import shutil
from pathlib import Path

from setuptools import setup
from setuptools.command.build_py import build_py


class BuildUI(build_py):
    def run(self):
        assets = Path(__file__).parent / "frontends/dist"
        if not (assets / "index.html").is_file():
            raise RuntimeError(
                "Build the web UI first: npm --prefix frontends ci && "
                "npm --prefix frontends run build"
            )
        # Do not ship stale modules left by the former desktop build.
        package = Path(self.build_lib) / "powermonitor"
        if package.is_dir():
            shutil.rmtree(package)
        super().run()
        shutil.copytree(
            assets, Path(self.build_lib) / "powermonitor/server/static", dirs_exist_ok=True
        )


setup(cmdclass={"build_py": BuildUI})
