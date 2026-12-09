"""Locators, everything about them: their text rules (a locator's canonical spelling, its frame, whether it lasts, its
parse into the JSON data Playwright's own calls build it again from), the run's auto-locator side file, how ingest
saves a page's locators in memory and how every reader reads them back (the freshness rule, written once)."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from . import brief_format, codemap, core, run_folder, scrub
from .workspace import read_text

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from .contracts import JsonObj


# ---------- text rules
FRAME_MARK = ".contentFrame()."  # in a locator that names its frame, as `playwright-cli generate-locator` prints it
SHOWN_FRAME = "locator('iframe:visible').nth({}).contentFrame()."  # session.FRAME, as a locator spells it
REF_RE = re.compile(r"(?:f\d+)?e\d+")  # a snapshot ref: every action numbers the elements again


def by_place(locator: str) -> bool:
    """Whether a locator names its frame by the frame's place among the shown ones (SHOWN_FRAME): it matches nothing
    while a dialog or a panel shows a frame before it."""
    return locator.startswith(SHOWN_FRAME.split("{}")[0])


def frame_prefix(n: int, el_id: object = "", name: object = "") -> str:
    """The frame a locator was found in, ready to go in front of it: by its id, else by its name, as `generate-locator`
    names one; else by its place among the iframes the page shows, which shifts while a dialog or a panel shows a
    frame before it. An id or a name is page text and ends up in a shell command inside double quotes: only a plain
    word is used, and none with three digits in a row (made for one page load, it names nothing on the next)."""
    plain = lambda v: isinstance(v, str) and re.fullmatch(r"[A-Za-z][\w-]{0,59}", v) and not re.search(r"\d{3}", v)
    if plain(el_id):
        return f"locator('#{el_id}').contentFrame()."
    if plain(name):
        return f"locator('iframe[name={name}]').contentFrame()."
    return SHOWN_FRAME.format(n)


def in_frame(value: str, frame: str, css: bool) -> str:
    """A code-map locator as it works from the page when its element sits in `frame` (frame_prefix): a frame has no
    `page` to call `getBy…` on, and CSS is no method there, so it goes in `locator('…')`."""
    if css:
        return frame + "locator('" + value.replace("\\", "\\\\").replace("'", "\\'") + "')"
    return frame + re.sub(r"^(?:[A-Za-z_$][\w$]*\.)+", "", value.strip())


_FRAME_CSS_RE = re.compile(r"locator\(\s*(['\"])((?:(?!\1)[^\\]|\\.)*)\1\s*\)", re.S)
_UNESCAPE_RE = re.compile(r"\\(.)", re.S)
# the page a page object calls a locator on, and only it: `this.dialog.` or `rowMenu.` scopes it to a container (#217)
_BARE_PREFIX_RE = re.compile(r"^(?:this\.)?page\.(?=getBy|locator\()")
_BARE_CSS_RE = re.compile(r"locator\(\s*(['\"])((?:(?!\1)[^\\]|\\.)*)\1\s*\)", re.S)


def frame_tail(locator: str) -> str:
    """A locator without the frame in front of it, as the code map writes the same element."""
    tail = locator.rpartition(FRAME_MARK)[2]
    css = _FRAME_CSS_RE.fullmatch(tail) if tail != locator else None
    return _UNESCAPE_RE.sub(r"\1", css.group(2)) if css else tail


def with_frame(locator: str, frame: str) -> str:
    """A locator as it works in `frame` (a FRAME: prefix, `locator('#app').contentFrame().`): unchanged with no frame or
    one that names its own."""
    if not frame or FRAME_MARK in locator:
        return locator
    return in_frame(locator, frame, css=not _CALL_RE.match(locator.strip()))


def bare_locator(locator: str) -> str:
    """A locator as the code map and a run both mean it: without the frame a run found it in, and without the `page.`
    or `this.page.` a page object's code calls it on, and CSS without the `locator('…')` around it; one spelling
    (canonical_locator) whichever quotes and spacing it was written with."""
    t = _BARE_PREFIX_RE.sub("", frame_tail(locator.strip()))
    css = _BARE_CSS_RE.fullmatch(t)  # CSS in its call is that CSS
    return _UNESCAPE_RE.sub(r"\1", css.group(2)) if css else canonical_locator(t)


# a Playwright call chain, as a locator starts: anything else (CSS, text) is kept as written
_CALL_RE = re.compile(r"(?:[A-Za-z_$][\w$]*\.)*(?:getBy\w+|locator|frameLocator)\s*\(")
_TOKEN_RE = re.compile(
    r"""\s+|(['"`])((?:(?!\1)[^\\]|\\.)*)\1|([A-Za-z_$][\w$]*|-?\d+(?:\.\d+)?)|([().,{}:\[\]])""", re.S
)
_REGEX_RE = re.compile(r"/(?:[^/\\\[\n]|\\.|\[(?:[^\]\\\n]|\\.)*\])+/[a-z]*")


_SPACED = {",": ", ", ":": ": ", "{": "{ ", "}": " }"}


def _js_string(body: str) -> str:
    """A JS string's body (from either quote) as the body of the same string in single quotes."""
    out = []
    for m in re.finditer(r"\\.|.", body, re.S):
        c = m.group()
        out.append('"' if c == '\\"' else "\\'" if c == "'" else c)
    return "'" + "".join(out) + "'"


def canonical_locator(locator: str) -> str:
    """One spelling of a Playwright locator however it was typed (found live: a run saved `"…"`, the code map `'…'`, and
    the two never matched): strings in single quotes, `{ name: 'Save', exact: true }` spacing, none around calls. CSS,
    text that is no call, and a chain it can't read stay as written."""
    s = locator.strip()
    if not _CALL_RE.match(s):
        return s
    out: list[str] = []
    i, prev = 0, ""
    while i < len(s):
        regex = s[i] == "/" and prev in ("(", ",", ":", "[")  # a regex literal, read whole
        m = (_REGEX_RE if regex else _TOKEN_RE).match(s, i)
        if not m:
            return s
        tok, i = m.group(), m.end()
        if tok.isspace():
            continue
        if m.re is _TOKEN_RE and m.group(1):
            if m.group(1) == "`" and "${" in m.group(2):
                return s  # a template that builds its text: not one locator
            tok = _js_string(m.group(2))
        if tok in ("}", ")", "]") and out and out[-1] == ", ":
            out.pop()  # a trailing comma
        if tok == "}" and out and out[-1] == "{ ":
            out[-1] = "{"  # an empty object: {}
        elif tok in _SPACED:
            tok = _SPACED[tok]
        elif prev[-1:].isalnum() and tok[:1].isalnum():
            out.append(" ")
        out.append(tok)
        prev = tok.strip() or prev
    return "".join(out)


def canonical_frame(prefix: str) -> str:
    """A frame prefix (it ends in FRAME_MARK) in canonical_locator's spelling."""
    return canonical_locator(prefix)


# what names one moment's data, not the page: it matches nothing on the next visit
_MOMENT_RES = (
    (re.compile(r"\b(?:19|20)\d{2}-\d{2}-\d{2}\b|\b\d{1,2}/\d{1,2}/\d{4}\b"), "a date"),
    (re.compile(r"qa-sdet-", re.I), "a test fixture's name"),
    (re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I), "an id made for one record"),
)
_WIDGET_ROLES = "combobox|listbox|option|select|gridcell|treeitem|row|cell"
# a role whose name is a setting of the page, not its data, as a run that saw it once may save it
_ROLE_NAME = r"(?:'(?:[^'\\]|\\.)+'|/(?:[^/\\]|\\.)+/[a-z]*)"  # a role's name as canonical_locator spells it: not empty
_STABLE_ROLES = "button|link|tab|checkbox|radio|switch|textbox|searchbox|heading|menuitem|dialog|navigation|spinbutton"


def locator_issue(locator: str, *, strict_auto: bool = False) -> str | None:
    """Why a locator would match nothing on the next visit (None: it lasts): a snapshot ref, the whole document, a
    date, a fixture's name, a record's id, a widget found by the value it shows or a data row's number. strict_auto,
    for one a run used once and the code map doesn't name: only a stable form (a test id, label, placeholder, title,
    a fixed role's name, CSS by no position)."""
    b = bare_locator(locator)
    if REF_RE.fullmatch(b):
        return "a snapshot ref"
    if b.strip(":").lower() in ("root", "html", "body"):
        return "the whole document"
    for rx, why in _MOMENT_RES:
        if rx.search(b):
            return why
    if re.search(rf"^(?:getByRole\('(?:{_WIDGET_ROLES})'|locator\('select)[^)]*\)\.filter\(\{{ hasText", b):
        return "a widget found by the value it shows"
    if re.match(r"getByRole\('(?:gridcell|option|treeitem|row|cell)', \{ name: '[^']*\d{3}", b):
        return "a data row's name"
    if not strict_auto:
        return None
    if re.search(r"\.nth\(|:nth-|\.first\(\)|\.last\(\)", b):
        return "found by its position"
    for m in re.finditer(r"getByRole\('[^']*'(?:, \{ ([^}]*) \})?\)", b):  # found live: getByRole('dialog') saved
        if not re.search(rf"(?:^|, )name: {_ROLE_NAME}", m.group(1) or ""):  # matched any dialog on the next visit
            return "a role without a name"
    if b.startswith("getBy") and not re.match(
        rf"getBy(?:TestId|Label|Placeholder|Title|AltText)\(|getByRole\('(?:{_STABLE_ROLES})'", b
    ):
        return "a form whose name may be the page's data"
    return None


# ---------- parsed for Playwright's own calls: a locator's text as the JSON data evidence.LOCATOR_BUILD_JS builds it
# again from (EVIDENCE_RC and steps.BATCH_JS)
# a quoted JS string token, as a regex (evidence's frameLocator reads it too)
JS_STR = r"""'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*\""""
_BY = "getByTestId|getByRole|getByLabel|getByText|getByTitle|getByPlaceholder|getByAltText|locator"
# patterns, compiled by re on their first use (and kept in its cache): every memory command imports this module, and
# most never parse a locator
_SPEC = rf"(?s)(?:[A-Za-z_$][\w$]*\.)*({_BY})\(\s*({JS_STR})\s*(?:,\s*\{{(.*)\}}\s*)?\)"
_TESTID = r"(?:[A-Za-z_$][\w$]*\.)*getByTestId\(\s*/((?:[^/\\\n]|\\.)+)/([dgimsuy]*)\s*\)"
_ATTR = {"getByTitle": "title", "getByPlaceholder": "placeholder", "getByAltText": "alt"}
_OPT = rf"(?s)\s*(name|exact)\s*:\s*({JS_STR}|true|false)\s*(,?)\s*"
_LINK = rf"(?s)(contentFrame|first|last)\(\)|nth\((\d{{1,3}})\)|filter\(\{{\s*hasText\s*:\s*({JS_STR})\s*,?\s*\}}\)"
# a JS string's escapes: \u{1F600}, \u00e9, \x41, a line continuation, or one character
_ESCAPE = r"\\(?:u\{([0-9a-fA-F]{1,6})\}|u([0-9a-fA-F]{4})|x([0-9a-fA-F]{2})|(\r\n|[\s\S]))"
_ESCAPES = {"b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v", "0": "\0"}
_LINE_ENDS = frozenset({"\n", "\r", "\r\n", "\u2028", "\u2029"})  # an escaped one continues the line: it is no text


def _js_char(m: re.Match) -> str:
    code = m.group(1) or m.group(2) or m.group(3)
    if code:
        return chr(int(code, 16)) if int(code, 16) <= 0x10FFFF else m.group(0)
    c = m.group(4)
    return "" if c in _LINE_ENDS else _ESCAPES.get(c, c)


def _js_str(token: str) -> str:
    """The value of a quoted JS string token, its escapes decoded as JavaScript does."""
    return re.sub(_ESCAPE, _js_char, token[1:-1])


def _options(body: str | None) -> dict[str, str] | None:
    """{name|exact: token} of a locator's options object, or None when it holds anything else (a regex, `checked`, …)
    or two fields with no comma between them."""
    opts, pos, body = {}, 0, (body or "").strip()
    while pos < len(body):
        m = re.compile(_OPT).match(body, pos)
        if not m or m.group(1) in opts or (not m.group(3) and m.end() < len(body)):
            return None
        opts[m.group(1)] = m.group(2)
        pos = m.end()
    return opts


def parse_locator(text: object) -> list | None:
    """The spec of a locator evidence.LOCATOR_BUILD_JS builds again with Playwright's own calls, or None for an
    unsupported form."""
    t = str(text or "").strip()
    by_pattern = re.fullmatch(_TESTID, t)
    if by_pattern:
        return ["testidre", by_pattern.group(1), by_pattern.group(2)]
    m = re.fullmatch(_SPEC, t)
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
    """text cut at each `.name(` outside quotes, regex literals and brackets, or None when left open."""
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


def parse_locator_chain(text: str) -> list | None:
    """A Playwright locator chain parsed as JSON data for evidence.LOCATOR_BUILD_JS: a list of links, each a
    parse_locator spec, ["frame"] (.contentFrame()), ["nth", n], ["first"], ["last"] or ["filter", text]
    (.filter({ hasText: '…' })). None for a snapshot ref or any unsupported method/option."""
    t = re.sub(r"^(?:this\.)?page\.", "", str(text or "").strip())
    parts = _chain_parts(t) if t and not REF_RE.fullmatch(t) else None
    if not parts:
        return None
    out: list = []
    for i, part in enumerate(parts):
        m = re.fullmatch(_LINK, part) if i else None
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


# ---------- the run's auto-locator side file
AUTO_LOCATORS_MAX, AUTO_LOCATORS_BYTES = 400, 128 * 1024  # the sidecar's lines read, and its size past which none adds


def auto_locators_path(run_dir: str | Path, slug: str) -> Path:
    """The page's auto-locators file: the locators the run's tools saw work, for ingest to save."""
    return run_folder.browser_file(run_dir, slug, "auto-locators")


def append_auto_locator(run_dir: str | Path, slug: str, rec: JsonObj) -> None:
    """One line of the sidecar: {route, locator, source, exact} or {route_hint}. One O_APPEND write (parallel calls
    keep each other's lines), never through a link, nothing once it is full; never fails the call that saw it."""
    path = auto_locators_path(run_dir, slug)
    try:
        if path.parent.is_dir() and not (path.is_file() and path.stat().st_size > AUTO_LOCATORS_BYTES):
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(json.dumps(rec, separators=(",", ":")) + "\n")
    except OSError:
        pass


def read_auto_locators(run_dir: str | Path, slug: str) -> list[JsonObj]:
    """The sidecar's first AUTO_LOCATORS_MAX distinct records (a link or a line not a JSON object: none). A locator
    used again is one record: a step every case repeats wrote a line each and crowded later ones out. A route hint
    always counts: their order names the page each later line was on."""
    path = auto_locators_path(run_dir, slug)
    if path.is_symlink():
        return []
    out, seen = [], set()
    for line in read_text(path).splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if not isinstance(rec, dict) or ("route_hint" not in rec and line in seen):
            continue
        seen.add(line)
        out.append(rec)
        if len(out) >= AUTO_LOCATORS_MAX:
            break
    return out


# ---------- memory: what ingest saves and how every reader reads it back
def _code_pages(con):
    """{bare locator: {page whose code-map rows name it: its label there}}."""
    out: dict[str, dict[str, str]] = {}
    for x in con.execute("SELECT page, label, value FROM codemap WHERE kind='locator' ORDER BY page, label"):
        out.setdefault(bare_locator(x["value"]), {}).setdefault(x["page"], x["label"])
    return out


def _own_pages(con, route, group=codemap.page_group):
    """The routes whose code is `route`'s: its page group (`group`), and a section's host page's (ADR 0015)."""
    own = group(con, route)
    if section := core.section_of(route):  # its code is its host page's
        own = own | group(con, section.host)
    return own


def misplaced(con, route):
    """Whether a saved locator row of `route` is another page's: the code map places it, only on pages that are not
    this one (nor its screen: codemap.code_group). Found live: earlier versions saved a clicked-to page's controls on
    the page the run started on, and the card kept listing them. A locator the code map doesn't place, and a shell's
    own control (`top`), stay."""
    code, own = _code_pages(con), _own_pages(con, route, codemap.code_group)

    def is_misplaced(x) -> bool:
        at = set(code.get(bare_locator(core.as_text(x["locator"])), ()))
        return bool(at) and not x["top"] and not at & own

    return is_misplaced


def owned(con, pages, target):
    """`pages` with each locator saved on the brief's page that the code map places only on one other page the run
    visited moved there: a run's top-level `locators` land on the brief's page, wherever it found them (found live:
    a dialog's fields from a detail page listed on the list page). A section's stay: the code map places them on its
    host page. A page the run visited is one of its `pages` (its own, or one its tools worked on: with_auto_locators);
    a transition is a link it saw, no visit (found by the code audit: `probe map` records every same-host link, and a
    locator moved to a page only linked to stamped that page verified and explored and staled its facts)."""
    route = core.norm_route(core.as_text(target)) if target else ""
    visited = {pg["route"] for pg in pages}
    out = {pg["route"]: dict(pg) for pg in pages}
    home = out.get(route)
    if home is None or visited <= {route}:
        return pages
    code, own = _code_pages(con), _own_pages(con, route)  # a section's: never moved to its host page
    for loc in core.dicts(home, "locators"):
        at = set(code.get(bare_locator(core.as_text(loc.get("locator"))), ()))
        there = {r for r in visited - {route} if at & codemap.page_group(con, r)}
        if at and not at & own and len(there) == 1:
            to = out.setdefault(next(iter(there)), {"route": next(iter(there))})
            to["locators"] = [*core.dicts(to, "locators"), loc]
            home["locators"] = [x for x in core.dicts(home, "locators") if x is not loc]
    return list(out.values())


TOP_NOTE = " (outside the frame)"  # the name of a locator run-cases found outside every frame, beside its framed twin


def _synth_name(loc):
    """A name for a locator the code map doesn't name: its test id, its role's name and role, its label, or itself."""
    b = bare_locator(loc)
    if m := re.match(r"getByRole\('(\w+)', \{ name: '((?:[^'\\]|\\.)+)'", b):
        return f"{m.group(2)} {m.group(1)}"
    if m := re.match(r"getBy(?:TestId|Label|Placeholder|Title|AltText)\('((?:[^'\\]|\\.)+)'\)", b):
        return m.group(1)
    return core.short(b, 60)


def _auto_route(con, rec, code, moved):
    """(the page to save a sidecar locator on, its code-map label) or None. Exact: the page a tool read the URL of.
    One a direct playwright-cli call used (the hook only guesses its page): the code map's page when it names the
    locator on one page group, the guessed one when its own group's code names it; one no code names only on a known
    page in a stable form, and none after the run went somewhere it couldn't follow (moved)."""
    route, loc = core.norm_route(core.as_text(rec.get("route"))), core.as_text(rec.get("locator"))
    at = code.get(bare_locator(loc), {})
    own = [p for p in sorted(codemap.page_group(con, route)) if p in at] if route else []
    if own:
        return route, at[own[0]]
    if rec.get("exact") is not True and at:
        groups = {frozenset(codemap.page_group(con, p)) for p in at}
        if len(groups) == 1:
            page = sorted(at)[0]
            return page, at[page]
        return None if moved or not route else (route, "")
    if not route or (moved and rec.get("exact") is not True) or locator_issue(loc, strict_auto=True):
        return None
    return route, ""


def with_auto_locators(con, run, src):
    """`run` with the locators its tools saw work (the run folder's auto-locators sidecar: run-cases, evidence, the
    hook's playwright-cli calls) added to its pages: found live, 7 of 2,618 mapped locators were ever confirmed, as
    only a hand-sent `record` saved any. One the run sent itself wins, but a framed one replaces a frameless twin,
    unless run-cases found that one outside every frame (top): a shell's Close beside the frame's is another control."""
    if not isinstance(run, dict):
        return run
    run = json.loads(json.dumps(run))
    for pg in core.dicts(run, "pages"):
        for x in core.dicts(pg, "locators"):
            x.pop("top", None)  # only the run's tools say where they found it, never its own run file
    found = run_folder.page_of(src) if src else None
    if found is None:
        return run
    recs = scrub.redact_json(read_auto_locators(*found))
    if not any(isinstance(r, dict) and r.get("locator") for r in recs):
        return run
    code, moved = _code_pages(con), False
    out = run
    pages = {core.norm_route(core.as_text(pg.get("route"))): pg for pg in core.dicts(out, "pages")}
    by_bare: dict[str, dict[str, list[JsonObj]]] = {}
    for rec in recs:
        moved = moved or (isinstance(rec, dict) and "route_hint" in rec)  # a guess before the first hint keeps its page
        loc = canonical_locator(core.as_text(rec.get("locator")) if isinstance(rec, dict) else "")
        where = _auto_route(con, {**rec, "locator": loc}, code, moved) if loc else None
        if not where or locator_issue(loc):
            continue
        route = where[0]
        page = pages.get(route)
        if page is None:
            page = pages[route] = {"route": route}
            if not isinstance(
                out.get("pages"), list
            ):  # `"pages": null` is no page (check_run): found by the code audit
                out["pages"] = []
            out["pages"].append(page)
        if not isinstance(page.get("locators"), list):
            page["locators"] = []
        have = page["locators"]
        idx = by_bare.get(route)
        if idx is None:
            idx = by_bare[route] = {}
            for x in core.dicts(page, "locators"):
                idx.setdefault(bare_locator(canonical_locator(core.as_text(x.get("locator")))), []).append(x)
        bare_loc = bare_locator(loc)
        top = rec.get("top") is True and FRAME_MARK not in loc
        twin = next(
            (
                x
                for x in idx.get(bare_loc, ())
                if (not top and not x.get("top")) or canonical_locator(core.as_text(x.get("locator"))) == loc
            ),
            None,
        )
        if twin is None:
            name = where[1] or _synth_name(loc)
            entry: JsonObj = (
                {"name": name + TOP_NOTE, "locator": loc, "top": True} if top else {"name": name, "locator": loc}
            )
            have.append(entry)
            idx.setdefault(bare_loc, []).append(entry)
        elif top and not twin.get("top"):  # proven outside the frame: kept beside a framed twin, under its own name
            twin["top"], twin["name"] = True, core.as_text(twin.get("name")) + TOP_NOTE
        elif FRAME_MARK in loc and FRAME_MARK not in core.as_text(twin.get("locator")):
            twin["locator"] = loc
    return out


def _drop_frameless_twins(con, route):
    """A locator saved without its frame beside a fresh one of the same element that names it goes, whichever run or
    route of the page (codemap.page_group) saved either, in whatever quotes: it matches nothing as written (found live:
    the explorer ran two such "as written" and both failed), and it takes a card's room."""
    group = sorted(codemap.page_group(con, route))
    rows = [
        x
        for page in group
        for x in con.execute("SELECT page, name, locator, stale, top FROM locators WHERE page=?", (page,))
    ]
    framed = {bare_locator(x["locator"]) for x in rows if FRAME_MARK in x["locator"] and not x["stale"]}
    for x in rows:  # one run-cases found outside every frame (top) is another control: it stays
        if FRAME_MARK not in x["locator"] and not x["top"] and bare_locator(x["locator"]) in framed:
            con.execute("DELETE FROM locators WHERE page=? AND name=?", (x["page"], x["name"]))


def _drop_placed_twins(con, route):
    """A locator saved by its frame's place beside the same one saved by the frame's id or name goes (found live: 54
    such pairs, under two names): the place form matches nothing while a second frame shows. A shell route and the
    module page it shows are one page here: an older crawl saved under the module's own path."""
    group = sorted(codemap.page_group(con, route))
    rows = [
        x
        for page in group
        for x in con.execute(
            "SELECT page, name, locator FROM locators WHERE page=? AND instr(locator, ?)", (page, FRAME_MARK)
        )
    ]
    by_id = {bare_locator(x["locator"]) for x in rows if not by_place(x["locator"])}
    for x in rows:
        if by_place(x["locator"]) and bare_locator(x["locator"]) in by_id:
            con.execute("DELETE FROM locators WHERE page=? AND name=?", (x["page"], x["name"]))


def confirmed_locators(con, route, deployed=None):
    """({the locator as bare_locator writes it: as it is saved, by its frame's id before its frame's place} for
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
    rows = fresh(con, current, order="last_verified, page, name")
    return _have(x["locator"] for x in rows if not locator_issue(x["locator"])), build


def _have(locs):
    """{bare locator: the one to use}, from the confirmed ones oldest first: the newest wins, one saved by its frame's
    id over one saved by its frame's place."""
    have: dict[str, str] = {}
    for loc in locs:
        bare = bare_locator(loc)
        if bare not in have or _frame_rank(loc, True) <= _frame_rank(have[bare], True):  # (no frame ranks as by id)
            have[bare] = loc
    return have


def page_locators(con, route):
    """The route's code-map locators as [(label, value, file)], one per locator (codemap.one_per_locator; a shell route's
    include its module page's)."""
    rows = [x for x in codemap.codemap_rows(con, route, include_backend=False) if x["kind"] == "locator" and x["value"]]
    return [(x["label"], x["value"], x["file"]) for x in codemap.one_per_locator(rows, bare_locator)]


def to_confirm(con, route, deployed=None):
    """page_locators(route), the indices no run has confirmed on the build deployed now (`deployed`, when known), and
    that build."""
    locs = page_locators(con, route)
    have, build = confirmed_locators(con, route, deployed)
    return locs, [i for i, loc in enumerate(locs) if bare_locator(loc[1]) not in have], build


def listing(con, q):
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
        "SELECT page, label, value, file, area FROM codemap WHERE kind='locator' AND page!='*' AND value!=''"
    ):
        mapped.setdefault(x["page"], []).append(x)
    builds = dict(con.execute("SELECT route, build FROM pages").fetchall())  # what confirmed_locators reads
    deployed, fresh_of = core.meta(con, "build"), {}
    for i, x in enumerate(fresh(con, None, "page, locator", "last_verified, page, name")):
        fresh_of.setdefault(x["page"], []).append((i, x["locator"]))
    lines, total, done, page_builds = [], 0, 0, set()
    for route in sorted({r for p in mapped for r in shells.get(p) or [p]}):
        module = codemap.module_target(con, route, bound)
        locs = [
            (x["label"], x["value"])
            for x in codemap.one_per_locator(
                (x for p in sorted({route, module or route}) for x in mapped.get(p, ())), bare_locator
            )
        ]
        build = deployed or builds.get(route)
        page_builds |= {build} - {None, core.UNKNOWN}
        group = codemap.page_group(con, route, bound)
        current = [p for p in group if builds.get(p) in (build, core.UNKNOWN, None)]
        have = _have(loc for _, loc in sorted(x for p in current for x in fresh_of.get(p, ())))
        left = [loc for loc in locs if bare_locator(loc[1]) not in have]
        if not locs:
            continue
        placed = sum(by_place(v) for v in have.values())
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


def mark_stale(con, route, build):
    """A new build deployed: the page's locators wait for a run to confirm them again, but for the ones a spot-check
    confirmed on `build` already."""
    con.execute("UPDATE locators SET stale=1 WHERE page=? AND build IS NOT ?", (route, build))


def save(con, route, items, build, ts, keep_old):
    """A run's locators of one page, each a {name, locator} (top: run-cases found it outside every frame), canonical;
    one too long to keep whole, or one that would match nothing next time (locator_issue), is left out. `keep_old`: add
    only, never overwrite or un-stale a verified one (a late run of the same build, or a plan on a verified page). A
    twin it makes stale (frameless, or saved by its frame's place) goes."""
    saved = False
    for loc in items or []:
        # A truncated locator would be broken, so skip oversized ones instead of capping.
        loc_name, loc_val = (
            core.cap(loc.get("name")),
            canonical_locator(core.txt(loc.get("locator"), "locators.locator") or ""),
        )
        if loc_name and loc_val and len(loc_val) <= core.MAX_TEXT and not locator_issue(loc_val):
            con.execute(
                f"INSERT OR {'IGNORE' if keep_old else 'REPLACE'} INTO locators"
                "(page, name, locator, build, last_verified, stale, top) VALUES(?,?,?,?,?,0,?)",
                (route, loc_name, loc_val, build, ts, int(loc.get("top") is True)),
            )
            saved = True
    if saved:
        _drop_frameless_twins(con, route)
        _drop_placed_twins(con, route)


def cap_page(con, route):
    """The page keeps its core.MAX_LOCATORS freshest locators."""
    if con.execute("SELECT 1 FROM locators WHERE page=? LIMIT 1 OFFSET ?", (route, core.MAX_LOCATORS)).fetchone():
        con.execute(
            "DELETE FROM locators WHERE page=? AND name NOT IN (SELECT name FROM locators WHERE page=? "
            "ORDER BY stale, last_verified DESC LIMIT ?)",
            (route, route, core.MAX_LOCATORS),
        )


# a fresh locator: confirmed on the build the page was last seen on (a new build makes it stale), or by a run that
# couldn't read the build in the last week (its coverage's ON_BUILD): a deploy since may drop it
FRESH = "stale=0 AND (build IS NOT 'unknown' OR last_verified >= ?)"
FRAMED = f"instr(locator, '{FRAME_MARK}') > 0"  # as written in core.SCHEMA's partial index locators_framed


def fresh(con, pages, cols="name, locator", order="last_verified DESC"):
    """The fresh locators (FRESH) of `pages` (None: of every page), as rows of `cols`, in `order`."""
    if pages is not None and not pages:
        return []
    where = f"page IN ({','.join('?' * len(pages))}) AND " if pages is not None else ""
    args = (*(pages or ()), core.week_ago())
    return con.execute(f"SELECT {cols} FROM locators WHERE {where}{FRESH} ORDER BY {order}", args).fetchall()


def framed_elsewhere(con, route, build=None):
    """[(page, locator)] of the not-stale locators of every other page that name a frame on `build` (or any not-stale
    page when `build` is None or unknown), newest first (#141: prevents an unvisited page from an older build from
    being counted as confirmed on the current build)."""
    if build and build != core.UNKNOWN:
        return con.execute(
            f"SELECT page, locator FROM locators WHERE page!=? AND stale=0 AND build=? AND {FRAMED} "
            "ORDER BY last_verified DESC",
            (route, build),
        ).fetchall()
    return con.execute(
        f"SELECT page, locator FROM locators WHERE page!=? AND stale=0 AND {FRAMED} ORDER BY last_verified DESC",
        (route,),
    ).fetchall()


def newest_framed(con):
    """The newest locator of any page that names a frame, with its build, or None."""
    return con.execute(
        f"SELECT locator, build FROM locators WHERE {FRAMED} ORDER BY last_verified DESC LIMIT 1"
    ).fetchone()


def seen(con, pages, stale_only):
    """Every locator of `pages` with its build, newest first; `stale_only`: only the ones that are not fresh (FRESH):
    the stale ones, and an unreadable build's once its week is over (found by the code audit: such a one was on no
    LOCATORS line at all)."""
    old = "AND (stale=1 OR (build IS 'unknown' AND coalesce(last_verified, '') < ?)) " if stale_only else ""
    return con.execute(
        f"SELECT name,locator,build,top FROM locators WHERE page IN ({','.join('?' * len(pages))}) {old}"
        "ORDER BY last_verified DESC",
        (*pages, *([core.week_ago()] if stale_only else [])),
    ).fetchall()


# ---------- the page card's locators: LOCATORS, FRAME and the SAME SCREEN locators
LOCATORS_SHOWN, LOCATORS_CHARS = 20, 2000  # a LOCATORS line's cap: the rest are named by their count


def _frame(locator):
    """The frame a locator names, ready to go in front of another one."""
    return canonical_frame(locator[: locator.rindex(FRAME_MARK) + len(FRAME_MARK)])


def frame_line(con, route, own=(), build=None, prior=(), prior_on=""):
    """The card's FRAME line ([] when no fresh locator of any page names a frame): the frame to put in front of a locator
    that lacks one. `own` are the frames this page's fresh locators name, newest first. An app shell draws its pages in
    one iframe, so the frame the most pages name wins, this page's own on a tie: a page's only framed locators may sit
    in a second frame it opens beside that one (a panel, a chat). With no fresh one, `prior` (the frames of the
    earlier build's locators the card lists, seen on `prior_on`) are the page's own (found live: the card said no
    locator of this page named a frame right under 40 of them that did)."""
    last_seen = not own and bool(prior)
    own = list(own) or list(prior)
    pages = {f: {route} for f in own}
    for x in framed_elsewhere(con, route, build):
        pages.setdefault(_frame(x["locator"]), set()).add(x["page"])
    if not pages:  # after a deploy no locator is fresh yet: the frame the newest framed one sat in
        x = newest_framed(con)
        if not x:
            return []
        return [
            f"{brief_format.FRAME} no locator confirmed on this build names a frame; the newest that does (build {x['build']}) sat "
            f"in one: try `{_frame(x['locator'])}` in front of a locator that lacks it (a FROM CODE one too)"
        ]
    frame = max(pages, key=lambda f: len(pages[f]))  # a tie: this page's own, then the one seen last
    if frame in own and last_seen:
        return [
            f"{brief_format.FRAME} this page loaded in a frame when last seen ({prior_on}): try `{frame}` in front of a "
            "locator that lacks it (a FROM CODE one too)"
        ]
    if frame in own:
        return [
            f"{brief_format.FRAME} this page loads in a frame: put `{frame}` in front of a locator that lacks it (a FROM CODE one too)"
        ]
    n = len(pages[frame])
    loads, tip = (
        f"{n} other page{'s load' if n > 1 else ' loads'}",
        "in front of a locator that lacks it (a FROM CODE one too)",
    )
    if own:
        return [
            f"{brief_format.FRAME} {loads} in a frame: try `{frame}` {tip}; only if that matches nothing, `{own[0]}`, which locators "
            "of this page name"
        ]
    return [f"{brief_format.FRAME} no locator of this page names a frame yet; {loads} in one: try `{frame}` {tip}"]


def _frame_rank(locator, top=False):
    """0 framed by the frame's id or name, or found outside every frame (top), 1 by its place among the shown frames,
    2 no frame: the lower works more."""
    return (0 if top else 2) if FRAME_MARK not in locator else int(by_place(locator))


def _as_written(x):
    """Whether a card row runs as written: it names its frame, or run-cases found it outside every frame."""
    return FRAME_MARK in x["locator"] or bool(x["top"])


def _newest_first(rows):
    """One element saved under several names, in either quotes, behind its frame spelled two ways (a crawl's and
    `generate-locator`'s) or without it, is one locator: the one that names its frame best, the newest on a tie. Found
    live: the explorer ran a frameless twin "as written" and it matched nothing. The ones that carry their frame come
    first: in an app shell a page sits in an iframe, and a locator without it fails as given."""
    best = {}
    rows = [x for x in rows if not locator_issue(x["locator"])]  # newest first; none an older version saved
    top = {x["locator"] for x in rows if x["top"]}  # a shell's control beside the frame's: two entries
    for x in rows:
        k = (x["locator"] in top, bare_locator(x["locator"]))
        if k not in best or _frame_rank(x["locator"], x["top"]) < _frame_rank(best[k]["locator"], best[k]["top"]):
            best[k] = x
    return sorted(best.values(), key=lambda x: not _as_written(x))  # stable: newest first


def _forms(locator):
    """A locator as the code map may write it: without the frame, its CSS in locator('…') or called on `page.`."""
    return {locator, canonical_locator(locator), frame_tail(locator), bare_locator(locator)}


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


def _fresh_lines(con, current, r, b, shown, other=lambda x: False):
    """LOCATORS (fresh), and the frames they name. A shell route and the module page it mounts are one page
    (codemap.page_group), as in confirmed_locators: the other one's count when memory saw it on `b`. Even when the
    page's own `pages.build` is still an older build (e.g. after a spot-check on `b`, ADR 0021), fresh locators already
    confirmed on `b` are shown here so `_prior_lines` can still list the older build's locators (#141). They join
    `shown`."""
    if current:
        group = [r] + [
            p
            for p in sorted(codemap.page_group(con, r) - {r})
            if (x := con.execute("SELECT build FROM pages WHERE route=?", (p,)).fetchone())
            and x[0] in (b, core.UNKNOWN)
        ]
        # a run that couldn't read the build confirmed them for a week, as its coverage (ON_BUILD): a deploy since may drop them
        rows = _newest_first(fresh(con, group, "name,locator,top"))
    elif b and b != core.UNKNOWN:
        group = sorted(codemap.page_group(con, r) | {r})
        rows = _newest_first(
            con.execute(
                f"SELECT name,locator,top FROM locators WHERE page IN ({','.join('?' * len(group))}) "
                f"AND build=? AND {FRESH} ORDER BY last_verified DESC",
                (*group, b, core.week_ago()),
            ).fetchall()
        )
    else:
        return [], []
    rows = [x for x in rows if not other(x)]  # another page's, saved here by an older version
    for x in rows:
        shown |= _forms(x["locator"])
    locs, more = _locator_entries(rows)
    if not locs:
        return [], []
    # as `generate-locator` prints it: locator('iframe[name="module"]').contentFrame().getByTestId('save')
    own = list(dict.fromkeys(_frame(x["locator"]) for x in rows if FRAME_MARK in x["locator"]))
    n = sum(_as_written(x) for x in rows[: len(locs)])  # they come first
    # a frameless one beside framed ones may be older than the frame: not to run as written
    sep = "; unframed (add FRAME if inside iframe): " if 0 < n < len(locs) else ""  # none after the last one
    return ["LOCATORS (fresh): " + "; ".join(locs[:n]) + sep + "; ".join(locs[n:]) + more], own


def _prior_lines(con, r, current, shown, build=None, other=lambda x: False):
    """(LOCATORS (seen on build X), the frames they name, 'build X'): the page's locators of the newest build before the one deployed now, when a deploy
    left them unconfirmed (stale, or the page last seen on an older build), apart from the fresh ones (and excluding
    `build` itself when known so spot-checked current-build rows aren't mislabelled as an earlier build, #141). They
    join `shown`."""
    group = sorted(codemap.page_group(con, r) | {r})
    rows = seen(con, group, stale_only=current)
    rows = [
        x
        for x in rows
        if not _forms(x["locator"]) & shown
        and not (build and build != core.UNKNOWN and x["build"] == build)
        and not other(x)
    ]
    if not rows:
        return [], [], ""
    prior_build = rows[0]["build"]
    rows = _newest_first([x for x in rows if x["build"] == prior_build])
    for x in rows:
        shown |= _forms(x["locator"])
    locs, more = _locator_entries(rows)
    on = f"build {prior_build}" if prior_build and prior_build != core.UNKNOWN else "an earlier build"
    frames = list(dict.fromkeys(_frame(x["locator"]) for x in rows if FRAME_MARK in x["locator"]))
    return (
        [f"LOCATORS (seen on {on}; try first — a miss means re-find, not a bug): " + "; ".join(locs) + more],
        frames,
        on,
    )


def _screen_line(con, pattern, current, shown):
    """The SAME SCREEN locators line ('' for none): the fresh locators saved under the route pattern this page is a
    tab of, apart from the ones `shown` already (they join it)."""
    locs, size, left = [], 0, 0
    for x in fresh(con, [pattern]) if current else []:
        forms = _forms(x["locator"])
        if forms & shown or locator_issue(x["locator"]):
            continue
        entry = f"{core.short(x['name'], 40)}={x['locator']}"
        if len(locs) >= 12 or size + len(entry) > 1200:
            left += 1
            continue
        locs.append(entry)
        shown |= forms
        size += len(entry)
    more = f" (+{left} more: qa-mem locators '{pattern}')" if left else ""
    return f"- locators: {'; '.join(locs)}{more}" if locs else ""


@core.record
class CardLocators:
    """What a page card shows of its locators, and what FROM CODE leaves out."""

    lines: list[str]  # LOCATORS (fresh), LOCATORS (seen on build X), FRAME
    screen: str  # the route pattern this page is a tab of (codemap.screen_of), '' for none
    screen_current: bool  # the pattern page was last seen on the build deployed now
    screen_line: str  # the SAME SCREEN locators line, '' for none
    shown: set[str]  # every form of each locator listed

    def listed(self, value: str) -> bool:
        """Whether a code-map locator is one the card listed already."""
        return value in self.shown or bare_locator(value) in self.shown


def card_locators(con, route, build, current) -> CardLocators:
    """A page card's locators: the fresh ones (`current`: the page was last seen on `build`, the one deployed now),
    after a deploy the ones the last build confirmed (to try first: a run marks them stale on a new build until it
    confirms them again), the FRAME line, and the SAME SCREEN ones of the route pattern this page is a tab of
    (a pattern page last seen on another build than `build` gives none: what another tab showed is not fresh here)."""
    shown: set[str] = set()
    other = misplaced(con, route)  # another page's locators, saved here by an older version: never listed
    lines, own = _fresh_lines(con, current, route, build, shown, other)
    prior, prior_frames, prior_on = _prior_lines(con, route, current, shown, build, other)
    lines += prior + frame_line(con, route, own, build, prior_frames, prior_on)
    pattern = codemap.screen_of(con, route) or ""
    seen_on = con.execute("SELECT build FROM pages WHERE route=?", (pattern,)).fetchone() if pattern else None
    screen_current = seen_on is not None and seen_on["build"] in (build, core.UNKNOWN)
    return CardLocators(lines, pattern, screen_current, _screen_line(con, pattern, screen_current, shown), shown)
