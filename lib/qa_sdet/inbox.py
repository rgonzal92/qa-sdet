"""Tickets across run folders: `inbox` (Jira tickets assigned to me), `prep` (one ticket's bundle) and `trace`."""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

from . import (
    approvals,
    bug_memory,
    core,
    jira,
    md,
    plan_file,
    plan_lint,
    results,
    run_folder,
    runstate,
    ticket_change,
    workspace,
)

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    import sqlite3
    from typing import Any

    from .contracts import JsonObj

SEARCH_LIMIT = 50  # the qa-inbox skill's `--limit`: a search that brings exactly this many may have stopped there


# ---------- inbox: Jira tickets assigned to me, NEW ones flagged ----------


@core.record
class ParsedInbox:
    """Normalized Jira search items, and whether the list is whole (INBOX.md's counts line says when it may be cut)."""

    items: list[JsonObj]  # normalized valid items (before dedup), same shape as inbox_items()
    raw_count: int  # len(raw_list) before skipping malformed elements
    complete: bool  # True only when the search provably returned every ticket
    skip_reason: str  # "" when complete; plain-English explanation otherwise


def _int_field(envelope: dict[str, Any], key: str) -> int | None:
    """An integer field of a Jira envelope (rejecting bool), else None."""
    v = envelope.get(key)
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _completeness_skip(envelope: dict[str, Any] | None, raw_count: int, valid_count: int, from_sync: bool) -> str:
    """Why this inbox payload may not hold every ticket the search matched, or '' when the list is complete."""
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
    if envelope is not None and (err := jira.search_error(envelope)):
        raise core.BadInput(f"inbox: Jira returned an error ({core.short(err, 200)})")
    if not jira.has_items(data):
        raise core.BadInput("inbox: expected a list of Jira items (or an object with issues / workItems / values)")
    raw = jira.items(data)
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


@core.record
class FolderStatus:
    """What Jira says of the local ticket folders' tickets, for the archive reconciliation."""

    done: dict[str, bool] | None  # {KEY: done} of each key Jira returned; None when no status could be read
    why: str  # why `done` is None ("" when read), or why nothing is archived
    archive: bool = True  # whether a done ticket's folder may move into archive/ (--stdin: only open ones are known)
    # the keys Jira says are open and assigned to the signed-in user (`assignee = currentUser()`): only their archived
    # folders come back; None when that could not be read (`mine_why` says why), and then none does
    mine: set[str] | None = None
    mine_why: str = ""


MINE_JQL = "assignee = currentUser()"
STDIN = FolderStatus(done=None, why="--stdin gives no Jira status")


def folder_keys(folder: Path) -> list[str]:
    """The tickets of a ticket folder: the key its name gives, then its plan's other tickets (a folder of several)."""
    keys = [workspace.ticket_folder_key(folder.name)] + [
        plan_file.key(t) for t in plan_file.tickets(plan_file.load(folder))
    ]
    return list(dict.fromkeys(k for k in keys if k and workspace.KEY_RE.fullmatch(k)))


def local_keys(qa_out: Path) -> list[str]:
    """The keys of the ticket folders in qa-out/tickets/ and qa-out/archive/ (real folders, never a link), sorted: the
    keys whose Jira status decides where each folder belongs."""
    keys: set[str] = set()
    if Path(qa_out).is_symlink() or not Path(qa_out).is_dir():
        return []  # never a folder's names from outside the project: reconcile_archive refuses it anyway
    for root in (Path(qa_out) / core.TICKETS_DIR, Path(qa_out) / core.ARCHIVE_DIR):
        if root.is_dir() and not root.is_symlink():
            try:
                keys |= {
                    k
                    for p in root.iterdir()
                    if p.is_dir() and not p.is_symlink() and workspace.ticket_folder_key(p.name)
                    for k in folder_keys(p)
                }
            except OSError:
                continue  # unreadable: its folders get no status and stay where they are
    return sorted(keys)


def folder_states(data: Any) -> dict[str, bool]:
    """{KEY: done} from a read-only `key,status` search: done when Jira's status says the ticket is closed, the rule
    bug-sync reads (jira.classify_jira_state). A key the search did not return is absent: nothing is known of it."""
    if isinstance(data, dict) and (err := jira.search_error(data)):
        raise core.BadInput(f"inbox: the Jira status search returned an error ({core.short(err, 200)})")
    if not jira.has_items(data):
        raise core.BadInput("inbox: the Jira status search returned no list of items")
    out = {}
    for it in jira.items(data):
        if isinstance(it, dict) and workspace.KEY_RE.fullmatch(key := str(it.get("key") or "").strip().upper()):
            f = fd if isinstance(fd := it.get("fields"), dict) else {}
            status = f.get("status") if f.get("status") is not None else it.get("status")
            out[key] = jira.classify_jira_state(status)[0] != "open"
    return out


def _restore_archived(qa_out: Path, status: FolderStatus, res: ArchiveResult, moved: list[tuple[Path, Path]]) -> None:
    """Move archived folders whose ticket Jira says is open again and assigned to the signed-in user from
    qa-out/archive/ back into qa-out/tickets/; when the assignee could not be read, none, said once."""
    done, mine = status.done or {}, status.mine
    adir = qa_out / core.ARCHIVE_DIR
    if not adir.is_dir():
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
    unverified = False
    for key in sorted(by_key):
        # one of its tickets open again and the user's (a folder of several: any); done, someone else's, unassigned
        # or not returned by Jira: it stays archived
        reopened = {k for p in by_key[key] for k in folder_keys(p) if done.get(k) is False}
        if reopened and mine is None:
            unverified = True
            continue
        if not reopened & (mine or set()):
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
    if unverified:
        res.skipped.append(f"restoring ({status.mine_why or 'the assignee was not read'}); restored nothing")


def _end_left_batch(qa_out: Path, src: Path) -> None:
    """A batch a stopped session left in ticket folder `src` (the run an expired marker names, or a batch `teardown
    --no-index` left open: no live one, _archive_done checks), ended before `src` is archived, as the next dispatch
    ends one (ADR 0007): its decisions pending again. Once archived it is no run folder, and that dispatch can't (#202).
    Any other folder is left as it is, its plan.json unwritten."""
    named = run_folder.named_run(qa_out)
    if (named and named.run.resolve() == src.resolve()) or runstate.batch_opened(src) is not None:
        runstate.close_batch(src)
        approvals.reset_run_approvals(src)


def _archive_done(qa_out: Path, done: dict[str, bool], res: ArchiveResult, moved: list[tuple[Path, Path]]) -> None:
    """Move ticket folders whose ticket Jira says is done from qa-out/tickets/ into qa-out/archive/, whoever it is
    assigned to; a folder whose key Jira did not return stays, said once."""
    tdir = qa_out / core.TICKETS_DIR
    if not tdir.is_dir():
        return
    try:
        entries = sorted(tdir.iterdir(), key=lambda p: p.name)
    except OSError as e:
        res.skipped.append(f"archiving from {core.TICKETS_DIR}/ ({e.strerror or e})")
        return
    folders = [
        (p, folder_keys(p))
        for p in entries
        if p.is_dir() and not p.is_symlink() and workspace.ticket_folder_key(p.name)
    ]
    if unknown := sorted({k for _, ks in folders for k in ks if k not in done}):
        res.skipped.append(f"archiving of {', '.join(unknown)} (Jira did not return it); kept in {core.TICKETS_DIR}/")
    departed = [p for p, ks in folders if ks and all(done.get(k) is True for k in ks)]  # every ticket in it done
    adir: Path | None = None
    for src in departed:
        if run_folder.live_in(qa_out, src) or runstate.batch_active(src):
            res.skipped.append(f"archive of {core.TICKETS_DIR}/{src.name} (a run is active in it)")
            continue
        try:
            _end_left_batch(qa_out, src)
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


def reconcile_archive(qa_out: Path, status: FolderStatus, *, con: sqlite3.Connection | None = None) -> ArchiveResult:
    """Reconcile qa-out/tickets/ and qa-out/archive/ with each ticket's Jira status (`status.done`, {KEY: done}):
    restore the archived folders of open tickets assigned to the signed-in user (`status.mine`) first, then archive
    the ticket folders of done ones; update memory DB paths and qa-out/README.md. `done` None (no status could be
    read): nothing moves, said once when a ticket folder exists."""
    done, skip_reason, archive = status.done, status.why, status.archive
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
        if done is None:
            if local_keys(qa_out):
                res.skipped.append(f"archiving ({skip_reason or 'no Jira status was read'}); moved nothing")
        else:
            _restore_archived(qa_out, status, res, moved)
            if archive:
                _archive_done(qa_out, done, res, moved)
            elif skip_reason and (qa_out / core.TICKETS_DIR).is_dir():
                res.skipped.append(f"archiving ({skip_reason}); moved nothing to {core.ARCHIVE_DIR}/")
    if moved:
        from . import report

        for old_abs, new_abs in moved:
            if not bug_memory.move_paths(old_abs, new_abs, con=con):
                res.skipped.append(f"the memory DB's paths of {new_abs.name} (the DB was busy or unreadable)")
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
    status: FolderStatus = STDIN,
) -> tuple[str, ArchiveResult]:
    """(INBOX.md Markdown with the Next line, ArchiveResult): reconcile qa-out/tickets/ <-> qa-out/archive/ by each
    ticket's Jira status (`status`; an archived folder comes back only for a ticket open and assigned to the user;
    from --stdin, which can verify neither, nothing moves; when no status is read: nothing moves; tickets listed in
    this inbox are never archived), write INBOX.md
    (the table, no Next line) and update meta inbox_seen."""
    proj = workspace.project_dir(project)  # a typo must not create a stray folder
    parsed = data if isinstance(data, ParsedInbox) else parse_inbox(data, from_sync=from_sync)
    out = core.qa_out_of(proj)
    items = list({x["key"]: x for x in parsed.items}.values())  # a key listed twice (paged search) is one ticket
    active_keys = {x["key"] for x in items}
    if status is STDIN:  # it lists open tickets, never whose: nothing comes back, and nothing goes
        why = "--stdin gives no Jira status of the tickets it does not list"
        status = FolderStatus(done={}, why=why, archive=False, mine=None, mine_why="--stdin cannot verify the assignee")
    if status.done is not None:  # #92: a ticket listed in the inbox's own open queue is never archived (even under a
        # Done-category custom JQL); being listed restores nothing: a custom inboxJql may list other people's tickets
        status = core.replace(status, done={**status.done, **dict.fromkeys(active_keys, False)})
    if os.path.lexists(out):
        if out.is_symlink() or not out.is_dir():
            core.ensure_qa_out(proj)  # raises BadInput before touching anything
        archive_res = reconcile_archive(out, status, con=con)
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
    qa_map = runstate.qa_verdicts_by_key(out, active_keys)
    show_updated = any(x["updated"] for x in items)
    show_qa = bool(qa_map)
    counts = f"{today or datetime.now().strftime('%Y-%m-%d')} · {len(items)} open, {len(new)} new" + (  # noqa: DTZ005 - the user's local date (stored times use core.now(), UTC)
        f", {len(changed)} changed" if changed else ""
    )
    if not parsed.complete:  # found by audit: `50 open` gave no sign the search stopped there
        counts += (
            f" (the list may be cut at {SEARCH_LIMIT}: narrow `inboxJql` in the config to see the rest)"
            if len(parsed.items) >= SEARCH_LIMIT
            else f" (the list may be incomplete: {parsed.skip_reason})"
        )
    lines = ["# Jira inbox", counts, ""]
    if items:
        head = ["New", "Key", "Summary", "Status", "Priority"] + ["Updated"] * show_updated + ["Last QA"] * show_qa
        lines += [md.row(*head), "|" + "---|" * len(head)]
        for x in items:
            cols = [x["tag"], x["key"], x["summary"], x["status"], x["priority"]]
            if show_updated:
                cols.append(x["updated"][:10])
            if show_qa:
                state = qa_map.get(x["key"], "—")
                cols.append(results.VERDICT_ICON.get(state, state))  # a Verdict with its icon; analysis, plan as said
            lines.append(md.row(*cols))
    else:
        lines.append("No open tickets in the inbox search.")
    urgent = [x["key"] for x in items if x["tag"] in ("NEW", "CHANGED")]
    unpassed = [x["key"] for x in items if qa_map.get(x["key"]) != "PASS"]
    # found live: Next named two tickets already tested while four untested ones sat lower in the list
    # an analysis or a plan that never ran (qa-plan, qa-plan --analyze-only, a --review) leaves its ticket untested: Last QA says
    # analysis, plan or NOT STARTED
    never_ran = (None, "analysis", "plan", "NOT STARTED")
    untested = [x["key"] for x in items if qa_map.get(x["key"]) in never_ran] if qa_map else []
    fresh = [k for k in urgent if k in untested] or untested[:3]
    pick = fresh or urgent or unpassed[:3]  # every ticket passed here, none new or changed: nothing to pick
    p = str(prefix or "").strip().rstrip("-")
    p = p.upper() if p.isascii() else ""
    num = lambda k: k[len(p) + 1 :] if p and k.startswith(p + "-") else k
    planned = ("plan", "NOT STARTED")  # a plan, nothing run yet: qa-run runs it
    runs = [num(k) for k in pick if qa_map.get(k) in planned]
    verifies = [num(k) for k in pick if qa_map.get(k) not in planned]
    said = [f"/qa-sdet:{cmd} {' '.join(ks)}" for cmd, ks in (("qa-run", runs), ("qa-verify", verifies)) if ks]
    passed = "Next: nothing to test: every listed ticket already passed QA here (they are still open in Jira)"
    nxt = f"Next: {' · '.join(said)}" if said else passed if items else "Next: nothing to test"
    text = "\n".join(lines) + "\n"
    core.write(inbox_path(proj, create=True), text)  # the table alone: what to do next is said, never filed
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
    return f"{text}\n{nxt}\n", archive_res


def inbox(con, project, data, prefix=None, today=None):
    """Markdown for INBOX.md (also printed), written in the project's qa-out; tracks {key: status} in meta inbox_seen and
    cross-references the verdicts in qa-out/."""
    return inbox_run(con, project, data, prefix, today)[0]


# ---------- prep: single deterministic read-only ticket+plan+rules+memory bundle ----------


def _with_drift(state, tickets, ac_field=""):
    """plan_state plus `drift` {KEY: {fields_changed, prior_captured_at}} for tickets whose Jira text changed since the
    plan's source_snapshot. A drifted ticket's carried passes move to retest_cases: they were checked against the old
    requirements."""
    lr, rp = state.get("latest_run"), state.get("reusable_plan")
    rp_is_ticket = bool(rp and rp.get("run_dir") and Path(rp["run_dir"]).parent.name == core.TICKETS_DIR)
    lr_is_ticket = bool(lr and lr.get("run_dir") and Path(lr["run_dir"]).parent.name == core.TICKETS_DIR)
    order = (rp, lr) if (rp_is_ticket and not lr_is_ticket) else (lr, rp)
    plan = next((plan_file.load(x["run_dir"]) for x in order if x and x.get("run_dir")), None)
    before = {
        plan_file.key(t): t.get("source_snapshot")  # case and spaces ignored, as plan-find reads it
        for t in plan_file.tickets(plan)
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
    lr = runstate.drifted_retest(lr, drift) if drift and lr else lr
    live_sources = {
        str(t["key"]).upper(): (t.get("source_ac_ids") or [], t.get("source_acs") or {})
        for t in tickets
        if isinstance(t, dict) and t.get("key") and (t.get("source_ac_ids") or t.get("source_acs"))
    }
    fidelity = plan_lint.ac_fidelity_by_ticket(plan, live_sources) if isinstance(plan, dict) and plan else {}
    return {**state, "latest_run": lr, "drift": drift, "ac_fidelity": fidelity}


# what a ticket run needs from the config (references/run-setup.md, Config)
RUN_CONFIG = ("app", "qaBaseUrl", "allowedHosts", "ssoHost", "jiraProject", "jiraKeyPrefix", "mapRoute", "buildSource")
BROWSERS = ("chrome", "msedge", "firefox", "webkit")


def _config_missing(cfg):
    """The config keys a ticket run needs and lacks (run-setup's Config asks for them once), `browser` when it is
    none of the four."""
    missing = [k for k in RUN_CONFIG if not cfg.get(k)]
    return missing + ([] if cfg.get("browser") in BROWSERS else ["browser"])


def _route_code(con, routes, terms=()):
    """{route: ["[rule|api] label: value", …]}: the code map's rules and endpoints of the routes a ticket points at,
    so a plan cites them without a `qa-mem code` call per route. The rows naming the ticket's words come first; up to
    BACKEND_ROWS of the CODE_ROWS go to the linked server rows, so a busy page's own rows never push its server
    validation out (the caps: ticket_bundle's)."""
    from . import codemap
    from .ticket_bundle import BACKEND_ROWS, CODE_ROUTES, CODE_ROWS

    words = [w.rstrip("s") for w in terms if w]
    hits = lambda x: sum(w in f"{x['label']} {x['value']}".lower() for w in words)
    out = {}
    for r in routes[:CODE_ROUTES]:
        rows = [x for x in codemap.codemap_rows(con, r) if x["kind"] in ("rule", "api")]
        rows = sorted(rows, key=lambda x: -hits(x))  # stable: the code map's order breaks ties
        server = [x for x in rows if x["page"] == "*"]
        own = [x for x in rows if x["page"] != "*"]
        kept_server = server[: max(BACKEND_ROWS, CODE_ROWS - len(own))]
        kept = {id(x) for x in own[: CODE_ROWS - len(kept_server)] + kept_server}
        if rows:
            out[r] = [
                f"[{x['kind']}] {core.short(x['label'], 60)}: {core.short(x['value'], 100)}"
                for x in rows
                if id(x) in kept
            ]
    return out


def _memory_state(con, routes):
    """What prep's context adds about memory itself: the risk of the top candidate routes (gaps.route_risk), the build
    deployed now, the last tenant a run saw, and how far each mapped repo's code map is behind its HEAD; empty keys
    left out."""
    from . import codemap, gaps, ticket_bundle

    mapped = con.execute("SELECT DISTINCT repo, area FROM codemap WHERE repo IS NOT NULL AND repo != ''").fetchall()
    behind = codemap._codemap_behind(con, mapped) if mapped else ""
    state = {
        "route_risk": gaps.route_risk(con, routes[: ticket_bundle.RISK_ROUTES]),
        "deployed_build": core.meta(con, "build"),
        "last_tenant": core.last_tenant(con),
        "codemap_behind": behind if behind and behind != "not from git" else "",
    }
    return {k: v for k, v in state.items() if v}


def prep(con, project, key_args, *, query="", repos=(), workspaces=()):
    """The ticket bundle for a plan (ticket_bundle.gather's shared steps, then prep's own blocks): the keys, Jira
    ticket + comments (via read-only acli, every call at once), reusable plan/run state, qa-rules.md, the plan's
    skeleton, the config keys missing, memory's context (with the rules and endpoints of the top candidate routes) and
    the source folders with the code map the text names (trace.source_bundle; `repos`: the --repo folders;
    `workspaces`: the --workspace folders, searched like config `sourceRoots`) in one scrubbed JSON dict; memory's
    global route and bug lists only while the tickets have no run, or their Jira text changed since it. With no
    ticket, `query` (a description) is the text: no Jira, no plan state. Its size goes to the plugin log
    (ticket_bundle.measure)."""
    from . import codemap, ticket_bundle, trace  # trace sits below this module

    ask = ticket_bundle.Ask(project=project, ticket_args=key_args, query=query, repos=repos)
    plan_find = lambda proj, keys: runstate.plan_find(proj, keys=keys) if keys else None
    got = ticket_bundle.gather(con, ask, meanwhile=plan_find)
    cfg, keys, tickets = got.cfg, got.keys, got.tickets
    state = _with_drift(got.meanwhile, tickets, got.ac_field) if got.meanwhile is not None else None
    context = got.context
    candidates = [x["route"] for x in context.get("candidate_routes") or []]
    if context:
        context["code"] = _route_code(con, candidates, context.get("terms") or [])
        context |= _memory_state(con, candidates)
    bundle = {
        "keys": keys,
        "acli": (bool(got.acli) and not got.signed_out) if keys else None,
        **({"acli_error": got.signed_out} if got.signed_out else {}),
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
            "kind": "plan",
            "created": core.now(),
            **approvals.skeleton(),  # planning records needed approvals; the run decides
            "env": {"url": cfg.get("qaBaseUrl"), "browser": cfg.get("browser")},
            "tickets": [  # issue_type steers the Defect fix analysis and words the Jira comment
                {
                    "key": t["key"],
                    **(
                        {"issue_type": it}
                        if (it := t["fields"].get("issuetype") if isinstance(t.get("fields"), dict) else "")
                        else {}
                    ),
                    "source_snapshot": t["source_snapshot"],
                    **({"source_ac_ids": t["source_ac_ids"]} if t.get("source_ac_ids") else {}),
                    **({"source_acs": t["source_acs"]} if t.get("source_acs") else {}),
                }
                for t in tickets
                if t.get("source_snapshot")
            ],
        }
        if keys
        else None,
        "rules": got.rules,
        "context": context,
        "source": trace.source_bundle_from_repos(con, got.repos, got.repo_warnings, got.lookup, query, candidates),
    }
    roots = [*core.strs(cfg, "sourceRoots"), *workspaces]
    siblings = {
        k: ticket_change.sibling_block(s)["repos"]
        for k in keys
        if roots and (s := ticket_change.siblings(roots, k, [r["path"] for r in got.repos])).repos
    }
    if siblings:  # the workspace repos whose commits name a ticket: a dependency trace adds them as --repo folders
        bundle["source"]["sibling_commits"] = siblings
    if not (
        state and (state.get("latest_run") or {}).get("has_runs") and not state.get("drift")
    ):  # tested, unchanged: the
        open_bugs = [b for b in (bug_memory.listing(con, st) for st in core.VISIBLE) if not b.startswith("no ")]
        bundle |= {  # plan stands, and the context names its pages and bugs
            "routes": codemap.code(con),
            "bugs_open": "\n".join(open_bugs) or "no OPEN bugs",
            "bugs_fixed": bug_memory.listing(con, "FIXED"),
        }
    sealed = ticket_bundle.seal(bundle)
    ticket_bundle.measure(got.project, sealed)
    return sealed


# ---------- Jira reads in one call: dup-check --all, inbox (read-only acli: search only) ----------
DEFAULT_INBOX_JQL = "assignee = currentUser() AND statusCategory != Done ORDER BY updated DESC"


def _mine(read: tuple[list, list, str], searched: bool) -> dict[str, Any]:
    """FolderStatus's `mine` and `mine_why` from search_keys' (items, warnings, error) of the assignee search: the
    keys it returned open; None when it failed. A key Jira refused alone is simply not the user's: it stays."""
    if not searched:
        return {"mine": set()}
    if read[2]:
        return {"mine": None, "mine_why": f"the Jira assignee search failed ({read[2]})"}
    try:
        states = folder_states(read[0])
    except core.BadInput as e:
        return {"mine": None, "mine_why": str(e).removeprefix("inbox: ")}
    return {"mine": {k for k, is_done in states.items() if not is_done}}


def inbox_sync(con, project):
    """`qa-mem inbox <project>`: qa-inbox in one call: the inbox search (`inboxJql`, else DEFAULT_INBOX_JQL)
    into INBOX.md (inbox), and beside it the filed bugs' Jira states into memory (memory.bug_sync), with read-only
    acli searches run at once. BadInput without acli, or when acli says it is signed out."""
    from concurrent.futures import ThreadPoolExecutor

    from . import memory

    acli = jira.acli_path()
    if not acli:
        raise core.BadInput("inbox: qa-inbox needs acli (install it, then `acli jira auth login`)")
    cfg = core.config()
    jql = str(cfg.get("inboxJql") or "").strip() or DEFAULT_INBOX_JQL
    bug_keys = bug_memory.sync_keys(con)
    keys = local_keys(core.qa_out_of(workspace.project_dir(project)))
    with ThreadPoolExecutor(max_workers=4) as pool:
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
        # each a chunked key search: one deleted or hidden key is named, never the end of the others' (search_keys)
        states = pool.submit(jira.search_keys, acli, bug_keys, "key,status") if bug_keys else None
        statuses = pool.submit(jira.search_keys, acli, keys, "key,status") if keys else None
        # the same keys narrowed to the signed-in user's: only these archived folders may come back
        assigned = pool.submit(jira.search_keys, acli, keys, "key,status", where=MINE_JQL) if keys else None
        data, err = listed.result()
        synced = states.result() if states else None
        folders = statuses.result() if statuses else ([], [], "")
        mine_read = assigned.result() if assigned else ([], [], "")
    if err:
        hint = ": run `acli jira auth login`" if jira.is_auth_error(err) else ""
        raise core.BadInput(f"inbox: the inbox search failed ({err}){hint}")
    if folders[2]:
        status = FolderStatus(done=None, why=f"the Jira status search failed ({folders[2]})")
    else:
        try:
            status = FolderStatus(done=folder_states(folders[0]) if keys else {}, why="")
        except core.BadInput as e:
            status = FolderStatus(done=None, why=str(e).removeprefix("inbox: "))
    status = core.replace(status, **_mine(mine_read, bool(keys)))
    out, archive_res = inbox_run(con, project, data, cfg.get("jiraKeyPrefix"), from_sync=True, status=status)
    out = out.rstrip("\n")
    archive_note = format_archive_summary(archive_res)
    if synced is None:
        tail = "bug-sync: no FILED bugs with a Jira key to sync"
    elif synced[2]:
        tail = f"bug-sync: the Jira search failed ({synced[2]}); nothing changed"
    else:
        try:
            tail = "bug-sync: " + memory.bug_sync(con, synced[0]).removeprefix("bug-sync: ")
        except core.BadInput as e:  # INBOX.md and the archive moves are done: the sync's failure is said beside them
            tail = f"bug-sync: {str(e).removeprefix('bug-sync: ')}; nothing changed"
    # a key Jira refused alone (deleted, moved, hidden): the others were read
    unread = [f"archive: skipped the status of {w}" for w in folders[1]]
    unread += [f"bug-sync: skipped {w}" for w in (synced[1] if synced else [])]
    footer = [
        *(archive_note.splitlines() if archive_note else []),
        *unread,
        tail,
        f"qa-mem inbox: wrote {inbox_path(Path(project).resolve())}",
    ]
    return f"{out}\n\n" + "\n".join(footer)
