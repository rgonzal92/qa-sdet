# The guard prevents mistakes during QA work; it is not a sandbox

The PreToolUse guard exists to stop a QA agent's mistakes (a Jira write, a host off `allowedHosts`, a read of the sign-in or the memory DB), not to contain a determined attacker (`tests/test_guard.py`, "Non-goals"; `docs/GUIDE.md`, "Safety"). So a command form it can't read gets no decision and falls to the host's own permission check, unless it names a guarded tool or folder (`playwright-cli`, `acli`, `qa-mem`, the data folder, a profile), which is denied because the `Bash(qa-mem *)` and `Bash(playwright-cli -s=qa *)` allow rules would otherwise run it unchecked.

## Considered Options

- Shell emulation that tracks variables, rc files and `$'…'` decoding: removed in 325f53e (the guard went from 2,532 to 897 lines).
- Deny every unreadable form: replaced by "no decision" in c97d292.

The reason for "no decision" (confirmed by the maintainer, 2026-12-03): denying every unreadable form made the explorer slow and refused normal command idioms; that friction outweighed the extra coverage for a tool that only prevents mistakes.
