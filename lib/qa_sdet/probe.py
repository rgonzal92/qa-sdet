"""`api-probe`: one request sent from inside the signed-in `qa` browser, with its write, header and body rules. `probe`:
the read-only checks of the page the explorer has open (broken output, its states and links, a narrow window, dark mode,
typed markup read back, rows in the order shown), in the top document and each shown iframe."""

import json
import os
import re
import subprocess
import sys
import time
from urllib.parse import parse_qsl, unquote, urlsplit

from . import core, ops, scrub, session

API_READS, API_WRITES = ("GET", "HEAD", "OPTIONS"), ("POST", "PUT", "PATCH", "DELETE")
API_FORBIDDEN_HEADERS = (
    "authorization",
    "cookie",
    "proxy-authorization",
)  # the browser holds the session: never sent by hand
API_OVERRIDE_HEADERS = (
    "x-http-method-override",
    "x-http-method",
    "x-method-override",
)  # make a POST run as a DELETE or a PUT: the record rules below are read from the method word
API_SAFE_HEADERS = (
    "content-type",
    "etag",
    "location",
    "cache-control",
    "allow",
    "content-length",
    "last-modified",
    "content-disposition",
    "retry-after",
    "vary",
    "x-request-id",
)  # plus x-ratelimit-*; never set-cookie
API_AUTH_SEGMENTS = {
    "login",
    "logout",
    "signin",
    "signout",
    "oauth",
    "oauth2",
    "token",
    "tokens",
    "refreshtoken",
    "accesstoken",
    "idtoken",
    "jwt",
    "session",
    "sessions",
    "auth",
    "sso",
    "saml",
    "password",
    "passwords",
    "authenticate",
    "apikey",
    "apikeys",
}  # a path segment (case, - and _ ignored, so api-key and api_keys too): credentials
# The segments of a sign-in call, which changes no data: the LAST segment of its path (a write under /api/auth/users or
# /api/sessions/7 is one). A POST to /session or /sessions with no id after it signs in too.
SIGN_IN_LAST = {
    "login",
    "logout",
    "signin",
    "signout",
    "oauth",
    "oauth2",
    "token",
    "tokens",
    "refreshtoken",
    "accesstoken",
    "idtoken",
    "jwt",
    "auth",
    "sso",
    "saml",
    "authenticate",
}
PROFILE_SEGMENTS = {
    "me",
    "profile",
    "userinfo",
    "whoami",
    "currentuser",
}  # the user's own profile: its answer is never read or probed either
API_BODY_CAP = 4000  # characters of the scrubbed body printed
API_PAGE_CAP = 200_000  # characters the page hands back (the record-scope check reads them)
API_SCOPE = "qa-sdet-"  # the prefix of every record a run creates (agents/qa-explorer.md)
_HEADER_NAME_RE = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")


def _api_writes_on():
    """Whether the live run marker (<home>/.active of the working folder or CLAUDE_PROJECT_DIR) has api_writes: true.
    An expired, malformed or missing marker is no run: writes stay off."""
    for base in dict.fromkeys(b for b in (os.getcwd(), os.environ.get("CLAUDE_PROJECT_DIR")) if b):
        try:
            m = json.loads((core.home_of(base) / ".active").read_text())
            if isinstance(m, dict) and float(m.get("expires") or 0) > time.time():
                return m.get("api_writes") is True
        except (OSError, ValueError, TypeError):
            continue
    return False


def segments(path):
    """The segments of a URL path as the credential rules read them: lower case, `%`-escapes and a `;jsessionid=1`
    parameter dropped, the last one without its extension, `-` and `_` ignored (`/api/Sign-In.json` -> api, signin)."""
    # `;jsessionid=1` is a parameter of its segment, not part of its name
    parts = [unquote(x).partition(";")[0].lower() for x in path.split("/") if x]
    if parts:
        parts[-1] = parts[-1].rsplit(".", 1)[0]  # an extension
    return [re.sub(r"[-_]", "", x) for x in parts]


PAGE_AUTH_SEGMENTS = API_AUTH_SEGMENTS - {"apikey", "apikeys"}  # a page named so lists keys: the app's own page


def auth_segment(url, words=API_AUTH_SEGMENTS):
    """The login/session/token word a path segment of the URL is, or None (`/api/Sign-In.json` -> signin). A page
    route is checked against PAGE_AUTH_SEGMENTS: `/settings/api-keys` is no sign-in page."""
    return next((w for w in segments(urlsplit(url).path) if w in words), None)


def profile_segment(url):
    """The profile word a path segment of the URL is (`/api/users/me` -> me), or None."""
    return next((w for w in segments(urlsplit(url).path) if w in PROFILE_SEGMENTS), None)


def sign_in_call(method, path):
    """Whether a call is a sign-in shape, which changes no data: its path's last segment is a sign-in word
    (`/api/auth/logout`, `/oauth/token`, an OAuth `callback` under an auth segment), or it is a POST to `/session` or
    `/sessions` with no id after it. A write elsewhere under an auth-named path (`POST /api/auth/users`,
    `DELETE /api/sessions/7`, `PUT /api/passwords/3`) is a data change."""
    parts = segments(path)
    last = parts[-1] if parts else ""
    return (
        last in SIGN_IN_LAST
        or (method == "POST" and last in ("session", "sessions"))
        or (last == "callback" and any(w in API_AUTH_SEGMENTS for w in parts[:-1]))
    )


def _record_id(seg):
    """Whether a path segment is a record id: digits, a UUID, a long hex id, or 8+ letters and digits with a digit."""
    return bool(core.ID_SEGMENT.fullmatch(seg) or re.fullmatch(r"(?=[a-z]*\d)[a-z0-9]{8,}", seg))


def post_on_record(path):
    """The segment of a POST path that names an existing record (`/zones/42`, `/zones/42/notes/7`) or an action on one
    (`/zones/42/archive`), or None for a collection (`/zones`, `/projects/7/zones`, `/graphql`)."""
    parts = [unquote(x).partition(";")[0].lower() for x in path.split("/") if x]
    if parts:
        parts[-1] = parts[-1].rsplit(".", 1)[0]  # an extension: /zones/42.json
    *_, prev, last = ["", ""] + parts
    # an id last is a record; after an id, only a plural (ends in s, not ss: zones, not process) is a collection
    if _record_id(last) or (_record_id(prev) and not (last.endswith("s") and not last.endswith("ss"))):
        return last
    return None


def _safe_headers(headers):
    return {
        k.lower(): scrub.redact(str(v))
        for k, v in (headers if isinstance(headers, dict) else {}).items()
        if isinstance(k, str) and (k.lower() in API_SAFE_HEADERS or k.lower().startswith("x-ratelimit-"))
    }


def _scrub_body(text):
    """The response body as printed: values of secret-named keys hidden, tokens redacted, at most API_BODY_CAP characters."""
    try:
        v = json.loads(text)
        out = (
            json.dumps(scrub.redact_json(v), ensure_ascii=False, separators=(",", ":"))
            if isinstance(v, (dict, list))
            else None
        )
    except (ValueError, RecursionError):  # not JSON, or nested past what Python walks: scrubbed as text
        out = None
    if out is None:
        out = scrub.redact_json_text(scrub.redact(text))
    return out[:API_BODY_CAP], len(out) > API_BODY_CAP


def _note_probe(method, url, status):
    """One line in <run>/.data/probes-<slug>.jsonl for a request api-probe sent in an explorer's run: the browser logs
    it as it logs the page's own, and the report's signals leave it out (found live: a probe that failed on CORS was
    listed as a new severe app signal). Best effort: no run, or a file that can't be written, changes nothing."""
    for base in dict.fromkeys(b for b in (os.getcwd(), os.environ.get("CLAUDE_PROJECT_DIR")) if b):
        run = ops.run_of(core.home_of(base))
        if run:
            try:
                with open(run[1] / ".data" / f"probes-{run[2]}.jsonl", "a", encoding="utf-8") as f:
                    f.write(json.dumps({"method": method, "url": scrub.redact(url), "status": status}) + "\n")
            except OSError:
                pass
            return


def _eval(js, target=None):
    """One script in the `qa` browser's page, or in the frame `target` names: (what it returned, None), or (None,
    'api-probe: …' problem)."""
    hint = "is the browser open? (qa-mem browser-open or page-start)"
    try:
        r = subprocess.run(
            ["playwright-cli", "-s=qa", "--raw", "eval", js] + ([target] if target else []),
            env=session.pw_env(),
            capture_output=True,
            text=True,
            errors="replace",
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, f"api-probe: browser tool failed ({e}); {hint}"
    if r.returncode != 0:
        detail = core.short((r.stderr or r.stdout or f"exited {r.returncode}").strip(), 200)
        return None, f"api-probe: browser tool failed ({detail}); {hint}"
    res = session.unwrap_raw(r.stdout)
    if isinstance(res, str):
        res = session.unwrap_raw(res)
    if not isinstance(res, dict):
        return None, f"api-probe: unexpected browser output ({core.short(r.stdout.strip(), 120)})"
    return res, None


def _probe_page(method, url, headers, body, needle=None):
    """One fetch inside the signed-in `qa` browser: (result, None), or (None, 'api-probe: …' problem). Every value
    is a JSON string in the script, so page or caller text can't break out of it. A URL on another host than the
    page's is sent from the shown frame that host serves (an app shell's module): from the shell's page the browser's
    cross-origin rule refuses it, which read like an outage of the app (found live)."""
    from . import crawl  # the frame target; crawl sits below this module

    init = {
        "method": method,
        "credentials": "include",
        "headers": headers,
        **({"body": body} if body is not None else {}),
    }
    want = f"new URL({json.dumps(url)}).host"
    send = (
        f"try {{ const r = await fetch({json.dumps(url)}, {json.dumps(init)}), h = {{}}, "
        f"ok = {json.dumps(list(API_SAFE_HEADERS))}, needle = {json.dumps(needle)}; "
        "r.headers.forEach((v, k) => { if (ok.includes(k) || k.startsWith('x-ratelimit-')) h[k] = v; }); "
        "const t = await r.text(), out = {status: r.status, ok: r.ok, url: r.url, headers: h, "
        f"body: t.slice(0, {API_PAGE_CAP})}}; if (needle) out.contains = t.includes(needle); "
        "return JSON.stringify(out); } catch (e) { return JSON.stringify({error: String(e), from: location.host, "
        f"cross: {want} !== location.host}}); }}"
    )
    framed = (
        f"if ({want} !== location.host && [...document.querySelectorAll('iframe')].some(f => {{ try {{ "
        f"return new URL(f.src, location.href).host === {want}; }} catch (e) {{ return false; }} }})) "
        "return JSON.stringify({in_frame: true}); "
    )
    res, problem = _eval(f"(async () => {{ {framed}{send} }})()")
    if problem:
        return None, problem
    if res.get("in_frame"):
        res = None
        in_frame = f"async el => {{ if ({want} !== location.host) return JSON.stringify({{skip: true}}); {send} }}"
        for n in range(crawl.MAX_FRAMES):
            got, problem = _eval(in_frame, crawl.FRAME.format(n))
            if problem:  # no such frame (the module is mounted and hidden, or it went away)
                break
            if not got.get("skip"):
                res = got
                break
        if res is None:  # the page sends it after all, as it does for a host no frame serves
            res, problem = _eval(f"(async () => {{ {send} }})()")
            if problem:
                return None, problem
    if res.get("error"):
        _note_probe(method, url, "FAILED")
        cross = (
            f" (sent from {core.short(str(res.get('from') or '?'), 80)} to another host: the browser's cross-origin "
            "rule refuses such a request before the app sees it, so this says nothing about the app; open a page that "
            "shows a frame of that host and probe again)"
            if res.get("cross") is True
            else ""
        )
        return None, f"api-probe: the request failed in the browser: {core.short(str(res['error']), 200)}{cross}"
    if not isinstance(res.get("status"), int):
        return None, f"api-probe: unexpected browser output ({core.short(json.dumps(res), 120)})"
    _note_probe(method, url, res["status"])
    return res, None


def _probe_headers(headers, content_type, body, method):
    """The request headers from --header 'Name: value' words and --content-type, or BadInput."""
    out = {}
    for h in headers:
        name, colon, value = str(h).partition(":")
        name = name.strip()
        if not colon or not _HEADER_NAME_RE.fullmatch(name) or re.search(r"[\r\n]", value):
            raise core.BadInput(f"api-probe: --header takes 'Name: value' on one line (got {core.short(str(h), 60)!r})")
        if name.lower() in API_FORBIDDEN_HEADERS:
            raise core.BadInput(
                f"api-probe: the {name} header is refused: the browser's own session authenticates the request"
            )
        if name.lower() in API_OVERRIDE_HEADERS:
            raise core.BadInput(
                f"api-probe: the {name} header is refused: the method is the one given, so a write is checked as it is"
            )
        if name.lower() in (k.lower() for k in out):
            raise core.BadInput(f"api-probe: header {name} given twice")
        out[name] = value.strip()
    has_type = lambda: "content-type" in (k.lower() for k in out)
    if content_type is not None:
        if has_type():
            raise core.BadInput("api-probe: give the content type once (--content-type or --header 'Content-Type: …')")
        out["Content-Type"] = content_type
    if body is not None:
        if method in API_READS:
            raise core.BadInput(f"api-probe: a {method} takes no body")
        if not has_type():
            out["Content-Type"] = "application/json"
    return out


def _own_record(text):
    """Is this GET body one record of the run: a JSON object (or the object in its `data`, or that object's JSON:API
    `attributes`) with a text field of its own named qa-sdet-…? An enveloped list or a real record holding a qa-sdet-
    child is not; an object with an id of its own is a record, so its `data` is a child (an event's payload)."""
    try:
        doc = json.loads(text)
    except (ValueError, RecursionError):
        return False
    envelope = isinstance(doc, dict) and isinstance(doc.get("data"), dict) and not {"id", "_id", "uuid"} & doc.keys()
    doc = doc["data"] if envelope else doc
    if not isinstance(doc, dict):
        return False
    fields = list(doc.values()) + (list(doc["attributes"].values()) if isinstance(doc.get("attributes"), dict) else [])
    return any(isinstance(v, str) and v.startswith(API_SCOPE) for v in fields)


def api_probe(method, url, body=None, content_type=None, headers=()):
    """One authenticated request from inside the signed-in `qa` browser (the session stays in the browser: no cookie or
    token is read or printed), sent by the page or by the shown frame the URL's host serves. Prints {status, ok, headers, body}: only contract headers, the body scrubbed and cut at
    API_BODY_CAP characters. GET/HEAD/OPTIONS always; POST/PUT/PATCH/DELETE only under a run marker with api_writes, on
    qa-sdet- records: a POST body must hold one and its URL name a collection, not a record; for PUT/PATCH/DELETE a GET of the same URL must show one (and not be a
    list). Exit 0 = the request ran (any HTTP status), 1 = browser trouble, 2 = refused."""
    method = str(method).upper()
    if method not in API_READS + API_WRITES:
        raise core.BadInput(f"api-probe: method must be one of {', '.join(API_READS + API_WRITES)} (got {method!r})")
    _, hosts = session.qa_config("api-probe")
    if not core.url_allowed(url, hosts):
        raise core.BadInput(f"api-probe: {url!r} must be a full http(s) URL in allowedHosts ({sorted(hosts)})")
    if word := auth_segment(url):
        raise core.BadInput(
            f"api-probe: {urlsplit(url).path!r} looks like a login, session or token endpoint ({word}); "
            "credentials stay out of agent output, so it is not probed"
        )
    if word := profile_segment(url):
        raise core.BadInput(
            f"api-probe: {urlsplit(url).path!r} looks like the user's own profile ({word}); "
            "its answer carries credentials and stays out of agent output, so it is not probed"
        )
    if any(k.lower() == "_method" for k, _ in parse_qsl(urlsplit(url).query, keep_blank_values=True)):
        raise core.BadInput("api-probe: a `_method` parameter is refused: the method is the one given")
    hdrs = _probe_headers(headers, content_type, body, method)
    if method in API_WRITES:
        if not _api_writes_on():
            raise core.BadInput(
                f"api-probe: {method} writes data: only a run started with --api-writes may send it "
                "(rerun /qa-sdet:qa-explore or /qa-sdet:qa-ticket with --api-writes)"
            )
        if method == "POST" and API_SCOPE not in (body or ""):
            raise core.BadInput(
                f"api-probe: POST refused: the body must hold a {API_SCOPE}… value (only records this run creates)"
            )
        if method == "POST" and (seg := post_on_record(urlsplit(url).path)):
            raise core.BadInput(
                f"api-probe: POST refused: {urlsplit(url).path!r} names one record or an action on one ({seg}), "
                "which may not be this run's; POST to a collection (/api/zones) to create a record"
            )
        if method != "POST":  # the record it names must be one of the run's, and one record, not a list
            before, problem = _probe_page(
                "GET", url, {k: v for k, v in hdrs.items() if k.lower() != "content-type"}, None, API_SCOPE
            )
            if problem:
                print(problem, file=sys.stderr)
                return 1
            try:
                is_list = isinstance(json.loads(before.get("body") or ""), list)
            except (ValueError, RecursionError):
                is_list = False
            own = _own_record(str(before.get("body") or ""))
            if not (before.get("ok") and before.get("contains") is True and own) or is_list:
                raise core.BadInput(
                    f"api-probe: {method} refused: a GET of {url} (HTTP {before['status']}) doesn't show one "
                    f"{API_SCOPE}… record"
                    + (" (it is a list: name one record)" if is_list else "")
                    + "; only records this run created are changed"
                )
    res, problem = _probe_page(method, url, hdrs, body)
    if problem:
        print(problem, file=sys.stderr)
        return 1
    out = {"status": res["status"], "ok": bool(res.get("ok"))}
    final = str(res.get("url") or url)
    if core.url_allowed(final, hosts):
        text, cut = _scrub_body(str(res.get("body") or ""))
        out |= {"headers": _safe_headers(res.get("headers")), "body": text}
        if cut:
            out["body_truncated"] = True
    else:  # redirected off the QA hosts (an SSO page): its content is not the app's
        out |= {"headers": {}, "redirected_to": urlsplit(final).hostname or "?"}
    print(json.dumps(out, ensure_ascii=False))
    return 0


# ---------- qa-mem probe: the read-only checks of the page the explorer has open ----------
PAGE_PROBES = ("broken", "map", "narrow", "dark", "canary", "rows")
NARROW = ("390", "844")  # a phone's window
# the iframes crawl.FRAME can enter (`iframe:visible`: a box, and not hidden): an app shell keeps hidden modules mounted
VISIBLE_FRAMES_JS = (
    "[...document.querySelectorAll('iframe')].filter(f => { const r = f.getBoundingClientRect(); "
    "return r.width > 0 && r.height > 0 && (f.checkVisibility ? f.checkVisibility() : true) "
    "&& getComputedStyle(f).visibility !== 'hidden'; }).length"
)
# Visible breakage the page doesn't report (agents/qa-explorer.md step 5). Visibility comes from the element's box and
# style, not `offsetParent` (null for every position: fixed toast or modal); code blocks and text areas are skipped.
BROKEN_JS = r"""(() => { const out = [], vis = el => { if (!el || !el.isConnected) return false; const r = el.getBoundingClientRect(), cs = getComputedStyle(el);
    return (r.width > 0 || r.height > 0) && cs.visibility !== 'hidden' && cs.display !== 'none' && cs.opacity !== '0'; };
  const bad = /\b(NaN|undefined|Invalid Date)\b|\[object Object\]/, tpl = /\{\{[^}]{1,60}\}\}|\x24\{[^}]{1,60}\}|\{\d\}/,
    key = /\b(?:errors?|labels?|common|messages?|validation|buttons?|tooltips?|placeholders?)(?:\.[a-z][a-z0-9_-]*)+\b/, zero = /\b0 \w+ (?:shown|found|loaded)\b/i,
    iso = /\b\d{4}-\d\d-\d\dT\d\d:\d\d/, name = /\b[A-Z]{2,}(?:_[A-Z]{2,})+\b/, pct = /(\d{3,})(?:[.,]\d+)?\s?%/, seen = {};
  const raw = (kind, t) => { seen[kind] = (seen[kind] || 0) + 1; if (seen[kind] < 3) out.push(kind + ': ' + t.slice(0, 60)); };
  const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n; (n = w.nextNode());) { const t = n.textContent.trim(), p = n.parentElement; if (!t || !p || /^(SCRIPT|STYLE|TEXTAREA|PRE|CODE|NOSCRIPT)$/.test(p.tagName) || !vis(p)) continue;
    if (bad.test(t)) out.push('text: ' + t.slice(0, 80)); if (tpl.test(t) || key.test(t)) out.push('leaked template or key: ' + t.slice(0, 80)); if (zero.test(t)) out.push('zero count (see the request behind it): ' + t.slice(0, 60));
    if (iso.test(t)) raw('raw timestamp', t); if (name.test(t)) raw('internal name', t); const m = t.match(pct); if (m && +m[1] > 100) raw('over 100%', t); }
  for (const i of document.images) if (i.complete && !i.naturalWidth && vis(i)) out.push('broken image: ' + (i.alt || i.src).slice(0, 80));
  if (document.documentElement.scrollWidth > innerWidth + 2) out.push('wider than the window');
  for (const b of document.querySelectorAll('[aria-busy=true]')) if (vis(b)) out.push('still busy: ' + (b.id || b.tagName));
  const ids = {}; for (const e of document.querySelectorAll('[id]')) if (!e.closest('svg')) ids[e.id] = (ids[e.id] || 0) + 1;
  for (const k in ids) if (ids[k] > 1) out.push('duplicate id: ' + k + ' x' + ids[k]);
  for (const e of document.querySelectorAll('button, a[href], input:not([type=hidden]), select, textarea')) { if (!vis(e)) continue;
    if (!(e.getAttribute('aria-label') || e.getAttribute('aria-labelledby') || e.textContent.trim() || (e.labels && e.labels.length) || e.title || e.placeholder || (/^(submit|button|reset)$/.test(e.type) && e.value))) out.push('no accessible name: ' + e.outerHTML.slice(0, 60));
    const r = e.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2;
    if (e.matches('button, [type=submit], input:not([type=hidden]), select, textarea') && x > 0 && y > 0 && x < innerWidth && y < innerHeight) { const t = document.elementFromPoint(x, y);
      if (t && t !== e && !e.contains(t) && !t.contains(e) && !(t.closest('label') && t.closest('label').control === e)) out.push('covered: ' + (e.id || e.name || e.textContent.trim().slice(0, 30) || e.tagName) + ' by ' + (t.id || t.tagName)); } }
  return out.slice(0, 20); })()"""
# text that can barely be read on its background (contrast ratio under 1.5), and the page's background
DARK_JS = r"""(() => { const num = c => /^rgba?\(/.test(c) ? c.match(/[\d.]+/g).slice(0, 3).map(v => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); }) : null,
    lum = c => { const x = num(c); return x ? 0.2126 * x[0] + 0.7152 * x[1] + 0.0722 * x[2] : NaN; };
  const bgOf = el => { for (; el; el = el.parentElement) { const c = getComputedStyle(el).backgroundColor, a = c.match(/[\d.]+/g); if (a && (a.length < 4 || +a[3] > 0.5)) return c; } return 'rgb(255, 255, 255)'; };
  const out = [], w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n; (n = w.nextNode()) && out.length < 8;) { const p = n.parentElement, t = n.textContent.trim(); if (!t || !p || /^(SCRIPT|STYLE|NOSCRIPT)$/.test(p.tagName)) continue;
    const r = p.getBoundingClientRect(), cs = getComputedStyle(p); if (!(r.width > 0 && r.height > 0) || cs.visibility === 'hidden' || cs.opacity === '0') continue;
    const a = lum(cs.color) + 0.05, b = lum(bgOf(p)) + 0.05, ratio = Math.max(a, b) / Math.min(a, b); if (ratio < 1.5) out.push(t.slice(0, 30) + ' (' + ratio.toFixed(1) + ')'); }
  return {background: bgOf(document.body), faint: out}; })()"""
# where typed text shows: the innermost elements holding it, and whether markup in it became elements
CANARY_JS = (
    "(m => [...document.querySelectorAll('body *')].filter(e => e.textContent.includes(m) && "
    "![...e.children].some(c => c.textContent.includes(m))).slice(0, 5).map(e => ({tag: e.tagName, "
    "text: e.textContent.slice(0, 80), injected: e.querySelectorAll('b').length})))(__TEXT__)"
)
# a grid that draws only the rows in view moves its row elements: the order the user sees is their place on screen
ROWS_JS = (
    "(css => [...document.querySelectorAll(css)].map(r => [r.getBoundingClientRect().top, "
    "r.textContent.trim().slice(0, 60)]).sort((a, b) => a[0] - b[0]).map(x => x[1]).slice(0, 60))(__CSS__)"
)


def _page_value(expr, target=None):
    """(the parsed JSON object one `--raw eval` of expr returned, None) or (None, the error text)."""
    from . import crawl  # it sits below this module

    ok, out = crawl.pw(["--raw", "eval", expr] + ([target] if target else []), crawl.EVAL_SECONDS)
    v = session.unwrap_raw(out) if ok else None
    v = session.unwrap_raw(v) if isinstance(v, str) else v  # --raw prints the JSON string, quoted or not
    if isinstance(v, dict):
        return v, None
    return None, (out if not ok else f"unexpected browser output ({core.short(' '.join(out.split()), 120)})")


def _everywhere(expr):
    """expr (a JS expression whose value is JSON) in the top document, then in each shown iframe as crawl.FRAME enters
    it, at most crawl.MAX_FRAMES: (([(where, value)], notes, shown frames), None), where "" is the top document and a
    frame is named by the prefix a locator takes in it (core.frame_prefix); (None, error text) when the top document
    can't be read."""
    from . import crawl

    top, err = _page_value(f"JSON.stringify({{v: {expr}, frames: {VISIBLE_FRAMES_JS}}})")
    if top is None:
        return None, err
    found, notes = [("", top.get("v"))], []
    frames = top.get("frames") if isinstance(top.get("frames"), int) else 0
    for f in range(min(frames, crawl.MAX_FRAMES)):
        res, err = _page_value(f"el => JSON.stringify({{v: {expr}}})", crawl.FRAME.format(f))
        if res is None:  # no such frame (it went away) is no failure
            if "does not match any elements" not in err:
                notes.append(f"frame {f} failed ({core.short(' '.join(err.split()), 120)})")
            break
        if res.get("v"):  # one more call, only for a frame that holds something
            found.append((core.frame_prefix(f, *crawl._frame_ident(f)), res["v"]))
    return (found, notes, frames), None


def _broken():
    got, err = _everywhere(BROKEN_JS)
    if got is None:
        return None, err
    found, notes, frames = got
    hits = [
        (f"in frame {where}: " if where else "") + str(h)
        for where, v in found
        for h in (v if isinstance(v, list) else [])
    ]
    return {"probe": "broken", "frames": frames, "hits": hits} | ({"notes": notes} if notes else {}), None


def _narrow():
    """The broken-output probe at a phone's width; the window size is put back whatever happens."""
    from . import crawl

    size, err = _page_value("JSON.stringify({w: innerWidth, h: innerHeight})")
    if size is None:
        return None, err
    back = [str(int(size.get("w") or 1280)), str(int(size.get("h") or 800))]
    try:
        ok, out = crawl.pw(["resize", *NARROW], crawl.EVAL_SECONDS)
        res, err = _broken() if ok else (None, out)
    finally:
        crawl.pw(["resize", *back], crawl.EVAL_SECONDS)
    if res is None:
        return None, err
    return res | {"probe": "narrow", "size": "x".join(NARROW), "restored": "x".join(back)}, None


def _dark():
    """The contrast read in light, then in dark mode; the emulation is cleared whatever happens."""
    from . import crawl

    light, err = _everywhere(DARK_JS)
    if light is None:
        return None, err
    try:
        ok, out = crawl.pw(["set-color-scheme", "dark"], crawl.EVAL_SECONDS)
        dark, err = _everywhere(DARK_JS) if ok else (None, out)
    finally:
        crawl.pw(["clear-color-scheme"], crawl.EVAL_SECONDS)
    if dark is None:
        return None, err
    lt, dk = ({where or "top": v for where, v in got[0]} for got in (light, dark))
    res = {"probe": "dark", "light": lt.pop("top", None), "dark": dk.pop("top", None)}
    res["ignores_dark_mode"] = (res["light"] or {}).get("background") == (res["dark"] or {}).get("background")
    if lt or dk:
        res["frames"] = {"light": lt, "dark": dk}
    return res, None


def _found_in(expr, key, kind):
    """canary and rows: what the top document holds, and what each shown frame holds."""
    got, err = _everywhere(expr)
    if got is None:
        return None, err
    found, notes, _ = got
    res = {"probe": kind, key: next((v for where, v in found if v and not where), [])}
    framed = {where: v for where, v in found if where and v}
    if framed:
        res["in_frames"] = framed
    return res | ({"notes": notes} if notes else {}), None


def _map(hosts):
    """The page's same-host links and the triggers of its in-page states (crawl.HARVESTER_JS), with the states of the
    shown frames on allowedHosts (a frame's own links are no page users open)."""
    from . import crawl

    top, err = _page_value(f"JSON.stringify({{...JSON.parse({crawl.HARVESTER_JS}), frames: {VISIBLE_FRAMES_JS}}})")
    if top is None:
        return None, err
    pairs = lambda v: [x for x in (v if isinstance(v, list) else []) if isinstance(x, list) and len(x) == 2]
    states, notes = pairs(top.get("states")), []
    frames = top.get("frames") if isinstance(top.get("frames"), int) else 0
    for f in range(min(frames, crawl.MAX_FRAMES)):
        fh, err = _page_value(crawl.FRAME_HARVEST_JS, crawl.FRAME.format(f))
        if fh is None:
            if "does not match any elements" not in err:
                notes.append(f"frame {f} failed ({core.short(' '.join(err.split()), 120)})")
            break
        if core.url_allowed(f"https://{fh.get('host') or ''}/", hosts):
            states += pairs(fh.get("states"))
    kept = {}  # one per kind and trigger; one that deletes or signs out is never opened
    for st in states:
        if all(isinstance(x, str) for x in st) and st[1].strip() and not core.SKIP_LINK_RE.search(st[1]):
            kept.setdefault((st[0], st[1]), st)
    res = {"probe": "map", "links": pairs(top.get("links")), "states": list(kept.values())}
    return res | ({"notes": notes} if notes else {}), None


def map_transitions(links, base_url, hosts, here=""):
    """The run file's transitions from `probe map`'s links ([path, text]): a path on the app's own host, under qaBaseUrl
    (memory keeps routes below it), never a sign-in, sign-out or delete link, nor one to `here` (the page itself), one
    per route."""
    base = urlsplit(str(base_url or ""))
    origin, prefix = f"{base.scheme}://{base.netloc}", base.path.rstrip("/")
    out = {}
    for raw, label in links:
        path, _, frag = raw.partition("#")
        hash_route = core.route_hash(frag)
        if not raw.startswith("/") or raw.startswith("//") or (prefix and not (path + "/").startswith(prefix + "/")):
            continue
        to = (path[len(prefix) :] or "/") + hash_route
        if (
            not core.url_allowed(origin + path, hosts)
            or auth_segment(origin + path + hash_route, PAGE_AUTH_SEGMENTS)
            or auth_segment(origin + hash_route[1:].lstrip("!"), PAGE_AUTH_SEGMENTS)  # #/login is a sign-in page too
            or core.SKIP_LINK_RE.search(f"{to} {label}")
            or core.norm_route(to) == core.norm_route(here)
        ):
            continue
        out.setdefault(core.norm_route(to), {"to": to, "trigger": label, "kind": "link", "sample_path": to})
    return list(out.values())


def page_probe(kind, arg=None):
    """(the result of `qa-mem probe <kind>` as a dict, None) or (None, why it couldn't run). Read-only: nothing is
    clicked or typed; narrow and dark put the window size and the color scheme back."""
    _, hosts = session.qa_config("probe")
    if kind == "broken":
        res, err = _broken()
    elif kind == "narrow":
        res, err = _narrow()
    elif kind == "dark":
        res, err = _dark()
    elif kind == "map":
        res, err = _map(hosts)
    elif kind == "canary":
        res, err = _found_in(CANARY_JS.replace("__TEXT__", json.dumps(arg)), "found", kind)
    else:
        res, err = _found_in(ROWS_JS.replace("__CSS__", json.dumps(arg)), "rows", kind)
    if res is None:
        hint = "is the browser open? (qa-mem page-start)"
        return None, f"probe {kind}: browser tool failed ({core.short(' '.join(str(err).split()), 200)}); {hint}"
    return res, None
