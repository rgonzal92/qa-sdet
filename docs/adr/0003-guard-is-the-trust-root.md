# The guard is the trust root and imports nothing from lib

`hooks/guard.py` and its `guard_*.py` modules import nothing from `lib/` (`make architecture`), because the guard is the trust root and must start fast (`tests/test_guard.py`, LibMirrorsGuard): a call outside QA work does not even load it (about 22 ms), and a failed hook lets every command through (`hooks/pretooluse.py`). The cost is duplication: rules lib also needs (host checks, plugin-log masks) are copied there and pinned equal to the guard's by `LibMirrorsGuard`.

Amended 2026-12-04 (ADR 0017): with no broad allow rule, a failed hook sends a QA call to Claude Code's check instead of letting it run.
