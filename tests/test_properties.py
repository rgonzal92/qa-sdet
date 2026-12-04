"""Invariants the docs state, checked on generated inputs. Hypothesis is a dev dependency (`uv sync`): without it,
plain `python3 -m unittest` and the Python 3.12 runtime job skip the property classes. Under CI, Hypothesis loads its
derandomized `ci` profile; HYPOTHESIS_PROFILE=extended runs 2000 examples per property, =mutation is make mutation's."""

import os
import re
import string
import typing
import unittest

from support import load_hook

from qa_sdet import contracts, core, locators, report_blocks, results, scrub


class ContractsMatchCode(unittest.TestCase):
    """contracts.py describes the JSON types for the type checker; its literals must stay the runtime's values."""

    def test_each_literal_is_its_runtime_tuple(self):
        self.assertEqual(set(typing.get_args(contracts.Verdict)), set(results.VERDICT_ICON))
        self.assertEqual(set(typing.get_args(contracts.LocationStatus)), set(report_blocks.LOCATION_WORD))
        self.assertEqual(typing.get_args(contracts.AcStatus), results.AC_STATUSES)
        blocked = {"no cases", "repeated id", "BLOCKED", "NOT_RUN"}  # results.blocked_reasons' own
        lists = {*results.LOW, *results.MEDIUM, *results.CAVEATS, *results.UNCOUNTED}
        self.assertEqual(set(typing.get_args(contracts.ReasonKind)), lists | blocked)
        self.assertEqual(set(typing.get_args(contracts.WalkState)), {"saved", "missing", "unreadable"})


try:
    from hypothesis import HealthCheck, assume, given, settings
    from hypothesis import strategies as st
except ImportError:
    given = None

if given is None:

    class Properties(unittest.TestCase):
        @unittest.skip("Hypothesis is a dev dependency (uv sync); this run has the standard library only")
        def test_properties(self):
            pass

else:
    settings.register_profile("extended", max_examples=2000, deadline=None)
    # make mutation: the same examples for every mutant; mutmut's harness reruns a test method on new instances
    settings.register_profile(
        "mutation",
        max_examples=50,
        derandomize=True,
        deadline=None,
        suppress_health_check=[HealthCheck.differing_executors],
    )
    if os.environ.get("HYPOTHESIS_PROFILE"):
        settings.load_profile(os.environ["HYPOTHESIS_PROFILE"])

    TOKEN = st.text(string.ascii_letters + string.digits, min_size=20, max_size=40).filter(
        lambda t: any(c.isdigit() for c in t) and any(c.isalpha() for c in t)
    )
    AROUND = st.text(string.ascii_letters + string.digits + " .,;:-_/()[]", max_size=20)
    SECRET_FORMS = (  # what scrub.redact promises to remove (its docstrings and LITERAL_REDACTIONS)
        "Authorization: Bearer {}",
        "curl -H 'X-Api-Key: {}' https://qa.example.com",
        "Cookie: sid={}",
        "Bearer {}",
        "https://bob:{}@qa.example.com/x",
        "GET /x?access_token={}&page=2",
        "export API_KEY={}",
    )

    class Redaction(unittest.TestCase):
        @given(st.text())
        def test_redacting_twice_changes_nothing(
            self, text
        ):  # scrub_tree rescrubs files: a second pass must be a no-op
            once = scrub.redact(text)
            self.assertEqual(scrub.redact(once), once)

        @given(TOKEN, st.sampled_from(SECRET_FORMS), AROUND, AROUND)
        def test_a_planted_credential_never_survives(self, token, form, before, after):
            assume(token not in before + after)  # the token only where the form puts it
            text = f"{before} {form.format(token)} {after}"
            self.assertNotIn(token, scrub.redact(text))

        @given(TOKEN, TOKEN, TOKEN)
        def test_a_jwt_never_survives(self, header, body, signature):
            jwt = f"eyJ{header}.{body}.{signature}"
            self.assertNotIn(jwt, scrub.redact(f"token {jwt} end"))

    HOSTS = core.allowed_hosts({"allowedHosts": ["qa.example.com", "*.api.example.com", "localhost"]})
    URLS = st.builds(
        "".join,
        st.tuples(
            st.sampled_from(["http://", "https://", "HTTPS://", "ws://", "javascript://", "ftp://", "//", ""]),
            st.sampled_from(["", "user@", "u:p@", "qa.example.com@"]),
            st.sampled_from(
                [
                    "qa.example.com",
                    "sub.qa.example.com",
                    "QA.EXAMPLE.COM.",
                    "evilqa.example.com",
                    "v1.api.example.com",
                    "evil.com",
                    "localhost",
                    "127.0.0.1",
                    "[::1]",
                    "qa.example.com%2f.evil.com",
                ]
            ),
            st.sampled_from(["", ":8443", ":0"]),
            st.text("abc/?#@\\%.:=&", max_size=12),
        ),
    )

    class HostRulesMatchTheGuard(unittest.TestCase):
        """LibMirrorsGuard's hand-picked URLs, generated: lib's url_allowed (session-check, dispatch, api-probe) must
        decide as the guard's host_ok does, for http(s)."""

        guard = load_hook("guard_properties").guard_paths

        @given(URLS)
        def test_lib_and_guard_agree(self, url):
            want = self.guard.host_ok(url, HOSTS) and url.lower().startswith(("http://", "https://"))
            self.assertEqual(core.url_allowed(url, HOSTS), want)

    class TokenizerMatchesShlex(unittest.TestCase):
        """The guard's reader (guard.read_bash) splits a call into the words the shell passes on: on text with no
        `$`, backquote, operator, redirection, glob, brace or comment, its one segment's words are shlex.split's."""

        guard = load_hook("guard_tokenizer")
        PLAIN = st.text(string.ascii_letters + string.digits + " \t'\"\\-_./=:,@%+", max_size=40)

        @given(PLAIN)
        def test_words_are_shlex_split(self, text):
            import shlex

            try:
                want = shlex.split(text)
            except ValueError:  # an unclosed quote: the shell refuses the line
                assume(False)
            segs, _ = self.guard.read_bash(text)
            words = [w for s in segs for w in s.words]
            self.assertEqual(words, want, repr(text))

    class GuardProperties(unittest.TestCase):
        """Guard redesign TASK-004. The guard's sandbox (guard_support: HOME, the data folder, a pinned explorer run)
        is set for the class: the guard reads it on each call."""

        @classmethod
        def setUpClass(cls):
            import tempfile
            from pathlib import Path

            import guard_support as gs

            gs.use_env()
            cls.addClassCleanup(gs.restore_env)
            cls.gs = gs
            proj = Path(tempfile.mkdtemp(dir=gs.TMP))
            out = proj / "qa-out/T-9"
            for d in ("scratch", "evidence", "bugs", ".data"):
                (out / d).mkdir(parents=True, exist_ok=True)
            (out / "scratch/page.yml").write_text("x")
            (out / ".env").write_text("TOKEN=x")
            (proj / "src").mkdir()
            (proj / "src/a.txt").write_text("a")
            (out / "scratch/outlink").symlink_to(proj / "src/a.txt")
            gs.marker(proj, run_dir=str(out), slug="form", mode="ticket")
            cls.proj, cls.out = proj, out

        def ex(self, cmd):
            data = {
                "tool_name": "Bash",
                "tool_input": {"command": cmd},
                "cwd": str(self.proj),
                "agent_type": self.gs.EX,
            }
            return self.gs.call(data)

    def _inert(text, k):
        """Is position k of text in single quotes or a comment, where bash keeps a backslash and a newline as they
        are (so a continuation there changes what runs)?"""
        q, start, note, esc = None, True, False, False
        for c in text[:k]:
            if note:
                note = c != "\n"
            elif esc:
                esc, start = False, start and c == "\n"  # a continuation is nothing to bash
            elif c == "\\" and q != "'":
                esc = True
            elif c == "#" and q is None and start:
                note = True
            else:
                q = (None if c == q else q or c) if c in "'\"" and q in (None, c) else q
                start = q is None and c in " \t\n;&|()<>"
        return note or q == "'" or esc

    class GuardNonBypass(GuardProperties):
        """No hazard is approved in any nesting of the forms bash still runs it in, and each stays denied or held
        where the guard reads every form (gs.hazard_decisions), with a line continuation anywhere outside single
        quotes."""

        @given(st.data())
        def test_no_form_runs_a_hazard_unchecked(self, data):
            gs = self.gs
            cmd, who, anywhere = data.draw(st.sampled_from(gs.HAZARDS))
            forms = data.draw(st.lists(st.sampled_from(gs.FORMS), min_size=1, max_size=2))
            for form in forms:
                cmd = form.format(cmd)
            ks = [k for k in range(1, len(cmd)) if not _inert(cmd, k)]
            if ks and data.draw(st.booleans()):
                cmd = gs.continued(cmd, data.draw(st.sampled_from(ks)))
            unread = any(f in gs.UNREAD_FORMS for f in forms)
            self.assertIn(gs.hazard(cmd, who), gs.hazard_decisions(anywhere, unread), repr(cmd))

    BAD_LONGS = (  # real GNU long options (and prefixes GNU takes) that read, write, follow or run something
        "f fi file comp compress-program o output pre follow init to-file from-file ignore-file files0-from recursive "
        "dereference-recursive exclude-from null-data rawfile slurpfile arg args jsonargs set reference target-directory "
        "directories devices context-separator help version"
    ).split()

    ALLOWED_LONGS = {  # the long options rule 7's grammar names, by tool: a draw of one is no unknown flag
        "head": ("lines", "bytes", "quiet"),
        "tail": ("lines", "bytes", "quiet"),
        "wc": ("lines", "words", "bytes", "chars"),
        "grep": ("context", "max-count", "ignore-case", "count", "line-number", "regexp"),
        "date": ("utc", "rfc-email", "iso-8601", "date"),
        "rm": ("force", "recursive"),
        "mkdir": ("parents",),
        "cp": ("force", "no-clobber"),
        "mv": ("force", "no-clobber"),
        "tee": ("append",),
        "truncate": ("size", "no-create"),
    }

    class GuardApprovalSoundness(GuardProperties):
        """No approved command (rule 7's closed grammar) stays approved with a flag its grammar doesn't name, or a file
        that is a secret, a link, outside the run, a glob or an expansion."""

        def bases(self):
            f, o = f"'{self.out}/scratch/page.yml'", self.out
            snap = "playwright-cli -s=qa snapshot | "
            reads = {  # tool: (command with {} where a flag goes and {f} where the file goes, its allowed short letters)
                "head": ("head {} -n 5 {f}", "qv0123456789nc"),
                "tail": ("tail {} -n 5 {f}", "qv0123456789nc"),
                "wc": ("wc {} -l {f}", "lwcLm"),
                "cat": ("cat {} -n {f}", "n"),
                "grep": ("grep {} -C 2 Save {f}", "invcEFoqwxhHABCme"),
                "jq": ("jq {} . {f}", "rceSMsRn"),
                "sed": ("sed {} -n 3,5p {f}", "n"),
            }
            pipes = {
                "sort": (snap + "sort {} -u", "urnfbdiMcVhtk"),
                "uniq": (snap + "uniq {} -c", "cduizfsw"),
                "cut": (snap + "cut {} -c1-5", "scfd"),
                "tr": (snap + "tr {} -s ' '", "sdctC"),
                "date": ("date {} -u", "uRdI"),
                "pwd": ("pwd {}", "PL"),
                "ls": (f"ls {{}} -l '{o}/scratch'", "la1htrS"),
                "rm": (f"rm {{}} -f '{o}/scratch/gone.yml'", "frR"),
                "mkdir": (f"mkdir {{}} -p '{o}/scratch/d'", "p"),
                "cp": (f"cp {{}} -f {f} '{o}/evidence/a.yml'", "fn"),
                "mv": (f"mv {{}} -f {f} '{o}/evidence/b.yml'", "fn"),
                "tee": (f"echo x | tee {{}} -a '{o}/scratch/t.txt'", "a"),
                "truncate": (f"truncate {{}} -s 0 '{o}/scratch/t.txt'", "cs"),
                "sed -i": (f"sed -i {{}} 's/a/b/g' '{o}/scratch/t.txt'", "i"),
            }
            return f, reads, pipes

        def writes(self):
            """The explorer's write commands rule 7 approves on qa-out (#39), with {} where the written path goes."""
            return [
                "echo x > {}",
                "playwright-cli -s=qa snapshot --filename={}",
                "mkdir -p {}",
                "echo x | tee -a {}",
                "truncate -s 0 {}",
                "sed -i 's/a/b/' {}",
                f"cp '{self.out}/scratch/page.yml' {{}}",
                "rm -f {}",
            ]

        def test_the_bases_run_at_once(self):
            f, reads, pipes = self.bases()
            for tool, (cmd, _) in {**reads, **pipes}.items():
                with self.subTest(tool=tool):
                    self.assertEqual(self.ex(" ".join(cmd.replace("{}", "").split()).format(f=f)), "allow")

        @given(st.text(alphabet="0123456789,;p$/eqwrs! ", min_size=1, max_size=8))
        def test_sed_prints_a_line_or_a_range_and_nothing_else(self, script):
            """Rule 7 names one sed script: a line or a range printed (`3p`, `3,5p`); w, e, r, s and the rest are not."""
            f = self.bases()[0]
            want = "allow" if re.fullmatch(r"\d+(,\d+)?p", script) else None
            got = self.ex(f"sed -n '{script}' {f}")
            self.assertEqual(got, want, script) if want else self.assertNotEqual(got, "allow", script)

        @given(st.data())
        def test_an_unknown_flag_is_never_approved(self, data):
            f, reads, pipes = self.bases()
            tool = data.draw(st.sampled_from(sorted({**reads, **pipes})))
            cmd, allowed = {**reads, **pipes}[tool]
            bad = st.sampled_from([c for c in string.ascii_letters + string.digits if c not in allowed])
            bools = "".join(c for c in allowed if c not in "nctkdfswABCmeI0123456789")  # a flag with no value
            flag = data.draw(
                st.one_of(
                    bad.map(lambda c: "-" + c),
                    st.tuples(st.sampled_from(bools or "x"), bad).map(lambda t: "-" + "".join(t)),
                    st.sampled_from(BAD_LONGS).map(lambda w: "--" + w),
                    st.sampled_from(BAD_LONGS).map(lambda w: f"--{w}=x"),
                )
            )
            assume(flag[2:].split("=")[0] not in ALLOWED_LONGS.get(tool, ()))
            full = cmd.replace("{}", flag).format(f=f)
            self.assertNotEqual(self.ex(full), "allow", full)

        @given(st.data())
        def test_a_file_outside_the_run_is_never_approved(self, data):
            f, reads, _ = self.bases()
            tool = data.draw(st.sampled_from(sorted(reads)))
            o, p = self.out, self.proj
            bad = data.draw(
                st.sampled_from(
                    [
                        "~/.ssh/id_rsa",
                        "/etc/passwd",
                        f"'{p}/src/a.txt'",
                        "src/a.txt",
                        f"'{o}/scratch/outlink'",
                        f"'{o}/.env'",
                        "~+/x",
                        "~root/x",
                        f"'{o}/scratch/'*.yml",
                        f"'{o}/scratch/page.y'?l",
                        '"$HOME/x"',
                        f"'{o}/scratch'",
                        f"< '{o}/.env'",
                        f"< '{p}/src/a.txt'",
                    ]
                )
            )
            full = " ".join(reads[tool][0].replace("{}", "").split()).format(f=bad)
            self.assertNotEqual(self.ex(full), "allow", full)

        @given(st.data())
        def test_a_write_outside_qa_out_or_to_a_qa_mem_file_is_never_approved(self, data):
            """#39: the explorer writes anywhere in qa-out, live run or not, but never outside it, through a link out,
            or on a file qa-mem owns (a folder holding one, for rm)."""
            o, p = self.out, self.proj
            cmd = data.draw(st.sampled_from(self.writes()))
            inside = data.draw(st.sampled_from([f"'{o}/scratch/w.txt'", f"'{p}/qa-out/T-8/evidence/x.png'",
                                                f"'{p}/qa-out/notes.md'", f"'{o}/.data/notes.json'"]))  # fmt: skip
            self.assertEqual(self.ex(cmd.format(inside)), "allow", cmd.format(inside))
            bad = data.draw(
                st.sampled_from(
                    [
                        f"'{p}/src/a.txt'",
                        "src/x.txt",
                        "~/x.txt",
                        "/tmp/x.txt",
                        f"'{o}/scratch/outlink'",
                        f"'{o}/scratch/outlink/../x'",
                        f"'{p}/qa-out/../x.txt'",
                        f"'{o}/.data/run-form.json'",
                        f"'{o}/.data/plan.json'",
                        f"'{o}/.data/brief-form.md'",
                        f"'{o}/REPORT.md'",
                        f"'{o}/jira-comment-T-9.txt'",
                        f"'{p}/qa-out/.active'",
                        f"'{p}/qa-out/plugin-log.jsonl'",
                        f"'{o}/report.md'",  # a disk that folds case
                    ]
                )
            )
            self.assertNotEqual(self.ex(cmd.format(bad)), "allow", cmd.format(bad))

    OFF_HOSTS = ("https://evil.example/x", "//evil.example/p", "wss://evil.example/s", "http://10.0.0.1:8080/a")
    REACHES = (  # #40: a script reaches the network or navigates; {u} is the URL
        "fetch('{u}')",
        "new WebSocket('{u}')",
        "new EventSource('{u}')",
        "import('{u}')",
        "window.open('{u}')",
        "location.href = '{u}'",
        "location.assign('{u}')",
        "img.src = '{u}'",
        "a.href='{u}'",
        "el.setAttribute('href', '{u}')",
    )
    READS = (  # a URL only compared or in a selector
        "a.href === '{u}'",
        "a.href !== '{u}'",
        "a.href.startsWith('{u}')",
        "document.querySelector('a[href=\\'{u}\\']') !== null",
        "[...document.links].map(a => a.href).includes('{u}')",
    )

    class GuardBrowserProperties(GuardProperties):
        """#40's wider playwright-cli approvals: an eval URL counts only where the script reaches the network or
        navigates, an upload takes any non-secret file in qa-out/, and an unknown option before the verb gets no
        decision, never an approval."""

        def pw(self, cmd, explorer=True):
            data = {"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(self.proj)}
            return self.gs.call({**data, "agent_type": self.gs.EX if explorer else ""})

        @given(st.sampled_from(REACHES), st.sampled_from(READS), st.sampled_from(OFF_HOSTS), st.booleans())
        def test_an_eval_reaching_another_host_is_denied_and_a_read_of_one_passes(self, reach, read, url, explorer):
            both = f"{read.format(u=url)} && {reach.format(u=url)}"
            self.assertEqual(self.pw(f'playwright-cli -s=qa --raw eval "{both}"', explorer), "deny", both)
            self.assertEqual(self.pw(f'playwright-cli -s=qa --raw eval "{read.format(u=url)}"', explorer), "allow")

        @given(st.sampled_from(["upload {}", "drop e5 --path {}", "drop e5 --path={}"]), st.data())
        def test_an_upload_outside_qa_out_or_of_a_secret_is_never_approved(self, verb, data):
            o, p = self.out, self.proj
            bad = data.draw(
                st.sampled_from(
                    [
                        f"'{p}/src/a.txt'",
                        f"'{o}/scratch/outlink'",  # a link out of qa-out/
                        f"'{o}/.env'",
                        f"'{o}/scratch'",
                        "~/.ssh/id_rsa",
                        "/etc/passwd",
                        f"'{p}/qa-out'",
                    ]
                )
            )
            self.assertNotEqual(self.pw(f"playwright-cli -s=qa {verb.format(bad)}"), "allow", bad)
            good = data.draw(
                st.sampled_from([f"'{o}/scratch/page.yml'", f"'{o}/evidence/x.png'", f"'{p}/qa-out/a.csv'"])
            )
            self.assertEqual(self.pw(f"playwright-cli -s=qa {verb.format(good)}"), "allow", good)

        @given(st.from_regex(r"--?[a-z][a-z-]{0,12}(=[a-z0-9]{1,4})?", fullmatch=True), st.booleans())
        def test_an_unknown_option_before_the_verb_gets_no_decision(self, opt, explorer):
            g = self.gs.g
            name = opt.split("=", 1)[0]
            assume(name not in g.PW_VALUE_OPTS | g.PW_GLOBAL_FLAGS | {*g.PW_SOURCES, "--filename"})  # it writes a file
            self.assertIsNone(self.pw(f"playwright-cli -s=qa {opt} snapshot", explorer), opt)

    class ReadBashDifferential(unittest.TestCase):
        """The guard's reader and bash agree on printf's words: on lines of letters, quotes, backslashes, #, blanks
        and newlines, wherever read_bash reads one printf call, bash passes that printf the same words. bash runs
        with no PATH in an empty folder, and its letters spell no builtin, so it can run printf only."""

        guard = load_hook("guard_differential")
        LINE = st.text("abxyz09 \t'\"\\#\n", max_size=30)

        @given(LINE)
        @settings(deadline=None)
        def test_read_bash_and_bash_agree(self, text):
            import shutil
            import subprocess
            import tempfile

            cmd = "printf '%s\\0' a " + text
            segs, _ = self.guard.read_bash(self.guard.strip_continuations(cmd))
            assume(segs is not None and len(segs) == 1 and segs[0].name == "printf")
            bash = shutil.which("bash")
            assume(bash is not None)
            with tempfile.TemporaryDirectory() as empty:
                res = subprocess.run(
                    [bash, "--norc", "--noprofile", "-c", cmd], cwd=empty, env={"PATH": empty},
                    capture_output=True, text=True, timeout=10, check=False,
                )  # fmt: skip
            self.assertEqual(res.stdout.split("\0")[:-1], segs[0].words[2:], repr(cmd))

    class Normalisation(unittest.TestCase):
        """Routes and builds are DB keys: normalising a stored value again must give the same key."""

        @given(st.text())
        def test_norm_route_is_idempotent(self, route):
            once = core.norm_route(route)
            self.assertEqual(core.norm_route(once), once)

        @given(st.text())
        def test_norm_build_is_idempotent(self, build):
            once = core.norm_build(build)
            self.assertEqual(core.norm_build(once), once)

    class FramedLocators(unittest.TestCase):
        """A crawl saves a locator behind its frame; the card finds the code map's row for it by taking the frame off."""

        @given(st.text().filter(lambda css: locators.FRAME_MARK not in css), st.integers(0, 4))
        def test_any_css_comes_back_out_of_its_frame(self, css, n):
            self.assertEqual(locators.frame_tail(locators.in_frame(css, locators.frame_prefix(n), True)), css)

    RANK = {"FAIL": 0, "BLOCKED": 1, "PASS WITH NOTES": 2, "PASS": 3}  # worst first
    WORSE = {"PASS": ("QUESTION", "NOT_RUN", "BLOCKED", "FAIL"), "QUESTION": ("NOT_RUN", "BLOCKED", "FAIL")}

    def one_ticket(statuses, n_acs):
        """One ticket with n_acs ACs and a case per status, every AC covered: no bugs, no questions, no runs."""
        ticket = {"key": "PROJ-1", "acs": [{"id": f"AC-{i + 1}", "text": "x"} for i in range(n_acs)]}
        cases = [
            {"id": f"TC-{i + 1}", "ticket": "PROJ-1", "ac": f"AC-{i % n_acs + 1}", "route": "/form", "status": s}
            for i, s in enumerate(statuses)
        ]
        return ticket, cases

    STATUSES = st.lists(st.sampled_from(core.CASE_STATUSES), min_size=1, max_size=8)

    class VerdictRules(unittest.TestCase):
        """docs/GUIDE.md "Reading REPORT.md", verdict per ticket, first match wins."""

        @given(STATUSES, st.integers(1, 4))
        def test_the_first_matching_rule_decides(self, statuses, n_acs):
            n_acs = min(n_acs, len(statuses))
            ticket, cases = one_ticket(statuses, n_acs)
            v, _ = results.verdict(ticket, cases, [])
            if "FAIL" in statuses:
                self.assertEqual(v, "FAIL")
            elif {"BLOCKED", "NOT_RUN"} & set(statuses):
                self.assertEqual(v, "BLOCKED")
            elif "QUESTION" in statuses:
                self.assertEqual(v, "PASS WITH NOTES")
            else:
                self.assertEqual(v, "PASS")

        @given(STATUSES, st.integers(1, 4), st.data())
        def test_a_worse_case_result_never_improves_the_verdict(self, statuses, n_acs, data):
            n_acs = min(n_acs, len(statuses))
            better = [i for i, s in enumerate(statuses) if s in WORSE]
            if not better:
                return
            i = data.draw(st.sampled_from(better))
            worse = [*statuses[:i], data.draw(st.sampled_from(WORSE[statuses[i]])), *statuses[i + 1 :]]
            before, _ = results.verdict(*one_ticket(statuses, n_acs), [])
            after, _ = results.verdict(*one_ticket(worse, n_acs), [])
            self.assertLessEqual(RANK[after], RANK[before], (statuses, worse))
