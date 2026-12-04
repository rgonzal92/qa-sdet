# Setup adds no broad allow rule for qa-mem or playwright-cli

Accepted 2026-12-04 (the guard redesign, #36); built in v0.75.0 (#38: `setup-permissions` writes the narrow rules only and `--apply` removes the broad ones, `doctor` prints a FIX line while one is present, a held command runs only as one plain command, Pi refuses a subagent's undecided call).

`qa-mem setup-permissions` stops adding `Bash(qa-mem *)`, `Bash(playwright-cli -s=qa *)` and `Bash(playwright-cli -s=qa-login *)` to the user's settings, and `--apply` removes them. Each of those rules ran any matching call unchecked, so the guard had to deny every `qa-mem`, `playwright-cli` or `acli` call it could not read exactly. That covered a `$VAR`, a `$(…)`, a loop, a heredoc, and even another program that only named one (`git commit -m "fix(qa-mem): …"`). In one day's digest of real ticket runs, that class gave 13 of the 33 denials, and none of them stopped a hazard. It also drove most of the review rounds that fixed bypasses. The guard already approves every plain call of those tools itself, so the rules only ever decided the calls it could not read. Without them, such a call goes to Claude Code's own check (the auto-mode classifier) instead of being denied.

## Consequences

- **The guard's approval is qa-sdet's only fast path.** Plugin subagents can't set a permission mode: Claude Code ignores `permissionMode` in a plugin agent's frontmatter.
- **A hook that fails** sends a QA call to Claude Code's check instead of letting it run.
- **A held command still needs the guard.** It runs only as one plain command, which the guard asks the user about. Any other form is denied, since the classifier could run it unasked.
- **Pi has no permission check of its own.** A subagent's call the guard leaves undecided is refused there; the main session's still runs at once.

## Considered Options

- **Keep the rules and narrow the deny**, letting `$VAR` follow a literal subcommand that is not held. Fewer denials, but the guard keeps reading shell to protect an allow rule.
- **Keep the rules and the deny:** the status quo.
