"""The page card (`qa-mem card`): what memory knows about one page, with the hints and bug lines it shows. The
page-knowledge helpers the other readers share live here too."""

from __future__ import annotations

import re

from . import brief_format, bug_draft, bug_memory, codemap, core, coverage, locators, scrub, trace_memory


@core.record
class CardOpts:
    """What a brief asks of a page card that `qa-mem card` doesn't: its run's tickets, the answers it prints itself,
    and its FROM CODE caps."""

    tickets: list[object] | None = None  # the run's: other tickets' plan answers are left out; None: every answer
    exclude_decisions: tuple[str, ...] = ()  # core.norm of the answered questions the brief prints: not in DECISIONS
    caps: codemap.Caps | None = None  # FROM CODE's caps; None: a plain card's (15 locators, 6 rules, 4 endpoints)
    # the sections that keep an open-ended run going (COVERED, UNTRIED, TRY FIRST, NOT APPLICABLE, UNTESTED TARGETS,
    # UNVISITED STATES, UNEXERCISED ENDPOINTS; a first visit's untried heuristics); False: a brief that stops after its
    # cases (run_folder.MODES), which they kept going for an hour and swelled by about 1.2 KB (the memory audit)
    open_ended: bool = True


FOCUS_WORDS = 16  # a focus's words a card ranks by (the first FOCUS_FTS_WORDS of them also search facts and traces)
FOCUS_FTS_WORDS = 10


def endpoint(raw):
    """'POST api/zones' (method and the call shape the code map uses) from 'POST /api/zones/42', or None."""
    method, path = codemap.api_ref(raw) if raw else ("", "")
    return f"{method} {path}".strip() if path else None


def endpoint_ref(stored):
    m, _, path = str(stored or "").partition(" ")
    return (m, path) if path and re.fullmatch(codemap.HTTP_METHODS, m) else ("", str(stored or ""))


def scope_label(scope):
    """'[tenant: X] ', put in front of the text of a fact or a decision that holds for tenant X only (ADR 0016); '' for
    every tenant's."""
    return f"[tenant: {scope}] " if scope else ""


def tenant_filter(con, col="scope"):
    """(SQL, args) that keeps the rows for every tenant and the last tenant's, and leaves out other tenants' in the
    query, so a card's caps count only the rows it shows (ADR 0016); ('', ()) when no run has read a tenant."""
    tenant = core.last_tenant(con)
    return (f" AND ({col} IS NULL OR {col}=?)", (tenant,)) if tenant else ("", ())


def _tenant_line(con, group):
    """LAST TENANT: the tenant the card is for, and how many of the facts and questions of the page's routes (`group`:
    the ones the card filters) it leaves out (another tenant's), which `search` and `questions all` list with their
    ids; [] when no run has read a tenant."""
    tenant = core.last_tenant(con)
    if not tenant:
        return []
    hidden = sum(
        con.execute(
            f"SELECT count(*) FROM {table} WHERE page IN ({_in(group)}, '*') AND scope IS NOT NULL AND scope != ?",
            (*group, tenant),
        ).fetchone()[0]
        for table in ("facts", "questions")
    )
    return [
        f"LAST TENANT: {tenant} (the last run's): {hidden} line{'' if hidden == 1 else 's'} for other tenants left "
        "out (qa-mem search and qa-mem questions all list them with their ids)"
    ]


# a run that tested its page: a crawl (mode map, as an older version's locators run) only looked at it, and is no visit
# one of these added to a fact reverses or narrows it ("t": can't, isn't, as core.norm splits them)
NOT_A_RESTATEMENT = frozenset("not no never only without except unless non t".split())


def _in(group):
    """The placeholders of an SQL `IN (...)` over a page group's routes."""
    return ",".join("?" * len(group))


def _card_facts(con, group, focus_words, ids, deployed):
    """FACTS of the page's routes (`group`: codemap.page_group): the charter's first, then rules before plain notes; a
    restatement collapses to the freshest. `deployed`: the build deployed now when the page was last seen on another
    (None: on that one), which marks stale every fact not pinned and not seen on it (found by the code audit: a fact
    a spot-check had just seen on the deployed build was marked too)."""
    out = []
    facts, seen = [], []
    where, args = tenant_filter(con, "f.scope")
    # the charter's facts first (stemmed match on any of its words), then rules, flows, validations, API facts and
    # ticket-stated ones before plain notes: 15 recent notes must not push the page's rules off the card
    on_focus = (
        con.execute(
            "SELECT f.id,f.kind,f.text,f.stale,f.source,f.scope,f.build,f.ts FROM facts_fts JOIN facts f ON f.id=facts_fts.rowid "
            f"WHERE facts_fts MATCH ? AND f.page IN ({_in(group)}){where} ORDER BY rank LIMIT 15",
            (fts_query([[w] for w in focus_words], []), *group, *args),
        ).fetchall()
        if focus_words
        else []
    )
    pinned = con.execute(
        f"SELECT id,kind,text,stale,source,scope,build,ts FROM facts f WHERE pinned=1 AND page IN ({_in(group)}, '*')"
        f"{where} ORDER BY ts DESC LIMIT 10",
        (*group, *args),
    ).fetchall()  # the user's own (qa-mem remember), app-wide ones included
    rest = con.execute(  # the page's own and the app-wide build-scoped ones (`*` is every page)
        f"SELECT id,kind,text,stale,source,scope,build,ts FROM facts f WHERE page IN ({_in(group)}, '*'){where} ORDER BY stale, "
        "CASE WHEN kind IN ('rule','validation','flow','api','precondition') OR lower(coalesce(source,'')) NOT IN "
        "('','observed') THEN 0 ELSE 1 END, ts DESC LIMIT 60",
        (*group, *args),
    ).fetchall()
    pinned_ids = {x["id"] for x in pinned}
    is_stale = lambda f: f["id"] not in pinned_ids and bool(f["stale"] or (deployed and f["build"] != deployed))
    # which of two restatements stays: a pinned one, then a fresh one, then the newer (found by the memory audit: the
    # focus's rank order kept a stale wording over the fresh one a later run confirmed)
    fresher = lambda f: (f["id"] in pinned_ids, not is_stale(f), f["ts"] or "")
    for f in list({x["id"]: x for x in pinned + on_focus + rest}.values()):
        words = set(core.norm(f["text"]).split())
        # Runs restate facts with a word more or less; show only the freshest of those. A swapped word is another
        # statement ('Name field …' and 'Email field …'), and so is an added number, 'not' or 'only'.
        same = next(
            (
                n
                for n, (k, w) in enumerate(seen)
                if k == (f["kind"], f["scope"])  # one text for two tenants is two statements
                and (words <= w or w <= words)
                and len(words & w) >= 0.8 * max(len(words | w), 1)
                and not any(x in NOT_A_RESTATEMENT or any(c.isdigit() for c in x) for x in words ^ w)
            ),
            None,
        )
        if same is not None:
            if fresher(f) > fresher(facts[same]):
                seen[same], facts[same] = ((f["kind"], f["scope"]), words), f
            continue
        seen.append(((f["kind"], f["scope"]), words))
        facts.append(f)
        if len(facts) == 15:
            break
    if facts:
        out.append("FACTS (* = stale, re-verify; 'from X' = stated in X, not yet observed):")
        out += [
            f"- [{f['kind']}]"
            + (" [pinned]" if f["id"] in pinned_ids else "")
            + f" {scope_label(f['scope'])}{f['text']}"
            + (f" (from {f['source']})" if f["source"] and f["source"].lower() not in ("observed", "user") else "")
            + (f" #{f['id']}" if ids else "")
            + (" *" if is_stale(f) else "")
            for f in facts
        ]
    return out


def _card_questions(con, group, ids, tickets, exclude=()):
    """DECISIONS and OPEN QUESTIONS. `tickets` are a run's: an answer given in another ticket's plan (page '*') is left
    out (found live: approvals of earlier tickets showed on every page in every later run); None shows every answer.
    `exclude`: core.norm of the answers a brief prints itself (found by the memory audit: each was printed twice)."""
    out = []
    mine = None if tickets is None else {str(t).strip().upper() for t in tickets}
    where, args = tenant_filter(con)
    decided = [
        x
        for x in con.execute(
            "SELECT id, page, text, answer, ticket, scope FROM questions WHERE status='resolved' AND page IN "
            f"({_in(group)}, '*'){where} ORDER BY page='*', last_seen DESC",
            (*group, *args),
        )
        if (mine is None or x["page"] != "*" or not x["ticket"] or x["ticket"].strip().upper() in mine)
        and core.norm(x["text"]) not in exclude
    ][:5]
    if decided:
        # an answer that allowed an action reads as a standing order beside the rules: say that it is none
        out += [
            "DECISIONS (answered questions: oracles for what the app should do; don't ask them again. An approval "
            "among them was for its own ticket's run: it permits nothing now):"
        ] + [
            f"- {scope_label(x['scope'])}{x['text']} → {x['answer'] or '(answered)'}"
            + (f" ({x['ticket']})" if x["ticket"] else "")
            + (f" #{x['id']}" if ids else "")
            for x in decided
        ]
    asked = con.execute(
        f"SELECT id, text, scope FROM questions WHERE status='open' AND page IN ({_in(group)}){where} "
        "ORDER BY last_seen DESC LIMIT 3",
        (*group, *args),
    ).fetchall()
    if asked:
        out += ["OPEN QUESTIONS (asked before, no answer yet):"] + [
            f"- #{x['id']} {scope_label(x['scope'])}{x['text']}" for x in asked
        ]
    return out


def _card_screen(con, loc: locators.CardLocators, ids):
    """SAME SCREEN: the fresh locators and the facts runs saved under the route pattern this page is a tab of
    (codemap.screen_of), apart from the page's own: what another tab showed is not fresh here. Found live: one screen
    kept 48 confirmed locators and 7 facts under its pattern, and a tab's card listed those locators as unconfirmed
    code, without their frame. A pattern page last seen on another build than the one deployed now gives no locator
    (locators.card_locators), and its facts carry the stale mark."""
    pattern, current = loc.screen, loc.screen_current
    if not pattern:
        return []
    where, args = tenant_filter(con)
    facts = con.execute(  # a stale one stays, marked, as on the pattern's own card
        f"SELECT id,kind,text,stale,scope FROM facts WHERE page=?{where} ORDER BY stale, CASE WHEN kind IN "
        "('rule','validation','flow','api','precondition') THEN 0 ELSE 1 END, ts DESC LIMIT 8",
        (pattern, *args),
    ).fetchall()
    if not loc.screen_line and not facts:
        return []
    return (
        [
            f"SAME SCREEN, saved under {pattern} (this page is one of its tabs; another tab may have shown these: "
            "confirm it here before you rely on it):"
        ]
        + ([loc.screen_line] if loc.screen_line else [])
        + [
            f"- [{f['kind']}] {scope_label(f['scope'])}{f['text']}"
            + (f" #{f['id']}" if ids else "")
            + ("" if current and not f["stale"] else " *")
            for f in facts
        ]
    )


# this app's history must hold this many bugs, or failed checks, before it reorders UNTRIED: fewer is noise
YIELD_MIN_BUGS, YIELD_MIN_FAILS = 3, 5
TRY_FIRST_N = 5
KEYBOARD_BY = 3  # keyboard-a11y stays within the first 3 untried: a low bug count (few look) must not bury it


def heuristic_yield(con):
    """A copy of _heuristic_yield, kept on the connection until the DB changes."""
    return dict(core.cached(con, "heuristic_yield", lambda: _heuristic_yield(con)))


def _heuristic_yield(con):
    """{heuristic: (bugs, failed checks)} of this app (one memory DB = one app), most productive first: most bugs (not
    INVALID), then most failed checks, then fewest tries (a blocked check is no try), then the default order. Only the
    ones that found something, and nothing until the app's history holds YIELD_MIN_BUGS bugs or YIELD_MIN_FAILS failed
    checks. happy-path (the baseline) and console-errors / network-failures (`finish` records them) are never ranked."""
    rows = con.execute(
        "SELECT h, sum(bugs), sum(fails), sum(tries) FROM ("
        " SELECT heuristic h, count(*) bugs, 0 fails, 0 tries FROM bugs"
        "  WHERE heuristic IS NOT NULL AND status IS NOT 'INVALID' GROUP BY heuristic"
        " UNION ALL"
        " SELECT heuristic, 0, sum(result='fail'), count(*) FROM coverage WHERE result IS NOT 'blocked' GROUP BY heuristic)"
        " WHERE h NOT IN ('happy-path','console-errors','network-failures') GROUP BY h"
    ).fetchall()
    rows = [(h, b, f, t) for h, b, f, t in rows if h in core.HEURISTICS and (b or f)]  # (no other:… label)
    if sum(r[1] for r in rows) < YIELD_MIN_BUGS and sum(r[2] for r in rows) < YIELD_MIN_FAILS:
        return {}
    rows.sort(key=lambda r: (-r[1], -r[2], r[3], core.HEURISTICS.index(r[0])))
    return {h: (b, f) for h, b, f, _ in rows}


def untried_order(untried, ranked):
    """The untried heuristics in the order to try them: happy-path first, then the app's productive ones (ranked:
    heuristic_yield), then the rest in the default order; keyboard-a11y moved up to third at the latest."""
    rest = [h for h in untried if h != "happy-path"]
    out = [h for h in ("happy-path",) if h in untried]
    out += [h for h in ranked if h in rest] + [h for h in rest if h not in ranked]
    if "keyboard-a11y" in out[KEYBOARD_BY:]:
        out.remove("keyboard-a11y")
        out.insert(KEYBOARD_BY - 1, "keyboard-a11y")
    return out


def try_first(untried, ranked):
    """'TRY FIRST (most bugs in this app): …': the top TRY_FIRST_N of the untried ones the app's history ranks, or ''."""
    top = [h for h in ranked if h in untried][:TRY_FIRST_N]
    if not top:
        return ""

    def count(h):
        bugs, fails = ranked[h]
        n, what = (bugs, "bug") if bugs else (fails, "failed check")
        return f"{h} {n} {what}{'' if n == 1 else 's'}"

    return "TRY FIRST (most bugs in this app): " + ", ".join(count(h) for h in top)


def not_applicable(skip):
    """'NOT APPLICABLE (skip it; nothing to record): duplicate (why)' for the heuristics a brief rules out, or ''."""
    if not skip:
        return ""
    return "NOT APPLICABLE (skip it; nothing to record): " + "; ".join(f"{h} ({why})" for h, why in skip.items())


def _current_build(con, pg):
    """The build a page's coverage counts on: the one deployed now, else the page's own."""
    return core.meta(con, "build") or pg["build"]


def _card_code(con, pg, src: coverage.Sources, listed, focus_words, opts: CardOpts, skip=None):
    """FROM CODE (ranked by `focus_words`, capped by `opts.caps`), CHANGED SINCE LAST VISIT, then for an open-ended
    card (`opts.open_ended`) COVERED, COVERED EARLIER (the checks carried over since `src.since`: carried_since),
    UNTRIED (less the heuristics `skip` rules out: NOT APPLICABLE) and UNTESTED TARGETS."""
    r, b, out, since = pg["route"], _current_build(con, pg), [], src.since
    group = sorted(codemap.page_group(con, r))
    carried = src.carried if src.carried is not None else ({r: since} if since else {})
    # a shell route and its module page are one page: the checks on either count (gaps reads them so)
    pcs = coverage.page_coverage(con, b, carried, group).values()
    cov: dict[str, list[str]] = {}
    earlier: dict[str, list[str]] = {}
    for pc in pcs:
        for into, part in ((cov, pc.on_build), (earlier, pc.earlier)):
            for h, t in part.items():
                into.setdefault(h, []).extend(t)
    tried, targets = set().union(*(pc.tried for pc in pcs)), set().union(*(pc.targets for pc in pcs))
    builds = list(dict.fromkeys(x for pc in pcs for x in pc.builds))
    untested = coverage.untested_rules(con, r, targets)
    changed, in_changed = _changed_here(con, r, pg, src)
    out += codemap.codemap_block(
        con,
        r,
        listed,
        first=set(untested) | {x.removeprefix("[server] ") for x in untested} | in_changed,
        focus_words=focus_words,
        caps=opts.caps or codemap.Caps(),
        key=locators.bare_locator,
    )
    if changed:
        out.append(
            f"CHANGED SINCE LAST VISIT (git; source HEAD may be ahead of the deployed build: attack these first): "
            f"{', '.join(changed[:5])}"
            + (f" (+{len(changed) - 5})" if len(changed) > 5 else "")
            + (f"; defined there: {'; '.join(sorted(in_changed)[:6])}" if in_changed else "")
        )
    if not opts.open_ended:
        return out
    if cov:  # at most 4 targets per heuristic keeps the card short
        out.append(
            f"COVERED on build {b} (only-blocked ones are retried, listed in UNTRIED): "
            + " | ".join(
                f"{h}({', '.join(t[:4])}{f', +{len(t) - 4} more' if len(t) > 4 else ''})" for h, t in cov.items()
            )
        )
    if earlier:  # only with `since`
        out.append(
            f"COVERED EARLIER (builds {', '.join(builds)}; no mapped source changed since {str(since)[:10]}; each expires "
            f"{coverage.CARRY_DAYS} days after its test): "
            + " | ".join(
                f"{h}({', '.join(t[:4])}{f', +{len(t) - 4} more' if len(t) > 4 else ''})" for h, t in earlier.items()
            )
        )
    ranked = heuristic_yield(con)
    untried = untried_order([h for h in core.HEURISTICS if h not in tried and h not in (skip or {})], ranked)
    out.append("UNTRIED: " + (", ".join(untried) or "none"))
    out.append(try_first(untried, ranked))
    out.append(not_applicable({h: why for h, why in (skip or {}).items() if h not in tried}))
    if focus_words:  # the charter's fields first ('date filters' puts 'Date' and 'Filter' ahead)
        stems = {w.rstrip("s") for w in focus_words}
        untested.sort(key=lambda label: not ({w.rstrip("s") for w in core.norm(label).split()} & stems))
    if untested:  # labels stay whole (the explorer copies them as coverage targets), so the line stops at ~400 chars
        shown_n = next((n for n in range(len(untested), 0, -1) if len("; ".join(untested[:n])) <= 400), 1)
        more = f"; +{len(untested) - shown_n} more (qa-mem code '{r}')" if len(untested) > shown_n else ""
        on = f"build {b}" if b and b != core.UNKNOWN else "this build"
        out.append(
            f"{brief_format.UNTESTED_TARGETS} (code rules no adversarial check covered on {on}; write the label as the "
            "coverage target): " + "; ".join(untested[:shown_n]) + more
        )
    return out


def _card_bugs(con, r, b, src: coverage.Sources | None = None):
    """The page's bugs, bugs on pages sharing an endpoint, and recurring signals (its module page's too)."""
    group = sorted(codemap.page_group(con, r))
    out = []
    out.append(bug_lines(con, r, b, src))
    shared = _shared_bugs(con, r)
    if shared:
        out += [
            "BUGS ON PAGES SHARING AN ENDPOINT (re-check here; seen here = put its hash in run.json, no new draft):"
        ] + [bug_line(x, True, 60) + (f" | endpoint {x['endpoint']}" if x["endpoint"] else "") for x in shared]
    noisy = con.execute(
        f"SELECT sig_key, seen_runs, first_build FROM signals WHERE page IN ({_in(group)}) AND status='ACTIVE' AND "
        "seen_runs >= 2 ORDER BY seen_runs DESC, last_seen DESC LIMIT 3",
        group,
    ).fetchall()
    if noisy:
        out += [
            "RECURRING UNEXPLAINED SIGNALS (no bug explains them; investigate or draft; the user can ignore noise):"
        ] + [f"- {x['sig_key']} (seen in {x['seen_runs']} runs since build {x['first_build']})" for x in noisy]
    return out


def _card_unvisited(con, r, b):
    """UNVISITED STATES (its module page's too) and UNEXERCISED ENDPOINTS."""
    out = []
    due = list(
        dict.fromkeys(
            x["state_key"] + (f" ({core.short(x['trigger'], 80)})" if x["trigger"] else "")
            for p in sorted(codemap.page_group(con, r))
            for x in coverage.due_states(con, p, b)
        )
    )
    if due:
        out.append(
            f"{brief_format.UNVISITED_STATES} (on this page, not opened on "
            f"{'build ' + b if b and b != core.UNKNOWN else 'this build'}: "
            "open each, check it, report it as visited): "
            + "; ".join(due[:8])
            + (f" (+{len(due) - 8})" if len(due) > 8 else "")
        )
    apis = coverage.unexercised_apis(con, r, b)  # none without a request log on this build (gaps counts them so)
    if apis:
        out.append(
            f"{brief_format.UNEXERCISED_ENDPOINTS} (mapped in the code, not yet observed on build {b}: exercise them or say why not in "
            "not_tested; a hint, never an oracle): "
            + "; ".join(apis[:4])
            + (f" (+{len(apis) - 4} more)" if len(apis) > 4 else "")
        )
    return out


def _card_routes(con, r):
    """LEADS TO and ENTRY: the transitions out of the page (its module page's too) and into it."""
    out, group = [], sorted(codemap.page_group(con, r))
    leads = con.execute(
        f"SELECT to_route, trigger FROM transitions WHERE from_route IN ({_in(group)}) ORDER BY ts DESC LIMIT 5", group
    ).fetchall()
    if leads:
        out.append(
            "LEADS TO: " + "; ".join(f"{x['to_route']}" + (f" ({x['trigger']})" if x["trigger"] else "") for x in leads)
        )
    entry = con.execute(
        f"SELECT from_route, trigger, sample_path FROM transitions WHERE to_route IN ({_in(group)}) "
        "ORDER BY ts DESC LIMIT 1",
        group,
    ).fetchone()
    if entry:
        out.append(
            f"ENTRY: from {entry['from_route']} ("
            + "; ".join(
                x for x in (entry["trigger"], f"e.g. {entry['sample_path']}" if entry["sample_path"] else "") if x
            )
            + ")"
        )
    return out


def card(con, q, focus=None, ids=False, skip=None, opts: CardOpts | None = None):
    """`qa-mem card <route|name>`: what memory knows about one page. `focus` (a charter, a ticket run's cases) puts its
    facts, untested fields and the code-map rows it names first (its first FOCUS_WORDS words but filler); `skip`
    ({heuristic: why}, a brief's) takes heuristics that can't apply out of UNTRIED, with nothing to record. `opts`: a
    brief's CardOpts."""
    opts = opts or CardOpts()
    pg = codemap.find_page(con, q)
    if (
        not pg
        and (q.strip().startswith(("/", "#/", "#!/")) or "://" in q)
        and codemap.screen_of(con, core.norm_route(q))
    ):
        # a tab of a mapped screen that no run opened yet: a page known from code, like its route pattern (found
        # live: NO CARD, while the pattern held the screen's code rows, locators and facts)
        pg = {"route": core.norm_route(q), "name": None, "build": None, "last_verified": None}
    focus_words = [
        w
        for w in dict.fromkeys(w.lower() for w in re.findall(r"\w+", str(focus or "")))
        if (len(w) >= 3 or w.isdigit()) and w not in codemap.FOCUS_STOP
    ][:FOCUS_WORDS]
    fts_words = focus_words[:FOCUS_FTS_WORDS]
    if not pg:
        tip = (
            ""
            if con.execute("SELECT 1 FROM codemap LIMIT 1").fetchone()
            else "tip: /qa-sdet:qa-init maps routes and locators from your source, so pages resolve by name\n"
        )
        trace_lines = (
            trace_memory.card_trace_block(con, core.norm_route(q), focus_words=fts_words, ids=ids)
            if (q.strip().startswith(("/", "#/", "#!/")) or "://" in q)
            else []
        )
        head, steer = f"NO CARD for '{q}': first visit", []
        if opts.open_ended:
            ranked = heuristic_yield(con)
            untried = untried_order([h for h in core.HEURISTICS if h not in (skip or {})], ranked)
            head += f". Untried heuristics: {', '.join(untried)}"
            steer = [try_first(untried, ranked), not_applicable(skip)]
        return (
            f"{head}\n"
            + "".join(f"{x}\n" for x in [*steer, *locators.frame_line(con, ""), *trace_lines] if x)
            + tip
            + bug_lines(con, None)
        ).rstrip("\n")  # its lines, as a known page's card: a brief puts it between its own
    r = pg["route"]
    b = _current_build(con, pg)  # coverage only counts on the build deployed now (or carried over to it)
    group = sorted(codemap.page_group(con, r))  # a shell route and its module page are one page, as gaps reads them
    group_pages = con.execute(
        f"SELECT route, build, last_verified FROM pages WHERE route IN ({','.join('?' * len(group))})", group
    ).fetchall() or [pg]
    src = coverage.Sources(coverage.git_floor(con, coverage.last_visits(con, group_pages), b, group), {})
    carried = coverage.carried_since(con, b, group, src)
    src.carried = carried
    since = src.since = min(carried.values(), default=None)
    unknown_page = pg["build"] == core.UNKNOWN  # no run read its build (a map page without the footer, a planned page)
    code_only = pg["build"] is None  # known from the code map only: nothing observed yet, nothing to re-verify
    current = pg["build"] == b or unknown_page or code_only
    out = [
        f'PAGE {r} "{pg["name"] or ""}" build={pg["build"]} verified={pg["last_verified"] or "never"}'
        + ("" if core.norm_route(q) == r else f"  (matched from '{q}')")
    ]
    if code_only:
        out.append("NOTE: known from source code (or a link) only; no run has visited it yet.")
    elif not current and since:
        out.append(
            f"NOTE: current build is {b}; facts and locators below are from build {pg['build']}: re-verify them"
            # found by audit: a scoped card prints no COVERED EARLIER for the note to explain
            + (" (COVERED EARLIER is checks no mapped source change has touched since)." if opts.open_ended else ".")
        )
    elif not current:
        out.append(f"NOTE: current build is {b}; everything below is from build {pg['build']}: re-verify.")
    elif unknown_page and b != core.UNKNOWN:
        # a plan lists a page with no build too: "never readable" was wrong for a page no run had opened
        out.append(f"NOTE: no run verified this page on a build it could read; its knowledge may predate build {b}.")
    module = codemap.module_bindings(con).get(r)
    if module:  # an app-shell route: its module page's rows (code, rules, endpoints, changes) are read as this page's
        out.append(f"MODULE: {module[0] or '?'} at {module[1]} (its code-map rows below are this page's)")
    out += _tenant_line(con, group)
    # a fact is from the deployed build by its own row: a spot-check leaves the page's build as it was (ADR 0021)
    fact_lines = _card_facts(con, group, fts_words, ids, None if current else b)
    route_lines = _card_routes(con, r)
    out += fact_lines
    out += _card_questions(con, group, ids, opts.tickets, opts.exclude_decisions)
    loc = locators.card_locators(con, r, b, current)
    out += loc.lines
    out += _card_screen(con, loc, ids)
    out += _card_code(con, pg, src, loc.listed, focus_words, opts, skip)
    out += trace_memory.card_trace_block(
        con, r, focus_words=fts_words, existing_texts=[*fact_lines, *route_lines], ids=ids
    )
    out += _card_bugs(con, r, b, src)
    out += _card_unvisited(con, r, b) if opts.open_ended else []
    out += route_lines
    recurring = bug_patterns(con)[:3]
    if recurring:
        out += ["RECURRING APP PATTERNS (this app broke this way on 2+ pages: try it here too):"] + [
            pattern_line(g) for g in recurring
        ]
    return "\n".join(x for x in out if x)


def _changed_here(con, route, pg, src: coverage.Sources | None = None):
    """(files changed since the last visit, labels of the code-map rules and endpoints defined in them)."""
    ts = coverage.last_visits(con, [pg]).get(route)
    # the rows gaps reads (source_changes): a tab route's are its screen's, a shell route's its module page's too
    rows = codemap.codemap_rows(con, route) if ts else []
    if not any(x["src"] for x in rows):
        return [], set()
    files = coverage.source_changes(con, {route: ts}, src)[0].get(route, [])
    labels = {x["label"] for x in rows if x["src"] in files and x["kind"] in ("rule", "api")}
    return files, labels


def _shared_bugs(con, route, limit=3):
    """Bugs on other pages that this page may show too: bugs recorded with an endpoint this page calls (any number of
    callers: only bugs of that endpoint match), and for bugs without one the pages sharing a call (sharing_pages). An
    endpoint every call of a GraphQL or RPC API goes through (`POST graphql`, no operation) links no more pages than
    sharing_pages does (found by the memory audit: one bug on it showed on every page of the app)."""
    code = codemap.code_group(con, route) if route != "*" else set()
    calls = codemap.call_matcher(con, code) if code else None
    found = {}
    cols = f"{bug_memory.BUG_COLS},endpoint,last_seen"
    if calls:
        group = sorted(codemap.page_group(con, route))  # a module page's bugs are its shell route's own (bug_lines)
        for x in con.execute(
            f"SELECT {cols} FROM bugs WHERE endpoint IS NOT NULL AND page NOT IN ({','.join('?' * len(group))}) "
            "AND status IN (?,?,?,'FIXED')",
            (*group, *core.VISIBLE),
        ):
            if calls(endpoint_ref(x["endpoint"])):
                found[x["hash"]] = x
    sharing = codemap.sharing_pages(con, route)
    if sharing:
        for x in con.execute(
            f"SELECT {cols} FROM bugs WHERE endpoint IS NULL AND status IN (?,?,?,'FIXED') AND page IN "
            f"({','.join('?' * len(sharing))})",
            [*core.VISIBLE, *sharing],
        ):
            found[x["hash"]] = x
    return sorted(found.values(), key=lambda x: x["last_seen"] or "", reverse=True)[:limit]


def bug_patterns(con, min_pages=2):
    """A copy of _bug_patterns, kept on the connection until the DB changes (each group's dict is shared: read only)."""
    return list(core.cached(con, ("bug_patterns", min_pages), lambda: _bug_patterns(con, min_pages)))


def _bug_patterns(con, min_pages):
    """Bugs of one kind (their pattern tag, else the heuristic that found them) on min_pages+ pages, most pages first.
    INVALID bugs are never a pattern; a page counts when the bug was found or sighted there."""
    seen = {}
    for h, page in con.execute("SELECT hash, page FROM sightings WHERE page IS NOT NULL"):
        seen.setdefault(h, set()).add(page)
    groups = {}
    for x in con.execute(
        "SELECT hash, page, title, status, heuristic, pattern FROM bugs WHERE status != 'INVALID' "
        "AND (pattern IS NOT NULL OR heuristic IS NOT NULL) ORDER BY last_seen DESC"
    ):
        g = groups.setdefault(
            x["pattern"] or x["heuristic"],
            {"pattern": x["pattern"], "heuristics": [], "bugs": [], "pages": set(), "regressed": 0},
        )
        g["bugs"].append(x)
        g["pages"] |= {x["page"]} | seen.get(x["hash"], set())
        g["regressed"] += x["status"] == "REGRESSED"
        if x["heuristic"]:
            g["heuristics"].append(x["heuristic"])
    out = []
    for key, g in groups.items():
        if len(g["pages"]) >= min_pages:
            heur = max(set(g["heuristics"]), key=g["heuristics"].count) if g["heuristics"] else None
            out.append(
                {
                    "pattern": key,
                    "heuristic": heur if g["pattern"] else None,
                    "bugs": len(g["bugs"]),
                    "pages": len(g["pages"]),
                    "regressed": g["regressed"],
                    "examples": [f"{x['hash']} {x['title']}" for x in g["bugs"][:2]],
                }
            )
    return sorted(out, key=lambda g: (-g["pages"], -g["bugs"], g["pattern"]))


def pattern_line(g):
    return (
        f"- {g['pattern']}"
        + (f" ({g['heuristic']})" if g["heuristic"] else "")
        + f": {g['bugs']} bugs on {g['pages']} pages"
        + (f" ({g['regressed']} regressed)" if g["regressed"] else "")
        + f", e.g. {core.short(g['examples'][0], 80)}"
    )


STEPS_CAP = 350  # characters of a fixed bug's draft steps on its PREVIOUSLY FIXED line
DRAFT_PATH_CAP = 300


def draft_steps(path):
    """' | draft <path> | steps: <its steps as it words them, on one line, scrubbed, at most STEPS_CAP characters>', for a
    PREVIOUSLY FIXED line: the explorer re-checks the bug by them without a `bugs FIXED` call and a Read. '' without a
    draft; the path alone when the file can't be read or has no steps."""
    if not path:
        return ""
    if len(path) > DRAFT_PATH_CAP:  # a cut path opens nothing
        return " | draft: qa-mem bugs FIXED names it"
    steps = bug_draft.read(path).steps_said
    return f" | draft {path}" + (f" | steps: {core.short(scrub.redact(steps), STEPS_CAP)}" if steps else "")


def bug_line(x, with_page, n=100):
    jk = f" {x['jira_key']}" if x["jira_key"] else ""
    return (
        f"- {x['hash']} {x['status']}{jk} [{x['severity'] or '?'}] "
        + (f"{core.short(x['page'], n)} " if with_page else "")
        + f"{core.short(x['title'], n)} | symptom: {core.short(x['symptom'] or x['title'], n + 20)} (seen {x['seen_count']})"
    )


def bug_lines(con, route, build=None, src: coverage.Sources | None = None):
    """The bug blocks of a card (route) or of a first visit (route None). A FIXED bug some run re-checked on `build`
    (coverage `regression` with its hash as the target) says so: the explorer re-checks the others."""
    # a shell route's bugs are its module page's too (one page); none for a first visit, which lists the app's
    group = sorted(codemap.page_group(con, route)) if route is not None else []
    on_page = f"page IN ({','.join('?' * len(group))})"
    q = f"SELECT {bug_memory.BUG_COLS} FROM bugs WHERE status IN (?,?,?)"
    args = list(core.VISIBLE)
    if route is not None:  # also a bug from another page that a run saw here (a shared endpoint)
        q += f" AND ({on_page} OR hash IN (SELECT hash FROM sightings WHERE {on_page}))"
        args += [*group, *group]
    rows = con.execute(q + " ORDER BY last_seen DESC LIMIT 10", args).fetchall()
    fixed = con.execute(
        f"SELECT {bug_memory.BUG_COLS} FROM bugs WHERE status='FIXED'"
        + (f" AND {on_page} ORDER BY last_seen DESC" if route is not None else " ORDER BY last_seen DESC LIMIT 5"),
        group,
    ).fetchall()
    line = lambda x: bug_line(x, route is None)  # app-wide list: say which page
    out = []
    if rows:
        out += ["KNOWN BUGS (don't re-draft; to report a sighting put its hash in run.json):"] + [line(x) for x in rows]
    recheck_rows = coverage.rechecks(con, group)
    done = coverage.rechecked_in([x for p in group for x in recheck_rows.get(p, ())], build)
    settled = coverage.settled(con, src, group) if fixed else {}
    settle = {h: b for p in group for h, b in settled.get(p, {}).items()}
    # the ones still to re-check first: a bug fixed today keeps its old last_seen, and gaps counts it
    fixed = sorted(fixed, key=lambda x: x["hash"] in done or x["hash"] in settle)
    more, fixed = len(fixed) - 5, fixed[:5]
    if fixed:
        on = f" on build {build}" if build and build != core.UNKNOWN else ""
        status = lambda h: (
            f" | re-checked{on}" if h in done else f" | settled: re-checked on build {settle[h]}" if h in settle else ""
        )
        out += ["PREVIOUSLY FIXED (seen again = regression: put its hash in run.json):"] + [
            line(x) + draft_steps(x["draft_path"]) + status(x["hash"]) for x in fixed
        ]
        if more > 0:
            out.append(f"(+{more} more FIXED: qa-mem bugs FIXED)")
    invalid = con.execute(
        f"SELECT {bug_memory.BUG_COLS} FROM bugs WHERE status='INVALID'"
        + (f" AND {on_page}" if route is not None else "")
        + " ORDER BY last_seen DESC LIMIT 5",
        group,
    ).fetchall()
    if invalid:
        out += ["NOT BUGS (the user marked these INVALID: don't report them):"] + [line(x) for x in invalid]
    return "\n".join(out)


def fts_query(groups, nots):
    """An FTS5 query: any group of words, every word of a group (each a quoted string, so typed operators are words)."""
    body = " OR ".join("(" + " ".join(f'"{w}"' for w in g) + ")" for g in groups)
    return (f"({body})" if len(groups) > 1 else body) + "".join(f' NOT "{p}"' for p in nots)


# ---------- qa-mem locators: the page's code-map locators, confirmed or not ----------
