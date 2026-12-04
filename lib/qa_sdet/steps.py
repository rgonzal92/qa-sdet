"""`qa-mem run-cases`: a ticket run's given cases from one step script, in one Bash call (found live: about 55 model
turns of 6.5 s a page, most of them one browser command each). The explorer writes the script with the card's locators;
the tool starts each case at the brief's target, runs its steps through playwright-cli, polls each check until its value
comes (no fixed sleep), runs inline capture steps, saves a snapshot where a step failed, takes the case's image (auto-
capturing passing cases too when no explicit capture step ran), and prints what it read. It judges nothing: the explorer
reads the checks (and images) and records each case with `qa-mem case`. Only for a ticket run whose brief has a
MAY CHANGE block; with approved lines in it, one case a call and no click by ref. Before each navigation it reads the
answers the browser holds (body-check --all): the page leaving drops them. This module checks each step itself: which
verbs and options a step may use (STEP_VERBS, STEP_OPTS) and where a goto goes (allowedHosts)."""

from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path
from time import time as _wall_clock  # a marker's expiry; `time` is the call's own clock (its tests replace it)

from . import core, evidence, locators, results, runfile, scrub, session, signals, workspace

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
READS = ("text", "value", "visible", "count")
CHECK_KEYS = {"check", "read", "expect", "timeout"}
CAPTURE_KEYS = {"capture", "target", "label"}
CAPTURE_SLUG_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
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
# the iframe's content box in the page that holds it: a box read inside the frame is in the frame's own coordinates
FRAME_BOX_JS = (
    "el => { const r = el.getBoundingClientRect(); return JSON.stringify({box: [r.x + el.clientLeft, "
    "r.y + el.clientTop, r.width, r.height, innerWidth, innerHeight].map(Math.round).join(','), href: location.href}); }"
)


@core.record
class CaseRun:
    """One case of a `run-cases` call."""

    run: Path  # the run folder: qa-out/tickets/<run-folder>, qa-out/runs/<run-folder> or qa-out/<run-folder>
    slug: str  # the brief's slug: the request log and the bodies read are the page's
    case_id: str  # TC-n, as the brief gives it
    target: str  # the brief's target URL: each case starts there
    steps: list  # its steps, as parse checked them
    deadline: float  # time.monotonic() after which no step starts (BUDGET)
    goto: bool  # False: the page is at the target already (the first case, right after page-start)
    frames: tuple = ()  # (prefix, its parsed chain) of each frame the brief's FRAME: line names (_brief_frames)


# Locator parsing lives in evidence.py alongside LOCATOR_BUILD_JS (re-exported here for callers and tests).
parse_locator = evidence.parse_locator
parse_locator_chain = evidence.parse_locator_chain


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
# {k, error, kind: missing|strict|invalid|other}, each with frame/frame2/capFrames: the D.frames prefix a locator that
# named no frame was found in], href, urls ({k: the URL its step began on, when it changed}), box?,
# stopped? (the step the time cap kept from starting)}. A read that found the element but could not finish (it left
# the page mid-read) keeps the value read before it.
BATCH_JS = r"""async page => { const D = __DATA__;
  const END = Date.now() + D.budget, sleep = ms => new Promise(r => setTimeout(r, ms));
  const said = e => String((e && e.message) || e).split('\n').map(x => x.trim()).filter(Boolean).slice(0, 3).join(' ').slice(0, 400);
  const strict = e => /strict mode violation/.test(String(e)), missing = t => '"' + t + '" does not match any elements.';
  __BUILD__
  __HELPERS__
  const build = _build;
  const found = async c => { try { return await build(c).count() > 0; } catch (e) { return false; } };
  // a framed app (D.frames, the brief's FRAME: line): a locator that names no frame, where it is now as [chain, the
  // frame's prefix or '' for the top document], null nowhere, {places} in more than one (a shell's Close and the
  // frame's: either could be the wrong one); [c, null] when there is nothing to choose
  const near = async c => { if (!D.frames || !c || c.some(x => x[0] === 'frame')) return [c, null];
    const at = [];
    for (const [p, f] of D.frames) if (await found([...f, ...c])) at.push([[...f, ...c], p]);
    if (await found(c)) at.push([c, '']);
    return at.length > 1 ? {places: at.map(x => x[1] ? '`' + x[1] + '`' : 'the page outside its frames')} : at[0] || null; };
  const nearLoc = async c => { const got = await near(c); return Array.isArray(got) ? got[0] : c; };
  const twice = (t, got) => '"' + t + '" matches in ' + got.places.join(' and ') + ': name its frame or narrow it';
  // a step's loc (and loc2) as near finds it, polled until its wait ends; nowhere: an act is missing, a check reads once
  // at its end (a negative check, the element gone from everywhere at once, reads it in the frame now)
  const place = async s => { const until = Math.min(END, Date.now() + (s.read ? s.ms : 5000));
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
  const _findLoc = async t => { let L, n;
    try { const got = await near(t.value); if (got && !Array.isArray(got)) return {status: 'ambiguous', target: t.raw, detail: twice(t.raw, got)};
      if (got) [t.value, t.frame] = got; L = build(t.value); n = await L.count(); } catch (e) { return {status: 'invalid', target: t.raw, detail: said(e)}; }
    if (n === 0) return {status: 'missing', target: t.raw};
    if (n > 1) return {status: 'strict', target: t.raw, count: n};
    return {L}; };
  const _prepBox = async (L, raw) => {
    if (typeof L.elementHandle === 'function') return _prepareLocator(L, raw);
    try {
      await L.evaluate(el => { if (el.scrollIntoView) __SCROLL__; }, undefined, {timeout: 2000});
      const r = await L.boundingBox({timeout: 2000});
      if (!r) return {status: 'offscreen', target: raw};
      const [w, h] = await page.evaluate(() => [innerWidth, innerHeight]);
      return {ok: true, box: [Math.round(r.x), Math.round(r.y), Math.max(1, Math.round(r.width)), Math.max(1, Math.round(r.height))], vp: [w, h], dispose: async () => {}};
    } catch (e) { return {status: 'missing', target: raw}; } };
  const captureStep = async s => {
    const resolved = [], cleanup = async () => { for (const r of resolved) await r.dispose(); };
    try {
      for (const t of (s.targets || [])) {
        const found = await _findLoc(t); if (found.status) return {k: s.k, capture: found};
        const prep = await _prepBox(found.L, t.raw); if (prep.status) return {k: s.k, capture: prep};
        resolved.push(prep);
      }
      const boxes = [];
      let [vw, vh] = typeof page.evaluate === 'function' ? await page.evaluate(() => [innerWidth, innerHeight]).catch(() => [0, 0]) : [0, 0];
      for (const r of resolved) {
        if (resolved.length > 1 && r.handle) {
          const m = await _measure(r.handle, r.ownerFrame, r.chain);
          if (m.hidden) return {k: s.k, capture: {status: 'hidden', target: r.raw}};
          if (!m.box) return {k: s.k, capture: {status: 'offscreen', target: r.raw}};
          const occ = await _checkOcc(m);
          if (!occ.ok) return {k: s.k, capture: {status: 'occluded', target: r.raw, occluded: occ.occluded || 'another element'}};
          boxes.push(m.box); [vw, vh] = m.vp;
        } else { boxes.push(r.box); [vw, vh] = r.vp; }
      }
      if (!s.png) return {k: s.k, capture: {boxes, vw, vh, shot: false}};
      await _hideOverlays();
      try { await page.screenshot({path: s.png, type: 'png', scale: 'css', animations: 'disabled'}); }
      catch (e) { return {k: s.k, capture: {boxes, vw, vh, error: said(e)}}; }
      return {k: s.k, capture: {boxes, vw, vh, shot: true}};
    } finally { await cleanup(); } };
  const boxOf = async (L, raw) => {
    const prep = await _prepBox(L, raw);
    if (prep.status) return prep;
    await prep.dispose();
    return {ok: true, box: [...prep.box, ...prep.vp].join(','), vp: prep.vp}; };
  const out = [], urls = {}; let at = null;
  for (let i = 0; i < D.steps.length; i++) { const s = D.steps[i];
    if (Date.now() >= END) return {out, stopped: s.k, href: page.url(), urls};
    const u = page.url();
    if (u !== at) { urls[s.k] = u; at = u; }
    const gone = D.frames && s.capture === undefined ? await place(s) : null;
    const r = gone || (s.capture !== undefined ? await captureStep(s)
      : await built(s, L => (s.read ? check(s, L) : act(s, L, D.steps[i + 1] || null))));
    if (D.frames) Object.assign(r, s.capture !== undefined ? {capFrames: (s.targets || []).map(t => t.frame || '')}
      : {...(s.frame ? {frame: s.frame} : {}), ...(s.frame2 ? {frame2: s.frame2} : {}),
         ...(s.frame === '' ? {top: true} : {}), ...(s.frame2 === '' ? {top2: true} : {})});  // top: found in no frame
    out.push(r);
    if (r.error) return {out, href: page.url(), urls};
  }
  const res = {out, href: page.url(), urls};
  const first = D.steps.find((s, i) => s.read && s.want !== null && !matches(s.read, out[i].v, s.want));
  const hasCap = Boolean(D.hasCapture) || D.steps.some(s => s.capture !== undefined);
  let lastPass = null;
  if (!D.box && !first && !hasCap) {
    for (let i = D.steps.length - 1; i >= 0; i--) {
      const s = D.steps[i];
      if (!s.read) continue;
      const v = out[i] && out[i].v;
      if ((s.read === 'visible' && v === 'false') || (s.read === 'count' && v !== '1')) { lastPass = null; break; }
      lastPass = s; break;
    }
  }
  const boxed = D.box === false ? null : D.box || (first && first.loc) || (lastPass && lastPass.loc) || (!D.box && !first && !hasCap && D.lastLoc) || null;
  const boxedRaw = first ? first.target : lastPass ? lastPass.target : (D.boxRaw || '');
  const wantEndShot = D.box !== false && Boolean(D.endPng) && (Boolean(D.box || first) || !hasCap);
  let endStatus = null;
  if (boxed) {
    const b = await boxOf(build(boxed), boxedRaw);
    if (b.ok) { res.box = b.box; res.vw = b.vp[0]; res.vh = b.vp[1]; }
    else { res.box = null; if (!D.box && !first) endStatus = b; }
  }
  if (wantEndShot) {
    if (endStatus && endStatus.status === 'occluded') res.shotError = endStatus;
    else {
      await _hideOverlays();
      try { await page.screenshot({path: D.endPng, type: 'png', scale: 'css', animations: 'disabled'}); res.shot = true; }
      catch (e) { res.shotError = {error: said(e)}; }
    }
  }
  return res; }"""
BATCH_JS = (
    BATCH_JS.replace("__BUILD__", evidence.LOCATOR_BUILD_JS)
    .replace("__HELPERS__", evidence.TARGET_HELPERS_JS)
    .replace("__TEXT__", READ_JS["text"])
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
            targets = [{"kind": "locator", "value": parse_locator_chain(t), "raw": t} for t in raw_list]
            return {"k": k, "capture": step["capture"], "targets": targets, "label": step["label"]}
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
    if locators.REF_RE.fullmatch(loc.strip()):
        return None
    *parts, tail = loc.split(locators.FRAME_MARK)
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
        if parse_locator_chain(t) is None:
            raise core.BadInput(f"{where}: can't parse capture target {t!r}")
    return items


def _capture_step(step: dict, where: str) -> None:
    if extra := set(step) - CAPTURE_KEYS:
        raise core.BadInput(f"{where}: a capture takes capture, target and label only, not {', '.join(sorted(extra))}")
    slug = step.get("capture")
    if not isinstance(slug, str) or _unsendable(slug) or (slug and not CAPTURE_SLUG_RE.fullmatch(slug)):
        raise core.BadInput(f"{where}: `capture` is '' or a filename slug like 'dropdown' (letters, digits, ., _, -)")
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
    object, or a capture object {"capture": "<slug>", "target"?: "<locator>"|[...], "label": "<text>"}."""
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
                _capture_step(step, where) if "capture" in step else _check_step(step, where)
            elif isinstance(step, list):
                _list_step(step, where, hosts)
            else:
                raise core.BadInput(
                    f"{where}: a step is a playwright-cli argument list, a check object, or a capture object"
                )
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
            ref = (
                isinstance(step, list)
                and step[0] in CLICKS
                and any(locators.REF_RE.fullmatch(w.strip()) for w in step[1:])
            )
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


def _unanswered(a: session.PageAnswer) -> str:
    """Why a page script gave no answer, as a step's failure says it."""
    return f"no answer from the page: {_error(a.said)}" if a.failure == session.NO_ANSWER else _error(a.said)


def read_js(read: str, want: str | None, ms: int) -> str:
    """The eval of a text, value or visible check: READ_POLL_JS for `ms` milliseconds at most."""
    contains = "want ? norm(v).includes(norm(want)) : " if read == "text" else ""
    return READ_POLL_JS.format(read=READ_JS[read], want=json.dumps(want), ms=ms, contains=contains)


def _read(loc: str, read: str, want: str | None, end: float) -> tuple[str | None, str]:
    """(the value read, "") or (None, why not). A count is read once (check polls it); any other read waits in the
    page until `end` for the expected value."""
    if read == "count":
        a = session.page_script(COUNT_JS, count_target(loc), timeout=_left(end))
        r = a.data if isinstance(a.data, dict) else None
        if r is None:
            return None, _error(a.said)
        if r.get("invalid"):
            return None, f"the page can't read this locator ({core.short(str(r['invalid']), 120)})"
        n = r.get("n")
        return str(n if isinstance(n, int) else 0), ""
    wait = max(0.0, end - time.monotonic())
    a = session.page_script(read_js(read, want, round(wait * 1000)), target=loc, timeout=_left(end) + CLOSE_SECONDS)
    if a.failure and a.failure != session.NO_ANSWER:
        return ("false", "") if read == "visible" and MISSING in a.said else (None, _error(a.said))
    r = a.data if isinstance(a.data, dict) else None
    return (str(r["v"]), "") if r is not None and "v" in r else (None, f"no answer from the page: {_error(a.said)}")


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


def _box_read(target: str, js: str) -> tuple[list[int] | None, str | None]:
    """(the six numbers of a BOX_JS or FRAME_BOX_JS read, or None; the URL of the document it ran in, or None)."""
    r = session.page_script(js, target=target, timeout=CLOSE_SECONDS).data
    if not isinstance(r, dict):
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
    prefix, mark, _ = loc.rpartition(locators.FRAME_MARK)
    n, href = _box_read(loc, BOX_JS) if locators.FRAME_MARK not in prefix else (None, None)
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
    v = session.page_script("location.href", timeout=CLOSE_SECONDS).data
    return v if isinstance(v, str) else None


def _capture_png(run: Path, cid: str, slug: str) -> Path:
    (run / "evidence").mkdir(exist_ok=True)
    name = f"{cid}-{slug}.png" if slug else f"{cid}.png"
    return evidence.evidence_png(run / "evidence" / name, must_exist=False)


def _annotate_png(
    png: Path,
    boxes: list[tuple[int, int, int, int]],
    label: str,
    vw: int | None = None,
    vh: int | None = None,
    fallback_plain: bool = False,
) -> tuple[bool, str]:
    """Verify and annotate `png`. Returns (True, path_note) or (False, why) after unlinking bad files."""
    try:
        evidence.verify_capture(png, boxes, vw, vh)
    except core.BadInput as e:
        if fallback_plain and boxes:
            boxes = []
            try:
                evidence.verify_capture(png, [], vw, vh)
            except core.BadInput as e2:
                png.unlink(missing_ok=True)
                return False, _error(str(e2).removeprefix("evidence: "))
        else:
            png.unlink(missing_ok=True)
            return False, _error(str(e).removeprefix("evidence: "))
    try:
        drawn = evidence.annotate(png, boxes, label)
    except core.BadInput as e:
        if fallback_plain and boxes:
            try:
                drawn = evidence.annotate(png, [], label)
            except core.BadInput as e2:
                png.unlink(missing_ok=True)
                return False, _error(str(e2).removeprefix("evidence: "))
        else:
            png.unlink(missing_ok=True)
            return False, _error(str(e).removeprefix("evidence: "))
    return True, str(png) + ("" if drawn else " (no label: Pillow is missing)")


def _emit_image(st: CaseState, ok: bool, msg: str) -> None:
    st.lines.append(f"  image: {msg}" if ok else f"  image_error: {msg}")


def _finish_image(
    cr: CaseRun, st: CaseState, found: tuple[int, int, int, int] | None, label: str, fallback_plain: bool
) -> tuple[bool, str]:
    """Ensure evidence/<cid>.png exists (taking screenshot if batch didn't already), then verify & annotate."""
    try:
        png = _capture_png(cr.run, cr.case_id, "")
    except core.BadInput as e:
        return False, str(e).removeprefix("evidence: ")
    if not st.shot:
        ok, said = session.pw(["screenshot", f"--filename={png}"], CLOSE_SECONDS)
        if not ok:
            return False, f"screenshot failed: {_error(said)}"
    if not (png.is_file() and png.stat().st_size > 0):
        return False, "screenshot failed: no image was written"
    return _annotate_png(png, [found] if found else [], label, st.shot_vw, st.shot_vh, fallback_plain=fallback_plain)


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
    last_loc: str = ""  # the last boxable passing check's locator (auto passing-case end capture)
    pass_label: str = ""  # descriptive label from the last passing check (TC-<n> PASS: ...)
    last_action: str = ""  # fallback action summary when a passing case has no checks
    has_capture: bool = False  # True once an explicit {"capture": ...} step ran in this case
    href: str | None = None  # the page's URL as the last batch left it (None: a command of its own ran after it)
    boxed: bool = False  # the last batch read the end element's box (box), at the case's end
    box: str | None = None  # that box, "x,y,w,h,viewport width,viewport height", or None (none on the page)
    shot: bool = False  # the last batch already wrote evidence/<cid>.png inside run-code
    shot_vw: int | None = None  # viewport width reported with shot/box
    shot_vh: int | None = None  # viewport height reported with shot/box
    shot_error: str = ""  # non-empty when the last batch's end capture failed (e.g. occluded)


def run_case(cr: CaseRun) -> list[str] | None:
    """One case: the target, its steps until one fails (the ones a batch carries in one call, _run_batch; any other on
    its own, _run_step), then its end URL, and its image when a step failed or a check got NO MATCH (a passing case
    takes none). The lines to print; None when there is no browser."""
    bodies = _read_bodies(cr, "the case's start") if cr.goto else []
    ok, said = session.pw(["goto", cr.target], _left(cr.deadline)) if cr.goto else (True, "")
    if not ok and session.DISCONNECTED_RE.search(said):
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
    """A check's value, read: its line, first mismatch's locator/label, and last passing check for auto capture."""
    want = step.get("expect")
    matched = want is None or _matches(step["read"], value, want)
    st.lines.append(
        f"  step {k} check {step['read']} {core.short(step['check'], 100)}: {core.short(value, 200)!r}"
        + ("" if want is None else " match" if matched else f" NO MATCH ({want!r})")
    )
    shown = " ".join(_clean(value).split())  # redacted before the cut: a cut token no longer matches a pattern
    if not matched and not st.loc:
        st.loc, st.label = step["check"], f"{cr.case_id}: {core.short(shown, 60) or 'empty'}"
    elif matched:
        read = step["read"]
        if read in ("visible", "count"):
            st.pass_label = f"{cr.case_id} PASS: {core.short(_clean(step['check']), 40)} {read}={shown}"
        else:
            st.pass_label = f"{cr.case_id} PASS: {core.short(shown, 60) or f'{read} empty'}"
        st.last_loc = (
            "" if (read == "visible" and value == "false") or (read == "count" and value != "1") else step["check"]
        )


def _stop(st: CaseState, k: int, step: list | dict, error: str) -> None:
    """Step k stopped the case: its FAILED line names the step whole (a check by what it reads) and why."""
    if isinstance(step, dict):
        name = f"check {step['read']} {core.short(_clean(step['check']), 100)}"
    else:
        name = core.short(_clean(" ".join(step)), 100)
    st.where = f"step {k} {name}"
    st.failed = f"{st.where}: {error}"


def _capture_standalone(cr: CaseRun, st: CaseState, step: dict) -> None:
    """Run an inline {"capture": ...} step without batching: prints image: or image_error:, never fails the case."""
    st.has_capture = True
    try:
        png = _capture_png(cr.run, cr.case_id, step["capture"])
    except core.BadInput as e:
        st.lines.append(f"  image_error: {str(e).removeprefix('evidence: ')}")
        return
    raw_t = step.get("target")
    targets = [] if raw_t is None else ([raw_t] if isinstance(raw_t, str) else list(raw_t))
    boxes: list[tuple[int, int, int, int]] = []
    for t in targets:
        found, _ = box(t)
        if found is None:
            st.lines.append(f"  image_error: the element {t!r} is missing or offscreen: nothing saved")
            return
        boxes.append(found)
    ok, said = session.pw(["screenshot", f"--filename={png}"], CLOSE_SECONDS)
    if not ok:
        st.lines.append(f"  image_error: screenshot failed: {_error(said)}")
        return
    ok, msg = _annotate_png(png, boxes, _clean(step["label"]))
    _emit_image(st, ok, msg)


def _run_step(cr: CaseRun, st: CaseState, k: int, step: list | dict) -> None:
    """Step k as its own playwright-cli command (a check: polled, check; a capture: inline screenshot)."""
    # shortcut: saves no locator (_learned): a step runs alone for a ref or a locator the batch can't read, neither worth
    # saving; capture here too if a stable form ever lands on this path
    st.href, st.boxed, st.box, st.shot, st.shot_vw, st.shot_vh, st.shot_error = (
        None,
        False,
        None,
        False,
        None,
        None,
        "",
    )
    if time.monotonic() >= cr.deadline:
        st.failed, st.where = f"step {k}: not started: time cap ({BUDGET} s a call)", f"step {k}"
        return
    if isinstance(step, dict):
        if "capture" in step:
            _capture_standalone(cr, st, step)
            return
        value, err = check(step, cr.deadline)
        if value is None:
            _stop(st, k, step, err)
        else:
            _checked(cr, st, k, step, value)
        return
    if step[0] in NAVIGATIONS:
        st.lines += _read_bodies(cr, f"step {k} {step[0]}")
        st.last_loc = ""
    targeted = step[0] == "type" and len(_type_words(step)[0]) == 2
    ok, said = _type_into(step, cr.deadline) if targeted else session.pw(step, _left(cr.deadline))
    if not ok:
        _stop(st, k, step, _error(said))
    else:
        st.last_action = core.short(_clean(" ".join(step)), 60)
        if step[0] == "find":
            st.lines.append(f"  step {k} find: {next((x for x in said.splitlines() if x and x[0] != '#'), '')[:200]}")


def _type_into(step: list, deadline: float) -> tuple[bool, str]:
    """A targeted type on its own (a ref, a locator the batch doesn't read), as BATCH_JS types: one read of the field
    (FIELD_JS), a real click on it, Control+a and Backspace only when it holds text (not with --append), then its keys
    (playwright-cli type: each key, no delay) or, with no text, Enter for --submit. (ok, what the failed call said)."""
    (target, text), submit, append = _type_words(step)
    a = session.page_script(FIELD_JS, target=target, timeout=_left(deadline))
    field = a.data if isinstance(a.data, dict) else None
    if field is None:
        return False, a.said if a.failure != session.NO_ANSWER else f"no answer from the page: {a.said}"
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


def _capture_result(cr: CaseRun, st: CaseState, step: dict, png: Path | None, cap: dict) -> None:
    """Handle one inline capture step result returned by BATCH_JS without failing the case."""
    st.has_capture = True
    if png is None:
        st.lines.append("  image_error: invalid capture path")
        return
    if err := evidence._status_error(cap):
        png.unlink(missing_ok=True)
        st.lines.append(f"  image_error: {err}")
        return
    boxes = evidence._boxes_of(cap)
    if not cap.get("shot"):
        ok, said = session.pw(["screenshot", f"--filename={png}"], CLOSE_SECONDS)
        if not ok:
            st.lines.append(f"  image_error: screenshot failed: {_error(said)}")
            return
    if not (png.is_file() and png.stat().st_size > 0):
        st.lines.append("  image_error: screenshot failed: no image was written")
        return
    vw = cap.get("vw") if isinstance(cap.get("vw"), int) else None
    vh = cap.get("vh") if isinstance(cap.get("vh"), int) else None
    ok, msg = _annotate_png(png, boxes, _clean(step["label"]), vw, vh)
    _emit_image(st, ok, msg)


def _run_batch(cr: CaseRun, st: CaseState, seg: list, last: bool) -> None:
    """The steps of seg ((k, step, batch_item)) in one run-code (BATCH_JS), read back as _run_step reads its own. The
    case's last batch resolves the end box (first mismatch, or last passing check) and captures evidence/<cid>.png."""
    st.href, st.boxed, st.box, st.shot, st.shot_vw, st.shot_vh, st.shot_error = (
        None,
        False,
        None,
        False,
        None,
        None,
        "",
    )
    before = (parse_locator_chain(st.loc) or False) if st.loc else None
    budget = max(0, round((cr.deadline - time.monotonic()) * 1000))
    items, cap_pngs = [], {}
    for k, _, item in seg:
        entry = dict(item)
        if "capture" in entry:
            try:
                p = _capture_png(cr.run, cr.case_id, entry["capture"])
            except core.BadInput:
                p = None
            cap_pngs[k] = p
            if p is not None:
                entry["png"] = str(p)
        items.append(entry)
    data: dict = {"steps": items, "budget": budget, "box": before if last else False}
    data["settle"], data["flush"] = SETTLE_MS, FLUSH_MS
    if cr.frames:  # a framed app: a locator that names no frame is looked for in its frame first
        data["frames"] = [list(f) for f in cr.frames]
    if last:
        try:
            data["endPng"] = str(_capture_png(cr.run, cr.case_id, ""))
        except core.BadInput:
            pass
        if st.has_capture:
            data["hasCapture"] = True
        if not st.loc and not st.has_capture and st.last_loc:
            if parsed := parse_locator_chain(st.last_loc):
                data["lastLoc"] = parsed
                data["boxRaw"] = st.last_loc
        elif st.loc:
            data["boxRaw"] = st.loc
    a = session.page_script(BATCH_JS, data, timeout=budget / 1000 + CLOSE_SECONDS)
    res = a.data if isinstance(a.data, dict) else None
    if res is None:  # the browser tool failed, or gave no answer: the batch's first step is where it stopped
        _stop(st, seg[0][0], seg[0][1], _unanswered(a))
        return
    st.href = res["href"] if isinstance(res.get("href"), str) else None
    st.boxed, st.box = "box" in res, res.get("box") if isinstance(res.get("box"), str) else None
    st.shot = res.get("shot") is True
    st.shot_vw = res.get("vw") if isinstance(res.get("vw"), int) else None
    st.shot_vh = res.get("vh") if isinstance(res.get("vh"), int) else None
    if isinstance(res.get("shotError"), dict):
        st.shot_error = evidence._status_error(res["shotError"]) or "screenshot failed"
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
        if isinstance(step, dict):
            if "capture" in step:
                cap = r.get("capture")
                _capture_result(cr, st, step, cap_pngs.get(k), cap if isinstance(cap, dict) else {})
            else:  # as it ran: the case's image boxes it in its frame
                _checked(
                    cr,
                    st,
                    k,
                    step | {"check": locators.with_frame(step["check"], str(r.get("frame") or ""))},
                    str(r.get("v")),
                )
        else:
            st.last_action = core.short(_clean(" ".join(step)), 60)
        _learned(cr, url, _worked(item, r))


def _worked(item: dict, r: dict) -> list[tuple[str, bool]]:
    """(locator, top) for each locator a passing batch step showed work: an act's target(s), a check that found its
    one element, a capture's targets once it boxed them. As it ran: in the frame it was found in; top when a framed
    app's frames were searched first and it was found in none of them (the shell's own control)."""
    if "capture" in item:
        cap = r.get("capture")
        if not (isinstance(cap, dict) and not evidence._status_error(cap)):
            return []
        frames = r["capFrames"] if isinstance(r.get("capFrames"), list) else []
        out = []
        for i, t in enumerate(item["targets"]):
            f = frames[i] if i < len(frames) else None
            out.append((locators.with_frame(t["raw"], str(f or "")), f == "" and locators.FRAME_MARK not in t["raw"]))
        return out
    framed = [(item.get("target"), r.get("frame"), r.get("top")), (item.get("target2"), r.get("frame2"), r.get("top2"))]
    if item.get("read"):
        v, read = r.get("v"), item["read"]
        found = v is not None and (read in ("text", "value") or v == {"visible": "true", "count": "1"}[read])
        framed = framed[:1] if found else []
    return [(locators.with_frame(t, str(f or "")), top is True) for t, f, top in framed if t]


def _learned(cr: CaseRun, url: str, locs: list[tuple[str, bool]]) -> None:
    """Each locator a step saw work, for ingest to save under the page its step began on (never a ref)."""
    route = workspace.page_route(url) if url else ""
    for loc, top in locs:
        if route and not locators.REF_RE.fullmatch(loc.strip()):
            rec = {"route": route, "locator": loc, "source": "run-cases", "exact": True}
            locators.append_auto_locator(cr.run, cr.slug, rec | {"top": True} if top else rec)


def _case_end(cr: CaseRun, st: CaseState) -> list[str]:
    """The case's last lines: a failed step with the snapshot saved there, its end URL, and the case's image (auto-
    captured on passing cases too unless explicit capture step(s) ran)."""
    lines = st.lines
    if st.failed:
        if cr.goto and st.where.startswith("step 1 ") and st.hint == HINTS["missing"]:  # a dialog opened by hand went
            st.hint += " (run-cases navigated to target first; include steps to open any dialog or menu)"
        hint = [f"  hint: {st.hint}"] if st.hint else []
        lines += [f"  FAILED {st.failed}", *hint, f"  snapshot: {_snapshot(cr.run, cr.case_id)}"]
        st.label = f"{cr.case_id}: stopped, {st.where}"
    elif not st.loc and st.has_capture:
        return [*lines, f"  end: {st.href or _href() or '?'}"]
    passing = not st.failed and not st.loc
    target_loc = st.last_loc if passing else st.loc
    label = (st.pass_label or f"{cr.case_id} PASS: {st.last_action or 'completed'}") if passing else st.label
    if st.failed:
        found, href = None, st.href
    elif st.boxed:
        found, href = evidence.on_screen(st.box), st.href
    elif target_loc:
        found, href = box(target_loc)
    else:
        found, href = None, st.href
    lines.append(f"  end: {href or _href() or '?'}")
    if st.shot_error and passing:
        lines.append(f"  image_error: {st.shot_error}")
        return lines
    ok, msg = _finish_image(cr, st, found, label, fallback_plain=not passing)
    _emit_image(st, ok, msg)
    return lines


def _brief_frames(brief: str) -> tuple:
    """(prefix, its parsed chain) of each frame the brief's FRAME: line names, in its order (the one most pages load in
    first): run-cases looks for a locator that names no frame in them before the top document."""
    line = re.search(r"^FRAME:.*$", brief, re.M)
    out: dict = {}
    for p in re.findall(r"`([^`]+\.contentFrame\(\)\.)`", line.group() if line else ""):
        if (c := parse_locator_chain(p[:-1])) and c[-1] == ["frame"]:
            out.setdefault(p, c)
    return tuple(out.items())


def _trace_records(run: Path, slug: str) -> list:
    """The explorer's call trace of this page, oldest first (None for a line that can't be read): the live one
    (qa-out/.active.progress, written around each Bash call) while a marker that has not expired names this run and
    page, else the one the marker's stop kept (<run-folder>/.data/trace-<slug>.jsonl)."""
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
    """`qa-mem run-cases <run-folder> --slug S --steps '<json>'`: each case of the script (parse) from the brief's target, in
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
    brief = results.read_text(run / ".data" / f"brief-{slug}.md")
    may = workspace.brief_may_change(brief)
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
    frames = _brief_frames(brief)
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
    for k, (cid, case) in enumerate(script.items()):
        if time.monotonic() >= deadline:
            left.append(cid)
            continue
        goto = k > 0 or here not in (target, f"{target}/")
        cr = CaseRun(
            run=run, slug=slug, case_id=cid, target=target, steps=case, deadline=deadline, goto=goto, frames=frames
        )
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
        "checks (and the evidence image(s) saved), then record it with `qa-mem case`"
    )
    return 0
