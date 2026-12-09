"""Handlers of the `qa-mem` commands that open the memory DB: the card and the other readers, the user's writes,
ingest and dispatch. One function per command; `HANDLERS` maps the command names to them."""

from __future__ import annotations

import json
import re
import sqlite3
import sys
from pathlib import Path

# the rest load in the commands that use them (start-up time)
from . import core, usage  # run_folder and workspace too, in the handlers that use them (#207)


def cmd_card(con: sqlite3.Connection, cmd: str, args: list[str]) -> int:
    if not args:
        return usage.error(cmd)
    o = usage.parse("card", args)
    if not o["_"]:
        return usage.error(cmd)
    from . import cards

    print(cards.card(con, " ".join(o["_"]), o.get("--focus"), o.get("--ids", False)))
    return 0


def cmd_bug_match(con: sqlite3.Connection, cmd: str, args: list[str]) -> int:
    from . import run_folder

    o = usage.parse("bug-match", args)
    if len(o["_"]) < 2:
        return usage.error(cmd)
    from . import memory

    live = run_folder.live_run()  # the explorer's run: its next draft's number
    print(memory.bug_match(con, o["_"][0], " ".join(o["_"][1:]), o.get("--endpoint"), run_dir=live and live.run))
    return 0


def cmd_history(con: sqlite3.Connection, cmd: str, args: list[str]) -> int:
    o = usage.parse("history", args)
    if len(o["_"]) > 1:
        return usage.error(cmd)
    from . import gaps

    print(gaps.history(con, o["_"][0] if o["_"] else None, _at_least(o, "--builds", 1, 5), o.get("--json", False)))
    return 0


def _at_least(o: dict, name: str, least: int, default: int) -> int:
    """An option's whole number, `default` when it is not given; one under `least` is refused, never replaced (#208)."""
    if name not in o:
        return default
    n = usage.count(o, name)
    if n < least:
        raise core.BadOption(f"{name} must be a whole number >= {least}")
    return n


def cmd_hotspots(con: sqlite3.Connection, cmd: str, args: list[str]) -> int:
    o = usage.parse("hotspots", args)
    if o["_"]:
        return usage.error(cmd)
    from . import gaps

    print(gaps.hotspots(con, _at_least(o, "--top", 1, 10), o.get("--json", False)))
    return 0


def cmd_signals(con: sqlite3.Connection, cmd: str, args: list[str]) -> int:
    if args[:1] in (["ignore"], ["unignore"]):
        return _signal_set(con, args[0], args[1:])
    o = usage.parse("signals", args)
    status = str(o.get("--status", "ACTIVE")).upper()  # `--status ''` is a mistake, not ACTIVE
    if len(o["_"]) > 1 or status not in ("ACTIVE", "IGNORED", "ALL"):
        return usage.error(cmd)
    from . import memory

    print(memory.signals(con, o["_"][0] if o["_"] else None, status))
    return 0


_ID_RE = re.compile(r"#?[0-9]{1,18}")


def _parse_id(raw: str) -> int | None:
    """Strict ASCII positive/non-negative SQLite integer id (1-18 digits, optional leading '#')."""
    if not _ID_RE.fullmatch(raw):
        return None
    return int(raw.lstrip("#"))


def _signal_set(con: sqlite3.Connection, action: str, args: list[str]) -> int:
    """`qa-mem signals ignore|unignore <id>`: a signal reports leave out, or count again."""
    if len(args) != 1 or (sid := _parse_id(args[0])) is None:
        return usage.error("signals")
    from . import memory

    if not memory.set_signal(con, sid, "IGNORED" if action == "ignore" else "ACTIVE"):
        print(f"no signal #{sid} (qa-mem signals lists them)")
        return 1
    print(f"signal #{sid} " + ("ignored: reports leave it out" if action == "ignore" else "active again"))
    return 0


def cmd_patterns(con: sqlite3.Connection, cmd: str, args: list[str]) -> int:
    o = usage.parse("patterns", args)
    if o["_"]:
        return usage.error(cmd)
    from . import memory

    print(memory.patterns(con, _at_least(o, "--min-pages", 2, 2), o.get("--json", False)))  # one page: no pattern
    return 0


def cmd_questions(con: sqlite3.Connection, cmd: str, args: list[str]) -> int:
    if len(args) > 1 or (args and args[0] not in ("open", "resolved", "all")):
        return usage.error(cmd)
    from . import memory

    print(memory.questions(con, args[0] if args else "open"))
    return 0


def cmd_answer(con: sqlite3.Connection, cmd: str, args: list[str]) -> int:
    o = usage.parse("answer", args)
    words = o["_"]
    if len(words) < 2 or (qid := _parse_id(words[0])) is None:
        return usage.error(cmd)
    from . import memory

    if not memory.answer(con, qid, " ".join(words[1:]), o.get("--tenant")):
        print(f"no question #{qid} (qa-mem questions lists them)")
        return 1
    tenant = con.execute("SELECT scope FROM questions WHERE id=?", (qid,)).fetchone()[0]
    print(f"question #{qid} answered" + (f" for tenant {tenant}" if tenant else "") + ": cards show it under DECISIONS")
    return 0


def cmd_remember(con: sqlite3.Connection, cmd: str, args: list[str]) -> int:
    o = usage.parse("remember", args)
    if len(o["_"]) < 3:
        return usage.error(cmd)
    from . import memory

    try:
        fid = memory.remember(
            con,
            o["_"][0],
            o["_"][1],
            " ".join(o["_"][2:]),
            not o.get("--build-scoped", False),
            o.get("--source") or "user",
            o.get("--tenant"),  # the one tenant it holds for (ADR 0016); none: every tenant
        )
    except core.BadInput as e:
        print(f"qa-mem: {e}", file=sys.stderr)
        return 2
    tenant = con.execute("SELECT scope FROM facts WHERE id=?", (fid,)).fetchone()[0]
    print(
        f"remembered #{fid}"
        + (f" for tenant {tenant}" if tenant else "")
        + ("" if o.get("--build-scoped") else " (pinned: kept across builds)")
    )
    return 0


def cmd_forget(con: sqlite3.Connection, cmd: str, args: list[str]) -> int:
    o = usage.parse("forget", args)
    if o["_"] == ["findings"] and not o.get("--force"):
        from . import memory

        backup, removed = memory.forget_findings(con)
        if backup is None:
            print("nothing to forget: memory holds no finding")
            return 0
        print(f"backup: {backup}")
        print("removed: " + ", ".join(f"{n} {what}" for what, n in removed.items()))
        print(
            "kept: locators, facts, questions and decisions, pages, states, routes, the code map, traces, ignored signals"
        )
        return 0
    if (
        len(o["_"]) != 2
        or o["_"][0] not in ("fact", "question", "trace", "page")
        or (o["_"][0] != "page" and _parse_id(o["_"][1]) is None)
    ):
        return usage.error(cmd)
    if o["_"][0] == "trace":
        from . import trace_memory

        tid = int(o["_"][1].lstrip("#"))
        trow = trace_memory.forget_trace(con, tid)
        print(f"forgot trace #{tid}: {trow['title']}" if trow else "no such trace (qa-mem traces lists them)")
        return 0 if trow else 1
    from . import memory

    if o["_"][0] == "question":
        qid = int(o["_"][1].lstrip("#"))
        q = memory.forget_question(con, qid)
        print(
            f"forgot question #{qid}: {q['page']} {q['text']}" + (f" → {q['answer']}" if q["answer"] else "")
            if q
            else "no such question (qa-mem questions all lists them)"
        )
        return 0 if q else 1
    if o["_"][0] == "fact":
        fid = int(o["_"][1].lstrip("#"))
        row = memory.forget_fact(con, fid)
        print(
            f"forgot fact #{fid}: {row['page']} [{row['kind']}] {row['text']}"
            if row
            else "no such fact (qa-mem card <route> --ids shows them)"
        )
        return 0 if row else 1
    done, why = memory.forget_page(con, o["_"][1], o.get("--force", False))
    print(why)
    return 0 if done else 1


def cmd_code(con: sqlite3.Connection, cmd: str, args: list[str]) -> int:
    from . import codemap

    o = usage.parse("code", args)
    if o.get("--repos") and (o["_"] or "--kind" in o):
        raise core.BadOption("--repos takes no route or --kind")
    kinds = {k.strip() for k in o.get("--kind", "").split(",") if k.strip()} if "--kind" in o else None
    if kinds is not None and (not kinds or kinds - set(codemap.CODEMAP_KINDS) or (not o["_"] and kinds != {"route"})):
        raise core.BadOption(
            f"--kind takes a route and one or more of {','.join(codemap.CODEMAP_KINDS)} (or `--kind route` alone)"
        )
    print(codemap.code(con, "--repos" if o.get("--repos") else " ".join(o["_"]), kinds=kinds))
    return 0


def cmd_codemap_forget(con: sqlite3.Connection, cmd: str, args: list[str]) -> int:
    if not args:
        return usage.error(cmd)
    from . import codemap

    n = codemap.codemap_forget(con, " ".join(args))
    if n is None:
        print(
            f"no mapped source folder '{' '.join(args)}'; give one exactly as `qa-mem code --repos` lists it",
            file=sys.stderr,
        )
        return 2
    print(f"removed {n} code-map rows for {' '.join(args)}")
    return 0


def cmd_codemap_scan_dry(args: list[str]) -> int:
    """`qa-mem codemap-scan --dry-run`: strictly read-only preview without creating qa-out, exclude lines, or the DB."""
    o = usage.parse("codemap-scan", args)
    if "--out" in o and not o["--out"].strip():
        raise core.BadOption("--out needs a folder path")
    paths = o["_"]
    if not paths:
        print("give the source folder(s) to scan, e.g. qa-mem codemap-scan ~/work/traffic-ui ~/work/traffic-api")
        return 2
    from . import plugin_log, scan

    out = o.get("--out") or core.qa_out_of(plugin_log.resolve_project()) / "init"
    con: sqlite3.Connection | None = None
    try:
        con = core.connect_ro()
    except (sqlite3.Error, OSError):
        con = None
    try:
        print(json.dumps(scan.codemap_preview(con, paths, out, o.get("--full", False)), indent=1))
    finally:
        if con is not None:
            con.close()
    return 0


def cmd_codemap_scan(con: sqlite3.Connection, cmd: str, args: list[str]) -> int:
    o = usage.parse("codemap-scan", args)
    if "--out" in o and not o["--out"].strip():
        raise core.BadOption("--out needs a folder path")
    paths = o["_"]
    if not paths:
        print("give the source folder(s) to scan, e.g. qa-mem codemap-scan ~/work/traffic-ui ~/work/traffic-api")
        return 2
    from . import plugin_log, scan

    out = o.get("--out") or core.ensure_qa_out(plugin_log.resolve_project()) / "init"  # the init map
    print(json.dumps(scan.codemap_scan(con, paths, out, o.get("--full", False)), indent=1))
    return 0


def cmd_blindspots(con: sqlite3.Connection, cmd: str, args: list[str]) -> int:
    o = usage.parse("blindspots", args)
    if len(o["_"]) > 1:
        raise core.BadOption("blindspots takes at most one route")
    from . import gaps

    print(gaps.blindspots(con, o["_"][0] if o["_"] else None, o.get("--json", False)))
    return 0


def cmd_gaps(con: sqlite3.Connection, cmd: str, args: list[str]) -> int:
    o = usage.parse("gaps", args)
    if o["_"]:
        raise core.BadOption("gaps takes no positional arguments")
    top = None
    if "--top" in o:
        top = usage.count(o, "--top")
        if top < 1:
            raise core.BadInput("--top must be a whole number >= 1")
    from . import gaps

    print(gaps.gaps(con, changed_only=o.get("--changed", False), top=top, as_json=o.get("--json", False)))
    return 0


def cmd_locators(con: sqlite3.Connection, cmd: str, args: list[str]) -> int:
    if len(args) > 1:
        return usage.error(cmd)
    from . import locators

    print(locators.listing(con, args[0] if args else ""))
    return 0


def cmd_dispatch(con: sqlite3.Connection, cmd: str, args: list[str]) -> int:
    from . import run_folder

    o = usage.parse("dispatch", args)
    if len(o["_"]) != 1 or not o.get("--route") or ("--mode" in o and run_folder.mode(o["--mode"]) is None):
        return usage.error(cmd)
    if "--cases" in o and o.get("--all"):
        return usage.error(cmd, "--cases and --all can't go together")
    ids = [x for x in re.split(r"[,\s]+", o["--cases"]) if x] if "--cases" in o else None
    from . import brief, ops

    print(
        json.dumps(
            ops.dispatch(
                con,
                o["_"][0],
                o["--route"],
                brief.Order(
                    mode=o.get("--mode"),
                    focus=o.get("--focus"),
                    faults=o.get("--faults", False),
                    known_bugs=o.get("--known-bugs") or "",
                    open_record=o.get("--open-record", False),
                    target_route=o.get("--target-route"),
                    case_ids=ids,
                    all_cases=o.get("--all", False),
                ),
            )
        )
    )
    return 0


def cmd_search(con: sqlite3.Connection, cmd: str, args: list[str]) -> int:
    if not args:
        return usage.error(cmd)
    from . import memory

    print(memory.search(con, " ".join(args)))
    return 0


def cmd_bugs(con: sqlite3.Connection, cmd: str, args: list[str]) -> int:
    if len(args) > 1:
        return usage.error(cmd)
    status = args[0].upper() if args else "OPEN"
    if status != "ALL" and status not in core.STATUSES:
        print(f"unknown status '{args[0]}'; use one of {sorted(core.STATUSES)} or ALL")
        return 2
    from . import bug_memory

    print(bug_memory.listing(con, status))
    return 0


def cmd_bug_status(con: sqlite3.Connection, cmd: str, args: list[str]) -> int:
    from . import workspace

    o = usage.parse("bug-status", args)
    pos = o["_"]
    if len(pos) not in (2, 3) or (len(pos) == 3 and "--jira" in o):
        return usage.error(cmd)
    prefix, status = pos[0].lower(), pos[1].upper()
    jira_raw = o["--jira"] if "--jira" in o else (pos[2] if len(pos) == 3 else None)
    jira_key = None
    if jira_raw is not None:
        jira_key = jira_raw.strip().upper() if jira_raw.strip().isascii() else jira_raw.strip()
        if not workspace.KEY_RE.fullmatch(jira_key):
            raise core.BadInput(f"bug-status: not a Jira key: {jira_raw!r} (use e.g. PROJ-123)")
    if not re.fullmatch(r"[0-9a-f]{4,12}", prefix) or status not in core.STATUSES:
        print(f"need a hex hash prefix (4-12 chars) and a status in {sorted(core.STATUSES)}")
        return 2
    from . import bug_memory

    if jira_key is not None and status not in bug_memory.SYNCED_STATUSES:
        raise core.BadInput(
            f"bug-status: a Jira key belongs to {', '.join(bug_memory.SYNCED_STATUSES)} (not {status}; bug-sync ignores {status})"
        )
    done, why = bug_memory.set_status(con, prefix, status, jira_key)
    print(why)
    return 0 if done else 1


def cmd_bug_sync(con: sqlite3.Connection, cmd: str, args: list[str]) -> int:
    o = usage.parse("bug-sync", args)
    if o["_"]:
        raise core.BadOption("bug-sync takes no positional arguments")
    if o.get("--jql"):
        from . import bug_memory

        jql = bug_memory.sync_jql(con)
        if jql:
            print(jql)
        else:  # stdout stays empty for the pipe; found live: it said nothing at all
            print("no FILED bugs with a Jira key to sync", file=sys.stderr)
        return 0
    try:
        data = json.loads(sys.stdin.read())
    except (OSError, ValueError, RecursionError) as e:
        raise core.BadInput(f"bug-sync: can't read Jira JSON ({e})") from e
    from . import memory

    print(memory.bug_sync(con, data))
    return 0


def cmd_inbox_sync(con: sqlite3.Connection, project: str) -> int:
    """`qa-mem inbox <project>`: the inbox search with read-only acli into INBOX.md, then bug-sync."""
    from . import inbox

    print(inbox.inbox_sync(con, project))
    return 0


def cmd_prep(con: sqlite3.Connection, cmd: str, args: list[str]) -> int:
    o = usage.parse("prep", args)
    query = str(o.get("--query") or "").strip()
    if not o["_"] or (len(o["_"]) < 2 and not query):  # a project, and tickets or a description
        return usage.error(cmd)
    from . import inbox

    if "--workspace" in o and not o["_"][1:]:
        raise core.BadInput("--workspace needs a ticket: its siblings are the repos whose commits name it")
    said = inbox.prep(
        con, o["_"][0], o["_"][1:], query=query, repos=o.get("--repo") or (), workspaces=o.get("--workspace") or ()
    )
    print(json.dumps(said, indent=1, ensure_ascii=False))
    return 0


def cmd_ingest(con: sqlite3.Connection, cmd: str, args: list[str]) -> int:
    if len(args) != 1:
        return usage.error(cmd)
    from . import ingest, scrub

    # Same scrubbing as the hook path, so secrets stay out of the DB and hashes match `qa-mem hash`.
    try:
        ingest.ingest(
            con,
            scrub.redact_json(json.loads(Path(args[0]).read_text(encoding="utf-8-sig"))),
            ingest.finished(Path(args[0]).stat().st_mtime),  # when it ran, as the hook dates it: not when it is loaded
            run_dir=Path(args[0]).resolve().parent,
            src=Path(args[0]).resolve(),
        )
    except (OSError, ValueError, RecursionError) as e:  # ValueError: not JSON, or a field ingest rejects
        usage.log_cli_error("ingest", 2, f"{type(e).__name__}: {core.short(e, 200)}")
        print(f"qa-mem: ingest: can't save {args[0]} ({type(e).__name__}: {core.short(e, 200)})", file=sys.stderr)
        return 2
    print("ingested")
    return 0


def cmd_trace_save(con: sqlite3.Connection, cmd: str, args: list[str]) -> int:
    from . import workspace

    o = usage.parse("trace-save", args)
    if o.get("--stdin"):
        if len(o["_"]) != 1:
            return usage.error(cmd)
        raw = sys.stdin.read()
    else:
        if len(o["_"]) != 2:
            return usage.error(cmd)
        raw = o["_"][1]
    proj = workspace.project_dir(o["_"][0])
    try:
        data = json.loads(raw)
    except (OSError, ValueError, RecursionError) as e:
        raise core.BadInput(f"trace-save: invalid JSON ({e})") from e
    if not isinstance(data, dict):
        raise core.BadInput("trace-save: payload must be a JSON object")
    from . import codemap, scrub, trace_memory

    clean = scrub.redact_json(data)
    cfg = core.config()
    fallbacks = [str(proj), *core.strs(cfg, "sourcePaths"), *(r for r, _, _ in codemap.codemap_repos(con))]
    try:
        res = trace_memory.save_trace(con, clean, source_kind="trace", fallback_repos=fallbacks)
    except ValueError as e:
        raise core.BadInput(f"trace-save: {e}") from e
    print(json.dumps(res, ensure_ascii=False))
    return 0


def cmd_traces(con: sqlite3.Connection, cmd: str, args: list[str]) -> int:
    o = usage.parse("traces", args)
    if len(o["_"]) > 1:
        return usage.error(cmd)
    from . import trace_memory

    print(trace_memory.list_traces(con, o["_"][0] if o["_"] else None, as_json=o.get("--json", False)))
    return 0


def cmd_stale(con: sqlite3.Connection, cmd: str, args: list[str]) -> int:
    if not args:
        return usage.error(cmd)
    build = core.norm_build(" ".join(args))  # normalised like ingest, so it matches stored builds
    if not any(c.isalnum() for c in build):  # `stale --`: a build names a version, no punctuation alone (#208)
        return usage.error(cmd, f"not a build: {build!r}")
    if build == core.UNKNOWN:
        print("give the deployed build, e.g. qa-mem stale 1.43.0")
        return 2
    from . import memory

    memory.set_build(con, build)
    print(f"current build set to {build}; older knowledge marked stale")
    return 0


HANDLERS = {  # the commands that open the memory DB
    "card": cmd_card,
    "bug-match": cmd_bug_match,
    "history": cmd_history,
    "hotspots": cmd_hotspots,
    "signals": cmd_signals,
    "patterns": cmd_patterns,
    "questions": cmd_questions,
    "answer": cmd_answer,
    "remember": cmd_remember,
    "forget": cmd_forget,
    "code": cmd_code,
    "codemap-forget": cmd_codemap_forget,
    "blindspots": cmd_blindspots,
    "gaps": cmd_gaps,
    "locators": cmd_locators,
    "dispatch": cmd_dispatch,
    "search": cmd_search,
    "bugs": cmd_bugs,
    "bug-status": cmd_bug_status,
    "bug-sync": cmd_bug_sync,
    "prep": cmd_prep,
    "trace-save": cmd_trace_save,
    "traces": cmd_traces,
    "stale": cmd_stale,
}
