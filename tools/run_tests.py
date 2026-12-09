#!/usr/bin/env python3
"""make test, make test-runtime and make coverage: each tests/test*.py in its own process, one per core. A file's tests keep their
order; files share nothing (each test has its own temp HOME, DB and port), so they run at once. Only a failing file's
output is printed. Standard library only: the runtime contract runs this on Python 3.12 with no packages. The serial
run is still `python3 -m unittest discover -s tests`. `--per-test PATTERN` (make test-browser): each test of the
matching files in its own process, on half the cores (a browser test drives Node and Chrome). `--coverage` (make
coverage): each file under `coverage run --parallel-mode`, for `coverage combine` to merge."""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_ids(suite):
    for test in suite:
        yield from test_ids(test) if isinstance(test, unittest.TestSuite) else [test.id()]


def main(
    tests: Path = ROOT / "tests", pattern: str = "test*.py", per_test: bool = False, coverage: bool = False
) -> int:
    start = time.monotonic()
    # big files first: the longest file sets the wall time
    files = sorted(tests.glob(pattern), key=lambda f: -f.stat().st_size)
    if not files:  # a typo in the pattern runs nothing: not a pass
        print(f"no file matches {pattern} in {tests}\nFAILED")
        return 1
    measure = ["-m", "coverage", "run", "--parallel-mode"] if coverage else []  # coverage: the child's, in .venv
    discover = [sys.executable, *measure, "-m", "unittest", "discover", "-s", str(tests), "-p"]
    units = [(f.name, [*discover, f.name]) for f in files]
    empty: list[tuple[str, str]] = []
    if per_test:
        found = {f: list(test_ids(unittest.TestLoader().discover(str(tests), f.name))) for f in files}
        # a file with no test makes no process: fail it here, as a file run's exit 5 does
        empty = [(f.name, "no test in this file\n") for f in files if not found[f]]
        ids = [i for f in files for i in found[f]]
        # a file that does not import is one unittest.loader._FailedTest: run the file, which shows its error
        units = [(i, [sys.executable, "-m", "unittest", i]) for i in ids if not i.startswith("unittest.")] + [
            (f.name, [*discover, f.name]) for f in files if any(i.endswith("." + f.stem) for i in ids)
        ]
    # a test id imports from tests/; a file run keeps the repo as its folder
    cwd = tests if per_test else ROOT
    run = lambda argv: subprocess.run(argv, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    jobs = max(1, (os.cpu_count() or 2) // 2) if per_test else os.cpu_count()
    with ThreadPoolExecutor(jobs) as pool:
        runs = list(pool.map(run, [argv for _, argv in units]))
    # any exit code but 0: a failure, an error, a file that does not import, a file with no test (unittest's exit 5)
    failed = [(name, done.stdout) for (name, _), done in zip(units, runs, strict=True) if done.returncode] + empty
    for name, output in failed:
        print(f"{'=' * 70}\n{name}\n{output}")
    total = lambda pattern: sum(int(n) for done in runs for n in re.findall(pattern, done.stdout))
    ran, skipped = total(r"(?m)^Ran (\d+) tests? in"), total(r"(?m)^(?:OK|FAILED) \(.*?skipped=(\d+)")
    where = f"{len(units)} processes" if per_test else f"{len(files)} files"
    print(f"Ran {ran} tests in {where} in {time.monotonic() - start:.1f}s (skipped={skipped})")
    print("FAILED: " + " ".join(name for name, _ in failed) if failed else "OK")
    return 1 if failed else 0


if __name__ == "__main__":
    args = argparse.ArgumentParser()
    args.add_argument("--per-test", action="store_true", help="each test in its own process, on half the cores")
    args.add_argument("--coverage", action="store_true", help="each file under coverage run --parallel-mode")
    args.add_argument("pattern", nargs="?", default="test*.py", help="the test files to run (a glob in tests/)")
    opts = args.parse_args()
    if opts.coverage and opts.per_test:
        args.error("--coverage runs a process per file: not with --per-test")
    sys.exit(main(pattern=opts.pattern, per_test=opts.per_test, coverage=opts.coverage))
