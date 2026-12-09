"""The `qa-mem` command table (`COMMANDS`: each command and its arguments), option parsing and usage errors."""

from __future__ import annotations

import sys

from . import core

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:
    from collections.abc import Collection, Mapping, Sequence
    from typing import Any


def _opts(
    args: Sequence[str],
    flags: Collection[str] = (),
    valued: Collection[str] = (),
    multi: Collection[str] = (),
    text: bool = False,
) -> dict[str, Any]:
    """{'--x': value or True, '--m': [values], '_': [positionals]} from --x v / --x=v / --flag; unknown options are
    BadInput. `text`: the positionals are a text in the user's words (TEXT_PART), where any argument of several
    words is text (`'--since=7d dropped my events'`); elsewhere only one whose name holds a space, so a typo of an
    option with a value of several words is still refused."""
    out: dict[str, Any] = {"_": []}
    it = iter(args)
    for a in it:
        name, eq, val = a.partition("=")
        if name in valued or name in multi:
            v = val if eq else next(it, None)
            if v is None:
                raise core.BadOption(f"{name} needs a value")
            if name in multi:
                out.setdefault(name, []).append(v)
            elif name in out:  # last-wins would silently drop a value (--keys 1 --keys 2)
                raise core.BadOption(f"{name} given twice; give it once (comma-separate several keys)")
            else:
                out[name] = v
        elif a in flags:
            out[a] = True
        elif a.startswith("--") and not any(c.isspace() for c in (a if text else name)):  # words: text, no option
            raise core.BadOption(f"unknown option {a}")
        else:
            out["_"].append(a)
    return out


def spec(line: str) -> tuple[set[str], set[str], set[str]]:
    """(flags, valued, multi) of a usage line, the one place a command's options are named: `--x <value>` (any word
    not opening a bracket, a choice or another option) takes a value, `...` after it repeats it, a bare `--x` is a
    flag."""
    import re  # here: only a command with arguments reads its line

    line = re.sub(r"\s{2,}\(.*", "", line)  # a note after the usage (`   (the response body ...)`) names no option
    names = set(re.findall(r"--[a-z][a-z-]*[a-z]", line))  # --known-bugs is one option
    multi = set(re.findall(r"(--[a-z][a-z-]*[a-z])[^\[\]|]*\]?\s*\.\.\.", line))
    valued = set(re.findall(r"(--[a-z][a-z-]*[a-z])\s+[^\s|\[\]()-]", line)) - multi
    return names - valued - multi, valued, multi


def parse(cmd: str, args: Sequence[str], part: str = "") -> dict[str, Any]:
    """_opts() of `args` by cmd's usage line (spec); `part`: only the alternative of the line that starts with it
    (`plugin-log note`)."""
    line = COMMANDS[cmd]
    if part:
        line = next(x for x in line.split(" | ") if x.split()[0] == part)
    flags, valued, multi = spec(line)
    return _opts(args, flags, valued, multi, text=(cmd, part) == TEXT_PART)


def count(o: Mapping[str, Any], name: str, most: int | None = None) -> int:
    try:
        n = int(o[name]) if name in o else 0  # `--depth ""` is a mistake, not "none"
    except (ValueError, TypeError):
        n = -1
    if n < 0:
        raise core.BadInput(f"{name} must be a whole number >= 0")
    if most is not None and n > most:
        raise core.BadInput(f"{name} must be at most {most}")
    return n


COMMANDS = {  # name -> arguments, for `qa-mem` (no args), `qa-mem <cmd> --help` and bad input
    "doctor": "[--json]",
    "browsers": "",
    "where": "",
    "login-finish": "[--build]",
    "session-close": "",
    "session-reset": "",
    "agents": "[--platform claude|pi|all] [--json]",
    "card": "<route|page name> [--focus <terms>] [--ids]",
    "patterns": "[--min-pages N] [--json]",
    "signals": "[route] [--status ACTIVE|IGNORED|ALL] | signals ignore <id> | signals unignore <id>",
    "history": "[route] [--builds N] [--json]",
    "hotspots": "[--top N] [--json]",
    "bug-match": "<route> <symptom> [--endpoint '<METHOD /path>']",
    "questions": "[open|resolved|all]",
    "answer": "<question id> <answer> [--tenant <name>]",
    "remember": "<route|*> <rule|flow|api|validation|note> <text> [--build-scoped] [--source <src>] [--tenant <name>]",
    "forget": "fact <id> | forget question <id> | forget trace <id> | forget page <route> [--force] | forget findings",
    "gaps": "[--changed] [--top N] [--json]",
    "blindspots": "[route] [--json]",
    "search": "<words> [-word to exclude]",
    "bugs": "[STATUS|ALL]",
    "hash": "<route> <symptom>",
    "bug-status": "<hash-prefix> <" + "|".join(sorted(core.STATUSES)) + "> [--jira KEY]",
    "bug-sync": "[--jql]",
    "stale": "<build>",
    "ingest": "<run.json> | ingest <qa-out or run folder>...   (a folder: every changed run file and code map; the hooks' call)",
    "code": "[route] [--kind route,locator,rule,api] | code --repos",
    "codemap-scan": "[--full] [--dry-run] [--out DIR] <source folder>...",
    "init-status": "<init dir>",
    "codemap-forget": "<source folder>",
    "rundir": "<project-dir> (--keys KEY [--title <text>] [--rename] | --route <route> [--prefix plan-] | --label <text> "
    "[--prefix plan-]) [--init-explore [--title <text>] [--objective <text>] [--target <route>]...]",
    "marker": "start <project-dir> [--faults] | marker stop <project-dir>",
    "browser-open": "[--session qa|qa-login] [--headed] [<url>]",
    "session-check": "[--record] [--build] [--keep-open]   (headless browser check; offline stamp: doctor)",
    "page-start": "<url>",
    "api-probe": "<GET|HEAD|OPTIONS> <url> [--header 'Name: value' ...]",
    "probe": "broken|map|narrow|dark|keyboard | probe canary <typed text> | probe rows <css of a row>",
    "locators": "[route|page name]",
    "dispatch": "<run-folder> --route <route> [--mode ticket|explore|spot-check|precheck] [--focus <charter>] "
    "[--faults] [--known-bugs <text>] [--open-record [--target-route <detail route>]] "
    "[--cases TC-2,TC-5 | --all]",
    "evidence": "<png> ([--selector <css>]... [--locator <pw-locator>]... [--ref <ref>]... | --no-box) [--keep-raw] --label <text>",
    "teardown": "<project-dir> <run-folder> <slug> [--no-index]",
    "console-card": "<png> [--match <text>]",
    "report": "<run-folder> [--handoff] [--releases <file>]",
    "audit-bugs": "<run-folder>",
    "dup-check": "<run-folder> --all [--json] [--no-report] | dup-check <run-folder> <BUG-n> [--search <text>]... [--json] "
    "| dup-check <run-folder> <BUG-n> --assess <verdict> [--match <KEY>] [--reason <text>] "
    "| dup-check --query <text> [--jira-project <KEY>] [--exclude <K1,K2>] [--search <text>]... [--no-enrich] [--json]",
    "body-check": "<run-folder> --slug <slug> <#> | --all   (the response body of request <#> on stdin; --all reads "
    "every unchecked one from the open browser)",
    "case": "<run-folder> --slug <slug> <TC-id> PASS|FAIL|BLOCKED|QUESTION|NOT_RUN --note '<line>' [--check <text>]... "
    "[--evidence <png>]... [--unannotated] [--evidence-error '<why>'] [--bug <id>] [--assumption Q<n>] [--blocked-by "
    + "|".join(core.BLOCK_REASONS)
    + "]",
    "precheck-record": "<run-folder> <TC-id> <index> pass|fail|error --observed '<line>' [--busy '<range>']... "
    "[--candidate '<record>']... [--tenant <name>] [--tz <IANA>] [--build <build>]",
    "precheck-block": "<run-folder> <TC-id> [--note '<line>']",
    "precheck-plans": "<run-folder> [--tz <IANA>] [--json]",
    "precheck-apply": "<run-folder> <TC-id> <plan-id> [--tz <IANA>]",
    "record": "<run-folder> --slug <slug> '<json fragment>'",
    "finish": "<run-folder> --slug <slug> [--close]",
    "run-cases": "<run-folder> --slug <slug> --steps '<json: {\"TC-1\": [step, ...], ...}>'",
    "plan-find": "<project-dir> (--keys K1,K2 | --run DIR)",
    "plan-lint": "<run-folder> [--cases TC-1,TC-2] [--json]",
    "prep": "<project-dir> [<number|KEY>...] [--query <text>] [--repo <dir>]... [--workspace <dir>]...",
    "trace-context": "<project-dir> [--tickets K1,K2] [--query <text>] [--repo <dir>]...",
    "consumers": "[<file|identifier>...] --repo <dir>... [--ticket <KEY>] [--workspace <dir>]... [--dirty] [--route <route>] [--down] [--save <run-folder>]   "
    "(read-only: the routes a change reaches through its importers or a handler's endpoints, and what the walk could not "
    "follow; --ticket: its commits seed it too; --route alone: the other pages sharing a page's components, GraphQL "
    "operations or REST calls, hubs pruned, --repo optional; --down (separate call, never combined with --ticket/--save/--dirty): "
    "hub-pruned downward FE component tree from a seed or --route plus multi-hop backend & schema pointers across sourceRoots/--workspace)",
    "trace-out": "<project-dir> (--keys K1,K2 [--title <text>] | --label <text>)",
    "trace-save": "<project-dir> (--stdin | '<json>')",
    "traces": "[route] [--json]",
    "bug-context": "<project-dir> (<file> | --run <dir> --bug <BUG-n> | --ticket <KEY> --bug <BUG-n> | --query <text>) "
    "[--route <route>] [--jira-project <KEY>] [--search <text>]... [--no-dup-check]   "
    "(read-only: what a Jira bug ticket rests on)",
    "bug-stage": "<project-dir> <ticket.md> [--jira-project <KEY>] [--parent <KEY>] [--link <KEY>] [--label <label>]... "
    "[--priority <name>] [--bug-hash <hash>] [--run <dir> --bug <BUG-n> [--allow-duplicate]] | "
    "bug-stage <project-dir> --discard <staged.json>",
    "bug-submit": "<project-dir> <staged.json> --confirm-hash <hash>   (creates the Jira ticket; the guard asks you first)",
    "inbox": "<project-dir> [--stdin]   (read-only acli: inbox search, local ticket archive/restore and bug-sync; --stdin: the search JSON piped in)",
    "setup-permissions": "[--settings PATH] [--apply]",
    "plugin-log": "note [--kind bug|nuisance|idea] [--severity low|med|high] [--project DIR] <text> | "
    "analyze [--all] [--since <ISO|Nd>] [--json] [--project DIR] | "
    "export [--all] [--since <ISO|Nd>] [--preview] [--stdout] [--clear] [--project DIR] | "
    "show [--limit N] [--type TYPE] [--run RUN] [--project DIR] | clear [--project DIR]",
}
USAGE = "usage: qa-mem <command> [args] | qa-mem --version; commands:\n" + "\n".join(
    f"  qa-mem {c} {a}".rstrip() for c, a in COMMANDS.items()
)


TEXT_PART = ("plugin-log", "note")  # its positionals are the user's own words
ANSWER_EXITS = {"agents", "doctor", "ingest"}  # an exit they give is the answer (setup gaps, a parked file), no failure
FREE_TEXT = {"hash"}  # their words after the route are text a symptom may hold, "--" and "-h" too


def check_options(cmd: str, args: Sequence[str]) -> str | None:
    """None when args fit cmd's usage line; else why not: "" for a request for help (-h, --help), or the problem (an
    option the line doesn't list is a typo: `stale --bogus` must not set the build to "--bogus"). The usage line is
    the one place a command's options are named: one it shows with a value (`--label <text>`) takes the next word,
    which may start with "--" or be "-h"; a FREE_TEXT command's words after the first may hold either."""
    import re  # here: only a command with arguments checks them

    line, skip = COMMANDS[cmd], False
    flags, valued, multi = spec(line)
    known, valued = flags | valued | multi, valued | multi
    for k, a in enumerate(args):
        if skip:
            skip = False
            continue
        if a == "--help" or (a == "-h" and (cmd not in FREE_TEXT or k == 0)):
            return ""
        name = a.split("=")[0]  # words in one argument are text (`plugin-log note '--retest ran ...'`), no option
        words = a if (cmd, args[0]) == TEXT_PART else name
        if cmd not in FREE_TEXT and re.match(r"--[A-Za-z]", a) and name not in known and not re.search(r"\s", words):
            return f"unknown option {a}"
        skip = a in valued
    return f"{cmd} takes no arguments" if args and not line else None


def log_cli_error(cmd, code, reason):
    """Log a qa-mem exit 1/2 failure to the project's plugin log (qa-out/plugin-log.jsonl) when its qa-out exists; during
    a live run, with its run, slug and run id."""
    if not cmd or cmd in ("plugin-log", "-h", "--help", "help"):
        return
    try:
        from . import plugin_log

        proj = plugin_log.resolve_project()
        fields = {"cmd": cmd, "exit_code": code, "reason": str(reason), **plugin_log.active_run_context(proj)}
        plugin_log.append_event(proj, "cli_error", fields, create=False)
    except Exception:  # noqa: BLE001, S110
        pass


def error(cmd: str, why: str = "") -> int:
    if why:
        log_cli_error(cmd, 2, why)
    print(f"qa-mem: {why + '; ' if why else ''}usage: qa-mem {cmd} {COMMANDS.get(cmd, '')}".rstrip(), file=sys.stderr)
    return 2
