"""`api-probe`: one request sent from inside the signed-in `qa` browser, with its write, header and body rules."""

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
