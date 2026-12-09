"""`qa-mem api-probe` (qa_sdet.probe): one request from the signed-in page, its write, header and body rules."""

import json
import os
import subprocess
import time
import unittest
from unittest import mock

from support import SESSION_CFG, Base, FakeBrowser, cli, done

from qa_sdet import probe, run_folder, session


class CredentialRules(unittest.TestCase):
    """probe's two rules over a call's method, path and GraphQL operation name, which every signals site and api-probe
    ask: a credential call's body is never read; a sign-in call changes no data."""

    # (method, path, operation, credential call, sign-in call)
    TABLE = (
        # a sign-in path, whatever its case, extension, `;` parameter or spelling: both
        ("POST", "/api/login", "", True, True),
        ("POST", "/api/auth/logout", "", True, True),
        ("POST", "/api/Sign-In.json", "", True, True),
        ("POST", "/api/signout", "", True, True),
        ("GET", "/api/login;jsessionid=1", "", True, True),
        ("POST", "/oauth/token", "", True, True),
        ("POST", "/api/auth/refresh-token", "", True, True),
        ("POST", "/api/authenticate", "", True, True),
        ("POST", "/api/auth", "", True, True),
        ("POST", "/api/auth/callback", "", True, True),
        ("POST", "/oauth2/callback", "", True, True),
        ("POST", "/api/sessions", "", True, True),  # a POST to the collection signs in
        ("POST", "/api/session", "", True, True),
        # an auth word elsewhere in the path: credentials, and a write there is a data change
        ("GET", "/api/sessions", "", True, False),
        ("DELETE", "/api/session", "", True, False),
        ("DELETE", "/api/sessions/7", "", True, False),
        ("POST", "/api/auth/users", "", True, False),
        ("PATCH", "/api/auth/roles/2", "", True, False),
        ("POST", "/api/auth/password/reset", "", True, False),
        ("PUT", "/api/passwords/3", "", True, False),
        ("POST", "/api/api-keys", "", True, False),
        ("GET", "/api/apikey", "", True, False),
        ("GET", "/api/apikeys", "", True, False),
        ("GET", "/api/api_key", "", True, False),
        ("GET", "/api/ApiKeys.json", "", True, False),
        # the user's own profile: credentials, and a write to it still changes data
        ("GET", "/api/me", "", True, False),
        ("GET", "/api/me.json", "", True, False),
        ("GET", "/api/Profile.JSON", "", True, False),
        ("GET", "/api/user-info.json", "", True, False),
        ("GET", "/api/%6De", "", True, False),
        ("GET", "/api/me;v=1", "", True, False),
        ("PUT", "/api/users/me", "", True, False),
        ("PATCH", "/api/me/preferences", "", True, False),
        # a double slash: the first segment is still a segment, never a host (`https://h//session/abc`'s path)
        ("GET", "//session/abc", "", True, False),
        ("GET", "//token", "", True, True),
        ("POST", "//oauth/callback", "", True, True),
        ("GET", "//me", "", True, False),
        ("GET", "//zones/7", "", False, False),
        # neither: a word that only starts like one, or a callback under no auth word
        ("GET", "/api/meta.json", "", False, False),
        ("GET", "/api/members.json", "", False, False),
        ("GET", "/api/profiles", "", False, False),
        ("GET", "/api/incidents.json", "", False, False),
        ("GET", "/api/account", "", False, False),
        ("GET", "/api/accounts/7", "", False, False),
        ("GET", "/api/keys", "", False, False),
        ("GET", "/api/authors", "", False, False),
        ("POST", "/api/zones", "", False, False),
        ("GET", "/callback", "", False, False),
        # a sign-in operation, its words camel case split and joined as a path segment's are: both
        ("POST", "/graphql", "SignIn", True, True),
        ("POST", "/graphql", "signIn", True, True),
        ("POST", "/graphql", "LogIn", True, True),
        ("POST", "/graphql", "SignOut", True, True),
        ("POST", "/graphql", "LogOut", True, True),
        ("POST", "/graphql", "SignInWithGoogle", True, True),
        ("POST", "/graphql", "RefreshToken", True, True),
        ("POST", "/graphql", "Authenticate", True, True),
        ("POST", "/graphql", "CreateSession", True, True),  # a POST to /sessions signs in
        ("POST", "/graphql", "StartSession", True, True),
        # an operation is a sign-in by the sign-in words, as a path's last segment is: any other auth word is
        # credentials, and its mutation a data change (`PUT /api/passwords/3`, `DELETE /api/sessions/7`)
        ("POST", "/graphql", "ChangePassword", True, False),
        ("POST", "/graphql", "ResetPassword", True, False),
        ("POST", "/graphql", "DeleteSession", True, False),
        ("POST", "/graphql", "CreateApiKey", True, False),
        ("POST", "/graphql", "ApiKeys", True, False),
        ("POST", "/graphql", "api_keys", True, False),
        # a mutation that starts with a write verb changes data, whatever sign-in word follows (`PUT /api/sso/config`)
        ("POST", "/graphql", "UpdateSsoConfig", True, False),
        ("POST", "/graphql", "UpdateAuthSettings", True, False),
        ("POST", "/graphql", "CreateOauthClient", True, False),
        ("POST", "/graphql", "CreateApiToken", True, False),
        ("POST", "/graphql", "DeleteAccessToken", True, False),
        ("POST", "/graphql", "RevokeToken", True, False),
        ("POST", "/graphql", "SetLoginPolicy", True, False),
        ("POST", "/graphql", "EnableSso", True, False),
        ("POST", "/graphql", "update_saml_provider", True, False),
        # #111: PUT/PATCH/DELETE on auth/sso/tokens paths and POST /api/tokens are data changes, never sign-ins
        ("PUT", "/api/settings/sso", "", True, False),
        ("DELETE", "/api/users/7/tokens", "", True, False),
        ("POST", "/api/tokens", "", True, False),
        ("PATCH", "/api/settings/auth", "", True, False),
        # #111: GraphQL mutations with arbitrary management verbs are data changes (positive sign-in matching)
        ("POST", "/graphql", "ToggleSso", True, False),
        ("POST", "/graphql", "PatchAuthSettings", True, False),
        ("POST", "/graphql", "ImportSamlConfig", True, False),
        ("POST", "/graphql", "LinkOauthAccount", True, False),
        ("POST", "/graphql", "UnlinkOauthAccount", True, False),
        ("POST", "/graphql", "ModifyAuthPolicy", True, False),
        ("POST", "/graphql", "ClearTokens", True, False),
        ("POST", "/graphql", "WipeTokens", True, False),
        ("POST", "/graphql", "ReplaceJwtKeys", True, False),
        ("POST", "/graphql", "MergeAuthUsers", True, False),
        ("POST", "/graphql", "SyncSsoUsers", True, False),
        ("POST", "/graphql", "UploadSamlCert", True, False),
        ("POST", "/graphql", "BulkDeleteSso", True, False),
        ("POST", "/graphql", "DropAuthLogs", True, False),
        # a verb that only reads or proves a sign-in, or none: a sign-in
        ("POST", "/graphql", "VerifyToken", True, True),
        ("POST", "/graphql", "ExchangeToken", True, True),
        ("POST", "/graphql", "LoginWithSso", True, True),
        ("POST", "/graphql", "AuthenticateUser", True, True),
        ("POST", "/graphql", "TokenCreate", True, True),
        # a profile operation: credentials, and a profile write still changes data
        ("POST", "/graphql", "GetCurrentUser", True, False),
        ("POST", "/graphql", "Me", True, False),
        ("POST", "/graphql", "WhoAmI", True, False),
        ("POST", "/graphql", "getProfile", True, False),
        ("POST", "/graphql", "UserInfo", True, False),
        ("POST", "/graphql", "current_user", True, False),
        ("POST", "/graphql", "UpdateProfile", True, False),
        ("GET", "/graphql", "CurrentUser", True, False),  # a GET's operation, read from its URL
        # neither
        ("POST", "/graphql", "Design", False, False),
        ("POST", "/graphql", "AssignItem", False, False),
        ("POST", "/graphql", "SignatureInfo", False, False),
        ("POST", "/graphql", "LogInfo", False, False),
        ("POST", "/graphql", "Insign", False, False),
        ("POST", "/graphql", "UpdateMeta", False, False),
        ("POST", "/graphql", "Memo", False, False),
        ("POST", "/graphql", "SaveNote", False, False),
        ("POST", "/graphql", "Profiles", False, False),
        ("POST", "/graphql", "GetAccount", False, False),
        ("POST", "/graphql", "", False, False),
        # either one says so: the path, or the operation
        ("POST", "/api/login", "SaveNote", True, True),
        ("PUT", "/api/users/me", "SaveNote", True, False),
        ("POST", "/api/zones", "SignIn", True, True),
        ("POST", "/api/zones", "Me", True, False),
    )

    def test_each_call_is_a_credential_call_and_a_sign_in_call_as_the_table_says(self):
        for method, path, op, credential, sign_in in self.TABLE:
            with self.subTest(method=method, path=path, op=op):
                self.assertEqual(probe.credential_call(path, op), credential)
                self.assertEqual(probe.sign_in_call(method, path, op), sign_in)
                self.assertTrue(credential or not sign_in)  # a sign-in call is always a credential call

    def test_a_path_alone_is_asked_with_no_operation(self):
        """The operation is optional: a site with no GraphQL name asks by the path alone."""
        self.assertTrue(probe.credential_call("/api/me"))
        self.assertFalse(probe.credential_call("/api/zones"))
        self.assertTrue(probe.sign_in_call("POST", "/api/login"))
        self.assertFalse(probe.sign_in_call("POST", "/api/zones"))

    def test_profile_segment_names_the_profile_word_of_a_url(self):
        """api-probe's refusal names the word: case, extension, `-` and `_` ignored, the query left out."""
        for url, word in (
            ("https://qa.example.com/api/users/me", "me"),
            ("https://qa.example.com/api/Profile.JSON", "profile"),
            ("https://qa.example.com/api/user-info?id=7", "userinfo"),
            ("https://qa.example.com/api/whoami", "whoami"),
            ("https://qa.example.com/api/current_user/settings", "currentuser"),
            ("/api/me;v=1", "me"),
            ("https://qa.example.com/api/profiles", None),
            ("https://qa.example.com/api/members", None),
            ("https://qa.example.com/api/zones?me=1", None),
        ):
            with self.subTest(url=url):
                self.assertEqual(probe.profile_segment(url), word)
        # #113: encoded slash (%2F) is decoded before splitting into path segments
        self.assertEqual(probe.segments("/api/users%2Fme"), ["api", "users", "me"])
        self.assertEqual(probe.auth_segment("https://qa.example.com/api/auth%2Ftoken"), "auth")
        self.assertEqual(probe.profile_segment("https://qa.example.com/api/users%2Fme"), "me")


class ApiProbe(Base):
    """`qa-mem api-probe <METHOD> <url>`: one fetch in the signed-in browser, scrubbed and capped."""

    CFG = SESSION_CFG
    URL = "https://qa.example.com/api/zones"

    def setUp(self):
        super().setUp()
        self.config(**self.CFG)
        self.env = mock.patch.dict(os.environ, CLAUDE_PROJECT_DIR=str(self.proj))
        self.env.start()

    def tearDown(self):
        self.env.stop()
        super().tearDown()

    def marker(self, **fields):
        self.home.mkdir(parents=True, exist_ok=True)  # the run marker sits in the project's home
        m = {"expires": int(time.time()) + 3600, "faults": False, **fields}
        (self.home / ".active").write_text(json.dumps(m))

    def page(self, status=200, body="", headers=None, url=None, contains=None, **extra):
        """What the in-page script prints (--raw eval shows a string as a JSON string)."""
        r = {
            "status": status,
            "ok": 200 <= status < 300,
            "headers": headers or {},
            "body": body,
            "url": url or self.URL,
            **extra,
        }
        if contains is not None:
            r["contains"] = contains
        return done(0, out=json.dumps(json.dumps(r)) + "\n")

    def probe(self, *args, seq=()):
        with FakeBrowser(list(seq)) as mrun:
            code, out, err = cli("api-probe", *args)
        return code, (json.loads(out) if out.strip() else None), err, mrun

    def test_a_probe_in_a_run_is_noted_for_the_reports_signals(self):
        """The browser logs a probe's request as it logs the page's: the run folder says which were the probe's."""
        failed = done(0, out=json.dumps(json.dumps({"error": "TypeError: Failed to fetch"})) + "\n")
        self.assertEqual(self.probe("GET", self.URL, seq=[failed])[0], 1)  # no run: nothing to note, no crash
        run = self.home / "runs/2026-11-25-explore-form"  # an explore run, in the home
        run_folder.data(run).mkdir(parents=True)
        self.marker(run_dir=str(run), slug="form")
        self.assertEqual(self.probe("GET", self.URL, seq=[failed])[0], 1)
        self.assertEqual(self.probe("GET", self.URL, seq=[self.page(404)])[0], 0)
        noted = [json.loads(x) for x in run_folder.browser_file(run, "form", "probes").read_text().splitlines()]
        self.assertEqual(
            noted,
            [
                {"method": "GET", "url": self.URL, "status": "FAILED"},
                {"method": "GET", "url": self.URL, "status": 404},
            ],
        )

    def test_113_api_probe_refuses_encoded_slash_and_graphql_url_credential_or_mutation(self):
        """#113: api-probe refuses %2F-encoded auth/profile paths and URL-encoded GraphQL credential ops / mutations."""
        for bad_url in (
            "https://qa.example.com/api/auth%2Ftoken",
            "https://qa.example.com/api/users%2Fme",
            "https://qa.example.com/graphql?query=%7Bme%7Btoken%7D%7D&operationName=Me",
            "https://qa.example.com/graphql?query=mutation%7BdeleteZone(id%3A1)%7Bid%7D%7D",
        ):
            with self.subTest(url=bad_url):
                code, out, err, mrun = self.probe("GET", bad_url)
                self.assertEqual(code, 2, out or err)
                self.assertEqual(mrun.calls, [])

    def test_get_prints_status_safe_headers_and_a_scrubbed_body(self):
        body = json.dumps({"name": "qa-sdet-zone-1", "apiToken": "abc123", "speed": 130})
        page = self.page(
            200,
            body,
            {
                "content-type": "application/json",
                "etag": '"7"',
                "set-cookie": "sid=SECRET",
                "x-ratelimit-remaining": "9",
                "x-internal": "nope",
                "location": "/api/zones?access_token=zzz",
            },
        )
        code, out, _, mrun = self.probe("GET", self.URL, seq=[page])
        self.assertEqual(code, 0)
        self.assertEqual((out["status"], out["ok"]), (200, True))
        self.assertEqual(
            out["headers"],
            {
                "content-type": "application/json",
                "etag": '"7"',
                "x-ratelimit-remaining": "9",
                "location": "/api/zones?access_token=[REDACTED]",
            },
        )  # no set-cookie, no unknown name
        self.assertEqual(json.loads(out["body"]), {"name": "qa-sdet-zone-1", "apiToken": "[REDACTED]", "speed": 130})
        cmd = mrun.calls[-1]
        self.assertEqual(cmd[:4], ["playwright-cli", "-s=qa", "--raw", "run-code"])
        for needle in ('"credentials": "include"', json.dumps(self.URL), '"method": "GET"'):
            self.assertIn(needle, cmd[4])
        for secret in ("cookie", "localStorage", "sessionStorage"):
            self.assertNotIn(secret, cmd[4].replace("set-cookie", ""))

    def test_every_value_reaches_the_page_as_a_json_string(self):
        evil = "\");alert(1);//\u2028'`${x}"
        url = "https://qa.example.com/api/zones?q=%22);alert(1);//"
        code, _, _, mrun = self.probe("GET", url, "--header", "X-Note: " + evil, seq=[self.page()])
        js = mrun.calls[-1][4]
        self.assertEqual(code, 0)
        for v in (url, evil, "X-Note"):
            self.assertIn(json.dumps(v)[1:-1], js)  # as the JSON-escaped text of a string literal
        self.assertNotIn(evil, js)  # never as raw text
        data = json.loads(js.split("= ", 1)[1].split(";\n", 1)[0])
        self.assertEqual(js.replace(json.dumps(data), "__DATA__"), probe.API_RC)  # the code itself is fixed

    def test_a_non_json_body_is_scrubbed_and_capped(self):
        html = "<p>Authorization: Bearer abc.def.ghi</p>\n" + "x" * 6000
        code, out, _, _ = self.probe("GET", self.URL, seq=[self.page(500, html, {"content-type": "text/html"})])
        self.assertEqual((code, out["status"], out["ok"]), (0, 500, False))
        self.assertNotIn("abc.def.ghi", out["body"])
        self.assertLessEqual(len(out["body"]), probe.API_BODY_CAP)
        self.assertTrue(out["body_truncated"])
        self.assertEqual(out["headers"], {"content-type": "text/html"})

    def test_a_deeply_nested_json_body_is_printed_as_text(self):  # redact_json recursed past the limit: a traceback
        deep = "[" * 5000 + '{"a":1}' + "]" * 5000
        code, out, _, _ = self.probe("GET", self.URL, seq=[self.page(200, deep)])
        self.assertEqual((code, out["status"], out["body_truncated"]), (0, 200, True))

    def test_a_redirect_off_the_allowed_hosts_shows_no_body(self):
        code, out, _, _ = self.probe(
            "GET", self.URL, seq=[self.page(200, "<form>sign in</form>", url="https://login.example.org/x?a=1")]
        )
        self.assertEqual(code, 0)
        self.assertNotIn("body", out)
        self.assertEqual(out["redirected_to"], "login.example.org")

    def test_refusals_run_no_browser_command(self):
        cases = [
            ("a host that isn't allowed", ("GET", "https://evil.example.org/api/zones")),
            ("not http(s)", ("GET", "file:///etc/passwd")),
            ("a relative url", ("GET", "/api/zones")),
            ("a method it doesn't send", ("TRACE", self.URL)),
            ("a body (an option it no longer takes)", ("GET", self.URL, "--json", "{}")),
        ]
        for method in probe.API_WRITES:  # reads only: a change goes through the app's UI
            cases.append((f"the write method {method}", (method, self.URL + "/9")))
        for path in (
            "login",
            "logout",
            "signin",
            "sign-out",
            "oauth/token",
            "api/v1/session",
            "Auth",
            "sso",
            "saml",
            "password",
            "connect/token",
            "api/auth/me",
            "api/login.json",
            "api/refresh-token",
            "api/access_token",
            "api/jwt",
            "api/login;jsessionid=1",
            "api/authenticate",
            "api/apikey",
            "api/api-keys",
            "api/api_key/3",
            "api/ApiKeys.json",
        ):
            cases.append((f"the auth-like path {path}", ("GET", f"https://qa.example.com/{path}")))
        for path in ("api/me", "api/users/me", "api/Profile.JSON", "api/user-info", "api/whoami", "api/current_user"):
            cases.append((f"the profile path {path}", ("GET", f"https://qa.example.com/{path}")))
        for name in ("Authorization", "cookie", "PROXY-AUTHORIZATION"):
            cases.append((f"a {name} header", ("GET", self.URL, "--header", f"{name}: x")))
        for name in ("X-HTTP-Method-Override", "x-method-override", "X-HTTP-Method"):  # a GET that runs as a DELETE
            cases.append((f"a {name} header", ("GET", self.URL + "/9", "--header", f"{name}: DELETE")))
        cases.append(("a _method parameter", ("GET", self.URL + "/9?_method=DELETE")))
        cases.append(("a header without a name", ("GET", self.URL, "--header", "no colon")))
        cases.append(("a header with a line break", ("GET", self.URL, "--header", "X-A: b\nC: d")))
        self.marker(api_writes=True)  # an older version's marker that allowed writes: none is sent either
        for why, args in cases:
            code, _, err, mrun = self.probe(*args)
            self.assertEqual(code, 2, why)
            self.assertEqual(mrun.calls, [])
        for ok in (
            "https://qa.example.com/api/authors",
            "https://qa.example.com/api/zones/sessions-report",
            "https://qa.example.com/api/account",
            "https://qa.example.com/api/members",
            "https://qa.example.com/api/profiles",
        ):
            self.assertEqual(self.probe("GET", ok, seq=[self.page()])[0], 0, ok)

    def raw(self, **fields):
        return done(0, out=json.dumps(json.dumps(fields)) + "\n")

    def test_a_request_to_a_modules_host_is_sent_from_the_frame_that_host_serves(self):
        """Found live: an app shell loads a module from another host. A probe of that host's API sent from the shell's
        page got a network error (the browser's cross-origin rule) where the module's own call got 200. One call finds
        the shown frame of that host and sends it from there (tests/test_browser.py ApiProbe runs it)."""
        self.config(**{**self.CFG, "allowedHosts": ["qa.example.com", "mod.example.com"]})
        url = "https://mod.example.com/api/signs"
        code, out, err, mrun = self.probe("GET", url, seq=[self.page(body='{"n": 1}', url=url)])
        self.assertEqual((code, out["status"], out["body"]), (0, 200, '{"n":1}'), err)
        self.assertEqual(len(mrun.calls), 1)
        js = mrun.calls[-1][4]
        self.assertEqual(json.loads(js.split("= ", 1)[1].split(";\n", 1)[0])[4], session.MAX_FRAMES)
        for part in ("iframe:visible", "f.evaluate(send", "page.evaluate(send"):
            self.assertIn(part, js)

    def test_a_request_the_browser_refused_to_another_host_says_so(self):
        """Found live: `TypeError: Failed to fetch` on a module's host read like an outage of the app."""
        self.config(**{**self.CFG, "allowedHosts": ["qa.example.com", "mod.example.com"]})
        refused = self.raw(error="TypeError: Failed to fetch", cross=True, **{"from": "qa.example.com"})
        code, out, err, _ = self.probe("GET", "https://mod.example.com/api/signs", seq=[refused])
        self.assertEqual((code, out), (1, None))
        self.assertIn("Failed to fetch", err)
        self.assertIn("sent from qa.example.com to another host", err)
        self.assertIn("says nothing about the app", err)
        same = self.raw(error="TypeError: Failed to fetch", cross=False, **{"from": "qa.example.com"})
        self.assertNotIn("another host", self.probe("GET", self.URL, seq=[same])[2])

    def test_browser_trouble_is_exit_1_without_a_stack_trace(self):
        for seq in (
            [done(1, err="Error: the browser 'qa' is not open")],
            [done(0, out="garbage")],
            [subprocess.TimeoutExpired("playwright-cli", 30)],
            [OSError("no playwright-cli")],
        ):
            code, out, err, _ = self.probe("GET", self.URL, seq=seq)
            self.assertEqual((code, out), (1, None))
            self.assertIn("api-probe", err)
            self.assertNotIn("Traceback", err)
        # playwright-cli's own error, printed as its answer with exit 0, is the browser tool failing (session.pw_raw)
        code, _, err, _ = self.probe("GET", self.URL, seq=[done(0, out="### Error\nBrowser 'qa' is not open")])
        self.assertEqual(code, 1)
        self.assertIn("api-probe: browser tool failed (### Error", err)
        code, out, err, _ = self.probe(
            "GET", self.URL, seq=[done(0, out=json.dumps(json.dumps({"error": "TypeError: Failed to fetch"})))]
        )
        self.assertEqual((code, out), (1, None))
        self.assertIn("Failed to fetch", err)


def raw(value):
    """What `playwright-cli --raw eval` prints for a script that returns JSON.stringify(value)."""
    return done(0, out=json.dumps(json.dumps(value)) + "\n")


def rc(value):
    """What `playwright-cli --raw run-code` prints for a script that returns value."""
    return done(0, out=json.dumps(value) + "\n")


def everywhere(top, *frames):
    """session.PAGE_RC's answer for one look: the top document's, then each shown frame's, in order."""
    return {"top": top, "frames": [{"i": i, **f} for i, f in enumerate(frames)]}


def rc_data(code):
    return json.loads(code.split("const D = ", 1)[1].split(";\n", 1)[0])


class PageProbe(Base):
    """`qa-mem probe <kind>`: the tips file's read-only page checks, run by the tool in the top document and in each
    shown iframe in one run-code call (one settle wait, not one a frame), so the explorer retypes no script and misses
    no frame."""

    CFG = SESSION_CFG

    def setUp(self):
        super().setUp()
        self.config(**self.CFG)

    def probe(self, *args, seq=()):
        with FakeBrowser(list(seq)) as mrun:
            code, out, err = cli("probe", *args)
        return code, (json.loads(out) if out.strip() else None), err, mrun.calls

    def test_broken_reads_the_top_document_and_each_shown_frame_in_one_call(self):
        answer = everywhere(
            {"v": ["text: NaN km/h"], "frames": 2},
            {"v": ["raw timestamp: 2026-11-15T14:30:00Z", "over 100%: 800%"], "ident": ["module", ""], "host": "q"},
            {"v": [], "ident": ["", ""], "host": "q"},
        )
        code, out, err, calls = self.probe("broken", seq=[rc(answer)])
        self.assertEqual(code, 0, err)
        self.assertEqual(
            out,
            {
                "probe": "broken",
                "frames": 2,
                "hits": [
                    "text: NaN km/h",
                    "in frame locator('#module').contentFrame().: raw timestamp: 2026-11-15T14:30:00Z",
                    "in frame locator('#module').contentFrame().: over 100%: 800%",
                ],
            },
        )
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][:4], ["playwright-cli", "-s=qa", "--raw", "run-code"])
        data = rc_data(calls[0][-1])
        self.assertEqual(
            (data["kind"], data["max"], data["looks"]), ("look", max_frames(), [probe.look(probe.BROKEN_JS)])
        )
        self.assertEqual(
            calls[0][-1].replace(json.dumps(data), "__DATA__"), session.PAGE_RC
        )  # the code itself is fixed
        self.assertIn("checkVisibility", data["looks"][0]["top"])  # the shown frames only, as iframe:visible
        for part in ("elementFromPoint", "zero count", "raw timestamp", "over 100%", "no accessible name"):
            self.assertIn(part, data["looks"][0]["expr"])

    def test_broken_js_caps_and_deduplicates_each_category_with_overflow_count(self):
        """20+ repeated unnamed MUI/grid buttons collapse to distinct samples + `+N more` without crowding out real hits."""
        import shutil

        if not shutil.which("node"):
            self.skipTest("node not installed")
        harness = r"""
const el = (tag, html, opts = {}) => ({
  tagName: tag, isConnected: true, outerHTML: html, id: opts.id || '', name: opts.name || '',
  textContent: opts.text || '', type: opts.type || '', value: opts.value || '',
  title: '', placeholder: '', labels: [],
  getAttribute: () => null,
  getBoundingClientRect: () => ({left: 10, top: 10, width: 20, height: 20}),
  closest: () => null, contains: () => false, matches: () => false,
});
const btns = [
  el('BUTTON', '<button class="MuiIconButton toolbar"><svg></svg></button>'),
  ...Array.from({length: 19}, () => el('BUTTON', '<button class="MuiIconButton row-menu"><svg></svg></button>')),
];
const texts = [
  {textContent: 'Total: NaN', parentElement: el('SPAN', '<span>Total: NaN</span>')},
  ...Array.from({length: 5}, (_, i) => ({textContent: `2026-12-0${i + 1}T10:00Z`, parentElement: el('SPAN', '<span></span>')})),
];
let idx = 0;
global.innerWidth = 1280; global.innerHeight = 800;
global.NodeFilter = {SHOW_TEXT: 4};
global.getComputedStyle = () => ({visibility: 'visible', display: 'block', opacity: '1'});
global.document = {
  body: {}, images: [], documentElement: {scrollWidth: 1280},
  createTreeWalker: () => ({nextNode: () => texts[idx++] || null}),
  querySelectorAll: sel => sel.startsWith('button') ? btns : [],
  elementFromPoint: () => null,
};
console.log(JSON.stringify(BROKEN));
""".replace("BROKEN", probe.BROKEN_JS)
        r = subprocess.run(["node", "-e", harness], capture_output=True, text=True, check=True)
        hits = json.loads(r.stdout)
        self.assertIn("text: Total: NaN", hits)
        unnamed = [h for h in hits if h.startswith("no accessible name:")]
        self.assertEqual(
            unnamed,
            [
                'no accessible name: <button class="MuiIconButton toolbar"><svg></svg></button>',
                'no accessible name: <button class="MuiIconButton row-menu"><svg></svg></button>',
                "no accessible name: +18 more",
            ],
        )
        ts = [h for h in hits if h.startswith("raw timestamp:")]
        self.assertEqual(len(ts), 4)  # 3 distinct samples + '+2 more'
        self.assertEqual(ts[-1], "raw timestamp: +2 more")

    def test_a_frame_that_went_away_ends_the_frames_and_a_failed_one_is_named(self):
        gone = everywhere({"v": [], "frames": 3}, {"gone": True}, {"v": ["x"], "ident": ["a", ""]})
        _, out, _, calls = self.probe("broken", seq=[rc(gone)])
        self.assertEqual((out["hits"], len(calls)), ([], 1))
        self.assertNotIn("notes", out)
        crashed = everywhere({"v": [], "frames": 1}, {"error": "Target crashed"})
        _, out, _, _ = self.probe("broken", seq=[rc(crashed)])
        self.assertIn("frame 0 failed (Target crashed)", out["notes"][0])

    def test_no_open_browser_is_exit_1_without_a_stack_trace(self):
        for seq in ([done(1, err="Error: the browser 'qa' is not open")], [done(0, out="garbage")], [rc({"x": 1})]):
            code, out, err, _ = self.probe("broken", seq=seq)
            self.assertEqual((code, out), (1, None))
            self.assertIn("probe broken", err)
            self.assertNotIn("Traceback", err)

    def test_narrow_resizes_and_restores_the_window_in_the_same_call(self):
        answer = {"size": [1280, 800], **everywhere({"v": ["wider than the window"], "frames": 0})}
        code, out, _, calls = self.probe("narrow", seq=[rc(answer)])
        self.assertEqual(code, 0)
        self.assertEqual(
            (out["probe"], out["size"], out["restored"], out["hits"]),
            ("narrow", "390x844", "1280x800", ["wider than the window"]),
        )
        self.assertEqual(len(calls), 1)
        self.assertEqual(rc_data(calls[0][-1])["size"], {"width": 390, "height": 844})
        self.assertIn("finally { await page.setViewportSize({width: size[0] || 1280", calls[0][-1])
        code, out, err, _ = self.probe("narrow", seq=[done(1, err="boom")])
        self.assertEqual((code, out), (1, None))
        self.assertIn("boom", err)

    def test_dark_compares_light_and_dark_and_clears_the_scheme_in_the_same_call(self):
        light = {"background": "rgb(255, 255, 255)", "faint": []}
        dark = {"background": "rgb(0, 0, 0)", "faint": ["Total (1.1)"]}
        answer = {"light": everywhere({"v": light, "frames": 0}), "dark": everywhere({"v": dark, "frames": 0})}
        code, out, _, calls = self.probe("dark", seq=[rc(answer)])
        self.assertEqual(code, 0)
        self.assertEqual((out["light"], out["dark"], out["ignores_dark_mode"]), (light, dark, False))
        self.assertEqual((len(calls), rc_data(calls[0][-1])["kind"]), (1, "dark"))
        self.assertIn("finally { await page.emulateMedia({colorScheme: null}); }", calls[0][-1])
        framed = {
            "light": everywhere({"v": light, "frames": 1}, {"v": dark, "ident": ["m", ""]}),
            "dark": answer["dark"],
        }
        _, out, _, _ = self.probe("dark", seq=[rc(framed)])
        self.assertEqual(out["frames"], {"light": {"locator('#m').contentFrame().": dark}, "dark": {}})

    def test_canary_and_rows_take_their_text_as_data(self):
        tricky = "qa-sdet-canary'); alert(1); ('"
        answer = everywhere({"v": [{"tag": "TD", "text": "x", "injected": 1}], "frames": 0})
        code, out, _, calls = self.probe("canary", tricky, seq=[rc(answer)])
        self.assertEqual((code, out["found"]), (0, [{"tag": "TD", "text": "x", "injected": 1}]))
        self.assertIn(json.dumps(tricky), rc_data(calls[0][-1])["looks"][0]["expr"])
        self.assertEqual(calls[0][-1].replace(json.dumps(rc_data(calls[0][-1])), "__DATA__"), session.PAGE_RC)
        code, out, _, calls = self.probe("rows", "[role=row]", seq=[rc(everywhere({"v": ["A", "B"], "frames": 0}))])
        self.assertEqual((code, out["rows"]), (0, ["A", "B"]))
        self.assertIn(json.dumps("[role=row]"), rc_data(calls[0][-1])["looks"][0]["expr"])

    def test_map_lists_links_and_states_of_the_page_and_of_frames_on_allowed_hosts(self):
        top = {
            "links": [["/app/list", "List"]],
            "states": [["tab", "Details"], ["button", "Delete all"], ["menuitem", "Tenant B"]],  # neither is opened
            "frames": 2,
        }
        answer = everywhere(
            top,
            {
                "v": {"links": [["/m/x", "X"]], "states": [["button-by-word", "New zone"]]},
                "host": "qa.example.com",
            },
            {"v": {"links": [], "states": [["tab", "Ads"]]}, "host": "ads.other.example"},
            {"v": json.dumps({"links": [], "states": [["tab", "Text"]]}), "host": "qa.example.com"},  # not an object
        )
        code, out, _, calls = self.probe("map", seq=[rc(answer)])
        self.assertEqual(code, 0)
        self.assertEqual(out["links"], [["/app/list", "List"]])  # a module's own URL is no page users open
        self.assertEqual(out["states"], [["tab", "Details"], ["button-by-word", "New zone"]])
        self.assertEqual((len(calls), rc_data(calls[0][-1])["looks"]), (1, [probe.MAP_LOOK]))
        self.assertEqual(probe.MAP_LOOK["expr"], f"JSON.parse({session.HARVESTER_JS})")  # a frame answers an object

    def test_usage_errors(self):
        for args in ((), ("nope",), ("canary",), ("rows",), ("broken", "x"), ("canary", " "), ("keyboard", "x")):
            code, out, err, calls = self.probe(*args)
            self.assertEqual((code, out, calls), (2, None, []), args)

    def keyboard(self, answer):
        code, out, err, calls = self.probe("keyboard", seq=[rc(answer)])
        self.assertEqual(code, 0, err)
        self.assertEqual(len(calls), 1)
        return out, calls[0]

    def test_keyboard_walks_the_page_with_real_tab_presses_in_one_call(self):
        """Tab and Shift+Tab as a person presses them, never Enter, Space or a click; each control's look before and
        with the focus, noted without an attribute set; a frame's controls named with the prefix a locator takes."""
        module = [0, "module", ""]
        answer = {
            "in_modal": False, "dialog": None, "wrapped": True,
            "stops": [['button "Save"', None], ['input "Name"', module], ['button "Archive"', None]],
            "traps": [], "escaped_modal": [], "no_focus_ring": [['button "Archive"', None]],
            "unreachable": [['span "Refresh"', None], ['div "Reload"', [1, "", ""]]], "reverse_mismatch": [],
        }  # fmt: skip
        out, call = self.keyboard(answer)
        framed = "in frame locator('#module').contentFrame().: "
        self.assertEqual(
            out,
            {
                "probe": "keyboard", "in_modal": False, "wrapped": True,
                "stops": ['button "Save"', framed + 'input "Name"', 'button "Archive"'],
                "traps": [], "escaped_modal": [], "no_focus_ring": ['button "Archive"'],
                "unreachable": ['span "Refresh"', "in frame locator('iframe:visible').nth(1).contentFrame().: div \"Reload\""],
                "reverse_mismatch": [],
            },
        )  # fmt: skip
        self.assertEqual(call[:4], ["playwright-cli", "-s=qa", "--raw", "run-code"])
        data = rc_data(call[-1])
        self.assertEqual((data["kind"], data["max"]), ("keyboard", max_frames()))
        self.assertEqual(
            data["kb"], {"stops": probe.MAX_TAB_STOPS, "cand": probe.CANDIDATES_CSS, "dlg": probe.MODAL_CSS}
        )
        self.assertEqual(call[-1].replace(json.dumps(data), "__DATA__"), session.PAGE_RC)  # the code itself is fixed
        walk = session.KEYBOARD_RC
        for key in ("page.keyboard.press('Tab')", "page.keyboard.press('Shift+Tab')", "getAnimations"):
            self.assertIn(key, walk)
        for act in ("Enter", "Space", "press(' ')", ".click(", "setAttribute", "dispatchEvent", ".focus(", ".blur("):
            self.assertNotIn(act, walk)  # a walk presses nothing and changes no attribute or focus by script
        self.assertIn(walk, session.PAGE_RC)

    def test_keyboard_names_traps_escapes_and_reverse_mismatches(self):
        answer = {
            "in_modal": True, "dialog": 'div[role=dialog] "Filters"', "wrapped": False,
            "stops": [['input "Lane"', None], ['button "Close filters"', None], ['button "Archive lane"', None]],
            "traps": [['input "Code": Tab keeps the focus here, Shift+Tab too', None]],
            "escaped_modal": [['button "Archive lane"', None]], "no_focus_ring": [], "unreachable": [],
            "reverse_mismatch": [['Shift+Tab from a "x" went to a "z", not a "y"', [0, "", "pane"]]],
            "error": "Target closed",
        }  # fmt: skip
        out, _ = self.keyboard(answer)
        self.assertEqual((out["in_modal"], out["dialog"], out["wrapped"]), (True, 'div[role=dialog] "Filters"', False))
        self.assertEqual(out["traps"], ['input "Code": Tab keeps the focus here, Shift+Tab too'])
        self.assertEqual(out["escaped_modal"], ['button "Archive lane"'])
        self.assertEqual(
            out["reverse_mismatch"],
            ['in frame locator(\'iframe[name=pane]\').contentFrame().: Shift+Tab from a "x" went to a "z", not a "y"'],
        )
        self.assertEqual(out["notes"], ["the walk stopped: Target closed"])

    def test_keyboard_with_no_page_to_read_is_exit_1(self):
        for seq in ([done(1, err="Error: the browser 'qa' is not open")], [rc({"stops": "x"})], [rc([1])]):
            code, out, err, _ = self.probe("keyboard", seq=seq)
            self.assertEqual((code, out), (1, None), seq)
            self.assertIn("probe keyboard", err)
            self.assertNotIn("Traceback", err)


def max_frames():
    from qa_sdet import session

    return session.MAX_FRAMES


if __name__ == "__main__":
    unittest.main()
