"""`api-probe`: one read sent from inside the signed-in `qa` browser, with its header rules. `probe`:
the read-only checks of the page the explorer has open (broken output, its states and links, a narrow window, dark mode,
typed markup read back, rows in the order shown), in the top document and each shown iframe."""

import json
import os
import re
import sys
from urllib.parse import parse_qsl, unquote, urlsplit

from . import core, locators, run_folder, scrub, session
from .session import VISIBLE_FRAMES_JS, look, page_data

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
# The segments of a sign-in call, which changes no data: the LAST segment of a GET/POST path (PUT/PATCH/DELETE and
# writes under /api/auth/users or /api/sessions/7 or POST /api/tokens are data changes). A POST to /session or
# /sessions with no id after it signs in too.
SIGN_IN_LAST = {
    "login",
    "logout",
    "signin",
    "signout",
    "oauth",
    "oauth2",
    "token",
    "refreshtoken",
    "accesstoken",
    "idtoken",
    "jwt",
    "auth",
    "sso",
    "saml",
    "authenticate",
}
# Positive matchers for GraphQL sign-in operations (never a verb denylist: unknown verbs default to data change)
_SIGN_IN_STARTS = {"login", "logout", "signin", "signout", "authenticate", "reauthenticate"}
_SIGN_IN_VERBS = {
    "refresh",
    "renew",
    "verify",
    "validate",
    "exchange",
    "issue",
    "obtain",
    "acquire",
    "introspect",
    "mint",
}
_SIGN_IN_TOKENS = {
    "token",
    "accesstoken",
    "refreshtoken",
    "idtoken",
    "jwt",
    "session",
    "auth",
    "sso",
    "oauth",
    "oauth2",
    "saml",
}
_SESSION_OPS = {"createsession", "startsession", "beginsession", "opensession", "endsession", "closesession"}
_TOKEN_SUFFIXES = {
    "create",
    "refresh",
    "renew",
    "exchange",
    "verify",
    "validate",
    "login",
    "logout",
    "signin",
    "signout",
    "callback",
}
GQL_NAME = re.compile(r"[A-Za-z_]\w{0,59}", re.ASCII)  # a GraphQL operation name: it goes into a signal's key
_GQL_SKIP_RE = re.compile(r'"""[\s\S]*?"""|"(?:\\.|[^"\\\n])*"|#[^\n]*')
_GQL_OP_RE = re.compile(r"\b(query|mutation|subscription)\b(?:\s+([A-Za-z_]\w*))?")
PROFILE_SEGMENTS = {
    "me",
    "profile",
    "userinfo",
    "whoami",
    "currentuser",
}  # the user's own profile: its answer is never read or probed either
API_BODY_CAP = 4000  # characters of the scrubbed body printed
API_PAGE_CAP = 200_000  # characters the page hands back
_HEADER_NAME_RE = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")


def segments(path):
    """The segments of a URL path as the credential rules read them: lower case, `%`-escapes decoded before splitting on
    `/` (so `%2F` cannot hide a segment), a `;jsessionid=1` parameter dropped, the last one without its extension, `-`
    and `_` ignored (`/api/Sign-In.json` -> api, signin; `/api/users%2Fme` -> api, users, me)."""
    # Decode percent-escapes before splitting so `%2F` cannot bypass auth/profile segment checks (#113)
    parts = [x.partition(";")[0].lower() for x in unquote(path).split("/") if x]
    if parts:
        parts[-1] = parts[-1].rsplit(".", 1)[0]  # an extension
    return [re.sub(r"[-_]", "", x) for x in parts if x]


PAGE_AUTH_SEGMENTS = API_AUTH_SEGMENTS - {"apikey", "apikeys"}  # a page named so lists keys: the app's own page


def auth_segment(url, words=API_AUTH_SEGMENTS):
    """The login/session/token word a path segment of the URL is, or None (`/api/Sign-In.json` -> signin). A page
    route is checked against PAGE_AUTH_SEGMENTS: `/settings/api-keys` is no sign-in page."""
    return next((w for w in segments(urlsplit(url).path) if w in words), None)


def profile_segment(url):
    """The profile word a path segment of the URL is (`/api/users/me` -> me), or None."""
    return next((w for w in segments(urlsplit(url).path) if w in PROFILE_SEGMENTS), None)


def _op_terms(name):
    """The words of a GraphQL operation name, camel case split and in lower case, and every run of them joined, as the
    path rules read a segment (`sign-in` is signin): SignIn -> sign, in, signin; WhoAmI -> who, am, i, whoami, ..."""
    words = _op_words(name)
    return {"".join(words[i:j]) for i in range(len(words)) for j in range(i + 1, len(words) + 1)}


def _op_words(name):
    """A GraphQL operation name's words, camel case split and in lower case (update_sso -> update, sso)."""
    return [w.lower() for w in re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])", name)]


def credential_call(path, operation=""):
    """Whether a call's body carries credentials, so nobody reads it: an auth or profile word in its path
    (`/api/auth/users`, `/api/sessions/7`, `/api/users/me`), or a sign-in or profile GraphQL operation (`RefreshToken`,
    `GetCurrentUser`, `WhoAmI`; '' for none). Every sign-in call is one; a profile write is one and still changes data.
    The path's own segments, never urlsplit's: it reads `//session/abc` as a host `session`."""
    parts = segments(path)
    return (
        not API_AUTH_SEGMENTS.isdisjoint(parts)
        or not PROFILE_SEGMENTS.isdisjoint(parts)
        or not _op_terms(operation).isdisjoint(API_AUTH_SEGMENTS | PROFILE_SEGMENTS)
    )


def sign_in_call(method, path, operation=""):
    """Whether a call is a sign-in, which changes no data: GET/POST whose path's last segment is a sign-in word
    (`/api/auth/logout`, `/oauth/token`, an OAuth `callback` under an auth segment), a POST to `/session` or `/sessions`
    with no id after it, or a GraphQL operation matching a positive sign-in pattern (`SignIn`, `RefreshToken`,
    `CreateSession`). PUT, PATCH and DELETE on any path, `POST /api/tokens`, writes elsewhere under an auth-named path
    (`POST /api/auth/users`, `DELETE /api/sessions/7`, `PUT /api/settings/sso`), management mutations (`ToggleSso`,
    `UpdateSsoConfig`, `RevokeToken`, `ClearTokens`) and profile writes are data changes."""
    parts = segments(path)
    last = parts[-1] if parts else ""
    sign_in_path = method in ("GET", "POST") and (
        last in SIGN_IN_LAST
        or (method == "POST" and last in ("session", "sessions"))
        or (last == "callback" and any(w in API_AUTH_SEGMENTS for w in parts[:-1]))
    )
    return sign_in_path or _sign_in_operation(operation)


def _sign_in_operation(name):
    """Whether a GraphQL operation is a sign-in (positive match, never a verb denylist): starts with login/logout/
    signin/signout/authenticate, starts/ends a session (`CreateSession`, `StartSession`), refreshes/verifies/exchanges
    a token (`RefreshToken`, `VerifyToken`, `ExchangeToken`), or is `<token|auth|sso|...><sign-in verb>` (`TokenCreate`,
    `SsoLogin`). Anything else (`ToggleSso`, `UpdateAuthSettings`, `ClearTokens`, `DeleteSession`) is a data change."""
    words = _op_words(name)
    if not words:
        return False
    joined = "".join(words)
    if words[0] in _SIGN_IN_STARTS or "".join(words[:2]) in _SIGN_IN_STARTS or joined in _SESSION_OPS:
        return True
    rest = "".join(words[1:])
    if words[0] in _SIGN_IN_VERBS and rest in _SIGN_IN_TOKENS:
        return True
    return words[0] in _SIGN_IN_TOKENS and (not rest or rest in _TOKEN_SUFFIXES)


def _gql_top_level(query: str) -> str:
    """Top-level GraphQL document text outside comments, strings, selection sets and argument lists."""
    clean = _GQL_SKIP_RE.sub(" ", query)
    out: list[str] = []
    depth = 0
    for ch in clean:
        if ch in "{(":
            depth += 1
            out.append(" ")
        elif ch in "})":
            depth = max(0, depth - 1)
            out.append(" ")
        elif depth == 0:
            out.append(ch)
    return "".join(out)


def gql_operation(text: str) -> tuple[str, bool | None]:
    """(operation name or '', whether it is a mutation) of a GraphQL request body (single or batched, inspecting every
    item in the batch); ('', None) for non-GraphQL bodies. Comments and leading fragments are handled; an unknown
    (persisted) entry alongside text queries keeps kind as None unless another entry is a mutation."""
    try:
        sent = json.loads(text)
    except (ValueError, RecursionError):
        return "", None
    names: list[str] = []
    saw_mutation, saw_query, saw_unknown = False, False, False
    for o in sent if isinstance(sent, list) else [sent]:
        if not isinstance(o, dict):
            continue
        said = o["operationName"] if isinstance(o.get("operationName"), str) else ""
        if not isinstance(o.get("query"), str):  # persisted query: name + hash, kind unknown
            if GQL_NAME.fullmatch(said):
                names.append(said)
            if said or "extensions" in o:
                saw_unknown = True
            continue
        ops = _GQL_OP_RE.findall(_gql_top_level(o["query"]))
        hit = next((op for op in ops if op[1] == said), None) if said else None
        hit = hit or (ops[0] if ops else None)
        if hit:
            op_kind, op_name = hit
            said = said or op_name
            if GQL_NAME.fullmatch(said):
                names.append(said)
            if op_kind == "mutation":
                saw_mutation = True
            else:
                saw_query = True
        elif _GQL_SKIP_RE.sub(" ", o["query"]).lstrip().startswith("{"):
            if GQL_NAME.fullmatch(said):
                names.append(said)
            saw_query = True
        else:
            if GQL_NAME.fullmatch(said):
                names.append(said)
            saw_unknown = True
    mutation: bool | None = True if saw_mutation else (None if saw_unknown or not saw_query else False)
    # the batch's one answer holds every operation's: a sign-in or profile operation anywhere in it names the call
    return next((n for n in names if credential_call("", n)), names[0] if names else ""), mutation


def url_gql_operation(url: str) -> tuple[str, bool | None]:
    """gql_operation of a GraphQL call sent in a URL query string (`operationName` / `query` parameters)."""
    try:
        sent = dict(parse_qsl(urlsplit(url).query))
    except ValueError:
        return "", None
    if not ("operationName" in sent or "query" in sent):
        return "", None
    return gql_operation(json.dumps({k: v for k, v in sent.items() if k in ("operationName", "query")}))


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
    """One line in the page's probes file for a request api-probe sent in an explorer's run: the browser logs
    it as it logs the page's own, and the report's signals leave it out (found live: a probe that failed on CORS was
    listed as a new severe app signal). Best effort: no run, or a file that can't be written, changes nothing."""
    for base in dict.fromkeys(b for b in (os.getcwd(), os.environ.get("CLAUDE_PROJECT_DIR")) if b):
        run = run_folder.named_run(core.qa_out_of(base))
        if run:
            try:
                with open(run_folder.browser_file(run.run, run.slug, "probes"), "a", encoding="utf-8") as f:
                    f.write(json.dumps({"method": method, "url": scrub.redact(url), "status": status}) + "\n")
            except OSError:
                pass
            return


# api-probe's one run-code: the request is sent from the page, or, for a URL on another host than the page's, from the
# first shown iframe that host serves (an app shell's module: from the shell's page the browser's cross-origin rule
# refuses it, which read like an outage of the app, found live); the page sends it when no shown frame does. The
# sending function runs in the page or the frame, as an eval's script does; the URL, the request and the header names
# enter as JSON data (__DATA__), never as code.
API_RC = """async page => { const [url, init, ok, cap, max] = __DATA__;
  const send = async ([url, init, ok, cap]) => { try { const r = await fetch(url, init), h = {};
      r.headers.forEach((v, k) => { if (ok.includes(k) || k.startsWith('x-ratelimit-')) h[k] = v; });
      const t = await r.text(); return {status: r.status, ok: r.ok, url: r.url, headers: h, body: t.slice(0, cap)}; }
    catch (e) { return {error: String(e), from: location.host, cross: new URL(url).host !== location.host}; } };
  const host = u => { try { return new URL(u).host; } catch (e) { return ''; } }, want = host(url);
  if (host(page.url()) !== want) for (const h of (await page.locator('iframe:visible').elementHandles()).slice(0, max)) {
    const f = await h.contentFrame(); if (f && host(f.url()) === want) return f.evaluate(send, [url, init, ok, cap]); }
  return page.evaluate(send, [url, init, ok, cap]); }"""


def _probe_page(method, url, headers):
    """One fetch inside the signed-in `qa` browser, in one call (API_RC): (result, None), or (None, 'api-probe: …'
    problem)."""
    init = {"method": method, "credentials": "include", "headers": headers}
    data = [url, init, list(API_SAFE_HEADERS), API_PAGE_CAP, session.MAX_FRAMES]
    hint = "is the browser open? (qa-mem browser-open or page-start)"
    a = session.page_script(API_RC, data, timeout=30)
    if a.failure in (session.CLOSED, session.TOOL_FAILED):
        return None, f"api-probe: browser tool failed ({core.short(a.said, 200)}); {hint}"
    res = a.obj
    if res is None:
        return None, f"api-probe: {core.short(a.why(), 160)}"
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


def _probe_headers(headers):
    """The request headers from --header 'Name: value' words, or BadInput."""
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
                f"api-probe: the {name} header is refused: the method is the one given, so a read stays a read"
            )
        if name.lower() in (k.lower() for k in out):
            raise core.BadInput(f"api-probe: header {name} given twice")
        out[name] = value.strip()
    return out


def api_probe(method, url, headers=()):
    """One authenticated read from inside the signed-in `qa` browser (the session stays in the browser: no cookie or
    token is read or printed), sent by the page or by the shown frame the URL's host serves. Prints {status, ok,
    headers, body}: only contract headers, the body scrubbed and cut at API_BODY_CAP characters. GET, HEAD and OPTIONS
    only: a write goes through the app's UI. Exit 0 = the request ran (any HTTP status), 1 = browser trouble, 2 =
    refused."""
    method = str(method).upper()
    if method not in API_READS:
        raise core.BadInput(
            f"api-probe: method must be one of {', '.join(API_READS)} (got {method!r}): it sends reads only; a change "
            "goes through the app's UI"
        )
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
    gql_op, gql_mut = url_gql_operation(url)
    if gql_op and credential_call("", gql_op):
        raise core.BadInput(
            f"api-probe: GraphQL operation {gql_op!r} looks like a login, session, token or profile operation; "
            "credentials stay out of agent output, so it is not probed"
        )
    if gql_mut is True:
        raise core.BadInput(
            f"api-probe: {urlsplit(url).path!r} carries a GraphQL mutation in its query string: "
            "it sends reads only; a change goes through the app's UI"
        )
    res, problem = _probe_page(method, url, _probe_headers(headers))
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
PAGE_PROBES = ("broken", "map", "narrow", "dark", "keyboard", "canary", "rows")
NARROW = ("390", "844")  # a phone's window
# Visible breakage the page doesn't report (agents/qa-explorer.md step 5). Visibility comes from the element's box and
# style, not `offsetParent` (null for every position: fixed toast or modal); code blocks and text areas are skipped.
BROKEN_JS = r"""(() => { const kinds = {}, order = [], CAP = 3, vis = el => { if (!el || !el.isConnected) return false; const r = el.getBoundingClientRect(), cs = getComputedStyle(el);
    return (r.width > 0 || r.height > 0) && cs.visibility !== 'hidden' && cs.display !== 'none' && cs.opacity !== '0'; };
  const add = (kind, v) => { let g = kinds[kind]; if (!g) { g = kinds[kind] = {items: [], seen: new Set(), n: 0}; order.push(kind); }
    g.n++; if (g.items.length < CAP && !g.seen.has(v)) { g.seen.add(v); g.items.push(v); } };
  const bad = /\b(NaN|undefined|Invalid Date)\b|\[object Object\]/, tpl = /\{\{[^}]{1,60}\}\}|\x24\{[^}]{1,60}\}|\{\d\}/,
    key = /\b(?:errors?|labels?|common|messages?|validation|buttons?|tooltips?|placeholders?)(?:\.[a-z][a-z0-9_-]*)+\b/, zero = /\b0 \w+ (?:shown|found|loaded)\b/i,
    iso = /\b\d{4}-\d\d-\d\dT\d\d:\d\d/, name = /\b[A-Z]{2,}(?:_[A-Z]{2,})+\b/, pct = /(?<![\d.,])(\d{1,3}(?:,\d{3})+(?!\d)|\d+)([.,]\d+)?\s?%/g;
  const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n; (n = w.nextNode());) { const t = n.textContent.trim(), p = n.parentElement; if (!t || !p || /^(SCRIPT|STYLE|TEXTAREA|PRE|CODE|NOSCRIPT)$/.test(p.tagName) || !vis(p)) continue;
    if (bad.test(t)) add('text', t.slice(0, 80)); if (tpl.test(t) || key.test(t)) add('leaked template or key', t.slice(0, 80)); if (zero.test(t)) add('zero count (see the request behind it)', t.slice(0, 60));
    if (iso.test(t)) add('raw timestamp', t.slice(0, 60)); if (name.test(t)) add('internal name', t.slice(0, 60)); if ([...t.matchAll(pct)].some(m => +(m[1].replace(/,/g, '') + (m[2] || '').replace(',', '.')) > 100)) add('over 100%', t.slice(0, 60)); }
  for (const i of document.images) if (i.complete && !i.naturalWidth && vis(i)) add('broken image', (i.alt || i.src).slice(0, 80));
  if (document.documentElement.scrollWidth > innerWidth + 2) add('wider than the window', '');
  for (const b of document.querySelectorAll('[aria-busy=true]')) if (vis(b)) add('still busy', b.id || b.tagName);
  const ids = {}; for (const e of document.querySelectorAll('[id]')) if (!e.closest('svg')) ids[e.id] = (ids[e.id] || 0) + 1;
  for (const k in ids) if (ids[k] > 1) add('duplicate id', k + ' x' + ids[k]);
  for (const e of document.querySelectorAll('button, a[href], input:not([type=hidden]), select, textarea')) { if (!vis(e)) continue;
    if (!(e.getAttribute('aria-label') || e.getAttribute('aria-labelledby') || e.textContent.trim() || (e.labels && e.labels.length) || e.title || e.placeholder || (/^(submit|button|reset)$/.test(e.type) && e.value))) add('no accessible name', e.outerHTML.slice(0, 60));
    const r = e.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2;
    if (e.matches('button, [type=submit], input:not([type=hidden]), select, textarea') && x > 0 && y > 0 && x < innerWidth && y < innerHeight) { const t = document.elementFromPoint(x, y);
      if (t && t !== e && !e.contains(t) && !t.contains(e) && !(t.closest('label') && t.closest('label').control === e)) add('covered', (e.id || e.name || e.textContent.trim().slice(0, 30) || e.tagName) + ' by ' + (t.id || t.tagName)); } }
  const out = []; for (const kind of order) { const g = kinds[kind], more = g.n - g.items.length;
    for (const v of g.items) out.push(v ? kind + ': ' + v : kind);
    if (more > 0) out.push(kind + ': +' + more + ' more'); }
  return out.slice(0, 30); })()"""
# text that can barely be read on its background (contrast ratio under 1.5), and the page's background: where no
# ancestor paints one, the browser's canvas (dark for a `color-scheme: light dark` page in dark mode), read from an
# element added and taken away again in the same task
DARK_JS = r"""(() => { const num = c => /^rgba?\(/.test(c) ? c.match(/[\d.]+/g).slice(0, 3).map(v => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); }) : null,
    lum = c => { const x = num(c); return x ? 0.2126 * x[0] + 0.7152 * x[1] + 0.0722 * x[2] : NaN; };
  const canvas = (() => { const d = document.createElement('div'); d.style.cssText = 'display:none;background-color:Canvas';
    document.documentElement.appendChild(d); try { return getComputedStyle(d).backgroundColor; } finally { d.remove(); } })();
  const bgOf = el => { for (; el; el = el.parentElement) { const c = getComputedStyle(el).backgroundColor, a = c.match(/[\d.]+/g); if (a && (a.length < 4 || +a[3] > 0.5)) return c; } return canvas; };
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
# a grid that draws only the rows in view moves its row elements: the order the user sees is their place on screen; a
# row a filter hid (no box) is none the user sees
ROWS_JS = (
    "(css => [...document.querySelectorAll(css)].filter(r => r.getClientRects().length).map(r => [r.getBoundingClientRect().top, "
    "r.textContent.trim().slice(0, 60)]).sort((a, b) => a[0] - b[0]).map(x => x[1]).slice(0, 60))(__CSS__)"
)


# probe keyboard: the controls a person reaches with Tab (CANDIDATES_CSS: what a click could use, as the DOM says), and
# the dialogs that should hold the focus while open (MODAL_CSS)
CANDIDATES_CSS = (
    "a[href], area[href], button, input:not([type=hidden]), select, textarea, summary, [tabindex], "
    "[contenteditable]:not([contenteditable=false]), [onclick], [role=button], [role=link], [role=tab], "
    "[role=checkbox], [role=switch], [role=menuitem], [role=combobox], [role=radio], [role=slider], [role=textbox]"
)
MODAL_CSS = "dialog:modal, [aria-modal=true], [role=dialog]:not(dialog), [role=alertdialog]:not(dialog)"
MAX_TAB_STOPS = 40  # Tab presses a walk makes at most


MAP_LOOK = {
    "top": f"({{...JSON.parse({session.HARVESTER_JS}), frames: {VISIBLE_FRAMES_JS}}})",
    "expr": f"JSON.parse({session.HARVESTER_JS})",  # each frame's answer an object, as the top document's
}


def _page_run(kind, looks, **data):
    """(the object one PAGE_RC run-code returned, None) or (None, the error text)."""
    a = session.page_script(session.PAGE_RC, page_data(kind, looks, **data))
    return (a.obj, None) if a.obj is not None else (None, core.short(a.why(), 200))


def framed(got):
    """(the top document's answer, the shown frames read in order up to one that went away or failed, notes, the
    shown frames counted) of an `everywhere` answer, or None when it holds no top document's answer. A frame that went
    away is no failure; one that failed is named in notes."""
    top = got.get("top") if isinstance(got, dict) else None
    if not isinstance(top, dict):
        return None
    frames, notes = [], []
    for f in got.get("frames") if isinstance(got.get("frames"), list) else []:
        if not isinstance(f, dict) or f.get("gone"):
            break
        if f.get("error"):
            notes.append(f"frame {len(frames)} failed ({core.short(' '.join(str(f['error']).split()), 120)})")
            break
        frames.append(f)
    count = top.get("frames") if isinstance(top.get("frames"), int) else 0
    return top, frames, notes, count


def _unread(got):
    """Why an `everywhere` answer holds no top document's answer: the error it caught, or what came instead."""
    if isinstance(got, dict) and got.get("error"):
        return core.short(" ".join(str(got["error"]).split()), 200)
    return f"unexpected browser output ({core.short(json.dumps(got), 120)})"


def _found(got):
    """(([(where, value)], notes, shown frames), None) of an `everywhere` answer: "" is the top document, a frame is
    named by the prefix a locator takes in it (locators.frame_prefix), and only a frame that holds something is listed."""
    read = framed(got)
    if read is None:
        return None, _unread(got)
    top, frames, notes, count = read
    ident = lambda f: [x for x in f.get("ident") or [] if isinstance(x, str)][:2]
    found = [("", top.get("v"))] + [
        (locators.frame_prefix(k, *ident(f)), f["v"]) for k, f in enumerate(frames) if f.get("v")
    ]
    return (found, notes, count), None


def _everywhere(expr, kind="look", **data):
    """expr in the top document and in each shown iframe, at most session.MAX_FRAMES, in one call (PAGE_RC): as
    _found gives it, or (None, error text) when the top document can't be read."""
    got, err = _page_run(kind, [look(expr)], **data)
    return _found(got) if got is not None else (None, err)


def broken_result(got):
    """probe broken's result from an `everywhere` answer of BROKEN_JS (page-start reads it in its own call)."""
    found, err = _found(got)
    if found is None:
        return None, err
    found, notes, frames = found
    hits = [
        (f"in frame {where}: " if where else "") + str(h)
        for where, v in found
        for h in (v if isinstance(v, list) else [])
    ]
    return {"probe": "broken", "frames": frames, "hits": hits} | ({"notes": notes} if notes else {}), None


def _broken():
    got, err = _page_run("look", [look(BROKEN_JS)])
    return broken_result(got) if got is not None else (None, err)


def _narrow():
    """The broken-output probe at a phone's width, in one call; the window size is put back whatever happens."""
    got, err = _page_run("narrow", [look(BROKEN_JS)], size={"width": int(NARROW[0]), "height": int(NARROW[1])})
    res, err = broken_result(got) if got is not None else (None, err)
    if res is None:
        return None, err
    size = got.get("size") if isinstance(got.get("size"), list) and len(got["size"]) == 2 else [0, 0]
    back = [str(int(n) if isinstance(n, (int, float)) and n else d) for n, d in zip(size, (1280, 800), strict=True)]
    return res | {"probe": "narrow", "size": "x".join(NARROW), "restored": "x".join(back)}, None


def _dark():
    """The contrast read in light, then in dark mode, in one call; the emulation is cleared whatever happens."""
    got, err = _page_run("dark", [look(DARK_JS)])
    if got is None:
        return None, err
    (light, err), (dark, err2) = _found(got.get("light")), _found(got.get("dark"))
    if light is None or dark is None:
        return None, err or err2
    lt, dk = ({where or "top": v for where, v in read[0]} for read in (light, dark))
    res = {"probe": "dark", "light": lt.pop("top", None), "dark": dk.pop("top", None)}
    res["ignores_dark_mode"] = (res["light"] or {}).get("background") == (res["dark"] or {}).get("background")
    if lt or dk:
        res["frames"] = {"light": lt, "dark": dk}
    return res, None


KEYBOARD_LISTS = ("stops", "traps", "escaped_modal", "no_focus_ring", "unreachable", "reverse_mismatch")


def keyboard_result(got):
    """probe keyboard's result from the walk's answer (KEYBOARD_RC): each list's entries as text, one in a frame led by
    the prefix a locator takes in it; the reason a walk stopped early in notes."""
    if not isinstance(got, dict) or not all(isinstance(got.get(k), list) for k in KEYBOARD_LISTS):
        return None, _unread(got)

    def said(entry):
        if not isinstance(entry, list) or len(entry) != 2:
            return str(entry)
        text, frame = entry
        ident = frame if isinstance(frame, list) and len(frame) == 3 and isinstance(frame[0], int) else None
        return (f"in frame {locators.frame_prefix(*ident)}: " if ident else "") + str(text)

    res = {"probe": "keyboard", "in_modal": bool(got.get("in_modal")), "wrapped": bool(got.get("wrapped"))}
    if got.get("dialog"):
        res["dialog"] = str(got["dialog"])
    res |= {k: [said(e) for e in got[k]] for k in KEYBOARD_LISTS}
    return res | ({"notes": [f"the walk stopped: {got['error']}"]} if got.get("error") else {}), None


def _keyboard():
    """The keyboard walk, in one call: Tab and Shift+Tab only."""
    kb = {"stops": MAX_TAB_STOPS, "cand": CANDIDATES_CSS, "dlg": MODAL_CSS}
    got, err = _page_run("keyboard", [], kb=kb)
    return keyboard_result(got) if got is not None else (None, err)


def _found_in(expr, key, kind):
    """canary and rows: what the top document holds, and what each shown frame holds."""
    got, err = _everywhere(expr)
    if got is None:
        return None, err
    found, notes, _ = got
    res = {"probe": kind, key: next((v for where, v in found if v and not where), [])}
    framed_ = {where: v for where, v in found if where and v}
    if framed_:
        res["in_frames"] = framed_
    return res | ({"notes": notes} if notes else {}), None


def map_result(got, hosts):
    """probe map's result from an `everywhere` answer of MAP_LOOK: the page's same-host links and the triggers of its
    in-page states (session.HARVESTER_JS), with the states of the shown frames on allowedHosts (a frame's own links are
    no page users open)."""
    read = framed(got)
    if read is None:
        return None, _unread(got)
    top, frames, notes, _ = read
    pairs = lambda v: [x for x in (v if isinstance(v, list) else []) if isinstance(x, list) and len(x) == 2]
    states = pairs(top.get("states"))
    for f in frames:
        fh = f.get("v")
        if isinstance(fh, dict) and core.url_allowed(f"https://{f.get('host') or ''}/", hosts):
            states += pairs(fh.get("states"))
    kept = {}  # one per kind and trigger; one that deletes or signs out is never opened, nor a menu's item
    for st in states:
        if (
            all(isinstance(x, str) for x in st)
            and st[1].strip()
            and not core.SKIP_LINK_RE.search(st[1])
            and not st[0].startswith(core.MENU_ITEM)
        ):
            kept.setdefault((st[0], st[1]), st)
    res = {"probe": "map", "links": pairs(top.get("links")), "states": list(kept.values())}
    return res | ({"notes": notes} if notes else {}), None


def _map(hosts):
    got, err = _page_run("look", [MAP_LOOK])
    return map_result(got, hosts) if got is not None else (None, err)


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
    clicked or typed (keyboard presses Tab and Shift+Tab, which only move the focus); narrow and dark put the window
    size and the color scheme back."""
    _, hosts = session.qa_config("probe")
    if kind == "broken":
        res, err = _broken()
    elif kind == "keyboard":
        res, err = _keyboard()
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
