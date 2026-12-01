"""`qa-mem crawl` and `qa-mem discover`: the read-only map passes (qa-init --crawl, qa-explore --discover), run by the
coordinator in one Bash call. Python drives playwright-cli as page-start does: no agent, and no model retypes a
locator. Page text never steers it: a page only answers which locators exist and which links it holds, and every link is
checked against allowedHosts before it is followed."""

import json
import re
import subprocess
import sys
import time
from collections import Counter, deque
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from . import cards, codemap, core, ops, probe, session

GOTO_SECONDS, EVAL_SECONDS = 60, 30
MAX_FRAMES = 5  # shown iframes checked per route, by index
CHUNK = 200  # locators per eval: keeps one argument far below Linux's 128 KB limit
FAILS_IN_A_ROW = 3  # pages that fail to load or answer in a row end the run: the app or the browser is down
NOTES_CAP = 1500
# eval inside a frame, cross-origin too. Only a frame that is shown: an app shell keeps every module's iframe mounted
# and hides all but one, and a hidden module's elements are not this page's
FRAME = "iframe:visible >> nth={} >> internal:control=enter-frame >> :root"
FRAME_EL = "iframe:visible >> nth={}"  # the iframe element FRAME enters, in the page that holds it
FRAME_ID_JS = "el => JSON.stringify([el.id, el.getAttribute('name') || ''])"
SKIP_LINK_RE = core.SKIP_LINK_RE
NONE_MATCHED = 5  # checkable locators of a route none of which matched: it may be a 'not found' page that answers 200
SECOND_LOOK = 2  # seconds before a page that matched none is read once more: a shell mounts its frame after the load
SEVERAL = "[several] "  # starts the saved name of a locator more than one element matches: narrow it before acting

# ---------- locators: the documented forms (references/code-map.md), and the ones tests commonly write, as DOM checks ----------
_STR = r"""'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*\""""
_BY = "getByTestId|getByRole|getByLabel|getByText|getByTitle|getByPlaceholder|getByAltText|locator"
_CALL_RE = re.compile(rf"(?:[A-Za-z_$][\w$]*\.)*({_BY})\(\s*({_STR})\s*(?:,\s*\{{(.*)\}}\s*)?\)", re.S)
# a test id by a pattern: getByTestId(/^row-\d+$/i)
_TESTID_RE = re.compile(r"(?:[A-Za-z_$][\w$]*\.)*getByTestId\(\s*/((?:[^/\\\n]|\\.)+)/([dgimsuy]*)\s*\)")
_ATTR = {"getByTitle": "title", "getByPlaceholder": "placeholder", "getByAltText": "alt"}
_OPT_RE = re.compile(rf"\s*(name|exact)\s*:\s*({_STR}|true|false)\s*,?\s*", re.S)


def _js_str(token):
    """The value of a quoted JS string token."""
    return re.sub(
        r"\\(u[0-9a-fA-F]{4}|.)",
        lambda m: (
            chr(int(m.group(1)[1:], 16)) if len(m.group(1)) == 5 else {"n": "\n", "t": "\t"}.get(m.group(1), m.group(1))
        ),
        token[1:-1],
        flags=re.S,
    )


def _options(body):
    """{name|exact: token} of a locator's options object, or None when it holds anything else (a regex, `checked`, …)."""
    opts, pos, body = {}, 0, (body or "").strip()
    while pos < len(body):
        m = _OPT_RE.match(body, pos)
        if not m or m.group(1) in opts:
            return None
        opts[m.group(1)] = m.group(2)
        pos = m.end()
    return opts


def parse_locator(text):
    """The DOM-check spec of a code-map locator, or None when it can't be checked here (reported as unchecked, never
    as missing): ["testid", id] | ["testidre", pattern, flags] | ["role", role, name or None, exact] |
    ["label", text, exact] | ["text", text, exact] | ["attr", title|placeholder|alt, text, exact] | ["css", selector]
    (bare, or in `locator('…')`)."""
    t = str(text or "").strip()
    by_pattern = _TESTID_RE.fullmatch(t)
    if by_pattern:
        return ["testidre", by_pattern.group(1), by_pattern.group(2)]
    m = _CALL_RE.fullmatch(t)
    if m:
        kind, arg, opts = m.group(1), _js_str(m.group(2)), _options(m.group(3))
        if (
            opts is None
            or opts.get("exact", "false") not in ("true", "false")
            or ("name" in opts and opts["name"] in ("true", "false"))
        ):
            return None
        exact = opts.get("exact") == "true"
        if kind in ("getByTestId", "locator"):
            return [("testid" if kind == "getByTestId" else "css"), arg] if not opts else None
        if kind == "getByText":
            return ["text", arg, exact] if "name" not in opts else None
        if kind in _ATTR:
            return ["attr", _ATTR[kind], arg, exact] if "name" not in opts else None
        if kind == "getByLabel":
            return ["label", arg, exact] if "name" not in opts else None
        name = _js_str(opts["name"]) if "name" in opts else None
        return ["role", arg, name, exact] if re.fullmatch(r"[a-z]+", arg) else None  # the role goes into a selector
    if not t or "getBy" in t or "`" in t or re.match(r"[\w$.]+\s*\(", t):  # another method, a chain, a template
        return None
    return ["css", t]


# Text matches as Playwright's do: whitespace collapsed, case-insensitive substring; exact = whole and case-sensitive.
# The accessible name is approximate (aria-label, aria-labelledby, label, button value, alt, text, title, placeholder):
# a miss only leaves a locator unconfirmed. A role matches only an element assistive technology sees, as getByRole
# does (not under aria-hidden, not display:none or visibility:hidden; an option goes by its select: it has no box of
# its own while the list is closed); test ids, labels and CSS match by presence, as their Playwright forms do.
# Every match is counted: a locator more than one element answers to (a control each row repeats, an id two components
# share) is reported in `many`, and `counts` holds each one's number (`run-cases` reads it). A label and an aria-label
# on one control are one match. A text matches the innermost elements that hold it, as getByText does; a title, a
# placeholder and an alt text by their attribute; a test id by a pattern against every id on the page.
# Polls up to ~4 s until every locator is found or the count stops moving.
CHECK_BODY = r"""const spec = __SPEC__;
const norm = s => String(s == null ? '' : s).replace(/\s+/g, ' ').trim();
const match = (got, want, exact) => exact ? norm(got) === norm(want) : norm(got).toLowerCase().includes(norm(want).toLowerCase());
const IMPLICIT = {button: 'button, input[type=button], input[type=submit], input[type=reset], input[type=image], summary',
  link: 'a[href], area[href]', checkbox: 'input[type=checkbox]', radio: 'input[type=radio]', heading: 'h1, h2, h3, h4, h5, h6',
  textbox: 'input:not([type]), input[type=text], input[type=email], input[type=tel], input[type=url], textarea', searchbox: 'input[type=search]:not([list])',
  combobox: 'select:not([multiple]), input[list]', listbox: 'select[multiple]', option: 'option', spinbutton: 'input[type=number]',
  slider: 'input[type=range]', img: 'img[alt]', dialog: 'dialog', table: 'table', row: 'tr', navigation: 'nav'};
const text = el => el ? el.textContent : '';
const box = el => el.closest('select') || el;
const shown = el => !el.closest('[aria-hidden=true]')
  && (el.checkVisibility ? box(el).checkVisibility({checkVisibilityCSS: true, visibilityProperty: true}) : box(el).getClientRects().length > 0);
const accName = el => norm(el.getAttribute('aria-label'))
  || norm((el.getAttribute('aria-labelledby') || '').split(/\s+/).map(id => text(d.getElementById(id))).join(' '))
  || norm([...(el.labels || [])].map(text).join(' '))
  || (el.tagName === 'INPUT' && /^(submit|button|reset)$/.test(el.type) ? norm(el.value) : '') || norm(el.getAttribute('alt'))
  || (/^(INPUT|SELECT|TEXTAREA)$/.test(el.tagName) ? '' : norm(el.textContent)) || norm(el.getAttribute('title'))
  || norm(el.getAttribute('placeholder'));
const check = () => {
  const ids = new Map();
  for (const el of d.querySelectorAll('[data-testid], [data-test], [data-cy]'))
    for (const v of new Set(['data-testid', 'data-test', 'data-cy'].map(a => el.getAttribute(a)))) ids.set(v, (ids.get(v) || 0) + 1);
  const said = new Map(), skip = el => /^(SCRIPT|STYLE|NOSCRIPT)$/.test(el.tagName);  // getByText reads no script's text
  const shownText = el => { if (!said.has(el)) said.set(el, [...el.childNodes].map(c => c.nodeType === 3 ? c.data
    : c.nodeType === 1 && !skip(c) ? shownText(c) : '').join('')); return said.get(el); };
  const inner = (el, has, hit) => { if (!has(shownText(el))) return 0;
    const n = [...el.children].filter(c => !skip(c)).reduce((k, c) => k + inner(c, has, hit), 0);
    return n || (hit(shownText(el)) ? 1 : 0); };
  const byText = (want, exact) => d.body ? inner(d.body, t => exact ? norm(t).includes(norm(want)) : match(t, want, false), t => match(t, want, exact)) : 0;
  const byPattern = (src, flags) => { const re = new RegExp(src, flags.replace(/[gy]/g, ''));
    return [...ids].reduce((n, [id, k]) => n + (id != null && re.test(id) ? k : 0), 0); };
  const count = s => s[0] === 'testid' ? (ids.get(s[1]) || 0)
    : s[0] === 'testidre' ? byPattern(s[1], s[2])
    : s[0] === 'text' ? byText(s[1], s[2])
    : s[0] === 'attr' ? [...d.querySelectorAll('[' + s[1] + ']')].filter(el => match(el.getAttribute(s[1]), s[2], s[3])).length
    : s[0] === 'label' ? new Set([...[...d.querySelectorAll('label')].filter(l => match(l.textContent, s[1], s[2])).map(l => l.control || l),
      ...[...d.querySelectorAll('[aria-label]')].filter(el => match(el.getAttribute('aria-label'), s[1], s[2]))]).size
    : s[0] === 'role' ? [...d.querySelectorAll('[role~="' + s[1] + '"]' + (IMPLICIT[s[1]] ? ', ' + IMPLICIT[s[1]] : ''))]
      .filter(el => { const own = el.getAttribute('role'); return (!own || own.split(/\s+/)[0] === s[1]) && shown(el) && (s[2] === null || match(accName(el), s[2], s[3])); }).length
    : d.querySelectorAll(s[1]).length;
  const found = [], invalid = [], many = [], counts = [];
  spec.forEach((s, i) => { try { const n = count(s); counts[i] = n; if (n) found.push(i); if (n > 1) many.push(i); } catch (e) { invalid.push(i); } });
  return {found, invalid, many, counts};
};
let r = check();
"""
CHECK_POLL = r"""for (let t = 0, same = 0; t < 13 && same < 4 && r.found.length + r.invalid.length < spec.length; t++) {
  await new Promise(ok => setTimeout(ok, 300));
  const next = check();
  same = next.found.length === r.found.length ? same + 1 : 0;
  r = next;
}
"""


def check_js(spec, frame=False, poll=True):
    """One eval that reports which of `spec` exist: the specs enter only as JSON data. The top document's also returns
    its iframe count and page state (sign-in, host, HTTP status); a frame's runs on FRAME's element. poll=False: one
    read, no wait for a locator to appear (run-cases polls its count checks itself)."""
    body = CHECK_BODY.replace("__SPEC__", json.dumps(spec)) + (CHECK_POLL if poll else "")
    if frame:
        return f"async el => {{ const d = el.ownerDocument; {body} return JSON.stringify(r); }}"
    return (
        f"(async () => {{ const d = document; {body} return JSON.stringify({{...r, frames: "
        f"d.querySelectorAll('iframe').length, ...{session.PAGE_STATE_JS}}}); }})()"
    )


# The harvester of references/playwright-cli-tips.md ("Map the page's states and links"), verbatim: tests/test_docs.py
# pins the two together. A link is its path, plus its hash when the hash is a route (#/zones, #!/zones): an app routed
# by the hash is many pages at one path. A plain anchor (#top) is the page itself. A state is an element with an ARIA
# state, or a shown button named like an opener and not like one that acts at once: a write, an import, a command to
# a device (found live: an app whose dialogs open from plain buttons gave 0 to 2 states a page). Such a button's kind
# is `button-by-word`, a guess, and the buttons that share one test id are one state (found live: status chips with
# one test id were 7 of a page's 9 hits).
HARVESTER_JS = """(() => { const out = {links: [], states: []}, seen = new Set();
  for (const a of document.querySelectorAll('a[href]')) { try { const u = new URL(a.href, location.href), t = (a.textContent || a.getAttribute('aria-label') || '').trim(),
      to = u.pathname + (u.hash.startsWith('#/') || u.hash.startsWith('#!/') ? u.hash.split('?')[0] : '');
    if (u.host === location.host && !/log[ _-]?(out|off)|sign[ _-]?(out|off)|end[ _-]?session|delete|remove/i.test(to + ' ' + t) && !seen.has(to)) { seen.add(to); out.links.push([to, t.slice(0, 40)]); } } catch (e) {} }
  for (const el of document.querySelectorAll('[role=tab], [aria-haspopup], [aria-expanded], [role=menuitem], details > summary')) { const t = (el.textContent || el.getAttribute('aria-label') || '').trim();
    if (!/log[ _-]?(out|off)|sign[ _-]?(out|off)|end[ _-]?session|delete|remove/i.test(t + ' ' + (el.getAttribute('aria-label') || ''))) out.states.push([el.getAttribute('role') || el.tagName.toLowerCase(), t.slice(0, 40)]); }
  const words = new Map();
  for (const el of document.querySelectorAll('button:not([role]):not([aria-haspopup]):not([aria-expanded]), [role=button]:not([aria-haspopup]):not([aria-expanded])')) {
    const t = (el.textContent || el.getAttribute('aria-label') || el.getAttribute('title') || '').trim(), id = el.getAttribute('data-testid') || '', name = (' ' + t + ' ' + id + ' ').replace(/[^a-zA-Z]+|(?<=[a-z])(?=[A-Z])/g, ' ');
    if (!el.disabled && (el.checkVisibility ? el.checkVisibility() : el.getClientRects().length) && / (create|add|new|edit|settings?|views?|filters?|more) /i.test(name)
      && !/log[ _-]?(out|off)|sign[ _-]?(out|off)|end[ _-]?session|delete|remove|save|send|export|upload|download|import|sync|deploy|publish|share|apply|reset|clear|submit|activate/i.test(name)) { const k = id ? 'id ' + id : 'text ' + t, g = words.get(k) || {label: t || id, id, n: 0}; g.n++; words.set(k, g); } }
  for (const g of words.values()) out.states.push(['button-by-word', (g.n > 1 && g.id ? g.id.slice(0, 33) + ' (x' + g.n + ')' : g.label).slice(0, 40)]);
  return JSON.stringify({links: out.links.slice(0, 40), states: out.states.slice(0, 40)}); })()"""
HARVEST_JS = (
    f"JSON.stringify({{...JSON.parse({HARVESTER_JS}), frames: document.querySelectorAll('iframe').length, "
    f"...{session.PAGE_STATE_JS}}})"
)
# run on FRAME's element: `document` and `location` are the frame's
FRAME_HARVEST_JS = f"el => JSON.stringify({{...JSON.parse({HARVESTER_JS}), host: location.host}})"


# ---------- the browser and the run file ----------
def pw(args, timeout):
    """(ok, output) of one `playwright-cli -s=qa` command: its stdout, or the error text."""
    try:
        r = subprocess.run(
            ["playwright-cli", "-s=qa", *args],
            env=session.pw_env(),
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, str(e)
    if r.returncode or (r.stdout or "").lstrip().startswith("### Error"):
        return False, (r.stderr or r.stdout or f"exited {r.returncode}").strip()
    return True, r.stdout or ""


def _parsed(out):
    v = session.unwrap_raw(out)
    v = session.unwrap_raw(v) if isinstance(v, str) else v  # --raw prints the JSON string, quoted or not
    return v if isinstance(v, dict) else None


def _notes(notes):
    """A run's notes within NOTES_CAP: what needs a look first (a page that matched none, failed or was left out), then
    the pages that matched; cut between two notes, with the count of the ones left out. Found live: a 28-page crawl's
    notes cut inside a page's line, a page that matched none past the cut."""
    matched = re.compile(r": \d+ of \d+ confirmed")
    look = [i for i, n in enumerate(notes) if "none matched" in n or not matched.search(n)]
    ordered = [notes[i] for i in look] + [n for i, n in enumerate(notes) if i not in set(look)]
    kept: list[str] = []
    for i, n in enumerate(ordered):
        rest = len(ordered) - i - 1
        if kept and len("; ".join([*kept, n])) + len(f"; +{rest} more" if rest else "") > NOTES_CAP:
            return "; ".join(kept) + f"; +{rest + 1} more"
        kept.append(n)
    return core.short("; ".join(kept), NOTES_CAP)


class _Run:
    """The run file, rewritten after every page so a run cut short keeps what it found."""

    def __init__(self, run, slug, target, cfg):
        self.file, self.notes = run / ".data" / f"run-{slug}.json", []
        self.doc = {
            "run_id": f"map-{slug}-{datetime.now(timezone.utc):%Y%m%d-%H%M}",
            "mode": "map",
            "target": target,
            "build": core.UNKNOWN,
            "status": "INCOMPLETE",
            "summary": "",
            "env": {"url": target, "browser": cfg.get("browser")},
            "notes": "",
            "pages": [],
        }

    def save(self, **fields):
        self.doc.update(fields, notes=_notes(self.notes))
        core.write(self.file, json.dumps(self.doc, indent=1) + "\n")


def _run_dir(run, what):
    run = Path(run).resolve()
    if not core.is_run_dir(run) or not (run / ".data").is_dir():
        raise core.BadInput(f"{what}: not a run folder (qa-out/<run>/ or <home>/runs/<run>/): {run}")
    return run


def _session(run, slug, url, cfg, hosts, walk, page_blocks):
    """Open the browser at url (page-start), run walk(rec) -> (status, fields), and finish on every path: save
    the browser signals, close it, write the final run file. A start page with an HTTP error blocks only when
    page_blocks (discover starts there; a crawl goes on to its routes)."""
    rec, opened = _Run(run, slug, url, cfg), False
    status, fields = "INCOMPLETE", {}
    try:
        started = session.start_at(cfg, hosts, url, settle=0)  # goto and evals that poll: no clicks
        opened = started["status"] == "ok" or started["block_scope"] == "page"
        rec.doc["build"] = started.get("build") or core.UNKNOWN
        if started["status"] != "ok" and (started["block_scope"] != "page" or page_blocks):
            status, fields = (
                "BLOCKED",
                {"block_scope": started["block_scope"], "stop_reason": "blocked", "summary": started["reason"]},
            )
        else:
            if started["status"] != "ok":
                rec.notes.append(f"start page {url}: {started['reason']}")
            status, fields = walk(rec)
    finally:
        if opened:
            for name, args in (("requests", ["requests", "--all"]), ("console", ["console", "error", "--all"])):
                ok, out = pw(args, EVAL_SECONDS)
                core.write(rec.file.with_name(f"{name}-{slug}.log"), out if ok else "")
            session.close_qa(session.pw_env())
        rec.save(status=status, **fields)
        from . import ingest

        # the skill runs this call in the background: the session's Stop hook reads a half-written run file, and no
        # hook reads the finished one before the reply counts what memory holds
        ingest.ingest_pending(rec.file.resolve())
    return rec


def _land(rec, cfg, hosts, where, state):
    """None when the page is a signed-in, allowed, loaded page; else ('blocked', fields) or ('skip', None)."""
    signed_in, status = session.page_signed_in(cfg, state)
    if not signed_in:
        return "blocked", {
            "block_scope": "session",
            "stop_reason": "blocked",
            "summary": "session expired, run /qa-sdet:qa-login",
        }
    host = str(state.get("host") or "")
    if not core.url_allowed(f"https://{host}/", hosts):
        rec.notes.append(f"{where}: landed on {core.short(host, 80)}, outside allowedHosts")
        return "skip", None
    if status >= 400:
        rec.notes.append(f"{where}: HTTP {status}")
        return "skip", None
    return None


def _check(idx, specs, target=None):
    """((found, invalid, first answer, many), None) of specs[idx] in the top document or a frame, or (None, error text).
    `many`: the found ones more than one element matches."""
    found, invalid, many, state = set(), set(), set(), {}
    for k in range(0, len(idx), CHUNK):
        part = idx[k : k + CHUNK]
        ok, out = pw(
            ["--raw", "eval", check_js([specs[i] for i in part], frame=bool(target))] + ([target] if target else []),
            EVAL_SECONDS,
        )
        r = _parsed(out) if ok else None
        if r is None:
            return None, out
        state = state or r
        pick = lambda key: {part[j] for j in r.get(key) or [] if isinstance(j, int) and 0 <= j < len(part)}  # noqa: B023 - called in this loop pass
        found, invalid, many = found | pick("found"), invalid | pick("invalid"), many | pick("many")
    return (found, invalid, state, many), None


def _frame_ident(f):
    """[id, name] of the nth shown iframe, read on the iframe element in the page that holds it ([] when it can't be
    read). From inside, a frame of another origin sees neither: its `frameElement` is null (found live: every framed
    locator of a crawl kept the frame's place)."""
    ok, out = pw(["--raw", "eval", FRAME_ID_JS, FRAME_EL.format(f)], EVAL_SECONDS)
    v = session.unwrap_raw(out) if ok else ""  # --raw prints the JSON string, quoted or not
    try:
        v = json.loads(v) if isinstance(v, str) else v
    except ValueError:
        v = None
    return [x for x in v[:2] if isinstance(x, str)] if isinstance(v, list) else []


def _in_frames(todo, specs, top, framed, note):
    """What the page holds of specs[todo], its shown iframes added to its top document's answer (`top`, from _check):
    (found, invalid, the frame each one found in a frame sits in as a locator names it, the found ones more than one
    element matches). `framed` are an app shell's module locators: only a frame confirms those, unless none is shown
    (the module is drawn in the page itself). `note` takes a frame's failure."""
    found, invalid, state, many = top
    frames = state.get("frames") if isinstance(state.get("frames"), int) else 0
    in_shell, found, entered = found & framed, found - framed, False  # the module's: its frame decides
    where, several = {}, many - framed
    for f in range(min(frames, MAX_FRAMES)):
        left = [i for i in todo if i not in found | invalid]
        if not left:
            break
        res, err = _check(left, specs, FRAME.format(f))
        if res is None:  # no such frame (hidden, or it went away) is no failure
            if "does not match any elements" not in err:
                note(f"frame {f} check failed ({core.short(' '.join(err.split()), 120)})")
            break
        if res[0]:  # one more call, only for a frame that holds something
            where.update(dict.fromkeys(res[0], core.frame_prefix(f, *_frame_ident(f))))
        found, invalid, several, entered = found | res[0], invalid | res[1], several | res[3], True
    if not entered:
        found, several = found | in_shell, several | (many & in_shell)
    return found, invalid, where, several


def _matched_none(todo, found, invalid, framed):
    """Whether a page, or the module an app shell mounts on it, holds none of NONE_MATCHED or more checkable locators:
    a 'not found' page, or one read before it drew its content."""
    live = [i for i in todo if i not in invalid]
    of_module = [i for i in live if i in framed]
    return (len(live) >= NONE_MATCHED and not found) or (len(of_module) >= NONE_MATCHED and not found & framed)


def _saved(locs, specs, found, where, several):
    """The run file's locators for what a page holds, each as it works from the page: one found in a frame matches
    nothing without the frame in front, and one more than one element matches is named so. Memory keeps a page's
    locators by name: a label two of them share (two dialogs' "Save button") gets its source file after it."""
    shared = {label for label, n in Counter(x[0] for x in locs).items() if n > 1}
    return [
        {
            "name": (SEVERAL if i in several else "")
            + locs[i][0]
            + (f" ({re.sub(r':[0-9]+$', '', str(locs[i][2] or ''))})" if locs[i][0] in shared else ""),
            # CSS alone goes into locator('…'); a locator that is a call already keeps it
            "locator": core.in_frame(
                locs[i][1], where[i], specs[i][0] == "css" and not _CALL_RE.fullmatch(locs[i][1].strip())
            )
            if i in where
            else locs[i][1],
        }
        for i in sorted(found)
    ]


def _summary(rec, n, **more):
    """Prints the pass's one JSON line (status, stop reason, build, run file, counts); the exit code is 1 when it ended
    BLOCKED."""
    d = rec.doc
    print(
        json.dumps(
            {
                "status": d["status"],
                "stop_reason": d.get("stop_reason"),
                "build": d["build"],
                "run_file": str(rec.file),
                **n,
                **more,
            }
        )
    )
    return 1 if d["status"] == "BLOCKED" else 0


# ---------- qa-mem crawl ----------
def page_locators(con, route):
    """(the route's code-map locators as [(label, value, file)], one per label and value; the DOM check of each, None
    for a form that can't be checked here; the indices of the ones an app shell's mounted module owns: only its frame
    confirms those)."""
    module = codemap.module_target(con, route)
    rows = [x for x in codemap.codemap_rows(con, route) if x["kind"] == "locator" and x["value"]]
    files = {}
    for x in rows:
        files.setdefault((x["label"], x["value"]), x["file"])
    home = None if module else codemap.shell_home(con, route)
    if home:  # the module sits at the shell's own path: the shell's rows are the ones from the menu's folder (found
        # live: a module's menu entry confirmed on the shell's left bar, which shows the same words)
        inside = lambda x: x["repo"] == home[0] and (not home[1] or (x["src"] or "").startswith(home[1] + "/"))
        own = {(x["label"], x["value"]) for x in rows if inside(x)}
    else:
        own = {(x["label"], x["value"]) for x in rows if x["page"] != module}  # the route's own rows: the shell's
    locs = [(label, value, file) for (label, value), file in files.items()]
    return (
        locs,
        [parse_locator(v) for _, v, _ in locs],
        {i for i, (label, value, _) in enumerate(locs) if (module or home) and (label, value) not in own},
    )


def _crawl_plan(con, routes, base):
    """(the routes to open, each with its code-map locators, their checks and which are the shown module's; the routes left
    out, with why). No routes given: every static one in the code map, sign-in and sign-out pages left out."""
    routes_given = bool(routes)
    if routes:
        bad = next(
            (r for r in routes if not core.norm_route(r).startswith(("/", "#")) or ":" in core.norm_route(r)), None
        )
        if bad is not None:
            raise core.BadInput(
                f"crawl: {bad!r} is not a static route (a path like /zones; a page with :id needs a record)"
            )
        routes = list(dict.fromkeys(core.norm_route(r) for r in routes))
    else:
        routes = [
            x[0]
            for x in con.execute(
                "SELECT DISTINCT page FROM codemap WHERE kind='route' AND area='frontend' AND page!='*' ORDER BY page"
            )
            if ":" not in x[0]
        ]
    # a sign-in page blocks the run and a sign-out page ends the session: only when the user names them
    # a module page is opened at its shell route, which shows it: as itself it may not load (found live: 404)
    shell = {m: s for s, (_, m) in sorted(codemap.module_bindings(con).items(), reverse=True)}
    routes = list(dict.fromkeys(shell.get(r, r) for r in routes))
    auth = (
        []
        if routes_given
        else [
            r
            for r in routes
            if probe.auth_segment(base + r, probe.PAGE_AUTH_SEGMENTS)
            or (
                "#" in r and probe.auth_segment(base + r.partition("#")[2].lstrip("!"), probe.PAGE_AUTH_SEGMENTS)
            )  # /#/login: discover's rule
            or SKIP_LINK_RE.search(r)
        ]
    )
    routes = [r for r in routes if r not in auth]
    plan, skipped = [], [f"{r}: sign-in or sign-out page, not opened" for r in auth]
    for route in routes:
        locs, specs, framed = page_locators(con, route)
        if any(specs):
            plan.append((route, locs, specs, framed))
        else:
            skipped.append(
                f"{route}: " + (f"{len(locs)} locators, none checkable here" if locs else "no locators in the code map")
            )
    return plan, skipped


def crawl(con, run, routes=()):
    """`qa-mem crawl <run> [<route>...]`: open each static route (default: every one in the code map) and record which of
    its mapped locators exist, in the top document and its shown iframes (one found in a frame is saved with that frame
    in front, by its id or name before its place: core.frame_prefix), in <run>/.data/run-init-crawl.json. On an app shell's route the locators of the module it
    mounts are looked for in the frames only: the shell's own document matching one (a button of the same name in the
    menu bar) says nothing about the module. A page, or a module, that matched none of its locators is read once more
    SECOND_LOOK seconds later. Prints one JSON line; exit 0 COMPLETED or INCOMPLETE, 1 BLOCKED."""
    run = _run_dir(run, "crawl")
    cfg, hosts = session.qa_config("crawl")
    base = str(cfg.get("qaBaseUrl") or "").rstrip("/")
    if not core.url_allowed(base, hosts):
        raise core.BadInput(f"crawl: qaBaseUrl {base!r} must be an http(s) URL in allowedHosts ({sorted(hosts)})")
    plan, skipped = _crawl_plan(con, routes, base)
    n = dict(
        routes=len(plan), loaded=0, locators_checked=0, locators_confirmed=0, several=0, unchecked=0, matched_none=0
    )

    def walk(rec):
        rec.notes += skipped
        fails = 0
        for k, (route, locs, specs, framed) in enumerate(plan, 1):
            todo = [i for i, s in enumerate(specs) if s]
            began = time.monotonic()
            ok, out = pw(["goto", base + route], GOTO_SECONDS)
            res, err = _check(todo, specs) if ok else (None, out)
            if res is None:
                fails += 1
                rec.notes.append(f"{route}: failed ({core.short(' '.join(err.split()), 120)})")
                rec.save()
                if fails >= FAILS_IN_A_ROW:
                    return "INCOMPLETE", {
                        "summary": f"{FAILS_IN_A_ROW} routes in a row failed to load or answer; "
                        f"{len(rec.doc['pages'])} routes saved (is the app up?)"
                    }
                continue
            fails = 0
            landed = _land(rec, cfg, hosts, route, res[2])
            if landed and landed[0] == "blocked":
                return "BLOCKED", landed[1]
            if landed:
                rec.save()
                continue
            note = lambda text, route=route: rec.notes.append(f"{route}: {text}")
            found, invalid, where, several = _in_frames(todo, specs, res, framed, note)
            second = False
            if _matched_none(todo, found, invalid, framed):
                # found live: a load ended with no frame in the shell's document and one a second later, and two pages
                # that render fine matched none of their locators
                time.sleep(SECOND_LOOK)
                again, _ = _check(todo, specs)
                # the page may have moved meanwhile: an app that loads, then sends an expired session to sign in
                landed = _land(rec, cfg, hosts, route, again[2]) if again is not None else None
                if landed and landed[0] == "blocked":
                    return "BLOCKED", landed[1]
                if again is not None and not landed:
                    more = _in_frames(todo, specs, again, framed, note)
                    second = bool(more[0] - found)
                    found, invalid, several = found | more[0], invalid | more[1], several | more[3]
                    where.update(more[2])
            checked, unchecked = len(todo) - len(invalid), len(specs) - len(todo) + len(invalid)
            n.update(
                loaded=n["loaded"] + 1,
                locators_checked=n["locators_checked"] + checked,
                locators_confirmed=n["locators_confirmed"] + len(found),
                several=n["several"] + len(several),
                unchecked=n["unchecked"] + unchecked,
                matched_none=n["matched_none"] + (not found and checked >= NONE_MATCHED),
            )
            rec.doc["pages"].append({"route": route, "locators": _saved(locs, specs, found, where, several)})
            said = (
                f"{route}: {len(found)} of {checked} confirmed"
                + (" (on a second look)" if second else "")
                + (f" ({len(several)} match several elements)" if several else "")
                + (
                    " (none matched: is this the page? A 'not found' page can answer 200)"
                    if not found and checked >= NONE_MATCHED
                    else ""
                )
                + (f", {unchecked} unchecked" if unchecked else "")
            )
            rec.notes.append(said)
            took = f" ({time.monotonic() - began:.1f} s)"  # found live: nothing said which page was slow
            print(f"crawl {k}/{len(plan)} {said}" + ("" if unchecked else ", 0 unchecked") + took, file=sys.stderr)
            rec.save()
        return "COMPLETED", {
            "summary": f"{n['loaded']} of {len(plan)} routes loaded; {n['locators_confirmed']} of "
            f"{n['locators_checked']} locators confirmed"
            + (f" ({n['several']} match several elements)" if n["several"] else "")
            + f", {n['unchecked']} unchecked"
            + (
                f"; {n['matched_none']} route{' matched' if n['matched_none'] == 1 else 's matched'} none of its "
                "locators: check that it loads"
                if n["matched_none"]
                else ""
            )
        }

    rec = _session(run, "init-crawl", base, cfg, hosts, walk, page_blocks=False)
    return _summary(rec, n, skipped=len(skipped))


# ---------- qa-mem discover ----------
def _frame_states(frames, rec, path, hosts, found_states):
    """The page's states plus those of the module an app shell shows in its frames (frames of other hosts left out)."""
    for f in range(min(frames, MAX_FRAMES)):  # an app shell: the tabs and menus of the module it shows
        ok, out = pw(["--raw", "eval", FRAME_HARVEST_JS, FRAME.format(f)], EVAL_SECONDS)
        fh = _parsed(out) if ok else None
        if fh is None:  # no such frame (hidden, or it went away) is no failure
            if "does not match any elements" not in out:
                rec.notes.append(f"{path}: frame {f} failed ({core.short(' '.join(out.split()), 120)})")
            break
        # an embedded widget of another host is not the app. The frame's links are left out too: a module's
        # own URL is no page users open (it may not load alone)
        if core.url_allowed(f"https://{fh.get('host') or ''}/", hosts):
            found_states = found_states + (fh.get("states") if isinstance(fh.get("states"), list) else [])
    return found_states


def _page_states(found_states, states):
    """Fills `states` with the states found on the page, one per kind and trigger; one that deletes or signs out is left out."""
    for st in found_states:  # a state that deletes or signs out is never opened (the harvester drops it too)
        if (
            isinstance(st, list)
            and len(st) == 2
            and all(isinstance(x, str) for x in st)
            and st[1].strip()
            and not SKIP_LINK_RE.search(st[1])
        ):
            states.setdefault(
                f"{st[0]}: {st[1]}",
                {"key": f"{st[0]}: {st[1]}", "kind": st[0], "trigger": st[1], "status": "unvisited"},
            )


def discover(run, url=None, depth=2, max_pages=25):
    """`qa-mem discover <run> [<url>] [--depth D] [--max-pages N]`: breadth-first over same-host links from url (default
    qaBaseUrl), one sample per detail pattern, recording each page's states and links in <run>/.data/run-discover.json.
    The states of the iframes a page shows are the page's (an app shell's module); a frame's links are not followed.
    Never follows logout, delete or sign-in links; never clicks or types. Prints one JSON line; exit 0, or 1 BLOCKED."""
    run = _run_dir(run, "discover")
    cfg, hosts = session.qa_config("discover")
    start = url or str(cfg.get("qaBaseUrl") or "").rstrip("/")
    if not core.url_allowed(start, hosts):
        raise core.BadInput(f"discover: {start!r} must be an http(s) URL in allowedHosts ({sorted(hosts)})")
    origin = "{0.scheme}://{0.netloc}".format(urlsplit(start))
    prefix = urlsplit(str(cfg.get("qaBaseUrl") or "")).path.rstrip("/")  # routes are kept under qaBaseUrl, as crawl's

    def under(path):
        return path == prefix or path.startswith(prefix + "/")

    def app(p):
        path, mark, hash_route = p.partition("#")
        return ((path[len(prefix) :] or "/") if prefix and under(path) else path) + mark + hash_route

    n = dict(pages=0, states=0, links=0)

    def walk(rec):
        first = (urlsplit(start).path or "/") + core.route_hash(urlsplit(start).fragment)
        queue, seen, fails, opened = deque([(first, 0)]), {core.norm_route(first)}, 0, True
        while queue and len(rec.doc["pages"]) < max_pages:
            path, level = queue.popleft()
            ok, out = True, ""
            if not opened:  # page-start already opened the first page
                ok, out = pw(["goto", origin + path], GOTO_SECONDS)
            opened = False
            if ok:
                ok, out = pw(["--raw", "eval", HARVEST_JS], EVAL_SECONDS)
            h = _parsed(out) if ok else None
            if h is None:
                fails += 1
                rec.notes.append(f"{path}: failed ({core.short(' '.join(out.split()), 120)})")
                if fails >= FAILS_IN_A_ROW:
                    return "INCOMPLETE", {"summary": f"{FAILS_IN_A_ROW} pages in a row failed to load or answer"}
                continue
            fails = 0
            landed = _land(rec, cfg, hosts, path, h)
            if landed and landed[0] == "blocked":
                return "BLOCKED", landed[1]
            if landed:
                continue
            frames = h.get("frames") if isinstance(h.get("frames"), int) else 0
            found_states = h.get("states") if isinstance(h.get("states"), list) else []
            found_states = _frame_states(frames, rec, path, hosts, found_states)
            links, states = [], {}
            for link in h.get("links") if isinstance(h.get("links"), list) else []:
                if not (isinstance(link, list) and len(link) == 2 and all(isinstance(x, str) for x in link)):
                    continue
                raw, label = link
                if not raw.startswith("/") or raw.startswith("//"):  # a path on this host only
                    continue
                hash_route = core.route_hash(urlsplit(raw).fragment)
                to = urlsplit(raw).path + hash_route
                if (
                    not core.url_allowed(origin + to, hosts)
                    or (prefix and not under(urlsplit(raw).path))  # outside qaBaseUrl: no route of this app
                    or probe.auth_segment(origin + to, probe.PAGE_AUTH_SEGMENTS)
                    or probe.auth_segment(
                        origin + hash_route[1:].lstrip("!"), probe.PAGE_AUTH_SEGMENTS
                    )  # #/login is a sign-in page too
                    or SKIP_LINK_RE.search(f"{to} {label}")
                ):
                    continue
                links.append({"to": app(to), "trigger": label, "kind": "link", "sample_path": app(to)})
                if (
                    level < depth and core.norm_route(to) not in seen
                ):  # one sample per pattern: /x/12 and /x/34 are /x/:id
                    seen.add(core.norm_route(to))
                    queue.append((to, level + 1))
            _page_states(found_states, states)
            rec.doc["pages"].append({"route": app(path), "states": list(states.values()), "transitions": links})
            n.update(pages=n["pages"] + 1, states=n["states"] + len(states), links=n["links"] + len(links))
            print(f"discover {n['pages']} {path}: {len(links)} links, {len(states)} states", file=sys.stderr)
            rec.save()
        return "COMPLETED", {"summary": f"{n['pages']} pages mapped, {n['states']} states, {n['links']} links"}

    rec = _session(run, "discover", start, cfg, hosts, walk, page_blocks=True)
    return _summary(rec, n)


# ---------- locators mode: qa-mem locators, qa-mem locators-check ----------
MISSING_SHOWN = 30  # names a check prints of the locators still missing


def to_confirm(con, route, deployed=None):
    """What a locators run works on: page_locators(route), then the indices no run has confirmed on the build deployed
    now (`deployed`, when the run read it), and that build."""
    locs, specs, framed = page_locators(con, route)
    have, build = cards.confirmed_locators(con, route, deployed)
    return locs, specs, framed, [i for i, loc in enumerate(locs) if core.bare_locator(loc[1]) not in have], build


def locators(con, q):
    """`qa-mem locators <route|page name>`: the page's code-map locators, the ones no run confirmed on this build
    first and in full. With no route: every page's totals, the most left first (found live: the coordinator counted
    them with sqlite3, which the guard holds back)."""
    if not q.strip():
        return _locator_totals(con)
    pg = codemap.find_page(con, q)
    route = pg["route"] if pg else core.norm_route(q)
    locs, specs, _, left, build = to_confirm(con, route)
    if not locs:
        return f"no code-map locators for '{q}'"
    done = [locs[i][0] for i in range(len(locs)) if i not in left]
    on = f"build {build}" if build and build != core.UNKNOWN else "this build"
    out = [f"LOCATORS {route}: {len(done)} of {len(locs)} mapped locators confirmed on {on}"]
    shells = codemap.shell_alias(con, route)
    if shells:  # a module page: users open it, and a run tests it, at its shell route
        out.append(f"OPENED AS: {', '.join(shells)} (the module page is shown there)")
    if left:
        by_hand = "; a form the tool can't check"
        out += [f"NOT CONFIRMED ({len(left)}):"] + [
            f"- {locs[i][0]} = {locs[i][1]}  ({locs[i][2]}{'' if specs[i] else by_hand})" for i in left
        ]
    return "\n".join(out + ([f"CONFIRMED ({len(done)}): " + "; ".join(done)] if done else []))


def _writes_said(run, slug):
    """What the run sent that changes data, for its run file's notes, and its WRITES SENT lines printed: from the
    request log `qa-mem body-check --all` saved (found live: explorers quoted those lines from memory, and nothing in
    the run folder could check them)."""
    from . import signals

    if not (run / ".data" / f"requests-{slug}.log").is_file():
        return "Writes sent: not known (no request log: run body-check --all before --done)"
    t = signals.triage_signals(run, slug, {})
    print("\n".join(signals.writes_lines(t, run, slug)))
    return f"Writes sent: {signals.counted(t['writes']) or 'none'}" + (
        f"; telemetry: {signals.counted(t['telemetry'])}" if t["telemetry"] else ""
    )


def _locator_totals(con):
    """Every page with code-map locators as one line of counts, a module page under the shell route that shows it,
    and what memory holds as verified."""
    bound = codemap.module_bindings(con)
    shell = {m: s for s, (_, m) in sorted(bound.items(), reverse=True)}
    pages = {
        shell.get(p, p) for (p,) in con.execute("SELECT DISTINCT page FROM codemap WHERE kind='locator' AND page!='*'")
    }
    lines, total, done, build = [], 0, 0, None
    for route in sorted(pages):
        locs, specs, _, left, build = to_confirm(con, route)
        if not locs:
            continue
        have = cards.confirmed_locators(con, route)[0]
        placed = sum(core.by_place(v) for v in have.values())
        by_hand = sum(1 for i in left if not specs[i])
        lines.append(
            (
                len(left) - by_hand,
                f"{route}: {len(locs) - len(left)} of {len(locs)} confirmed"
                + (f", {by_hand} the tool can't check" if by_hand else "")
                + (f", {placed} saved by {'its' if placed == 1 else 'their'} frame's place" if placed else ""),
            )
        )
        total, done = total + len(locs), done + len(locs) - len(left)
    if not lines:
        return "no code-map locators yet: /qa-sdet:qa-init maps them from the source"
    n, pg = con.execute("SELECT count(*), count(DISTINCT page) FROM locators WHERE stale=0").fetchone()
    on = f"build {build}" if build and build != core.UNKNOWN else "this build"
    return "\n".join(
        [
            f"LOCATORS on {on}: {done} of {total} mapped locators confirmed on {len(lines)} page{'' if len(lines) == 1 else 's'}"
        ]
        + [text for _, text in sorted(lines, key=lambda x: (-x[0], x[1]))]
        + [f"VERIFIED IN MEMORY: {n} locator{'' if n == 1 else 's'} on {pg} page{'' if pg == 1 else 's'}"]
    )


def _brief_of(data, slug):
    """(route, target, run id) of a locators run's brief; BadInput for no brief, or one of another mode: that run's
    file is its explorer's to write."""
    brief = data / f"brief-{slug}.md"
    if not brief.is_file():
        raise core.BadInput(f"locators-check: no {brief} (`qa-mem dispatch --mode locators` writes it)")
    field = ops.brief_fields(data.parent, slug)
    if field.get("mode") != "locators" or not field.get("route") or not field.get("run_id"):
        raise core.BadInput(f"locators-check: {brief} is not the brief of a locators run (mode: locators)")
    return field["route"], field.get("target", ""), field["run_id"]


def _map_file(run, slug):
    """(route, config, run file path, its document) of a locators run: the file as it is, or a new one for the brief's
    run_id (an earlier dispatch's file: memory has what it found)."""
    route, target, rid = _brief_of(run / ".data", slug)
    cfg, _ = session.qa_config("locators-check")
    f = run / ".data" / f"run-{slug}.json"
    try:
        doc = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        doc = None
    if not isinstance(doc, dict) or doc.get("run_id") != rid:
        doc = ops.run_skeleton({"target": target, "run_id": rid}, cfg, "map")
    return route, cfg, f, doc


def close_blocked(run, slug, reason, scope):
    """Close a locators run's file as BLOCKED (scope, the reason as summary), without a look: `locators-check
    --blocked`, and page-start when it is blocked (no model retypes the reason)."""
    _, _, f, doc = _map_file(Path(run), slug)
    doc.update(status="BLOCKED", block_scope=scope, stop_reason="blocked", summary=core.cap(reason))
    core.write(f, json.dumps(doc, indent=1) + "\n")


def confirm(con, run, slug, build=None, done=None, blocked=None):
    """`qa-mem locators-check <run> --slug <slug> [--build B] [--done '<what stayed closed>' | --blocked '<reason>'
    --scope S]`: a locators run's one tool. It looks, in the page the `qa` browser shows now (its top document and the
    iframes it shows), for every code-map locator of the brief's page that nobody confirmed yet, and adds what it
    finds to <run>/.data/run-<slug>.json, which it alone writes (mode `map`: finding a locator is no test of the page).
    The explorer only brings them on screen; no model retypes a locator. Prints the counts and the names still
    missing. `--done` closes the file (COMPLETED) with the explorer's line on what stayed closed, `--blocked` (the
    reason and block_scope page-start printed) without a look. Exit 1: no answer from the browser, or a sign-in page."""
    run = _run_dir(run, "locators-check")
    if blocked is not None:
        close_blocked(run, slug, *blocked)
        print(f"locators-check: closed as BLOCKED ({blocked[1]})")
        return 0
    route, cfg, f, doc = _map_file(run, slug)
    if build and str(build).strip():
        doc["build"] = core.cap(build)
    save = lambda **fields: core.write(f, json.dumps({**doc, **fields}, indent=1) + "\n")
    saved = [x for pg in core.dicts(doc, "pages") for x in core.dicts(pg, "locators")]
    have = {core.bare_locator(str(x.get("locator") or "")) for x in saved}
    # the build the run read: what memory confirmed on another one is looked for again (found by audit: a run on a new
    # build checked nothing and said every locator was confirmed)
    locs, specs, framed, left, _ = to_confirm(con, route, doc.get("build"))
    todo = [i for i in left if specs[i] and core.bare_locator(locs[i][1]) not in have]
    # what memory has by its frame's place only is looked for too, to save it by the frame's id (found live: 189
    # such rows, never saved again because a run skips what memory has)
    known = cards.confirmed_locators(con, route, doc.get("build"))[0]
    again = [
        i
        for i, loc in enumerate(locs)
        if specs[i]
        and core.by_place(known.get(core.bare_locator(loc[1]), ""))
        and core.bare_locator(loc[1]) not in have
    ]
    found, new, by_id = set(), [], set()
    if todo or again:
        top, err = _check(todo + again, specs)
        if top is None:
            print(
                f"locators-check: no answer from the browser ({core.short(' '.join(err.split()), 160)})",
                file=sys.stderr,
            )
            return 1
        if not session.page_signed_in(cfg, top[2])[0]:
            why = "session expired, run /qa-sdet:qa-login"
            save(status="BLOCKED", block_scope="session", stop_reason="blocked", summary=why)
            print(f"locators-check: BLOCKED: {why}")
            return 1
        found, _, where, several = _in_frames(
            todo + again, specs, top, framed, lambda text: print(f"locators-check: {text}", file=sys.stderr)
        )
        by_id = {i for i in again if i in found and i in where and not core.by_place(where[i])}
        new = _saved(locs, specs, (found - set(again)) | by_id, where, several)
    doc["pages"] = [{"route": route, "locators": saved + new}]
    # one set of totals with `qa-mem locators`: every mapped locator, confirmed in memory or by this run (found live:
    # 63 of 109 here, 68 of 137 there, for one page)
    have |= {core.bare_locator(str(x["locator"])) for x in new}
    rest = [i for i in left if core.bare_locator(locs[i][1]) not in have]
    missing = [str(locs[i][0]) for i in rest if specs[i]]
    by_hand = len(rest) - len(missing)
    hand = f"{by_hand} the tool can't check" if by_hand else ""
    said = f"{len(locs) - len(rest)} of {len(locs)}"
    if done is None:
        save()
    else:
        told = "; ".join(
            [f"{said} mapped locators confirmed"]
            + (["not found in the states opened: " + "; ".join(missing)] if missing else [])
            + ([hand] if hand else [])
        )
        closed = f"{told}. Stayed closed: {' '.join(str(done).split()) or 'nothing'}. {_writes_said(run, slug)}"
        save(status="COMPLETED", summary=core.short(told, core.MAX_TEXT), notes=core.short(closed, NOTES_CAP))
    print(
        f"locators-check: {len(new) - len(by_id)} new, {said} confirmed; {len(missing)} left to find"
        + (f", {hand}" if hand else "")
        + (f"; {len(by_id)} saved again by {'its' if len(by_id) == 1 else 'their'} frame's id" if by_id else "")
    )
    if missing:
        more = f" (+{len(missing) - MISSING_SHOWN} more)" if len(missing) > MISSING_SHOWN else ""
        print("MISSING: " + "; ".join(core.short(x, 40) for x in missing[:MISSING_SHOWN]) + more)
    return 0
