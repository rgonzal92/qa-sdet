"""`api-probe`: one read sent from inside the signed-in `qa` browser, with its header rules. `probe`:
the read-only checks of the page the explorer has open (broken output, its states and links, a narrow window, dark mode,
typed markup read back, rows in the order shown), in the top document and each shown iframe."""

import json
import os
import re
import subprocess
import sys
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
API_PAGE_CAP = 200_000  # characters the page hands back
_HEADER_NAME_RE = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")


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
        run = ops.run_of(core.qa_out_of(base))
        if run:
            try:
                with open(run[1] / ".data" / f"probes-{run[2]}.jsonl", "a", encoding="utf-8") as f:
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
    try:
        code = API_RC.replace("__DATA__", json.dumps(data))
        r = session.pw_run(["-s=qa", "--raw", "run-code", code], session.pw_env(), 30)
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, f"api-probe: browser tool failed ({e}); {hint}"
    if r.returncode != 0:
        detail = core.short((r.stderr or r.stdout or f"exited {r.returncode}").strip(), 200)
        return None, f"api-probe: browser tool failed ({detail}); {hint}"
    res = session.raw_json(r.stdout)
    if res is None:
        return None, f"api-probe: unexpected browser output ({core.short(r.stdout.strip(), 120)})"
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
# the iframes session.FRAME can enter (`iframe:visible`: a box, and not hidden): an app shell keeps hidden modules mounted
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


# probe keyboard: the controls a person reaches with Tab (CANDIDATES_CSS: what a click could use, as the DOM says), and
# the dialogs that should hold the focus while open (MODAL_CSS)
CANDIDATES_CSS = (
    "a[href], area[href], button, input:not([type=hidden]), select, textarea, summary, [tabindex], "
    "[contenteditable]:not([contenteditable=false]), [onclick], [role=button], [role=link], [role=tab], "
    "[role=checkbox], [role=switch], [role=menuitem], [role=combobox], [role=radio], [role=slider], [role=textbox]"
)
MODAL_CSS = "dialog:modal, [aria-modal=true], [role=dialog]:not(dialog), [role=alertdialog]:not(dialog)"
MAX_TAB_STOPS = 40  # Tab presses a walk makes at most
# The keyboard walk (PAGE_RC kind keyboard): real Tab presses (page.keyboard, as a person's keys), never Enter, Space or a
# click, so nothing is pressed or sent. Each document first notes every control's look before it has the focus, kept
# under a symbol on its window (no attribute is set); then each Tab reads what has the focus (inside the frame that
# holds it): its label, whether its look changed (a focus ring, a shadow, a colour; a transition is waited out), whether
# it left the open dialog. Focus that stays put, or comes back to a stop but the first, is a trap (Shift+Tab says
# whether it lets go); back at the first stop, the walk wrapped: the controls never reached are listed, and Shift+Tab
# must retrace up to 5 stops.
KEYBOARD_RC = r"""
  const keyboard = async () => { const kb = D.kb, top = page.mainFrame(), K = 'qa-sdet-keyboard';
    const base = ([K, cand, dlg]) => {
      const look = el => { const c = getComputedStyle(el);
        return [c.outlineStyle === 'none' ? '' : c.outlineStyle + ' ' + c.outlineWidth + ' ' + c.outlineColor, c.boxShadow,
          c.borderColor, c.backgroundColor, c.color, c.textDecorationLine].join('|'); };
      const vis = el => { const r = el.getBoundingClientRect(), c = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && c.visibility !== 'hidden' && c.display !== 'none'; };
      const label = el => { const by = id => (document.getElementById(id) || {}).textContent || '';
        const role = el.getAttribute('role'), field = /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName);
        const own = l => [...l.childNodes].filter(n => !(n.nodeType === 1 && n.matches('input, select, textarea, output, button')))
          .map(n => n.textContent).join(' ');  // a label's words, not those of the control inside it
        const name = (el.getAttribute('aria-label') || (el.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean).map(by).join(' ')
          || (el.labels && el.labels.length ? own(el.labels[0]) : '') || el.getAttribute('placeholder')
          || (field ? '' : el.textContent) || el.getAttribute('title') || el.getAttribute('name') || (el.id ? '#' + el.id : ''))
          .replace(/\s+/g, ' ').trim().slice(0, 40);
        return el.tagName.toLowerCase() + (role ? '[role=' + role + ']' : '') + (name ? ' "' + name + '"' : ''); };
      const M = window[Symbol.for(K)] = {map: new WeakMap(), els: [], seen: new Set(), look, vis, label};
      const note = el => { const now = el === document.activeElement;
        M.map.set(el, {i: M.els.push(el) - 1, look: now ? null : look(el), up: now || !el.parentElement ? null : look(el.parentElement)}); };
      for (const el of document.querySelectorAll(cand)) note(el);
      M.note = note;
      const ds = dlg ? [...document.querySelectorAll(dlg)].filter(vis) : [];
      M.modal = ds[ds.length - 1] || null;
      return M.modal ? label(M.modal) : null; };
    const active = async K => { const M = window[Symbol.for(K)], el = document.activeElement;
      if (!M) return {gone: true};
      if (!el || el === document.body || el === document.documentElement) return {body: true};
      const outside = Boolean(M.modal && !M.modal.contains(el));
      if (/^I?FRAME$/.test(el.tagName)) { M.seen.add(el);
        return {frame: [...document.querySelectorAll('iframe')].indexOf(el), outside, label: M.label(el),
          ident: [[...document.querySelectorAll('iframe')].filter(M.vis).indexOf(el), el.id, el.getAttribute('name') || '']}; }
      if (!M.map.has(el)) M.note(el);
      const e = M.map.get(el); M.seen.add(el);
      await Promise.race([Promise.all(el.getAnimations().map(a => a.finished.catch(() => {}))), new Promise(r => setTimeout(r, 300))]);
      const c = getComputedStyle(el), up = el.parentElement;
      const ring = e.look === null ? (c.outlineStyle !== 'none' && parseFloat(c.outlineWidth) > 0) || c.boxShadow !== 'none'
        : M.look(el) !== e.look || (e.up !== null && Boolean(up) && M.look(up) !== e.up);
      return {i: e.i, label: M.label(el), ring, outside}; };
    const unreached = K => { const M = window[Symbol.for(K)]; if (!M) return [];
      const seen = [...M.seen], group = '[role=menu], [role=menubar], [role=listbox], [role=tablist], [role=grid], [role=tree], [role=treegrid], [role=radiogroup], [role=toolbar]';
      return M.els.filter(el => el.isConnected && !M.seen.has(el) && M.vis(el) && (!M.modal || M.modal.contains(el))
        && !el.matches(':disabled, [aria-disabled=true], iframe, [tabindex^="-"]') && !el.closest('[inert], [aria-hidden=true]')
        && !seen.some(s => s.contains(el) || el.contains(s))
        && !(el.closest(group) && seen.some(s => el.closest(group).contains(s)))
        && !(el.type === 'radio' && seen.some(s => s.type === 'radio' && s.name === el.name && s.form === el.form)))
        .map(M.label).slice(0, 20); };
    const dialog = await top.evaluate(base, [K, kb.cand, kb.dlg]);
    const iframes = await page.$$('iframe'), docs = new Map(), idents = new Map();
    const frameOf = async i => { if (!docs.has(i)) { let f = null;
        try { f = await iframes[i].contentFrame(); if (f) await f.evaluate(base, [K, kb.cand, '']); } catch (e) { f = null; }
        docs.set(i, f); }
      return docs.get(i); };
    const read = async () => { let r; try { r = await top.evaluate(active, K); } catch (e) { return {error: said(e)}; }
      if (r.frame === undefined || r.frame < 0) return r.i === undefined ? r : {...r, key: 't' + r.i, frame: null};
      const f = await frameOf(r.frame), at = {frame: r.ident, outside: r.outside}; idents.set(r.frame, r.ident);
      let x = {body: true}; try { x = f ? await f.evaluate(active, K) : x; } catch (e) {}
      if (x.i === undefined) return {...at, key: 'f' + r.frame, label: r.label, ring: true};  // the frame's own document
      return {...x, ...at, key: r.frame + ':' + x.i}; };
    const out = {in_modal: Boolean(dialog), dialog, wrapped: false, stops: [], traps: [], escaped_modal: [], no_focus_ring: [],
      unreachable: [], reverse_mismatch: []};
    const keys = [], entry = r => [r.label, r.frame];
    let bodies = 0, last = null, trapped = false;
    for (let n = 0; n < kb.stops; n++) {
      await page.keyboard.press('Tab');
      const r = await read();
      if (r.error) { out.error = r.error; break; }
      if (r.body || r.gone) { if (++bodies > 2) break; last = null; continue; }
      bodies = 0;
      const j = keys.indexOf(r.key);
      if (r.key === last) { await page.keyboard.press('Shift+Tab'); const b = await read(); trapped = true;
        out.traps.push([r.label + ': Tab keeps the focus here' + (b.key === r.key ? ', Shift+Tab too' : ' (Shift+Tab lets go)'), r.frame]); break; }
      if (j === 0) { out.wrapped = true; break; }
      if (j > 0) { trapped = true;
        out.traps.push(['Tab cycles through ' + out.stops.slice(j).map(s => s[0]).join(' > ') + ' and never reaches the rest', r.frame]); break; }
      keys.push(r.key); last = r.key; out.stops.push(entry(r));
      if (!r.ring) out.no_focus_ring.push(entry(r));
      if (r.outside) out.escaped_modal.push(entry(r)); }
    if (!trapped && keys.length > 1) { let at = out.wrapped ? 0 : keys.length - 1;
      for (let n = 0; n < Math.min(5, keys.length - 1); n++) { const want = (at - 1 + keys.length) % keys.length;
        await page.keyboard.press('Shift+Tab'); let r = await read();
        for (let b = 0; b < 2 && (r.body || r.gone); b++) { await page.keyboard.press('Shift+Tab'); r = await read(); }
        if (r.key !== keys[want]) { out.reverse_mismatch.push(['Shift+Tab from ' + out.stops[at][0] + ' went to '
          + (r.label || 'the page') + ', not ' + out.stops[want][0], out.stops[at][1]]); break; }
        at = want; } }
    if (out.wrapped && !trapped) { out.unreachable = (await top.evaluate(unreached, K)).map(l => [l, null]);
      for (const [i, f] of docs) if (f && !dialog) {
        try { out.unreachable.push(...(await f.evaluate(unreached, K)).map(l => [l, idents.get(i)])); } catch (e) {} } }
    return out; };"""

# One run-code call (Node, with Playwright's page) reads a page script in the top document and in each shown iframe at
# once, with each iframe's [id, name] and host in the same pass: playwright-cli waits its settle (500 ms) after every
# call, so an eval per frame waited it again for each frame. A look is {top, expr}: the expression the top document
# answers ({v, frames} or the harvester's own) and the one each frame answers. The scripts and every value enter as one
# JSON literal (__DATA__), never as code; the scripts run in the page, as an eval's do. Kind narrow and dark set the
# window size or the color scheme and put it back in a `finally`; kind start is page-start's first look
# (session.start_code): the page state, then, on the target's own host, signed in, with no HTTP error, the build
# sources (a url or header read through the context's own request, which the page's request log doesn't list and the
# settle doesn't wait for; the page's fetch when that fails) and the looks.
PAGE_RC = """async page => { const D = __DATA__;
  const said = e => String((e && e.message) || e).slice(0, 300);
  const frame = async (h, i, expr) => { try { const f = await h.contentFrame(); if (!f) return {i, gone: true};
      const [v, ident] = await Promise.all([f.evaluate(expr), h.evaluate(el => [el.id, el.getAttribute('name') || ''])]);
      let host = ''; try { host = new URL(f.url()).host; } catch (e) {}
      return {i, v, ident, host}; } catch (e) { return {i, error: said(e)}; } };
  const everywhere = async look => { const top = await page.evaluate(look.top);
      const n = Math.min(Number(top && top.frames) || 0, D.max);
      const hs = (await page.locator('iframe:visible').elementHandles()).slice(0, n);
      return {top, frames: await Promise.all(hs.map((h, i) => frame(h, i, look.expr)))}; };
  const fetched = async b => { const u = new URL(b.type === 'url' ? b.value : page.url(), page.url()).href;
      let r = null; try { r = await page.context().request.get(u, {timeout: 10000}); } catch (e) {}
      if (r && r.ok()) return b.type === 'url' ? r.text()
        : r.headersArray().filter(h => h.name.toLowerCase() === b.value.toLowerCase()).map(h => h.value).join(', ');
      return page.evaluate(([u, url, h]) => fetch(u).then(r => url ? r.text() : (r.headers.get(h) || '')), [u, b.type === 'url', b.value]); };
__KEYBOARD__
  const build = async b => { try { const t = b.type === 'selector' ? await page.evaluate(async sel => {
        for (let i = 0; i < 20; i++) { const t = ((document.querySelector(sel) || {}).textContent || '').trim(); if (t) return t;
          await new Promise(r => setTimeout(r, 100)); } return ''; }, b.value) : await fetched(b);
      return {text: String(t ?? '')}; } catch (e) { return {error: said(e)}; } };
  if (D.kind === 'start') { const s = await page.evaluate(D.state);
    if (s.host !== D.host || s.hasPassword || s.status >= 400) return s;
    const builds = await Promise.all(D.builds.map(build));
    return {...s, builds, looks: await Promise.all(D.looks.map(l => everywhere(l).catch(e => ({error: said(e)}))))}; }
  if (D.kind === 'narrow') { const size = await page.evaluate('[innerWidth, innerHeight]');
    try { await page.setViewportSize(D.size); return {size, ...(await everywhere(D.looks[0]))}; }
    finally { await page.setViewportSize({width: size[0] || 1280, height: size[1] || 800}); } }
  if (D.kind === 'dark') { const light = await everywhere(D.looks[0]);
    try { await page.emulateMedia({colorScheme: 'dark'}); return {light, dark: await everywhere(D.looks[0])}; }
    finally { await page.emulateMedia({colorScheme: null}); } }
  if (D.kind === 'keyboard') return keyboard();
  return everywhere(D.looks[0]); }""".replace("__KEYBOARD__", KEYBOARD_RC)


def look(expr):
    """The look of a page script whose value is JSON: {v, frames} in the top document, the value in a frame."""
    return {"top": f"({{v: {expr}, frames: {VISIBLE_FRAMES_JS}}})", "expr": expr}


MAP_LOOK = {
    "top": f"({{...JSON.parse({session.HARVESTER_JS}), frames: {VISIBLE_FRAMES_JS}}})",
    "expr": session.HARVESTER_JS,
}


def page_code(kind, looks, **data):
    """The run-code script of a PAGE_RC kind: its data in one JSON literal (ASCII: every other character escaped)."""
    return PAGE_RC.replace("__DATA__", json.dumps({"kind": kind, "looks": looks, "max": session.MAX_FRAMES, **data}))


def _page_run(kind, looks, **data):
    """(the object one PAGE_RC run-code returned, None) or (None, the error text)."""
    ok, out = session.pw(["--raw", "run-code", page_code(kind, looks, **data)], session.EVAL_SECONDS)
    v = session.raw_json(out) if ok else None
    if v is not None:
        return v, None
    return None, (out if not ok else f"unexpected browser output ({core.short(' '.join(out.split()), 120)})")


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
    named by the prefix a locator takes in it (core.frame_prefix), and only a frame that holds something is listed."""
    read = framed(got)
    if read is None:
        return None, _unread(got)
    top, frames, notes, count = read
    ident = lambda f: [x for x in f.get("ident") or [] if isinstance(x, str)][:2]
    found = [("", top.get("v"))] + [
        (core.frame_prefix(k, *ident(f)), f["v"]) for k, f in enumerate(frames) if f.get("v")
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
    back = [str(int(n) if isinstance(n, (int, float)) and n else d) for n, d in zip(size, (1280, 800))]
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
        return (f"in frame {core.frame_prefix(*ident)}: " if ident else "") + str(text)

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
        fh = session.raw_json(f["v"]) if isinstance(f.get("v"), str) else None
        if fh is not None and core.url_allowed(f"https://{f.get('host') or ''}/", hosts):
            states += pairs(fh.get("states"))
    kept = {}  # one per kind and trigger; one that deletes or signs out is never opened
    for st in states:
        if all(isinstance(x, str) for x in st) and st[1].strip() and not core.SKIP_LINK_RE.search(st[1]):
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
