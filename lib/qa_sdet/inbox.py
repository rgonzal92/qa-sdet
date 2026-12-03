"""Tickets across run folders: `inbox` (Jira tickets assigned to me), `prep` (one ticket's bundle) and `trace`."""

import json
import re
import shutil
from datetime import datetime
from pathlib import Path

from . import core, jira, md, results, runstate, scrub, workspace

SEARCH_LIMIT = 50  # the qa-inbox skill's `--limit`: a search that brings exactly this many may have stopped there


# ---------- inbox: Jira tickets assigned to me, NEW ones flagged ----------


def inbox_items(data):
    """acli search JSON (a list, or {issues|workItems|values: [...]}) -> [{key, summary, status, priority, updated}]."""
    if isinstance(data, dict):
        data = next((data[k] for k in ("issues", "workItems", "values") if isinstance(data.get(k), list)), None)
    if not isinstance(data, list):
        raise core.BadInput("inbox: expected a list of Jira items (or an object with issues / workItems / values)")
    out = []
    for it in data:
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
    if data and not out:  # another JSON shape must not read as "no open tickets"
        raise core.BadInput(
            f'inbox: none of the {len(data)} items has a Jira key ("key": "PROJ-1234"); ask the search for '
            "the key field"
        )
    return out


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


def unread_plan_key(p, d):
    """The key of a ticket's own folder (qa-out/<KEY>-<slug>/ or <KEY>/, `d` its load_run) that ran but whose plan.json
    gives no ticket a verdict (it can't be read): that ticket's newest run is BLOCKED, and no older folder's verdict
    stands in for it."""
    ran_unread = (d["runs"] or d["unread"]) and not results.plan_tickets(d["plan"])
    return workspace.ticket_folder_key(p.name) if ran_unread else ""


def _qa_verdicts_by_key(qa_out, keys):
    """Newest local QA status/verdict per ticket key from `<project>/qa-out/`."""
    if not keys or not qa_out.is_dir():
        return {}
    dirs = runstate.plan_folders(qa_out)
    found = {}
    for p in dirs:
        d = results.load_run(p)
        plan, runs = d["plan"], d["runs"]
        tickets = results.plan_tickets(plan)
        matching = [t for t in tickets if t["key"].strip().upper() in keys and t["key"].strip().upper() not in found]
        if (lost := unread_plan_key(p, d)) in keys and lost not in found:
            found[lost] = results.VERDICT_ICON["BLOCKED"]
        if not matching:
            continue
        kind = str(plan.get("kind") or "")
        vmap = (
            {}
            if kind in ("analysis", "plan")
            else results.verdicts(plan, runs, results.merged_cases(plan, runs), results.run_bugs(runs), d["unread"])
        )
        for t in matching:
            found[t["key"].strip().upper()] = (
                kind if kind in ("analysis", "plan") else results.VERDICT_ICON[vmap[t["key"]][0]]
            )
        if len(found) == len(keys):
            break
    return found


def inbox_path(project, create=False):
    """qa-out/INBOX.md of the project."""
    return (core.ensure_qa_out(project) if create else core.qa_out_of(project)) / "INBOX.md"


def inbox(con, project, data, prefix=None, today=None):
    """Markdown for INBOX.md (also printed), written in the project's qa-out; tracks {key: status} in meta inbox_seen and
    cross-references the verdicts in qa-out/."""
    proj = workspace.project_dir(project)  # a typo must not create a stray folder
    out = proj / "qa-out"
    came = inbox_items(data)
    items = list({x["key"]: x for x in came}.values())  # a key listed twice (paged search) is one ticket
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
    qa_map = _qa_verdicts_by_key(out, {x["key"] for x in items})
    show_updated = any(x["updated"] for x in items)
    show_qa = bool(qa_map)
    counts = f"{today or datetime.now().strftime('%Y-%m-%d')} · {len(items)} open, {len(new)} new" + (  # noqa: DTZ005 - the user's local date (stored times use core.now(), UTC)
        f", {len(changed)} changed" if changed else ""
    )
    if len(came) == SEARCH_LIMIT:  # found by audit: `50 open` gave no sign the search stopped there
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
    return text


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
        whole = lambda c: {"case": x} if (x := _case_in_chain(lr["run_dir"], c["id"])) else {}
        lr = {
            **lr,
            "passed_cases": [c for c in lr["passed_cases"] if c not in moved],
            "retest_cases": lr["retest_cases"] + [{**c, "status": "PASS", **whole(c)} for c in moved],
        }
    return {**state, "latest_run": lr, "drift": drift}


def _case_in_chain(run_dir, cid, hops=10):
    """The whole case object of TC id `cid` (steps, expected): from the plan that last had it in its cases, following
    retest_of back (a pass an earlier partial retest carried is only a summary in prior_passed)."""
    d = Path(run_dir)
    for _ in range(hops):
        plan = results.load_json(d / ".data" / "plan.json", [])
        plan = plan if isinstance(plan, dict) else {}
        hit = next((c for c in results.entries(plan, "cases") if str(c.get("id")) == str(cid)), None)
        prev = str(plan.get("retest_of") or "")
        if hit or not prev or Path(prev).name != prev or prev in (".", ".."):  # a sibling run folder only
            return hit
        d = d.parent / prev
    return None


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
    tickets, signed_out = jira.tickets(acli, keys, ac_field) if acli else ([], "")
    acli_ok = (bool(acli) and not signed_out) if keys else None
    rules_path = proj / "qa-rules.md"
    rules = ""
    if rules_path.is_file() and not rules_path.is_symlink():
        try:
            rules = rules_path.read_text(encoding="utf-8", errors="replace").strip()[: workspace.RULES_CAP]
        except OSError:
            rules = ""
    said = []  # the tickets' own words: what memory should look up for this plan
    for t in tickets:
        tfields = fd if isinstance(fd := t.get("fields"), dict) else {}
        for k in ("summary", "description", ac_field):
            if k and isinstance(tfields.get(k), str):
                said.append(tfields[k])
        said += [
            str(x.get("name") if isinstance(x, dict) else x)
            for k in ("components", "labels")
            for x in (tfields[k] if isinstance(tfields.get(k), list) else [])
        ]
    said += [query] if query else []
    state = _with_drift(runstate.plan_find(proj, keys=keys), tickets, ac_field) if keys else None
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
        "source": trace.source_bundle(con, proj, cfg, "\n".join(said), query, extra),
    }
    if not (
        state and (state.get("latest_run") or {}).get("has_runs") and not state.get("drift")
    ):  # tested, unchanged: the
        open_bugs = [b for b in (memory.bugs(con, st) for st in core.VISIBLE) if not b.startswith("no ")]
        bundle |= {  # plan stands, and the context names its pages and bugs
            "routes": codemap.code(con),
            "bugs_open": "\n".join(open_bugs) or "no OPEN bugs",
            "bugs_fixed": memory.bugs(con, "FIXED"),
        }
    return scrub.redact_json(bundle)


# ---------- Jira reads in one call: dup-check --all, inbox-sync (read-only acli: search only) ----------
DEFAULT_INBOX_JQL = "assignee = currentUser() AND statusCategory != Done ORDER BY updated DESC"
DUP_TERMS = 3  # plain words of a draft's title in its Known bugs search (references/jira.md)


def save_dups(run_dir, found):
    """found {BUG-n: acli search answer} saved in <run>/.data/jira-dups.json as {BUG-n: [{key, summary}]} (at most 10,
    summaries scrubbed, the plan's own tickets left out: a ticket of type Bug finds itself); returns what it saved."""
    plan = results.load_json(Path(run_dir) / ".data" / "plan.json", [])
    own = {t["key"].strip().upper() for t in results.plan_tickets(plan if isinstance(plan, dict) else {})}
    f = Path(run_dir) / ".data" / "jira-dups.json"
    try:
        saved = json.loads(f.read_text(encoding="utf-8"))
        saved = saved if isinstance(saved, dict) else {}
    except (OSError, ValueError):
        saved = {}
    out = {}
    for bid, data in found.items():
        items = [
            x
            for x in jira.items(data)
            if isinstance(x, dict) and x.get("key") and str(x.get("key")).strip().upper() not in own
        ]
        out[bid] = saved[bid] = [
            {
                "key": str(x.get("key")),
                "summary": scrub.redact(
                    " ".join(str((fd if isinstance(fd := x.get("fields"), dict) else x).get("summary") or "").split())
                )[:200],
            }
            for x in items[:10]
        ]
    core.write(f, json.dumps(saved, indent=1) + "\n")
    return out


def dup_terms(title):
    """2-3 plain words of a draft's title for its Known bugs search: letters first, no stop words."""
    from . import memory

    words = [w.lower() for w in re.findall(r"[A-Za-z][A-Za-z0-9]{2,}", str(title))]
    return " ".join([w for w in words if w not in memory.STOP_WORDS][:DUP_TERMS])


def dup_check_all(run_dir):
    """`qa-mem dup-check <run> --all`: run-setup's duplicate check for each CONFIRMED draft of the run at once: its
    Known bugs search (references/jira.md, read-only acli, all in parallel) and the hits saved (save_dups). (The lines
    to print: each draft's count and possible duplicates; whether anything was searched, so the caller renders the
    report again.)"""
    from concurrent.futures import ThreadPoolExecutor

    run = Path(run_dir).resolve()
    acli = shutil.which("acli")
    if not acli:
        return "not checked against Jira: acli is not installed", False
    cfg, d = core.config(), results.load_run(run)
    tickets = [t["key"].strip().upper() for t in results.plan_tickets(d["plan"])]
    project = next((k.rsplit("-", 1)[0] for k in tickets), "") or str(cfg.get("jiraProject") or "")
    if not re.fullmatch(r"[A-Z][A-Z0-9_]*", project.upper()):
        return "not checked against Jira: no project key (the plan's ticket, or jiraProject in the config)", False
    drafts = {}
    for b in results.run_bugs(d["runs"]):
        bid = str(b.get("id") or "")
        draft = run / "bugs" / f"{bid}.md"
        if (
            results.first_word(b.get("classification")) == "confirmed"
            and re.fullmatch(r"BUG-\d+", bid)
            and draft.is_file()
        ):
            head = next((x for x in results.read_text(draft).splitlines() if x.startswith("# ")), b.get("title") or "")
            if terms := dup_terms(head):
                drafts[bid] = terms
    if not drafts:
        return "no CONFIRMED draft to check against Jira", False
    own = "".join(f" AND key != {k}" for k in tickets if re.fullmatch(r"[A-Z][A-Z0-9_]*-\d+", k))

    def search(terms):
        jql = f'project = {project.upper()} AND type = Bug AND statusCategory != Done AND text ~ "{terms}"{own}'
        return jira.acli_json(acli, ["jira", "workitem", "search", "--jql", jql, "--limit", "10", "--json"], timeout=60)

    with ThreadPoolExecutor(max_workers=min(6, len(drafts))) as pool:
        answers = dict(zip(drafts, pool.map(search, drafts.values())))
    failed = {bid: err for bid, (_, err) in answers.items() if err}
    saved = save_dups(run, {bid: data for bid, (data, err) in answers.items() if not err})
    lines = []
    for bid in drafts:
        if bid in failed:
            lines.append(f"{bid}: not checked against Jira ({failed[bid]})")
            continue
        lines.append(
            f"{bid}: {len(saved[bid])} possible duplicate(s) saved; qa-mem report --handoff shows them above its filing "
            "command"
        )
        lines += [f"  possible duplicate: {x['key']} {x['summary']} (check it before filing)" for x in saved[bid]]
    return "\n".join(lines), True


def inbox_sync(con, project):
    """`qa-mem inbox-sync <project>`: qa-inbox in one call: the inbox search (`inboxJql`, else DEFAULT_INBOX_JQL)
    into INBOX.md (inbox), and beside it the filed bugs' Jira states into memory (memory.bug_sync), with read-only
    acli searches run at once. BadInput without acli, or when acli says it is signed out."""
    from concurrent.futures import ThreadPoolExecutor

    from . import memory

    acli = shutil.which("acli")
    if not acli:
        raise core.BadInput("inbox-sync: qa-inbox needs acli (install it, then `acli jira auth login`)")
    cfg = core.config()
    jql = str(cfg.get("inboxJql") or "").strip() or DEFAULT_INBOX_JQL
    sync_jql = memory.bug_sync_jql(con)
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
        raise core.BadInput(f"inbox-sync: the inbox search failed ({err}){hint}")
    out = inbox(con, project, inbox_items(data), cfg.get("jiraKeyPrefix")).rstrip("\n")
    if synced is None:
        tail = "bug-sync: no FILED bugs with a Jira key to sync"
    elif synced[1]:
        tail = f"bug-sync: the Jira search failed ({synced[1]}); nothing changed"
    else:
        tail = "bug-sync: " + memory.bug_sync(con, synced[0])
    return f"{out}\n\n{tail}\nqa-mem inbox: wrote {inbox_path(Path(project).resolve())}"
