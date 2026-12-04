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
    bug_memory,
    core,
    jira_dups,
    memory,
    report_blocks,
    results,
    run_folder,
    scan,
    scrub,
    trace,
    workspace,
)

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:
    from typing import Any

    from .contracts import JsonObj

BUG_DRAFTS_DIR = "bug-drafts"  # in core.RUN_ROOTS_ONLY: never a run folder
SOURCE_CAP = 60_000  # characters of a source file the context carries
SECRET_DIRS = {".ssh", ".aws", ".azure", ".gnupg", ".kube", ".docker", ".password-store"}
SECRET_HOME_PATHS = (  # the guard's own list (tests/test_guard.py LibMirrorsGuard pins the two)
    ".ssh .aws .azure .config/gcloud .kube .docker .gnupg .password-store .config/gh .git-credentials "
    ".claude/.credentials.json .local/share/keyrings .mozilla .config/google-chrome .config/chromium"
).split()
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


# ---------- reading: bug-context
def _read_source(path: Path) -> str:
    """A bug report's text, never a secret file, the qa-sdet config or data, or a credential folder's."""
    real, home = Path(os.path.realpath(path)), Path.home().resolve()
    shut = [core.DATA_DIR.resolve(), core.CONFIG.parent.resolve(), *(home / p for p in SECRET_HOME_PATHS)]
    if (
        scan.SECRET_FILE_RE.search(real.name)
        or SECRET_DIRS & set(real.parts)
        or any(real == p or p in real.parents for p in shut)
    ):
        raise core.BadInput(f"bug-context: {path} looks like a secret or qa-sdet's own file; give the bug report")
    if real.suffix.lower() not in TEXT_SUFFIXES:
        raise core.BadInput(f"bug-context: {path} is no Markdown or text file (.md, .markdown, .txt)")
    if not real.is_file():
        raise core.BadInput(f"bug-context: no such file: {path}")
    try:
        return scrub.redact(real.read_text(encoding="utf-8", errors="replace")[:SOURCE_CAP])
    except OSError as e:
        raise core.BadInput(f"bug-context: can't read {path} ({e.strerror})") from e


def _bug_id(raw: str | None) -> str:
    m = re.fullmatch(r"(?:BUG-)?(\d+)", str(raw or "").strip(), re.I)
    if not m:
        raise core.BadInput(f"bug-context: not a bug id: {raw!r} (BUG-1, or 1)")
    return f"BUG-{m.group(1)}"


def _draft_of(project: Path, req: ContextRequest) -> Path | None:
    """The bug draft a --run or --ticket with --bug names, or None for a file or a description."""
    if req.run is None and req.ticket is None:
        return None
    bid, qa_out = _bug_id(req.bug), core.qa_out_of(project)
    if req.ticket is not None:
        found = workspace.ticket_folders_for(qa_out, req.ticket)
        if len(found) != 1:
            raise core.BadInput(f"bug-context: {len(found)} folders for {req.ticket} in {qa_out}; give --run <folder>")
        run = found[0]
    else:
        run = workspace.resolve_run_dir(project, str(req.run), "bug-context")
    if not core.is_run_dir(run):
        raise core.BadInput(f"bug-context: not a run folder: {run}")
    return run / "bugs" / f"{bid}.md"


def _attachments(paths) -> list[str]:
    """The files among `paths` worth attaching: each once, real and not empty."""
    return [
        str(Path(p).resolve()) for p in dict.fromkeys(paths) if _exists(Path(p)) and report_blocks.has_image(Path(p))
    ]


def _exists(p: Path) -> bool:
    try:
        return p.exists()
    except (OSError, ValueError):  # a name too long, a NUL
        return False


def _run_context(draft: Path, text: str) -> tuple[JsonObj, list[str], list[str]]:
    """(the run's part of the context, its attachments, the audit's warnings) of a draft in <run-folder>/bugs/."""
    run, bid = draft.parent.parent, draft.stem
    d = results.load_run(run)
    title = re.match(r"#\s+(.+)", text)
    said = " ".join((title.group(1) if title else "").split()).lower()
    bugs = [b for _, r in d["runs"] for b in results.entries(r, "bugs")]
    entry = next((b for b in bugs if run_folder.bug_id(b) == bid), None) or next(
        (b for b in bugs if " ".join(str(b.get("title") or "").split()).lower() == said), {}
    )
    failed = [c for c in results.merged_cases(d["plan"], d["runs"]) if bid in results.case_bugs(c)]
    dups = jira_dups.load_dups(run).get(bid)
    warnings = [p for _, p in audit.draft_issues(text) + audit.oracle_issues(text, d["plan"])]
    named = Path(core.as_text(entry.get("evidence"))).name
    files = [run / "evidence" / f"{bid}.png", *report_blocks.extra_bug_pngs(run, bid)]
    files += [run / "evidence" / named] if named not in ("", ".", "..") else []
    files += [run / "evidence" / f"{bid}{ext}" for ext in ("-console.png", ".webm", "-network.txt")]
    files.append(run / "repro" / f"{bid}.spec.ts")
    out = {
        "run_dir": str(run.resolve()),
        "bug": bid,
        "entry": scrub.redact_json(entry),
        "failed_cases": scrub.redact_json(failed),
        "tickets": [t["key"] for t in results.plan_tickets(d["plan"])],
        "cached_duplicates": scrub.redact_json(dups),
    }
    return out, _attachments(files), warnings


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


def _dup_projects(cfg: JsonObj, req: ContextRequest, tickets: list[str]) -> tuple[str, ...]:
    if req.jira_project.strip():
        key = req.jira_project.strip().upper()
        if not KEY_RE.fullmatch(key):
            raise core.BadInput(f"bug-context: --jira-project is not a Jira project key: {req.jira_project!r}")
        return (key,)
    from_tickets = list(
        dict.fromkeys(k.rsplit("-", 1)[0].upper() for k in tickets if workspace.KEY_RE.fullmatch(k.strip().upper()))
    )
    if from_tickets:
        return tuple(from_tickets)
    cfg_proj = str(cfg.get("jiraProject") or "").strip().upper()
    return (cfg_proj,) if KEY_RE.fullmatch(cfg_proj) else ()


def _duplicates(cfg: JsonObj, signals: jira_dups.DefectSignals, req: ContextRequest, run: JsonObj | None) -> JsonObj:
    """Context-aware Jira duplicate search: honors --no-dup-check first, reuses valid v2 cache, else runs live
    multi-angle search + bounded enrichment via jira_dups."""
    tickets = [str(k).strip().upper() for k in (run["tickets"] if run else []) if k]
    projects = _dup_projects(cfg, req, tickets)
    proj_str = ",".join(projects)
    if not req.dup_check:
        return {
            "searched": False,
            "status": "skipped",
            "cached": False,
            "project": proj_str,
            "excluded_keys": tickets,
            "truncated": False,
            "errors": [],
            "why": "disabled",
            "queries": [],
            "items": [],
            "assessment": None,
        }
    cached = run.get("cached_duplicates") if run else None
    if (
        not req.searches
        and projects
        and isinstance(cached, dict)
        and all(jira_dups.is_usable_cache(cached, p) for p in projects)
    ):
        return scrub.redact_json(
            {
                **cached,
                "searched": True,
                "cached": True,
                "why": "; ".join(cached.get("errors") or []) if cached.get("status") == "partial" else "",
            }
        )
    res = jira_dups.search_duplicates(
        signals,
        jira_dups.SearchOptions(
            projects=projects,
            exclude_keys=tuple(tickets),
            extra_searches=req.searches,
            enrich=True,
        ),
    )
    if (
        res["status"] == "skipped"
        and res["skip_reason"] == "no_acli"
        and isinstance(cached, dict)
        and cached.get("items")
    ):
        return scrub.redact_json(
            {
                **cached,
                "searched": False,
                "status": "partial",
                "cached": True,
                "why": "no acli (showing cached hits)",
            }
        )
    if isinstance(cached, dict) and isinstance(cached.get("assessment"), dict) and res.get("assessment") is None:
        res["assessment"] = cached["assessment"]
    st = res["status"]
    why = (
        res.get("skip_reason") or ""
        if st == "skipped"
        else "; ".join(res.get("errors") or [])
        if st in ("failed", "partial")
        else ""
    )
    return scrub.redact_json({**res, "searched": st in ("complete", "partial"), "cached": False, "why": why})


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
    is_draft = path is not None and path.parent.name == "bugs" and core.is_run_dir(path.parent.parent)
    run, files, warnings = _run_context(path, text) if is_draft and path else (None, [], [])
    if path and not is_draft:
        _, found, _ = strip_local_refs(text, [path.parent, proj])
        files = _attachments(found)
    head = re.match(r"#\s+(.+)", text)
    title = (head.group(1) if head else text.splitlines()[0] if text.strip() else "").strip()[:SUMMARY_CAP]
    routes = list(dict.fromkeys([*([scrub.redact(req.route)] if req.route else []), *trace.named_routes(text)]))
    if run and run["entry"].get("route"):
        routes.insert(0, str(run["entry"]["route"]))
    tickets = run["tickets"] if run else []
    signals = jira_dups.extract_signals(
        text,
        title=title,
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
        "memory": _memory(routes[0] if routes else "", title),
        "jira_config": {
            "project": str(cfg.get("jiraProject") or ""),
            "base_url": core.jira_base_url(cfg.get("jiraBaseUrl")),
            "link_type": str(cfg.get("jiraBugLinkType") or ""),
            "ac_field": str(cfg.get("jiraBugAcField") or ""),
        },
        "link_ticket": tickets[0] if len(tickets) == 1 else "",
        "jira_duplicates": _duplicates(cfg, signals, req, run),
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


def strip_local_refs(md: str, bases) -> tuple[str, list[str], list[str]]:
    """(text, local paths, warnings): links and paths to local files taken out of a ticket's text (Jira can't open
    them), each file's name left in its place, and the paths resolved against `bases` for the attachment list. An
    absolute path counts when it is on disk or under a home, temp or mount folder: `/api/zones/7` and `/form` stay."""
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
        local = path.split("/")[1] in LOCAL_ROOTS or _exists(Path(path))
        return keep(path) if local and len(path) > 1 else path

    out = LOCAL_LINK_RE.sub(link, md)
    out = FILE_URL_RE.sub(lambda m: keep(m.group(1)), out)
    out = HOME_RE.sub(lambda m: keep(home + m.group(1)), out)
    out = REL_PATH_RE.sub(lambda m: keep(m.group(0)), out)
    out = ABS_PATH_RE.sub(absolute, out)
    warnings = (
        [f"{len(found)} local file reference(s) taken out of the description: attach them by hand"] if found else []
    )
    return out, list(dict.fromkeys(found)), warnings


INLINE_RE = re.compile(
    r"`(?P<code>[^`]+)`|\[(?P<text>[^\][\n]+)\]\((?P<href>[^)\s]+)\)|\*\*(?P<strong>.+?)\*\*|"
    r"(?<![*\w])\*(?P<em>[^*\s](?:[^*]*[^*\s])?)\*(?![*\w])|(?<!\w)_(?P<em2>[^_\s](?:[^_]*[^_\s])?)_(?!\w)"
)


def _inline(text: str, marks=()) -> list[JsonObj]:
    """Text nodes with their marks (strong, em, code, link); never an empty one."""
    nodes: list[JsonObj] = []

    def add(t, ms):
        if t:
            nodes.append({"type": "text", "text": t, **({"marks": [dict(m) for m in ms]} if ms else {})})

    pos = 0
    for m in INLINE_RE.finditer(text):
        add(text[pos : m.start()], marks)
        if m.group("code") is not None:
            add(
                m.group("code"), (*[k for k in marks if k["type"] == "link"], {"type": "code"})
            )  # ADF: code + link only
        elif m.group("text") is not None:
            href = m.group("href")
            ms = (*marks, {"type": "link", "attrs": {"href": href}}) if re.match(r"https?://", href) else marks
            nodes += _inline(m.group("text"), ms)
        else:
            kind = "strong" if m.group("strong") is not None else "em"
            more = () if any(k["type"] == kind for k in marks) else ({"type": kind},)  # a mark is never set twice
            nodes += _inline(m.group("strong") or m.group("em") or m.group("em2") or "", (*marks, *more))
        pos = m.end()
    add(text[pos:], marks)
    return nodes


def _para(text: str) -> JsonObj:
    return {"type": "paragraph", "content": _inline(" ".join(text.split()))}


LIST_RE = re.compile(r"( *)([-*+]|\d+[.)]) +(.*)")


LIST_DEPTH = 6  # deeper items stay at the sixth level


def _list(lines: list[str], i: int, indent: int, depth: int = 1) -> tuple[JsonObj, int]:
    """One list (bullet or ordered) from line i at `indent`; a more indented item nests in the item before it."""
    ordered = bool(re.match(r"\d", LIST_RE.match(lines[i]).group(2)))  # type: ignore[union-attr]
    items: list[JsonObj] = []
    while i < len(lines) and (m := LIST_RE.match(lines[i])) and len(m.group(1)) >= indent:
        if len(m.group(1)) > indent and items and depth < LIST_DEPTH:
            sub, i = _list(lines, i, len(m.group(1)), depth + 1)
            items[-1]["content"].append(sub)
            continue
        if bool(re.match(r"\d", m.group(2))) != ordered:
            break
        items.append({"type": "listItem", "content": [_para(m.group(3))]})
        i += 1
    return {"type": "orderedList" if ordered else "bulletList", "content": items}, i


def _table(rows: list[str]) -> JsonObj:
    cells = lambda r: [c.strip() for c in re.split(r"(?<!\\)\|", r.strip().strip("|"))]
    body = [r for r in rows if not re.fullmatch(r"\|?[\s:|-]+\|?", r.strip())]
    kind = lambda n: "tableHeader" if n == 0 and len(rows) > 1 and body[0] == rows[0] else "tableCell"
    return {
        "type": "table",
        "content": [
            {"type": "tableRow", "content": [{"type": kind(n), "content": [_para(c)]} for c in cells(r)]}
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
        elif fence := re.match(r"\s*(```|~~~)\s*([\w+-]*)", line):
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
            node, i = _list(lines, i, len(LIST_RE.match(line).group(1)))  # type: ignore[union-attr]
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
                and not re.match(r"\s*(#{1,6}\s|```|~~~|\||[-*+] |\d+[.)] )", lines[end])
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
    """What the user approves: the payload, the story it links and the memory bug it marks, their SHA-256's first 16
    hex digits (any change gives another)."""
    what = {"payload": payload, "link": meta.get("link_ticket") or "", "bug_hash": meta.get("bug_hash") or ""}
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
    head, _, body = scrub.redact(raw).partition("\n")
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
    staged = d / f"{Path(req.ticket).stem}.json"
    if staged.is_symlink():
        raise core.BadInput(f"bug-stage: {staged} is a link; move it away")
    if staged.is_file() and (done := _staged(proj, staged)[1].get("submitted_key")):
        raise core.BadInput(f"bug-stage: {staged.name} was submitted as {done}; write a new ticket under another name")
    files = _attachments(found)
    meta = {"link_ticket": req.link.strip().upper(), "bug_hash": req.bug_hash, "manual_attachments": files}
    envelope = {
        "version": 1,
        "approval_hash": approval_hash(payload, meta),
        "created": core.now(),
        "acli_payload": payload,
        "description_md": text,
        "meta": meta,
        "submitted_key": None,
    }
    _write_private(staged, json.dumps(envelope, indent=1, ensure_ascii=False) + "\n")
    return {
        "staged": str(staged.resolve()),
        "approval_hash": envelope["approval_hash"],
        "project": key,
        "summary": summary,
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
def _keys_in(node, depth=0):
    """Every `key` string in acli's JSON answer, outermost first."""
    if depth > 6:
        return []
    if isinstance(node, dict):
        own = [node["key"]] if isinstance(node.get("key"), str) else []
        return own + [k for v in node.values() for k in _keys_in(v, depth + 1)]
    return [k for v in node for k in _keys_in(v, depth + 1)] if isinstance(node, list) else []


def _created_key(out: str, project: str, sent: str) -> str:
    """The new ticket's key: a `key` of the project in acli's --json answer, else the one key of the project its text
    names that the ticket itself doesn't quote (a summary echoed back may name another ticket); "" when unsure."""
    own = re.compile(rf"{re.escape(project)}-\d+")
    try:
        found = [k for k in _keys_in(json.loads(out)) if own.fullmatch(k)]
    except ValueError:
        found = []
    if found:
        return found[0]
    named = {k for k in re.findall(rf"\b{re.escape(project)}-\d+\b", out) if not re.search(rf"\b{k}\b", sent)}
    return named.pop() if len(named) == 1 else ""


def _acli(acli: str, argv: list[str]) -> subprocess.CompletedProcess:
    # not a vulnerability (S4721): an argument list, no shell; the payload is a file, never a command word
    return subprocess.run([acli, *argv], capture_output=True, text=True, errors="replace", timeout=60)  # NOSONAR


def _after_create(acli: str, key: str, meta: JsonObj, cfg: JsonObj) -> tuple[str, str]:
    """(the story link's outcome, the memory DB's): each reported on its own, never undoing the ticket."""
    link_to, link_type, link = str(meta.get("link_ticket") or ""), str(cfg.get("jiraBugLinkType") or "").strip(), ""
    if link_to and link_type:
        r = _acli(
            acli, ["jira", "workitem", "link", "create", "--out", key, "--in", link_to, "--type", link_type, "--yes"]
        )
        link = (
            f"linked to {link_to} ({link_type})"
            if r.returncode == 0
            else f"link to {link_to} failed: {core.short((r.stderr or r.stdout).strip(), 200)}"
        )
    elif link_to:
        link = f"not linked to {link_to}: set jiraBugLinkType in the config"
    mem, h = "", str(meta.get("bug_hash") or "")
    if h and core.db_path().is_file():
        con = core.connect()
        try:
            ok, said = bug_memory.set_status(con, h, "FILED", jira_key=key)
        finally:
            con.close()
        mem = f"memory: {h} FILED as {key}" if ok else f"memory not updated: {said}"
    return link, mem


def submit_ticket(project: str | Path, path: str | Path, confirm_hash: str) -> JsonObj:
    """Creates the approved ticket in Jira: only while no run is live, only the staged payload whose hash the user
    approved and that hasn't changed since, only once. Its key and link, the story link and memory outcomes, and the
    files to attach by hand; a refusal from Jira is reported as it is and marks nothing."""
    proj = workspace.project_dir(project)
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
    unsure = lambda: _write_private(
        p, json.dumps({**env, "unconfirmed": core.now()}, indent=1, ensure_ascii=False) + "\n"
    )
    try:
        r = _acli(acli, ["jira", "workitem", "create", "--from-json", str(tmp), "--json"])
    except subprocess.TimeoutExpired as e:
        unsure()
        raise core.BadInput("acli did not answer in 60 s: the ticket may have been created. Check Jira first") from e
    except OSError as e:
        raise core.BadInput(f"acli did not start ({e}): nothing sent") from e
    finally:
        tmp.unlink(missing_ok=True)
    said = core.short(scrub.redact((r.stderr or r.stdout or "").strip()), 400)
    if r.returncode != 0:
        raise core.BadInput(f"Jira did not create the ticket (acli exited {r.returncode}): {said}")
    sent = json.dumps(env["acli_payload"], ensure_ascii=False)
    key = _created_key(r.stdout or "", str(env["acli_payload"].get("projectKey") or ""), sent)
    if not key:
        unsure()
        raise core.BadInput(f"acli exited 0 but its answer names no ticket key: {said}. Check Jira first")
    _write_private(
        p, json.dumps({**env, "submitted_key": key, "submitted": core.now()}, indent=1, ensure_ascii=False) + "\n"
    )
    link, mem = _after_create(acli, key, env.get("meta") or {}, cfg)
    base = core.jira_base_url(cfg.get("jiraBaseUrl"))
    return {
        "key": key,
        "url": f"{base}/browse/{key}" if base else "",
        "link": link,
        "memory": mem,
        "manual_attachments": (env.get("meta") or {}).get("manual_attachments") or [],
    }
