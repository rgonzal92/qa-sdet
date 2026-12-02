"""`qa-mem run-cases`: a ticket run's given cases from one step script, in one Bash call (found live: about 55 model
turns of 6.5 s a page, most of them one browser command each). The explorer writes the script with the card's locators;
the tool starts each case at the brief's target, runs its steps through playwright-cli, polls each check until its value
comes (no fixed sleep), saves a snapshot where a step failed, takes the case's image when a step failed or a check got
NO MATCH (a passing case takes none), and prints what it read. It judges nothing: the explorer reads the checks (and
any image) and records each case with `qa-mem case`. Only for a ticket run whose brief has a MAY CHANGE block; with
approved lines in it, one case a call and no click by ref. Before each navigation it reads the answers the browser holds
(body-check --all): the page leaving drops them. This module checks each step itself: which verbs and options a step
may use (STEP_VERBS, STEP_OPTS) and where a goto goes (allowedHosts); the guard only asks the user about a click step on
a control named Delete or Remove."""

from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

from . import core, evidence, ops, results, runfile, session, signals

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from collections.abc import Collection

# what a step may run (the guard keeps no copy): acts and
# reads, never a file, a script, a dialog accepted or a press of the mouse button wherever the pointer is
STEP_VERBS = {
    "goto",
    "click",
    "dblclick",
    "fill",
    "type",
    "press",
    "select",
    "check",
    "uncheck",
    "hover",
    "find",
    "go-back",
    "reload",
    "tab-select",
    "dialog-dismiss",
}
STEP_OPTS = {"--modifiers", "--submit", "--regex", "--max-results"}
CLICKS = {"click", "dblclick"}
# the steps that leave the page: the browser drops every answer it held, so they are read first (body-check --all)
NAVIGATIONS = {"goto", "reload", "go-back"}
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
    if step[0] not in STEP_VERBS:
        raise core.BadInput(f"{where}: {step[0]!r} is no step verb (one of {', '.join(sorted(STEP_VERBS))})")
    if bad := next((w for w in step[1:] if OPTION_RE.match(w) and w.split("=", 1)[0] not in STEP_OPTS), None):
        raise core.BadInput(f"{where}: the option {bad!r} is none a step takes ({', '.join(sorted(STEP_OPTS))})")
    if step[0] == "goto" and not (len(step) == 2 and core.url_allowed(step[1], hosts)):
        raise core.BadInput(f"{where}: goto takes one full URL on allowedHosts")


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
    before the next starts), and each click names its control (a ref says nothing the guard's Delete or Remove check
    can read). BadInput otherwise."""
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
                    f"run-cases: {cid} step {k}: under MAY CHANGE lines a click names its control by locator (the "
                    "card's, or one `find` gave), never by a snapshot ref"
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
        drawn = evidence.annotate(png, [], label)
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


def run_case(cr: CaseRun) -> list[str] | None:
    """One case: the target, its steps until one fails, then its end URL, and its image when a step failed or a check
    got NO MATCH (a passing case takes none). The lines to print; None when there is no browser."""
    bodies = _read_bodies(cr, "the case's start") if cr.goto else []
    ok, said = session.pw(["goto", cr.target], _left(cr.deadline)) if cr.goto else (True, "")
    if not ok and "is not open" in said:
        return None
    lines, failed, loc, label = (
        [f"{cr.case_id}:", *bodies],
        "" if ok else f"start: goto failed: {_error(said)}",
        "",  # the first mismatched check's locator: the image boxes it
        cr.case_id,
    )
    where = (
        "start"  # what stopped the case, as its image's label names it: the step, whole (its locator may hold a colon)
    )
    for k, step in enumerate(cr.steps if ok else [], 1):
        if time.monotonic() >= cr.deadline:
            failed, where = f"step {k}: not started: time cap ({BUDGET} s a call)", f"step {k}"
            break
        if isinstance(step, dict):
            value, err = check(step, cr.deadline)
            said = f"step {k} check {step['read']} {core.short(step['check'], 100)}"
            if value is None:
                failed, where = f"{said}: {err}", said
                break
            want = step.get("expect")
            matched = want is None or _matches(step["read"], value, want)
            lines.append(
                f"  {said}: {core.short(value, 200)!r}"
                + ("" if want is None else " match" if matched else f" NO MATCH ({want!r})")
            )
            if not matched and not loc:
                loc, label = step["check"], f"{cr.case_id}: {core.short(' '.join(value.split()), 60)}"
            continue
        if step[0] in NAVIGATIONS:
            lines += _read_bodies(cr, f"step {k} {step[0]}")
        ok, said = session.pw(step, _left(cr.deadline))
        if not ok:
            where = f"step {k} {core.short(' '.join(step), 100)}"
            failed = f"{where}: {_error(said)}"
            break
        if step[0] == "find":
            lines.append(f"  step {k} find: {next((x for x in said.splitlines() if x and x[0] != '#'), '')[:200]}")
    if failed:
        lines += [f"  FAILED {failed}", f"  snapshot: {_snapshot(cr.run, cr.case_id)}"]
        label = f"{cr.case_id}: stopped, {where}"
    elif not loc:  # it passed: its end URL alone, no image
        return [*lines, f"  end: {_href() or '?'}"]
    found, href = box(loc) if not failed else (None, None)
    lines.append(f"  end: {href or _href() or '?'}")
    lines.append(f"  image: {_image(cr.run, cr.case_id, found, label)}")
    return lines


def _fresh_from_page_start(run: Path, slug: str) -> bool:
    """Whether the explorer's call trace (<run>/.data/trace-<slug>.jsonl, written after each Bash call) shows page-start
    as the last call that drove the browser: no playwright-cli call and no run-cases after it. The URL alone can't say
    so (a dialog left open, a typed filter). No trace, or one that can't be read: False, and the case loads its page."""
    try:
        lines = (run / ".data" / f"trace-{slug}.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return False
    for line in reversed(lines):
        try:
            r = json.loads(line)
        except ValueError:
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
    fields = ops.brief_fields(run, slug)
    if not fields.get("run_id"):
        raise core.BadInput(f"run-cases: no brief at {run / '.data' / f'brief-{slug}.md'} (dispatch writes it)")
    if fields.get("mode") != "ticket":
        raise core.BadInput(f"run-cases: a ticket run's tool; this brief's mode is {fields.get('mode') or '?'}")
    may = ops.brief_may_change(results.read_text(run / ".data" / f"brief-{slug}.md"))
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
    ok, said = session.pw(["--raw", "eval", "location.href"], CLOSE_SECONDS)
    if not ok and "is not open" in said:
        print(f"run-cases: no browser open: run `qa-mem page-start '{target}'` first", file=sys.stderr)
        return 1
    # page-start left the page at the target and nothing drove the browser since: no second load then
    here = session.unwrap_raw(said) if ok and _fresh_from_page_start(run, slug) else None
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
