"""Load only portable Python packages. No Office or Access components are used."""

import pathlib
import sys
import os

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "vendor315"))


def initialize_source_python():
    """Use the private runtime so application uses the tested Python version."""
    import subprocess

    executable = ROOT / "runtime" / "python.exe"
    allowed = {executable.resolve(), executable.with_name("pythonw.exe").resolve()}
    if pathlib.Path(sys.executable).resolve() not in allowed:
        raise SystemExit(subprocess.call([str(executable), *sys.argv]))
