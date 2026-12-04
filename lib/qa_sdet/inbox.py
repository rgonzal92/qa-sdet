"""Tickets across run folders: `inbox` (Jira tickets assigned to me), `prep` (one ticket's bundle) and `trace`."""

from __future__ import annotations

import json
import os
import re
import shutil
from datetime import datetime
from pathlib import Path

from . import bug_draft, bug_memory, core, jira, jira_dups, md, results, run_folder, runstate, scrub, workspace

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    import sqlite3
    from typing import Any

    from .contracts import JsonObj

SEARCH_LIMIT = 50  # the qa-inbox skill's `--limit`: a search that brings exactly this many may have stopped there


# ---------- inbox: Jira tickets assigned to me, NEW ones flagged ----------


@core.record
class ParsedInbox:
    """Normalized Jira search items with completeness metadata deciding whether absent ticket folders may be archived."""

    items: list[JsonObj]  # normalized valid items (before dedup), same shape as inbox_items()
    raw_count: int  # len(raw_list) before skipping malformed elements
    complete: bool  # True only when archiving absent keys is provably safe
    skip_reason: str  # "" when complete; plain-English explanation otherwise


def _jira_error(data: dict[str, Any]) -> str:
    """The error text of a Jira REST error payload (errorMessages, errors or error), else ''."""
    if msgs := data.get("errorMessages"):
        if isinstance(msgs, list):
            return "; ".join(str(m).strip() for m in msgs if str(m).strip()) or str(msgs)
        return str(msgs).strip() or str(msgs)
    if errs := data.get("errors"):
        if isinstance(errs, dict):
            return "; ".join(f"{k}: {v}" for k, v in errs.items())
        return str(errs)
    if err := data.get("error"):
        return str(err)
    return ""


def _int_field(envelope: dict[str, Any], key: str) -> int | None:
    """An integer field of a Jira envelope (rejecting bool), else None."""
    v = envelope.get(key)
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _completeness_skip(envelope: dict[str, Any] | None, raw_count: int, valid_count: int, from_sync: bool) -> str:
    """Why archiving absent ticket folders must be skipped for this inbox payload, or '' when the list is complete."""
    proved_complete = False
    if envelope is not None:
        if envelope.get("isLast") is False:
            return "Jira returned a partial page (isLast=false)"
        if envelope.get("nextPageToken") or envelope.get("nextPage"):
            return "Jira returned a partial page (nextPageToken present)"
        start_at = _int_field(envelope, "startAt")
        if start_at is not None and start_at > 0:
            return f"Jira returned an offset page (startAt={start_at})"
        total = _int_field(envelope, "total")
        if total is not None and total > raw_count:
            return f"Jira returned {raw_count} of {total} tickets"
        proved_complete = envelope.get("isLast") is True or (
            total is not None and total <= raw_count and (start_at or 0) == 0
        )
        max_res = _int_field(envelope, "maxResults")
        if max_res is not None and max_res > 0 and raw_count >= max_res and not proved_complete:
            return f"Jira search hit maxResults={max_res}"
    if valid_count != raw_count:
        return f"{raw_count - valid_count} item(s) could not be read"
    if not proved_complete and (valid_count >= SEARCH_LIMIT if from_sync else valid_count == SEARCH_LIMIT):
        return f"inbox search hit the {SEARCH_LIMIT}-ticket limit; narrow inboxJql"
    return ""


def parse_inbox(data: Any, *, from_sync: bool = False) -> ParsedInbox:
    """Parse acli search JSON (a list, or {issues|workItems|values: [...]}) into normalized items and completeness."""
    envelope = data if isinstance(data, dict) else None
    if envelope is not None and (err := _jira_error(envelope)):
        raise core.BadInput(f"inbox: Jira returned an error ({core.short(err, 200)})")
    raw = (
        next((envelope[k] for k in ("issues", "workItems", "values") if isinstance(envelope.get(k), list)), None)
        if envelope is not None
        else data
    )
    if not isinstance(raw, list):
        raise core.BadInput("inbox: expected a list of Jira items (or an object with issues / workItems / values)")
    out: list[JsonObj] = []
    for it in raw:
        if not isinstance(it, dict) or not workspace.KEY_RE.fullmatch(str(it.get("key") or "").upper()):
            continue
        f = fd if isinstance(fd := it.get("fields"), dict) else {}
        get = lambda k: f.get(k) if f.get(k) is not None else it.get(k)  # noqa: B023 - called in this loop pass
        out.append(
            {
                "key": str(it["key"]).upper(),
                "summary": core.short(" ".join(str(get("summary") or "").split()), 100),
                "status": jira.field_name(get("status")),
                "priority": jira.field_name(get("priority")),
                "updated": str(get("updated") or ""),
            }
        )
    if raw and not out:  # another JSON shape must not read as "no open tickets"
        raise core.BadInput(
            f'inbox: none of the {len(raw)} items has a Jira key ("key": "PROJ-1234"); ask the search for the key field'
        )
    skip = _completeness_skip(envelope, len(raw), len(out), from_sync)
    return ParsedInbox(items=out, raw_count=len(raw), complete=not skip, skip_reason=skip)


def inbox_items(data: Any) -> list[JsonObj]:
    """acli search JSON (a list, or {issues|workItems|values: [...]}) -> [{key, summary, status, priority, updated}]."""
    return parse_inbox(data).items


def _seen_map(raw):
    """Parse inbox_seen meta (legacy list of keys or {key: status} dict) into {KEY: status}."""
    try:
        parsed = json.loads(raw or "{}")
    except (ValueError, TypeError):
        return {}
    if isinstance(parsed, dict):
        return {str(k): str(v or "") for k, v in parsed.items() if isinstance(k, str)}
    if isinstance(parsed, list):
        return {k: "" for k in parsed if isinstance(k, str)}
    return {}


unread_plan_key = results.unread_plan_key


def _qa_verdicts_by_key(qa_out, keys):
    """Newest local QA status/verdict per ticket key from `<project>/qa-out/`."""
    if not keys or not qa_out.is_dir():
        return {}
    dirs = runstate.plan_folders(qa_out)
    found = {}
    for p in dirs:
        d = results.load_run(p)
        tickets = results.plan_tickets(d["plan"])
        matching = [t for t in tickets if t["key"].strip().upper() in keys and t["key"].strip().upper() not in found]
        if tickets and not matching:
            continue  # nothing here for the search: its results are never worked out
        fr = results.folder_results(p, d, judged=False)  # its verdicts alone
        if fr.lost in keys and fr.lost not in found:
            found[fr.lost] = results.VERDICT_ICON["BLOCKED"]
        for t in matching:
            found[t["key"].strip().upper()] = (
                fr.kind if fr.kind in ("analysis", "plan") else results.VERDICT_ICON[fr.tickets[t["key"]].v]
            )
        if len(found) == len(keys):
            break
    return found


@core.record
class ArchiveResult:
    """Outcome of reconciling qa-out/tickets/ against qa-out/archive/ for one inbox run."""

    archived: list[tuple[str, str]]  # [(src_name, dst_name), ...] moved tickets/ -> archive/
    restored: list[tuple[str, str]]  # [(src_name, dst_name), ...] moved archive/ -> tickets/
    skipped: list[str]  # human-readable skip/conflict notices


def _free_archive_dest(adir: Path, name: str) -> Path | None:
    """First unused destination in qa-out/archive/ for folder `name`: `name`, else `name-2`..`name-999`, else None."""
    dst = adir / name
    if not os.path.lexists(dst):
        return dst
    for n in range(2, 1000):
        cand = adir / f"{name}-{n}"
        if not os.path.lexists(cand):
            return cand
    return None


def _restore_archived(qa_out: Path, active_keys: set[str], res: ArchiveResult, moved: list[tuple[Path, Path]]) -> None:
    """Move archived folders for keys present in `active_keys` from qa-out/archive/ back into qa-out/tickets/."""
    adir = qa_out / core.ARCHIVE_DIR
    if not active_keys or not adir.is_dir():
        return
    by_key: dict[str, list[Path]] = {}
    try:
        entries = sorted(adir.iterdir(), key=lambda p: p.name)
    except OSError as e:
        res.skipped.append(f"restore from {core.ARCHIVE_DIR}/ ({e.strerror or e})")
        return
    for p in entries:
        if p.is_dir() and not p.is_symlink() and (key := workspace.ticket_folder_key(p.name)):
            by_key.setdefault(key, []).append(p)
    tdir: Path | None = None
    for key in sorted(by_key):
        if key not in active_keys:
            continue
        folders = by_key[key]
        if len(folders) > 1:
            names = ", ".join(p.name for p in folders)
            res.skipped.append(f"restore of {key} (multiple archived folders in {core.ARCHIVE_DIR}/: {names})")
            continue
        src = folders[0]
        if existing := workspace.ticket_entries(qa_out, key):
            names = ", ".join(p.relative_to(qa_out).as_posix() for p in existing)
            res.skipped.append(f"restore of {core.ARCHIVE_DIR}/{src.name} (active entry already exists: {names})")
            continue
        try:
            if tdir is None:
                tdir = core.ensure_tickets_dir(qa_out)
            dst = tdir / src.name
            if os.path.lexists(dst):
                res.skipped.append(
                    f"restore of {core.ARCHIVE_DIR}/{src.name} ({core.TICKETS_DIR}/{src.name} already exists)"
                )
                continue
            os.rename(src, dst)
        except (OSError, core.BadInput) as e:
            res.skipped.append(f"restore of {core.ARCHIVE_DIR}/{src.name} ({e})")
            continue
        res.restored.append((src.name, dst.name))
        moved.append((src, dst))


def _archive_departed(
    qa_out: Path,
    active_keys: set[str],
    *,
    complete: bool,
    skip_reason: str,
    res: ArchiveResult,
    moved: list[tuple[Path, Path]],
) -> None:
    """Move ticket folders absent from `active_keys` from qa-out/tickets/ into qa-out/archive/ when `complete`."""
    tdir = qa_out / core.TICKETS_DIR
    if not tdir.is_dir():
        return
    try:
        entries = sorted(tdir.iterdir(), key=lambda p: p.name)
    except OSError as e:
        res.skipped.append(f"archiving from {core.TICKETS_DIR}/ ({e.strerror or e})")
        return
    departed = [
        p
        for p in entries
        if p.is_dir() and not p.is_symlink() and (key := workspace.ticket_folder_key(p.name)) and key not in active_keys
    ]
    if not departed:
        return
    if not complete:
        res.skipped.append(
            f"archiving ({skip_reason or 'inbox results may be incomplete'}); kept {len(departed)} folder(s) in "
            f"{core.TICKETS_DIR}/"
        )
        return
    adir: Path | None = None
    for src in departed:
        if run_folder.live_in(qa_out, src):
            res.skipped.append(f"archive of {core.TICKETS_DIR}/{src.name} (a run is active in it)")
            continue
        try:
            if adir is None:
                adir = core.ensure_archive_dir(qa_out)
            dst = _free_archive_dest(adir, src.name)
            if dst is None:
                res.skipped.append(f"archive of {core.TICKETS_DIR}/{src.name} (no free name in {core.ARCHIVE_DIR}/)")
                continue
            os.rename(src, dst)
        except (OSError, core.BadInput) as e:
            res.skipped.append(f"archive of {core.TICKETS_DIR}/{src.name} ({e})")
            continue
        res.archived.append((src.name, dst.name))
        moved.append((src, dst))


def reconcile_archive(
    qa_out: Path,
    active_keys: set[str],
    *,
    complete: bool,
    skip_reason: str = "",
    con: sqlite3.Connection | None = None,
) -> ArchiveResult:
    """Reconcile qa-out/tickets/ and qa-out/archive/ against `active_keys`: restore returning archived folders first,
    then archive departed ticket folders when `complete` is True; update memory DB paths and qa-out/README.md."""
    res = ArchiveResult(archived=[], restored=[], skipped=[])
    if not os.path.lexists(qa_out):
        return res
    if qa_out.is_symlink() or not qa_out.is_dir():
        res.skipped.append(f"reconciliation ({qa_out.name} is not a real folder)")
        return res
    qa_out = qa_out.resolve()
    moved: list[tuple[Path, Path]] = []
    with workspace.qa_out_lock(qa_out):
        for root in (qa_out / core.TICKETS_DIR, qa_out / core.ARCHIVE_DIR):
            if os.path.lexists(root) and (root.is_symlink() or not root.is_dir()):
                res.skipped.append(f"reconciliation (qa-out/{root.name} is not a real folder)")
                return res
        _restore_archived(qa_out, active_keys, res, moved)
        _archive_departed(qa_out, active_keys, complete=complete, skip_reason=skip_reason, res=res, moved=moved)
    if moved:
        from . import report

        for old_abs, new_abs in moved:
            bug_memory.move_paths(old_abs, new_abs, con=con)
        readme = qa_out / "README.md"
        if readme.is_file() and not readme.is_symlink():
            with workspace.qa_out_lock(qa_out):
                core.write(readme, report.render_index(qa_out))
    return res


def format_archive_summary(res: ArchiveResult) -> str:
    """Concise `archive:` status line(s) for CLI output, or '' when nothing moved or was skipped."""
    fmt_move = lambda src, dst: f"{src} -> {dst} (existing archive kept)" if src != dst else src
    clauses: list[str] = []
    if res.archived:
        names = ", ".join(fmt_move(s, d) for s, d in res.archived)
        clauses.append(f"archived {len(res.archived)} to qa-out/{core.ARCHIVE_DIR}/ ({names})")
    if res.restored:
        names = ", ".join(fmt_move(s, d) for s, d in res.restored)
        clauses.append(f"restored {len(res.restored)} to qa-out/{core.TICKETS_DIR}/ ({names})")
    lines = [f"archive: {'; '.join(clauses)}"] if clauses else []
    lines += [f"archive: skipped {detail}" for detail in res.skipped]
    return "\n".join(lines)


def inbox_path(project, create=False):
    """qa-out/INBOX.md of the project."""
    return (core.ensure_qa_out(project) if create else core.qa_out_of(project)) / "INBOX.md"


def inbox_run(
    con: sqlite3.Connection,
    project: str | Path,
    data: Any,
    prefix: str | None = None,
    today: str | None = None,
    *,
    from_sync: bool = False,
) -> tuple[str, ArchiveResult]:
    """(INBOX.md Markdown, ArchiveResult): reconcile qa-out/tickets/ <-> qa-out/archive/, render and write INBOX.md,
    and update meta inbox_seen."""
    proj = workspace.project_dir(project)  # a typo must not create a stray folder
    parsed = data if isinstance(data, ParsedInbox) else parse_inbox(data, from_sync=from_sync)
    out = core.qa_out_of(proj)
    items = list({x["key"]: x for x in parsed.items}.values())  # a key listed twice (paged search) is one ticket
    active_keys = {x["key"] for x in items}
    if os.path.lexists(out):
        if out.is_symlink() or not out.is_dir():
            core.ensure_qa_out(proj)  # raises BadInput before touching anything
        archive_res = reconcile_archive(
            out, active_keys, complete=parsed.complete, skip_reason=parsed.skip_reason, con=con
        )
    else:
        archive_res = ArchiveResult(archived=[], restored=[], skipped=[])
    seen = _seen_map(core.meta(con, "inbox_seen"))
    for x in items:
        if x["key"] not in seen:
            x["tag"] = "NEW"
        elif seen[x["key"]] and x["status"] and seen[x["key"]] != x["status"]:
            x["tag"] = "CHANGED"
        else:
            x["tag"] = ""
    rank = {"NEW": 0, "CHANGED": 1, "": 2}
    items.sort(key=lambda x: x["updated"], reverse=True)
    items.sort(key=lambda x: rank[x["tag"]])  # stable: NEW, then CHANGED, then unchanged
    new = [x for x in items if x["tag"] == "NEW"]
    changed = [x for x in items if x["tag"] == "CHANGED"]
    qa_map = _qa_verdicts_by_key(out, active_keys)
    show_updated = any(x["updated"] for x in items)
    show_qa = bool(qa_map)
    counts = f"{today or datetime.now().strftime('%Y-%m-%d')} · {len(items)} open, {len(new)} new" + (  # noqa: DTZ005 - the user's local date (stored times use core.now(), UTC)
        f", {len(changed)} changed" if changed else ""
    )
    if (
        len(parsed.items) == SEARCH_LIMIT and not parsed.complete
    ):  # found by audit: `50 open` gave no sign the search stopped there
        counts += f" (the list may be cut at {SEARCH_LIMIT}: narrow `inboxJql` in the config to see the rest)"
    lines = ["# Jira inbox", counts, ""]
    if items:
        head = ["New", "Key", "Summary", "Status", "Priority"] + ["Updated"] * show_updated + ["Last QA"] * show_qa
        lines += [md.row(*head), "|" + "---|" * len(head)]
        for x in items:
            cols = [x["tag"], x["key"], x["summary"], x["status"], x["priority"]]
            if show_updated:
                cols.append(x["updated"][:10])
            if show_qa:
                cols.append(qa_map.get(x["key"], "—"))
            lines.append(md.row(*cols))
    else:
        lines.append("No open tickets assigned to you.")
    urgent = [x["key"] for x in items if x["tag"] in ("NEW", "CHANGED")]
    unpassed = [x["key"] for x in items if qa_map.get(x["key"]) != results.VERDICT_ICON["PASS"]]
    # found live: Next named two tickets already tested while four untested ones sat lower in the list
    # an analysis or a plan that never ran (qa-plan, qa-plan --analyze-only, a --review) leaves its ticket untested: Last QA says
    # analysis, plan or NOT STARTED
    never_ran = (None, "analysis", "plan", results.VERDICT_ICON["NOT STARTED"])
    untested = [x["key"] for x in items if qa_map.get(x["key"]) in never_ran] if qa_map else []
    fresh = [k for k in urgent if k in untested] or untested[:3]
    pick = fresh or urgent or unpassed[:3]  # every ticket passed here, none new or changed: nothing to pick
    p = str(prefix or "").strip().rstrip("-")
    p = p.upper() if p.isascii() else ""
    nums = [k[len(p) + 1 :] if p and k.startswith(p + "-") else k for k in pick]
    done = "Next: nothing to test: every listed ticket already passed QA here (they are still open in Jira)"
    lines += ["", f"Next: /qa-sdet:qa-verify {' '.join(nums)}" if nums else done if items else "Next: nothing to test"]
    text = "\n".join(lines) + "\n"
    core.write(inbox_path(proj, create=True), text)
    # remembered only once INBOX.md is written (a failed write keeps them NEW); today's keys are always kept, older
    # ones up to 5000 (a cap on sorted keys dropped the alphabetically last, so a big inbox stayed NEW forever)
    with con:
        con.execute("BEGIN IMMEDIATE")  # re-read under the write lock: keys another inbox saved meanwhile stay seen
        old_map = _seen_map(core.meta(con, "inbox_seen"))
        keep = {x["key"]: x["status"] for x in items}
        for k, st in old_map.items():
            if len(keep) >= max(5000, len(items)):
                break
            if k not in keep:
                keep[k] = st
        core.set_meta(con, "inbox_seen", json.dumps(keep))
    return text, archive_res


def inbox(con, project, data, prefix=None, today=None):
    """Markdown for INBOX.md (also printed), written in the project's qa-out; tracks {key: status} in meta inbox_seen and
    cross-references the verdicts in qa-out/."""
    return inbox_run(con, project, data, prefix, today)[0]


# ---------- prep: single deterministic read-only ticket+plan+rules+memory bundle ----------


def _with_drift(state, tickets, ac_field=""):
    """plan_state plus `drift` {KEY: {fields_changed, prior_captured_at}} for tickets whose Jira text changed since the
    plan's source_snapshot. A drifted ticket's carried passes move to retest_cases: they were checked against the old
    requirements."""
    plan = next(
        (
            results.load_json(Path(x["plan_file"]), [])
            for x in (state.get("latest_run"), state.get("reusable_plan"))
            if x and x.get("plan_file")
        ),
        None,
    )
    before = {
        str(t.get("key")).strip().upper(): t.get("source_snapshot")  # case and spaces ignored, as plan-find reads it
        for t in results.entries(plan, "tickets")
        if isinstance(t.get("source_snapshot"), dict)
    }
    drift = {}
    for t in tickets:
        snap, old = t.get("source_snapshot"), before.get(str(t.get("key")).upper())
        was = (old or {}).get("fields_sha1")
        # a snapshot an older version took holds the legacy form: the same text still matches it
        if (
            snap
            and old
            and was
            and was != snap["fields_sha1"]
            and was != jira.ticket_fingerprint(t["fields"], ac_field, True)
        ):
            drift[t["key"]] = {"fields_changed": True, "prior_captured_at": old.get("captured_at")}
    lr = state.get("latest_run")
    if drift and lr:
        moved = [c for c in lr["passed_cases"] if str(c.get("ticket")).strip().upper() in {k.upper() for k in drift}]
        whole = lambda c: {"case": x} if (x := _case_in_plan(lr["run_dir"], c["id"])) else {}
        lr = {
            **lr,
            "passed_cases": [c for c in lr["passed_cases"] if c not in moved],
            "retest_cases": lr["retest_cases"] + [{**c, "status": "PASS", **whole(c)} for c in moved],
        }
    return {**state, "latest_run": lr, "drift": drift}


def _case_in_plan(run_dir, cid):
    """The whole case object of TC id `cid` (steps, expected) from the run folder's plan.json, or None."""
    plan = results.load_json(run_folder.plan(run_dir), [])
    plan = plan if isinstance(plan, dict) else {}
    return next((c for c in results.entries(plan, "cases") if str(c.get("id")) == str(cid)), None)


# what a ticket run needs from the config (references/run-setup.md, Config)
RUN_CONFIG = ("app", "qaBaseUrl", "allowedHosts", "ssoHost", "jiraProject", "jiraKeyPrefix", "mapRoute", "buildSource")
BROWSERS = ("chrome", "msedge", "firefox", "webkit")
CODE_ROUTES, CODE_ROWS = 3, 40  # prep's code-map rules and endpoints: of the top candidate routes, each at most


def _config_missing(cfg):
    """The config keys a ticket run needs and lacks (run-setup's Config asks for them once), `browser` when it is
    none of the four."""
    missing = [k for k in RUN_CONFIG if not cfg.get(k)]
    return missing + ([] if cfg.get("browser") in BROWSERS else ["browser"])


def _route_code(con, routes):
    """{route: ["[rule|api] label: value", …]}: the code map's rules and endpoints of the routes a ticket points at,
    so a plan cites them without a `qa-mem code` call per route."""
    from . import codemap

    out = {}
    for r in routes[:CODE_ROUTES]:
        rows = [x for x in codemap.codemap_rows(con, r) if x["kind"] in ("rule", "api")]
        if rows:
            out[r] = [
                f"[{x['kind']}] {core.short(x['label'], 60)}: {core.short(x['value'], 100)}" for x in rows[:CODE_ROWS]
            ]
    return out


def prep(con, project, key_args, *, query="", repos=()):
    """Bundle keys, Jira ticket + comments (via read-only acli, every call at once), reusable plan/run state,
    qa-rules.md, the plan's skeleton, the config keys missing, memory's context (with the rules and endpoints of the
    top candidate routes) and the source folders with the code map the text names (trace.source_bundle; `repos`: the
    --repo folders) in one scrubbed JSON dict; memory's global route and bug lists only while the tickets have no run,
    or their Jira text changed since it. With no ticket, `query` (a description) is the text: no Jira, no plan state."""
    from . import codemap, memory, trace  # trace sits below this module

    proj = workspace.project_dir(project)
    extra = trace.explicit_repos(repos)  # a mistyped --repo fails before any Jira call
    cfg = core.config()
    keys = workspace.expand_keys(key_args, cfg.get("jiraKeyPrefix")) if key_args else []
    ac_field = str(cfg.get("jiraAcField") or "").strip()
    ac_field = ac_field if re.fullmatch(r"customfield_\d+", ac_field) else ""
    acli = shutil.which("acli") if keys else None
    mapped = codemap.codemap_repos(con)
    if acli:
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=2) as pool:
            tickets_fut = pool.submit(jira.tickets, acli, keys, ac_field)
            repos_fut = pool.submit(trace.discover_repos, proj, cfg, mapped, extra)
            raw_state = runstate.plan_find(proj, keys=keys)
            rules = workspace.read_rules(proj)
            tickets, signed_out = tickets_fut.result()
            found_repos, repo_warnings = repos_fut.result()
    else:
        tickets, signed_out = [], ""
        found_repos, repo_warnings = trace.discover_repos(proj, cfg, mapped, extra)
        raw_state = runstate.plan_find(proj, keys=keys) if keys else None
        rules = workspace.read_rules(proj)
    acli_ok = (bool(acli) and not signed_out) if keys else None
    said = [x for x in (jira.ticket_text(tickets, ac_field), query) if x]  # what memory looks up for this plan
    state = _with_drift(raw_state, tickets, ac_field) if raw_state is not None else None
    context = memory.ticket_context(con, "\n".join(said)) if said else {}
    if context:
        context["code"] = _route_code(con, [x["route"] for x in context.get("candidate_routes") or []])
    bundle = {
        "keys": keys,
        "acli": acli_ok,
        **({"acli_error": signed_out} if signed_out else {}),
        "config": {
            k: cfg.get(k)
            for k in (
                "jiraProject",
                "jiraKeyPrefix",
                "jiraAcField",
                "qaBaseUrl",
                "browser",
                "buildSource",
                "releaseTemplates",
                "inboxJql",
                "sectionHosts",  # the host pages whose sections a plan names by their routes (ADR 0015)
            )
            if cfg.get(k) is not None
        },
        "config_missing": _config_missing(cfg),
        "tickets": tickets,
        "plan_state": state,
        "plan_skeleton": {  # plan.json's head for a new plan (references/planning.md): no `date -u` turn
            "kind": "ticket",
            "created": core.now(),
            "env": {"url": cfg.get("qaBaseUrl"), "browser": cfg.get("browser")},
            "tickets": [
                {"key": t["key"], "source_snapshot": t["source_snapshot"]} for t in tickets if t.get("source_snapshot")
            ],
        }
        if keys
        else None,
        "rules": rules,
        "context": context,
        "source": trace.source_bundle_from_repos(
            con,
            found_repos,
            repo_warnings,
            "\n".join(said),
            query,
            [x["route"] for x in context.get("candidate_routes") or []],
        ),
    }
    if not (
        state and (state.get("latest_run") or {}).get("has_runs") and not state.get("drift")
    ):  # tested, unchanged: the
        open_bugs = [b for b in (bug_memory.listing(con, st) for st in core.VISIBLE) if not b.startswith("no ")]
        bundle |= {  # plan stands, and the context names its pages and bugs
            "routes": codemap.code(con),
            "bugs_open": "\n".join(open_bugs) or "no OPEN bugs",
            "bugs_fixed": bug_memory.listing(con, "FIXED"),
        }
    return scrub.redact_json(bundle)


# ---------- Jira reads in one call: dup-check --all, inbox (read-only acli: search only) ----------
DEFAULT_INBOX_JQL = "assignee = currentUser() AND statusCategory != Done ORDER BY updated DESC"
DUP_TERMS = 3  # plain words of a draft's title in its Known bugs search (references/jira.md)


def _linked_bug_hashes():
    """Hashes of bugs already linked to a Jira key in memory (read-only; never creates the DB)."""
    try:
        con = core.connect_ro()
    except (OSError, core.sqlite3.Error):
        return set()
    if con is None:
        return set()
    try:
        return {str(r[0]) for r in con.execute("SELECT hash FROM bugs WHERE jira_key IS NOT NULL AND jira_key != ''")}
    except core.sqlite3.Error:
        return set()
    finally:
        con.close()


def _is_linked_in_memory(bug, linked_hashes):
    if not linked_hashes:
        return False
    h = results.stored_hash(bug)
    return bool(h) and any(full.startswith(h) for full in linked_hashes)


def _run_projects(tickets, cfg, explicit=""):
    if explicit.strip():
        key = explicit.strip().upper()
        if not jira_dups.PROJECT_RE.fullmatch(key):
            raise core.BadInput(f"dup-check: --jira-project is not a Jira project key: {explicit!r}")
        return (key,)
    from_tickets = list(
        dict.fromkeys(k.rsplit("-", 1)[0].upper() for k in tickets if workspace.KEY_RE.fullmatch(k.strip().upper()))
    )
    if from_tickets:
        return tuple(from_tickets)
    cfg_proj = str(cfg.get("jiraProject") or "").strip().upper()
    return (cfg_proj,) if jira_dups.PROJECT_RE.fullmatch(cfg_proj) else ()


def save_dups(run_dir, found):
    """Legacy stdin pipe: `found` `{BUG-n: acli search answer}` saved in `<run-folder>/.data/jira-dups.json` as v2 entries,
    dropping the plan's own tickets and detecting soft errors or truncation; returns `{BUG-n: v2_entry}`."""
    plan = results.load_json(run_folder.plan(run_dir), [])
    own = sorted({t["key"].strip().upper() for t in results.plan_tickets(plan if isinstance(plan, dict) else {})})
    own_set = set(own)
    entries = {}
    for bid, data in found.items():
        soft_err = jira.search_error(data)
        if soft_err:
            entries[bid] = {
                "version": 2,
                "status": "failed",
                "checked_at": core.now(),
                "project": "",
                "excluded_keys": own,
                "truncated": False,
                "errors": [scrub.redact(soft_err)],
                "skip_reason": "",
                "queries": [],
                "items": [],
                "assessment": None,
            }
            continue
        raw_items = jira.items(data)
        truncated = jira.search_truncated(data, len(raw_items), 0)
        kept = []
        for x in raw_items:
            if not isinstance(x, dict) or not x.get("key"):
                continue
            key = str(x.get("key")).strip().upper()
            if not key or key in own_set:
                continue
            f = fd if isinstance(fd := x.get("fields"), dict) else x
            lifecycle, st_name, st_cat, res_name = jira.classify_jira_state(f.get("status"), f.get("resolution"))
            kept.append(
                {
                    "key": key,
                    "summary": scrub.redact(" ".join(str(f.get("summary") or "").split()))[:200],
                    "status": st_name,
                    "status_category": st_cat,
                    "resolution": res_name,
                    "lifecycle": lifecycle,
                    "issuetype": jira.field_name(f.get("issuetype")),
                    "priority": jira.field_name(f.get("priority")),
                    "labels": [],
                    "components": [],
                    "updated": str(f.get("updated") or "")[:10],
                    "description": "",
                    "issuelinks": [],
                    "matched_queries": ["stdin"],
                    "enriched": False,
                }
            )
            if len(kept) >= 10:
                break
        entries[bid] = {
            "version": 2,
            "status": "partial" if truncated else "complete",
            "checked_at": core.now(),
            "project": "",
            "excluded_keys": own,
            "truncated": truncated,
            "errors": [],
            "skip_reason": "",
            "queries": [],
            "items": kept,
            "assessment": None,
        }
    jira_dups.save_dups_v2(run_dir, entries)
    return entries


def dup_terms(title):
    """2-3 plain domain words of a draft's title for its Known bugs search."""
    return " ".join(jira_dups.extract_signals(title=str(title)).title_terms[:DUP_TERMS])


def _draft_signals_map(run, d, *, skip_linked=True):
    """Collect `{BUG-n: DefectSignals}` for unfiled CONFIRMED drafts in `run`."""
    linked = _linked_bug_hashes() if skip_linked else set()
    merged_cases = results.merged_cases(d["plan"], d["runs"])
    signals_map = {}
    for b in results.run_bugs(d["runs"]):
        bid = str(b.get("id") or "")
        draft = bug_draft.file(run, bid)
        if (
            results.first_word(b.get("classification")) != "confirmed"
            or not re.fullmatch(r"BUG-\d+", bid)
            or not draft.is_file()
            or _is_linked_in_memory(b, linked)
        ):
            continue
        failed = [c for c in merged_cases if bid in results.case_bugs(c)]
        text = bug_draft.load(draft)
        signals_map[bid] = jira_dups.extract_signals(
            text,
            draft=bug_draft.parse(text),
            entry=b,
            failed_cases=failed,
        )
    return signals_map


def dup_check_all(run_dir, *, as_json=False):
    """`qa-mem dup-check <run-folder> --all [--json] [--no-report]`: context-aware Jira duplicate search and selective
    enrichment for every unfiled CONFIRMED draft at once, persisting v2 records (including skipped/failed) into
    `.data/jira-dups.json`."""
    run = Path(run_dir).resolve()
    cfg, d = core.config(), results.load_run(run)
    tickets = [t["key"].strip().upper() for t in results.plan_tickets(d["plan"])]
    projects = _run_projects(tickets, cfg)
    signals_map = _draft_signals_map(run, d, skip_linked=True)
    if not signals_map:
        if as_json:
            return json.dumps({"version": 2, "bugs": {}}, indent=1), False
        return "no CONFIRMED draft to check against Jira", False
    entries = jira_dups.search_batch(
        signals_map,
        jira_dups.SearchOptions(projects=projects, exclude_keys=tuple(tickets), enrich=True),
    )
    jira_dups.save_dups_v2(run, entries)
    if as_json:
        return json.dumps({"version": 2, "bugs": entries}, indent=1, ensure_ascii=False), True
    lines = [jira_dups.format_summary(bid, entries[bid]) for bid in signals_map]
    return "\n".join(lines), True


def dup_check_bug(run_dir, bug_id, searches, *, as_json=False):
    """`qa-mem dup-check <run-folder> <BUG-n> --search '<alt>' [--json]`: follow-up expansion for one draft, merged into
    `.data/jira-dups.json`."""
    run = Path(run_dir).resolve()
    bid = str(bug_id or "").strip().upper()
    if not re.fullmatch(r"BUG-\d+", bid):
        raise core.BadInput(f"dup-check: not a bug id: {bug_id!r} (expected BUG-n)")
    draft = bug_draft.file(run, bid)
    if not draft.is_file():
        raise core.BadInput(f"dup-check: no bug draft at {draft}")
    cfg, d = core.config(), results.load_run(run)
    tickets = [t["key"].strip().upper() for t in results.plan_tickets(d["plan"])]
    projects = _run_projects(tickets, cfg)
    bugs = results.run_bugs(d["runs"])
    entry_bug = next((b for b in bugs if str(b.get("id") or "") == bid), None)
    failed = [c for c in results.merged_cases(d["plan"], d["runs"]) if bid in results.case_bugs(c)]
    text = bug_draft.load(draft)
    sig = jira_dups.extract_signals(
        text,
        draft=bug_draft.parse(text),
        entry=entry_bug,
        failed_cases=failed,
        extra_searches=searches,
    )
    existing = jira_dups.load_dups(run).get(bid)
    extra_only = bool(
        searches and existing and existing.get("version") == 2 and existing.get("status") in ("complete", "partial")
    )
    res = jira_dups.search_duplicates(
        sig,
        jira_dups.SearchOptions(
            projects=projects,
            exclude_keys=tuple(tickets),
            extra_searches=tuple(searches),
            enrich=True,
            extra_only=extra_only,
        ),
    )
    merged = jira_dups.merge_entry(existing, res)
    jira_dups.save_dups_v2(run, {bid: merged})
    if as_json:
        return json.dumps(merged, indent=1, ensure_ascii=False)
    return jira_dups.format_summary(bid, merged)


def dup_assess(run_dir, bug_id, verdict, *, match="", reason=""):
    """`qa-mem dup-check <run-folder> <BUG-n> --assess <verdict> [--match <KEY>] [--reason '<why>']`: persist assessment."""
    entry = jira_dups.record_assessment(run_dir, bug_id, verdict, match=match, reason=reason)
    a = entry["assessment"]
    ref = f" ({a['match']})" if a["match"] else ""
    why = f" — {a['reason']}" if a["reason"] else ""
    return f"{bug_id.upper()}: recorded {a['verdict']}{ref}{why}"


def dup_query(query, *, jira_project="", exclude=(), searches=(), enrich=True, as_json=False):
    """`qa-mem dup-check --query '<text>' [--jira-project <KEY>] [--exclude K1,K2] [--search '<alt>'] [--no-enrich]
    [--json]`: standalone read-only Stage 1 / ad-hoc Jira defect search without a run folder."""
    cfg = core.config()
    excl_keys = []
    for raw in exclude:
        for tok in re.split(r"[,\s]+", str(raw or "")):
            if not tok:
                continue
            k = tok.strip().upper()
            if not workspace.KEY_RE.fullmatch(k):
                raise core.BadInput(f"dup-check: --exclude is not a Jira key: {tok!r}")
            if k not in excl_keys:
                excl_keys.append(k)
    projects = _run_projects(excl_keys, cfg, explicit=jira_project)
    sig = jira_dups.extract_signals(str(query or ""), extra_searches=searches)
    res = jira_dups.search_duplicates(
        sig,
        jira_dups.SearchOptions(
            projects=projects,
            exclude_keys=tuple(excl_keys),
            extra_searches=tuple(searches),
            enrich=enrich,
        ),
    )
    if as_json:
        return json.dumps(res, indent=1, ensure_ascii=False)
    return jira_dups.format_summary("query", res, handoff_hint=False)


def inbox_sync(con, project):
    """`qa-mem inbox <project>`: qa-inbox in one call: the inbox search (`inboxJql`, else DEFAULT_INBOX_JQL)
    into INBOX.md (inbox), and beside it the filed bugs' Jira states into memory (memory.bug_sync), with read-only
    acli searches run at once. BadInput without acli, or when acli says it is signed out."""
    from concurrent.futures import ThreadPoolExecutor

    from . import memory

    acli = shutil.which("acli")
    if not acli:
        raise core.BadInput("inbox: qa-inbox needs acli (install it, then `acli jira auth login`)")
    cfg = core.config()
    jql = str(cfg.get("inboxJql") or "").strip() or DEFAULT_INBOX_JQL
    sync_jql = bug_memory.sync_jql(con)
    with ThreadPoolExecutor(max_workers=2) as pool:
        listed = pool.submit(
            jira.acli_json,
            acli,
            [
                "jira",
                "workitem",
                "search",
                "--jql",
                jql,
                "--fields",
                "key,summary,status,priority",
                "--limit",
                "50",
                "--json",
            ],
            60,
        )
        states = (
            pool.submit(
                jira.acli_json,
                acli,
                ["jira", "workitem", "search", "--jql", sync_jql, "--fields", "key,status", "--paginate", "--json"],
                120,
            )
            if sync_jql
            else None
        )
        data, err = listed.result()
        synced = states.result() if states else None
    if err:
        hint = ": run `acli jira auth login`" if jira.ACLI_AUTH_RE.search(err) else ""
        raise core.BadInput(f"inbox: the inbox search failed ({err}){hint}")
    out, archive_res = inbox_run(con, project, data, cfg.get("jiraKeyPrefix"), from_sync=True)
    out = out.rstrip("\n")
    archive_note = format_archive_summary(archive_res)
    if synced is None:
        tail = "bug-sync: no FILED bugs with a Jira key to sync"
    elif synced[1]:
        tail = f"bug-sync: the Jira search failed ({synced[1]}); nothing changed"
    else:
        tail = "bug-sync: " + memory.bug_sync(con, synced[0])
    footer = [
        *(archive_note.splitlines() if archive_note else []),
        tail,
        f"qa-mem inbox: wrote {inbox_path(Path(project).resolve())}",
    ]
    return f"{out}\n\n" + "\n".join(footer)
