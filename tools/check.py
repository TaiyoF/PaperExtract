"""Run the source checks and all tests; optionally repeat with a freshly built extension."""

import argparse
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--native", action="store_true", help="build and check the local Rust extension")
    parser.add_argument("--offline", action="store_true", help="require cached crates and build dependencies")
    args = parser.parse_args()
    if importlib.util.find_spec("pymupdf4llm") is None:
        parser.error("the layout extra is required; run uv run --locked --extra layout python tools/check.py")
    if args.native:
        import check_native

        toolchain = check_native.native_environment(args.offline)

    env = dict(os.environ, PYTHONPATH=str(ROOT / "src"), PYTHONUTF8="1", PAPEREXTRACT_DISABLE_NATIVE="1")

    def run(*command):
        subprocess.run([sys.executable, "-B", *command], cwd=ROOT, env=env, check=True)

    print("Lint and Python tests (Rust extension disabled)", flush=True)
    run("-m", "ruff", "check", "--no-cache", "src", "tests", "tools")
    run("-m", "pytest", "-q", "-rs", "-p", "no:cacheprovider", "tests")
    if args.native:
        print("Rust tests and the same Python suite with a fresh wheel", flush=True)
        # check_native verifies the module path before running the requested tests.
        check_native.check(toolchain, full=True)


if __name__ == "__main__":
    main()
