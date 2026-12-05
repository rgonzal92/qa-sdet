# The guard prevents mistakes during QA work; it is not a sandbox

The PreToolUse guard exists to stop a QA agent's mistakes (a Jira write, a host off `allowedHosts`, a read of the sign-in or the memory DB), not to contain a determined attacker (`tests/test_guard.py`, "Non-goals"; `docs/GUIDE.md`, "Safety"). So a command form it can't read gets no decision and falls to the host's own permission check, unless it names a guarded tool or folder (`playwright-cli`, `acli`, `qa-mem`, the data folder, a profile), which is denied because the `Bash(qa-mem *)` and `Bash(playwright-cli -s=qa *)` allow rules would otherwise run it unchecked.

## Considered Options

- Shell emulation that tracks variables, rc files and `$'…'` decoding: removed in 325f53e (the guard went from 2,532 to 897 lines).
- Deny every unreadable form: replaced by "no decision" in c97d292.

The reason for "no decision" (confirmed by the maintainer, 2026-12-03): denying every unreadable form made the explorer slow and refused normal command idioms; that friction outweighed the extra coverage for a tool that only prevents mistakes.

## Amendment (2026-12-04): the guard denies consequences only; built in v0.75.0–v0.77.0 (#38–#40)

Built in v0.75.0 (#38): a `qa-mem`, `playwright-cli` or `acli` call the guard can't read, and another program naming one, go to Claude Code's check; a held command runs only as one plain command. Built in #39: the explorer's part (below); it writes anywhere in `qa-out/` but on a file `qa-mem` owns, live run or not.

The guard redesign narrows what the guard denies to actions with consequences:
- a Jira write during QA work
- a write to or removal of the memory DB, and any use of a browser profile, also in a form the guard can't read that names either
- session secrets read out of the browser
- leaving `allowedHosts`
- host code through `run-code` or another browser
- an agent writing a file `qa-mem` owns or running a coordinator command, and the explorer writing outside `qa-out/`

A held command runs only as one plain command. Everything else the guard does not approve goes to Claude Code's own check.

The explorer is no longer boxed in against a page that might steer it (#39). Its interpreters, other agent CLIs, shell forms the guard can't read and non-secret reads are no longer denied, so Claude Code's classifier is the only check on what it does through them; in Pi such a call of a subagent is refused. The forms above that were denied "because the allow rules would otherwise run it unchecked" go to Claude Code's check too, since setup adds no such rule (ADR 0017).

The reason (decided by the maintainer, 2026-12-04): in a one-day digest of real ticket runs (14 runs, 1,134 explorer calls), none of the 33 denials stopped a real hazard, and Claude Code's own check denied nothing.

Built in #40: the `--faults` gate on `route` and `network-state-set` is gone (the brief says whether faults are on), and so is the deny of `sqlite3 -readonly` on the memory DB; an `eval` URL counts only where the script reaches the network or navigates, an upload takes any non-secret file in `qa-out/`, and an option before the `playwright-cli` verb or a mapper read outside its folders goes to Claude Code's check.
