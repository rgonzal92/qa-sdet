#!/usr/bin/env python3
"""make test and make test-runtime: each tests/test*.py in its own process, one per core. A file's tests keep their
order; files share nothing (each test has its own temp HOME, DB and port), so they run at once. Only a failing file's
output is printed. Standard library only: the runtime contract runs this on Python 3.12 with no packages. The serial
run is still `python3 -m unittest discover -s tests`."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main(tests: Path = ROOT / "tests") -> int:
    start = time.monotonic()
    # big files first: the longest file sets the wall time
    files = sorted(tests.glob("test*.py"), key=lambda f: -f.stat().st_size)
    run = lambda f: subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", str(tests), "-p", f.name],
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    with ThreadPoolExecutor(os.cpu_count()) as pool:
        runs = list(pool.map(run, files))
    # any exit code but 0: a failure, an error, a file that does not import, a file with no test (unittest's exit 5)
    failed = [(f.name, done.stdout) for f, done in zip(files, runs, strict=True) if done.returncode]
    for name, output in failed:
        print(f"{'=' * 70}\n{name}\n{output}")
    total = lambda pattern: sum(int(n) for done in runs for n in re.findall(pattern, done.stdout))
    ran, skipped = total(r"(?m)^Ran (\d+) tests? in"), total(r"(?m)^(?:OK|FAILED) \(.*?skipped=(\d+)")
    print(f"Ran {ran} tests in {len(files)} files in {time.monotonic() - start:.1f}s (skipped={skipped})")
    print("FAILED: " + " ".join(name for name, _ in failed) if failed else "OK")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
