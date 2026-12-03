"""The page card (`qa-mem card`): what memory knows about one page, with the hints and bug lines it shows. The
page-knowledge helpers the other readers share live here too."""

from __future__ import annotations

import re
import time
from datetime import UTC, datetime
from pathlib import Path

from . import codemap, core, scrub, trace_memory


@core.record
class Sources:
    """What one card or one `gaps` call asks git: one `git log` per repo answers every question of the call. Made
    fresh for each call, never kept on the connection: a commit between two calls shows on the second."""

    floor: str  # the oldest time a question of the call reaches back to ('' when unknown): each log starts there
    logs: dict  # {repo: (when its log starts, {file: newest commit time} or None when git failed)}
    since: str | None = None  # the card's carry_since: when its checks carried over from earlier builds start


@core.record
class CardOpts:
    """What a brief asks of a page card that `qa-mem card` doesn't: its run's tickets, the answers it prints itself,
    and its FROM CODE caps."""

    tickets: list[object] | None = None  # the run's: other tickets' plan answers are left out; None: every answer
    exclude_decisions: tuple[str, ...] = ()  # core.norm of the answered questions the brief prints: not in DECISIONS
    caps: codemap.Caps | None = None  # FROM CODE's caps; None: a plain card's (15 locators, 6 rules, 4 endpoints)


FOCUS_WORDS = 16  # a focus's words a card ranks by (the first FOCUS_FTS_WORDS of them also search facts and traces)
FOCUS_FTS_WORDS = 10


def endpoint(raw):
    """'POST api/zones' (method and the call shape the code map uses) from 'POST /api/zones/42', or None."""
    method, path = codemap.api_ref(raw) if raw else ("", "")
    return f"{method} {path}".strip() if path else None


def endpoint_ref(stored):
    m, _, path = str(stored or "").partition(" ")
    return (m, path) if path and re.fullmatch(codemap.HTTP_METHODS, m) else ("", str(stored or ""))


def _frame(locator):
    """The frame a locator names, ready to go in front of another one."""
    return core.canonical_frame(locator[: locator.rindex(core.FRAME_MARK) + len(core.FRAME_MARK)])


FRAMED = f"instr(locator, '{core.FRAME_MARK}') > 0"  # as written in core.SCHEMA's partial index locators_framed


def _frame_line(con, route, own=()):
    """The card's FRAME line ([] when no fresh locator of any page names a frame): the frame to put in front of a locator
    that lacks one. `own` are the frames this page's fresh locators name, newest first. An app shell draws its pages in
    one iframe, so the frame the most pages name wins, this page's own on a tie: a page's only framed locators may sit
    in a second frame it opens beside that one (a panel, a chat)."""
    pages = {f: {route} for f in own}
    for x in con.execute(
        f"SELECT page, locator FROM locators WHERE page!=? AND stale=0 AND {FRAMED} ORDER BY last_verified DESC",
        (route,),
    ):
        pages.setdefault(_frame(x["locator"]), set()).add(x["page"])
    if not pages:  # after a deploy no locator is fresh yet: the frame the newest framed one sat in
        x = con.execute(
            f"SELECT locator, build FROM locators WHERE {FRAMED} ORDER BY last_verified DESC LIMIT 1"
        ).fetchone()
        if not x:
            return []
        return [
            f"FRAME: no locator confirmed on this build names a frame; the newest that does (build {x['build']}) sat "
            f"in one: try `{_frame(x['locator'])}` in front of a locator that lacks it (a FROM CODE one too)"
        ]
    frame = max(pages, key=lambda f: len(pages[f]))  # a tie: this page's own, then the one seen last
    if frame in own:
        return [
            f"FRAME: this page loads in a frame: put `{frame}` in front of a locator that lacks it (a FROM CODE one too)"
        ]
    n = len(pages[frame])
    loads, tip = (
        f"{n} other page{'s load' if n > 1 else ' loads'}",
        "in front of a locator that lacks it (a FROM CODE one too)",
    )
    if own:
        return [
            f"FRAME: {loads} in a frame: try `{frame}` {tip}; only if that matches nothing, `{own[0]}`, which locators "
            "of this page name"
        ]
    return [f"FRAME: no locator of this page names a frame yet; {loads} in one: try `{frame}` {tip}"]


# a run that tested its page: a crawl (mode map, as an older version's locators run) only looked at it, and is no visit
TESTED = "lower(coalesce(mode, '')) != 'map'"
# one of these added to a fact reverses or narrows it ("t": can't, isn't, as core.norm splits them)
NOT_A_RESTATEMENT = frozenset("not no never only without except unless non t".split())


def _card_facts(con, r, focus_words, ids, current):
    """FACTS: the charter's first, then rules before plain notes; a restatement collapses to the freshest."""
    out = []
    facts, seen = [], []
    # the charter's facts first (stemmed match on any of its words), then rules, flows, validations, API facts and
    # ticket-stated ones before plain notes: 15 recent notes must not push the page's rules off the card
    on_focus = (
        con.execute(
            "SELECT f.id,f.kind,f.text,f.stale,f.source FROM facts_fts JOIN facts f ON f.id=facts_fts.rowid "
            "WHERE facts_fts MATCH ? AND f.page=? ORDER BY rank LIMIT 15",
            (fts_query([[w] for w in focus_words], []), r),
        ).fetchall()
        if focus_words
        else []
    )
    pinned = con.execute(
        "SELECT id,kind,text,stale,source FROM facts WHERE pinned=1 AND page IN (?, '*') ORDER BY ts DESC LIMIT 10",
        (r,),
    ).fetchall()  # the user's own (qa-mem remember), app-wide ones included
    rest = con.execute(  # the page's own and the app-wide build-scoped ones (`*` is every page)
        "SELECT id,kind,text,stale,source FROM facts WHERE page IN (?, '*') ORDER BY stale, CASE WHEN kind IN "
        "('rule','validation','flow','api','precondition') OR lower(coalesce(source,'')) NOT IN ('','observed') THEN 0 "
        "ELSE 1 END, ts DESC LIMIT 60",
        (r,),
    ).fetchall()
    pinned_ids = {x["id"] for x in pinned}
    for f in list({x["id"]: x for x in pinned + on_focus + rest}.values()):
        words = set(core.norm(f["text"]).split())
        # Runs restate facts with a word more or less; show only the freshest of those. A swapped word is another
        # statement ('Name field …' and 'Email field …'), and so is an added number, 'not' or 'only'.
        if any(
            k == f["kind"]
            and (words <= w or w <= words)
            and len(words & w) >= 0.8 * max(len(words | w), 1)
            and not any(x in NOT_A_RESTATEMENT or any(c.isdigit() for c in x) for x in words ^ w)
            for k, w in seen
        ):
            continue
        seen.append((f["kind"], words))
        facts.append(f)
        if len(facts) == 15:
            break
    if facts:
        out.append("FACTS (* = stale, re-verify; 'from X' = stated in X, not yet observed):")
        out += [
            f"- [{f['kind']}]"
            + (" [pinned]" if f["id"] in pinned_ids else "")
            + f" {f['text']}"
            + (f" (from {f['source']})" if f["source"] and f["source"].lower() not in ("observed", "user") else "")
            + (f" #{f['id']}" if ids else "")
            + (" *" if f["id"] not in pinned_ids and (f["stale"] or not current) else "")
            for f in facts
        ]
    return out


def _card_questions(con, r, ids, tickets, exclude=()):
    """DECISIONS and OPEN QUESTIONS. `tickets` are a run's: an answer given in another ticket's plan (page '*') is left
    out (found live: approvals of earlier tickets showed on every page in every later run); None shows every answer.
    `exclude`: core.norm of the answers a brief prints itself (found by the memory audit: each was printed twice)."""
    out = []
    mine = None if tickets is None else {str(t).strip().upper() for t in tickets}
    decided = [
        x
        for x in con.execute(
            "SELECT id, page, text, answer, ticket FROM questions WHERE status='resolved' AND page IN (?, '*') "
            "ORDER BY page='*', last_seen DESC",
            (r,),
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
            f"- {x['text']} → {x['answer'] or '(answered)'}"
            + (f" ({x['ticket']})" if x["ticket"] else "")
            + (f" #{x['id']}" if ids else "")
            for x in decided
        ]
    asked = con.execute(
        "SELECT id, text FROM questions WHERE status='open' AND page=? ORDER BY last_seen DESC LIMIT 3", (r,)
    ).fetchall()
    if asked:
        out += ["OPEN QUESTIONS (asked before, no answer yet):"] + [f"- #{x['id']} {x['text']}" for x in asked]
    return out


LOCATORS_SHOWN, LOCATORS_CHARS = 20, 2000  # a LOCATORS line's cap: the rest are named by their count


def _frame_rank(locator, top=0):
    """0 framed by the frame's id or name, or found outside every frame (top), 1 by its place among the shown frames,
    2 no frame: the lower works more."""
    return (0 if top else 2) if core.FRAME_MARK not in locator else int(core.by_place(locator))


def _as_written(x):
    """Whether a card row runs as written: it names its frame, or run-cases found it outside every frame."""
    return core.FRAME_MARK in x["locator"] or bool(x["top"])


def _newest_first(rows):
    """One element saved under several names, in either quotes, behind its frame spelled two ways (a crawl's and
    `generate-locator`'s) or without it, is one locator: the one that names its frame best, the newest on a tie. Found
    live: the explorer ran a frameless twin "as written" and it matched nothing. The ones that carry their frame come
    first: in an app shell a page sits in an iframe, and a locator without it fails as given."""
    best = {}
    rows = [x for x in rows if not core.locator_issue(x["locator"])]  # newest first; none an older version saved
    top = {x["locator"] for x in rows if x["top"]}  # a shell's control beside the frame's: two entries
    for x in rows:
        k = (x["locator"] in top, core.bare_locator(x["locator"]))
        if k not in best or _frame_rank(x["locator"], x["top"]) < _frame_rank(best[k]["locator"], best[k]["top"]):
            best[k] = x
    return sorted(best.values(), key=lambda x: not _as_written(x))  # stable: newest first


def _forms(locator):
    """A locator as the code map may write it: without the frame, its CSS in locator('…') or called on `page.`."""
    return {locator, core.canonical_locator(locator), core.frame_tail(locator), core.bare_locator(locator)}


def _locator_entries(rows):
    """`name=locator` of the newest rows within the line's cap (locators stay whole: a cut one is useless), and the
    note of the ones left out."""
    locs, size = [], 0
    for x in rows:
        entry = f"{core.short(x['name'], 40)}={x['locator']}"
        if len(locs) >= LOCATORS_SHOWN or size + len(entry) > LOCATORS_CHARS:
            break
        locs.append(entry)
        size += len(entry)
    more = f" (+{len(rows) - len(locs)} more verified: `find '<name>'` gives a ref)" if len(rows) > len(locs) else ""
    return locs, more


def _card_locators(con, current, r, b):
    """LOCATORS, and with it the locators confirmed (FROM CODE leaves every one out, printed or not) and the frames they
    name. A shell route and the module page it mounts are one page (codemap.page_group), as in confirmed_locators: the
    other one's count when memory saw it on `b`. After a deploy, the ones the last build confirmed come next, to try
    first: a run marks them stale on a new build until it confirms them again."""
    out = []
    shown, own = set(), []
    if current:
        group = [r] + [
            p
            for p in sorted(codemap.page_group(con, r) - {r})
            if (x := con.execute("SELECT build FROM pages WHERE route=?", (p,)).fetchone())
            and x[0] in (b, core.UNKNOWN)
        ]
        # a run that couldn't read the build confirmed them for a week, as its coverage (ON_BUILD): a deploy since may drop them
        rows = _newest_first(
            con.execute(
                f"SELECT name,locator,top FROM locators WHERE page IN ({','.join('?' * len(group))}) AND stale=0 AND "
                "(build IS NOT 'unknown' OR last_verified >= ?) ORDER BY last_verified DESC",
                (*group, week_ago()),
            ).fetchall()
        )
        for x in rows:
            shown |= _forms(x["locator"])
        locs, more = _locator_entries(rows)
        if locs:
            # as `generate-locator` prints it: locator('iframe[name="module"]').contentFrame().getByTestId('save')
            own = list(dict.fromkeys(_frame(x["locator"]) for x in rows if core.FRAME_MARK in x["locator"]))
            n = sum(_as_written(x) for x in rows[: len(locs)])  # they come first
            # a frameless one beside framed ones may be older than the frame: not to run as written
            sep = "; unframed (add FRAME if inside iframe): " if 0 < n < len(locs) else ""  # none after the last one
            out.append("LOCATORS (fresh): " + "; ".join(locs[:n]) + sep + "; ".join(locs[n:]) + more)
    out += _prior_locators(con, r, current, shown)
    return out, shown, own


def _prior_locators(con, r, current, shown):
    """LOCATORS (seen on build X): the page's locators of the newest build before the one deployed now, when a deploy
    left them unconfirmed (stale, or the page last seen on an older build), apart from the fresh ones. They join
    `shown`."""
    group = sorted(codemap.page_group(con, r) | {r})
    rows = con.execute(
        f"SELECT name,locator,build,top FROM locators WHERE page IN ({','.join('?' * len(group))}) "
        + ("AND stale=1 " if current else "")
        + "ORDER BY last_verified DESC",
        group,
    ).fetchall()
    rows = [x for x in rows if not _forms(x["locator"]) & shown]
    if not rows:
        return []
    build = rows[0]["build"]
    rows = _newest_first([x for x in rows if x["build"] == build])
    for x in rows:
        shown |= _forms(x["locator"])
    locs, more = _locator_entries(rows)
    on = f"build {build}" if build and build != core.UNKNOWN else "an earlier build"
    return [f"LOCATORS (seen on {on}; try first — a miss means re-find, not a bug): " + "; ".join(locs) + more]


def _card_screen(con, r, b, shown, ids):
    """SAME SCREEN: the fresh locators and the facts runs saved under the route pattern this page is a tab of
    (codemap.screen_of), apart from the page's own: what another tab showed is not fresh here. Found live: one screen
    kept 48 confirmed locators and 7 facts under its pattern, and a tab's card listed those locators as unconfirmed
    code, without their frame. The locators listed join `shown`, so FROM CODE leaves them out. A pattern page last
    seen on another build than `b` gives no locator, and its facts carry the stale mark."""
    pattern = codemap.screen_of(con, r)
    if not pattern:
        return []
    seen = con.execute("SELECT build FROM pages WHERE route=?", (pattern,)).fetchone()
    # as on the pattern's own card: what a run saw on another build than the one deployed now is not fresh
    current = bool(seen) and seen["build"] in (b, core.UNKNOWN)
    rows = (
        con.execute(
            "SELECT name,locator FROM locators WHERE page=? AND stale=0 AND (build IS NOT 'unknown' OR "
            "last_verified >= ?) ORDER BY last_verified DESC",
            (pattern, week_ago()),
        ).fetchall()
        if current
        else []
    )
    locs, size, left = [], 0, 0
    for x in rows:
        forms = _forms(x["locator"])
        if forms & shown or core.locator_issue(x["locator"]):
            continue
        entry = f"{core.short(x['name'], 40)}={x['locator']}"
        if len(locs) >= 12 or size + len(entry) > 1200:
            left += 1
            continue
        locs.append(entry)
        shown |= forms
        size += len(entry)
    facts = con.execute(  # a stale one stays, marked, as on the pattern's own card
        "SELECT id,kind,text,stale FROM facts WHERE page=? ORDER BY stale, CASE WHEN kind IN "
        "('rule','validation','flow','api','precondition') THEN 0 ELSE 1 END, ts DESC LIMIT 8",
        (pattern,),
    ).fetchall()
    if not locs and not facts:
        return []
    more = f" (+{left} more: qa-mem locators '{pattern}')" if left else ""
    return (
        [
            f"SAME SCREEN, saved under {pattern} (this page is one of its tabs; another tab may have shown these: "
            "confirm it here before you rely on it):"
        ]
        + ([f"- locators: {'; '.join(locs)}{more}"] if locs else [])
        + [
            f"- [{f['kind']}] {f['text']}"
            + (f" #{f['id']}" if ids else "")
            + ("" if current and not f["stale"] else " *")
            for f in facts
        ]
    )


def confirmed_locators(con, route, deployed=None):
    """({the locator as core.bare_locator writes it: as it is saved, by its frame's id before its frame's place} for
    every locator a run confirmed on `route` on the build deployed now, that build or None). `deployed`: the build the
    browser shows, when a run read one; else the newest memory knows. A shell route and the module page it mounts are one page
    (codemap.page_group): a run saves what it confirmed under the route it opened, the code map's rows sit under the
    module page (found live: each of the two counted only its own). A page memory knows from another build adds
    nothing until a run sees it again, as on the card."""
    group = sorted(codemap.page_group(con, route))
    builds = {
        r["route"]: r["build"]
        for r in con.execute(f"SELECT route, build FROM pages WHERE route IN ({','.join('?' * len(group))})", group)
    }
    build = deployed if deployed and deployed != core.UNKNOWN else core.meta(con, "build") or builds.get(route)
    current = [p for p in group if builds.get(p) in (build, core.UNKNOWN, None)]
    rows = (
        con.execute(
            f"SELECT name, locator FROM locators WHERE page IN ({','.join('?' * len(current))}) AND stale=0 AND "
            "(build IS NOT 'unknown' OR last_verified >= ?) ORDER BY last_verified, page, name",
            (*current, week_ago()),
        ).fetchall()
        if current
        else []
    )
    return _have(x["locator"] for x in rows if not core.locator_issue(x["locator"])), build


def _have(locators):
    """{bare locator: the one to use}, from the confirmed ones oldest first: the newest wins, one saved by its frame's
    id over one saved by its frame's place."""
    have: dict[str, str] = {}
    for loc in locators:
        bare = core.bare_locator(loc)
        if bare not in have or core.by_place(have[bare]) or not core.by_place(loc):
            have[bare] = loc
    return have


# this app's history must hold this many bugs, or failed checks, before it reorders UNTRIED: fewer is noise
YIELD_MIN_BUGS, YIELD_MIN_FAILS = 3, 5
TRY_FIRST_N = 5
KEYBOARD_BY = 3  # keyboard-a11y stays within the first 3 untried: a low bug count (few look) must not bury it


def heuristic_yield(con):
    """A copy of _heuristic_yield, kept on the connection until the DB changes."""
    return dict(codemap._cached(con, "heuristic_yield", lambda: _heuristic_yield(con)))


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


def _card_code(con, pg, src: Sources, shown, focus_words, caps: codemap.Caps, skip=None):
    """FROM CODE (ranked by `focus_words`, capped by `caps`), CHANGED SINCE LAST VISIT, COVERED, COVERED EARLIER (the
    checks carried over since `src.since`: carried_since), UNTRIED (less the heuristics `skip` rules out: NOT
    APPLICABLE) and UNTESTED TARGETS."""
    r, b, out, since = pg["route"], _current_build(con, pg), [], src.since
    cov, tried, targets, earlier, builds = _card_coverage(con, r, b, since)
    untested = untested_rules(con, r, targets)
    changed, in_changed = _changed_here(con, r, pg, src)
    out += codemap.codemap_block(
        con,
        r,
        shown,
        first=set(untested) | {x.removeprefix("[server] ") for x in untested} | in_changed,
        focus_words=focus_words,
        caps=caps,
    )
    if changed:
        out.append(
            f"CHANGED SINCE LAST VISIT (git; source HEAD may be ahead of the deployed build: attack these first): "
            f"{', '.join(changed[:5])}"
            + (f" (+{len(changed) - 5})" if len(changed) > 5 else "")
            + (f"; defined there: {'; '.join(sorted(in_changed)[:6])}" if in_changed else "")
        )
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
            f"{CARRY_DAYS} days after its test): "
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
            f"UNTESTED TARGETS (code rules no adversarial check covered on {on}; write the label as the "
            "coverage target): " + "; ".join(untested[:shown_n]) + more
        )
    return out


def _card_bugs(con, r, b, src: Sources | None = None):
    """The page's bugs, bugs on pages sharing an endpoint, and recurring signals."""
    out = []
    out.append(bug_lines(con, r, b, src))
    shared = _shared_bugs(con, r)
    if shared:
        out += [
            "BUGS ON PAGES SHARING AN ENDPOINT (re-check here; seen here = put its hash in run.json, no new draft):"
        ] + [bug_line(x, True, 60) + (f" | endpoint {x['endpoint']}" if x["endpoint"] else "") for x in shared]
    noisy = con.execute(
        "SELECT sig_key, seen_runs, first_build FROM signals WHERE page=? AND status='ACTIVE' AND "
        "seen_runs >= 2 ORDER BY seen_runs DESC, last_seen DESC LIMIT 3",
        (r,),
    ).fetchall()
    if noisy:
        out += [
            "RECURRING UNEXPLAINED SIGNALS (no bug explains them; investigate or draft; the user can ignore noise):"
        ] + [f"- {x['sig_key']} (seen in {x['seen_runs']} runs since build {x['first_build']})" for x in noisy]
    return out


def _card_unvisited(con, r, b, code_only):
    """UNVISITED STATES and UNEXERCISED ENDPOINTS."""
    out = []
    due = [
        x["state_key"] + (f" ({core.short(x['trigger'], 80)})" if x["trigger"] else "") for x in due_states(con, r, b)
    ]
    if due:
        out.append(
            f"UNVISITED STATES (on this page, not opened on {'build ' + b if b and b != core.UNKNOWN else 'this build'}: "
            "open each, check it, report it as visited): "
            + "; ".join(due[:8])
            + (f" (+{len(due) - 8})" if len(due) > 8 else "")
        )
    apis = [] if code_only else unexercised_apis(con, r, b)
    if apis:
        out.append(
            f"UNEXERCISED ENDPOINTS (mapped in the code, not yet observed on build {b}: exercise them or say why not in "
            "not_tested; a hint, never an oracle): "
            + "; ".join(apis[:4])
            + (f" (+{len(apis) - 4} more)" if len(apis) > 4 else "")
        )
    return out


def _card_routes(con, r):
    """LEADS TO and ENTRY: the transitions out of the page and into it."""
    out = []
    leads = con.execute(
        "SELECT to_route, trigger FROM transitions WHERE from_route=? ORDER BY ts DESC LIMIT 5", (r,)
    ).fetchall()
    if leads:
        out.append(
            "LEADS TO: " + "; ".join(f"{x['to_route']}" + (f" ({x['trigger']})" if x["trigger"] else "") for x in leads)
        )
    entry = con.execute(
        "SELECT from_route, trigger, sample_path FROM transitions WHERE to_route=? ORDER BY ts DESC LIMIT 1", (r,)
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


def card(con, q, focus=None, ids=False, full_rules=False, skip=None, opts: CardOpts | None = None):
    """`qa-mem card <route|name>`: what memory knows about one page. `focus` (a charter, a ticket run's cases) puts its
    facts, untested fields and the code-map rows it names first (its first FOCUS_WORDS words but filler);
    `full_rules` (an explore brief's card) prints every code rule and endpoint; `skip` ({heuristic: why}, a brief's)
    takes heuristics that can't apply out of UNTRIED: `finish` records them. `opts`: a brief's CardOpts."""
    opts = opts or CardOpts()
    caps = opts.caps or codemap.Caps()
    caps = codemap.Caps(caps.locators, None, None) if full_rules else caps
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
        ranked = heuristic_yield(con)
        untried = untried_order([h for h in core.HEURISTICS if h not in (skip or {})], ranked)
        trace_lines = (
            trace_memory.card_trace_block(con, core.norm_route(q), focus_words=fts_words, ids=ids)
            if (q.strip().startswith(("/", "#/", "#!/")) or "://" in q)
            else []
        )
        return (
            f"NO CARD for '{q}': first visit. Untried heuristics: {', '.join(untried)}\n"
            + "".join(
                f"{x}\n"
                for x in [try_first(untried, ranked), not_applicable(skip), *_frame_line(con, ""), *trace_lines]
                if x
            )
            + tip
            + bug_lines(con, None)
        )
    r = pg["route"]
    b = _current_build(con, pg)  # coverage only counts on the build deployed now (or carried over to it)
    src = Sources(_git_floor(con, pg, b), {})
    since = src.since = carry_since(con, r, b, src)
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
            f"NOTE: current build is {b}; facts and locators below are from build {pg['build']}: re-verify them "
            "(COVERED EARLIER is checks no mapped source change has touched since)."
        )
    elif not current:
        out.append(f"NOTE: current build is {b}; everything below is from build {pg['build']}: re-verify.")
    elif unknown_page and b != core.UNKNOWN:
        # a plan lists a page with no build too: "never readable" was wrong for a page no run had opened
        out.append(f"NOTE: no run verified this page on a build it could read; its knowledge may predate build {b}.")
    module = codemap.module_bindings(con).get(r)
    if module:  # an app-shell route: its module page's rows (code, rules, endpoints, changes) are read as this page's
        out.append(f"MODULE: {module[0] or '?'} at {module[1]} (its code-map rows below are this page's)")
    fact_lines = _card_facts(con, r, fts_words, ids, current)
    route_lines = _card_routes(con, r)
    out += fact_lines
    out += _card_questions(con, r, ids, opts.tickets, opts.exclude_decisions)
    lines, shown, own = _card_locators(con, current, r, b)
    out += lines
    out += _frame_line(con, r, own)
    out += _card_screen(con, r, b, shown, ids)
    out += _card_code(con, pg, src, shown, focus_words, caps, skip)
    out += trace_memory.card_trace_block(
        con, r, focus_words=fts_words, existing_texts=[*fact_lines, *route_lines], ids=ids
    )
    out += _card_bugs(con, r, b, src)
    out += _card_unvisited(con, r, b, code_only)
    out += route_lines
    recurring = bug_patterns(con)[:3]
    if recurring:
        out += ["RECURRING APP PATTERNS (this app broke this way on 2+ pages: try it here too):"] + [
            pattern_line(g) for g in recurring
        ]
    return "\n".join(x for x in out if x)


# heuristics that try to break a rule: only these clear a code-map rule from UNTESTED TARGETS (a happy-path save of a
# valid value proves nothing about the rule)
ADVERSARIAL = {
    "boundary",
    "empty-null",
    "invalid-format",
    "unicode-whitespace",
    "duplicate",
    "sequence-repeat",
    "error-handling",
    "permissions",
}


def _visited(con, pg):
    """When the page was last visited: last_verified, else (build never read) its last test run's time (a crawl, or an
    older version's locators run: mode map, is no visit)."""
    if pg["last_verified"]:
        return pg["last_verified"]
    times = [
        ts
        for target, ts in con.execute(f"SELECT target, ts FROM runs WHERE ts IS NOT NULL AND {TESTED}")
        if core.norm_route(target) == pg["route"]
    ]
    return max(times, default=None)


def _git_floor(con, pg, build):
    """The oldest time a card's git questions reach back to: the last visit, the oldest check that may carry over
    (CARRY_DAYS), the oldest re-check of a FIXED bug ('' when none)."""
    iso = lambda t: bool(t and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", t))  # as source_changes reads
    times = [_visited(con, pg) or ""]
    if build and build != core.UNKNOWN:
        times.append(_carry_cutoff())
    times.append(
        con.execute(
            "SELECT min(c.ts) FROM coverage c JOIN bugs b ON b.hash=lower(trim(c.target)) WHERE c.page=? AND "
            "c.heuristic='other:regression' AND b.page=? AND b.status='FIXED'",
            (pg["route"], pg["route"]),
        ).fetchone()[0]
        or ""
    )
    return min((t for t in times if iso(t)), default="")


def _changed_here(con, route, pg, src: Sources | None = None):
    """(files changed since the last visit, labels of the code-map rules and endpoints defined in them)."""
    ts = _visited(con, pg)
    # the rows gaps reads (source_changes): a tab route's are its screen's, a shell route's its module page's too
    rows = codemap.codemap_rows(con, route) if ts else []
    if not any(x["src"] for x in rows):
        return [], set()
    files = source_changes(con, {route: ts}, src)[0].get(route, [])
    labels = {x["label"] for x in rows if x["src"] in files and x["kind"] in ("rule", "api")}
    return files, labels


def unexercised_apis(con, route, build, bound=None, observed=None):
    """['METHOD /path'] the page's code maps (a frontend `api` row, its module and shell routes included, a tab's
    screen's) that no run observed on `build` (writes first). Empty for a page with no observed call on this build at
    all: without a request log nothing is known, which isn't a gap. `observed`: observed_by_route, read once."""
    group = codemap.page_group(con, route, bound)
    mapped = codemap.group_calls(con, codemap.code_group(con, route, bound))  # a tab's are its screen's
    if not mapped or not build:
        return []
    if observed is None:
        observed = observed_by_route(con, group)
    week = week_ago()
    seen = {
        codemap.api_ref(f"{x['method']} {x['path']}")
        for r in group
        for x in observed.get(r, ())
        if on_build(x["build"], x["ts"], build, week)
    }
    todo = sorted(
        (c for c in mapped if seen and not any(codemap.same_call(c, o) for o in seen)),
        key=lambda c: (c[0] not in codemap.WRITE_METHODS, c[1], c[0]),
    )
    return [f"{m} /{p}" if m else f"/{p}" for m, p in todo]


def observed_by_route(con, routes=None):
    """{route: [observed_endpoints rows]} of `routes` (all when None)."""
    pick = f" WHERE route IN ({','.join('?' * len(routes))})" if routes is not None else ""
    out = {}
    for x in con.execute(
        f"SELECT route, method, path, status_class, build, ts FROM observed_endpoints{pick}", sorted(routes or ())
    ):
        out.setdefault(x["route"], []).append(x)
    return out


def on_build(build, ts, current, week):
    """ON_BUILD for a row already read: on `current` (a known build), or on an unknown build within the week."""
    return (current is not None and build == current and current != core.UNKNOWN) or (
        build == core.UNKNOWN and ts is not None and ts >= week
    )


def states_by_page(con):
    """{page: its page_states rows, newest first}, as due_states reads them."""
    out = {}
    for x in con.execute("SELECT page, state_key, trigger, status, build, ts FROM page_states ORDER BY ts DESC, rowid"):
        out.setdefault(x["page"], []).append(x)
    return out


def due_states(con, route, build, states=None):
    """The page's in-page states not opened on `build` (newest first): what the card's UNVISITED STATES and `gaps` count.
    A state that deletes, removes or signs out is never listed: opening it is no check. `states`: states_by_page."""
    week = week_ago()
    rows = (
        states.get(route, ())
        if states is not None
        else con.execute(
            "SELECT state_key, trigger, status, build, ts FROM page_states WHERE page=? ORDER BY ts DESC, rowid",
            (route,),
        )
    )
    return [
        x
        for x in rows
        # a run that couldn't read the build confirmed it for a week, as with locators (on an unread build too): else,
        # with a recorded build, every visited state is due again on every run
        if not (x["status"] == "visited" and on_build(x["build"], x["ts"], build, week))
        and not core.SKIP_LINK_RE.search(f"{x['state_key']} {x['trigger'] or ''}")
    ]


# coverage that counts on a build (params: build, a week ago): runs that couldn't read the build count for a week
ON_BUILD = "((build=? AND build!='unknown') OR (build='unknown' AND ts >= ?))"


def week_ago():
    return datetime.fromtimestamp(time.time() - 7 * 86400, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def rechecked(con, route, build):
    """Hashes of the page's bugs some run re-checked on `build` (coverage `regression` with the hash as target) since
    the bug was last marked FIXED: a re-check before a new fix checked the old one."""
    return {
        r[0]
        for r in con.execute(
            f"SELECT lower(trim(target)) FROM coverage WHERE page=? AND heuristic='other:regression' "
            f"AND result!='blocked' AND {ON_BUILD} "
            "AND ts >= coalesce((SELECT fixed_ts FROM bugs WHERE hash=lower(trim(coverage.target))), '')",
            (route, build, week_ago()),
        )
    }


def rechecks_by_page(con):
    """{page: [(hash, build, ts, the bug's fixed_ts or '')]} of every regression re-check that wasn't blocked: what
    rechecked reads, for every page at once."""
    out = {}
    for x in con.execute(
        "SELECT page, lower(trim(target)) AS h, build, ts, coalesce((SELECT fixed_ts FROM bugs WHERE "
        "hash=lower(trim(coverage.target))), '') AS since FROM coverage WHERE heuristic='other:regression' AND "
        "result!='blocked'"
    ):
        out.setdefault(x["page"], []).append((x["h"], x["build"], x["ts"], x["since"]))
    return out


def rechecked_in(rows, build):
    """rechecked, from rechecks_by_page's rows of one page."""
    week = week_ago()
    return {h for h, b, ts, since in rows if on_build(b, ts, build, week) and ts is not None and ts >= since}


def settled(con, route, src: Sources | None = None):
    """settled_pages for one page."""
    return settled_pages(con, src, route).get(route, {})


def settled_pages(con, src: Sources | None = None, route=None):
    """{hash: build} of the page's FIXED bugs that need no more re-checks: re-checked (coverage `regression`, not
    blocked) since the fix on a known build other than the one the fix was marked on, never REGRESSED, and no file the
    code map ties to the page changed since that re-check (source_changes; a repo git can't read counts as changed).
    The build is the newest such re-check's."""
    rows = con.execute(
        "SELECT b.page AS page, b.hash AS hash, c.build AS build, c.ts AS ts FROM bugs b JOIN coverage c ON "
        "c.page=b.page AND lower(trim(c.target))=b.hash WHERE b.status='FIXED' AND coalesce(b.regressed_count, 0)=0 AND "
        "c.heuristic='other:regression' AND c.result!='blocked' AND coalesce(b.fixed_build, 'unknown') NOT IN "
        "('unknown', '') AND c.build IS NOT NULL AND c.build NOT IN ('unknown', b.fixed_build) AND "
        "c.ts >= coalesce(b.fixed_ts, '')" + (" AND b.page=?" if route is not None else "") + " ORDER BY c.ts",
        (route,) if route is not None else (),
    ).fetchall()
    newest: dict[str, dict] = {}  # {page: {hash: (build, ts)}}, in time order: the last one stays
    for x in rows:
        newest.setdefault(x["page"], {})[x["hash"]] = (x["build"], x["ts"])
    out: dict[str, dict] = {}
    for page, bugs in newest.items():
        changed: dict[str, bool] = {}
        for h, (build, ts) in bugs.items():
            if ts not in changed:
                files, failed = source_changes(con, {page: ts}, src)
                changed[ts] = bool(files.get(page) or failed)
            if not changed[ts]:
                out.setdefault(page, {})[h] = build
    return out


def _shared_bugs(con, route, limit=3):
    """Bugs on other pages that this page may show too: bugs recorded with an endpoint this page calls (any number of
    callers: only bugs of that endpoint match), and for bugs without one the pages sharing a call (sharing_pages). An
    endpoint every call of a GraphQL or RPC API goes through (`POST graphql`, no operation) links no more pages than
    sharing_pages does (found by the memory audit: one bug on it showed on every page of the app)."""
    code = codemap.code_group(con, route) if route != "*" else set()
    mine = codemap.group_calls(con, code) if code else set()
    found = {}
    cols = f"{BUG_COLS},endpoint,last_seen"
    if mine:
        by_tail = {}
        for c in mine:
            by_tail.setdefault(codemap._endpoint_tail(c[1]), []).append(c)
        group = sorted(codemap.page_group(con, route))  # a module page's bugs are its shell route's own (bug_lines)
        for x in con.execute(
            f"SELECT {cols} FROM bugs WHERE endpoint IS NOT NULL AND page NOT IN ({','.join('?' * len(group))}) "
            "AND status IN (?,?,?,'FIXED')",
            (*group, *core.VISIBLE),
        ):
            ref = endpoint_ref(x["endpoint"])
            if any(codemap.same_call(ref, c) for c in by_tail.get(codemap._endpoint_tail(ref[1]), ())) and not (
                codemap.is_multiplex_endpoint(ref[1]) and _app_wide(con, ref, code)
            ):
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


def _app_wide(con, ref, group):
    """More than codemap.APP_WIDE_CALLERS pages outside `group` call `ref`."""
    tail = codemap._endpoint_tail(ref[1])
    callers = {p for p, c in codemap._calls_by_tail(con).get(tail, ()) if p not in group and codemap.same_call(ref, c)}
    return len(callers) > codemap.APP_WIDE_CALLERS


def bug_patterns(con, min_pages=2):
    """A copy of _bug_patterns, kept on the connection until the DB changes (each group's dict is shared: read only)."""
    return list(codemap._cached(con, ("bug_patterns", min_pages), lambda: _bug_patterns(con, min_pages)))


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


CARRY_DAYS = 14  # a check carried over to a new build counts this long after it ran (P10): a full re-test, staggered
# a check carried over (params: the current build, since): one on another known build, not blocked, a heuristic of the
# card's (a fixed bug's re-check, other:regression, belongs to its build)
CARRIED = (
    "(build IS NOT NULL AND build NOT IN ('unknown', ?) AND ts >= ? AND result IS NOT 'blocked' "
    f"AND heuristic IN ({','.join('?' * len(core.HEURISTICS))}))"
)


def _carry_cutoff():
    return datetime.fromtimestamp(time.time() - CARRY_DAYS * 86400, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def carried_since(con, build, routes=None, src: Sources | None = None):
    """{route: since} for the pages (all, or `routes`) whose checks on earlier builds still count on `build`: since is
    the oldest such check under CARRY_DAYS old, and no file the code map ties to the page (source_changes: its rows and
    the backend rows of its calls) changed in git since then. Nothing for an unknown build, a page without a mapped
    source file, or a repo git can't read (or a slow git: core.GIT_SLOW), which counts as changed, as for settled().
    Source HEAD may be ahead of the deployed build, and the first run of a new deploy is what tells memory its build:
    a hint, like CHANGED SINCE LAST VISIT. Page states are never carried."""
    if not build or build == core.UNKNOWN:
        return {}
    cutoff = _carry_cutoff()
    pick = f" AND page IN ({','.join('?' * len(routes))})" if routes is not None else ""
    oldest = {
        page: ts
        for page, ts in con.execute(
            f"SELECT page, min(ts) FROM coverage WHERE {CARRIED}{pick} GROUP BY page",
            (build, cutoff, *core.HEURISTICS, *(routes or ())),
        )
        if re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", ts or "")  # source_changes skips any other: unchecked
    }
    repos = {p: {x["repo"] for x in codemap.codemap_rows(con, p) if x["src"]} for p in oldest}
    oldest = {p: ts for p, ts in oldest.items() if repos[p]}
    if not oldest:
        return {}
    changed, failed = source_changes(con, oldest, src)
    return {p: ts for p, ts in oldest.items() if p not in changed and not repos[p] & set(failed)}


def carry_since(con, route, build, src: Sources | None = None):
    """When the page's carried checks start (carried_since), or None: nothing of an earlier build counts here."""
    return carried_since(con, build, [route], src).get(route)


def coverage(con, route, build, since=None):
    """({heuristic: ['target:result', ...]}, heuristics tried, normalised targets checked) on `build`. Coverage from
    runs that couldn't read the build counts for a week, then it is retried. `since` (carried_since): checks on earlier
    builds from then on count too."""
    cov, targets = {}, set()
    carried, params = (f" OR {CARRIED}", (build, since, *core.HEURISTICS)) if since else ("", ())
    for c in con.execute(
        f"SELECT heuristic, target, result FROM coverage WHERE page=? AND ({ON_BUILD}{carried}) "
        "ORDER BY heuristic, result='pass', ts DESC",
        (route, build, week_ago(), *params),
    ):  # failures first
        _add(cov, c)
        if c["result"] != "blocked" and c["heuristic"] in ADVERSARIAL:
            targets.add(core.norm(c["target"]))
    return cov, _tried(cov), targets


def coverage_pages(con, build, carried):
    """{page: coverage(page, build, carried.get(page))} for every page with coverage, from one read."""
    since = min(carried.values(), default=None)
    clause, params = (CARRIED, (build, since, *core.HEURISTICS)) if since else ("0", ())
    out: dict[str, tuple] = {}
    for c in con.execute(
        f"SELECT page, heuristic, target, result, ts, {ON_BUILD} AS now FROM coverage WHERE {ON_BUILD} OR {clause} "
        "ORDER BY page, heuristic, result='pass', ts DESC",
        (build, week_ago(), build, week_ago(), *params),
    ):  # failures first
        if not c["now"] and not (c["page"] in carried and c["ts"] >= carried[c["page"]]):
            continue
        cov, _, targets = out.setdefault(c["page"], ({}, set(), set()))
        _add(cov, c)
        if c["result"] != "blocked" and c["heuristic"] in ADVERSARIAL:
            targets.add(core.norm(c["target"]))
    return {page: (cov, _tried(cov), targets) for page, (cov, _, targets) in out.items()}


def _add(cov, c):
    cov.setdefault(c["heuristic"], []).append(f"{core.short(c['target'], 40)}:{core.short(c['result'], 12)}")


def _tried(cov):
    """A heuristic only blocked (e.g. needs --faults) is still untried: the next run may be able to do it."""
    return {h for h, t in cov.items() if any(not x.endswith(":blocked") for x in t)}


def _card_coverage(con, route, build, since):
    """(coverage(build)[0], the tried heuristics and checked targets of coverage(build, since), {heuristic:
    ['target:result', ...]} and [builds] of the checks carried over to `build` that no check on `build` itself repeats
    (empty without `since`)), from one read of the page's coverage."""
    cov, every, targets, earlier, builds, here = {}, {}, set(), {}, set(), set()
    carried, params = (CARRIED, (build, since, *core.HEURISTICS)) if since else ("0", ())
    rows = con.execute(
        f"SELECT heuristic, target, result, build, {ON_BUILD} AS now FROM coverage WHERE page=? AND "
        f"({ON_BUILD} OR {carried}) ORDER BY heuristic, result='pass', ts DESC",
        (build, week_ago(), route, build, week_ago(), *params),
    ).fetchall()
    for c in rows:  # failures first
        _add(every, c)
        if c["now"]:
            _add(cov, c)
            if c["result"] != "blocked":  # a blocked check repeats nothing; one on an unread build this week does
                here.add((c["heuristic"], c["target"]))
        if c["result"] != "blocked" and c["heuristic"] in ADVERSARIAL:
            targets.add(core.norm(c["target"]))
    for c in rows:  # carried over, and not checked again on this build
        if not c["now"] and (c["heuristic"], c["target"]) not in here:
            _add(earlier, c)
            builds.add(c["build"])
    return cov, _tried(every), targets, earlier, sorted(builds)


def untested_rules(con, route, targets):
    """Labels of the page's code-map rules, then the linked server rules ('[server] <label>'), that no adversarial check
    named: target 'Speed limit field' covers rule 'speed', target 'date' doesn't cover 'start date'. A check of a server
    rule ('[server] POST /api/zones speed') doesn't cover the page's own field of that name."""
    out, seen = [], set()
    rows = [(x["label"], x["page"] == "*") for x in codemap.codemap_rows(con, route) if x["kind"] == "rule"]
    labels = [
        (re.sub(r"\s\(\d+\)$", "", label), server) for label, server in rows
    ]  # apply_codemap's 'speed (2)': one field
    server_words = {core.norm(label) for label, server in labels if server}
    for label, server in sorted(labels, key=lambda t: (t[1], t[0])):
        words = core.norm(label)

        def covers(t, server=server, words=words):
            if server:
                return f" {words} " in f" {t} "
            rest = f" {t} "
            for w in sorted(server_words - {words}, key=len, reverse=True):  # a longer server label holding these words
                if words in w:
                    rest = rest.replace(f" {w} ", " ")
            return not t.startswith("server ") and f" {words} " in rest

        if words and (server, words) not in seen and not any(covers(t) for t in targets):
            out.append(f"[server] {label}" if server else label)
        seen.add((server, words))
    return out


BUG_COLS = "hash,page,severity,status,title,symptom,seen_count,jira_key,draft_path"
STEPS_CAP = 350  # characters of a fixed bug's draft steps on its PREVIOUSLY FIXED line
DRAFT_PATH_CAP = 300


def draft_steps(path):
    """' | draft <path> | steps: <its `## Steps`, one line, scrubbed, at most STEPS_CAP characters>', for a PREVIOUSLY
    FIXED line: the explorer re-checks the bug by them without a `bugs FIXED` call and a Read. '' without a draft;
    the path alone when the file can't be read or has no steps."""
    if not path:
        return ""
    if len(path) > DRAFT_PATH_CAP:  # a cut path opens nothing
        return " | draft: qa-mem bugs FIXED names it"
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")[:20_000]
    except (OSError, ValueError):
        return f" | draft {path}"
    m = re.search(r"^## Steps[ \t]*\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    steps = " ".join(m.group(1).split()) if m else ""
    return f" | draft {path}" + (f" | steps: {core.short(scrub.redact(steps), STEPS_CAP)}" if steps else "")


def bug_line(x, with_page, n=100):
    jk = f" {x['jira_key']}" if x["jira_key"] else ""
    return (
        f"- {x['hash']} {x['status']}{jk} [{x['severity'] or '?'}] "
        + (f"{core.short(x['page'], n)} " if with_page else "")
        + f"{core.short(x['title'], n)} | symptom: {core.short(x['symptom'] or x['title'], n + 20)} (seen {x['seen_count']})"
    )


def bug_lines(con, route, build=None, src: Sources | None = None):
    """The bug blocks of a card (route) or of a first visit (route None). A FIXED bug some run re-checked on `build`
    (coverage `regression` with its hash as the target) says so: the explorer re-checks the others."""
    # a shell route's bugs are its module page's too (one page); none for a first visit, which lists the app's
    group = sorted(codemap.page_group(con, route)) if route is not None else []
    on_page = f"page IN ({','.join('?' * len(group))})"
    q = f"SELECT {BUG_COLS} FROM bugs WHERE status IN (?,?,?)"
    args = list(core.VISIBLE)
    if route is not None:  # also a bug from another page that a run saw here (a shared endpoint)
        q += f" AND ({on_page} OR hash IN (SELECT hash FROM sightings WHERE {on_page}))"
        args += [*group, *group]
    rows = con.execute(q + " ORDER BY last_seen DESC LIMIT 10", args).fetchall()
    fixed = con.execute(
        f"SELECT {BUG_COLS} FROM bugs WHERE status='FIXED'"
        + (f" AND {on_page} ORDER BY last_seen DESC" if route is not None else " ORDER BY last_seen DESC LIMIT 5"),
        group,
    ).fetchall()
    line = lambda x: bug_line(x, route is None)  # app-wide list: say which page
    out = []
    if rows:
        out += ["KNOWN BUGS (don't re-draft; to report a sighting put its hash in run.json):"] + [line(x) for x in rows]
    done = set().union(*(rechecked(con, p, build) for p in group))
    settle = {h: b for p in group for h, b in settled(con, p, src).items()} if fixed else {}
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
        f"SELECT {BUG_COLS} FROM bugs WHERE status='INVALID'"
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


GIT_WORKERS = 6


def source_changes(con, verified, src: Sources | None = None):
    """({page: [src, ...]}, [repos git couldn't read]): the files of each visited page (its code-map rows and the
    backend rows of the endpoints it calls) that a commit touched after the page was last verified. Source HEAD may be
    ahead of the deployed build: a hint, not proof. A submodule's files are mapped under the parent repo, whose log
    names only the submodule folder when it moves: that counts as a change to every mapped file under it."""
    files, by_repo = {}, {}
    for page, ts in verified.items():
        try:
            when = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC).timestamp()
        except ValueError:
            continue
        files[page] = (when, {(x["repo"], x["src"]) for x in codemap.codemap_rows(con, page) if x["src"]})
        for repo, _ in files[page][1]:
            by_repo.setdefault(repo, []).append(ts)
    repo_starts: dict[str, str] = {}
    uncached: list[tuple[str, str]] = []
    for repo, stamps in sorted(by_repo.items()):
        since = min(stamps)
        if src is not None and repo in src.logs and src.logs[repo][0] <= since:
            continue
        start = min(since, src.floor) if src is not None and src.floor else since
        repo_starts[repo] = start
        uncached.append((repo, start))
    fetched: dict[str, dict[str, int] | None] = {}
    if len(uncached) > 1 and not core.GIT_SLOW:
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=min(GIT_WORKERS, len(uncached))) as pool:
            fetched = dict(
                zip(
                    (repo for repo, _ in uncached),
                    pool.map(lambda item: _file_times(item[0], item[1], None), uncached),
                    strict=True,
                )
            )
    newest, failed = {}, []
    for repo, stamps in sorted(by_repo.items()):
        if repo in fetched:
            times = fetched[repo]
            if src is not None:
                src.logs[repo] = (repo_starts[repo], times)
        else:
            times = _file_times(repo, min(stamps), src)
        if times is None:
            failed.append(repo)
            continue
        newest.update({(repo, f): t for f, t in times.items()})
    # the file itself, or a folder above it (only a submodule shows up in the log as a folder)
    stamp = lambda repo, src: max(
        newest.get((repo, src[:i]), 0) for i in [len(src)] + [m.start() for m in re.finditer("/", src)]
    )
    changed = {}
    for page, (when, fs) in files.items():
        hit = sorted(src for repo, src in fs if stamp(repo, src) > when)
        if hit:
            changed[page] = hit
    return changed, failed


def _file_times(repo, since, src: Sources | None):
    """{file: its newest commit time} of the commits since `since` in `repo`, or None when git can't say. With `src`,
    one log from src.floor answers every later question of the call that reaches back no further."""
    if src is not None and repo in src.logs and src.logs[repo][0] <= since:
        return src.logs[repo][1]
    start = min(since, src.floor) if src is not None and src.floor else since
    # --first-parent -m: a merged branch counts when it landed; --no-renames: a renamed file's old path is listed
    log = (
        None
        if core.GIT_SLOW
        else core.git(
            repo,
            "log",
            "--first-parent",
            "-m",
            "--no-renames",
            "--relative",
            "--name-only",
            "--format=%x01%ct",
            f"--since={start}",
            "--",
            ".",
            timeout=10,
        )
    )
    times: dict[str, int] | None = None
    if log is not None:
        times, t = {}, 0
        for line in log.splitlines():
            if line.startswith("\x01"):
                t = int(line[1:]) if line[1:].isdigit() else 0
            elif line:
                times[line] = max(times.get(line, 0), t)
    if src is not None:
        src.logs[repo] = (start, times)
    return times


# ---------- qa-mem locators: the page's code-map locators, confirmed or not ----------
def page_locators(con, route):
    """The route's code-map locators as [(label, value, file)], one per label and value (a shell route's include its
    module page's)."""
    files = {}
    for x in codemap.codemap_rows(con, route, include_backend=False):
        if x["kind"] == "locator" and x["value"]:
            files.setdefault((x["label"], x["value"]), x["file"])
    return [(label, value, file) for (label, value), file in files.items()]


def to_confirm(con, route, deployed=None):
    """page_locators(route), the indices no run has confirmed on the build deployed now (`deployed`, when known), and
    that build."""
    locs = page_locators(con, route)
    have, build = confirmed_locators(con, route, deployed)
    return locs, [i for i, loc in enumerate(locs) if core.bare_locator(loc[1]) not in have], build


def locators(con, q):
    """`qa-mem locators <route|page name>`: the page's code-map locators, the ones no run confirmed on this build
    first and in full. With no route: every page's totals, the most left first (found live: the coordinator counted
    them with sqlite3, which the guard holds back)."""
    if not q.strip():
        return _locator_totals(con)
    pg = codemap.find_page(con, q)
    route = pg["route"] if pg else core.norm_route(q)
    locs, left, build = to_confirm(con, route)
    if not locs:
        return f"no code-map locators for '{q}'"
    done = [locs[i][0] for i in range(len(locs)) if i not in left]
    on = f"build {build}" if build and build != core.UNKNOWN else "this build"
    out = [f"LOCATORS {route}: {len(done)} of {len(locs)} mapped locators confirmed on {on}"]
    shells = codemap.shell_alias(con, route)
    if shells:  # a module page: users open it, and a run tests it, at its shell route
        out.append(f"OPENED AS: {', '.join(shells)} (the module page is shown there)")
    if left:
        out += [f"NOT CONFIRMED ({len(left)}):"] + [f"- {locs[i][0]} = {locs[i][1]}  ({locs[i][2]})" for i in left]
    return "\n".join(out + ([f"CONFIRMED ({len(done)}): " + "; ".join(done)] if done else []))


def _locator_totals(con):
    """Every page with code-map locators as one line of counts, a module page under the shell route that shows it,
    and what memory holds as verified."""
    bound = codemap.module_bindings(con)
    shells: dict[str, list[str]] = {}  # {module page: every shell route that mounts it}
    for s, (_, m) in sorted(bound.items()):
        shells.setdefault(m, []).append(s)
    mapped = {}  # what page_locators reads, for every page at once
    for x in con.execute(
        "SELECT page, label, value, file FROM codemap WHERE kind='locator' AND page!='*' AND value!=''"
    ):
        mapped.setdefault(x["page"], []).append(x)
    builds = dict(con.execute("SELECT route, build FROM pages").fetchall())  # what confirmed_locators reads
    deployed, fresh = core.meta(con, "build"), {}
    for i, x in enumerate(
        con.execute(
            "SELECT page, locator FROM locators WHERE stale=0 AND (build IS NOT 'unknown' OR last_verified >= ?) "
            "ORDER BY last_verified, page, name",
            (week_ago(),),
        )
    ):
        fresh.setdefault(x["page"], []).append((i, x["locator"]))
    lines, total, done, page_builds = [], 0, 0, set()
    for route in sorted({r for p in mapped for r in shells.get(p) or [p]}):
        module = codemap.module_target(con, route, bound)
        locs = list(
            dict.fromkeys((x["label"], x["value"]) for p in {route, module or route} for x in mapped.get(p, ()))
        )
        build = deployed or builds.get(route)
        page_builds |= {build} - {None, core.UNKNOWN}
        group = codemap.page_group(con, route, bound)
        current = [p for p in group if builds.get(p) in (build, core.UNKNOWN, None)]
        have = _have(loc for _, loc in sorted(x for p in current for x in fresh.get(p, ())))
        left = [loc for loc in locs if core.bare_locator(loc[1]) not in have]
        if not locs:
            continue
        placed = sum(core.by_place(v) for v in have.values())
        lines.append(
            (
                len(left),
                f"{route}: {len(locs) - len(left)} of {len(locs)} confirmed"
                + (f", {placed} saved by {'its' if placed == 1 else 'their'} frame's place" if placed else ""),
            )
        )
        total, done = total + len(locs), done + len(locs) - len(left)
    if not lines:
        return "no code-map locators yet: /qa-sdet:qa-init maps them from the source"
    n, pg = con.execute("SELECT count(*), count(DISTINCT page) FROM locators WHERE stale=0").fetchone()
    # the deployed build, else the one build every listed page was last on (found by audit: the last page's leaked)
    build = deployed or (next(iter(page_builds)) if len(page_builds) == 1 else None)
    on = f"build {build}" if build and build != core.UNKNOWN else "this build"
    return "\n".join(
        [
            f"LOCATORS on {on}: {done} of {total} mapped locators confirmed on {len(lines)} page{'' if len(lines) == 1 else 's'}"
        ]
        + [text for _, text in sorted(lines, key=lambda x: (-x[0], x[1]))]
        + [f"VERIFIED IN MEMORY: {n} locator{'' if n == 1 else 's'} on {pg} page{'' if pg == 1 else 's'}"]
    )
