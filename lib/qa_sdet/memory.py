"""Readers and the user's writes over the memory DB: `search`, `bugs`, `patterns`, `bug-match`, a ticket's
context, questions, facts, the signal baseline, `bug-status` and `bug-sync`."""

from __future__ import annotations

import itertools
import json
import os
import re
import sqlite3

from . import bug_memory, cards, codemap, core, jira, scrub, trace_memory, workspace


def pattern_tag(raw):
    """A defect class as a short kebab-case tag ('Silent error as EMPTY!' -> silent-error-as-empty), or None."""
    tag = re.sub(r"[^a-z0-9]+", "-", str(raw or "").lower()).strip("-")[:60].strip("-")
    return tag or None


def signals(con, route=None, status="ACTIVE"):
    where, args = [], []
    if route:
        where.append("page=?")
        args.append(core.norm_route(route))
    if status != "ALL":
        where.append("status=?")
        args.append(status)
    rows = con.execute(
        "SELECT * FROM signals"
        + (" WHERE " + " AND ".join(where) if where else "")
        + " ORDER BY seen_runs DESC, last_seen DESC LIMIT 50",
        args,
    ).fetchall()
    return (
        "\n".join(
            f"#{x['id']} [{x['status']}] {x['page']} {x['sig_key']} (seen in {x['seen_runs']} run(s), builds "
            f"{x['first_build']}..{x['last_build']})"
            for x in rows
        )
        or "no signals"
    )


def set_signal(con, sid, status):
    with con:
        return con.execute("UPDATE signals SET status=? WHERE id=?", (status, sid)).rowcount == 1


def patterns(con, min_pages=2, as_json=False):
    rows = cards.bug_patterns(con, min_pages)
    if as_json:
        return json.dumps(rows, indent=1)
    return (
        "\n".join(
            [f"RECURRING PATTERNS (one kind of bug on {min_pages}+ pages; most pages first):"]
            + [cards.pattern_line(g) for g in rows]
        )
        if rows
        else f"no bug pattern on {min_pages}+ pages yet"
    )


def search(con, q):
    """Plain words, all required, stemmed ('date' finds 'dates'); `-word` excludes. Facts, bugs and the code map. When
    nothing matches all of 3+ words, the facts and bugs matching any 2 of them are shown, marked relaxed. Built here as an
    FTS query, so FTS operators typed in the terms (NEAR, AND, a leading -) can't change what is matched."""
    terms = [t for t in str(q).split() if t not in ("AND", "OR", "NOT", "NEAR") and re.search(r"\w", t)]
    pos, neg = [t for t in terms if not t.startswith("-")], [t[1:] for t in terms if t.startswith("-")]
    # '/api/zones', 'speed-limit', 'form.html': every word in a term counts; multi-word exclusions match as one phrase
    words = list(dict.fromkeys(w for t in pos for w in re.findall(r"\w+", t)))[:8]
    nots = [" ".join(ws) for t in neg if (ws := re.findall(r"\w+", t))]
    found = lambda groups: (
        _search(con, cards.fts_query(groups, nots)),
        _search_bugs(con, cards.fts_query(groups, nots)),
    )
    rows, bug_rows = found([words]) if words else ([], [])
    relaxed = not rows and not bug_rows and len(words) >= 3
    if relaxed:
        rows, bug_rows = found(list(itertools.combinations(words, 2)))
    lines = [
        # with its id: a fact a card leaves out (another tenant's) is found here to forget
        f"{x['page']} [{x['kind']}] #{x['id']} {cards.scope_label(x['scope'])}{x['text']}"
        + (" *" if x["stale"] else "")
        for x in rows
    ]
    lines += [
        f"{x['page']} [bug:{x['status']}{' ' + x['jira_key'] if x['jira_key'] else ''}] {x['title']} | {x['hash']}"
        for x in bug_rows
    ]
    if relaxed and lines:
        lines.insert(0, f"(relaxed: nothing matched all of '{' '.join(words)}'; these match at least 2 of the words)")
    if words:  # the code map too (incl. backend endpoints no page calls, page '*')
        cond = " AND ".join(
            ["(label || ' ' || coalesce(value, '')) LIKE ? ESCAPE '\\'"] * len(pos)
            + ["(label || ' ' || coalesce(value, '')) NOT LIKE ? ESCAPE '\\'"] * len(neg)
        )
        like = lambda t: (
            "%" + t.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        )  # the term as typed
        esc = [like(t) for t in pos + neg]
        lines += [
            f"{x['page']} [code:{x['kind']}] {x['label']} = {x['value']}"
            for x in con.execute(
                f"SELECT page,kind,label,value FROM codemap WHERE {cond} ORDER BY page='*', kind='route' DESC, page LIMIT 10",
                esc,
            )
        ]
        lines += trace_memory.search_traces(con, pos, neg, words, nots, limit=5)
    return "\n".join(lines) or f"no facts match '{q}'"


STOP_WORDS = set(
    """the and for with without from into onto that this these those are was were been being have has had not
can could should would must will when then than but its it's their there here what which who how why all any each per via
also only just more most less such page pages field fields value values show shown shows user users click button new fix
fixed issue ticket story bug bugs test tests when after before while""".split()
)


_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9]*")
_CAMEL_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")
_PATH_WORDS = {"api", "http", "https", "www", "com"}  # in a path or URL they name no feature
OPEN_QUESTIONS = 10  # open questions ticket_context hands a plan


def terms(text, limit=12):
    """The words a lookup uses, the most said first (then in order): each name whole and in its parts
    ('SpeedZoneForm' -> speedzoneform, speed, zone, form; 'zone_limits' -> zone, limits; '/api/admin/stats' ->
    admin, stats), 3+ letters, no stop word; at most `limit`. A name's parts count once per time it is said."""
    counts = {}
    for tok in _WORD_RE.findall(str(text)):
        for w in dict.fromkeys([tok.lower()] + [p.lower() for p in _CAMEL_RE.findall(tok)]):
            if len(w) >= 3 and not w.isdigit() and w not in STOP_WORDS and w not in _PATH_WORDS:
                counts[w] = counts.get(w, 0) + 1
    return sorted(counts, key=lambda w: -counts[w])[:limit]  # sorted is stable: ties keep the text's order


def ticket_context(con, text, n=8):
    """What memory knows that a ticket's text points at: {terms, candidate_routes: [{route, name, why}], relevant_facts
    (each with its day and build, a page's newest first, `*` = from an older build), relevant_bugs (status kept)}.
    Routes the text names count most, then routes whose facts, bugs or code-map rows match its words (stemmed); capped,
    so a plan starts from a short list instead of every route and bug."""
    words = terms(text)
    names = {x["route"]: x["name"] or "" for x in con.execute("SELECT route, name FROM pages WHERE route != '*'")}
    # a route as the ticket names it: a path, a URL of the app, an SPA hash route; a sentence's full stop is no part
    said = re.findall(r"https?://[^\s<>()\[\]{}|'\"`]+|(?<![\w.:/])#!?/[\w/.-]*|(?<![\w.:/])/[\w#!/.-]+", str(text))
    named = {core.norm_route(m.rstrip(".,;:!?")) for m in said} & set(names)
    groups = list(itertools.combinations(words, 2)) if len(words) > 1 else [words] if words else []
    pairs = cards.fts_query(groups, []) if groups else None  # 2+ of the ticket's words; its one word if it has one
    facts, bug_rows = (_search(con, pairs), _search_bugs(con, pairs)) if pairs else ([], [])
    score, why = {}, {}
    shell_of = {m: s for s, (_, m) in codemap.module_bindings(con).items()}  # a module page counts for its shell route

    def add(route, points, reason):
        route = shell_of.get(route, route)
        if route in names:
            score[route] = score.get(route, 0) + points
            why.setdefault(route, [])
            if reason not in why[route]:
                why[route].append(reason)

    for r in named:
        add(r, 10, "named in the ticket")
    for f in facts:
        add(f["page"], 2, "facts")
    for b in bug_rows:
        add(b["page"], 2, "bugs")
    stems = {stem for t in words if (stem := t.rstrip("s"))}  # 'SSS' leaves no stem (found by audit)
    # found live: a page whose code map repeats one common word of the ticket in many rows outranked the page the
    # ticket was about: a word counts once for a page, however many of its rows hold it (a shell route's and its
    # module page's rows are one page's)
    for page, its_words in _code_words(con, stems, shell_of).items():
        add(page, len(its_words), "code map")
    ranked = sorted(score, key=lambda r: (-score[r], r))[:n]
    if words and ranked:  # on the routes the ticket points at, one of its words is enough
        one = cards.fts_query([[w] for w in words], [])
        top = sorted({p for r in ranked[:3] for p in codemap.page_group(con, r)})  # a shell route's module page too
        seen_f, seen_b = {f["id"] for f in facts}, {b["hash"] for b in bug_rows}
        facts += [x for x in _search(con, one, pages=top) if x["id"] not in seen_f]
        bug_rows += [x for x in _search_bugs(con, one, pages=top) if x["hash"] not in seen_b]
        # found by audit: the top routes' rows come before the cap, other pages' pair matches fill what is left
        mine = lambda x: x["page"] in top
        facts = [x for x in facts if mine(x)] + [x for x in facts if not mine(x)]
        bug_rows = [x for x in bug_rows if mine(x)] + [x for x in bug_rows if not mine(x)]
    # found live: two facts that said the opposite reached a planner with nothing to tell the newer one, and the plan
    # trusted the wrong one: a page's facts together, the newest first, each with its day and build
    shown = sorted(sorted(facts[:15], key=lambda x: x["ts"] or "", reverse=True), key=lambda x: x["page"])
    # the user's own app-wide facts hold on every page: they come along whatever the ticket's words
    seen = {x["id"] for x in shown}
    pinned = [
        x
        for x in con.execute(
            f"SELECT id,page,kind,text,ts,build,{core.scope_column(con, 'facts')},0 AS stale FROM facts "
            "WHERE page='*' AND pinned=1 ORDER BY ts DESC LIMIT 5"
        )
        if x["id"] not in seen
    ]
    keys = {k.upper() for k in re.findall(r"\b[A-Z][A-Z0-9]+-\d+\b", str(text))}
    on = {p for r in ranked for p in codemap.page_group(con, r)}  # a decision or question on a candidate page
    stem_hits = lambda *texts: len({w.rstrip("s") for t in texts for w in core.norm(t or "").split()} & stems)
    decisions = [
        x
        for x in con.execute(
            f"SELECT text, answer, ticket, page, {core.scope_column(con, 'questions')} FROM questions "
            "WHERE status='resolved' ORDER BY last_seen DESC LIMIT 200"
        )
        if (x["ticket"] or "").upper() in keys or x["page"] in on or stem_hits(x["text"], x["answer"]) >= 2
    ][:10]
    open_questions = [
        f"#{x['id']} {x['page']}: {cards.scope_label(x['scope'])}{x['text']}"
        + (f" ({x['ticket']})" if x["ticket"] else "")
        for x in con.execute(
            f"SELECT id, text, ticket, page, {core.scope_column(con, 'questions')} FROM questions "
            "WHERE status='open' ORDER BY last_seen DESC LIMIT 200"
        )
        if (x["ticket"] or "").upper() in keys or x["page"] in on
    ][:OPEN_QUESTIONS]
    return {
        "terms": words,
        "patterns": [cards.pattern_line(g) for g in cards.bug_patterns(con)[:3]],
        "decisions": [
            f"{cards.scope_label(x['scope'])}{x['text']} → {x['answer'] or '(answered)'}"
            + (f" ({x['ticket']})" if x["ticket"] else "")
            for x in decisions
        ],
        "candidate_routes": [{"route": r, "name": names[r], "why": ", ".join(why[r])} for r in ranked],
        "relevant_facts": [  # with its id: a plan's memory_corrections names the fact the source contradicts
            f"{x['page']} [{x['kind']}] #{x['id']} {cards.scope_label(x['scope'])}{x['text']}"
            + (" *" if x["stale"] else "")
            + f" ({(x['ts'] or '')[:10] or 'no date'}, build {x['build'] or core.UNKNOWN})"
            for x in [*pinned, *shown]
        ],
        "relevant_bugs": [cards.bug_line(x, True) for x in bug_rows[:15]],
        "open_questions": open_questions,
    }


def _code_words(con, stems, shell_of):
    """{page: the stems its code-map rows hold}: a row's label and value split as core.norm splits them, each word
    without its trailing s (a module page's rows count for its shell route: shell_of). An empty stem matches nothing."""
    stems = {s for s in stems if s}
    if not stems:
        return {}
    words = "|".join(re.escape(s) for s in sorted(stems, key=len, reverse=True))
    pat = re.compile(rf"(?<![^\W_])({words})s*(?![^\W_])")  # on lowered text: core.norm's words, as they are split
    held: dict[str, set[str]] = {}
    for page, label, value in con.execute("SELECT page, label, coalesce(value, '') FROM codemap WHERE page != '*'"):
        if hit := set(pat.findall(f"{label} {value}".lower())):
            held.setdefault(shell_of.get(page, page), set()).update(hit)
    return held


def _stems(text):
    """Words of a symptom or title, crudely stemmed ('saves', 'saved', 'save' -> 'sav'), minus filler."""
    out = set()
    for w in core.norm(text).split():
        if len(w) < 3 or w in STOP_WORDS:
            continue
        for suffix in ("ing", "ed", "es", "s"):
            if w.endswith(suffix) and len(w) - len(suffix) >= 3:
                w = w[: -len(suffix)]
                break
        out.add(w[:-1] if w.endswith("e") and len(w) > 3 else w)
    return out


MATCH_ADVICE = {
    "INVALID": "the user marked it NOT A BUG: don't report it",
    "FIXED": "fixed before: if this is it, it's a regression: report its hash with a short draft",
}


# an error the browser reports, by its class or as uncaught: its message names the defect on whatever page throws it
THROWN_RE = re.compile(r"\b[A-Z]\w*(?:Error|Exception)\b|(?i:\buncaught\b|\bunhandled\b)")


def bug_matches(con, route, symptom, endpoint=None):
    """[(score, bug row)] best first: bugs on this page, on pages sharing its calls, sighted here, or recorded on the same
    endpoint, whose title and symptom share words with this symptom (any status). A symptom that quotes a thrown error
    is matched on every page: shared code throws it wherever it runs, and the code map links few of those pages (found
    live: one uncaught TypeError drafted three times in a run folder). Reads only."""
    page, words = core.norm_route(route), _stems(symptom)
    thrown = bool(THROWN_RE.search(str(symptom)))
    ep = codemap.api_ref(endpoint) if endpoint else ("", "")
    if codemap.is_multiplex_endpoint(ep[1]):  # `POST /graphql` is every call of a GraphQL app: only `#SaveNote` is one
        ep = ("", "")
    group = sorted(codemap.page_group(con, page))  # a shell route and its module page are one page
    near, on_page = set(group) | set(codemap.sharing_pages(con, page)), f"page IN ({','.join('?' * len(group))})"
    sighted = {h for (h,) in con.execute(f"SELECT hash FROM sightings WHERE {on_page}", group)}
    scored = []
    # only the bugs the test below can keep: a thrown error is matched on any page
    where, args = "", []
    if not thrown:
        where = (
            f" WHERE page IN ({','.join('?' * len(near))}) OR hash IN (SELECT hash FROM sightings WHERE {on_page})"
            + (" OR endpoint IS NOT NULL" if ep[1] else "")
        )
        args = [*sorted(near), *group]
    for x in con.execute(f"SELECT {bug_memory.BUG_COLS},endpoint FROM bugs{where} ORDER BY rowid", args):
        theirs = _stems(f"{x['title']} {x['symptom'] or ''}")
        shared = len(words & theirs)
        same_ep = bool(ep[1] and x["endpoint"] and codemap.same_call(cards.endpoint_ref(x["endpoint"]), ep))
        anywhere = (  # the same error: three words of it or more, and half of what this symptom says
            thrown
            and shared >= 3
            and 2 * shared >= len(words)
            and THROWN_RE.search(f"{x['title']} {x['symptom'] or ''}")
        )
        if not shared or not (same_ep or x["page"] in near or x["hash"] in sighted or anywhere):
            continue  # same words on a page that shares nothing with this one: another bug
        score = shared / len(words | theirs) + 0.5 * same_ep + 0.1 * (x["page"] in group)
        if score >= 0.5 or shared >= 2:
            scored.append((score, x))
    scored.sort(key=lambda t: -t[0])
    return scored


def bug_match(con, route, symptom, endpoint=None, limit=3, run_dir=None):
    """Likely duplicates of a bug about to be drafted (bug_matches, any status, so a NOT A BUG and a fixed one are named
    too). Candidates for the explorer to judge, never merged by themselves. The last line is the new bug's hash and, with
    run_dir (the live run's folder), the BUG-<n> its draft gets: the explorer asks before it films a bug, and needs
    nothing more to draft one (found by the perf review: a video, a `qa-mem hash` and a list of bugs/ each)."""

    scored = bug_matches(con, route, symptom, endpoint)
    new = f"NEW BUG (no match above is the same): hash {core.bug_hash(route, symptom)}"
    if run_dir:
        n = workspace.next_bug(run_dir)
        new += f"; its draft is {n} ({os.path.join(run_dir, 'bugs', n)}.md)"
    if not scored:
        return (
            "no likely duplicate on this page, the pages sharing its calls, or that endpoint: draft it as new\n" + new
        )
    return "\n".join(
        ["LIKELY DUPLICATES (judge each; the same bug = report a sighting with its hash, no new draft):"]
        + [
            f"- {x['hash']} {x['status']}"
            + (f" {x['jira_key']}" if x["jira_key"] else "")
            + f" [{x['severity'] or '?'}] "
            f"{x['page']} {core.short(x['title'], 80)}"
            + (f" | endpoint {x['endpoint']}" if x["endpoint"] else "")
            + f": {MATCH_ADVICE.get(x['status'], 'known: report a sighting with its hash')}"
            for _, x in scored[:limit]
        ]
        + [new]
    )


def questions(con, status="open"):
    rows = con.execute(
        "SELECT * FROM questions" + ("" if status == "all" else " WHERE status=?") + " ORDER BY last_seen DESC "
        "LIMIT 50",
        () if status == "all" else (status,),
    ).fetchall()
    return (
        "\n".join(
            f"#{x['id']} [{x['status']}] {x['page']}"
            + (f" ({x['ticket']})" if x["ticket"] else "")
            + f" {cards.scope_label(x['scope'])}{x['text']}"
            + (f" → {x['answer']}" if x["answer"] else "")
            for x in rows
        )
        or f"no {status} questions"
    )


def answer(con, qid, text, tenant=None):
    """Resolve question #qid with the user's answer (scrubbed): it shows as a DECISION on cards. `tenant`: the one
    tenant the answer holds for (ADR 0016); None keeps the question's own (a plan's), else every tenant. False: no
    such question."""
    scope = core.tenant(con, tenant)
    try:
        with con:
            n = con.execute(
                "UPDATE questions SET status='resolved', answer=?, last_seen=?, scope=coalesce(?, scope) WHERE id=?",
                (core.cap(scrub.redact(text)), core.now(), scope, qid),
            ).rowcount
    except sqlite3.IntegrityError:
        same = con.execute(
            "SELECT o.id FROM questions q JOIN questions o ON o.page=q.page AND o.text=q.text AND o.scope=? WHERE q.id=?",
            (scope, qid),
        ).fetchone()
        raise core.BadInput(
            f"answer: the same question for tenant {scope} is already #{same[0] if same else '?'}: answer that one"
        ) from None
    return n == 1


FACT_KINDS = ("rule", "flow", "api", "validation", "note")


def remember(con, route, kind, text, pin=True, source="user", tenant=None):
    """A fact the user states (scrubbed). Pinned by default: a new build doesn't make it stale and the per-page cap
    never drops it. route '*' is app-wide (shown on every card); `tenant`: the one tenant it holds for (ADR 0016), None
    every tenant. Returns the fact's id."""
    if kind not in FACT_KINDS:
        raise core.BadInput(f"remember: kind must be one of {', '.join(FACT_KINDS)}")
    page = "*" if route.strip() == "*" else core.norm_route(route)
    text, scope = core.cap(scrub.redact(text)), core.tenant(con, tenant)
    if not page or not text:
        raise core.BadInput("remember: give a route (or *), a kind and the fact")
    with con:
        if page != "*":
            con.execute("INSERT OR IGNORE INTO pages(route) VALUES(?)", (page,))
        con.execute(
            "INSERT INTO facts(page,kind,text,source,build,ts,stale,pinned,scope) VALUES(?,?,?,?,?,?,0,?,?) "
            "ON CONFLICT(page, kind, text, coalesce(scope, '')) DO UPDATE SET pinned=excluded.pinned, stale=0, "
            "ts=excluded.ts, source=excluded.source",
            (page, kind, text, source, core.meta(con, "build"), core.now(), int(pin), scope),
        )
    return con.execute(
        "SELECT id FROM facts WHERE page=? AND kind=? AND text=? AND scope IS ?", (page, kind, text, scope)
    ).fetchone()[0]


def forget_fact(con, fid):
    with con:
        row = con.execute("SELECT page, kind, text FROM facts WHERE id=?", (fid,)).fetchone()
        con.execute("DELETE FROM facts WHERE id=?", (fid,))
    return row


def forget_question(con, qid):
    """Remove question #qid with its answer (an approval that no longer holds, an answer stored before answers had a
    ticket). The row it was, or None."""
    with con:
        row = con.execute("SELECT page, text, answer FROM questions WHERE id=?", (qid,)).fetchone()
        con.execute("DELETE FROM questions WHERE id=?", (qid,))
    return row


FINDINGS = (  # (table, what the reply calls its rows): what runs found and tried, never what they learned of the app
    ("bugs", "bugs"),
    ("sightings", ""),
    ("coverage", "coverage rows"),
    ("signals", "signals"),
    ("blind_spots", "blind spots"),
    ("runs", "runs"),
)


def forget_findings(con):
    """`qa-mem forget findings`. Removes what runs found and tried (bugs in every status with
    their sightings, coverage, the signal baseline, blind spots, the run history) and keeps what they learned of the
    app (locators, facts, questions and decisions, pages, states, routes, the code map, persisted traces) and the
    signals the user ignored. The memory DB is copied to
    <name>-backup-<UTC time>.db beside it first, never over a file that is there. Returns (the copy's path, {what:
    rows removed}), or (None, {}) when memory holds no finding: then nothing is copied either."""
    left = lambda table: (
        f"SELECT 1 FROM {table}" + (" WHERE status != 'IGNORED'" if table == "signals" else "") + " LIMIT 1"
    )
    if not any(con.execute(left(table)).fetchone() for table, _ in FINDINGS):
        return None, {}
    backup = core.backup_db(con)
    removed = {}
    with con:
        for table, said in FINDINGS:
            # a signal the user ignored (signals ignore) is their decision, not a run's finding: it stays ignored
            keep = " WHERE status != 'IGNORED'" if table == "signals" else ""
            n = con.execute(f"DELETE FROM {table}{keep}").rowcount
            if said:
                removed[said] = n
    core.reclaim_space(con)
    return backup, removed


def forget_page(con, route, force=False):
    """Retire a page (a typo or a removed route): its facts, locators, coverage, states, transitions (to and from it),
    signals, observed endpoints, questions and the page; bugs stay as history.
    Refused while it has open bugs, unless force. Returns (removed, reason)."""
    page = core.norm_route(route)
    open_bugs = con.execute(
        "SELECT count(*) FROM bugs WHERE page=? AND status IN (?,?,?)", (page, *core.VISIBLE)
    ).fetchone()[0]
    if open_bugs and not force:
        return (
            False,
            f"{page} has {open_bugs} open bug(s); triage them first (qa-mem bug-status) or pass --force (bugs are kept)",
        )
    if not con.execute("SELECT 1 FROM pages WHERE route=?", (page,)).fetchone():
        return False, f"no page {page}"
    with con:
        for table in ("facts", "locators", "coverage", "page_states", "signals", "questions"):
            con.execute(f"DELETE FROM {table} WHERE page=?", (page,))
        con.execute("DELETE FROM transitions WHERE from_route=? OR to_route=?", (page, page))
        con.execute("DELETE FROM observed_endpoints WHERE route=?", (page,))
        con.execute("DELETE FROM blind_spots WHERE page=?", (page,))
        trace_memory.forget_page_traces(con, page)
        con.execute("DELETE FROM pages WHERE route=?", (page,))
    return True, f"forgot {page} (its bugs are kept)"


def _search(con, q, page=None, pages=None):
    """Facts matching the FTS query `q` (on `page`, or on one of `pages`); `stale` as the card marks it: a fact not
    pinned, on a page last verified on another build than the one deployed now (not `unknown`, not known from code
    only), is stale too."""
    deployed = core.meta(con, "build")
    on = [page] if page else list(pages or ())
    return con.execute(
        f"SELECT f.id,f.page,f.kind,f.text,f.ts,f.build,{core.scope_column(con, 'facts', 'f.')},f.stale OR (f.pinned=0 AND "
        "coalesce((SELECT build FROM pages WHERE route=f.page), ?) NOT IN (?, ?)) AS stale "
        "FROM facts_fts JOIN facts f ON f.id=facts_fts.rowid "
        "WHERE facts_fts MATCH ?"
        + (f" AND f.page IN ({','.join('?' * len(on))})" if on else "")
        + " ORDER BY rank LIMIT 20",
        (deployed, deployed, core.UNKNOWN, q, *on),
    ).fetchall()


def _search_bugs(con, q, pages=None):
    """Bugs matching the FTS query `q` (on one of `pages`)."""
    cols = ",".join(f"b.{c}" for c in bug_memory.BUG_COLS.split(","))  # bugs_fts has columns of the same names
    on = list(pages or ())
    return con.execute(
        f"SELECT {cols} FROM bugs_fts JOIN bugs b ON b.rowid=bugs_fts.rowid WHERE bugs_fts MATCH ?"
        + (f" AND b.page IN ({','.join('?' * len(on))})" if on else "")
        + " ORDER BY rank LIMIT 15",
        (q, *on),
    ).fetchall()


DONE_STATUSES = jira.DONE_STATUSES
REJECTED_RESOLUTIONS = jira.REJECTED_RESOLUTIONS
FIXED_RESOLUTIONS = jira.FIXED_RESOLUTIONS
_spelled = jira.spelled
REJECTED = jira.REJECTED
REJECTION_WORDS = jira.REJECTION_WORDS
_says_rejected = jira.says_rejected
FIXED = jira.FIXED


def _jira_str(v):
    return str(v.get("name") or v.get("value") or "") if isinstance(v, dict) else str(v or "")


BUG_SYNC_WORKERS = 6


def _view_resolution(key):
    """A single Done item's resolution via read-only `acli jira workitem view` (acli rejects `resolution` on `search`):
    '' when it has none, None when it couldn't be read (no acli, auth, timeout, odd output)."""
    import subprocess

    acli = jira.acli_path()
    if not acli:
        return None
    try:
        r = jira.acli_run([acli, "jira", "workitem", "view", key, "--fields", "resolution", "--json"], timeout=20)
        if r.returncode != 0:
            return None
        data = json.loads(r.stdout)
        if not isinstance(data, dict):
            return None
        fields = f if isinstance(f := data.get("fields"), dict) else {}
        return _jira_str(fields.get("resolution")).strip()
    except (OSError, subprocess.TimeoutExpired, ValueError, RecursionError):
        return None


def stale_unverified(con: sqlite3.Connection, build: str) -> None:
    """A fact that is not pinned, on a page no run gave a build (or `unknown`: none could read it), or on `*`, is stale
    once `build` is not its own, and current again when it is: no page row carries its build."""
    nowhere = "page NOT IN (SELECT route FROM pages WHERE build IS NOT NULL AND build != ?)"
    con.execute(
        f"UPDATE facts SET stale=1 WHERE pinned=0 AND build IS NOT NULL AND build NOT IN (?, ?) AND {nowhere}",
        (build, core.UNKNOWN, core.UNKNOWN),
    )
    con.execute(f"UPDATE facts SET stale=0 WHERE build=? AND {nowhere}", (build, core.UNKNOWN))


def set_build(con: sqlite3.Connection, build: str) -> None:
    """`build` is the deployed build: what pages of other builds verified is stale (the user's pinned facts stay), and
    what this build verified is current again (a corrected build: stale 1.44 then stale 1.43). _store does the same per
    page when a run reports a new build."""
    with con:
        core.set_meta(con, "build", build)
        core.set_meta(con, "build_ts", core.now())
        for table in ("facts", "locators"):
            con.execute(
                f"UPDATE {table} SET stale=1 WHERE page IN (SELECT route FROM pages WHERE build!=?)"
                + (" AND pinned=0" if table == "facts" else ""),
                (build,),
            )
            con.execute(
                f"UPDATE {table} SET stale=0 WHERE build=? AND page IN (SELECT route FROM pages WHERE build=?)",
                (build, build),
            )
        stale_unverified(con, build)


def bug_sync(con, data):
    """Sync FILED bugs with read-only Jira search JSON: Done with a fixed resolution (or none, in a known done status)
    -> FIXED; any other resolution, a rejected status, or a status of the team's own with no resolution -> triage."""
    if isinstance(data, dict):
        data = next((data[k] for k in ("issues", "workItems", "values") if isinstance(data.get(k), list)), None)
    if not isinstance(data, list):
        raise core.BadInput("bug-sync: expected a list of Jira items (or an object with issues / workItems / values)")
    filed = {}
    for r in bug_memory.filed(con):
        filed.setdefault(r["jira_key"].upper(), []).append(r)
    if not filed:
        return "no FILED bugs with a Jira key to sync"
    fixed, triage, unread, unchanged = [], [], [], 0
    done_items = []  # (key, st_name, has_res, inline_res) in input order, before the write lock
    keys_needing_view = []
    seen_view = set()
    for it in data:
        if not isinstance(it, dict):
            continue
        key = str(it.get("key") or "").strip().upper()
        if key not in filed:
            continue
        fields = f if isinstance(f := it.get("fields"), dict) else {}
        st_obj = fields.get("status") if fields.get("status") is not None else it.get("status")
        st_name = _jira_str(st_obj).strip()
        cat = st_obj.get("statusCategory") if isinstance(st_obj, dict) else None
        cat_key = str((cat.get("key") or cat.get("name") or "") if isinstance(cat, dict) else "").strip().lower()
        # as jira.classify_jira_state reads it: a rejected status with no category is closed too
        is_done = cat_key == "done" or st_name.lower() in DONE_STATUSES or (not cat_key and _says_rejected(st_name))
        if not is_done:
            unchanged += len(filed[key])
            continue
        has_res = "resolution" in fields or "resolution" in it
        res_obj = fields.get("resolution") if "resolution" in fields else it.get("resolution")
        inline_res = _jira_str(res_obj).strip() if has_res else None
        if not has_res and key not in seen_view:
            seen_view.add(key)
            keys_needing_view.append(key)
        done_items.append((key, st_name, has_res, inline_res))
    if len(keys_needing_view) > 1:
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=min(BUG_SYNC_WORKERS, len(keys_needing_view))) as pool:
            viewed = dict(zip(keys_needing_view, pool.map(_view_resolution, keys_needing_view), strict=True))
    elif len(keys_needing_view) == 1:
        viewed = {keys_needing_view[0]: _view_resolution(keys_needing_view[0])}
    else:
        viewed = {}
    closed = []  # (key, status, resolution) of each done item, read before the write lock (acli takes up to 20 s)
    for key, st_name, has_res, inline_res in done_items:
        res_name = inline_res if has_res else viewed[key]
        if res_name is None:  # unknown is not 'Fixed': a Won't Do must not become FIXED because acli failed
            unread.append(key)
            continue
        closed.append((key, st_name, res_name))
    with con:
        for key, st_name, res_name in closed:
            # a status that says rejected is no fix, whatever resolution the workflow sets on closing (Done, often)
            how = st_name if _says_rejected(st_name) else res_name or st_name
            if _says_rejected(how):
                for b in filed[key]:
                    triage.append(
                        f"- {b['hash']} {key} ({b['page']}) closed as {how} -> qa-mem bug-status {b['hash']} INVALID"
                    )
                continue
            # a resolution of the team's own, or none in a status of the team's own: fixed or rejected? the user says
            if not (_spelled(res_name) in FIXED if res_name else st_name.lower() in DONE_STATUSES):
                said = res_name or f"{st_name} with no resolution"
                for b in filed[key]:
                    triage.append(
                        f"- {b['hash']} {key} ({b['page']}) closed as {said} -> "
                        f"qa-mem bug-status {b['hash']} FIXED {key}, or qa-mem bug-status {b['hash']} INVALID"
                    )
                continue
            for b in filed[key]:
                bug_memory.mark_fixed(con, b["hash"])
                fixed.append(f"- {b['hash']} {key} -> FIXED ({b['page']}): {core.short(b['title'], 80)}")
    out = []
    if fixed:
        out += [f"Marked FIXED ({len(fixed)}; ready for regression re-check):"] + fixed
    if triage:
        out += [f"Needs triage ({len(triage)}; closed with no word read as a fix; you decide):"] + triage
    if unread:
        out.append(
            f"Left FILED, couldn't read the resolution of {', '.join(unread)} (check acli: `acli jira auth status`)"
        )
    if not fixed and not triage:
        out.append(f"bug-sync: 0 changes ({unchanged} still open)")
    elif unchanged:
        out.append(f"{unchanged} filed bug(s) still open")
    return "\n".join(out)
