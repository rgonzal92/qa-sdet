# The guard approves a closed grammar, never "whatever a denylist missed"

A call is approved at once only when the guard names its tool, each of its flags and its files; anything else is simply not approved and goes to the host's check (`.claude/CLAUDE.md`, "Guard changes"). The earlier rule approved 34 general Unix utilities and refused the forms a denylist named, and "every review found a flag it missed (diff -r, rg -L, cat of a link)" (478da59). So `awk`, `sed` (but one script, `sed -n 'N[,M]p'` on readable files, added for #34), `rg`, `diff`, `cd` and globs are deliberately not auto-approved, and a new approval names its flags and arity and gets a case in `tests/test_properties.py`.

## Amendment (2026-12-04): a wider grammar, from real runs; built in v0.78.0 (#41)

Built in v0.78.0 (#41), with the details reading each form exactly took: a `cd` only where it surely runs, `awk` also free of gawk's other ways to run, read or reach the environment (`@`, `ENVIRON`, `ARGV`, `SYMTAB`…), `grep -R` only on a folder with no link in it, and a glob's matches checked as `dotglob` and `nocaseglob` would find them (`docs/GUIDE.md`, "Rule 7").

The grammar stays closed, and with no broad allow rule (ADR 0017) it is qa-sdet's only fast path. In one day's digest of real ticket runs, 97 of 1,134 explorer calls waited on Claude Code's check: `sed` 69 (`sed -n 'N[,M]p'` is approved since v0.73.0), `cd` 8, `awk` 7, `sleep` 3. The grammar gains the forms those runs used:
- `cd` into a folder the caller may read
- `awk` whose program holds no `system`, `|`, `>` or `getline`
- `sleep` up to 120
- `grep -r`
- a glob in a path's last part when every match is readable

The folders it reads become `qa-out/`, the `.playwright-cli/` captures and the plugin's references, for every caller. Each new form names its flags and arity and gets a case in `tests/test_properties.py`. Forms no run used (`diff`, `stat`, `curl`, loops) stay out.

## Amendment (2026-12-07): `cd` into the project root and piped `sed -n 'N[,M]p'`

In a real-run digest, 88 calls waited on Claude Code's check: 23 `cd` (20 into the project root itself) and 15 piped `| sed -n 'N,Mp'`, alongside shell functions (21), assignments (15) and `$(…)` (5). The grammar widens by two narrow cases only:
- `cd [-P|-L] <project>` into the project root itself (exact real path, not a symlink or subfolder), without adding the project root to `read_set` (`cd <project> && qa-mem …` and `cd <project> && playwright-cli …` run at once; `cd <project> && ls` or `cat src/…` stay unapproved).
- `sed -n 'N[,M]p'` on a pipe or input redirection with zero file operands (reversing #34's file-only limit while keeping the single `SED_PRINT_RE` print-only script; standalone `sed -n '1,5p'` and every other `sed` script stay unapproved).

Shell functions, variable assignments, `$(…)`, `TZ=…` prefixes and loops remain unapproved so the guard never evaluates shell state; explorer instructions tell agents not to write them. Both new forms have cases in `tests/test_properties.py` and `tests/explorer_corpus.json`.

## Amendment (2026-12-08): the explorer's `Read` of files the user names

In Pi, which refuses every undecided subagent call, the explorer could not read a local reference skill it needed to check a page against. Config `explorerReferenceFiles` (unset: off) names exact files; the explorer's `Read` of one runs at once. It stays a closed grammar: the user names each file in their own config, which the explorer cannot write (rule 5); an entry counts only as a `.md` regular file under `~/.claude/skills/` reached through no link; a read counts only when it spells a listed file exactly (`~/…` or absolute), and the secret check runs first. The file names stay out of the repo, so the list is config, not code. `Grep`, `Glob`, `LS`, Bash reads and writes of those files, the mapper and the main session are unchanged; the grant is a read only, and what a run may change is still its approvals and `qa-rules.md`. Cases: `tests/test_guard_rules.py` `ExplorerReferenceFiles`, `tests/test_properties.py` `GuardReferenceFiles`, `tests/pi/bridge.test.ts`, and the default in `tests/explorer_corpus.json`.

## Amendment (2026-12-08, #129): `cd` narrowed under the review circuit breaker

After five prior bypass fixes in the same class ("the guard assumes a `cd` ran when bash skipped or failed it"), the 2026-12-08 audit found two more: a newline after `||` or `|` dropped the preceding operator so a skipped `cd` looked unconditional, and a failing redirection on `cd` left bash in the original folder while the guard checked later paths from `cd`'s target. Per `.claude/CLAUDE.md`'s review circuit breaker, `read_bash` now preserves operators across newlines and `cd` tracking never mutates `cwd` on `||`, `|`, or redirections; in addition, auto-approved `cd [-P|-L] DIR` is narrowed to **segment 0 only, with zero redirections, followed strictly by `&&`** (and any subsequent segments chained only by `&&` or `|`, never `;`, newline, or `||`). Real-run fast paths (`cd '<proj>' && qa-mem …`, `cd '<run>' && ls …`) stay approved; `cd dir; cmd`, mid-chain `cd`, and redirected `cd` fall to the host check.

## Amendment (2026-12-08): literal `TZ=<IANA>` prefix on `date`

In Pi runs, where undecided subagent calls are refused, an explorer verifying agency-timezone wall clock ran `TZ=America/Chicago date '+%F %T %Z'`; `approvable()` left `seg.i != 0` undecided and Pi blocked it. The grammar widens by one narrow case only: a single leading literal `TZ=<zone>` assignment matching `^[A-Za-z_]+(/[A-Za-z0-9_+-]+)*$` (no `$`, glob, substitution, leading `/`, `:`, `..`, or `TZ+=`) strictly in front of bare `date` (`seg.i == 1`, `seg.name == "date"`), with `date`'s existing flag allowlist unchanged. Every other variable assignment (`FOO=1 date`, multiple assignments, `TZ=…` on any other program, or `TZ=$(…)` / `TZ=$VAR`) remains unapproved so the guard never evaluates shell state. Cases: `tests/test_guard_rules.py`, `tests/test_properties.py`, and `tests/explorer_corpus.json`.
