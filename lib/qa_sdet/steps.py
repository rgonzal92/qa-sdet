"""`qa-mem run-cases`: a ticket run's given cases from one step script, in one Bash call (found live: about 55 model
turns of 6.5 s a page, most of them one browser command each). The explorer writes the script with the card's locators;
the tool starts each case at the brief's target, runs its steps through playwright-cli, polls each check until its value
comes (no fixed sleep), runs inline capture steps, saves a snapshot where a step failed, takes the image of a case with
a failed step or a NO MATCH, and prints what it read. A passing case keeps no image: none of its own, and its capture
steps' images (taken before its result was known) go at its end. It judges nothing: the explorer reads the checks (and
images) and records each case with `qa-mem case`. Only for a ticket run whose brief has a MAY CHANGE block; with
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

from . import brief_format, core, evidence, locators, results, run_folder, scrub, session, signals, workspace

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
# under MAY CHANGE lines, these name their control by locator (never a ref)
CLICKS = {"click", "dblclick", "drag", "check", "uncheck", "select"}
# the steps that leave the page: the browser drops every answer it held, so they are read first (body-check --all)
NAVIGATIONS = {"goto", "reload", "go-back", "go-forward"}
# the positional words a step of these verbs takes, and the options it may add (any other: none at all)
WORDS = {
    "type": ((1, 2), {"--submit", "--append"}),
    "drag": ((2,), set()),
    "mousewheel": ((2,), set()),
    "keydown": ((1,), set()),
    "keyup": ((1,), set()),
    "select": ((2,), set()),
    "check": ((1,), set()),
    "uncheck": ((1,), set()),
    "hover": ((1,), set()),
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
READS = ("text", "value", "visible", "count")
CHECK_KEYS = {"check", "read", "expect", "timeout"}
CAPTURE_KEYS = {"capture", "target", "label"}
MAX_CASES, MAX_STEPS = 10, 25
POLL, WAIT, MAX_WAIT = 0.3, 5, 8  # seconds between a check's reads; how long it waits by default, and at most
BUDGET = 90  # seconds of steps a call: the explorer's Bash call stops at 120, and closing each case takes a few
STEP_SECONDS, CLOSE_SECONDS = 30, 15
MISSING = "does not match any elements"
# a check's read, on the one element its locator names (a locator that matches several fails: narrow it). `text` is what
# a person sees: a select's chosen option, a field's value (a password's as dots), else the element's text (#232: a
# select's inner text is every option, a field's none)
READ_JS = {
    "text": "el.tagName === 'SELECT' ? [...el.selectedOptions].map(o => o.label).join(', ') "
    ": el.tagName === 'TEXTAREA' ? String(el.value ?? '') "
    ": el.tagName === 'INPUT' ? (/^(checkbox|radio)$/i.test(el.type) ? '' : /^password$/i.test(el.type) "
    "? '\\u2022'.repeat(String(el.value ?? '').length) : String(el.value ?? '')) "
    ": el.innerText ?? el.textContent ?? ''",
    "value": "el.tagName === 'SELECT' ? [...el.selectedOptions].map(o => o.text).join(', ') "
    ": /^(checkbox|radio)$/.test(el.type) ? String(el.checked) : String(el.value ?? '')",
    "visible": "String(el.checkVisibility ? el.checkVisibility({checkVisibilityCSS: true, visibilityProperty: true}) "
    ": el.getClientRects().length > 0)",
}
# Whether a text holds the expected text as a whole, as _holds says: not inside a longer word or number (#233: "13"
# matched "Rows: 130"). A letter or a digit is any script's (\p{L}, \p{N}), as Python's unicodedata reads it.
HOLDS_JS = (
    r"const holds = (g, w) => { const before = /[\p{L}\p{N}]$/u, after = /^[\p{L}\p{N}]/u, "
    r"head = after.test(w), tail = before.test(w); "
    r"for (let i = g.indexOf(w); i >= 0; i = g.indexOf(w, i + 1)) "
    r"if (!(head && before.test(g.slice(0, i))) && !(tail && after.test(g.slice(i + w.length)))) return true; "
    r"return false; };"
)
# The read, again every 100 ms in the page until it matches the expected value (as _matches does) or the time is up, or
# the element leaves the page (a re-render: the next read finds the new one). One playwright-cli process a check, not
# one every POLL. The expected value enters as JSON data; the locator is the eval's target, never code.
READ_POLL_JS = (
    "async el => {{ {holds}const read = () => {read}, want = {want}, end = Date.now() + {ms}; "
    "const norm = s => String(s).split(/[\\s\\x1c-\\x1f\\u0085]+/).filter(Boolean).join(' '); "
    "const hit = v => want === null || ({contains}norm(v) === norm(want)); "
    "let v = read(); while (!hit(v) && el.isConnected && Date.now() < end) {{ "
    "await new Promise(ok => setTimeout(ok, 100)); v = read(); }} return JSON.stringify({{v}}); }}"
)
# A count check: Playwright's own locator, counted (`count()` waits for nothing; the check polls). The locator arrives
# parsed (count_target), as one JSON literal: [frames, spec], each frame [spec of the iframe, nth or null] in order.
# Its text never enters the script.
COUNT_JS = (
    "async page => { const [frames, spec] = __DATA__;\n"
    "const by = (r, s) => s[0] === 'testid' ? r.getByTestId(s[1]) "
    ": s[0] === 'testidre' ? r.getByTestId(new RegExp(s[1], s[2].replace(/[gy]/g, ''))) "
    ": s[0] === 'role' ? r.getByRole(s[1], s[2] === null ? {} : {name: s[2], exact: s[3]}) "
    ": s[0] === 'label' ? r.getByLabel(s[1], {exact: s[2]}) : s[0] === 'text' ? r.getByText(s[1], {exact: s[2]}) "
    ": s[0] === 'attr' ? (s[1] === 'title' ? r.getByTitle(s[2], {exact: s[3]}) "
    ": s[1] === 'placeholder' ? r.getByPlaceholder(s[2], {exact: s[3]}) : r.getByAltText(s[2], {exact: s[3]})) "
    ": r.locator(s[1]);\n"
    "try { let root = page; for (const [f, n] of frames) { const l = by(root, f); "
    "root = (n === null ? l : l.nth(n)).contentFrame(); } return JSON.stringify({n: await by(root, spec).count()}); } "
    "catch (e) { return JSON.stringify({invalid: String(e && e.message || e).slice(0, 200)}); } }"
)
NTH_RE = re.compile(r"(.*)\.nth\((\d{1,3})\)", re.S)


@core.record
class CaseRun:
    """One case of a `run-cases` call."""

    run: Path  # the run folder: qa-out/tickets/<run-folder>, qa-out/runs/<run-folder> or qa-out/<run-folder>
    slug: str  # the brief's slug: the request log and the bodies read are the page's
    case_id: str  # TC-n, as the brief gives it
    target: str  # the brief's target URL (a section's host page URL): each case starts there
    steps: list  # its steps, as parse checked them
    deadline: float  # time.monotonic() after which no step starts (BUDGET)
    goto: bool  # False: the page is at the target already (the first case, right after page-start)
    frames: tuple = ()  # (prefix, its parsed chain) of each frame the brief's FRAME: line names (brief_format.frames)
    route: str = ""  # the brief's route: the page what its steps saw work is saved under (workspace.run_page_route)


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
# (D.last: its end URL is read next, and the next case's body-check reads what the act started). Else the next step's
# own wait covers a late change: Playwright's for its target, the check's polling. Any other act (a hover, a select, a
# box ticked, a typed text, a key) waits the settle only when a capture step or the case's end comes next. Either way the
# action's requests are answered, and those their answers start (a delete, then the list's refetch), up to 3 rounds of
# D.flush each; with none, D.flush catches one started a moment later; a navigation waits for the load. A check polls
# every 100 ms until its value matches or its time is up. No step command: no page snapshot is written, and no settle is
# waited after a check. Its images are evidence's own in-page capture (evidence.TARGET_HELPERS_JS's _shoot, the one
# EVIDENCE_RC runs), taken in the same call: a capture step's where it stands, and the case's at its first NO MATCH
# (D.miss) right after that check; a pass takes none; D.mark: the style the browser draws their boxes in (no Pillow).
# Every step, locator and value is JSON data (__DATA__), never code; the batch stops at the first step that fails. Its
# answer: {out: [{k} | {k, v} | {k, v?, capped} (a check whose wait the time cap cut: the batch stops there) |
# {k, capture: _shoot's answer} | {k, error, kind: missing|strict|invalid|ambiguous|other},
# each with frame/frame2: the D.frames prefix a locator that named no frame was found in], href, urls ({k: the URL its
# step began on, when it changed}), miss? (the case's image, _shoot's answer), stopped? (the step the time cap kept from
# starting)}. A read that found the element but could not finish (it left the page mid-read) keeps the value read before
# it.
BATCH_JS = r"""async page => { const D = __DATA__;
  const END = Date.now() + D.budget, sleep = ms => new Promise(r => setTimeout(r, ms));
  const said = e => String((e && e.message) || e).split('\n').map(x => x.trim()).filter(Boolean).slice(0, 3).join(' ').slice(0, 400);
  const strict = e => /strict mode violation/.test(String(e)), missing = t => '"' + t + '" does not match any elements.';
  __BUILD__
  __HELPERS__
  const build = _build, near = _near, twice = _twice;  // a framed app's lookup (D.frames): evidence's own
  const nearLoc = async c => { const got = await near(c); return Array.isArray(got) ? got[0] : c; };
  // a step's loc (and loc2) as near finds it, polled until its wait ends; nowhere: an act is missing, a check reads once
  // at its end (a negative check, the element gone from everywhere at once, reads it in the frame now). A check keeps
  // when its own wait ends (s.own): the call's cap may end it first
  const place = async s => { const own = Date.now() + (s.read ? s.ms : 5000), until = Math.min(END, own);
    if (s.read) s.own = own;
    const neg = (s.read === 'visible' && s.want === 'false') || (s.read === 'count' && s.want === '0');
    for (const [key, fk, tk] of [['loc', 'frame', 'target'], ['loc2', 'frame2', 'target2']]) {
      if (!s[key]) continue;
      try { build(s[key]); } catch (e) { return null; }  // built() says why
      let got = await near(s[key]);
      while (!got && !neg && Date.now() + 100 < until) { await sleep(100); got = await near(s[key]); }
      if (!got && neg) got = [[...D.frames[0][1], ...s[key]], D.frames[0][0]];
      if (!got && !s.read) return {k: s.k, error: missing(s[tk]), kind: 'missing'};
      if (got && !Array.isArray(got)) return {k: s.k, error: twice(s[tk], got), kind: 'ambiguous'};
      if (got) [s[key], s[fk]] = got; }
    if (s.read) s.ms = Math.max(0, until - Date.now());
    return null; };
  const built = (s, run) => { let L = null;
    try { L = s.loc ? build(s.loc) : null; if (s.loc2) build(s.loc2); } catch (e) { return {k: s.k, error: said(e), kind: 'invalid'}; }
    return run(L); };
  const norm = v => String(v).split(/[\s\x1c-\x1f\u0085]+/).filter(Boolean).join(' ');
  __HOLDS__
  const matches = (read, v, want) => { const g = norm(v), w = norm(want); return read === 'text' && w ? holds(g, w) : g === w; };
  const READ = {text: el => (__TEXT__), value: el => (__VALUE__), visible: el => (__VISIBLE__)};
  const value = async (L, read, ms) => { let n;
    try { n = await L.count(); } catch (e) { throw Object.assign(new Error(said(e)), {kind: 'invalid'}); }
    if (read === 'count') return String(n);
    if (n === 0) return read === 'visible' ? 'false' : null;
    try { return String(await L.evaluate(READ[read], undefined, {timeout: Math.max(250, ms)})); }
    catch (e) { if (strict(e)) throw e; return undefined; } };
  // a check polled until its value comes or its wait ends; one the call's cap ended (capped) has no result to judge
  const check = async (s, L) => { const own = s.own || Date.now() + s.ms, end = Math.min(END, own); let v = null;
    for (;;) {
      try { const got = await value(L, s.read, end - Date.now()); if (got !== undefined) v = got; }
      catch (e) { return {k: s.k, error: said(e), kind: e.kind || (strict(e) ? 'strict' : 'other')}; }
      if (v !== null && (s.want === null || matches(s.read, v, s.want))) return {k: s.k, v};
      if (Date.now() + 100 >= end && own > END) return {k: s.k, ...(v !== null ? {v} : {}), capped: true};
      if (Date.now() + 100 >= end) return v !== null ? {k: s.k, v} : {k: s.k, error: missing(s.target), kind: 'missing'};
      await sleep(100); } };
  const needDebounce = async next => {
    if (!next) return Boolean(D.last);
    if (next.capture !== undefined) return true;
    if (next.read) {
      if (next.want === null) return true;
      try { const v = await value(build(await nearLoc(next.loc)), next.read, 250); return v !== null && v !== undefined && matches(next.read, v, next.want); }
      catch (e) { return false; } }
    if (!next.loc) return false;
    try { return await build(await nearLoc(next.loc)).first().isVisible(); } catch (e) { return false; } };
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
    // a capture next, or the case's end (D.last): what any act starts is drawn first (a tooltip, a debounced filter)
    const late = fn => (next ? next.capture !== undefined : Boolean(D.last)) ? settled(fn, next) : fn();
    try {
      if (s.act === 'click') await settled(() => L.click(o), next);
      else if (s.act === 'dblclick') await settled(() => L.dblclick(o), next);
      else if (s.act === 'drag') await settled(() => L.dragTo(build(s.loc2), o), next);
      else if (s.act === 'type') { if (s.submit) { await typeIn(s, L, o); await enter(); } else await late(() => typeIn(s, L, o)); }
      else if (s.act === 'press') await (s.text === 'Enter' ? enter() : late(() => page.keyboard.press(s.text)));
      else if (s.act === 'keydown') await late(() => page.keyboard.down(s.text));
      else if (s.act === 'keyup') await late(() => page.keyboard.up(s.text));
      else if (s.act === 'mousewheel') await settled(() => page.mouse.wheel(s.dx, s.dy), next);
      else if (s.act === 'select') await late(() => L.selectOption([s.text], o));
      else if (s.act === 'check') await late(() => L.check(o));
      else if (s.act === 'uncheck') await late(() => L.uncheck(o));
      else if (s.act === 'hover') await late(() => L.hover(o));
      else throw new Error('no such step');
      return {k: s.k};
    } catch (e) {
      if (L && !strict(e)) { try { if (await L.count() === 0) return {k: s.k, error: missing(s.target), kind: 'missing'};
        if (s.loc2 && await build(s.loc2).count() === 0) return {k: s.k, error: missing(s.target2), kind: 'missing'}; } catch (x) {} }
      return {k: s.k, error: said(e), kind: strict(e) ? 'strict' : 'other'}; } };
  // an image, evidence's (_shoot), its failure an answer that fails no step
  const shoot = (targets, png, plain) => _shoot(targets, png, plain, D.mark || null).catch(e => ({error: said(e)}));
  const res = {out: [], urls: {}}, out = res.out, urls = res.urls, done = () => Object.assign(res, {href: page.url()});
  let at = null, missed = false;
  for (let i = 0; i < D.steps.length; i++) { const s = D.steps[i];
    if (Date.now() >= END) return Object.assign(done(), {stopped: s.k});
    const u = page.url();
    if (u !== at) { urls[s.k] = u; at = u; }
    if (s.capture !== undefined) { out.push({k: s.k, capture: await shoot(s.targets, s.png || null, [])}); continue; }
    const r = (D.frames ? await place(s) : null) || await built(s, L => (s.read ? check(s, L) : act(s, L, D.steps[i + 1] || null)));
    if (D.frames) Object.assign(r, {...(s.frame ? {frame: s.frame} : {}), ...(s.frame2 ? {frame2: s.frame2} : {}),
      ...(s.frame === '' ? {top: true} : {}), ...(s.frame2 === '' ? {top2: true} : {})});  // top: found in no frame
    out.push(r);
    if (r.error || r.capped) return done();
    // the case's first NO MATCH (D.miss: none yet in an earlier batch): its image now, while what it read is there
    if (s.read && s.want !== null && !missed && !matches(s.read, r.v, s.want)) { missed = true;
      if (D.miss) res.miss = await shoot([{kind: 'locator', value: s.loc, raw: s.target}], D.miss.png, D.miss.plain); }
  }
  return done(); }"""
BATCH_JS = (
    BATCH_JS.replace("__BUILD__", evidence.LOCATOR_BUILD_JS)
    .replace("__HELPERS__", evidence.TARGET_HELPERS_JS)
    .replace("__HOLDS__", HOLDS_JS)
    .replace("__TEXT__", READ_JS["text"])
    .replace("__VALUE__", READ_JS["value"])
    .replace("__VISIBLE__", READ_JS["visible"])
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
    "ambiguous": "it matches both in a frame and outside it: name the frame (the brief's `FRAME:` prefix) or narrow it "
    "by the part of the page it sits in",
}


def _type_words(step: list) -> tuple[list[str], bool, bool]:
    """(the positional words, --submit, --append) of a type step."""
    words = [w for w in step[1:] if w not in ("--submit", "--append")]
    return words, "--submit" in step[1:], "--append" in step[1:]


def batch_item(k: int, step: list | dict) -> dict | None:
    """Step k as a batch carries it (BATCH_JS's data), or None: a navigation, find, tab-select, dialog-dismiss, an option
    but a type's --submit and --append, a ref or a locator parse_locator_chain doesn't read runs on its own."""
    if isinstance(step, dict):
        if "capture" in step:
            raw_t = step.get("target")
            raw_list = [] if raw_t is None else ([raw_t] if isinstance(raw_t, str) else list(raw_t))
            targets = [evidence.locator_target(t) for t in raw_list]
            return {"k": k, "capture": step["capture"], "targets": targets}  # its label is drawn here, not in the page
        loc = locators.parse_locator_chain(step["check"])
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
    locs = (
        [locators.parse_locator_chain(w) for w in words[: 2 if verb == "drag" else 1]]
        if verb in _TARGETED or field
        else []
    )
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
    if locators.REF_RE.fullmatch(loc.strip()):
        return None
    *parts, tail = loc.split(locators.FRAME_MARK)
    frames = []
    for part in parts:
        m = NTH_RE.fullmatch(part.strip())
        spec = locators.parse_locator(m.group(1) if m else part)
        if spec is None:
            return None
        frames.append([spec, int(m.group(2)) if m else None])
    spec = locators.parse_locator(tail)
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
            "select": '["select", "<locator>", "<value>"]',
            "check": '["check", "<locator>"]',
            "uncheck": '["uncheck", "<locator>"]',
            "hover": '["hover", "<locator>"]',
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


def _capture_targets(raw: object, where: str) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        items = [raw]
    elif isinstance(raw, list) and raw and all(isinstance(x, str) for x in raw):
        items = list(raw)
    else:
        raise core.BadInput(f"{where}: `target` is a locator string or non-empty list of locator strings")
    for t in items:
        if not t.strip() or t.startswith("-"):
            raise core.BadInput(f"{where}: `target` locator can't be blank or start with '-'")
        if _unsendable(t):
            raise core.BadInput(
                f"{where}: a locator can't hold a NUL or a lone surrogate (a command line can't carry it)"
            )
        if locators.parse_locator_chain(t) is None:
            raise core.BadInput(f"{where}: can't parse capture target {t!r}")
    return items


def _capture_step(step: dict, where: str) -> None:
    if extra := set(step) - CAPTURE_KEYS:
        raise core.BadInput(f"{where}: a capture takes capture, target and label only, not {', '.join(sorted(extra))}")
    slug = step.get("capture")
    if not isinstance(slug, str) or not run_folder.CAPTURE_SLUG_RE.fullmatch(slug):
        raise core.BadInput(
            f"{where}: `capture` is a filename slug like 'dropdown' (1-60 letters, digits, ., _, -, starting with a "
            "letter; it saves TC-<n>-<slug>.png)"
        )
    _capture_targets(step.get("target"), where)
    label = step.get("label")
    if not isinstance(label, str) or _unsendable(label):
        raise core.BadInput(f"{where}: `label` is a descriptive string describing what the screenshot proves")
    try:
        evidence.validate_label(label)
    except core.BadInput as e:
        raise core.BadInput(f"{where}: {e}") from None


def parse(text: str, given: list[str], hosts: Collection[str]) -> dict[str, list]:
    """The step script, {"TC-1": [step, ...], ...}, or BadInput naming the first thing wrong with it. A step is a
    playwright-cli argument list (a verb of STEP_VERBS, options of STEP_OPTS only, a goto on allowedHosts), a check
    object, or a capture object {"capture": "<slug>", "target"?: "<locator>"|[...], "label": "<text>"}, a slug once a
    case (run_folder.CAPTURE_SLUG_RE)."""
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
        slugs: set[str] = set()  # in any case: a Mac's disk doesn't tell Menu from menu
        for k, step in enumerate(case, 1):
            where = f"run-cases: {cid} step {k}"
            if isinstance(step, dict) and "capture" in step:
                _capture_step(step, where)
                if (slug := step["capture"].lower()) in slugs:
                    raise core.BadInput(f"{where}: the capture {step['capture']!r} is this case's already: one a slug")
                slugs.add(slug)
            elif isinstance(step, dict):
                _check_step(step, where)
            elif isinstance(step, list):
                _list_step(step, where, hosts)
            else:
                raise core.BadInput(
                    f"{where}: a step is a playwright-cli argument list, a check object, or a capture object"
                )
    return script


def _may_change_rules(script: dict[str, list]) -> None:
    """A brief with MAY CHANGE lines: its script may save what they approve, one case a call (each change is judged
    before the next starts), and each click, drag, check, uncheck or select names its controls by locator (a ref names
    no control and goes stale as the page updates; a targeted type may use one: it types only into an editable field).
    BadInput otherwise."""
    if len(script) > 1:
        raise core.BadInput(
            "run-cases: a brief with MAY CHANGE lines runs one case a call (judge and record each change before the "
            "next): split the script"
        )
    for cid, case in script.items():
        for k, step in enumerate(case, 1):
            if not (isinstance(step, list) and step and step[0] in CLICKS):
                continue
            targets = [w for w in step[1:] if not w.startswith("-")]
            if step[0] == "select":
                targets = targets[:1]  # only the target locator, never the option value
            if any(locators.REF_RE.fullmatch(w.strip()) for w in targets):
                raise core.BadInput(
                    f"run-cases: {cid} step {k}: under MAY CHANGE lines a click, drag, check, uncheck or select names "
                    "its control by locator (the card's, or one `find` gave), never by a snapshot ref"
                )


# ---------- the browser ----------
def _left(deadline: float) -> float:
    return max(1.0, min(STEP_SECONDS, deadline - time.monotonic()))


def _error(said: str) -> str:
    return core.short(" ".join(said.replace("### Error", "").split()), 300) or "failed"


def read_js(read: str, want: str | None, ms: int) -> str:
    """The eval of a text, value or visible check: READ_POLL_JS for `ms` milliseconds at most."""
    text = read == "text"
    contains = "want ? holds(norm(v), norm(want)) : " if text else ""
    return READ_POLL_JS.format(
        holds=f"{HOLDS_JS} " if text else "", read=READ_JS[read], want=json.dumps(want), ms=ms, contains=contains
    )


def _read(loc: str, read: str, want: str | None, end: float) -> tuple[str | None, str]:
    """(the value read, "") or (None, why not). A count is read once (check polls it); any other read waits in the
    page until `end` for the expected value."""
    if read == "count":
        a = session.page_script(COUNT_JS, count_target(loc), timeout=_left(end))
        r = a.obj
        if r is None:
            return None, _error(a.why())
        if r.get("invalid"):
            return None, f"the page can't read this locator ({core.short(str(r['invalid']), 120)})"
        n = r.get("n")
        return str(n if isinstance(n, int) else 0), ""
    wait = max(0.0, end - time.monotonic())
    a = session.page_script(read_js(read, want, round(wait * 1000)), target=loc, timeout=_left(end) + CLOSE_SECONDS)
    if a.failure and a.failure != session.NO_ANSWER:
        return ("false", "") if read == "visible" and MISSING in a.said else (None, _error(a.said))
    r = a.obj
    return (str(r["v"]), "") if r is not None and "v" in r else (None, _error(a.why()))


# Whitespace class matching JS `/[\s\x1c-\x1f\u0085]+/` across all Unicode code points (Python `\s` already includes
# \x1c-\x1f and \u0085; adding U+FEFF matches JS `\s` identically so page checks and Python _matches never disagree).
_WS_RE = re.compile(r"[\s\ufeff]+")


def _matches(read: str, value: str, want: str) -> bool:
    """A text holds the expected text as a whole word or number (_holds; whitespace collapsed, as a person reads it; an
    empty expected text is an empty text, not every text); a value, a count or visible is it."""
    got, want = _WS_RE.sub(" ", value).strip(), _WS_RE.sub(" ", want).strip()
    return _holds(got, want) if read == "text" and want else got == want


def _holds(got: str, want: str) -> bool:
    """Whether `got` holds `want` somewhere not inside a longer word or number: where `want` begins (or ends) with a
    letter or a digit, the character before (after) it is none ("13" is not in "Rows: 130", "1 item" not in "11
    items"). HOLDS_JS is the page's copy."""
    import unicodedata

    word = lambda c: bool(c) and unicodedata.category(c)[0] in "LN"
    head, tail, n = word(want[:1]), word(want[-1:]), len(want)
    i = got.find(want)
    while i >= 0:
        if not (head and word(got[i - 1 : i])) and not (tail and word(got[i + n : i + n + 1])):
            return True
        i = got.find(want, i + 1)
    return False


def _capped(value: object) -> str:
    """Why a check the call's time cap cut is no result: what it read last, if anything."""
    last = f"; last read {core.short(str(value), 200)!r}" if value is not None else ""
    return f"not finished: time cap ({BUDGET} s a call){last}"


def _places(loc: str, frames: tuple, end: float) -> tuple[list[str], str]:
    """Where a step run on its own finds `loc` on a framed app (evidence.tool_places: each of the brief's frames, then
    the top document, through the tool's own locator, as the batch's _near looks): (the targets, "") or ([], why)."""
    found, closed = evidence.tool_places(loc, frames, _left(end))
    return (found, "") if closed is None else ([], _error(closed.said))


def check(step: dict, deadline: float, frames: tuple = ()) -> tuple[str | None, str, str]:
    """A check step: its value read until it matches `expect` (with none: until there is one) or its timeout ends; in the
    page once the element is there (read_js), again every POLL seconds while it is missing or after it left the page.
    On a framed app (`frames`) a bare locator is read where it is found (_places): in two places it fails; nowhere, a
    negative check reads it in the first frame (it is not shown), any other in the top document (it is missing).
    (the last value, "", the target read) then, a mismatch included: that is a result to judge. (None, why, target)
    when the element never answered, or answered with an error no wait mends (several matches, a locator it can't
    parse), or the call's time cap, not its own timeout, ended its wait (_capped: no result to judge)."""
    loc, read, want = step["check"], step["read"], step.get("expect")
    own = time.monotonic() + float(step.get("timeout", WAIT))
    end = min(deadline, own)
    negative = (read == "visible" and want == "false") or (read == "count" and want == "0")
    while True:
        found, err = _places(loc, frames, end)
        if err or len(found) > 1:
            return None, err or evidence.twice(loc, found), loc
        target = found[0] if found else frames[0][0] + loc if negative else loc
        value, err = _read(target, read, want, end)
        if err and MISSING not in err:
            return None, err, target
        if value is not None and (want is None or _matches(read, value, want)):
            return value, "", target
        if time.monotonic() + POLL >= end and own > deadline:
            return None, _capped(value), target
        if time.monotonic() + POLL >= end:
            return (value, "", target) if value is not None else (None, err, target)
        time.sleep(POLL)


def _snapshot(run: Path, cid: str) -> str:
    """The page as the case stopped, saved whole to scratch/<id>-fail.yml for the explorer to grep. playwright-cli
    writes the file itself: a big page never comes through this process's pipe."""
    folder = run / "scratch"
    if folder.is_symlink():
        return "none (scratch/ is a link)"
    folder.mkdir(exist_ok=True)
    f = folder / f"{cid}-fail.yml"
    if f.is_symlink():
        return f"none ({f.name} is a link)"
    f.unlink(missing_ok=True)  # an earlier attempt's: the file is this call's or none
    ok, said = session.pw(["snapshot", f"--filename={f}"], CLOSE_SECONDS)
    if not (ok and f.is_file()):
        core.write(f, f"no snapshot: {_error(said) if not ok else 'nothing was written'}\n")
    return str(f)


def _href() -> str | None:
    """The page's URL, or None when the browser gave none."""
    v = session.page_script("location.href", timeout=CLOSE_SECONDS).data
    return v if isinstance(v, str) else None


# the statuses of a mismatched check's element that take the case's image without the box: every one
UNBOXED_FAIL = ["missing", "hidden", "offscreen", "strict", "invalid", "ambiguous", "occluded"]


def _mark(shots: list[evidence.Shot]) -> str | None:
    """The style the browser draws a batch's images' boxes in, when Pillow won't draw on them (each Shot's pillow,
    evidence.new_shot's; evidence.finish stamps the image); None for a batch that takes no image."""
    return evidence.HIGHLIGHT_STYLE if any(not shot.pillow for shot in shots) else None


def _image(st: CaseState, png: Path, taken: evidence.Taken) -> None:
    """A case image's `image:` or `image_error:` line."""
    if taken.error:
        st.lines.append(f"  image_error: {_error(taken.error)}")
    else:
        st.lines.append(f"  image: {png}" + ("" if taken.label_drawn else " (no label: Pillow is missing)"))


def _shot_locs(step: dict) -> list[str]:
    """A capture step's target locators, as parse checked them (_capture_targets)."""
    raw = step.get("target")
    return [] if raw is None else [raw] if isinstance(raw, str) else list(raw)


def _capture(cr: CaseRun, st: CaseState, step: dict, shot: evidence.Shot | None, res: dict, url: str) -> None:
    """An inline {"capture": ...} step's image as its batch took it (`res`, _shoot's answer), checked and annotated by
    evidence.finish; a failed one prints image_error: and fails nothing. Its line is kept in st.captures: a case that
    passes drops it with the image (_passed). The targets its lookup found are saved as they ran (in a framed app's
    frame, or found outside them)."""
    st.captures.append((shot, len(st.lines)))  # the line it prints next
    if shot is None:
        st.lines.append("  image_error: invalid capture path")
        return
    taken = evidence.finish(shot, res)
    _image(st, shot.png, taken)
    if taken.targets_found:
        _learned_capture(cr, url or taken.href or "", step, taken)


def _learned_capture(cr: CaseRun, url: str, step: dict, taken: evidence.Taken) -> None:
    """A capture step's targets its lookup found, saved as they ran: in the frame each was found in; top when a framed
    app's frames were searched first and it was found in none of them."""
    found = []
    for i, loc in enumerate(_shot_locs(step)):
        f = taken.found_in[i] if i < len(taken.found_in) else None
        found.append((locators.with_frame(loc, f or ""), f == "" and locators.FRAME_MARK not in loc))
    _learned(cr, url, found)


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
    captures: list  # (Shot or None, the index of its line in `lines`) of each capture step that ran (_capture)
    failed: str = ""  # what stopped it, as its FAILED line says ("": nothing)
    where: str = "start"  # the step that stopped it, whole, as the label names it (its locator may hold a colon)
    hint: str = ""  # what to try, when the batch said why its step failed
    loc: str = ""  # the first mismatched check's locator: the image boxes it
    href: str | None = None  # the page's URL as the last batch left it (None: a command of its own ran after it)
    miss: dict | None = None  # the case's image as a batch took it at its first NO MATCH (_shoot's answer)


def run_case(cr: CaseRun) -> list[str] | None:
    """One case: the target, its steps until one fails (the ones a batch carries in one call, _run_batch; any other on
    its own, _run_step), then its end URL and, unless it passed, its image (_case_end). The lines to print; None when
    there is no browser."""
    bodies = _read_bodies(cr, "the case's start") if cr.goto else []
    ok, said = session.pw(["goto", cr.target], _left(cr.deadline)) if cr.goto else (True, "")
    if not ok and session.DISCONNECTED_RE.search(said):
        return None
    st = CaseState(lines=[f"{cr.case_id}:", *bodies], label=cr.case_id, captures=[])
    st.failed = "" if ok else f"start: goto failed: {_error(said)}"
    todo = list(enumerate(cr.steps, 1)) if ok else []
    while todo and not st.failed:
        seg = []
        for k, step in todo:
            item = batch_item(k, step)
            if item is None or not (BATCH or "capture" in item):  # a capture runs in a batch only (_shoot)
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
    return scrub.redact_json_text(scrub.redact_evidence(text))


def _checked(cr: CaseRun, st: CaseState, k: int, step: dict, value: str) -> None:
    """A check's value, read: its line, and the first mismatch's locator and label (the case's image boxes it)."""
    want = step.get("expect")
    matched = want is None or _matches(step["read"], value, want)
    st.lines.append(
        f"  step {k} check {step['read']} {core.short(step['check'], 100)}: {core.short(value, 200)!r}"
        + ("" if want is None else " match" if matched else f" NO MATCH ({want!r})")
    )
    if not matched and not st.loc:
        shown = " ".join(_clean(value).split())  # redacted before the cut: a cut token no longer matches a pattern
        st.loc, st.label = step["check"], f"{cr.case_id}: {core.short(shown, 60) or 'empty'}"


def _stop(st: CaseState, k: int, step: list | dict, error: str) -> None:
    """Step k stopped the case: its FAILED line names the step whole (a check by what it reads) and why."""
    if isinstance(step, dict):
        name = f"check {step['read']} {core.short(_clean(step['check']), 100)}"
    else:
        name = core.short(_clean(" ".join(step)), 100)
    st.where = f"step {k} {name}"
    st.failed = f"{st.where}: {error}"


def _run_step(cr: CaseRun, st: CaseState, k: int, step: list | dict) -> None:
    """Step k as its own playwright-cli command (a check: polled, check). A capture never runs here (run_case)."""
    # shortcut: an act or a check here saves no locator (_learned): it runs alone for a ref or a locator the batch
    # can't read, neither worth saving
    st.href = None
    if time.monotonic() >= cr.deadline:
        st.failed, st.where = f"step {k}: not started: time cap ({BUDGET} s a call)", f"step {k}"
        return
    if isinstance(step, dict):
        value, err, target = check(step, cr.deadline, cr.frames)
        if value is None:
            _stop(st, k, step, err)
        else:
            _checked(cr, st, k, step | {"check": target}, value)  # as it was read: the case's image boxes it there
        return
    if step[0] in NAVIGATIONS:
        st.lines += _read_bodies(cr, f"step {k} {step[0]}")
    placed, err = _placed(cr, step)
    if err:
        _stop(st, k, step, err)
        return
    targeted = step[0] == "type" and len(_type_words(step)[0]) == 2
    ok, said = _type_into(placed, cr.deadline) if targeted else session.pw(placed, _left(cr.deadline))
    if not ok:
        _stop(st, k, step, _error(said))
    elif step[0] == "find":
        st.lines.append(f"  step {k} find: {next((x for x in said.splitlines() if x and x[0] != '#'), '')[:200]}")


def _placed(cr: CaseRun, step: list) -> tuple[list, str]:
    """An act run on its own, its target locators (a drag's two) where they are on a framed app (_places), each looked
    for again while it is nowhere, for 5 s at most as the batch waits (then as written: the tool says it is missing):
    (the step to run, "") or (step, why: in two places, or the browser gone)."""
    words = [i for i, w in enumerate(step) if i and not OPTION_RE.match(w)]
    field = step[0] == "type" and len(words) == 2
    out = list(step)
    for i in words[: 2 if step[0] == "drag" else 1 if step[0] in _TARGETED or field else 0]:
        until = min(cr.deadline, time.monotonic() + 5)
        found, err = _places(step[i], cr.frames, until)
        while not (err or found) and time.monotonic() + POLL < until:
            time.sleep(POLL)
            found, err = _places(step[i], cr.frames, until)
        if err or len(found) > 1:
            return step, err or evidence.twice(step[i], found)
        out[i] = found[0] if found else step[i]
    return out, ""


def _type_into(step: list, deadline: float) -> tuple[bool, str]:
    """A targeted type on its own (a ref, a locator the batch doesn't read), as BATCH_JS types: one read of the field
    (FIELD_JS), a real click on it, Control+a and Backspace only when it holds text (not with --append), then its keys
    (playwright-cli type: each key, no delay) or, with no text, Enter for --submit. (ok, what the failed call said)."""
    (target, text), submit, append = _type_words(step)
    a = session.page_script(FIELD_JS, target=target, timeout=_left(deadline))
    field = a.obj
    if field is None:
        return False, a.why()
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
    """The steps of seg ((k, step, batch_item)) in one run-code (BATCH_JS), read back as _run_step reads its own. Its
    capture steps' images are taken in it; the case's image too, at its first NO MATCH (D.miss, until one has). In the
    case's last batch (`last`, D.last) its last act waits the settle before the end URL is read."""
    st.href = None
    budget = max(0, round((cr.deadline - time.monotonic()) * 1000))
    items, cap_shots = [], {}
    for k, step, item in seg:
        entry = dict(item)
        if "capture" in entry:
            try:
                png = run_folder.new_image(cr.run, cr.case_id, entry["capture"])
                shot = evidence.new_shot(png, _clean(step["label"]))
            except core.BadInput:
                shot = None
            cap_shots[k] = shot
            if shot is not None:
                entry["png"] = str(shot.to_write())  # evidence.finish names it once checked
        items.append(entry)
    data: dict = {"steps": items, "budget": budget, "settle": SETTLE_MS, "flush": FLUSH_MS}
    if cr.frames:  # a framed app: a locator that names no frame is looked for in its frame first
        data["frames"] = [list(f) for f in cr.frames]
    try:  # the case's image at a NO MATCH, at its staged name (evidence.finish names it once checked); none once a NO
        # MATCH took it. Its label is the case end's (_case_end): here only its staged name is read
        case_shot = None if st.loc else evidence.new_shot(run_folder.new_image(cr.run, cr.case_id), "")
    except core.BadInput:
        case_shot = None
    planned = [shot for shot in (*cap_shots.values(), case_shot) if shot is not None]
    if mark := _mark(planned):
        data["mark"] = mark
    if case_shot:
        data["miss"] = {"png": str(case_shot.to_write()), "plain": UNBOXED_FAIL}
    if last:
        data["last"] = True
    a = session.page_script(BATCH_JS, data, timeout=budget / 1000 + CLOSE_SECONDS)
    res = a.obj
    if res is None:  # the browser tool failed, or gave no answer: the batch, not one of its steps
        _torn(st, seg, _error(a.why()), planned)
        return
    st.href = res["href"] if isinstance(res.get("href"), str) else None
    if isinstance(res.get("miss"), dict):
        st.miss = res["miss"]
    got = {r.get("k"): r for r in res.get("out") or [] if isinstance(r, dict)}
    urls, url = res.get("urls"), ""
    urls = urls if isinstance(urls, dict) else {}
    for k, step, item in seg:
        r = got.get(k)
        url = str(urls.get(str(k)) or url)  # the page the step began on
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
        if r.get("capped"):  # the call's time cap ended its wait: no result to judge, no NO MATCH
            _stop(st, k, step, _capped(r.get("v")))
            return
        if isinstance(step, dict):
            if "capture" in step:
                cap = r.get("capture")
                _capture(cr, st, step, cap_shots.get(k), cap if isinstance(cap, dict) else {}, url)
                continue
            # as it ran: the case's image boxes it in its frame
            _checked(
                cr,
                st,
                k,
                step | {"check": locators.with_frame(step["check"], str(r.get("frame") or ""))},
                str(r.get("v")),
            )
        _learned(cr, url, _worked(item, r))


def _torn(st: CaseState, seg: list, why: str, planned: list[evidence.Shot]) -> None:
    """A batch whose call failed (the browser tool failed, was cut by its time limit or gave no answer): it stopped the
    case, and no one step of it is named. The images it planned (`planned`: each capture step's, the case image's when
    it could take it) are finished as the call that gave no answer (evidence.finish): one it wrote before it was cut
    was never checked or annotated, and goes."""
    for shot in planned:
        evidence.finish(shot, None, why)
    first, last = seg[0][0], seg[-1][0]
    st.where = f"steps {first}-{last}" if last != first else f"step {first}"
    st.failed = f"{st.where}: the batch failed: {why}"


def _worked(item: dict, r: dict) -> list[tuple[str, bool]]:
    """(locator, top) for each locator a passing batch step showed work: an act's target(s), a check that found its
    one element (a capture's: _captured). As it ran: in the frame it was found in; top when a framed app's frames were
    searched first and it was found in none of them (the shell's own control)."""
    framed = [(item.get("target"), r.get("frame"), r.get("top")), (item.get("target2"), r.get("frame2"), r.get("top2"))]
    if item.get("read"):
        v, read = r.get("v"), item["read"]
        found = v is not None and (read in ("text", "value") or v == {"visible": "true", "count": "1"}[read])
        framed = framed[:1] if found else []
    return [(locators.with_frame(t, str(f or "")), top is True) for t, f, top in framed if t]


def _learned(cr: CaseRun, url: str, locs: list[tuple[str, bool]]) -> None:
    """Each locator a step saw work, for ingest to save under the page its step began on (never a ref)."""
    route = workspace.run_page_route(url, cr.route) if url else ""
    for loc, top in locs:
        if route and not locators.REF_RE.fullmatch(loc.strip()):
            rec = {"route": route, "locator": loc, "source": "run-cases", "exact": True}
            locators.append_auto_locator(cr.run, cr.slug, rec | {"top": True} if top else rec)


def _passed(cr: CaseRun, st: CaseState) -> list[str]:
    """A passing case's last lines: its end URL, and no image. Its capture steps' images (taken before its result was
    known) go with their lines, and so does every image of the case an earlier call left, its own name's and its
    captures' (#169: the report finds a case's images by name, results.case_evidence_paths, a sibling case's left
    alone, and would cite them for this pass; never a bug's): each removed as evidence.finish removes a failed image."""
    why = "a passing case keeps no image"
    for shot, _ in st.captures:
        if shot is not None:
            evidence.finish(shot, None, why)
    earlier = [Path(rel).name for rel in results.case_evidence_paths(cr.run, {"id": cr.case_id})]
    for slug in ("", *(run_folder.image_slug(n, cr.case_id) for n in earlier if not run_folder.is_bug_image(n))):
        try:
            evidence.finish(evidence.new_shot(run_folder.new_image(cr.run, cr.case_id, slug or ""), ""), None, why)
        except core.BadInput:  # no evidence folder it may write in, or a name it may not touch
            pass
    dropped = {at for _, at in st.captures}
    lines = [line for i, line in enumerate(st.lines) if i not in dropped]
    return [*lines, f"  end: {st.href or _href() or '?'}"]


def _case_end(cr: CaseRun, st: CaseState) -> list[str]:
    """The case's last lines: a passing case's end URL alone (_passed); else a failed step with the snapshot saved
    there, its end URL and the case's image: boxing the first mismatched element, as a batch took it at the mismatch
    (st.miss), or taken now; the page as it stands after a failed step (which replaces a NO MATCH's). Either way
    evidence checks and annotates it (evidence.finish)."""
    if not st.failed and not st.loc:
        return _passed(cr, st)
    lines = st.lines
    if st.failed:
        if cr.goto and st.where.startswith("step 1 ") and st.hint == HINTS["missing"]:  # a dialog opened by hand went
            st.hint += " (run-cases navigated to target first; include steps to open any dialog or menu)"
        hint = [f"  hint: {st.hint}"] if st.hint else []
        lines += [f"  FAILED {st.failed}", *hint, f"  snapshot: {_snapshot(cr.run, cr.case_id)}"]
        st.label = f"{cr.case_id}: stopped, {st.where}"
    try:
        png = run_folder.new_image(cr.run, cr.case_id)
    except core.BadInput as e:
        lines += [f"  end: {st.href or _href() or '?'}", f"  image_error: {str(e).removeprefix('evidence: ')}"]
        return lines
    shot = evidence.new_shot(png, st.label, fallback_plain=True)
    if st.miss is not None and st.failed:  # a step failed after the NO MATCH: the page as it stopped instead
        evidence.finish(shot, None, "a step failed after the NO MATCH: the page as it stopped instead")
    if st.miss is not None and not st.failed:  # a batch took it at the NO MATCH
        taken = evidence.finish(shot, st.miss)
    elif st.failed:
        taken = evidence.screenshot(shot, CLOSE_SECONDS)
    else:  # a NO MATCH a check of its own read: the image's lookup reads the end URL too
        frames, targets = [list(f) for f in cr.frames] or None, [evidence.locator_target(st.loc)]
        taken = evidence.capture(shot, targets, CLOSE_SECONDS, frames=frames, plain=UNBOXED_FAIL, mark=True)
    lines.append(f"  end: {st.href or taken.href or _href() or '?'}")
    _image(st, png, taken)
    return lines


def _trace_records(run: Path, slug: str) -> list:
    """The explorer's call trace of this page, oldest first (None for a line that can't be read): the live one
    (qa-out/.active.progress, written around each Bash call) while a marker that has not expired names this run and
    page, else the one the marker's stop kept (run_folder.trace)."""
    qa_out = core.qa_out_of(run)
    live = run_folder.named_run(qa_out, _wall_clock())
    if live and live.live and live.slug == slug and os.path.realpath(live.run) == os.path.realpath(run):
        return [r for _, r in workspace.trace_lines(qa_out, live.marker.get("expires"))]
    try:
        lines = run_folder.trace(run, slug).read_text(encoding="utf-8").splitlines()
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
    """`qa-mem run-cases <run-folder> --slug S --steps '<json>'`: each case of the script (parse) from the brief's target, in
    order, while the call's BUDGET lasts; prints each check's value (and whether it matches `expect`), a failed step
    with the snapshot saved there, the end URL, and the image of a case with a failed step or a NO MATCH. Exit 1: no
    browser open (page-start opens it)."""
    run = run_folder.require_dir(run_dir, "run-cases")
    if not run_folder.is_slug(slug):
        raise core.BadInput("run-cases: --slug is the brief's `slug:` line")
    fields = run_folder.brief_fields(run, slug)
    if not fields.run_id:
        raise core.BadInput(f"run-cases: no brief at {run_folder.brief(run, slug)} (dispatch writes it)")
    # a precheck reads only: its brief's cases line names the cases it checks, never ones to drive (found by the audit)
    if run_folder.mode(fields.mode) is None or run_folder.is_precheck(fields.mode):
        raise core.BadInput(f"run-cases: a run's given cases' tool; this brief's mode is {fields.mode or '?'}")
    if not results.given_cases(run, slug):
        raise core.BadInput("run-cases: this brief gives no case to run (its `cases:` line)")
    brief = results.read_text(run_folder.brief(run, slug))
    may = brief_format.may_change(brief)
    if may is None:
        raise core.BadInput(
            "run-cases: this brief has no MAY CHANGE block, so nothing says what a script may save: run these cases "
            "by hand"
        )
    hosts = session.qa_config("run-cases")[1]
    target = fields.target
    if not core.url_allowed(target, hosts):
        raise core.BadInput(f"run-cases: the brief's target is not on allowedHosts: {target}")
    script = parse(text, results.given_cases(run, slug), hosts)
    if may:
        _may_change_rules(script)
    # run-cases looks for a locator that names no frame in the brief's frames, in its order, before the top document
    frames = tuple(
        (p, c) for p in brief_format.frames(brief) if (c := locators.parse_locator_chain(p[:-1])) and c[-1] == ["frame"]
    )
    start = time.monotonic()
    deadline, left = start + BUDGET, []
    # page-start left the page at the target and nothing drove the browser since: no second load then. Only then is
    # the page's URL read first (an eval waits the settle); else the first case's load finds a closed browser
    fresh = _fresh_from_page_start(run, slug)
    at = session.page_script("location.href", timeout=CLOSE_SECONDS) if fresh else None
    if at is not None and at.failure == session.CLOSED:
        print(f"run-cases: no browser open: run `qa-mem page-start '{target}'` first", file=sys.stderr)
        return 1
    here = at.data if at is not None else None
    # a section's `#/section/...` part is a key, not an address: each case starts on its host page (ADR 0015)
    opens = target.partition("#")[0] if core.section_of(fields.route) else target
    for k, (cid, case) in enumerate(script.items()):
        if time.monotonic() >= deadline:
            left.append(cid)
            continue
        goto = k > 0 or here not in (opens, f"{opens}/")
        cr = CaseRun(
            run=run,
            slug=slug,
            case_id=cid,
            target=opens,
            steps=case,
            deadline=deadline,
            goto=goto,
            frames=frames,
            route=fields.route,
        )
        lines = run_case(cr)
        if lines is None:
            print(f"run-cases: no browser open: run `qa-mem page-start '{target}'` first", file=sys.stderr)
            return 1
        print("\n".join(lines), flush=True)  # a case at a time: a call cut short keeps what it printed
    if left:
        print(f"not reached: {', '.join(left)} (time cap, {BUDGET} s a call): run them in another call")
        from . import plugin_log

        cut = {"run": run.name, "slug": slug, "run_id": fields.run_id, "reached": len(script) - len(left)}
        plugin_log.notice(run, "run_cases_budget", {**cut, "left": len(left)})
    print(
        f"run-cases: {len(script) - len(left)} case(s) in {round(time.monotonic() - start)} s. Judge each from its "
        "checks (and the evidence image(s) saved), then record it with `qa-mem case`"
    )
    return 0
