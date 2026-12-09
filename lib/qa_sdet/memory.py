"""Readers and the user's writes over the memory DB: `search`, `bugs`, `patterns`, `bug-match`, a ticket's
context, questions, facts, the signal baseline, `bug-status` and `bug-sync`."""

from __future__ import annotations

import itertools
import json
import os
import re
import sqlite3

from . import bug_memory, cards, codemap, core, scrub, trace_memory, workspace

# jira (with subprocess and shutil) loads in bug-sync, its one reader here: `questions`, `search` and `card` paid for it
# (#207)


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
fixed issue ticket story bug bugs test tests when after before while redacted""".split()  # redacted: scrub's mask
)


_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9]*")
_CAMEL_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")
_PATH_WORDS = {"api", "http", "https", "www", "com"}  # in a path or URL they name no feature
OPEN_QUESTIONS = 10  # open questions ticket_context hands a plan
# what else ticket_context hands a plan, at most: its candidate routes, facts and bugs, the user's pinned app-wide
# facts, decisions and patterns; and the words it looks up with (terms)
CANDIDATES, FACTS, BUGS, PINNED, DECISIONS, PATTERNS, TERMS = 8, 15, 15, 5, 10, 3, 12


def terms(text, limit=TERMS):
    """The words a lookup uses, the most said first (then in order): each name whole and in its parts
    ('SpeedZoneForm' -> speedzoneform, speed, zone, form; 'zone_limits' -> zone, limits; '/api/admin/stats' ->
    admin, stats), 3+ letters, no stop word; at most `limit`. A name's parts count once per time it is said."""
    counts = {}
    for tok in _WORD_RE.findall(str(text)):
        for w in dict.fromkeys([tok.lower()] + [p.lower() for p in _CAMEL_RE.findall(tok)]):
            if len(w) >= 3 and not w.isdigit() and w not in STOP_WORDS and w not in _PATH_WORDS:
                counts[w] = counts.get(w, 0) + 1
    return sorted(counts, key=lambda w: -counts[w])[:limit]  # sorted is stable: ties keep the text's order


def ticket_context(con, text, n=CANDIDATES):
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
    shown = sorted(sorted(facts[:FACTS], key=lambda x: x["ts"] or "", reverse=True), key=lambda x: x["page"])
    # the user's own app-wide facts hold on every page: they come along whatever the ticket's words
    seen = {x["id"] for x in shown}
    pinned = [
        x
        for x in con.execute(
            f"SELECT id,page,kind,text,ts,build,{core.scope_column(con, 'facts')},0 AS stale FROM facts "
            "WHERE page='*' AND pinned=1 ORDER BY ts DESC LIMIT ?",
            (PINNED,),
        )
        if x["id"] not in seen
    ]
    keys = set(re.findall(rf"\b{workspace.KEY_RE.pattern}\b", str(text), re.ASCII))
    on = {p for r in ranked for p in codemap.page_group(con, r)}  # a decision or question on a candidate page
    stem_hits = lambda *texts: len({w.rstrip("s") for t in texts for w in core.norm(t or "").split()} & stems)
    decisions = [
        x
        for x in con.execute(
            f"SELECT text, answer, ticket, page, {core.scope_column(con, 'questions')} FROM questions "
            "WHERE status='resolved' ORDER BY last_seen DESC LIMIT 200"
        )
        if (x["ticket"] or "").upper() in keys or x["page"] in on or stem_hits(x["text"], x["answer"]) >= 2
    ][:DECISIONS]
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
        "patterns": [cards.pattern_line(g) for g in cards.bug_patterns(con)[:PATTERNS]],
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
        "relevant_bugs": [cards.bug_line(x, True) for x in bug_rows[:BUGS]],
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
    # the hash `qa-mem hash` and ingest give: the route normalised, the symptom scrubbed and capped (found by the code
    # audit: a record page's draft carried a hash memory never stored), another page's own hash its own (#182)
    new_hash = bug_memory.new_hash(con, core.norm_route(route), core.cap(scrub.redact(symptom)))
    new = f"NEW BUG (no match above is the same): hash {new_hash}"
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
    ans = core.cap(scrub.redact(text))
    if not ans:
        raise core.BadInput("answer: give a non-empty answer")
    scope = core.tenant(con, tenant)
    try:
        with con:
            n = con.execute(
                "UPDATE questions SET status='resolved', answer=?, last_seen=?, scope=coalesce(?, scope) WHERE id=?",
                (ans, core.now(), scope, qid),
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
            "build=excluded.build, ts=excluded.ts, source=excluded.source",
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
    if not con.execute("SELECT 1 FROM pages WHERE route=?", (page,)).fetchone():
        return False, f"no page {page}"
    open_bugs = con.execute(
        "SELECT count(*) FROM bugs WHERE page=? AND status IN (?,?,?)", (page, *core.VISIBLE)
    ).fetchone()[0]
    if open_bugs and not force:
        return (
            False,
            f"{page} has {open_bugs} open bug(s); triage them first (qa-mem bug-status) or pass --force (bugs are kept)",
        )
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
    pinned and not seen on the build deployed now, on a page last verified on another build than that one (not
    `unknown`, not known from code only), is stale too."""
    deployed = core.meta(con, "build")
    on = [page] if page else list(pages or ())
    return con.execute(
        f"SELECT f.id,f.page,f.kind,f.text,f.ts,f.build,{core.scope_column(con, 'facts', 'f.')},f.stale OR (f.pinned=0 AND "
        "f.build IS NOT ? AND coalesce((SELECT build FROM pages WHERE route=f.page), ?) NOT IN (?, ?)) AS stale "
        "FROM facts_fts JOIN facts f ON f.id=facts_fts.rowid "
        "WHERE facts_fts MATCH ?"
        + (f" AND f.page IN ({','.join('?' * len(on))})" if on else "")
        + " ORDER BY rank LIMIT 20",
        (deployed, deployed, deployed, core.UNKNOWN, q, *on),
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


BUG_SYNC_WORKERS = 6


def _view_resolution(acli, key):
    """A done item's resolution, read with jira's view (acli rejects `resolution` on `search`): '' when it has none,
    None when it couldn't be read (acli failed or timed out, an error reply even on exit 0, odd output)."""
    from . import jira

    data, err = jira.view_workitem(acli, key, "resolution", timeout=20)
    if err:
        return None
    fields = f if isinstance(f := data.get("fields"), dict) else {}
    return jira.field_name(fields.get("resolution")).strip()


def _view_resolutions(keys):
    """{key: _view_resolution} of the done items a search gave no resolution, read at once and before the write lock
    (acli takes up to 20 s each); all None without acli."""
    from . import jira

    acli = jira.acli_path() if keys else None
    if not acli:
        return dict.fromkeys(keys)
    if len(keys) == 1:
        return {keys[0]: _view_resolution(acli, keys[0])}
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=min(BUG_SYNC_WORKERS, len(keys))) as pool:
        return dict(zip(keys, pool.map(_view_resolution, itertools.repeat(acli), keys), strict=True))


def stale_unverified(con: sqlite3.Connection, build: str) -> None:
    """A fact that is not pinned, on a page no run gave a build (or `unknown`: none could read it), or on `*`, is stale
    once `build` is not its own, and current again when it is: no page row carries its build. One remembered before
    memory knew any build has none of its own: the first build set makes it stale (found by the code audit: it stayed
    fresh for good)."""
    nowhere = "page NOT IN (SELECT route FROM pages WHERE build IS NOT NULL AND build != ?)"
    con.execute(
        f"UPDATE facts SET stale=1 WHERE pinned=0 AND (build IS NULL OR build NOT IN (?, ?)) AND {nowhere}",
        (build, core.UNKNOWN, core.UNKNOWN),
    )
    con.execute(f"UPDATE facts SET stale=0 WHERE build=? AND {nowhere}", (build, core.UNKNOWN))


def set_build(con: sqlite3.Connection, build: str) -> None:
    """`build` is the deployed build: what pages of other builds verified is stale (the user's pinned facts stay; what
    a spot-check saw on `build` too: it leaves its page's row on the older build, ADR 0021), and what this build
    verified is current again (a corrected build: stale 1.44 then stale 1.43). _store does the same per page when a
    run reports a new build."""
    with con:
        core.set_meta(con, "build", build)
        core.set_meta(con, "build_ts", core.now())
        for table in ("facts", "locators"):
            con.execute(
                f"UPDATE {table} SET stale=1 WHERE build IS NOT ? AND page IN (SELECT route FROM pages WHERE build!=?)"
                + (" AND pinned=0" if table == "facts" else ""),
                (build, build),
            )
            con.execute(
                f"UPDATE {table} SET stale=0 WHERE build=? AND page IN (SELECT route FROM pages WHERE build=?)",
                (build, build),
            )
        stale_unverified(con, build)


def bug_sync(con, data):
    """Sync FILED bugs with read-only Jira search JSON: Done with a fixed resolution (or none, in a known done status)
    -> FIXED; any other resolution, a rejected status, or a status of the team's own with no resolution -> triage. A
    FIXED or REGRESSED bug whose item is open again -> FILED (bug_memory.refile); while its item stays closed, it keeps
    its status. Jira's error JSON (acli can exit 0 with it) is an error, even beside an empty list."""
    from . import jira

    if soft := jira.search_error(data):
        raise core.BadInput(f"bug-sync: the Jira search returned an error ({soft})")
    if not jira.has_items(data):
        raise core.BadInput("bug-sync: expected a list of Jira items (or an object with issues / workItems / values)")
    filed, back = {}, {}
    for r in bug_memory.synced(con):
        (filed if r["status"] == "FILED" else back).setdefault(r["jira_key"].upper(), []).append(r)
    if not filed and not back:
        return "no FILED bugs with a Jira key to sync"
    fixed, triage, unread, unchanged, reopened = [], [], [], 0, []
    done_items = []  # (key, status, whether the search gave a resolution, the resolution) in input order
    answered = set()  # every key Jira's answer holds: an asked one it lacks is named, never passed over (#220)
    for it in jira.items(data):
        if not isinstance(it, dict):
            continue
        key = str(it.get("key") or "").strip().upper()
        answered.add(key)
        fields = f if isinstance(f := it.get("fields"), dict) else {}
        status = fields.get("status") if fields.get("status") is not None else it.get("status")
        lifecycle, st_name, cat_key, _ = jira.classify_jira_state(status)
        if not st_name and not cat_key:
            continue
        is_open = lifecycle == "open"
        if is_open and key in back:
            reopened += back[key]
        if key not in filed:
            continue
        if is_open:
            unchanged += len(filed[key])
            continue
        given = "resolution" in fields or "resolution" in it
        res = fields.get("resolution") if "resolution" in fields else it.get("resolution")
        done_items.append((key, status, given, res))
    viewed = _view_resolutions(list(dict.fromkeys(item[0] for item in done_items if not item[2])))
    closed = []  # (key, lifecycle, status, resolution) of each done item, read before the write lock
    for key, status, given, res in done_items:
        # unknown is not 'Fixed': a Won't Do must not become FIXED because acli failed or answered an error
        if not given and (res := viewed[key]) is None:
            unread.append(key)
            continue
        lifecycle, st_name, _, res_name = jira.classify_jira_state(status, res)
        closed.append((key, lifecycle, st_name, res_name))
    with con:
        for b in reopened:
            bug_memory.refile(con, b["hash"])
        for key, lifecycle, st_name, res_name in closed:
            # a status that says rejected is no fix, whatever resolution the workflow sets on closing (Done, often)
            if lifecycle == "resolved_rejected":
                how = st_name if jira.says_rejected(st_name) else res_name
                for b in filed[key]:
                    triage.append(
                        f"- {b['hash']} {key} ({b['page']}) closed as {how} -> qa-mem bug-status {b['hash']} INVALID"
                    )
                continue
            # a resolution of the team's own, or none in a status of the team's own: fixed or rejected? the user says
            if lifecycle == "resolved_other":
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
    if reopened:
        out += [f"Filed again ({len(reopened)}; open in Jira again):"] + [
            f"- {b['hash']} {b['jira_key'].upper()} {b['status']} -> FILED ({b['page']}): {core.short(b['title'], 80)}"
            for b in reopened
        ]
    if fixed:
        out += [f"Marked FIXED ({len(fixed)}; ready for regression re-check):"] + fixed
    if triage:
        out += [f"Needs triage ({len(triage)}; closed with no word read as a fix; you decide):"] + triage
    if unread:
        out.append(
            f"Left FILED, couldn't read the resolution of {', '.join(unread)} (check acli: `acli jira auth status`)"
        )
    if not fixed and not triage and not reopened:
        out.append(f"bug-sync: 0 changes ({unchanged} still open)")
    elif unchanged:
        out.append(f"{unchanged} filed bug(s) still open")
    missing = [
        f"- {key}: {b['hash']} {b['status']} ({b['page']})"
        for key in sorted({**filed, **back}.keys() - answered)
        for b in filed.get(key, []) + back.get(key, [])
    ]
    if missing:
        out += [
            "Not in Jira's answer (moved, deleted or hidden, or the search was cut short; left as they are):"
        ] + missing
    return "\n".join(out)
