"""`qa-mem run-cases`: a ticket run's given cases from one step script, in one Bash call (found live: about 55 model
turns of 6.5 s a page, most of them one browser command each). The explorer writes the script with the card's locators;
the tool starts each case at the brief's target, runs its steps through playwright-cli, polls each check until its value
comes (no fixed sleep), saves a snapshot where a step failed, takes the case's image when a step failed or a check got
NO MATCH (a passing case takes none), and prints what it read. It judges nothing: the explorer reads the checks (and
any image) and records each case with `qa-mem case`. Only for a ticket run whose brief has a MAY CHANGE block; with
approved lines in it, one case a call and no click by ref. Before each navigation it reads the answers the browser holds
(body-check --all): the page leaving drops them. This module checks each step itself: which verbs and options a step
may use (STEP_VERBS, STEP_OPTS) and where a goto goes (allowedHosts)."""

from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path
from time import time as _wall_clock  # a marker's expiry; `time` is the call's own clock (its tests replace it)

from . import core, evidence, results, runfile, scrub, session, signals, workspace

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from collections.abc import Collection

# what a step may run (the guard keeps no copy): a person's acts and reads, never a file, a script, a dialog accepted, a
# press of the mouse button wherever the pointer is, or a value set at once (`fill`: no key is pressed, so a field that
# reacts to keys hides its bug; a field is typed into, ["type", "<locator>", "<text>"])
STEP_VERBS = {
    "goto",
    "click",
    "dblclick",
    "drag",
    "type",
    "press",
    "keydown",
    "keyup",
    "select",
    "check",
    "uncheck",
    "hover",
    "mousewheel",
    "find",
    "go-back",
    "go-forward",
    "reload",
    "tab-select",
    "dialog-dismiss",
}
STEP_OPTS = {"--modifiers", "--submit", "--append", "--regex", "--max-results"}
CLICKS = {"click", "dblclick", "drag"}  # under MAY CHANGE lines, these name their control by locator (never a ref)
# the steps that leave the page: the browser drops every answer it held, so they are read first (body-check --all)
NAVIGATIONS = {"goto", "reload", "go-back", "go-forward"}
# the positional words a step of these verbs takes, and the options it may add (any other: none at all)
WORDS = {
    "type": ((1, 2), {"--submit", "--append"}),
    "drag": ((2,), set()),
    "mousewheel": ((2,), set()),
    "keydown": ((1,), set()),
    "keyup": ((1,), set()),
}
NO_FILL = (
    'fill sets a whole value without pressing a key, so a field that reacts to keys hides its bug: type it, ["type", '
    '"<locator>", "<text>"] (a click on the field, its text cleared with the keyboard, then each key); a color, date '
    "or range input no key can set is a direct playwright-cli fill, outside the script"
)
# a targeted type's field: whether it takes typed text (an input of text, a text area, an editable element; never a
# button, box, select or a color or range input, which a click would press, tick or open) and whether it holds any
FIELD_JS = (
    "el => { const t = String(el.type || '').toLowerCase(), tag = el.tagName, ce = Boolean(el.isContentEditable); "
    "const text = ce || tag === 'TEXTAREA' || (tag === 'INPUT' && "
    "!/^(button|submit|reset|checkbox|radio|file|image|hidden|range|color)$/.test(t)); "
    "const editable = text && !el.disabled && !el.readOnly && el.getAttribute('aria-readonly') !== 'true' "
    "&& el.getAttribute('aria-disabled') !== 'true'; "
    "const filled = ce ? (el.textContent || '').length > 0 "
    ": String(el.value ?? '') !== '' || Boolean(el.validity && el.validity.badInput); "
    "return JSON.stringify({editable, filled}); }"
)
NOT_TEXT = (
    "not a text field: a targeted type types into an input of text, a text area or an editable element (a select "
    "takes select, a box check or uncheck)"
)
SWEEP_SECONDS = 20  # a body-check before a navigation, at most: the call's BUDGET pays for it
OPTION_RE = re.compile(r"--.|-[A-Za-z]|--$")  # a word playwright-cli reads as an option (minimist), or their end
REF_RE = re.compile(r"(?:f\d+)?e\d+")  # a snapshot ref: every action numbers the elements again
READS = ("text", "value", "visible", "count")
CHECK_KEYS = {"check", "read", "expect", "timeout"}
MAX_CASES, MAX_STEPS = 10, 25
POLL, WAIT, MAX_WAIT = 0.3, 5, 8  # seconds between a check's reads; how long it waits by default, and at most
BUDGET = 90  # seconds of steps a call: the explorer's Bash call stops at 120, and closing each case takes a few
STEP_SECONDS, CLOSE_SECONDS = 30, 15
MISSING = "does not match any elements"
# a check's read, on the one element its locator names (a locator that matches several fails: narrow it)
READ_JS = {
    "text": "el.innerText ?? el.textContent ?? ''",
    "value": "el.tagName === 'SELECT' ? [...el.selectedOptions].map(o => o.text).join(', ') "
    ": /^(checkbox|radio)$/.test(el.type) ? String(el.checked) : String(el.value ?? '')",
    "visible": "String(el.checkVisibility ? el.checkVisibility({checkVisibilityCSS: true, visibilityProperty: true}) "
    ": el.getClientRects().length > 0)",
}
# The read, again every 100 ms in the page until it matches the expected value (as _matches does) or the time is up, or
# the element leaves the page (a re-render: the next read finds the new one). One playwright-cli process a check, not
# one every POLL. The expected value enters as JSON data; the locator is the eval's target, never code.
READ_POLL_JS = (
    "async el => {{ const read = () => {read}, want = {want}, end = Date.now() + {ms}; "
    "const norm = s => String(s).split(/\\s+/).filter(Boolean).join(' '); "
    "const hit = v => want === null || ({contains}norm(v) === norm(want)); "
    "let v = read(); while (!hit(v) && el.isConnected && Date.now() < end) {{ "
    "await new Promise(ok => setTimeout(ok, 100)); v = read(); }} return JSON.stringify({{v}}); }}"
)
# the element's box and the page's URL in one read (a mismatched case's end: its image and where it ended)
BOX_JS = (
    f"el => {{ {evidence.SCROLL}; const r = el.getBoundingClientRect(); "
    f"return JSON.stringify({{box: {evidence.BOX}, href: location.href}}); }}"
)
# A count check: Playwright's own locator, counted (`count()` waits for nothing; the check polls). The locator arrives
# parsed (count_target), as one JSON literal: [frames, spec], each frame [spec of the iframe, nth or null] in order.
# Its text never enters the script.
COUNT_JS = (
    "async page => {{ const [frames, spec] = {data};\n"
    "const by = (r, s) => s[0] === 'testid' ? r.getByTestId(s[1]) "
    ": s[0] === 'testidre' ? r.getByTestId(new RegExp(s[1], s[2].replace(/[gy]/g, ''))) "
    ": s[0] === 'role' ? r.getByRole(s[1], s[2] === null ? {{}} : {{name: s[2], exact: s[3]}}) "
    ": s[0] === 'label' ? r.getByLabel(s[1], {{exact: s[2]}}) : s[0] === 'text' ? r.getByText(s[1], {{exact: s[2]}}) "
    ": s[0] === 'attr' ? (s[1] === 'title' ? r.getByTitle(s[2], {{exact: s[3]}}) "
    ": s[1] === 'placeholder' ? r.getByPlaceholder(s[2], {{exact: s[3]}}) : r.getByAltText(s[2], {{exact: s[3]}})) "
    ": r.locator(s[1]);\n"
    "try {{ let root = page; for (const [f, n] of frames) {{ const l = by(root, f); "
    "root = (n === null ? l : l.nth(n)).contentFrame(); }} return JSON.stringify({{n: await by(root, spec).count()}}); }} "
    "catch (e) {{ return JSON.stringify({{invalid: String(e && e.message || e).slice(0, 200)}}); }} }}"
)
NTH_RE = re.compile(r"(.*)\.nth\((\d{1,3})\)", re.S)
# the iframe's content box in the page that holds it: a box read inside the frame is in the frame's own coordinates
FRAME_BOX_JS = (
    "el => { const r = el.getBoundingClientRect(); return JSON.stringify({box: [r.x + el.clientLeft, "
    "r.y + el.clientTop, r.width, r.height, innerWidth, innerHeight].map(Math.round).join(','), href: location.href}); }"
)


@core.record
class CaseRun:
    """One case of a `run-cases` call."""

    run: Path  # the run folder, qa-out/<run> or qa-out/runs/<run>
    slug: str  # the brief's slug: the request log and the bodies read are the page's
    case_id: str  # TC-n, as the brief gives it
    target: str  # the brief's target URL: each case starts there
    steps: list  # its steps, as parse checked them
    deadline: float  # time.monotonic() after which no step starts (BUDGET)
    goto: bool  # False: the page is at the target already (the first case, right after page-start)


# ---------- a count's locator: the documented forms (references/code-map.md), and the ones tests commonly write ----------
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
    """The spec of a locator COUNT_JS builds again with Playwright's own calls, or None for a form a count can't read
    (a chain, a filter, a regex name): ["testid", id] | ["testidre", pattern, flags] | ["role", role, name or None,
    exact] | ["label", text, exact] | ["text", text, exact] | ["attr", title|placeholder|alt, text, exact] |
    ["css", selector] (bare, or in `locator('…')`)."""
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


def _chain_parts(text: str) -> list[str] | None:
    """text cut at each `.name(` outside quotes, regex literals and brackets (`a.b('x').c()` -> a, b('x'), c()), or None
    when a quote or bracket is left open."""
    parts, start, depth, quote, regex, i = [], 0, 0, "", False, 0
    while i < len(text):
        c = text[i]
        if quote or regex:
            if c == "\\":
                i += 1
            elif (quote and c == quote) or (regex and c == "/"):
                quote, regex = "", False
        elif c in "'\"`":
            quote = c
        elif c == "/" and depth and text[:i].rstrip()[-1:] in ("(", ","):
            regex = True
        elif c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        elif c == "." and not depth and re.match(r"[A-Za-z_$][\w$]*\(", text[i + 1 :]):
            parts.append(text[start:i])
            start = i + 1
        i += 1
    return None if quote or regex or depth else [*parts, text[start:]]


_LINK_RE = re.compile(
    rf"(contentFrame|first|last)\(\)|nth\((\d{{1,3}})\)|filter\(\{{\s*hasText\s*:\s*({_STR})\s*,?\s*\}}\)", re.S
)


def parse_locator_chain(text: str) -> list | None:
    """A step's or a check's locator as the JSON data BATCH_JS builds it again from with Playwright's own calls: a list
    of links, each a parse_locator spec, ["frame"] (.contentFrame()), ["nth", n], ["first"], ["last"] or ["filter", text]
    (.filter({ hasText: '…' })). A bare CSS selector only leads (alone, or before its frame). None for anything else:
    a ref (only a snapshot names it), another method or option, a value that is no plain string (the step runs on its
    own then, as playwright-cli reads it)."""
    t = re.sub(r"^(?:this\.)?page\.", "", str(text or "").strip())
    parts = _chain_parts(t) if t and not REF_RE.fullmatch(t) else None
    if not parts:
        return None
    out: list = []
    for i, part in enumerate(parts):
        m = _LINK_RE.fullmatch(part) if i else None
        if m:
            name, n, has = m.groups()
            out.append(
                [name.replace("contentFrame", "frame")] if name else ["nth", int(n)] if n else ["filter", _js_str(has)]
            )
            continue
        call = re.fullmatch(rf"(?:{_BY})\(.*", part, re.S)
        spec = parse_locator(part) if call or (i == 0 and (len(parts) == 1 or parts[1] == "contentFrame()")) else None
        if spec is None:
            return None
        out.append(spec)
    return out or None


# The steps a batch carries and the checks between them, in one fixed run-code (Node, with Playwright's page). Each
# locator is built again from its parsed form (parse_locator_chain) with Playwright's own calls, which wait for the
# element to be there and ready (at most 5 s, playwright-cli's own action timeout). A person's acts only: a targeted type
# reads its field (FIELD_JS: one that takes text, never a button it would press), clicks it, clears it with Control+a and
# Backspace only when it holds text (not with --append), then types each key (keyboard.type, no delay); a drag is
# Playwright's dragTo between two locators; a wheel turn, a key held and let go are the page's mouse and keyboard. After
# a click, a drag, a wheel turn, a submit or an Enter it waits playwright-cli's settle (D.settle) only when the next step
# could meet the page as it was before the action (needDebounce, asked before it: a targeted type's field counts as its
# target): a target already shown (a row a debounced filter is about to replace), a check with
# no expect, a check whose expected value the page already shows (a negative check), or the case's last batch ending
# (its end URL and box are read next). Else the next step's own wait covers a late change: Playwright's for its target,
# the check's polling. Either way the action's requests are answered, and those their answers start (a delete, then
# the list's refetch), up to 3 rounds of D.flush each; with none, D.flush catches one started a moment later; a
# navigation waits for the load. A check polls every 100 ms until its value matches or its time is up. No step
# command: no page snapshot is written, and no settle is waited after a check. The case's last batch reads
# the end URL and the first mismatched element's box (scrolled into view) in the same call. Every step, locator and value
# is JSON data (__DATA__), never code; the batch stops at the first step that fails. Its answer: {out: [{k} | {k, v} |
# {k, error, kind: missing|strict|invalid|other}], href, box?, stopped? (the step the time cap kept from starting)}. A
# read that found the element but could not finish (it left the page mid-read) keeps the value read before it.
BATCH_JS = r"""async page => { const D = __DATA__;
  const END = Date.now() + D.budget, sleep = ms => new Promise(r => setTimeout(r, ms));
  const said = e => String((e && e.message) || e).split('\n').map(x => x.trim()).filter(Boolean).slice(0, 3).join(' ').slice(0, 400);
  const strict = e => /strict mode violation/.test(String(e)), missing = t => '"' + t + '" does not match any elements.';
  const by = (r, s) => s[0] === 'testid' ? r.getByTestId(s[1])
    : s[0] === 'testidre' ? r.getByTestId(new RegExp(s[1], s[2].replace(/[gy]/g, '')))
    : s[0] === 'role' ? r.getByRole(s[1], s[2] === null ? {} : {name: s[2], exact: s[3]})
    : s[0] === 'label' ? r.getByLabel(s[1], {exact: s[2]}) : s[0] === 'text' ? r.getByText(s[1], {exact: s[2]})
    : s[0] === 'attr' ? (s[1] === 'title' ? r.getByTitle(s[2], {exact: s[3]})
      : s[1] === 'placeholder' ? r.getByPlaceholder(s[2], {exact: s[3]}) : r.getByAltText(s[2], {exact: s[3]}))
    : s[0] === 'css' ? r.locator(s[1]) : s[0] === 'frame' ? r.contentFrame() : s[0] === 'nth' ? r.nth(s[1])
    : s[0] === 'first' ? r.first() : s[0] === 'last' ? r.last() : s[0] === 'filter' ? r.filter({hasText: s[1]})
    : (() => { throw new Error('no such locator link'); })();
  const build = chain => chain.reduce(by, page);
  const built = (s, run) => { let L = null;
    try { L = s.loc ? build(s.loc) : null; if (s.loc2) build(s.loc2); } catch (e) { return {k: s.k, error: said(e), kind: 'invalid'}; }
    return run(L); };
  const norm = v => String(v).split(/\s+/).filter(Boolean).join(' ');
  const matches = (read, v, want) => { const g = norm(v), w = norm(want); return read === 'text' && w ? g.includes(w) : g === w; };
  const READ = {text: el => (__TEXT__), value: el => (__VALUE__), visible: el => (__VISIBLE__)};
  const value = async (L, read, ms) => { let n;
    try { n = await L.count(); } catch (e) { throw Object.assign(new Error(said(e)), {kind: 'invalid'}); }
    if (read === 'count') return String(n);
    if (n === 0) return read === 'visible' ? 'false' : null;
    try { return String(await L.evaluate(READ[read], undefined, {timeout: Math.max(250, ms)})); }
    catch (e) { if (strict(e)) throw e; return undefined; } };
  const check = async (s, L) => { const end = Math.min(END, Date.now() + s.ms); let v = null;
    for (;;) {
      try { const got = await value(L, s.read, end - Date.now()); if (got !== undefined) v = got; }
      catch (e) { return {k: s.k, error: said(e), kind: e.kind || (strict(e) ? 'strict' : 'other')}; }
      if (v !== null && (s.want === null || matches(s.read, v, s.want))) return {k: s.k, v};
      if (Date.now() + 100 >= end) return v !== null ? {k: s.k, v} : {k: s.k, error: missing(s.target), kind: 'missing'};
      await sleep(100); } };
  const needDebounce = async next => {
    if (!next) return D.box !== false;
    if (next.read) {
      if (next.want === null) return true;
      try { const v = await value(build(next.loc), next.read, 250); return v !== null && v !== undefined && matches(next.read, v, next.want); }
      catch (e) { return false; } }
    if (!next.loc) return false;
    try { return await build(next.loc).first().isVisible(); } catch (e) { return false; } };
  const settled = async (fn, next) => { const wait = await needDebounce(next), reqs = [];
    let nav = false; const on = r => { nav = nav || r.isNavigationRequest(); reqs.push(r); };
    page.on('request', on);
    try {
      await fn();
      const cap = Math.min(END, Date.now() + 5000), left = () => Math.max(0, cap - Date.now());
      if (!nav) await sleep(Math.min(wait ? D.settle : reqs.length ? 0 : D.flush, left()));
      for (let wave = 0; wave < 3 && !nav && reqs.length && left(); wave++) {
        const done = reqs.splice(0).map(r => ['document', 'stylesheet', 'script', 'xhr', 'fetch'].includes(r.resourceType())
          ? r.response().then(x => x && x.finished()).catch(() => {}) : r.response().catch(() => {}));
        await Promise.race([Promise.all(done), sleep(left())]);
        await sleep(Math.min(D.flush, left())); }
      if (nav) await page.mainFrame().waitForLoadState('load', {timeout: Math.max(1, Math.min(10000, END - Date.now()))}).catch(() => {});
    } finally { page.off('request', on); } };
  const typeIn = async (s, L, o) => { if (L) { const f = JSON.parse(await L.evaluate(__FIELD__, undefined, o));
      if (!f.editable) throw new Error(__NOT_TEXT__);
      await L.click(o);
      if (f.filled && !s.append) { await page.keyboard.press('ControlOrMeta+a'); await page.keyboard.press('Backspace'); } }
    if (s.text) await page.keyboard.type(s.text); };
  const act = async (s, L, next) => { const o = {timeout: Math.max(1, Math.min(5000, END - Date.now()))};
    const enter = () => settled(() => (L ? L.press('Enter', o) : page.keyboard.press('Enter')), next);
    try {
      if (s.act === 'click') await settled(() => L.click(o), next);
      else if (s.act === 'dblclick') await settled(() => L.dblclick(o), next);
      else if (s.act === 'drag') await settled(() => L.dragTo(build(s.loc2), o), next);
      else if (s.act === 'type') { await typeIn(s, L, o); if (s.submit) await enter(); }
      else if (s.act === 'press') await (s.text === 'Enter' ? enter() : page.keyboard.press(s.text));
      else if (s.act === 'keydown') await page.keyboard.down(s.text);
      else if (s.act === 'keyup') await page.keyboard.up(s.text);
      else if (s.act === 'mousewheel') await settled(() => page.mouse.wheel(s.dx, s.dy), next);
      else if (s.act === 'select') await L.selectOption([s.text], o);
      else if (s.act === 'check') await L.check(o);
      else if (s.act === 'uncheck') await L.uncheck(o);
      else if (s.act === 'hover') await L.hover(o);
      else throw new Error('no such step');
      return {k: s.k};
    } catch (e) {
      if (L && !strict(e)) { try { if (await L.count() === 0) return {k: s.k, error: missing(s.target), kind: 'missing'};
        if (s.loc2 && await build(s.loc2).count() === 0) return {k: s.k, error: missing(s.target2), kind: 'missing'}; } catch (x) {} }
      return {k: s.k, error: said(e), kind: strict(e) ? 'strict' : 'other'}; } };
  const boxOf = async L => { try { await L.evaluate(el => __SCROLL__, undefined, {timeout: 2000});
      const r = await L.boundingBox({timeout: 2000}); if (!r) return null;
      const [w, h] = await page.evaluate(() => [innerWidth, innerHeight]);
      return [r.x, r.y, Math.max(1, r.width), Math.max(1, r.height), w, h].map(Math.round).join(','); } catch (e) { return null; } };
  const out = [];
  for (let i = 0; i < D.steps.length; i++) { const s = D.steps[i];
    if (Date.now() >= END) return {out, stopped: s.k, href: page.url()};
    const r = await built(s, L => (s.read ? check(s, L) : act(s, L, D.steps[i + 1] || null)));
    out.push(r);
    if (r.error) return {out, href: page.url()};
  }
  const res = {out, href: page.url()}, first = D.steps.find((s, i) => s.read && s.want !== null && !matches(s.read, out[i].v, s.want));
  const boxed = D.box === false ? null : D.box || (first && first.loc);
  if (boxed) res.box = await boxOf(build(boxed));
  return res; }"""
BATCH_JS = (
    BATCH_JS.replace("__TEXT__", READ_JS["text"])
    .replace("__VALUE__", READ_JS["value"])
    .replace("__VISIBLE__", READ_JS["visible"])
    .replace("__SCROLL__", evidence.SCROLL)
    .replace("__FIELD__", FIELD_JS)
    .replace("__NOT_TEXT__", json.dumps(NOT_TEXT))
)
BATCH = True  # False: every step its own playwright-cli command (the path of a step a batch can't carry; its tests)
SETTLE_MS = (
    500  # playwright-cli's settle in the explorer's session (session.pw_env: None keeps 500), as the batch waits it
)
# after a click with no settle to wait: the time a request it starts a moment later (a framework's effect) takes to
# show, and the time an answer takes to be drawn (and the request it starts, a list's refetch after a delete, to show)
FLUSH_MS = 50
_ACTS = {  # the words of each verb a batch carries (a targeted type's two: batch_item)
    **{"click": 1, "dblclick": 1, "drag": 2, "hover": 1, "mousewheel": 2},
    **{"type": 1, "press": 1, "keydown": 1, "keyup": 1, "select": 2, "check": 1, "uncheck": 1},
}
_TARGETED = {"click", "dblclick", "drag", "select", "check", "uncheck", "hover"}  # their first word is the locator
_TEXTS = {"select", "type", "press", "keydown", "keyup"}  # their last word is the text, the option or the key
HINTS = {
    "missing": "nothing on the page matches it: find the control's name in the snapshot below (in a frame, its locator "
    "starts with the frame's)",
    "strict": "it matches several elements: narrow it (.first(), .nth(n), or the row or dialog it sits in)",
}


def _type_words(step: list) -> tuple[list[str], bool, bool]:
    """(the positional words, --submit, --append) of a type step."""
    words = [w for w in step[1:] if w not in ("--submit", "--append")]
    return words, "--submit" in step[1:], "--append" in step[1:]


def batch_item(k: int, step: list | dict) -> dict | None:
    """Step k as a batch carries it (BATCH_JS's data), or None: a navigation, find, tab-select, dialog-dismiss, an option
    but a type's --submit and --append, a ref or a locator parse_locator_chain doesn't read runs on its own."""
    if isinstance(step, dict):
        loc = parse_locator_chain(step["check"])
        ms = round(float(step.get("timeout", WAIT)) * 1000)
        want = step.get("expect")
        return (
            {"k": k, "read": step["read"], "loc": loc, "want": want, "ms": ms, "target": step["check"]} if loc else None
        )
    verb, (words, submit, append) = step[0], _type_words(step)
    field = verb == "type" and len(words) == 2  # a targeted type: the field's locator, then the text
    if (_ACTS.get(verb) != len(words) and not field) or any(OPTION_RE.match(w) for w in words):
        return None
    if (submit and verb != "type") or (append and not field):
        return None
    locs = [parse_locator_chain(w) for w in words[: 2 if verb == "drag" else 1]] if verb in _TARGETED or field else []
    if None in locs:
        return None
    text = words[-1] if verb in _TEXTS else None
    item = {"k": k, "act": verb, "loc": locs[0] if locs else None, "text": text, "submit": submit}
    item["target"] = words[0] if locs else ""
    if field:
        item["append"] = append
    if verb == "drag":
        item |= {"loc2": locs[1], "target2": words[1]}
    if verb == "mousewheel":
        item |= {"dx": float(words[0]), "dy": float(words[1])}
    return item


# ---------- the script ----------
def count_target(loc: str) -> list | None:
    """[frames, spec] of a count check's locator (COUNT_JS's data): each frame it names, in order, as [spec of the
    iframe, nth or None], then the spec of the locator in the last one (parse_locator). None for a form a count can't
    read (a chain, a filter, a ref, a frame named another way)."""
    if REF_RE.fullmatch(loc.strip()):
        return None
    *parts, tail = loc.split(core.FRAME_MARK)
    frames = []
    for part in parts:
        m = NTH_RE.fullmatch(part.strip())
        spec = parse_locator(m.group(1) if m else part)
        if spec is None:
            return None
        frames.append([spec, int(m.group(2)) if m else None])
    spec = parse_locator(tail)
    return [frames, spec] if spec else None


def _unsendable(word: str) -> bool:
    """A word no command line can carry: it holds a NUL, or a lone surrogate that has no UTF-8 form. subprocess raises
    ValueError for either, in the middle of the call."""
    try:
        return b"\0" in word.encode()
    except UnicodeEncodeError:
        return True


def _list_step(step: list, where: str, hosts: Collection[str]) -> None:
    if not step or not all(isinstance(w, str) for w in step):
        raise core.BadInput(f"{where}: a step is a playwright-cli argument list of strings, or a check object")
    if any(map(_unsendable, step)):
        raise core.BadInput(
            f"{where}: a step word can't hold a NUL or a lone surrogate (a command line can't carry it)"
        )
    if step[0] == "fill":
        raise core.BadInput(f"{where}: {NO_FILL}")
    if step[0] not in STEP_VERBS:
        raise core.BadInput(f"{where}: {step[0]!r} is no step verb (one of {', '.join(sorted(STEP_VERBS))})")
    if bad := next((w for w in step[1:] if OPTION_RE.match(w) and w.split("=", 1)[0] not in STEP_OPTS), None):
        raise core.BadInput(f"{where}: the option {bad!r} is none a step takes ({', '.join(sorted(STEP_OPTS))})")
    if step[0] == "goto" and not (len(step) == 2 and core.url_allowed(step[1], hosts)):
        raise core.BadInput(f"{where}: goto takes one full URL on allowedHosts")
    _step_words(step, where)


def _step_words(step: list, where: str) -> None:
    """The words of a verb in WORDS (BadInput when they are not its own), and --submit and --append on a type only."""
    verb, (words, submit, append) = step[0], _type_words(step)
    if (submit or append) and verb != "type":
        raise core.BadInput(f"{where}: --submit and --append belong to a type step")
    if verb not in WORDS:
        return
    counts, opts = WORDS[verb]
    if len(words) not in counts or any(OPTION_RE.match(w) and w not in opts for w in step[1:]):
        shape = {
            "type": '["type", "<text>"] or ["type", "<locator>", "<text>"], with --submit, and --append after a locator',
            "drag": '["drag", "<locator>", "<locator of where it drops>"]',
            "mousewheel": '["mousewheel", "<dx>", "<dy>"] (pixels)',
        }.get(verb, f'["{verb}", "<key>"]')
        raise core.BadInput(f"{where}: {verb} takes {shape}")
    if append and len(words) == 1:
        raise core.BadInput(f"{where}: --append keeps the text of the field it names: a type with a locator")
    if verb == "mousewheel" and not all(re.fullmatch(r"-?\d{1,6}(?:\.\d{1,3})?", w, re.A) for w in words):
        raise core.BadInput(f"{where}: mousewheel takes two numbers of pixels, dx and dy (-120, 300.5)")


def _check_step(step: dict, where: str) -> None:
    loc, read, want, wait = step.get("check"), step.get("read"), step.get("expect"), step.get("timeout", WAIT)
    if extra := set(step) - CHECK_KEYS:
        raise core.BadInput(f"{where}: a check takes check, read, expect and timeout only, not {', '.join(extra)}")
    if not isinstance(loc, str) or not loc.strip() or loc.startswith("-"):
        raise core.BadInput(f"{where}: `check` is the locator of the element to read")
    if _unsendable(loc):
        raise core.BadInput(f"{where}: a locator can't hold a NUL or a lone surrogate (a command line can't carry it)")
    if read not in READS:
        raise core.BadInput(f"{where}: `read` is one of {', '.join(READS)}")
    if want is not None and not isinstance(want, str):
        raise core.BadInput(f"{where}: `expect` is a string")
    if read == "visible" and want not in (None, "true", "false"):
        raise core.BadInput(f'{where}: a visible check expects "true" or "false"')
    if read == "count" and want is not None and not re.fullmatch(r"\d+", want, re.A):
        raise core.BadInput(f'{where}: a count check expects a number, "3"')
    if isinstance(wait, bool) or not isinstance(wait, (int, float)) or not 0 < wait <= MAX_WAIT:
        raise core.BadInput(f"{where}: `timeout` is a number of seconds, at most {MAX_WAIT}")
    if read == "count" and count_target(loc) is None:
        raise core.BadInput(
            f"{where}: a count reads one locator as the card writes it (getByRole, getByTestId, getByText, getByLabel, "
            "CSS), with its frame in front if any; not a chain, a filter or a ref"
        )


def parse(text: str, given: list[str], hosts: Collection[str]) -> dict[str, list]:
    """The step script, {"TC-1": [step, ...], ...}, or BadInput naming the first thing wrong with it. A step is a
    playwright-cli argument list (a verb of STEP_VERBS, options of STEP_OPTS only, a goto on allowedHosts) or a check,
    {"check": "<locator>", "read": "text|value|visible|count", "expect"?: "<string>", "timeout"?: <seconds, at most 8>}."""
    try:
        script = json.loads(text)
    except (ValueError, RecursionError) as e:
        raise core.BadInput(f"run-cases: --steps is not JSON ({e}); quote it whole in '…'") from None
    if not isinstance(script, dict) or not script:
        raise core.BadInput('run-cases: --steps is one JSON object, {"TC-1": [step, ...], ...}')
    if len(script) > MAX_CASES:
        raise core.BadInput(f"run-cases: at most {MAX_CASES} cases a call; run the rest in another")
    for cid, case in script.items():
        if cid not in given:
            raise core.BadInput(f"run-cases: {cid} is no case the brief gives this page ({', '.join(given) or 'none'})")
        if not isinstance(case, list) or not case:
            raise core.BadInput(f"run-cases: {cid} takes a list of steps")
        if len(case) > MAX_STEPS:
            raise core.BadInput(f"run-cases: {cid}: at most {MAX_STEPS} steps a case")
        for k, step in enumerate(case, 1):
            where = f"run-cases: {cid} step {k}"
            if isinstance(step, dict):
                _check_step(step, where)
            elif isinstance(step, list):
                _list_step(step, where, hosts)
            else:
                raise core.BadInput(f"{where}: a step is a playwright-cli argument list or a check object")
    return script


def _may_change_rules(script: dict[str, list]) -> None:
    """A brief with MAY CHANGE lines: its script may save what they approve, one case a call (each change is judged
    before the next starts), and each click or drag names its controls (a ref names no control and goes
    stale as the page updates; a targeted type may use one: it types only into an editable field).
    BadInput otherwise."""
    if len(script) > 1:
        raise core.BadInput(
            "run-cases: a brief with MAY CHANGE lines runs one case a call (judge and record each change before the "
            "next): split the script"
        )
    for cid, case in script.items():
        for k, step in enumerate(case, 1):
            ref = isinstance(step, list) and step[0] in CLICKS and any(REF_RE.fullmatch(w.strip()) for w in step[1:])
            if ref:
                raise core.BadInput(
                    f"run-cases: {cid} step {k}: under MAY CHANGE lines a click or drag names its control by locator "
                    "(the card's, or one `find` gave), never by a snapshot ref"
                )


# ---------- the browser ----------
def _left(deadline: float) -> float:
    return max(1.0, min(STEP_SECONDS, deadline - time.monotonic()))


def _error(said: str) -> str:
    return core.short(" ".join(said.replace("### Error", "").split()), 300) or "failed"


def read_js(read: str, want: str | None, ms: int) -> str:
    """The eval of a text, value or visible check: READ_POLL_JS for `ms` milliseconds at most."""
    contains = "want ? norm(v).includes(norm(want)) : " if read == "text" else ""
    return READ_POLL_JS.format(read=READ_JS[read], want=json.dumps(want), ms=ms, contains=contains)


def _read(loc: str, read: str, want: str | None, end: float) -> tuple[str | None, str]:
    """(the value read, "") or (None, why not). A count is read once (check polls it); any other read waits in the
    page until `end` for the expected value."""
    if read == "count":
        code = COUNT_JS.format(data=json.dumps(count_target(loc)))
        ok, said = session.pw(["--raw", "run-code", code], _left(end))
        r = session.raw_json(said) if ok else None
        if r is None:
            return None, _error(said)
        if r.get("invalid"):
            return None, f"the page can't read this locator ({core.short(str(r['invalid']), 120)})"
        n = r.get("n")
        return str(n if isinstance(n, int) else 0), ""
    wait = max(0.0, end - time.monotonic())
    ok, said = session.pw(["--raw", "eval", read_js(read, want, round(wait * 1000)), loc], _left(end) + CLOSE_SECONDS)
    if not ok:
        return ("false", "") if read == "visible" and MISSING in said else (None, _error(said))
    r = session.raw_json(said)
    return (str(r["v"]), "") if r is not None and "v" in r else (None, f"no answer from the page: {_error(said)}")


def _matches(read: str, value: str, want: str) -> bool:
    """A text holds the expected text (whitespace collapsed, as a person reads it; an empty expected text is an empty
    text, not every text); a value, a count or visible is it."""
    got, want = " ".join(value.split()), " ".join(want.split())
    return want in got if read == "text" and want else got == want


def check(step: dict, deadline: float) -> tuple[str | None, str]:
    """A check step: its value read until it matches `expect` (with none: until there is one) or its timeout ends; in the
    page once the element is there (read_js), again every POLL seconds while it is missing or after it left the page.
    (the last value, "") then, a mismatch included: that is a result to judge. (None, why) when the element never
    answered, or answered with an error no wait mends (several matches, a locator it can't parse)."""
    loc, read, want = step["check"], step["read"], step.get("expect")
    end = min(deadline, time.monotonic() + float(step.get("timeout", WAIT)))
    while True:
        value, err = _read(loc, read, want, end)
        if err and MISSING not in err:
            return None, err
        if value is not None and (want is None or _matches(read, value, want)):
            return value, ""
        if time.monotonic() + POLL >= end:
            return (value, "") if value is not None else (None, err)
        time.sleep(POLL)


def _snapshot(run: Path, cid: str) -> str:
    """The page as the case stopped, saved whole to scratch/<id>-fail.yml for the explorer to grep."""
    folder = run / "scratch"
    if folder.is_symlink():
        return "none (scratch/ is a link)"
    folder.mkdir(exist_ok=True)
    ok, said = session.pw(["snapshot"], CLOSE_SECONDS)
    f = folder / f"{cid}-fail.yml"
    core.write(f, said if ok else f"no snapshot: {_error(said)}\n")
    return str(f)


def _box_read(target: str, js: str) -> tuple[list[int] | None, str | None]:
    """(the six numbers of a BOX_JS or FRAME_BOX_JS read, or None; the URL of the document it ran in, or None)."""
    ok, said = session.pw(["--raw", "eval", js, target], CLOSE_SECONDS)
    r = session.raw_json(said) if ok else None
    if r is None:
        return None, None
    href = r["href"] if isinstance(r.get("href"), str) else None
    try:
        n = [round(float(v)) for v in str(r.get("box")).split(",")]
    except (ValueError, OverflowError):
        return None, href
    return (n if len(n) == 6 else None), href


def box(loc: str) -> tuple[tuple[int, int, int, int] | None, str | None]:
    """((x, y, w, h) of the element a locator names, scrolled into view, in the page's viewport: in a frame, the
    frame's place is added; the page's URL, read with it). The box is None when there is none on screen, or the element
    sits in a frame inside a frame; the URL is None when no read of the page's own document answered."""
    prefix, mark, _ = loc.rpartition(core.FRAME_MARK)
    n, href = _box_read(loc, BOX_JS) if core.FRAME_MARK not in prefix else (None, None)
    if mark:  # a frame's own URL is not the page's: the read of the iframe element gives the page's
        f, href = _box_read(prefix, FRAME_BOX_JS) if n is not None else (None, None)
        if n is None or f is None:
            return None, href
        n = [n[0] + f[0], n[1] + f[1], n[2], n[3], f[4], f[5]]
    if n is None:
        return None, href
    x, y, w, h, vw, vh = n
    return ((x, y, w, h) if x < vw and y < vh and x + w > 0 and y + h > 0 else None), href


def _href() -> str | None:
    """The page's URL, or None when the browser gave none."""
    ok, said = session.pw(["--raw", "eval", "location.href"], CLOSE_SECONDS)
    v = session.unwrap_raw(said) if ok else None
    return v if isinstance(v, str) else None


def _image(run: Path, cid: str, found: tuple[int, int, int, int] | None, label: str) -> str:
    """A failed or mismatched case's image, evidence/<id>.png: the screen with the mismatched element's box (found)
    drawn and the label in a strip above it, or the label's strip alone when there is no box. Its path, or why there is
    none."""
    (run / "evidence").mkdir(exist_ok=True)
    try:
        png = evidence.evidence_png(run / "evidence" / f"{cid}.png", must_exist=False)
    except core.BadInput as e:
        return f"none ({e})"
    ok, said = session.pw(["screenshot", f"--filename={png}"], CLOSE_SECONDS)
    if not ok:
        return f"none (screenshot failed: {_error(said)})"
    try:
        drawn = evidence.annotate(png, [found] if found else [], label)
    except core.BadInput:  # the box lies outside the image: the label alone
        try:
            drawn = evidence.annotate(png, [], label)
        except core.BadInput as e:  # the image itself is unreadable (empty, cut short): no image, the next case runs
            png.unlink(missing_ok=True)
            return f"none (unreadable screenshot: {_error(str(e))})"
    return str(png) + ("" if drawn else " (no label: Pillow is missing)")


def _read_bodies(cr: CaseRun, before: str) -> list[str]:
    """`body-check --all` before a navigation (signals.sweep_bodies, at most SWEEP_SECONDS of what the call has left):
    the answers the browser holds now are gone once the page leaves (found in the fixture: a save's error body, then a
    reload). The lines to print: what it read and found, and the calls it left; none when there was nothing to read."""
    seconds = min(SWEEP_SECONDS, cr.deadline - time.monotonic())
    try:
        r = signals.sweep_bodies(cr.run, cr.slug, seconds) if seconds > 0 else None
    except core.BadInput:  # no browser and no request list: nothing was sent that it could read
        r = None
    if not r or not (r["checked"] or r["gone"] or r["unread"] or r["left"]):
        return []
    bad = [x for x in r["checked"] if x[2]]
    return (
        [
            f"  body-check before {before}: {len(r['checked'])} bodies read, {len(bad)} with a finding"
            + (f", {r['gone']} with no body left" if r["gone"] else "")
            + (f", {r['unread']} not read ({r['why']})" if r["unread"] else "")
        ]
        + [f"  - #{index} {what}: " + "; ".join(findings) for index, what, findings in bad]
        + ([f"  not reached (time cap): {', '.join(r['left_calls'])}"] if r["left_calls"] else [])
    )


@core.record
class CaseState:
    """What one case of run_case has come to so far."""

    lines: list  # what it prints
    label: str  # its image's label: the case, then what stopped it or the mismatched value
    failed: str = ""  # what stopped it, as its FAILED line says ("": nothing)
    where: str = "start"  # the step that stopped it, whole, as the label names it (its locator may hold a colon)
    hint: str = ""  # what to try, when the batch said why its step failed
    loc: str = ""  # the first mismatched check's locator: the image boxes it
    href: str | None = None  # the page's URL as the last batch left it (None: a command of its own ran after it)
    boxed: bool = False  # the last batch read the mismatched element's box (box), the case's end
    box: str | None = None  # that box, "x,y,w,h,viewport width,viewport height", or None (none on the page)


def run_case(cr: CaseRun) -> list[str] | None:
    """One case: the target, its steps until one fails (the ones a batch carries in one call, _run_batch; any other on
    its own, _run_step), then its end URL, and its image when a step failed or a check got NO MATCH (a passing case
    takes none). The lines to print; None when there is no browser."""
    bodies = _read_bodies(cr, "the case's start") if cr.goto else []
    ok, said = session.pw(["goto", cr.target], _left(cr.deadline)) if cr.goto else (True, "")
    if not ok and "is not open" in said:
        return None
    st = CaseState(lines=[f"{cr.case_id}:", *bodies], label=cr.case_id)
    st.failed = "" if ok else f"start: goto failed: {_error(said)}"
    todo = list(enumerate(cr.steps, 1)) if ok else []
    while todo and not st.failed:
        seg = []
        for k, step in todo if BATCH else ():
            item = batch_item(k, step)
            if item is None:
                break
            seg.append((k, step, item))
        if seg:
            _run_batch(cr, st, seg, last=len(seg) == len(todo))
            todo = todo[len(seg) :]
        else:
            _run_step(cr, st, *todo.pop(0))
    return _case_end(cr, st)


def _clean(text: str) -> str:
    """Text for an image label, secrets redacted (the PNG is never scrubbed afterwards)."""
    return scrub.redact_json_text(scrub.redact(text))


def _checked(cr: CaseRun, st: CaseState, k: int, step: dict, value: str) -> None:
    """A check's value, read: its line, and the first mismatch's locator and label for the image."""
    want = step.get("expect")
    matched = want is None or _matches(step["read"], value, want)
    st.lines.append(
        f"  step {k} check {step['read']} {core.short(step['check'], 100)}: {core.short(value, 200)!r}"
        + ("" if want is None else " match" if matched else f" NO MATCH ({want!r})")
    )
    if not matched and not st.loc:
        shown = " ".join(_clean(value).split())  # redacted before the cut: a cut token no longer matches a pattern
        st.loc, st.label = step["check"], f"{cr.case_id}: {core.short(shown, 60)}"


def _stop(st: CaseState, k: int, step: list | dict, error: str) -> None:
    """Step k stopped the case: its FAILED line names the step whole (a check by what it reads) and why."""
    if isinstance(step, dict):
        name = f"check {step['read']} {core.short(_clean(step['check']), 100)}"
    else:
        name = core.short(_clean(" ".join(step)), 100)
    st.where = f"step {k} {name}"
    st.failed = f"{st.where}: {error}"


def _run_step(cr: CaseRun, st: CaseState, k: int, step: list | dict) -> None:
    """Step k as its own playwright-cli command (a check: polled, check)."""
    st.href, st.boxed = None, False
    if time.monotonic() >= cr.deadline:
        st.failed, st.where = f"step {k}: not started: time cap ({BUDGET} s a call)", f"step {k}"
        return
    if isinstance(step, dict):
        value, err = check(step, cr.deadline)
        if value is None:
            _stop(st, k, step, err)
        else:
            _checked(cr, st, k, step, value)
        return
    if step[0] in NAVIGATIONS:
        st.lines += _read_bodies(cr, f"step {k} {step[0]}")
    targeted = step[0] == "type" and len(_type_words(step)[0]) == 2
    ok, said = _type_into(step, cr.deadline) if targeted else session.pw(step, _left(cr.deadline))
    if not ok:
        _stop(st, k, step, _error(said))
    elif step[0] == "find":
        st.lines.append(f"  step {k} find: {next((x for x in said.splitlines() if x and x[0] != '#'), '')[:200]}")


def _type_into(step: list, deadline: float) -> tuple[bool, str]:
    """A targeted type on its own (a ref, a locator the batch doesn't read), as BATCH_JS types: one read of the field
    (FIELD_JS), a real click on it, Control+a and Backspace only when it holds text (not with --append), then its keys
    (playwright-cli type: each key, no delay) or, with no text, Enter for --submit. (ok, what the failed call said)."""
    (target, text), submit, append = _type_words(step)
    ok, said = session.pw(["--raw", "eval", FIELD_JS, target], _left(deadline))
    field = session.raw_json(said) if ok else None
    if not isinstance(field, dict):
        return False, said if not ok else f"no answer from the page: {said}"
    if not field.get("editable"):
        return False, NOT_TEXT
    calls = [["click", target]]
    calls += [["press", "ControlOrMeta+a"], ["press", "Backspace"]] if field.get("filled") and not append else []
    calls += [["type", text, *(["--submit"] if submit else [])]] if text else [["press", "Enter"]] if submit else []
    for call in calls:
        ok, said = session.pw(call, _left(deadline))
        if not ok:
            return False, said
    return True, ""


def _run_batch(cr: CaseRun, st: CaseState, seg: list, last: bool) -> None:
    """The steps of seg ((k, step, batch_item)) in one run-code (BATCH_JS), read back as _run_step reads its own. The
    case's last batch boxes the first mismatched element: one found before it (when the batch can build its locator),
    else its own first."""
    before = (parse_locator_chain(st.loc) or False) if st.loc else None
    budget = max(0, round((cr.deadline - time.monotonic()) * 1000))
    data = {"steps": [item for _, _, item in seg], "budget": budget, "box": before if last else False}
    data["settle"], data["flush"] = SETTLE_MS, FLUSH_MS
    ok, said = session.pw(
        ["--raw", "run-code", BATCH_JS.replace("__DATA__", json.dumps(data))], budget / 1000 + CLOSE_SECONDS
    )
    res = session.raw_json(said) if ok else None
    if res is None:  # the browser tool failed, or gave no answer: the batch's first step is where it stopped
        _stop(st, seg[0][0], seg[0][1], _error(said) if not ok else f"no answer from the page: {_error(said)}")
        return
    st.href = res["href"] if isinstance(res.get("href"), str) else None
    st.boxed, st.box = "box" in res, res.get("box") if isinstance(res.get("box"), str) else None
    got = {r.get("k"): r for r in res.get("out") or [] if isinstance(r, dict)}
    for k, step, _ in seg:
        r = got.get(k)
        if r is None:
            if res.get("stopped") == k:
                st.failed, st.where = f"step {k}: not started: time cap ({BUDGET} s a call)", f"step {k}"
            else:
                _stop(st, k, step, "no answer from the page")
            return
        if r.get("error"):
            err = _error(str(r["error"]))
            _stop(
                st,
                k,
                step,
                f"the page can't read this locator ({core.short(err, 120)})" if r.get("kind") == "invalid" else err,
            )
            st.hint = HINTS.get(str(r.get("kind")), "")
            return
        if isinstance(step, dict):
            _checked(cr, st, k, step, str(r.get("v")))


def _case_end(cr: CaseRun, st: CaseState) -> list[str]:
    """The case's last lines: a failed step with the snapshot saved there, its end URL (read with the last batch when
    one came last), and the image of a case with a failed step or a NO MATCH (a passing case takes none)."""
    lines = st.lines
    if st.failed:
        hint = [f"  hint: {st.hint}"] if st.hint else []
        lines += [f"  FAILED {st.failed}", *hint, f"  snapshot: {_snapshot(cr.run, cr.case_id)}"]
        st.label = f"{cr.case_id}: stopped, {st.where}"
    elif not st.loc:  # it passed: its end URL alone, no image
        return [*lines, f"  end: {st.href or _href() or '?'}"]
    found, href = (None, st.href) if st.failed else (_on_screen(st.box), st.href) if st.boxed else box(st.loc)
    lines.append(f"  end: {href or _href() or '?'}")
    lines.append(f"  image: {_image(cr.run, cr.case_id, found, st.label)}")
    return lines


def _on_screen(text: str | None) -> tuple[int, int, int, int] | None:
    """(x, y, w, h) of a box 'x,y,w,h,viewport width,viewport height' when it lies on the screen, else None."""
    try:
        x, y, w, h, vw, vh = (round(float(v)) for v in str(text).split(","))
    except (ValueError, OverflowError):
        return None
    return (x, y, w, h) if x < vw and y < vh and x + w > 0 and y + h > 0 else None


def _trace_records(run: Path, slug: str) -> list:
    """The explorer's call trace of this page, oldest first (None for a line that can't be read): the live one
    (qa-out/.active.progress, written around each Bash call) while a marker that has not expired names this run and
    page, else the one the marker's stop kept (<run>/.data/trace-<slug>.jsonl)."""
    qa_out = core.qa_out_of(run)
    live = workspace.run_of(qa_out)
    try:
        alive = live is not None and float(live[0].get("expires") or 0) > _wall_clock()
    except (TypeError, ValueError):
        alive = False
    if live and alive and live[2] == slug and os.path.realpath(live[1]) == os.path.realpath(run):
        return [r for _, r in workspace.trace_lines(qa_out, live[0].get("expires"))]
    try:
        lines = (run / ".data" / f"trace-{slug}.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    return [_json_line(x) for x in lines]


def _json_line(line: str) -> object:
    try:
        return json.loads(line)
    except ValueError:
        return None


def _fresh_from_page_start(run: Path, slug: str) -> bool:
    """Whether the explorer's call trace (_trace_records) shows page-start as the last call that drove the browser: no
    playwright-cli call and no run-cases after it. The URL alone can't say so (a dialog left open, a typed filter). No
    trace, or a line that can't be read: False, and the case loads its page."""
    for r in reversed(_trace_records(run, slug)):
        if r is None:
            return False
        if not isinstance(r, dict) or r.get("t") == "q":  # the guard's request line: no call of its own
            continue
        ran = str(r.get("v") or "").split()
        if r.get("t") == "pw" or "qa-mem:run-cases" in ran:
            return False
        if "qa-mem:page-start" in ran:
            return True
    return False


def run_cases(run_dir: str | Path, slug: str, text: str) -> int:
    """`qa-mem run-cases <run> --slug S --steps '<json>'`: each case of the script (parse) from the brief's target, in
    order, while the call's BUDGET lasts; prints each check's value (and whether it matches `expect`), a failed step
    with the snapshot saved there, the end URL, and the image of a case with a failed step or a NO MATCH. Exit 1: no
    browser open (page-start opens it)."""
    run = runfile._run_dir(run_dir, "run-cases")
    if not re.fullmatch(r"[\w.-]+", slug):
        raise core.BadInput("run-cases: --slug is the brief's `slug:` line")
    fields = workspace.brief_fields(run, slug)
    if not fields.get("run_id"):
        raise core.BadInput(f"run-cases: no brief at {run / '.data' / f'brief-{slug}.md'} (dispatch writes it)")
    if fields.get("mode") != "ticket":
        raise core.BadInput(f"run-cases: a ticket run's tool; this brief's mode is {fields.get('mode') or '?'}")
    may = workspace.brief_may_change(results.read_text(run / ".data" / f"brief-{slug}.md"))
    if may is None:
        raise core.BadInput(
            "run-cases: this brief has no MAY CHANGE block, so nothing says what a script may save: run these cases "
            "by hand"
        )
    hosts = session.qa_config("run-cases")[1]
    target = fields.get("target", "")
    if not core.url_allowed(target, hosts):
        raise core.BadInput(f"run-cases: the brief's target is not on allowedHosts: {target}")
    script = parse(text, results.given_cases(run, slug), hosts)
    if may:
        _may_change_rules(script)
    start = time.monotonic()
    deadline, left = start + BUDGET, []
    # page-start left the page at the target and nothing drove the browser since: no second load then. Only then is
    # the page's URL read first (an eval waits the settle); else the first case's load finds a closed browser
    fresh = _fresh_from_page_start(run, slug)
    ok, said = session.pw(["--raw", "eval", "location.href"], CLOSE_SECONDS) if fresh else (True, "")
    if not ok and "is not open" in said:
        print(f"run-cases: no browser open: run `qa-mem page-start '{target}'` first", file=sys.stderr)
        return 1
    here = session.unwrap_raw(said) if ok and fresh else None
    for k, (cid, case) in enumerate(script.items()):
        if time.monotonic() >= deadline:
            left.append(cid)
            continue
        goto = k > 0 or here not in (target, f"{target}/")
        cr = CaseRun(run=run, slug=slug, case_id=cid, target=target, steps=case, deadline=deadline, goto=goto)
        lines = run_case(cr)
        if lines is None:
            print(f"run-cases: no browser open: run `qa-mem page-start '{target}'` first", file=sys.stderr)
            return 1
        print("\n".join(lines), flush=True)  # a case at a time: a call cut short keeps what it printed
    if left:
        print(f"not reached: {', '.join(left)} (time cap, {BUDGET} s a call): run them in another call")
        from . import plugin_log

        cut = {"run": run.name, "slug": slug, "run_id": fields["run_id"], "reached": len(script) - len(left)}
        plugin_log.notice(run, "run_cases_budget", {**cut, "left": len(left)})
    print(
        f"run-cases: {len(script) - len(left)} case(s) in {round(time.monotonic() - start)} s. Judge each from its "
        "checks (and the image a failed or mismatched case saved), then record it with `qa-mem case`"
    )
    return 0
