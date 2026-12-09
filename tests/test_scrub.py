"""Redaction (qa_sdet.scrub): secrets never reach the memory DB, the drafts or the reports."""

import contextlib
import json
import locale
import os
import stat
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from support import MemBase, core, run, runfile

from qa_sdet import ingest, run_folder, scrub

BEARER = "Authorization: Bearer abcdefghijklmnop1234\n"  # a draft line with a planted token
HIDDEN = "Authorization: [REDACTED]\n"


@contextlib.contextmanager
def c_locale():
    """The C locale for the block: a file opened without an encoding is then read and written as ASCII."""
    before = locale.setlocale(locale.LC_CTYPE)
    locale.setlocale(locale.LC_CTYPE, "C")
    try:
        yield
    finally:
        locale.setlocale(locale.LC_CTYPE, before)


class Redact(unittest.TestCase):
    """scrub.redact, redact_literals and redact_json on text."""

    def test_clear_token_formats_are_redacted_and_look_alikes_stay(self):
        pem = (
            "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEAu1SU1LfVLPHCozMxH2Mo4lgOEePzNm0tRgeLezV6ffAt0gun\n"
            "-----END RSA PRIVATE KEY-----"
        )
        secrets = [
            "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.abcdefghijk",
            "AKIAIOSFODNN7EXAMPLE",
            "ghp_a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8",
            "github_pat_11ABCDEFG0123456789_abcdefghijklmnopqrstuvwxyz0123456789ABCD",
            "xoxb-123456789012-abcdefghijkl",
            "ATATT3xFfGF0abcdefghijklmnopqrstuvwxyz0123456789=ABCDEF12",
            "sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123456789",
            "glpat-abcdefghijklmnopqrst",
            pem,
            "Bearer 9f8c7d6e5b4a3f2e1d0c9f8c",
            "https://qa:Sommerregen@cache.example.com:6379/0",
            "https://b.s3.amazonaws.com/x?X-Amz-Signature=abcdef0123456789abcdef",
            "GET /api/zones?access_token=abc123def456",
            "GET /api/zones?api_key=abc123def456&x=1",
            "export API_KEY=abcdefgh1234",
        ]
        for sec in secrets:
            out = scrub.redact(f"value: {sec} end")
            self.assertIn("[REDACTED", out, sec[:20])
            self.assertNotIn("Sommerregen" if "Sommerregen" in sec else sec.splitlines()[-1][-12:], out, sec[:20])
            self.assertEqual(scrub.redact_literals(f"value: {sec} end"), out, sec[:20])  # code files keep these too
        for keep in (
            "class sk-folding-cube-container-large",
            "Bearer acknowledgements are shown",
            "token=1.42.0 released",
            "password: required",
            "Token expired message shown",
            "session: morning shift",
            "GET /x?code=I5N&x=1",
            "GET /reset?token=<the token from the email>",
            "GET /reset?token=${token}",
            "GET /reset?token=:token",
            "the password field max 64 chars",
            "reset your password",
            "GET /x?key=password",
            "mailto:qa@example.com",
            "see https://qa.example.com:8443/app",
        ):
            self.assertEqual(scrub.redact(keep), keep)
        self.assertEqual(
            scrub.redact(scrub.redact(f"a {secrets[0]} b {secrets[10]}")),
            scrub.redact(f"a {secrets[0]} b {secrets[10]}"),
        )

    def test_auth_header_values_go_and_ordinary_words_stay(self):
        for text, secret in (
            ("Authorization: Bearer 9f8c7d6e5b4a3f2e1d0c9f8c", "9f8c7d6e"),
            ("Authorization: Basic dXNlcjpwYXNz", "dXNlcjpwYXNz"),
            ("Authorization: SSWS 00QCjAl4MlV-WPXM1ABCDEFGHIJKLmnopqrstuv", "00QCjAl4"),
            ("Cookie: a=1; session=abcdef123456", "abcdef123456"),
            ("set-cookie: SESSION=abc123; Path=/; HttpOnly", "abc123"),
            ("Request headers: Authorization: Bearer 9f8c7d6e5b4a3f2e1d0c9f8c, Cookie: sid=1a2b3c", "1a2b3c"),
            ("X-Api-Key: zonesservicekey", "zonesservicekey"),
        ):
            out = scrub.redact(text)
            self.assertNotIn(secret, out, text)
            self.assertIn("[REDACTED]", out, text)
        self.assertEqual(
            scrub.redact('curl -H "X-Api-Key: zonesservicekey" https://x'), 'curl -H "X-Api-Key: [REDACTED]" https://x'
        )
        self.assertEqual(
            scrub.redact('{"Authorization":"Bearer abc","Accept":"x"}'), '{"Authorization":"[REDACTED]","Accept":"x"}'
        )
        self.assertEqual(
            scrub.redact("Cookie: sid=1\nUser-Agent: x"), "Cookie: [REDACTED]\nUser-Agent: x"
        )  # one line only
        once = scrub.redact("Authorization: Bearer abc123def456ghi789jk\nCookie: sid=1")
        self.assertEqual(scrub.redact(once), once)  # idempotent: no re-ingest loop
        for keep in (
            "the Authorization header is checked",
            "no cookie banner",
            "Authorization",
            "password: this.form.value.password",
        ):
            self.assertEqual(scrub.redact(keep), keep)

    def test_a_sentence_that_starts_with_a_header_name_stays(self):
        """Issue #203: a sentence that starts with a header's name lost the rest of its words, and the Stop hook's scrub
        wrote that back into plan.json and the drafts. Ordinary words after the colon are prose, as the named-value
        rule reads them; a credential-shaped value still goes."""
        for keep in (
            "Authorization: only admins can delete zones",
            "AC-3 Authorization: a viewer can't open the editor",
            "Cookie: consent banner hides the Save button",
            "Set-Cookie: missing SameSite on the language cookie",
            "The API requires bearer token-based authentication",
            ".sk-fading-circle-2-container shows forever",
            "Password: required",
            "Authorization: only admins can delete zones\nCookie: consent banner hides the Save button",
        ):
            self.assertEqual(scrub.redact(keep), keep)
            self.assertEqual(scrub.redact_evidence(keep), keep)
            self.assertEqual(scrub.redact_json({"text": keep}), {"text": keep})
        for text, want in (  # a credential after a header's name, a scheme's word or few words: still masked
            ("Authorization: Bearer abcdefghijklmnopqrst", "Authorization: [REDACTED]"),
            ("Authorization: bearer zonesservicekey", "Authorization: [REDACTED]"),
            ("Authorization: Custom AbCdEfGhIjKlMnOp QrStUv", "Authorization: [REDACTED]"),
            ("Authorization: Token abc def ghi", "Authorization: [REDACTED]"),
            ("Authorization: only admins, key Q7x9", "Authorization: [REDACTED]"),
            ("Cookie: lang=en; theme=dark mode", "Cookie: [REDACTED]"),
            ("Authorization: Negotiate abcdefghij klmnopqrst uvwxyz", "Authorization: [REDACTED]"),
            ("The API requires bearer abc-def-9ghij", "The API requires bearer [REDACTED]"),
            ("key sk-proj-AbCdEfGhIjKlMnOpQrStUv12", "key [REDACTED-API-KEY]"),
            ("key .sk-proj-AbCdEfGhIjKlMnOpQrStUv12", "key .[REDACTED-API-KEY]"),
        ):
            self.assertEqual(scrub.redact(text), want, text)

    def test_a_quote_inside_a_header_value_ends_no_mask(self):
        """Found by the audit: the mask stopped at the first quote of the value, so `Cookie: lang="en"; sid=…` kept the
        session cookie. A value ends at the quote that closes the quoted text its header sits in (a shell argument, a
        JSON string), else at the end of its line."""
        sec = "S3cr3tFAKEvalue42"
        for text, want in (
            (f'Cookie: lang="en"; sid={sec}', "Cookie: [REDACTED]"),
            (f'Cookie: prefs={{"theme":"dark"}}; sid={sec}', "Cookie: [REDACTED]"),
            (f'Set-Cookie: sid="{sec}"; Path=/; HttpOnly', "Set-Cookie: [REDACTED]"),
            (f"cookie: it's=1; sid={sec}", "cookie: [REDACTED]"),
            (f'Don\'t send Cookie: lang="en"; sid={sec}', "Don't send Cookie: [REDACTED]"),
            (f'Authorization: Digest username="bob", realm="r", response="{sec}"', "Authorization: [REDACTED]"),
            (  # a shell argument: its own closing quote ends the value, the URL after it stays
                f"curl -H 'Cookie: a=\"x\"; session={sec}' https://qa.example.com/api",
                "curl -H 'Cookie: [REDACTED]' https://qa.example.com/api",
            ),
            (
                f"curl -H \"Cookie: a='x'; session={sec}\" https://qa.example.com/api",
                'curl -H "Cookie: [REDACTED]" https://qa.example.com/api',
            ),
            (  # two arguments on one line: each value to its own closing quote
                f"curl -H 'Cookie: a=\"x\"; sid={sec}' -H 'X-Api-Key: {sec}' https://qa.example.com",
                "curl -H 'Cookie: [REDACTED]' -H 'X-Api-Key: [REDACTED]' https://qa.example.com",
            ),
            (  # a JSON string: its escaped quotes are the value's, its closing quote ends it, the line stays JSON
                f'{{"text": "saw Cookie: lang=\\"en\\"; sid={sec}", "n": 1}}',
                '{"text": "saw Cookie: [REDACTED]", "n": 1}',
            ),
            (  # a shell argument inside a JSON string: the escaped quote that closes the argument
                f'{{"command": "curl -H \\"Cookie: a=1; sid={sec}\\" https://qa.example.com/x"}}',
                '{"command": "curl -H \\"Cookie: [REDACTED]\\" https://qa.example.com/x"}',
            ),
            (  # an escaped line break ends a value as a line break does: the next header stays
                f'{{"headers": "Cookie: lang=\\"en\\"; sid={sec}\\nUser-Agent: x"}}',
                '{"headers": "Cookie: [REDACTED]\\nUser-Agent: x"}',
            ),
        ):
            with self.subTest(text=text):
                self.assertEqual(scrub.redact(text), want)
                self.assertEqual(scrub.redact(want), want)  # masked once
                self.assertNotIn(sec, scrub.redact_evidence(text))

    def test_a_jwt_after_a_percent_escape_or_an_escaped_character_is_masked(self):
        """Found by the audit: the JWT shape started at a word boundary, so one right after `%22` (a URL-encoded JSON
        quote) or an escaped `\\n` (a line break in a JSON string) passed every mask."""
        from qa_sdet import plugin_log

        jwt = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"
        for text in (
            f"user=%7B%22jwt%22%3A%22{jwt}%22%7D",
            json.dumps({"stdout": f"your session:\n{jwt}\n"}),
            json.dumps({"stdout": f"tab\t{jwt}"}),
            '{"stdout": "\\u0022' + jwt + '\\u0022"}',
        ):
            for name, fn in (
                ("redact", scrub.redact),
                ("redact_evidence", scrub.redact_evidence),
                ("scrub_text", lambda t: plugin_log.scrub_text(t, 0)),
            ):
                with self.subTest(text=text[:30], fn=name):
                    out = fn(text)
                    self.assertNotIn("SflKxwRJ", out)
                    self.assertIn("[REDACTED", out)
        self.assertEqual(scrub.redact(f"user=%7B%22{jwt}%22%7D"), "user=%7B%22[REDACTED-JWT]%22%7D")
        # every other known token shape starts after an escape the same way
        body = "Ab3dEf6hIj9lMn2pQr5tUv8xYz1BcDeFgHiJkLm"
        for token in (f"ghp_{body}", f"glpat-{body}", f"npm_{body}", f"xoxb-{body}", "AKIAAB3DEF6HIJ9LMN2P"):
            for text in (f"q=%22{token}%22", json.dumps({"stdout": f"key:\n{token}"})):
                with self.subTest(text=text[:20]):
                    self.assertNotIn(token, scrub.redact(text))
                    self.assertNotIn(token, plugin_log.scrub_text(text, 0))
        for keep in ("keyJabcdefgh.ijklmnop", "keyJabcdefgh.ijklmnop.qrstuvwx", "%22keyJabcdefgh.ijklmnop.qrstuvwx"):
            self.assertEqual(scrub.redact(keep), keep)

    def test_curls_credential_forms_are_masked(self):
        """Found by the audit: the plugin log masked curl's `-b`/`--cookie`, scrub did not, so a draft or a staged
        Jira ticket kept the session cookie; `-uuser:pass` (no space), a form body after `--data`, and a header whose
        name is a secret's (`x-access-token`) but no known header's kept theirs too."""
        sec = "S3cr3tFAKEvalue42"
        url = "https://qa.example.com/api"
        exact = {
            f"curl '{url}' -b 'SESSION={sec}; theme=dark'": f"curl '{url}' -b '[REDACTED]'",
            f'curl -s --cookie "connect.sid=s%3A{sec}" {url}': f'curl -s --cookie "[REDACTED]" {url}',
            f"curl -b sid={sec} {url}": f"curl -b [REDACTED] {url}",
            f"curl -uadmin:{sec} {url}": f"curl -uadmin:[REDACTED] {url}",
            f"curl --data 'password={sec}&username=bob' {url}": f"curl --data 'password=[REDACTED]&username=bob' {url}",
            f"curl --data-urlencode 'password={sec}' {url}": f"curl --data-urlencode 'password=[REDACTED]' {url}",
            f"curl -d client_secret={sec} {url}": f"curl -d client_secret=[REDACTED] {url}",
            f"curl -H 'x-access-token: {sec}' {url}": f"curl -H 'x-access-token: [REDACTED]' {url}",
            f'curl --header "X-Vault-Token: {sec}" {url}': f'curl --header "X-Vault-Token: [REDACTED]" {url}',
            f"curl -H Api-Key:{sec} {url}": f"curl -H Api-Key:[REDACTED] {url}",
        }
        texts = [*exact]
        for name in (
            "Api-Key",
            "apikey",
            "X-CSRFToken",
            "Private-Token",
            "X-Session-Token",
            "Ocp-Apim-Subscription-Key",
        ):
            texts.append(f"curl -H '{name}: {sec}' {url}")
        for text in texts:
            with self.subTest(text=text):
                out = scrub.redact(text)
                self.assertNotIn(sec, out)
                self.assertIn(url, out)  # what follows the argument stays
                self.assertEqual(scrub.redact(out), out)  # masked once
                if text in exact:
                    self.assertEqual(out, exact[text])
        for keep in (
            "git checkout -b fix-login",
            f"curl -b cookies.txt {url}",
            f"curl -H 'Accept: application/json' {url}",
            "token: expired on the next page",  # prose: no header flag before it
            "the Api-Key: header is sent on every call",
            "log in with 'password=Welcome1' as before",  # a quoted pair with no form body after it
            "date -d 'tomorrow' +%F",
        ):
            self.assertEqual(scrub.redact(keep), keep)

    def test_a_url_password_with_no_user_name_is_masked(self):
        sec = "S3cr3tFAKEvalue42"
        self.assertEqual(
            scrub.redact(f"redis://:{sec}@cache.example.com:6379"), "redis://[REDACTED]@cache.example.com:6379"
        )
        self.assertEqual(
            scrub.redact(f"see https://:{sec}@qa.example.com/x"), "see https://[REDACTED]@qa.example.com/x"
        )
        self.assertEqual(scrub.redact("see https://qa.example.com:8443/app"), "see https://qa.example.com:8443/app")

    def test_a_json_body_quoted_in_a_string_field_loses_its_secret_values(self):
        """Found by the audit: a JSON string that is not JSON itself had redact() only, so a response body a run file
        quotes (`answers 200 {"accessToken": "…"}`) reached the memory DB through ingest."""
        sec = "S3cr3tFAKEvalue42"
        doc = {
            "actual": f'POST /api/session answers 200 {{"accessToken":"{sec}","user":"bob"}}',
            "notes": [f'error body {{"sessionToken": "{sec}"}}'],
            "rule": "Password: 8-64 characters",
        }
        out = scrub.redact_json(doc)
        self.assertNotIn(sec, json.dumps(out))
        self.assertEqual(out["actual"], 'POST /api/session answers 200 {"accessToken":"[REDACTED]","user":"bob"}')
        self.assertEqual(out["rule"], "Password: 8-64 characters")
        self.assertEqual(scrub.redact_json(out), out)

    def test_redaction_is_linear_on_long_runs(self):  # was quadratic: over a minute, past the Stop hook's timeout
        t0 = time.time()
        for text in (
            "authorization" + " " * 200000 + "x",
            "cookie" + "\t " * 100000,
            "-H 'Cookie: a=1' " * 20000,  # many headers on one line: its quotes are counted once, not per header
            " -b '" * 40000,
            ' -b "' * 40000,
            " -b sid" * 40000,
            " -H 'x-token:" * 20000,
            " --data 'password" * 20000,
            "%22" * 60000 + "eyJ",
            "://:" * 50000,
            "Bearer" + " " * 200000 + "x",
            "a-" * 50000,
            "a/" * 100000,
            "x" * 60 + ("Ab3_-" * 20000),
            "https://" + "a" * 100000,
            "?token=" * 20000,
        ):
            scrub.redact(text)
        self.assertLess(time.time() - t0, 5)

    def test_code_query_param_kept_in_specs(self):
        self.assertEqual(
            scrub.redact_literals("page.goto('/closures?code=I5N&x=1')"), "page.goto('/closures?code=I5N&x=1')"
        )
        self.assertIn("[REDACTED]", scrub.redact_literals("page.goto('/x?access_token=abc123def456')"))

    def test_redact_json_cookie_lists_header_pairs_and_key_value_objects(self):
        sec = "s3cr3tV4lue9x"
        for obj in (
            {"cookies": [{"name": "session", "value": sec}]},
            {"cookies": {"session": sec}},
            {"headers": [["Authorization", sec]]},
            {"key": "password", "value": sec},
            {"jwt": sec},
            {"cookies": [{"name": "session", "value": "ok", "token": sec, "url": f"https://u:{sec}@host/"}]},
        ):
            self.assertNotIn(sec, json.dumps(scrub.redact_json(obj)), obj)
        for obj in (
            {"key": "PROJ-1", "summary": "Bearer of bad news"},
            {"name": "Speed limit", "value": "130"},
            {"key": "speed", "value": "130"},
            ["boundary", "pass"],
            {"notes": "the jwt cookies banner"},
        ):
            self.assertEqual(scrub.redact_json(obj), obj)

    def test_redact_json_keeps_the_shape_and_marks_each_secret(self):  # exact output: mutation testing showed gaps
        sec, R = "s3cr3tV4lue9x", "[REDACTED]"
        for obj, want in (
            (  # a cookie jar as an object, then more keys: every one still read, the empty value kept
                {"cookies": {"session": sec, "empty": ""}, "token": sec, "n": 1},
                {"cookies": {"session": R, "empty": ""}, "token": R, "n": 1},
            ),
            (
                {"cookies": [{"name": "session", "value": sec}, {"name": "x"}]},
                {"cookies": [{"name": "session", "value": R}, {"name": "x"}]},
            ),
            (  # HAR headers: {name, value}, the name says what the value is
                {
                    "headers": [
                        {"name": "Authorization", "value": f"Bearer {sec}"},
                        {"name": "Accept", "value": "text/html"},
                    ]
                },
                {"headers": [{"name": "Authorization", "value": R}, {"name": "Accept", "value": "text/html"}]},
            ),
            ({"headers": [["Cookie", sec], ["Accept", "x"]]}, {"headers": [["Cookie", R], ["Accept", "x"]]}),
            ({"password": "", "apiKey": None, "secret": False}, {"password": "", "apiKey": None, "secret": False}),
        ):
            with self.subTest(obj=obj):
                self.assertEqual(scrub.redact_json(obj), want)
        self.assertEqual(
            scrub.redact_json_text('{"password": "", "token": "abc", "n": 1}'),
            '{"password": "", "token": "[REDACTED]", "n": 1}',
        )

    def test_secret_named_json_keys(self):
        S = "Zk9sLmQ3cXR5UzRmVjJh"
        obj = {
            "PRIVATE_TOKEN": S,
            "secret_key": S,
            "privateKey": S,
            "bearerToken": S,
            "sessionToken": S,
            "API Key": S,
            "x-api-key": S,
            "tokenCount": 5,
            "password_hint": "123 shown",
            "primary key": "id",
            "csrf": "required",
        }
        got = scrub.redact_json(obj)
        for k in list(obj)[:7]:
            self.assertEqual(got[k], "[REDACTED]", k)
        for k in list(obj)[7:]:
            self.assertEqual(got[k], obj[k], k)
        self.assertEqual(
            scrub.redact_json({"sid": S, "x": {"sid": "SEG-1"}}), {"sid": S, "x": {"sid": "SEG-1"}}
        )  # site ids stay

    def test_a_password_confirmation_is_as_secret_as_the_password(self):
        # a sign-up or change-password form posts the password twice (Rails, Laravel: password_confirmation)
        S = "Zk9sLmQ3cXR5UzRmVjJh"
        keys = (
            "password_confirmation",
            "passwordConfirmation",
            "password_confirm",
            "passwordConfirm",
            "password_repeat",
        )
        got = scrub.redact_json(dict.fromkeys(keys, S))
        for k in keys:
            self.assertEqual(got[k], "[REDACTED]", k)
        self.assertEqual(
            scrub.redact_json_text('{"password_confirmation":"%s"}' % S), '{"password_confirmation":"[REDACTED]"}'
        )
        self.assertEqual(scrub.redact_json({"password_hint": "first pet"}), {"password_hint": "first pet"})

    def test_a_query_parameter_named_as_a_secret_key_is_masked(self):
        # the name a JSON key is masked for (reset_token, authToken) is masked in a URL too
        T = "9f8c7d6e5b4a3f2e1d0c"
        for name in ("reset_token", "auth_token", "refresh_token", "resetToken", "client_secret", "password"):
            line = f"[12] GET https://qa.example.com/reset?email=a&{name}={T} => [200] OK"
            self.assertEqual(
                scrub.redact(line), f"[12] GET https://qa.example.com/reset?email=a&{name}=[REDACTED] => [200] OK", name
            )
        for keep in (
            "GET /x?key=password",
            "GET /x?code=I5N&x=1",
            "GET /x?tokenType=bearer",
            "GET /r?reset_token=${t}",
        ):
            self.assertEqual(scrub.redact(keep), keep)

    def test_evidence_and_log_text_hides_a_secret_names_value_outside_a_url(self):  # #69: it reached a console card
        """scrub.redact_evidence: console cards, evidence labels, network captures, signal logs and the plugin log."""
        for text, want in (
            ("login failed password=hunter2", "login failed password=[REDACTED]"),
            ("token: 9f8c7d6e5b4a", "token: [REDACTED]"),
            (
                "[12:01:03] INFO oauth client_secret=Zk9sLmQ3cXR5 grant_type=client_credentials",
                "[12:01:03] INFO oauth client_secret=[REDACTED] grant_type=client_credentials",
            ),
            ("Set-Cookie failed; JSESSIONID=1A2B3C4D5E", "Set-Cookie failed; JSESSIONID=[REDACTED]"),
            ("Session ID: 4711 expired", "Session ID: [REDACTED] expired"),
            ("console: {user: 'ann', password: 'hunter2'}", "console: {user: 'ann', password: '[REDACTED]'}"),
            ('body {"password": "hunter2", "n": 1}', 'body {"password": "[REDACTED]", "n": 1}'),
            ("**Password:** Test@123", "**Password:** [REDACTED]"),
            ("password: `hunter2`", "password: `[REDACTED]`"),
            ("token=1.42.0 released", "token=[REDACTED] released"),  # name=value: what it holds is not guessed
            ("password=required", "password=[REDACTED]"),
            ("curl -d 'authorization=Token dXNlcjpwYXNz'", "curl -d 'authorization=[REDACTED]'"),  # the scheme's too
            ("token: Bearer abc123def", "token: Bearer [REDACTED]"),
        ):
            with self.subTest(text=text):
                self.assertEqual(scrub.redact_evidence(text), want)
                self.assertEqual(scrub.redact_evidence(want), want)  # masked once
        for keep in (  # prose that names a secret, and code, stay readable
            "the password field",
            "reset your password",
            "Password: required",
            "**Password:** required",
            "password: Required field, at least 8 characters.",
            "password: this.form.value.password",
            "token: Validators.required",
            "password: ******** (masked on the page)",
            "password=***",
            "if token == null the banner shows",
            "token => refresh",
            "password_hint: first pet",
            "tokenCount: 5",
            "the token expired: sign in again",
            "a password:",
            "reset_token=${t} in the e-mail link",
            "password=<the user's password>",
            "input#password:nth-child(2)",  # a locator, kept in memory as written
            "POST /oauth/token: 401",
        ):
            with self.subTest(keep=keep):
                self.assertEqual(scrub.redact_evidence(keep), keep)
        for once in (  # what the other rules mask is masked once, as it was
            ("Authorization: Bearer 9f8c7d6e5b4a3f2e1d0c9f8c", "Authorization: [REDACTED]"),
            ("X-Api-Key: zonesservicekey", "X-Api-Key: [REDACTED]"),
            ("Cookie: a=1; session=abcdef123456", "Cookie: [REDACTED]"),
            ("GET /reset?email=a&token=9f8c7d6e5b4a", "GET /reset?email=a&token=[REDACTED]"),
            ("export API_KEY=abcdefgh1234", "export API_KEY=[REDACTED]"),
            ("jwt=eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.abcdefghijk", "jwt=[REDACTED-JWT]"),
            ("password: [REDACTED]", "password: [REDACTED]"),
            ("token: Bearer 9f8c7d6e5b4a3f2e1d0c9f8c", "token: Bearer [REDACTED]"),
        ):
            with self.subTest(once=once[0]):
                self.assertEqual(scrub.redact_evidence(once[0]), once[1])
                self.assertEqual(scrub.redact(once[0]), once[1])  # as redact masks it
        for text in ("login failed password=hunter2", "token: 9f8c7d6e5b4a", "Password: 8-64 characters"):
            self.assertEqual(scrub.redact(text), text)  # plans, briefs, memory and bug hashes: redact as it was


class ScrubFiles(MemBase):
    """Drafts, repro specs, reports and run files under qa-out are scrubbed in place (`qa-mem ingest` on a folder)."""

    def test_repro_spec_loses_literal_tokens_only(self):
        f = Path(self.tmp.name) / "BUG-1.spec.ts"
        f.write_text(
            "const password = 'hunter2secret';\nconst t = 'eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.abcdefghijk';\n"
        )
        scrub.scrub_file(f)
        self.assertEqual(f.read_text(), "const password = 'hunter2secret';\nconst t = '[REDACTED-JWT]';\n")

    def test_a_scrubbed_file_keeps_its_mode_and_leaves_no_temp_file(self):  # mutation testing: mode was unchecked
        f = Path(self.tmp.name) / "BUG-2.md"
        f.write_text("Authorization: Bearer abcdefghijklmnop1234\n")
        os.chmod(f, 0o640)
        scrub.scrub_file(f)
        self.assertEqual(f.read_text(), "Authorization: [REDACTED]\n")
        self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o640)  # never wider (world-writable, setuid) than it was
        self.assertEqual(sorted(p.name for p in f.parent.iterdir() if p.name.startswith(".BUG-2")), [])

    def test_network_evidence_text_loses_json_secret_values(self):
        out = Path(self.tmp.name) / "evidence"
        out.mkdir()
        f = out / "BUG-1-network.txt"
        body = (
            '{"user":"ann","password":"hunter2pw","clientSecret": "c1ientS3cretv","apiKey":"k3yV4lue99",'
            '"session_id":"sess1234abcd","retries":3,"password_hint":"first pet","nested":{"token":"t0kenV4lue"}}'
        )
        f.write_text(f"[1] POST /api/login => [500]\n{body}\nresponse: {body[:60]}")  # a truncated body too
        scrub.scrub_file(f)
        got = f.read_text()
        for secret in ("hunter2pw", "c1ientS3cretv", "k3yV4lue99", "sess1234abcd", "t0kenV4lue"):
            self.assertNotIn(secret, got)
        for keep in ('"user":"ann"', '"retries":3', '"password_hint":"first pet"', "POST /api/login => [500]"):
            self.assertIn(keep, got)
        scrub.scrub_file(f)
        self.assertEqual(f.read_text(), got)  # idempotent
        (out / "a.log").write_text('{"password": "hunter2pw"}')
        scrub.scrub_file(out / "a.log")
        self.assertEqual((out / "a.log").read_text(), '{"password": "[REDACTED]"}')

    def test_a_network_capture_or_log_that_is_not_utf8_is_scrubbed_and_keeps_its_other_bytes(self):  # #69
        """One byte of a response body that isn't UTF-8 left the whole file unscrubbed, its Authorization in clear."""
        for name in ("BUG-1-network.txt", "requests-form.log"):
            with self.subTest(name=name):
                f = Path(self.tmp.name) / name
                f.write_bytes(b"POST /api/zones => 500\n" + BEARER.encode() + b"caf\xe9 \xff body\n")
                scrub.scrub_file(f)
                self.assertEqual(f.read_bytes(), b"POST /api/zones => 500\n" + HIDDEN.encode() + b"caf\xe9 \xff body\n")
                self.assertTrue(scrub.scrubbable(f))

    def test_evidence_text_and_logs_lose_a_secret_names_value_and_other_files_keep_it(self):  # #69, its scope
        run = Path(self.tmp.name) / "run"
        line = "login failed password=hunter2; Password: 8-64 characters\n"
        masked = "login failed password=[REDACTED]; Password: [REDACTED] characters\n"
        files = {
            "evidence/BUG-1-network.txt": masked,
            ".data/requests-form.log": masked,
            ".data/console-form.log": masked,
            "bugs/BUG-1.md": line,  # a draft: redact as it was
            "JIRA.md": line,  # rendered from the plan and the run files: not evidence
            "notes.txt": line,
        }
        for rel in files:
            (run / rel).parent.mkdir(parents=True, exist_ok=True)
            (run / rel).write_text(line)
            scrub.scrub_file(run / rel)
        self.assertEqual({rel: (run / rel).read_text() for rel in files}, files)

    def test_plans_briefs_memory_and_bug_hashes_keep_a_secret_names_value_as_before(self):  # #69, its scope
        """The bare-name mask is evidence's and logs' only: a plan's rule, a remembered fact and a bug's symptom read
        as they did, so `Password: 8-64 characters` stays and a bug's hash doesn't change."""
        from support import cli

        from qa_sdet import memory, plan_file

        rule = "Password: 8-64 characters; password=Welcome1 signs in"
        self.assertEqual(plan_file.parse(json.dumps({"cases": [{"steps": [rule]}]})), {"cases": [{"steps": [rule]}]})
        fid = memory.remember(self.con, "/login", "rule", rule)
        self.assertEqual(self.con.execute("SELECT text FROM facts WHERE id=?", (fid,)).fetchone()[0], rule)
        self.assertEqual(scrub.redact(rule), rule)  # what dispatch writes a brief's lines through
        symptom = "login failed password=x"
        code, out, _ = cli("hash", "/login", *symptom.split())
        self.assertEqual((code, out.strip()), (0, core.bug_hash("/login", symptom)))

    def test_a_text_file_the_scrub_cant_read_as_its_kind_is_not_scrubbable(self):
        t = Path(self.tmp.name)
        files = {
            "calls.json": b'{"token": "9f8c7d6e5b4a", ',  # cut short: no JSON
            "body.json": b'{"token": "9f8c7d6e5b4a\xff"}',  # not UTF-8
            "BUG-1.spec.ts": b"// caf\xe9\nconst t = 'eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.abcdefghijk';\n",
        }
        for name, body in files.items():
            (t / name).write_bytes(body)
            scrub.scrub_file(t / name)
            self.assertEqual((t / name).read_bytes(), body, name)  # left as it is
            self.assertFalse(scrub.scrubbable(t / name), name)
        for name, body in {
            "ok.json": b'{"a": 1}',
            "BUG-1.png": b"\x89PNG\xff",
            "a.webm": b"\xff",
            "n.txt": b"\xff",
        }.items():
            (t / name).write_bytes(body)
            self.assertTrue(scrub.scrubbable(t / name), name)  # an image or a video is not the scrub's
        self.assertFalse(scrub.scrubbable(t / "gone.txt"))
        # #153: unknown text suffixes (.xml, .tsv, no suffix) are NOT scrubbable (not treated as binary media)
        for name, body in (("resp.xml", b"<password>x</password>"), ("curl-out", b"password=x")):
            (t / name).write_bytes(body)
            self.assertFalse(scrub.scrubbable(t / name), name)

    def test_95_96_97_100_148_audit_redaction_shapes(self):
        # #95: numbered passwords (Django), additional secret keys, PGP block, XML, multipart, HAR text, @ in URL pass, short Bearer
        sec = "hunterFAKE1"
        got = scrub.redact_json(
            {
                "old_password": sec,
                "new_password1": sec,
                "new_password2": sec,
                "SecretString": sec,
                "passcode": sec,
                "passphrase": sec,
                "otp": "123456",
                "pin": "4321",
                "pass": sec,
                "auth": sec,
                "credentials": sec,
                "tokens": [sec],
            }
        )
        for k, v in got.items():
            self.assertNotIn(sec, json.dumps(v), k)
        # Non-secret counts & Fetch mode must stay untouched
        keep = {"pass": 5, "tokens": 1200, "auth": {"ok": True}, "credentials": "include"}
        self.assertEqual(scrub.redact_json(keep), keep)
        self.assertNotIn(sec, scrub.redact_evidence(f"username=bob&password1={sec}&password2={sec}"))
        self.assertNotIn(sec, scrub.redact("GET /a?pass=s3cr3t1&auth=s3cr3t1&key=Abc123456"))
        self.assertIn(
            "[REDACTED-PRIVATE-KEY]",
            scrub.redact(
                "-----BEGIN PGP PRIVATE KEY BLOCK-----\nMIIEowIBAAKCAQEAu1SU1LfV\n-----END PGP PRIVATE KEY BLOCK-----"
            ),
        )
        self.assertNotIn(sec, scrub.redact_evidence(f"<wsse:Password>{sec}</wsse:Password><password>{sec}</password>"))
        self.assertNotIn(
            sec, scrub.redact_evidence(f'Content-Disposition: form-data; name="password"\r\n\r\n{sec}\r\n')
        )
        self.assertNotIn(sec, scrub.redact_evidence(f'{{"name": "Cookie", "value": "sid={sec}"}}'))
        self.assertEqual(scrub.redact("postgres://bob:p@ss123@host/db"), "postgres://[REDACTED]@host/db")
        self.assertEqual(scrub.redact("Bearer abc123def"), "Bearer [REDACTED]")
        # #96: escaped quotes, GraphQL inline, list headers, multi-word quoted values keep JSON valid and leave no tail
        j1 = scrub.redact_json_text(scrub.redact_evidence('{"password": "ab\\"chunter2FAKE"}'))
        self.assertEqual(json.loads(j1), {"password": "[REDACTED]"})
        self.assertNotIn("hunter2FAKE", scrub.redact_evidence('password: \\"hunter2FAKE\\"'))
        j2 = scrub.redact_json_text(
            scrub.redact_evidence('{"headers": {"Cookie": ["sid=hunter2FAKE"], "X-Api-Key": ["hunter2FAKE"]}}')
        )
        self.assertEqual(json.loads(j2), {"headers": {"Cookie": ["[REDACTED]"], "X-Api-Key": ["[REDACTED]"]}})
        self.assertEqual(scrub.redact_evidence("{password: 'correct horse hunter2FAKE'}"), "{password: '[REDACTED]'}")
        self.assertEqual(scrub.redact_evidence("PASSWORD='my secret FAKEsecret0000'"), "PASSWORD='[REDACTED]'")
        # #97: JSON-encoded string bodies (HAR postData/response text, "body" string)
        har = {
            "postData": {"text": '{"username": "bob", "password": "hunter2FAKE"}'},
            "response": {"content": {"text": '{"token": "hunter2FAKE"}'}},
        }
        cleaned_har = scrub.redact_json(har)
        self.assertNotIn("hunter2FAKE", json.dumps(cleaned_har))
        self.assertEqual(json.loads(cleaned_har["postData"]["text"]), {"username": "bob", "password": "[REDACTED]"})
        self.assertNotIn(
            "hunter2FAKE",
            scrub.redact_json_text('"body": "{\\"username\\": \\"bob\\", \\"password\\": \\"hunter2FAKE\\"}"'),
        )
        # #148: AWS secret access key, ADO.NET Password=, Azure AccountKey=, curl -u, extra token prefixes
        aws_sec = "wJalrXUtnFEMI/K7MDENG/bPxRfiCY" + "EXAMPLEKEY"
        self.assertNotIn(aws_sec, scrub.redact(f"aws_secret_access_key = {aws_sec}"))
        self.assertNotIn("MsSqlPw123!", scrub.redact("Server=db;Database=app;User Id=sa;Password=MsSqlPw123!;"))
        self.assertNotIn(
            "abcd1234abcd1234",
            scrub.redact("DefaultEndpointsProtocol=https;AccountName=x;AccountKey=abcd1234abcd1234abcd1234abcd1234==;"),
        )
        self.assertNotIn("CurlPw123", scrub.redact("curl -u admin:CurlPw123 https://qa.example.com"))
        # #100(2): JSON file rewrite preserves strict JSON on 1e400 and keeps lone surrogates as JSON escapes
        f_big = Path(self.tmp.name) / "big.json"
        f_big.write_text('{"big": 1e400, "token": "hunter2FAKE"}', encoding="utf-8")
        scrub.scrub_file(f_big)
        txt = f_big.read_text(encoding="utf-8")
        self.assertNotIn("hunter2FAKE", txt)
        self.assertNotIn("Infinity", txt)
        f_sur = Path(self.tmp.name) / "sur.json"
        f_sur.write_text('{"x": "\\ud83d", "token": "hunter2FAKE"}', encoding="utf-8")
        scrub.scrub_file(f_sur)
        self.assertIn("\\ud83d", f_sur.read_text(encoding="utf-8"))
        self.assertNotIn("\ufffd", f_sur.read_text(encoding="utf-8"))
        # X-Session-Id header, truncated JSON-in-string fallback, and leading form-encoded secret pairs
        for text in (
            f"X-Session-Id: {sec}",
            f'{{"X-Session-Id": "{sec}"}}',
            f'{{"X-Session-Id": ["{sec}"]}}',
        ):
            out = scrub.redact(text)
            self.assertNotIn(sec, out, text)
            self.assertEqual(scrub.redact(out), out)
        self.assertEqual(scrub.redact_json({"x-session-id": sec}), {"x-session-id": "[REDACTED]"})
        self.assertEqual(
            scrub.redact_json({"name": "X-Session-Id", "value": sec}),
            {"name": "X-Session-Id", "value": "[REDACTED]"},
        )
        trunc_har = {
            "postData": {"text": f'{{"user": "bob", "password": "{sec}", "extra": '},
            "response": {"content": {"text": f'[{{"token": "{sec}'}},
            "big": {"text": f'{{"n": 1e400, "token": "{sec}"}}'},
            "note": "[Note] password: required",
        }
        cleaned_trunc = scrub.redact_json(trunc_har)
        self.assertNotIn(sec, json.dumps(cleaned_trunc))
        self.assertEqual(cleaned_trunc["note"], "[Note] password: required")
        self.assertEqual(scrub.redact(f"password={sec}&username=bob"), "password=[REDACTED]&username=bob")
        self.assertEqual(
            scrub.redact(f"client_secret={sec}&grant_type=client_credentials"),
            "client_secret=[REDACTED]&grant_type=client_credentials",
        )
        self.assertNotIn(sec, scrub.redact(f"POST /login\n\npassword={sec}&username=bob"))
        self.assertEqual(
            scrub.redact_json({"postData": {"text": f"password={sec}&username=bob"}}),
            {"postData": {"text": "password=[REDACTED]&username=bob"}},
        )
        self.assertEqual(scrub.redact(f"password={sec}"), f"password={sec}")  # no &: prose rule stays untouched

    def test_a_bug_draft_loses_the_json_secret_values_of_a_body_it_quotes(self):
        # the draft is filed as the Jira description; the explorer quotes the request body it bypassed the page with
        f = Path(self.tmp.name) / "BUG-3.md"
        f.write_text(
            '## Actual\nThe server took {"newPassword": "Qa-Pass-1x", "csrf_token": "abc123def", "retries": 3}\n'
        )
        scrub.scrub_file(f)
        got = f.read_text()
        self.assertEqual(
            got, '## Actual\nThe server took {"newPassword": "[REDACTED]", "csrf_token": "[REDACTED]", "retries": 3}\n'
        )
        scrub.scrub_file(f)
        self.assertEqual(f.read_text(), got)  # idempotent

    def test_ingest_redacts_drafts_and_run_json(self):
        out = Path(self.tmp.name) / "qa-out" / "a"
        (out / "bugs").mkdir(parents=True)
        (out / "bugs/BUG-1.md").write_text("Network: GET /api -> 500\nAuthorization: Bearer abcdefghijklmnopqrst\n")
        runfile(out).write_text(json.dumps(run(facts=[{"kind": "api", "text": "API needs Cookie: sid=abc123def"}])))
        self.assertEqual(ingest.ingest_pending(out.parent), 1)
        draft = (out / "bugs/BUG-1.md").read_text()
        self.assertIn("[REDACTED]", draft)
        self.assertNotIn("abcdefghijklmnopqrst", draft)
        self.assertNotIn("abc123def", self.con.execute("SELECT group_concat(text) FROM facts").fetchone()[0])
        self.assertEqual(ingest.ingest_pending(out.parent), 0)  # redaction is idempotent: no re-ingest loop

    def test_the_stop_hooks_scrub_keeps_an_ac_and_a_draft_that_start_with_a_header_name(self):
        """Issue #203, end to end: the hook's pass (ingest_pending) wrote `Authorization: [REDACTED]` over an AC."""
        d = Path(self.tmp.name) / "qa-out/tickets/PROJ-1-zones"
        (d / ".data").mkdir(parents=True)
        (d / "bugs").mkdir()
        plan = {"kind": "plan", "acs": [{"id": "AC-1", "text": "Authorization: only admins can delete zones"}]}
        (d / ".data/plan.json").write_text(json.dumps(plan))
        draft = "# Save hidden\nCookie: consent banner hides the Save button on /zones\n"
        (d / "bugs/BUG-1.md").write_text(draft)
        ingest.ingest_pending(d.parent.parent)
        self.assertEqual(json.loads((d / ".data/plan.json").read_text())["acs"], plan["acs"])
        self.assertEqual((d / "bugs/BUG-1.md").read_text(), draft)

    def test_redaction_keeps_the_run_files_mtime_and_plain_prose(self):
        out = Path(self.tmp.name) / "qa-out" / "old"
        (out / "bugs").mkdir(parents=True)
        newer = time.strftime(
            "%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 86400)
        )  # newer than the file, whatever today is
        ingest.ingest(self.con, run("1.1", facts=[{"kind": "rule", "text": "new"}]), newer)
        runfile(out).write_text(json.dumps(run("1.0", facts=[{"kind": "rule", "text": "cookie: sid=abc123"}])))
        old = time.time() - 3 * 86400
        os.utime(runfile(out), (old, old))
        (out / "bugs/BUG-1.md").write_text("Open Basic Settings; password: min 8 chars\n")
        (out / "evidence.json").write_text(json.dumps({"sessionId": 12345, "ok": True}))
        ingest.ingest_pending(out.parent)
        self.assertEqual(core.meta(self.con, "build"), "1.1")  # redaction kept the old mtime: no rollback
        self.assertEqual((out / "bugs/BUG-1.md").read_text(), "Open Basic Settings; password: min 8 chars\n")
        self.assertEqual(json.loads((out / "evidence.json").read_text())["sessionId"], "[REDACTED]")

    def test_a_folder_without_a_run_file_is_scrubbed_and_touches_no_db(self):
        out = Path(self.tmp.name) / "qa-out" / "crashed" / "bugs"
        out.mkdir(parents=True)
        (out / "BUG-1.md").write_text("Authorization: Bearer abcdefghijklmnopqrst\n")
        os.environ["QA_MEM_DB"] = str(Path(self.tmp.name) / "none" / "x.db")
        ingest.ingest_pending(out.parent.parent)
        self.assertNotIn("abcdefghijklmnopqrst", (out / "BUG-1.md").read_text())
        self.assertFalse((Path(self.tmp.name) / "none").exists())  # no run.json: no DB touched

    def test_scrub_leaves_symlinks_alone(self):
        root = Path(self.tmp.name)
        (root / "qa-out" / "a").mkdir(parents=True)
        (root / "outside.txt").write_text("Authorization: Bearer Hunter2pass99abcdef\n")
        (root / "qa-out" / "a" / "notes.md").symlink_to(root / "outside.txt")
        ingest.ingest_pending(root / "qa-out")
        self.assertTrue((root / "qa-out" / "a" / "notes.md").is_symlink())
        self.assertIn("Hunter2", (root / "outside.txt").read_text())  # files outside qa-out are never rewritten

    def test_scrub_backlog_is_worked_off_in_bounded_passes(self):  # hook timeout safety
        root = Path(self.tmp.name) / "qa-out"
        files = []
        for i in range(5):
            f = root / f"r{i}" / "bugs" / "BUG-1.md"
            f.parent.mkdir(parents=True)
            f.write_text("Authorization: Bearer abcdef0123456789abcdef")
            os.utime(f, (1_700_000_000, 1_700_000_000))  # one mtime for all: a copied qa-out
            files.append(f)
        passes = 0
        while any("abcdef0123" in f.read_text() for f in files):
            scrub.scrub_tree(root, budget=0)  # one file per pass
            passes += 1
            self.assertLess(passes, 10)
        self.assertEqual(passes, 5)
        for _ in range(5):  # each rewritten file is looked at once more (its change time is new), then the pass ends
            scrub.scrub_tree(root, budget=0)
        self.assertNotIn(" ", (root / ".scrubbed").read_text())  # a finished pass stores a plain time again
        late = root / "r0" / "bugs" / "BUG-2.md"  # copied in with an old mtime (cp -a, a restored backup)
        late.write_text("Authorization: Bearer abcdef0123456789abcdef")
        os.utime(late, (1_600_000_000, 1_600_000_000))
        scrub.scrub_tree(root)
        self.assertNotIn("abcdef0123", late.read_text())
        self.assertEqual(late.stat().st_mtime, 1_600_000_000)

    def test_scrub_ignores_planted_temp_link(self):  # .<draft>.scrub was opened following links
        d = self.rundir("c")
        victim = self.t / "victim"
        victim.write_text("keep")
        draft = d / "bugs/BUG-1.md"
        draft.write_text("Authorization: Bearer abcdefghijklmnop1234\n")
        (d / "bugs/.BUG-1.md.scrub").symlink_to(victim)
        (d / "REPORT.md").write_text("Authorization: Bearer abcdefghijklmnopqrstuvwxyz\n")
        (self.proj / "qa-out/INBOX.md").write_text("| NEW | AB-1 | api_key=abcdefghij123456 |\n")
        scrub.scrub_tree(self.proj / "qa-out")
        self.assertEqual(victim.read_text(), "keep")
        self.assertFalse(draft.is_symlink())
        self.assertEqual(draft.read_text(), "Authorization: [REDACTED]\n")
        self.assertNotIn("abcdefghijklmnopqrstuvwxyz", (d / "REPORT.md").read_text())
        self.assertNotIn("abcdefghij123456", (self.proj / "qa-out/INBOX.md").read_text())
        self.assertEqual(sorted(p.name for p in (d / "bugs").iterdir()), [".BUG-1.md.scrub", "BUG-1.md"])

    def test_scrub_keeps_an_explorers_rewrite(self):
        f = self.t / "BUG-1.md"
        f.write_text("Authorization: Bearer abcdefabcdefabcdef1234\n")
        real = scrub.redact

        def rewrite_meanwhile(text):
            time.sleep(0.01)
            f.write_text("NEW draft\n")
            return real(text)

        with mock.patch.object(scrub, "redact", rewrite_meanwhile):
            scrub.scrub_file(f)
        self.assertEqual(f.read_text(), "NEW draft\n")
        self.assertEqual([p.name for p in self.t.iterdir() if p.name.startswith(".BUG")], [])

    def test_round2_scrub_surrogates_url_query_case_and_symlink(self):
        # H4: lone surrogate in JSON must not crash scrub_file or abort scrub_tree
        d = self.rundir("sur")
        jf = run_folder.run_file(d, "sur")
        jf.write_text('{"note": "\\ud800", "token": "secret123456"}', encoding="utf-8")
        scrub.scrub_tree(self.proj / "qa-out")
        self.assertNotIn("secret123456", jf.read_text(encoding="utf-8"))
        # M1: URL with port + @ in query/fragment stays intact
        self.assertEqual(
            scrub.redact("http://localhost:8765?email=qa@example.com"), "http://localhost:8765?email=qa@example.com"
        )
        self.assertEqual(scrub.redact("https://qa.example.com:8443#user@host"), "https://qa.example.com:8443#user@host")
        # M6: planted symlink at qa-out/.scrubbed is not written through
        victim = self.t / "scrub-victim"
        victim.write_text("keep")
        stamp = self.proj / "qa-out/.scrubbed"
        stamp.unlink(missing_ok=True)
        stamp.symlink_to(victim)
        scrub.scrub_tree(self.proj / "qa-out")
        self.assertEqual(victim.read_text(), "keep")
        # L6 + case-insensitive suffixes: prefixed session_id, numeric 0/1 secrets, uppercase .MD/.JSON
        got = scrub.redact_json(
            {"user_session_id": "abc12345", "authSessionId": "xyz98765", "secret": 0, "token": 1, "api_key": False}
        )
        self.assertEqual(
            got,
            {
                "user_session_id": "[REDACTED]",
                "authSessionId": "[REDACTED]",
                "secret": "[REDACTED]",
                "token": "[REDACTED]",
                "api_key": False,
            },
        )
        up = d / "bugs/BUG-9.MD"
        up.write_text("Authorization: Bearer abcdefghijklmnop1234\n", encoding="utf-8")
        upj = d / "evidence.JSON"
        upj.write_text('{"password": "hunter2secret"}', encoding="utf-8")
        stamp.unlink(missing_ok=True)
        scrub.scrub_tree(self.proj / "qa-out")
        self.assertNotIn("abcdefghijklmnop1234", up.read_text(encoding="utf-8"))
        self.assertNotIn("hunter2secret", upj.read_text(encoding="utf-8"))


class ScrubGaps(MemBase):
    """What mutation testing found unchecked in scrub_file and scrub_tree (`make mutation`): each test fails for a
    change to one of the two that the suite let through before."""

    def tree(self, *names, text=BEARER):
        """qa-out with these files in its folder `a`, each holding `text`: (qa-out, the files)."""
        root = self.proj / "qa-out"
        files = [root / "a" / n for n in names]
        for f in files:
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(text)
        return root, files

    def test_a_json_file_is_rewritten_only_to_hide_a_secret(self):  # its layout and its encoding
        plain = self.t / "plan.json"
        plain.write_text('{"note":"café","n":1}', encoding="utf-8")
        scrub.scrub_file(plain)
        self.assertEqual(plain.read_text(encoding="utf-8"), '{"note":"café","n":1}')  # as written: not re-indented
        secret = self.t / "run-x.json"
        secret.write_bytes(b"\xef\xbb\xbf" + '{"note":"café","token":"secret123456"}'.encode())  # a byte order mark
        with c_locale():  # read and written as UTF-8, whatever the system's locale
            scrub.scrub_file(secret)
        self.assertEqual(secret.read_bytes(), '{\n  "note": "café",\n  "token": "[REDACTED]"\n}\n'.encode())

    def test_a_run_files_scrub_waits_for_its_lock(self):  # #22 review: it rewrote a run file a `record` was writing
        """scrub imports no other module: ingest gives it run_folder.write_lock, so a run file's scrub takes its lock."""
        import threading

        run = self.proj / "qa-out" / "a"
        run_folder.data(run).mkdir(parents=True)
        f = run_folder.run_file(run, "x")
        f.write_text('{"run_id": "r", "token": "secret123456"}')
        t = threading.Thread(target=ingest.ingest_pending, args=(self.proj / "qa-out",))  # the hooks' scrub pass
        with run_folder.locked(run, "x"):  # a writer in the middle of its step (another thread: its own hold)
            t.start()
            time.sleep(0.3)
            self.assertIn("secret123456", f.read_text())  # waiting
        t.join(5)
        self.assertFalse(t.is_alive())
        self.assertEqual(json.loads(f.read_text())["token"], "[REDACTED]")

    def test_a_json_key_no_encoding_can_write_does_not_keep_the_secret_beside_it(self):
        root, (f,) = self.tree("run-x.json", text='{"\\ud800": 1, "token": "secret123456"}')  # a lone surrogate
        scrub.scrub_tree(root)
        self.assertEqual(json.loads(f.read_text(encoding="utf-8"))["token"], "[REDACTED]")

    def test_the_rewrite_is_made_beside_the_file_not_in_the_systems_temp_folder(self):
        root, (draft,) = self.tree("BUG-1.md")
        with mock.patch.object(tempfile, "tempdir", str(self.t / "another-disk")):  # not there: nothing can use it
            scrub.scrub_tree(root)
        self.assertEqual(draft.read_text(), HIDDEN)
        self.assertTrue((root / ".scrubbed").is_file())

    def test_a_rename_that_fails_or_is_interrupted_leaves_no_temp_file(self):
        root, (draft,) = self.tree("BUG-1.md")
        names = lambda: sorted(f.name for folder in (root, draft.parent) for f in folder.iterdir())
        with mock.patch.object(os, "replace", side_effect=PermissionError("read-only")):
            with self.assertRaises(PermissionError):
                scrub.scrub_file(draft)
            scrub.scrub_tree(root)  # neither a draft nor a stamp that can't be written stops the hook
        self.assertEqual((draft.read_text(), names()), (BEARER, ["BUG-1.md", "a"]))
        real = os.replace

        def renamed_then_interrupted(src, dst):
            real(src, dst)
            raise KeyboardInterrupt  # Ctrl-C lands right after the rename

        with mock.patch.object(os, "replace", renamed_then_interrupted):
            with self.assertRaises(KeyboardInterrupt):  # passed on as it is: no "file not found" in its place
                scrub.scrub_file(draft)
            with self.assertRaises(KeyboardInterrupt):
                scrub.scrub_tree(root)
        self.assertEqual((draft.read_text(), names()), (HIDDEN, [".scrubbed", "BUG-1.md", "a"]))

    def test_a_finished_pass_spares_the_files_it_saw(self):  # the stamp was written, and nothing checked it was read
        root, (draft,) = self.tree("BUG-1.md")
        changed = max(draft.stat().st_mtime, draft.stat().st_ctime)
        stamp = root / ".scrubbed"
        stamp.write_text(str(changed + 2.5))  # the last pass started 2.5 s after the draft changed
        with mock.patch.object(scrub, "scrub_file") as read_again:
            scrub.scrub_tree(root)
        read_again.assert_not_called()
        stamp.write_text(str(changed + 1))  # within 2 s: the draft may have been written while that pass ran
        started = time.time()
        scrub.scrub_tree(root)
        self.assertEqual(draft.read_text(), HIDDEN)
        self.assertTrue(started <= float(stamp.read_text()) <= time.time())  # a finished pass stores its start time

    def test_a_pass_that_stopped_early_goes_on_after_the_file_it_reached(self):  # the cursor
        root = self.proj / "qa-out"
        clean, dirty = root / "café" / "BUG-1.md", root / "café" / "BUG-2.md"
        clean.parent.mkdir(parents=True)
        clean.write_text("nothing to hide\n")  # first in line and never rewritten: only the cursor gets past it
        dirty.write_text(BEARER)
        with c_locale():  # the stamp is UTF-8, whatever the system's locale
            scrub.scrub_tree(root, budget=0)  # one file, then out of time
            self.assertEqual((root / ".scrubbed").read_text(encoding="utf-8").partition(" ")[2], str(clean))
            scrub.scrub_tree(root, budget=0)
        self.assertEqual(dirty.read_text(), HIDDEN)

    def test_a_file_name_that_is_not_utf8_is_scrubbed_and_does_not_break_the_stamp(self):
        root = self.proj / "qa-out"
        odd = [root / "a" / (b"BUG-%d\xff.md" % n).decode("utf-8", "surrogateescape") for n in (1, 2)]
        odd[0].parent.mkdir(parents=True)
        for f in odd:
            f.write_text(BEARER)
        scrub.scrub_tree(root, budget=0)  # stopped after one: the stamp names a file no encoding can write
        self.assertIn(" ", (root / ".scrubbed").read_text(encoding="utf-8"))
        scrub.scrub_tree(root, budget=0)
        self.assertEqual([f.read_text() for f in odd], [HIDDEN, HIDDEN])

    def test_a_repro_spec_is_scrubbed_by_the_last_part_of_its_name(self):  # no test had a name with two dots
        root, (spec,) = self.tree(
            "repro/BUG-1.spec.ts", text="const t = 'eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.abcdefghijk';\n"
        )
        scrub.scrub_tree(root)
        self.assertEqual(spec.read_text(), "const t = '[REDACTED-JWT]';\n")

    def test_a_file_that_vanished_during_the_scan_does_not_hide_the_others(self):
        root, drafts = self.tree("BUG-1.md", "BUG-2.md", "BUG-3.md")
        real, gone = os.lstat, []

        def lstat(path, *args, **kw):
            if str(path).endswith(".md") and not gone:
                gone.append(Path(path))
                raise FileNotFoundError(path)  # deleted between the folder's listing and the look at it
            return real(path, *args, **kw)

        with mock.patch.object(os, "lstat", lstat):
            scrub.scrub_tree(root)
        self.assertEqual(
            sorted(f.name for f in drafts if f.read_text() == HIDDEN), sorted(f.name for f in drafts if f != gone[0])
        )

    def test_a_file_of_twenty_million_bytes_or_more_is_left_alone(self):  # the limit itself
        root, (log,) = self.tree("requests.log", text="")
        os.truncate(log, 20_000_000)
        with mock.patch.object(scrub, "scrub_file") as read:
            scrub.scrub_tree(root)
            read.assert_not_called()
            os.truncate(log, 19_999_999)
            scrub.scrub_tree(root)
        read.assert_called_once_with(log, None)


if __name__ == "__main__":
    unittest.main()
