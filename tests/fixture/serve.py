"""The fixture app's server: the static pages of tests/fixture, plus what a static server can't answer (the shell's
routes, a GraphQL endpoint, a notes API, the agency pages' settings and export, slow answers). Standard library only: `python3 tests/fixture/serve.py [port]`."""

import itertools
import json
import sys
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parent
MAX_DELAY_MS = 5000

# operationName -> the body answered with HTTP 200 (a GraphQL server reports its failures inside a 200)
GRAPHQL = {
    "Notes": {"data": {"notes": [{"id": 1, "text": "Lane 2 closed"}]}},
    "Zones": {"errors": [{"message": "Not allowed to read zones"}], "data": None},
    "SaveNote": {"data": {"saveNote": {"note": None, "errors": [{"message": "Text is too long"}]}}},
    "BulkUpdate": {
        "data": {
            "bulkUpdate": {
                "updated": 2,
                "failed": 1,
                "results": [
                    {"id": "note-1", "ok": True},
                    {"id": "note-2", "ok": True},
                    {"id": "note-3", "ok": False, "reason": "Locked"},
                ],
            }
        }
    },
}


NOTES = {}  # id -> {id, name, priority}: in memory, gone with the server
# the agency pages (agency/*.html, source in tests/fixture-impact): each agency's pattern label, in memory
AGENCY_SETTINGS = {}  # agency -> {"patternLabel": ...}
LABEL_CHOICES = ("Pattern", "Plan", "Program")
SIGNALS = [
    {"id": "I-101", "name": "Main St & 1st Ave", "pattern": 3},
    {"id": "I-102", "name": "Oak Rd & 5th", "pattern": 7},
]
SCHEDULE = [{"start": "06:00", "end": "09:30", "pattern": 3}, {"start": "15:30", "end": "19:00", "pattern": 7}]
AUDIT = [{"when": "2026-11-30 08:12", "who": "admin", "what": "Signal I-101 renamed"}]
NOTE_IDS = itertools.count(1)
RESERVED = {"error": "The name reserved belongs to the system"}


# A sign-in the browser tests can lose and get back (no real secret): a session-only cookie (qa_sid: gone when the
# browser closes, as an SSO session cookie is), a persistent one (qa_keep), a session-storage token (qa_token, as MSAL
# keeps it), a silent sign-in round trip, a settings page with a change-password form, and an outage.
AUTH_PAGE = """<!doctype html><title>{title}</title><span id="build">1.0</span>{body}
<pre id="state"></pre><script>document.getElementById('state').textContent = JSON.stringify(
  {{sid: document.cookie.includes('qa_sid='), keep: document.cookie.includes('qa_keep='),
    token: sessionStorage.getItem('qa_token'), ua: navigator.userAgent}});</script>"""
AUTH = {
    "/auth/login": (None, "Sign in", '<form><input name="user" autocomplete="username"><input type="password" '
                    'name="pw"><button>Sign in</button></form>'),
    "/auth/home": (("qa_sid", "qa_keep"), "Home", '<input type="password" style="display:none" name="trap">'),
    "/auth/page2": (("qa_sid", "qa_keep"), "Page 2", "<p>second page</p>"),
    "/auth/session-only": (("qa_sid",), "Session only", "<p>needs the session cookie</p>"),
    "/auth/accessories": (("qa_sid", "qa_keep"), "Accessories", "<p>no sign-in in this word</p>"),
    "/auth/deep-slow": (("qa_sid",), "Deep slow", "<p>after a slow round trip</p>"),
    "/auth/unsaved": (("qa_sid", "qa_keep"), "Unsaved", '<input id="draft"><script>addEventListener("beforeunload", '
                      'e => { e.preventDefault(); e.returnValue = ""; });</script>'),
    "/auth/login-odd": (None, "Sign in", '<form><input name="user"><input type="password" name="pw" '
                        'autocomplete="new-password"><input type="password" name="confirm" style="display:none">'
                        "<button>Sign in</button></form>"),
    "/auth/settings-pw": (("qa_sid", "qa_keep"), "Settings", '<h1>Change password</h1><form><input type="password" '
                          'name="old"><input type="password" autocomplete="new-password" name="new"><input '
                          'type="password" name="confirm"><button>Save</button></form>'),
}  # fmt: skip


def _agency(url):
    return parse_qs(url.query).get("agency", ["north"])[0]


class Handler(SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def _json(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        url = urlsplit(self.path)
        delay = parse_qs(url.query).get("delay", ["0"])[0]
        if delay.isdigit():
            time.sleep(min(int(delay), MAX_DELAY_MS) / 1000)
        if url.path == "/api/notes":
            return self._json(200, list(NOTES.values()))
        if url.path.startswith("/api/") and self._agency_get(url):
            return None
        if url.path.startswith("/auth/"):
            return self._auth(url)
        if url.path.startswith("/console/"):  # every shell route is the shell page: it shows the module the path names
            self.path = "/shell.html"
        return super().do_GET()

    def _agency_get(self, url):
        """Answers the agency pages' reads; False for another path."""
        agency = _agency(url)
        label = AGENCY_SETTINGS.get(agency, {}).get("patternLabel", "Pattern")
        if url.path == "/api/agency-settings":
            self._json(200, {"agency": agency, "patternLabel": label})
            return True
        if url.path == "/api/exports/timing.csv":
            rows = [f"{s['id']},{x['start']},{x['end']},{x['pattern']}" for s in SIGNALS for x in SCHEDULE]
            data = "\n".join([f"Intersection,Start,End,{label} #", *rows]).encode()
            self.send_response(200)
            for k, v in (("Content-Type", "text/csv"), ("Content-Length", str(len(data)))):
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)
            return True
        lists = {"/api/signals": SIGNALS, "/api/schedule": SCHEDULE, "/api/audit": AUDIT}
        if url.path not in lists:
            return False
        self._json(200, lists[url.path])
        return True

    def _page(self, status, html, headers=()):
        data = html.encode()
        self.send_response(status)
        for k, v in (("Content-Type", "text/html"), ("Content-Length", str(len(data))), *headers):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _auth(self, url):
        """The sign-in simulation (AUTH): a page that needs a cookie sends a browser without one to /auth/login, or
        /auth/deep to a silent sign-in that sets the session cookie and comes back home."""
        cookies = {c.split("=", 1)[0].strip() for c in (self.headers.get("Cookie") or "").split(";") if "=" in c}
        if url.path == "/auth/do-login":  # the user's sign-in: cookies, the token, then home
            sets = (("Set-Cookie", "qa_sid=s1; Path=/"), ("Set-Cookie", "qa_keep=1; Path=/; Max-Age=3600"))
            body = "<script>sessionStorage.setItem('qa_token', 'tok-1'); location.replace('/auth/home')</script>"
            return self._page(200, body, sets)
        if url.path == "/auth/silent-sso":
            body = (
                "<span>signing in…</span><script>setTimeout(() => { document.cookie = 'qa_sid=refreshed; path=/'; "
                "location.replace(new URLSearchParams(location.search).get('next') || '/auth/home'); }, 600)</script>"
            )
            return self._page(200, body)
        port = self.server.server_address[1]
        if url.path == "/auth/deep-slow" and "qa_sid" not in cookies:  # a round trip off the app's host (localhost)
            return self._page(302, "", (("Location", f"http://localhost:{port}/auth/interstitial"),))
        if url.path == "/auth/interstitial":  # an IdP page with no sign-in form, well past a sign-in page's 2.5 s
            back = f"http://127.0.0.1:{port}/auth/silent-sso?next=/auth/deep-slow"
            return self._page(
                200, f"<p>one moment</p><script>setTimeout(() => location.replace('{back}'), 6000)</script>"
            )
        if url.path == "/auth/outage":
            return self._page(503, "<h1>Service Unavailable</h1><span id='build'>1.0</span>")
        if url.path == "/auth/deep":
            if "qa_sid" not in cookies:
                return self._page(302, "", (("Location", "/auth/silent-sso?next=/auth/home"),))
            return self._page(200, AUTH_PAGE.format(title="Deep", body="<p>deep route</p>"))
        need, title, body = AUTH.get(url.path, (None, "Not found", ""))
        if need and not cookies & set(need):
            return self._page(302, "", (("Location", "/auth/login"),))
        return self._page(200 if url.path in AUTH else 404, AUTH_PAGE.format(title=title, body=body))

    def _body(self):
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        except ValueError:
            body = {}
        return body if isinstance(body, dict) else {}

    def _note(self):
        """The note a /api/notes/<id> path names, or None."""
        head, _, tail = urlsplit(self.path).path.rpartition("/")
        return NOTES.get(int(tail)) if head == "/api/notes" and tail.isdigit() else None

    def do_POST(self):
        body, path = self._body(), urlsplit(self.path).path
        if path == "/graphql":
            unknown = {"errors": [{"message": "unknown operation"}], "data": None}
            return self._json(200, GRAPHQL.get(body.get("operationName"), unknown))
        if path != "/api/notes":
            return self._json(404, {"error": "not found"})
        name = str(body.get("name") or "").strip()
        if not name or name.lower() == "reserved":
            return self._json(422, RESERVED if name else {"error": "A note needs a name"})
        note = {"id": next(NOTE_IDS), "name": name, "priority": body.get("priority") or "normal"}
        NOTES[note["id"]] = note
        if len(name) > 60:  # planted: the note is stored, then the answer fails (a long name is a tester's first try)
            return self._json(502, {"error": "Bad gateway"})
        return self._json(201, note)

    def do_PUT(self):
        url = urlsplit(self.path)
        if url.path == "/api/agency-settings":
            return self._save_agency(url)
        note, body = self._note(), self._body()
        if note is None:
            return self._json(404, {"error": "not found"})
        name = str(body.get("name") or "").strip()
        if not name or name.lower() == "reserved":
            return self._json(422, RESERVED if name else {"error": "A note needs a name"})
        note["name"] = name  # planted: the priority is answered as sent and never stored
        return self._json(200, {**note, "priority": body.get("priority") or note["priority"]})

    def _save_agency(self, url):
        """Only an admin (X-Role) changes an agency's label, and only to one of LABEL_CHOICES."""
        if self.headers.get("X-Role") != "admin":
            return self._json(403, {"error": "Only an agency admin can change settings"})
        label = self._body().get("patternLabel")
        if label not in LABEL_CHOICES:
            return self._json(422, {"error": f"patternLabel must be one of {', '.join(LABEL_CHOICES)}"})
        agency = _agency(url)
        AGENCY_SETTINGS[agency] = {"patternLabel": label}
        return self._json(200, {"agency": agency, "patternLabel": label})

    def do_DELETE(self):
        note = self._note()
        if note is None:
            return self._json(404, {"error": "not found"})
        del NOTES[note["id"]]
        self.send_response(204)
        self.end_headers()
        return None


def server(port=0):
    """The fixture server on 127.0.0.1 (port 0: a free one, read it from `.server_address`); the caller runs it."""
    return ThreadingHTTPServer(("127.0.0.1", port), partial(Handler, directory=str(ROOT)))


if __name__ == "__main__":
    httpd = server(int(sys.argv[1]) if len(sys.argv) > 1 else 8765)
    print(f"fixture app on http://127.0.0.1:{httpd.server_address[1]}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
