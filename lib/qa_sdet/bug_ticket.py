"""qa-bug: a Jira bug ticket from a run's bug draft, a Markdown report or a description. `bug-context` gathers what
the ticket rests on (read-only), `bug-stage` turns the reviewed Markdown into Jira's document format (ADF) in an
owner-only file under qa-out/bug-drafts/ with the hash the user approves, and `bug-submit` creates exactly that
ticket: the plugin's one Jira write, which the guard holds for the user (references/jira-bug-ticket.md)."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from . import (
    audit,
    bug_draft,
    bug_memory,
    bug_standing,
    core,
    jira,
    jira_dups,
    memory,
    plan_file,
    results,
    run_folder,
    scrub,
    source_files,
    trace,
    workspace,
)

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:
    from typing import Any

    from .contracts import JsonObj

BUG_DRAFTS_DIR = "bug-drafts"  # in core.RUN_ROOTS_ONLY: never a run folder
SOURCE_CAP = 60_000  # characters of a source file the context carries
TEXT_SUFFIXES = {".md", ".markdown", ".txt"}  # a bug report is text: never a JSON, YAML or key file
KEY_RE = re.compile(r"[A-Z][A-Z0-9_]*")
ISSUE_RE = re.compile(r"\b[A-Z][A-Z0-9_]+-\d+\b")
SUMMARY_CAP = 255  # Jira's summary field


@core.record
class ContextRequest:
    """What `qa-mem bug-context` works from: one of a file, a run's bug (by folder or ticket key) or a description."""

    file: Path | None = None  # a bug draft (<run-folder>/bugs/BUG-n.md) or any Markdown bug report
    run: str | None = None  # a run folder (path or name), with `bug`
    ticket: str | None = None  # a ticket key whose folder holds the run, with `bug`
    bug: str | None = None  # BUG-n, or n
    query: str = ""  # a description in the user's words
    route: str = ""  # the page it happens on, when known
    dup_check: bool = True  # search Jira for possible duplicates (read-only acli)
    jira_project: str = ""  # explicit Jira project key (overrides config jiraProject)
    searches: tuple[str, ...] = ()  # optional agent-supplied alternative search phrases (--search)


@core.record
class StageRequest:
    """What `qa-mem bug-stage` stages: the reviewed ticket (its first line `# <summary>`) and its Jira fields."""

    ticket: Path  # the ticket's Markdown file
    jira_project: str = ""  # the Jira project key; else the config's jiraProject
    parent: str = ""  # a parent work item's key
    link: str = ""  # the story to link it to (jiraBugLinkType) once created
    labels: tuple[str, ...] = ()
    priority: str = ""  # sent as the priority field only when given (a project's screen may refuse it)
    bug_hash: str = ""  # the memory DB's bug, marked FILED once created
    run: str | None = None  # a run folder (path or name), with `bug`: its bug's evidence files are listed to attach
    bug: str | None = None  # BUG-n, or n, with `run`
    allow_duplicate: bool = False  # stage it even when the run's duplicate check says it is a confirmed duplicate


# ---------- reading: bug-context
def _read_source(path: Path) -> str:
    """A bug report's text, never a secret file, the qa-sdet config or data, or a credential folder's."""
    real = Path(os.path.realpath(path))
    if source_files.is_secret_path(real):
        raise core.BadInput(f"bug-context: {path} looks like a secret or qa-sdet's own file; give the bug report")
    if real.suffix.lower() not in TEXT_SUFFIXES:
        raise core.BadInput(f"bug-context: {path} is no Markdown or text file (.md, .markdown, .txt)")
    if not real.is_file():
        raise core.BadInput(f"bug-context: no such file: {path}")
    try:
        return scrub.redact(real.read_text(encoding="utf-8", errors="replace")[:SOURCE_CAP])
    except OSError as e:
        raise core.BadInput(f"bug-context: can't read {path} ({e.strerror})") from e


def _bug_id(raw: str | None, what: str = "bug-context") -> str:
    m = re.fullmatch(r"(?:BUG-)?(\d+)", str(raw or "").strip(), re.I)
    if not m:
        raise core.BadInput(f"{what}: not a bug id: {raw!r} (BUG-1, or 1)")
    return f"BUG-{m.group(1)}"


def _draft_of(project: Path, req: ContextRequest) -> Path | None:
    """The bug draft a --run or --ticket with --bug names, or None for a file or a description."""
    if req.run is None and req.ticket is None:
        return None
    bid, qa_out = _bug_id(req.bug), core.qa_out_of(project)
    if req.ticket is not None:
        found = workspace.unique_ticket_folder(qa_out, req.ticket, "bug-context")
        if found is None and len(archived := workspace.archive_folders_for(qa_out, req.ticket)) == 1:
            return bug_draft.file(
                archived[0], bid
            )  # read where qa-inbox archived it (no run folder's place): nothing moves
        if found is None:
            raise core.BadInput(f"bug-context: 0 folders for {req.ticket} in {qa_out}; give --run <folder>")
        run = found
    else:
        run = workspace.resolve_run_dir(project, str(req.run), "bug-context")
    return bug_draft.file(run_folder.require_dir(run, "bug-context", need_data=False), bid)


def _attachments(paths) -> list[str]:
    """The files among `paths` worth attaching: each once, real and not empty, never a secret store, the qa-sdet config
    or a credential folder's file (source_files.is_secret_path), whatever the text names."""
    real = [Path(p) for p in paths if _exists(Path(p)) and bug_draft.has_image(Path(p))]
    return list(dict.fromkeys(str(p.resolve()) for p in real if not source_files.is_secret_path(p)))


def _run_files(run: Path, bid: str, entry: JsonObj) -> list[Path]:
    """The evidence files of the run's bug `bid` (its merged `entry`, for the image it names) to attach by hand, in the
    order bug_draft.evidence gives: a ticket names no local path (references/jira-bug-ticket.md)."""
    return [run / rel for rel, _ in bug_draft.evidence(run, {"id": bid, "evidence": entry.get("evidence")})]


def _staged_run_files(project: Path, req: StageRequest) -> tuple[list[Path], str]:
    """bug-stage's --run with --bug: (that bug's evidence files (_run_files), the memory bug it files: --bug-hash,
    checked against the run's, else the run's); ([], --bug-hash) without them. Refused when the run's duplicate check
    recorded it as a confirmed duplicate and that verdict counts (bug_standing.check_of: none on a BUG-n two bugs
    share), unless `allow_duplicate`."""
    given = req.bug_hash.strip().lower()
    if given and core.given_hash(given) != given:
        raise core.BadInput(f"bug-stage: --bug-hash is not a bug hash (4 to 12 hex digits): {req.bug_hash!r}")
    if req.run is None and req.bug is None:
        return [], given
    if req.run is None or req.bug is None:
        raise core.BadInput("bug-stage: a run's bug is --run <folder> with --bug BUG-n, both")
    bid = _bug_id(req.bug, "bug-stage")
    run = run_folder.require_dir(workspace.resolve_run_dir(project, req.run, "bug-stage"), "bug-stage", need_data=False)
    merged = results.folder_results(run, results.load_run(run), judged=False)
    entry = next((b for b in merged.bugs if b["id"] == bid), {})
    own = results.stored_hash(entry) if entry else ""
    if given and own and not (own.startswith(given) or given.startswith(own)):
        raise core.BadInput(f"bug-stage: --bug-hash {given} is not {bid}'s ({own}) in {run.name}")
    dup = bug_standing.check_of(bid, merged.bugs, jira_dups.load_dups(run))
    said = dup.assessment if dup else None
    if said and said.verdict == "confirmed_duplicate" and not req.allow_duplicate:
        raise core.BadInput(
            f"bug-stage: {bid} is a confirmed duplicate of {said.match or 'a Jira ticket'} (dup-check): comment there "
            "instead, or pass --allow-duplicate when the user wants a new ticket anyway"
        )
    return _run_files(run, bid, entry), given or own


def _exists(p: Path) -> bool:
    try:
        return p.exists()
    except (OSError, ValueError):  # a name too long, a NUL
        return False


def _is_file(p: Path) -> bool:
    try:
        return p.is_file()
    except (OSError, ValueError):
        return False


def _run_context(draft: Path, text: str) -> tuple[JsonObj, list[str], list[str], bool]:
    """(the run's part of the context, its attachments, the audit's warnings, whether a sighting recorded the bug's
    route: else it is its run's target, a guess) of a draft in <run-folder>/bugs/."""
    run, bid = draft.parent.parent, draft.stem
    d = results.load_run(run)
    merged = results.folder_results(run, d, judged=False)  # the bug its sightings make, and the merged cases
    parsed = bug_draft.parse(text)
    said = parsed.title.lower()
    entry = next((b for b in merged.bugs if b["id"] == bid), None) or next(
        (b for b in merged.bugs if " ".join(str(b.get("title") or "").split()).lower() == said), {}
    )
    failed = results.bug_cases({**entry, "id": bid}, merged.cases)
    dups = bug_standing.check_of(bid, merged.bugs, jira_dups.load_dups(run))  # no verdict for a shared BUG-n
    warnings = [
        p
        for _, p in bug_draft.lint(text)
        + audit.oracle_issues(parsed, d.plan, core.as_text(entry.get("classification")))
    ]
    files = _run_files(run, bid, entry)
    out = {
        "run_dir": str(run.resolve()),
        "bug": bid,
        "entry": scrub.redact_json(entry),
        "failed_cases": scrub.redact_json(failed),
        "tickets": [t["key"] for t in plan_file.tickets(d.plan)],
        "cached_duplicates": scrub.redact_json(dups.to_dict()) if dups else None,
    }
    recorded = any(
        run_folder.bug_id(b) == entry.get("id") and core.norm_route(b.get("route"))
        for _, r in d.runs
        for b in results.entries(r, "bugs")
    )
    return out, _attachments(files), warnings, recorded


def _memory(route: str, symptom: str) -> JsonObj:
    """The memory DB's likely matches, read-only (never made): [] without a DB."""
    try:
        con = core.connect_ro()
    except (OSError, core.sqlite3.Error):
        con = None
    if con is None:
        return {"db": False, "matches": []}
    try:
        hits = memory.bug_matches(con, route or "/", symptom)[:5] if symptom else []
    finally:
        con.close()
    keep = ("hash", "page", "title", "status", "jira_key", "severity")
    return {"db": True, "matches": [{k: row[k] for k in keep} for _, row in hits]}


def _is_draft_dir(d: Path) -> bool:
    """Whether `d` is an active run folder or an archived ticket folder (`qa-out/archive/<KEY>-<slug>`)."""
    try:
        if core.is_run_dir(d):
            return True
        if d.is_symlink() or d.parent.is_symlink():
            return False
        real = Path(os.path.realpath(d))
    except (OSError, ValueError):
        return False
    return real.parent.name == core.ARCHIVE_DIR and real.parent.parent.name == "qa-out"


def bug_context(project: str | Path, req: ContextRequest) -> JsonObj:
    """Everything a ticket rests on, in one read: the source text, a draft's run (its bug entry, failed cases,
    attachments, cached duplicates and audit warnings), the memory DB's matches, the Jira config, a duplicate search
    and the local files to attach by hand. Reads only: no DB, qa-out or Jira write."""
    proj = workspace.project_dir(project)
    cfg = core.config()
    draft = _draft_of(proj, req)
    path = draft or (Path(req.file).expanduser() if req.file else None)
    if path is None and not req.query.strip():
        raise core.BadInput("bug-context: give a file, --run or --ticket with --bug, or --query '<what happens>'")
    text = _read_source(path) if path else scrub.redact(req.query.strip())
    is_draft = path is not None and path.parent.name == "bugs" and _is_draft_dir(path.parent.parent)
    run, files, warnings, recorded = _run_context(path, text) if is_draft and path else (None, [], [], False)
    if path and not is_draft:
        _, found, _ = strip_local_refs(text, [path.parent, proj])
        files = _attachments(found)
    # a run's draft is read leniently; a report's or a description's title is on its line 1 or nowhere (a `# ` line
    # further down may be a fenced comment or a section), else its first line is
    parsed = bug_draft.parse(text) if is_draft else None
    head = parsed.title if parsed else bug_draft.first_title(text)
    title = (head or (text.splitlines()[0] if text.strip() else "")).strip()[:SUMMARY_CAP]
    routes = list(dict.fromkeys([*([scrub.redact(req.route)] if req.route else []), *trace.named_routes(text)]))
    if run and run["entry"].get("route"):  # a recorded route first; the run's target after the page the text names
        route = str(run["entry"]["route"])
        routes = [route, *routes] if recorded else list(dict.fromkeys([*routes, route]))
    tickets = run["tickets"] if run else []
    signals = jira_dups.extract_signals(
        text,
        title=title,
        draft=parsed,
        route=routes[0] if routes else "",
        entry=run["entry"] if run else None,
        failed_cases=run["failed_cases"] if run else (),
        extra_searches=req.searches,
    )
    return {
        "source": {
            "kind": "draft" if is_draft else "markdown" if path else "text",
            "path": str(path or ""),
            "title": title,
            "text": text,
        },
        "run": run,
        "routes": list(dict.fromkeys(routes)),
        "audit_warnings": warnings,
        "memory": _memory(
            routes[0] if routes else "", " ".join(x for x in (title, parsed.actual if parsed else "") if x)
        ),
        "jira_config": {
            "project": str(cfg.get("jiraProject") or ""),
            "base_url": core.jira_base_url(cfg.get("jiraBaseUrl")),
            "link_type": str(cfg.get("jiraBugLinkType") or ""),
            "ac_field": str(cfg.get("jiraBugAcField") or ""),
        },
        "link_ticket": tickets[0] if len(tickets) == 1 else "",
        "jira_duplicates": jira_dups.for_bug_context(
            signals,
            cfg,
            run,
            explicit_project=req.jira_project,
            searches=req.searches,
            enabled=req.dup_check,
        ),
        "manual_attachments": files,
        "rules": scrub.redact(workspace.read_rules(proj)),
    }


# ---------- Markdown to ADF (Atlassian Document Format v1), what acli's --from-json takes as a description
UNQUOTED = r"[^\s)\]>`'\"]"
LOCAL_LINK_RE = re.compile(r"(!?)\[([^\][\n]*)\]\(\s*(?!https?://|mailto:)([^)\s]+)\s*\)")
FILE_URL_RE = re.compile(r"file:(?://)?(/" + UNQUOTED + "+)")
HOME_RE = re.compile(r"(?<![\w/])(?:~|\$HOME|\$\{HOME\})(/" + UNQUOTED + "+)")
REL_PATH_RE = re.compile(
    r"(?<![\w/.])(?:\.{1,2}/)*(?:qa-out|evidence|repro|bugs|scratch|"
    + re.escape(run_folder.DATA)
    + ")/"
    + UNQUOTED
    + "+"
)
ABS_PATH_RE = re.compile(r"(?<![\w/.~$])/(?:[\w.@+-]+/)+[\w.@+-]*")
LOCAL_ROOTS = {"home", "Users", "tmp", "var", "mnt", "opt", "srv", "root", "Volumes", "private", "media", "workspace"}
_FILE_EXT_RE = re.compile(r"\.[A-Za-z][A-Za-z0-9]{0,7}$")
_ARTIFACT_PARTS = {"qa-out", "evidence", "repro", "bugs", "scratch", run_folder.DATA}
_HTTP_PREFIX_RE = re.compile(r"\b(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)[ \t]+$", re.I)
_ROUTE_PREFIX_RE = re.compile(r"(?:^|[\n·\s])\*{0,2}route:?\*{0,2}[ \t]*`?$", re.I)


def _looks_local_file(path: str) -> bool:
    """Whether an absolute `/...` path is a local file rather than an app route under a local-root name."""
    parts = [p for p in path.split("/") if p]
    if len(parts) < 2:
        return False
    if _is_file(Path(path)):
        return True
    if parts[0] not in LOCAL_ROOTS:
        return False
    return bool(
        _FILE_EXT_RE.search(parts[-1])
        or any(p.startswith(".") for p in parts[1:])
        or any(p in _ARTIFACT_PARTS for p in parts[1:])
    )


def strip_local_refs(md: str, bases) -> tuple[str, list[str], list[str]]:
    """(text, local paths, warnings): links and paths to local files taken out of a ticket's text (Jira can't open
    them), each file's name left in its place, and the paths resolved against `bases` for the attachment list. An
    absolute path counts when it is a file on disk or a file-shaped path under a home, temp or mount folder: app routes
    such as `/api/zones/7`, `/form`, `/home/dashboard` and `/workspace/projects/5` stay."""
    found: list[str] = []
    home = str(Path.home())

    def keep(raw: str) -> str:
        p = Path(raw)
        hits = [p] if p.is_absolute() else [Path(b) / p for b in bases]
        found.append(str(next((h for h in hits if _exists(h)), hits[0] if hits else p)))
        return p.name

    def link(m: re.Match) -> str:
        if m.group(3).startswith("data:"):  # an inline image: nothing to attach, nothing to keep
            return m.group(2) or "(image)"
        name = keep(m.group(3))
        return f"(attachment: {name})" if m.group(1) else f"{m.group(2) or name} (attachment: {name})"

    def absolute(m: re.Match) -> str:
        path = m.group(0)
        before = m.string[max(0, m.start() - 40) : m.start()]
        if _HTTP_PREFIX_RE.search(before) or _ROUTE_PREFIX_RE.search(before):
            return path
        return keep(path) if len(path) > 1 and _looks_local_file(path) else path

    out = LOCAL_LINK_RE.sub(link, md)
    out = FILE_URL_RE.sub(lambda m: keep(m.group(1)), out)
    out = HOME_RE.sub(lambda m: keep(home + m.group(1)), out)
    out = REL_PATH_RE.sub(lambda m: keep(m.group(0)), out)
    out = ABS_PATH_RE.sub(absolute, out)
    warnings = (
        [f"{len(found)} local file reference(s) taken out of the description: attach them by hand"] if found else []
    )
    return out, list(dict.fromkeys(found)), warnings


# a link's destination keeps one level of balanced parentheses (`Foo_(bar)`), and a bare web URL is text as written,
# read before the emphasis rules so its underscores stay in it (#221)
INLINE_RE = re.compile(
    r"\\(?P<esc>[\\`*_\[\]()~|])|`(?P<code>[^`]+)`|"
    r"\[(?P<text>[^\][\n]+)\]\((?P<href>(?:[^()\s]|\([^()\s]*\))+)\)|(?P<url>\bhttps?://\S+)|\*\*(?P<strong>.+?)\*\*|"
    r"(?<![*\w])\*(?P<em>[^*\s](?:[^*]*[^*\s])?)\*(?![*\w])|(?<!\w)_(?P<em2>[^_\s](?:[^_]*[^_\s])?)_(?!\w)"
)
_CODE_OR_ESC_RE = re.compile(r"\\.|`[^`]+`")


def _inline(text: str, marks=()) -> list[JsonObj]:
    """Text nodes with their marks (strong, em, code, link); never an empty one."""
    nodes: list[JsonObj] = []

    def add(t, ms):
        if not t:
            return
        mk = [dict(m) for m in ms]
        if nodes and nodes[-1].get("marks", []) == mk:
            nodes[-1]["text"] += t
        else:
            nodes.append({"type": "text", "text": t, **({"marks": mk} if mk else {})})

    pos = 0
    for m in INLINE_RE.finditer(text):
        add(text[pos : m.start()], marks)
        if m.group("esc") is not None or m.group("url") is not None:
            add(m.group("esc") or m.group("url"), marks)
        elif m.group("code") is not None:
            add(
                m.group("code"), (*[k for k in marks if k["type"] == "link"], {"type": "code"})
            )  # ADF: code + link only
        elif m.group("text") is not None:
            href = m.group("href")
            ms = (
                (*marks, {"type": "link", "attrs": {"href": href}})
                if re.match(r"(?:https?://|mailto:)", href, re.I)
                else marks
            )
            nodes += _inline(m.group("text"), ms)
        else:
            kind = "strong" if m.group("strong") is not None else "em"
            more = () if any(k["type"] == kind for k in marks) else ({"type": kind},)  # a mark is never set twice
            nodes += _inline(m.group("strong") or m.group("em") or m.group("em2") or "", (*marks, *more))
        pos = m.end()
    add(text[pos:], marks)
    return nodes


def _norm_para(text: str) -> str:
    """Collapse whitespace outside inline code spans so `` `a  b` `` keeps its spacing."""
    out, pos = [], 0
    for m in _CODE_OR_ESC_RE.finditer(text):
        out.append(re.sub(r"\s+", " ", text[pos : m.start()]))
        out.append(m.group(0))
        pos = m.end()
    out.append(re.sub(r"\s+", " ", text[pos:]))
    return "".join(out).strip()


def _para(text: str) -> JsonObj:
    return {"type": "paragraph", "content": _inline(_norm_para(text))}


LIST_RE = re.compile(r"([ \t]*)([-*+]|\d+[.)])[ \t]+(.*)")


def _indent(ws: str) -> int:
    return len(ws.expandtabs(4))


LIST_DEPTH = 6  # deeper items stay at the sixth level


def _list(lines: list[str], i: int, indent: int, depth: int = 1) -> tuple[JsonObj, int]:
    """One list (bullet or ordered) from line i at `indent`; a more indented item nests in the item before it."""
    ordered, start = bool(re.match(r"\d", LIST_RE.match(lines[i]).group(2))), i  # type: ignore[union-attr]
    items: list[JsonObj] = []
    while i < len(lines) and (m := LIST_RE.match(lines[i])) and _indent(m.group(1)) >= indent:
        if _indent(m.group(1)) > indent and items and depth < LIST_DEPTH:
            sub, i = _list(lines, i, _indent(m.group(1)), depth + 1)
            items[-1]["content"].append(sub)
            continue
        if bool(re.match(r"\d", m.group(2))) != ordered:
            break
        items.append({"type": "listItem", "content": [_para(m.group(3))]})
        i += 1
    if not ordered:
        return {"type": "bulletList", "content": items}, i
    # a list that goes on after a code block keeps its number (found by the code audit: the approved `3. Reload the
    # page` reached Jira as step 1)
    first = int(re.match(r"\d+", LIST_RE.match(lines[start]).group(2)).group())  # type: ignore[union-attr]
    return {"type": "orderedList", **({"attrs": {"order": first}} if first != 1 else {}), "content": items}, i


def _table_cells(row: str) -> list[str]:
    """Split a pipe-table row into cells: `\\|` is a literal pipe and `|` inside inline `` `code` `` stays."""
    s = row.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith(r"\|"):
        s = s[:-1]
    cells, buf, code, i = [], [], 0, 0
    while i < len(s):
        ch = s[i]
        if ch == "`":
            j = i
            while j < len(s) and s[j] == "`":
                j += 1
            ticks = j - i
            code = 0 if code == ticks else (ticks if code == 0 else code)
            buf.append(s[i:j])
            i = j
        elif not code and ch == "\\" and i + 1 < len(s) and s[i + 1] == "|":
            buf.append("|")
            i += 2
        elif not code and ch == "|":
            cells.append("".join(buf).strip())
            buf = []
            i += 1
        else:
            buf.append(ch)
            i += 1
    cells.append("".join(buf).strip())
    return cells


def _table(rows: list[str]) -> JsonObj:
    # only the second row can be the header delimiter: later rows like `| - | - | - |` or `|  |  |` are real data
    has_sep = len(rows) > 1 and bool(sep := _table_cells(rows[1])) and all(re.fullmatch(r":?-+:?", c) for c in sep)
    body = [rows[0], *rows[2:]] if has_sep else rows
    kind = lambda n: "tableHeader" if n == 0 and has_sep else "tableCell"
    return {
        "type": "table",
        "content": [
            {"type": "tableRow", "content": [{"type": kind(n), "content": [_para(c)]} for c in _table_cells(r)]}
            for n, r in enumerate(body)
        ],
    }


def markdown_to_adf(md: str) -> JsonObj:
    """A ticket's Markdown as an ADF v1 document: headings, paragraphs, bold, italic, code, web links, bullet and
    numbered lists (nested by indentation), fenced code, rules and pipe tables. Anything else is a paragraph."""
    lines, out, i = md.replace("\r\n", "\n").split("\n"), [], 0
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            i += 1
        # a fence is 3 or more backticks, its line holding no other one (CommonMark): "```npm test``` fails" is a
        # paragraph; it ends at a line of as many, so ```` holds a ``` line as code
        elif fence := re.match(r"\s*(`{3,}(?!.*`)|~{3,})\s*([\w+-]*)", line):
            end = next((k for k in range(i + 1, len(lines)) if lines[k].strip().startswith(fence.group(1))), len(lines))
            code = "\n".join(lines[i + 1 : end])
            node: JsonObj = {"type": "codeBlock", "content": [{"type": "text", "text": code}] if code else []}
            out.append({**node, "attrs": {"language": fence.group(2)}} if fence.group(2) else node)
            i = end + 1
        elif h := re.match(r"(#{1,6})[ \t]+(.*)", line):
            out.append(
                {"type": "heading", "attrs": {"level": len(h.group(1))}, "content": _inline(_heading(h.group(2)))}
            )
            i += 1
        elif re.fullmatch(r"\s*([-*_])(\s*\1){2,}\s*", line):
            out.append({"type": "rule"})
            i += 1
        elif LIST_RE.match(line):
            node, i = _list(lines, i, _indent(LIST_RE.match(line).group(1)))  # type: ignore[union-attr]
            out.append(node)
        elif line.lstrip().startswith("|"):
            end = next((k for k in range(i, len(lines)) if not lines[k].lstrip().startswith("|")), len(lines))
            out.append(_table(lines[i:end]))
            i = end
        else:
            end = i + 1
            while (
                end < len(lines)
                and lines[end].strip()
                and not re.match(r"[ \t]*(?:#{1,6}[ \t]|```|~~~|\||(?:[-*+]|\d+[.)])[ \t])", lines[end])
            ):
                end += 1
            out.append(_para(" ".join(lines[i:end])))
            i = end
    return {
        "type": "doc",
        "version": 1,
        "content": [n for n in out if n.get("content") != [] or n["type"] in ("rule", "codeBlock")],
    }


def _heading(text: str) -> str:
    """A heading's text without its closing #s (`## Steps ##`), in linear time on any line."""
    text = text.rstrip()
    bare = text.rstrip("#")
    return bare.rstrip() if bare != text and (not bare or bare[-1] in " \t") else text


# ---------- staging: bug-stage
def approval_hash(payload: JsonObj, meta: JsonObj) -> str:
    """What the user approves: the payload, the story it links (and its link type), the memory bug it marks and the
    files listed to attach by hand, their SHA-256's first 16 hex digits (any change gives another; a ticket with no
    file or link type hashes as before)."""
    what = {"payload": payload, "link": meta.get("link_ticket") or "", "bug_hash": meta.get("bug_hash") or ""}
    if "link_type" in meta:
        what["link_type"] = meta.get("link_type") or ""
    if files := meta.get("manual_attachments"):
        what["files"] = files
    canon = json.dumps(what, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()[:16]


def drafts_dir(project: Path, make: bool = False) -> Path:
    """qa-out/bug-drafts/, owner-only; refused when it is a link (it could point anywhere)."""
    qa_out = core.ensure_qa_out(project) if make else core.qa_out_of(project)
    d = qa_out / BUG_DRAFTS_DIR
    if d.is_symlink() or (d.exists() and not d.is_dir()):
        raise core.BadInput(f"{d} is a link or a file: move it away (qa-sdet keeps its ticket drafts there)")
    if make:
        d.mkdir(mode=0o700, exist_ok=True)
    return d


def _write_private(path: Path, text: str) -> None:
    """core.write, then owner-only: a staged ticket may quote the app's data."""
    core.write(path, text)
    os.chmod(path, 0o600)


def _section(md: str, title: str) -> str:
    m = re.search(rf"(?im)^#{{1,6}}\s+{re.escape(title)}\s*$\n(.*?)(?=^#{{1,6}}\s|\Z)", md, re.S)
    return m.group(1).strip() if m else ""


def stage_ticket(project: str | Path, req: StageRequest) -> JsonObj:
    """The reviewed ticket staged for approval: its secrets scrubbed, its local links taken out (their files listed
    to attach by hand), its Markdown converted to ADF, written owner-only to qa-out/bug-drafts/<name>.json with the
    approval hash bug-submit checks."""
    proj, cfg = workspace.project_dir(project), core.config()
    raw = _read_source(Path(req.ticket))
    # a JSON body pasted in the ticket (`"password": "…"`) too: scrub._scrub_file's rule for a draft
    head, body = bug_draft.head_and_body(scrub.redact_json_text(scrub.redact(raw)))
    m = re.match(r"#[ \t]+(.*)", head)
    title = _heading(m.group(1)) if m else ""
    if not title:
        raise core.BadInput("bug-stage: the ticket's first line must be '# <summary>'")
    bases = [Path(req.ticket).parent, proj]
    title, in_title, _ = strip_local_refs(title, bases)  # a path in the summary too
    summary = " ".join(title.split())
    if len(summary) > SUMMARY_CAP:
        raise core.BadInput(f"bug-stage: the summary is {len(summary)} characters; Jira takes {SUMMARY_CAP}")
    key = (req.jira_project or str(cfg.get("jiraProject") or "")).strip().upper()
    if not KEY_RE.fullmatch(key):
        raise core.BadInput("bug-stage: no Jira project key: set jiraProject in the config or pass --jira-project KEY")
    for name, v in (("--parent", req.parent), ("--link", req.link)):
        if v and not ISSUE_RE.fullmatch(v.strip().upper()):
            raise core.BadInput(f"bug-stage: {name} is not a Jira key: {v!r}")
    own, bug_hash = _staged_run_files(proj, req)
    text, found, warnings = strip_local_refs(body.strip(), bases)
    found = list(dict.fromkeys([*in_title, *found]))
    payload: dict[str, Any] = {
        "projectKey": key,
        "type": "Bug",
        "summary": summary,
        "description": markdown_to_adf(text),
    }
    if req.labels:
        payload["labels"] = [x for x in req.labels if x]
    if req.parent:
        payload["parentIssueId"] = req.parent.strip().upper()
    extra: dict[str, Any] = {"priority": {"name": req.priority}} if req.priority else {}
    ac_field, ac = str(cfg.get("jiraBugAcField") or "").strip(), _section(text, "Acceptance Criteria")
    if ac_field and ac:
        extra[ac_field] = markdown_to_adf(ac)
    if extra:
        payload["additionalAttributes"] = extra
    d = drafts_dir(proj, make=True)
    src = Path(req.ticket)
    # a run's draft (<run>/bugs/BUG-1.md, active or archived) is named by its run: every run has a BUG-1
    in_run = src.parent.name == "bugs" and _is_draft_dir(src.parent.parent)
    staged = d / f"{src.parent.parent.name + '-' if in_run else ''}{src.stem}.json"
    files = _attachments([*own, *found])  # the run's bug's own files first
    link_ticket = req.link.strip().upper()
    link_type = str(cfg.get("jiraBugLinkType") or "").strip() if link_ticket else ""
    meta: JsonObj = {"link_ticket": link_ticket, "bug_hash": bug_hash, "manual_attachments": files}
    if link_ticket:
        meta["link_type"] = link_type
    envelope = {
        "version": 1,
        "approval_hash": approval_hash(payload, meta),
        "created": core.now(),
        "acli_payload": payload,
        "description_md": text,
        "meta": meta,
        "submitted_key": None,
    }
    with workspace.qa_out_lock(d):  # one writer at a time: bug-submit marks the same file under this lock
        if staged.is_symlink():
            raise core.BadInput(f"bug-stage: {staged} is a link; move it away")
        if staged.is_file() and (done := _staged(proj, staged)[1].get("submitted_key")):
            raise core.BadInput(
                f"bug-stage: {staged.name} was submitted as {done}; write a new ticket under another name"
            )
        _write_private(staged, json.dumps(envelope, indent=1, ensure_ascii=False) + "\n")
    fields: JsonObj = {"type": payload["type"]}
    if "labels" in payload:
        fields["labels"] = payload["labels"]
    if "parentIssueId" in payload:
        fields["parent"] = payload["parentIssueId"]
    if req.priority:
        fields["priority"] = req.priority
    if link_ticket:
        fields["link"] = link_ticket
        if link_type:
            fields["link_type"] = link_type
    if ac_field and ac:
        fields["ac_field"] = ac_field
    if bug_hash:
        fields["bug_hash"] = bug_hash
    return {
        "staged": str(staged.resolve()),
        "approval_hash": envelope["approval_hash"],
        "project": key,
        "summary": summary,
        "fields": fields,
        "description_md": text,
        "manual_attachments": files,
        "missing_attachments": [p for p in found if str(Path(p).resolve()) not in files],
        "warnings": warnings,
    }


def _staged(project: Path, path: str | Path) -> tuple[Path, JsonObj]:
    """A staged ticket's file and envelope: a regular file directly in qa-out/bug-drafts/ (never a link)."""
    p, d = Path(path), drafts_dir(project)
    if p.is_symlink() or not p.is_file() or Path(os.path.realpath(p)).parent != Path(os.path.realpath(d)):
        raise core.BadInput(f"not a staged ticket in {d} (qa-out/bug-drafts/): {path}")
    try:
        env = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise core.BadInput(f"can't read the staged ticket {p} ({e})") from e
    if not isinstance(env, dict) or not isinstance(env.get("acli_payload"), dict):
        raise core.BadInput(f"{p} is no staged ticket (stage it again with qa-mem bug-stage)")
    return p, env


def discard_staged(project: str | Path, path: str | Path) -> bool:
    """An unsubmitted staged ticket removed (the user declined it)."""
    p, env = _staged(workspace.project_dir(project), path)
    if env.get("submitted_key"):
        raise core.BadInput(f"{p.name} was submitted as {env['submitted_key']}: kept as its record")
    p.unlink()
    return True


# ---------- the one Jira write: bug-submit
_RESULT_ENVELOPES = ("issue", "workItem", "result", "data")


def _created_keys(node) -> list[str]:
    """Candidate created-issue `key` values in acli's JSON answer: top-level `key`, a known wrapper object (`issue`,
    `workItem`, `result`, `data`), or a single-item list — never nested inside `fields` (like `fields.parent.key`)."""
    if isinstance(node, dict):
        if isinstance(node.get("key"), str):
            return [node["key"]]
        return [
            v["key"]
            for name in _RESULT_ENVELOPES
            if isinstance(v := node.get(name), dict) and isinstance(v.get("key"), str)
        ]
    if isinstance(node, list) and len(node) == 1 and isinstance(node[0], dict):
        return _created_keys(node[0])
    return []


def _created_key(out: str, project: str, sent: str) -> str:
    """The new ticket's key: a `key` of the project in acli's --json answer (never inside `fields` and never a key
    already quoted in the sent payload), else, for an answer that is no JSON, the one key of the project its text
    names that the ticket itself doesn't quote (a summary echoed back may name another ticket); "" when unsure. A JSON
    answer is never read as text: a message in it may name any ticket."""
    own = re.compile(rf"{re.escape(project)}-\d+")
    in_sent = lambda k: bool(re.search(rf"\b{re.escape(k)}\b", sent))
    try:
        parsed = json.loads(out)
    except (ValueError, RecursionError):
        named = {k for k in re.findall(rf"\b{re.escape(project)}-\d+\b", out) if not in_sent(k)}
        return named.pop() if len(named) == 1 else ""
    hits = [k for k in _created_keys(parsed) if own.fullmatch(k) and not in_sent(k)]
    return hits[0] if len(set(hits)) == 1 else ""


def _soft_error(out: str) -> str:
    """Jira's error in an answer acli gave with exit 0 (jira.search_error), or ''."""
    try:
        return jira.search_error(json.loads(out))
    except (ValueError, RecursionError):
        return ""


def _acli(acli: str, argv: list[str]) -> subprocess.CompletedProcess:
    # not a vulnerability (S4721): an argument list, no shell; the payload is a file, never a command word
    return subprocess.run([acli, *argv], capture_output=True, text=True, errors="replace", timeout=60)  # NOSONAR


def _after_create(acli: str, key: str, meta: JsonObj, cfg: JsonObj) -> tuple[str, str]:
    """(the story link's outcome, the memory DB's): each reported on its own, never undoing the ticket."""
    link_to = str(meta.get("link_ticket") or "")
    link_type = (
        str(meta.get("link_type") or "").strip()
        if "link_type" in meta
        else str(cfg.get("jiraBugLinkType") or "").strip()
    )
    link = ""
    if link_to and link_type:
        argv = ["jira", "workitem", "link", "create", "--out", key, "--in", link_to, "--type", link_type, "--yes"]
        try:
            r = _acli(acli, argv)
        except (subprocess.TimeoutExpired, OSError) as e:  # the ticket exists: its key and memory still follow
            link = f"link to {link_to} not confirmed ({type(e).__name__}): check {key} in Jira"
        else:
            soft = _soft_error(r.stdout or "") if r.returncode == 0 else ""
            link = (
                f"linked to {link_to} ({link_type})"
                if r.returncode == 0 and not soft
                else f"link to {link_to} failed: {core.short(soft or (r.stderr or r.stdout).strip(), 200)}"
            )
    elif link_to:
        link = f"not linked to {link_to}: set jiraBugLinkType in the config"
    mem, h = "", str(meta.get("bug_hash") or "")
    if h and core.db_path().is_file():
        try:
            con = core.connect()
            try:
                ok, said = bug_memory.set_status(con, h, "FILED", jira_key=key)
            finally:
                con.close()
        except (OSError, core.sqlite3.Error, core.BadInput) as e:
            mem = f"memory not updated ({type(e).__name__}: {core.short(str(e), 120)}): run `qa-mem bug-status {h} FILED {key}`"
        else:
            mem = f"memory: {h} FILED as {key}" if ok else f"memory not updated: {said}"
    return link, mem


def submit_ticket(project: str | Path, path: str | Path, confirm_hash: str) -> JsonObj:
    """Creates the approved ticket in Jira: only while no run is live, only the staged payload whose hash the user
    approved and that hasn't changed since, only once. Its key and link, the story link and memory outcomes, and the
    files to attach by hand; a refusal from Jira is reported as it is and marks nothing. One submit at a time in a
    project, under the drafts folder's lock: a second one waits, then reads the first's mark (found by the code audit:
    two at once both passed the `submitted_key` check and filed the ticket twice)."""
    proj = workspace.project_dir(project)
    drafts = drafts_dir(proj)
    if not drafts.is_dir():
        raise core.BadInput(f"not a staged ticket in {drafts} (qa-out/bug-drafts/): {path}")
    with workspace.qa_out_lock(drafts):
        return _submit(proj, path, confirm_hash)


def _submit(proj: Path, path: str | Path, confirm_hash: str) -> JsonObj:
    """submit_ticket, under its lock."""
    p, env = _staged(proj, path)
    if env.get("submitted_key"):
        raise core.BadInput(f"already submitted as {env['submitted_key']}; nothing sent")
    if env.get("unconfirmed"):
        raise core.BadInput(
            f"an earlier submit ({env['unconfirmed']}) may have created this ticket: check Jira; to send it anyway, "
            "stage it again (a new review)"
        )
    if workspace.live_marker(core.qa_out_of(proj)):
        raise core.BadInput("a QA run is live in this project: submit the ticket once it ends")
    now_hash = approval_hash(env["acli_payload"], env.get("meta") or {})
    if now_hash != env.get("approval_hash"):
        raise core.BadInput("the staged ticket changed since it was staged: stage it again and review it")
    if confirm_hash.strip().lower() != now_hash:
        raise core.BadInput("--confirm-hash is not this ticket's approval hash: show the ticket and ask again")
    acli = shutil.which("acli")
    if not acli:
        raise core.BadInput("acli is not installed: install it and sign in (acli jira auth login)")
    cfg = core.config()
    tmp = p.with_name(f".{p.stem}.acli.json")
    _write_private(tmp, json.dumps(env["acli_payload"], ensure_ascii=False))
    mark = lambda **said: _write_private(p, json.dumps({**env, **said}, indent=1, ensure_ascii=False) + "\n")
    # unconfirmed before acli runs (found by the audit: a submit stopped mid-call, by Esc, Ctrl-C or a closed
    # terminal, left no mark, and the next one filed the ticket a second time); taken off only where nothing was sent
    mark(unconfirmed=core.now())
    try:
        r = _acli(acli, ["jira", "workitem", "create", "--from-json", str(tmp), "--json"])
    except subprocess.TimeoutExpired as e:
        raise core.BadInput("acli did not answer in 60 s: the ticket may have been created. Check Jira first") from e
    except OSError as e:
        mark()
        raise core.BadInput(f"acli did not start ({e}): nothing sent") from e
    finally:
        tmp.unlink(missing_ok=True)
    said = core.short(scrub.redact((r.stderr or r.stdout or "").strip()), 400)
    if r.returncode != 0:
        mark()
        raise core.BadInput(f"Jira did not create the ticket (acli exited {r.returncode}): {said}")
    if soft := _soft_error(r.stdout or ""):
        # acli said 0 and Jira an error: nothing names a new ticket, but only Jira can tell
        raise core.BadInput(f"Jira answered with an error (acli exited 0): {scrub.redact(soft)}. Check Jira first")
    sent = json.dumps(env["acli_payload"], ensure_ascii=False)
    key = _created_key(r.stdout or "", str(env["acli_payload"].get("projectKey") or ""), sent)
    if not key:
        raise core.BadInput(f"acli exited 0 but its answer names no ticket key: {said}. Check Jira first")
    mark(submitted_key=key, submitted=core.now())
    link, mem = _after_create(acli, key, env.get("meta") or {}, cfg)
    base = core.jira_base_url(cfg.get("jiraBaseUrl"))
    return {
        "key": key,
        "url": f"{base}/browse/{key}" if base else "",
        "link": link,
        "memory": mem,
        "manual_attachments": (env.get("meta") or {}).get("manual_attachments") or [],
    }
