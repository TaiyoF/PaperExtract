"""Build a fresh wheel and test its Python bindings without changing the current environment."""

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Use the wheel we just built, even when another version is already installed.
CHECK = """
from pathlib import Path
import sys
import pytest

wheel_dir = Path(sys.argv[1]).resolve()
sys.path[:0] = [str(wheel_dir), str(Path.cwd() / "src")]
from paperextract import _spatial
backend = _spatial.accelerator()
if backend is None or not Path(backend.__file__).resolve().is_relative_to(wheel_dir):
    raise RuntimeError("newly built accelerator was not loaded")
raise SystemExit(pytest.main(["-q", "-rs", "-p", "no:cacheprovider", *sys.argv[2:]]))
"""


def native_environment(offline):
    """Resolve the same toolchain before starting either the short or full suite."""
    env = dict(os.environ, PYO3_PYTHON=sys.executable, PYTHONDONTWRITEBYTECODE="1")
    env.pop("PAPEREXTRACT_DISABLE_NATIVE", None)
    if offline:
        env.update(CARGO_NET_OFFLINE="true", UV_OFFLINE="1")
    search = []
    if env.get("CARGO_HOME"):
        search.append(str(Path(env["CARGO_HOME"]) / "bin"))
    if env.get("PAPEREXTRACT_TOOLCHAIN_BIN"):
        search.append(env["PAPEREXTRACT_TOOLCHAIN_BIN"])
    env["PATH"] = os.pathsep.join([*search, env["PATH"]])
    missing = [tool for tool in ("cargo", "uvx", "uv") if not shutil.which(tool, path=env["PATH"])]
    if missing:
        raise SystemExit(f"Native checks require {', '.join(missing)}. Check PATH and CARGO_HOME.")
    return env


def check(env, *, full):
    def run(*command, cwd=ROOT / "native"):
        program = shutil.which(command[0], path=env["PATH"])
        if not program:
            raise FileNotFoundError(command[0])
        subprocess.run([program, *command[1:]], cwd=cwd, check=True, env=env)

    with tempfile.TemporaryDirectory(prefix="paperextract-native-") as tmp:
        out = Path(tmp)
        env.setdefault("CARGO_TARGET_DIR", str(out / "target"))
        run("cargo", "fmt", "--check")
        run("cargo", "test", "--locked", "--release")
        run(
            "uvx",
            "--from",
            "maturin==1.17.1",
            "maturin",
            "build",
            "--locked",
            "--release",
            "-i",
            sys.executable,
            "--out",
            out,
        )
        (wheel,) = out.glob("*.whl")
        stage = out / "packages"
        run(
            "uv",
            "pip",
            "install",
            "--no-index",
            "--no-deps",
            "--link-mode",
            "copy",
            "--python",
            sys.executable,
            "--target",
            stage,
            wheel,
        )
        targets = (
            ["tests"]
            if full
            else [
                "tests/test_acceleration.py",
                "tests/test_geometry.py",
                "tests/test_grid.py",
                "tests/test_formula_restoration.py",
            ]
        )
        run(sys.executable, "-IB", "-X", "utf8", "-c", CHECK, stage, *targets, cwd=ROOT)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true", help="require cached Rust crates and maturin")
    parser.add_argument("--full", action="store_true", help="run all Python tests with the new wheel")
    args = parser.parse_args()
    check(native_environment(args.offline), full=args.full)


if __name__ == "__main__":
    main()
