"""The guard's reading of brace lists, its errors and the paths a call may compute (found in two security reviews of
0.8.0): a brace list is never expanded. The explorer is refused any word that may brace-expand; the main session is
asked when such a call names a guarded area (quotes and backslashes aside), when a list word holds a glob, `..`, `$` or
`~` or starts with its list, or when it runs in or above a guarded folder. An error in the Bash checks denies the call;
the data folder's name is matched by prefix only where the text can really rewrite a path."""

import contextlib
import io
import json
import shutil
import sys
import time
import unittest
from unittest import mock

from guard_support import (
    EX,
    HOME,
    PROJ,
    RUN,
    Case,
    D,
    decision,
    g,
    gb,
    gp,
    home,
    marker,
    project,
    restore_env,
    use_env,
)

setUpModule, tearDownModule = use_env, restore_env  # this module's tests run in the guard's sandbox
gs = gb.guard_shell

SIB = "~/.local/share/qa-sdet-projects"  # the project homes' default folder: the data folder's name is its prefix
EXPLORER = {"agent_type": EX}
SHARE = HOME / ".local/share"


def words(cmd):
    return gs.brace_scan(cmd)[0]


class Detector(unittest.TestCase):
    """guard_shell.brace_scan: the words that may brace-expand, read wider than bash reads them."""

    def test_the_shapes_bash_could_expand_count(self):
        for cmd in (
            "cat {a,b}",
            "cat x{1..3}",
            "cat x{a..c}",
            "cat {a},b}",  # bash: `a}` and `b`
            "cat qa-out/{a},../.env,../b}",
            "rm -rf x/{a,${y},b}",
            "rm -rf x/{a,$((1)),b}",
            "rm -rf x/{a,$(true),b}",
            "rm -rf x/{a,$(echo a b),b}",  # a space inside $(…) ends no word
            "rm -rf x/{a,`echo a b`,b}",
            "rm -rf x/{a,$'\\'',b}",  # in $'…' an escaped quote ends nothing
            "rm -rf qa-sde{t,<(true)}",  # nor does a process substitution's <
            ': "$(echo "\'")" ; rm -rf qa-sde{t,x} ; : "\'"',  # quotes inside "$(…)" are its own
            "upload p{+12..12}",
            "upload p{01..03}",
            "ls x{,}",
            "a=1; ls {a,b}",
            "echo 'x' {a,b}",
            'echo "x" {a,b}',
            "echo \\$'x\\' {a,b} 'y'",  # an escaped $ opens no $'…': the quote ends at the next '
        ):
            with self.subTest(cmd=cmd):
                self.assertTrue(words(cmd), cmd)

    def test_quoted_escaped_or_listless_braces_do_not(self):
        for cmd in (
            "cat '{a,b}'",
            'cat "{a,b}"',
            "cat a\\{1,2\\}.txt",
            "cat {}",
            "cat {a}",
            "find . -exec rm {} +",
            "echo ${VAR:-x}",
            "echo ${VAR}",
            "cat {a,b",  # no closing brace
            "cat a,b}",
            "jq '{a: .b, c: .d}' x.json",
            "awk -F, '{print $1, $2}' x",
            'curl -d \'{"a":1,"b":2}\' https://x',
            "echo $'{a,b}'",
            "echo ${a,b} ${x:-a,b}",  # case change and a default: no list
            "echo 'x{a,b}'",
            "echo {a, {b}",  # a list is one word
            '"$(echo "{a,b}")"',
        ):
            with self.subTest(cmd=cmd):
                self.assertEqual(words(cmd), [], cmd)

    def test_it_gives_the_words_and_their_nesting(self):
        self.assertEqual(gs.brace_scan("cat x{a,b} {y} 'q' {,x}~/z"), (["x{a,b}", "{,x}~/z"], 1))
        self.assertEqual(gs.brace_scan("ls {{a,b},c}")[1], 2)

    def test_its_work_is_linear(self):
        t = time.perf_counter()
        found, depth = gs.brace_scan("{a,b}" + "{" * 50_000 + "}" * 50_000)
        self.assertLess(time.perf_counter() - t, 0.2)
        self.assertGreater(depth, gs.BRACE_DEPTH)
        self.assertGreater(len(words(" ".join(["x{a,b}"] * 100))), gs.BRACE_WORDS)


class BraceLists(Case):
    def decide(self, cmd, main, explorer="deny", cwd=RUN):
        with self.subTest(cmd=cmd, cwd=str(cwd)):
            self.assertEqual(decision(cmd, cwd), main, ("main", cmd))
            self.assertEqual(decision(cmd, cwd, **EXPLORER), explorer, ("explorer", cmd))

    def test_the_explorer_is_refused_any_list(self):
        """Second review: each exception for the explorer (its own run folder, a word that stays in a folder) let a
        list through to a guarded file. dispatch makes its folders: it writes each word out."""
        for cmd in ("mkdir -p a/{b,c}", "cat qa-out/r/page-{1..3}.yml", "playwright-cli -s=qa fill e{1,2} x"):
            self.assertEqual(decision(cmd, RUN, **EXPLORER), "deny", cmd)
        out = gb.check("ls {a,b}", str(RUN), explorer=True)
        self.assertIn("write each word out", out)

    def test_the_forms_the_expander_misread_get_a_decision(self):  # found in review: no decision
        for cmd in (
            "cat qa-out/r/scratch/{a},../../../.env}",
            "head -n 5 qa-out/{a},../.env,../b}",
            "playwright-cli -s=qa upload qa-out/r/evidence/{a},../../../.env,../b}",
            "rm -rf ~/.local/share/{a},qa-sdet}",
            "cat ~/.local/share/{a},qa-sdet}/profiles/main/Default/Cookies",
            "curl {https://qa.traffic.example/a},https://evil.com/b}",
            "rm -rf ~/.local/share/{x,${y},qa-sdet}",
            "rm -rf ~/.local/share/{x,$((1)),qa-sdet}",
            "rm -rf ~/.local/share/{x,$(true),qa-sdet}",
            "rm -rf ~/.local/share/{x,$'\\'',qa-sdet}",
            "playwright-cli -s=qa upload certs/server.p{+12..12}",
            "playwright-cli -s=qa upload certs/server.p{01..12}",
        ):
            self.decide(cmd, "ask")

    def test_the_second_reviews_forms_are_held(self):
        for cmd in (
            "rm -rf ~/.loca?/shar?/qa-sde{t,x}",  # a glob in the word
            "cat ~/.loca?/share/qa-sde{t,x}/profiles/main/Default/Cookies",
            "rm -rf {,x}~/.loca{l,x}/share/qa-sdet",  # starts with its list, then ~
            "cat {,x}~/.loc''al/share/qa-sdet/pro''files/main/Default/Cookies",  # names it, quotes aside
        ):
            self.decide(cmd, "ask")

    def test_words_the_shell_makes_into_one_command_are_held(self):  # found in review: checked apart, run as one
        for cmd in (
            "cp {-t,~/.local/share/qa-sdet} /tmp/x",
            "sort {-o,~/.local/share/qa-sdet/app.db} /tmp/x",
            "tar -xf /tmp/x.tar {-C,~/.local/share/qa-sdet}",
            "playwright-cli -s=qa {goto,https://evil.com}",
        ):
            self.decide(cmd, "ask")

    def test_no_word_cap_to_get_past(self):  # found in review: a 71-item list passed the 64-word cap
        many = ",".join(["t", *(f"x{i}" for i in range(70))])
        deep = HOME / "a/b"
        deep.mkdir(parents=True, exist_ok=True)
        for cmd, cwd in (
            (f"cd ~/.local && rm -rf share/qa-sde{{{many}}}", RUN),
            (f"rm -rf ~/.local/shar{{{many.replace('t', 'e', 1)}}}/qa-sdet", RUN),
            (f"rm -rf ../../.local/share/qa-sde{{{many}}}", deep),
            ("rm -rf ~/.local/share/qa-sd{" + ",".join("e123456789") + "}{" + ",".join("t1234567") + "}", RUN),
        ):
            self.decide(cmd, "ask", cwd=cwd)

    def test_a_path_the_list_builds_from_pieces_is_held(self):
        """No piece names the data folder in full: but a folder of its path is named (`.local`, `qa-sdet`), a word of
        the list climbs (`..`, or `.` items that make one), starts with its list or comes from a variable, or the call
        runs in or above a guarded folder."""
        (HOME / "a/b").mkdir(parents=True, exist_ok=True)
        (D / "logs").mkdir(exist_ok=True)
        for cmd, cwd in (
            (f"rm -rf {str(HOME)[:4]}{{{str(HOME)[4:5]},x}}{str(HOME)[5:]}/.local/share/qa-sdet", RUN),
            ("rm -rf /h{o,x}me/u/.l{o,x}cal/share/qa-sdet", RUN),  # its last folder named
            ("cd ~ && rm -rf .loca{l,x}/share/qa-sdet", RUN),  # runs in HOME: above the data folder
            ("rm -rf .loca{l,x}/share/qa-sdet", HOME),
            ("cd .. && cd .. && rm -rf .loca{l,x}/share/qa-sdet", HOME / "a/b"),
            ("rm -rf qa-sde{t,x}", SHARE),
            ("cat x/{a,../../../../../.local/share/qa-sdet/app.db}", RUN),
            ("rm -rf x/{.,a}{.,b}/y", RUN),  # `..` made of two lists
            ("rm -rf x/.{,x}.y/z", RUN),
            ("cat {~,x}/.local/share/qa-sdet/app.db", RUN),
            ("cat {/,x}tmp/x", RUN),  # starts with its list
            ("cat x/{a,$P}", RUN),
            ("cd $P && rm -rf qa-sde{t,x}", RUN),  # a folder from $VAR: where it runs is unknown
            ("rm -rf $(printf %s ~/.lo; echo cal)/share/qa-sde{t,x}", RUN),
            ("rm -rf `printf %s ~/.lo; echo cal`/share/qa-sde{t,x}", RUN),
            ("for f in {..,x}/{..,x}/.local/share/qa-sdet; do rm -rf $f; done", HOME / "a/b"),
            ("cat x/*{a,b}", RUN),
            ("cat x/{a,../../y}", RUN),  # each of these is held by one rule alone: a way up
            ("cat x/{a,.''./y}", RUN),  # quotes aside
            ("cmd --dir={~,x}/z", RUN),  # ~
            ("cat x{a,<(true)}", RUN),  # a process substitution
            ("cat {a,b}x", RUN),  # starts with its list
            ("ls /x{a,b}/.local/bin", RUN),  # a folder of the data folder's path by name
            ("cat x/{a,b} ~/.loc''al/share/qa-sdet/app.db", RUN),  # names it, quotes aside
            ("ls x{a,b}", HOME),  # runs above the data folder
            ("ls x{a,b}", D / "logs"),  # runs in a folder of it (below no profile)
            ("cat ../x{a,b}", RUN),  # a way up before the list
            ("cat .''./x{a,b}", RUN),  # quotes aside
            ("cat x/{a,b} ~/.loc''al/bin", RUN),  # above the data folder, quotes aside
        ):
            self.decide(cmd, "ask", cwd=cwd)

    def test_a_list_inside_a_command_string_or_heredoc_is_read_too(self):
        for cmd in (
            "bash -c 'rm -rf ~/.local/share/{a,qa-sdet}'",
            "eval 'rm -rf ~/.local/share/{a,qa-sdet}'",
            "echo $(ls ~/.local/share/{a,qa-sdet})",
        ):
            self.decide(cmd, "ask")
        self.assertEqual(decision("bash <<'E'\nrm -rf ~/.local/share/{a,qa-sdet}\nE"), "ask")
        # bash keeps `'"'` inside "${…}" as its own quotes, the scan doesn't: a list after it is read wide
        self.decide('rm -rf "${x#\'"\'}" ~/.local/share/{a,qa-sdet}', "ask")

    def test_a_list_in_the_program_or_a_wrappers_words_is_held(self):  # third review: env -u ate the list
        for cmd in (
            "env -u p{x,laywright-cli} -s=qa cookie-list",
            "env -u a{x,cli} jira workitem create --summary x",
            "env -u q{x,a-mem} forget findings",
            "sudo -u {a,b} ls",
            "nice -n {1,2} ls",
            "timeout {1,2} ls",
            "pl{x,aywright-cli} -s=qa snapshot",
            "X={a,b} ls",
            "X={a,b}",  # no program at all
            "{python3,-c} 'print(1)'",  # was: no decision (third review: the program from a list)
        ):
            self.decide(cmd, "ask")
        self.decide("ls x/{a,b}", None)  # an argument of the program: read as before
        self.decide("env FOO=1 ls x/{a,b}", None)

    def test_a_list_after_a_comment_is_read(self):  # second review: an apostrophe in a comment hid the list
        for cmd in (
            "# don't\nplaywright-cli -s=qa {goto,https://evil.com}",
            "# don't\nplaywright-cli -s=qa cookie-{list,list}",
        ):
            self.decide(cmd, "ask")

    def test_a_guarded_tool_with_a_list_is_held(self):
        """`cookie-{list,list}` is `cookie-list` twice to the shell and no refused verb to the guard: never no decision
        (found live, a call with no decision runs unprompted where an allow rule covers the command)."""
        for cmd in (
            "playwright-cli -s=qa cookie-{list,list}",
            "playwright-cli -s=qa click e{1..3}",
            "qa-mem card /zones/{1,2}",
        ):
            self.decide(cmd, "ask")
        self.decide("acli jira workitem {view,create} X-1", "deny")  # as written, `{view,create}` is no read
        for cmd in (
            "curl https://qa.traffic.example{.evil.com,}/x",
            "curl https://{a,b}.qa.traffic.example/x",
            "curl https://qa.traffic.exam{ple,ple.evil.com}/x",
        ):
            self.decide(cmd, "ask")

    def test_plain_brace_use_that_names_nothing_guarded_passes_the_main_session(self):
        for cmd in (
            "mkdir -p a/{b,c}",
            "make -j{4,8}",
            "ls /{usr,opt}/bin",
            "cp x.{png,bak}",
            "cp file{,.bak}",
            "ls src/{a,b}/x.py",
            "grep 'tab.active' x/{a,b}",  # .active is the marker as a path's name, not inside a word
            "grep -r project x/{a,b}",
            "cat qa-out/r/page-{1..3}.yml",
        ):
            self.decide(cmd, None)
        for cmd in (  # no list: nothing changes for anyone
            "jq '{a: .b, c: .d}' x.json",
            "awk -F, '{print $1, $2}' x.csv",
            "echo ${VAR:-x}",
            "find . -name '*.tmp' -exec rm {} +",
        ):
            self.decide(cmd, None, None)
        self.assertIsNone(decision('curl -d \'{"a":1,"b":2}\' https://qa.traffic.example/api', RUN))

    def test_a_list_that_reaches_a_guarded_folder_through_a_link_is_held(self):
        """0.9.0 wrote each word out and resolved it: a link to the data folder was denied. Each list read as a glob
        (`*` or `.*`), a match whose real place is guarded holds the call."""
        proj = project()
        hidden = project()  # its one link has a dot name: a glob's * finds no dot name, .* does
        (hidden / "h").mkdir()
        (hidden / "h/.dd").symlink_to(D)
        self.decide("rm -rf h/{.dd,x}/app.db", "ask", cwd=hidden)
        marked = project()  # a link to a home's run marker
        (marked / "p").mkdir()
        (marked / "p/mk").symlink_to(gp.project_home(str(RUN)) + "/.active")
        self.decide("rm -f p/{mk,x}", "ask", cwd=marked)
        for link in ("dd", "a/dd", ".dd"):
            (proj / link).parent.mkdir(exist_ok=True)
            (proj / link).symlink_to(D)
        for cmd in (
            f"rm -rf {proj}/{{dd,x}}/app.db",
            f"rm -rf {proj}/{{a,b}}/dd/app.db",
            f"rm -rf {proj}/{{.dd,x}}/app.db",
            "rm -rf a/{dd,x}/app.db",
        ):
            self.decide(cmd, "ask", cwd=proj)
        bare = project()  # no link in it: an item with a / is a path of its own, and a glob's * crosses no /
        (bare / "q/a").mkdir(parents=True)
        (bare / "q/a/dd").symlink_to(D)
        for cmd in ("rm -rf q/{a/dd,x}/app.db", "cp -r src/{a/b,c} /tmp/d"):
            self.decide(cmd, "ask", cwd=bare)
        self.decide("rm -rf src/{a,b}/x", None, cwd=proj)
        parts = str(D).split("/")  # its folders' names cut by lists: only the globs find it
        for k in (-1, -3, -4):
            parts[k] = parts[k][:1] + "{" + parts[k][1:2] + ",x}" + parts[k][2:]
        self.decide("rm -rf " + "/".join(parts), "ask")
        self.decide(f"ls {proj}/{{a,b}}{{c,d}}{{e,f}}{{g,h}}", "ask", cwd=proj)  # past 3 lists in a word: not read
        many = project()
        for k in range(201):
            (many / f"f{k}").touch()
        self.decide("cat {f1,f2}", "ask", cwd=many)  # past 200 matches: not all read

    def test_a_list_that_makes_home_or_a_folder_above_it_is_held(self):  # found in audit
        """`rm -rf <home>{,x}` removes HOME and the data folder in it, as `rm -rf <home>` (denied) does: its glob
        matched only folders between HOME and the data folder, never HOME or one above it."""
        top = "/" + HOME.parts[1]
        for cmd in (
            f"rm -rf {HOME}{{,x}}",
            f"rm -rf {str(HOME)[:-1]}{{{str(HOME)[-1]},x}}",
            f"rm -rf {HOME.parent}/{{{HOME.name},x}}",
            f"rm -rf /{{{top[1:]},x}}",
        ):
            self.decide(cmd, "ask")
        self.decide(f"ls {HOME.parent}/{{{HOME.name},x}}/src", None)  # a folder inside HOME: as before

    def test_the_marker_names_count_as_a_paths_name(self):
        for cmd in ("rm x/{a,b}/.active", "rm {a,b} .project", "cat x/{.active,y}"):
            self.decide(cmd, "ask")


class BoundedWork(Case):
    """An error or a long parse never means no decision: found in review, a 4301-digit range crashed the expander, and
    9000 nested braces, a 60k-character call and a fan of `cd a || cd b` ran past the hook's time."""

    def timed(self, cmd, cwd=RUN):
        t = time.perf_counter()
        out = decision(cmd, cwd), decision(cmd, cwd, **EXPLORER)
        return out, time.perf_counter() - t

    def test_a_huge_range_decides_at_once(self):
        (main, ex), took = self.timed("cd ~/.local/share && rm -rf qa-sdet x{1.." + "9" * 4301 + "}")
        self.assertIn(main, ("deny", "ask"))
        self.assertEqual(ex, "deny")
        self.assertLess(took, 0.5)

    def test_deep_nesting_decides_at_once(self):
        (main, ex), took = self.timed("cd ~/.local/share && rm -rf qa-sdet {a,b}" + "{" * 9000 + "}" * 9000)
        self.assertIn(main, ("deny", "ask"))
        self.assertEqual(ex, "deny")
        self.assertLess(took, 0.5)

    def test_a_long_command_with_a_list_decides_at_once(self):
        cmd = "rm -rf ~/.local/share/x{" + ",".join(map(str, range(64))) + "} " + " ".join(f"w{i}" for i in range(1500))
        (main, ex), took = self.timed(cmd)
        self.assertEqual((main, ex), ("ask", "deny"))
        self.assertLess(took, 0.5)

    def test_the_second_reviews_slow_calls_decide_at_once(self):
        vi = "rm -rf ~/.local/share/qa-sdet; : " + "vi -x/" * 10_000  # 60k characters
        (main, ex), took = self.timed(vi)
        self.assertEqual((main, ex), ("deny", "deny"))
        self.assertLess(took, 1)
        (main, ex), took = self.timed("rm -rf .loca{l,x}/share/qa-sdet " + "a" * 60_000, HOME)
        self.assertEqual((main, ex), ("ask", "deny"))
        self.assertLess(took, 1)
        fan = "cd a || cd b; " * 16 + "rm -rf ~/.local/share/qa-sdet"  # 2^16 folders: 23 s on 0.9.0
        (main, ex), took = self.timed(fan)
        self.assertEqual((main, ex), ("deny", "deny"))
        self.assertLess(took, 1)
        # a and b are missing: each cd may also leave the shell where it was, so a round makes 4 folders of one
        self.assertEqual(self.timed("cd a || cd b; " * 3 + "ls")[0], ("deny", "deny"))  # 64 folders: past the cap
        self.assertEqual(self.timed("cd a || cd b; " * 2 + "ls")[0], (None, None))  # 16: read
        (main, ex), took = self.timed("cat x/{a,b} " + "a" * 60_000)  # the names of a long call are read at once
        self.assertEqual((main, ex), (None, "deny"))
        self.assertLess(took, 1)

    def test_a_call_too_long_to_check_is_denied_before_any_reading(self):
        long = "echo " + "a" * 100_001
        with mock.patch.object(gb, "Ctx", wraps=gb.Ctx) as ctx:
            self.assertEqual(decision(long), "deny")
        ctx.assert_not_called()

    def test_past_the_budget_a_call_is_held_whatever_it_names(self):
        """No real command nests braces 17 deep or holds 65 words with lists: past either the call is held."""
        for cmd in ("ls " + "{" * 17 + "a,b" + "}" * 17, "ls " + " ".join(["x{a,b}"] * 65)):
            with self.subTest(cmd=cmd[:40]):
                self.assertEqual(decision(cmd), "ask")
                self.assertEqual(decision(cmd, **EXPLORER), "deny")

    def test_an_error_in_the_bash_checks_denies_the_call(self):
        def run(data):
            out = io.StringIO()
            with (
                mock.patch.object(gb, "check", side_effect=RuntimeError("x")),
                mock.patch.object(sys, "stdin", io.StringIO(json.dumps(data))),
                contextlib.redirect_stdout(out),
            ):
                g.main()
            return json.loads(out.getvalue() or "{}").get("hookSpecificOutput", {}).get("permissionDecision")

        for cmd in ("ls", "echo hi", "git status"):
            self.assertEqual(run({"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(PROJ)}), "deny")


class HiddenCommands(Case):
    """Pre-existing forms the second review found the guard misread: each is denied as the plain command is."""

    def test_the_command_each_hides_is_read(self):
        for cmd, cwd in (
            ("cat <<E\n$(rm -rf ~/.local/share/qa-sdet)\nE", RUN),  # an unquoted heredoc runs its $(…)
            ("cat <<E\n`rm -rf ~/.local/share/qa-sdet`\nE", RUN),
            ("cat <<E\n'$(rm -rf ~/.local/share/qa-sdet)'\nE", RUN),  # a quote in its text quotes nothing
            ("echo $'\\'' ; rm -rf ~/.local/share/qa-sdet ; echo \\'", RUN),  # $'\'' is one quote, it ends nothing
            ("echo $'\\'' ; rm -rf qa-sdet ; echo \\'", SHARE),  # naming nothing guarded: read as bash reads it
            ("cat 0<<E\n'\nE\nrm -rf ~/.local/share/qa-sdet #'", RUN),  # a heredoc on fd 0
            ("eval eval eval eval eval eval rm -rf ~/.local/share/qa-sdet", RUN),
            ("cd ~/.local/share; eval eval eval eval eval eval rm -rf qa-sdet", RUN),  # past 4 levels: denied
            ("trap 'rm -rf qa-sdet' EXIT", SHARE),  # trap's text is a command
            ("cd ~/.local/share; trap 'rm -rf qa-sdet' EXIT", RUN),
            ("cd ~/.local; eval cd share; rm -rf qa-sdet", RUN),  # eval's cd moves the call
        ):
            with self.subTest(cmd=cmd):
                self.assertEqual((decision(cmd, cwd), decision(cmd, cwd, **EXPLORER)), ("deny", "deny"))
        self.assertIsNone(decision("cat <<'E'\n$(rm -rf ~/.local/share/qa-sdet)\nE"))  # a quoted one runs nothing
        self.assertEqual(decision("echo $'it\\'s' > /dev/null"), None)

    def test_a_heredoc_the_guard_cant_line_up_is_denied(self):  # third review: bash read these as heredocs
        body = "<<E\n'\nE\nrm -rf ~/.local/share/qa-sdet #'"
        for head in ("sha256", "(", "echo $", "cat a1", "cat 0"):
            cmd = head + body
            with self.subTest(cmd=cmd):
                self.assertEqual((decision(cmd), decision(cmd, **EXPLORER)), ("deny", "deny"))
        self.assertIsNone(decision("cat <<E\nx\nE"))  # a heredoc lined up: its text is text
        self.assertIsNone(decision("cat <<<x"))  # a here-string
        self.assertNotEqual(decision("cat a1<<<x", **EXPLORER), "deny")  # after a digit too: no heredoc
        self.assertEqual(decision("cat a1<<E\nx\nE", **EXPLORER), "deny")  # the explorer's, guarded or not

    def test_quotes_inside_a_substitution_in_double_quotes_are_its_own(self):  # found in audit: the newline stayed text
        """In `"$(echo "'")"` and "`echo '"'`" the quotes in the substitution are bash's own context. Read as the
        outer ones, they left the next line inside a quote: no `;`, so `rm -rf <data>` was an argument of echo."""
        rm = "rm -rf ~/.local/share/qa-sdet"
        for head in (
            'echo "$(echo "$(echo "\'")")"',
            'echo "$(echo "\'")"',
            'echo "$(echo \'"\')"',
            'echo "`echo \'"\'`"',
            'echo "$(echo "x" \'"\')"',
        ):
            for cmd in (f"{head}\n{rm}", f"{head}\necho x\n{rm}"):
                with self.subTest(cmd=cmd):
                    self.assertEqual((decision(cmd), decision(cmd, **EXPLORER)), ("deny", "deny"))
        self.assertIsNone(decision('echo "$(echo hi)"\necho x'))

    def test_a_hash_inside_a_substitution_comments_out_nothing_after_it(self):  # found in audit: approved, then rm ran
        """Inside backticks and `$((…))` a `#` is no comment that reaches the end of the line: bash ends it at the
        closing backtick, and reads none in arithmetic. Read as one, `playwright-cli … `echo # `; rm -rf <data>` was
        approved and the shell ran the rm."""
        rm = "rm -rf ~/.local/share/qa-sdet"
        for head in (
            "playwright-cli -s=qa snapshot `echo # `",
            "qa-mem keys `echo # `",
            "echo `echo # `",
            "echo $(( 2 # 1 ))",
        ):
            for cmd in (f"{head}; {rm}", f"{head} && {rm}", f"{head}\n{rm}\n)"):
                with self.subTest(cmd=cmd):
                    self.assertEqual((decision(cmd), decision(cmd, **EXPLORER)), ("deny", "deny"))
        cmd = "playwright-cli -s=qa snapshot `echo hi` # rm -rf x"
        self.assertIsNone(decision(cmd))  # a comment after the substitution is one: nothing to read in it

    def test_a_shift_is_no_heredoc(self):  # found in audit: the lines after `$((x<<EOF))` were read as its text
        """In `$((x<<EOF))`, `$[x<<EOF]` and `${x:-a<<EOF}` the `<<` is no heredoc: bash runs the next lines."""
        for head in ("echo $((x<<EOF))", "echo $(( x <<EOF ))", "echo $[x<<EOF]", "echo ${x:-a<<EOF}"):
            cmd = head + "\nrm -rf ~/.local/share/qa-sdet\nEOF"
            with self.subTest(cmd=cmd):
                self.assertEqual((decision(cmd), decision(cmd, **EXPLORER)), ("deny", "deny"))
        self.assertIsNone(decision("echo $((1+2)) <<EOF\nrm -rf ~/.local/share/qa-sdet\nEOF"))  # a heredoc after it

    def test_lists_the_scan_missed_are_held(self):
        for cmd in ("rm -rf qa-sde{t,<(true)}", ': "$(echo "\'")" ; rm -rf qa-sde{t,x} ; : "\'"'):
            with self.subTest(cmd=cmd):
                self.assertEqual((decision(cmd, SHARE), decision(cmd, SHARE, **EXPLORER)), ("ask", "deny"))


class ComputedPaths(Case):
    """mentions_data_dir matches the data folder by prefix only where the text can rewrite a path: so a path in a
    project home (~/.local/share/qa-sdet-projects/…) is not the data folder, unless the call may cut it to one."""

    def test_the_forms_that_rewrite_a_path_count(self):
        for text in (
            f"P={SIB}; rm -rf ${{P%-projects}}",
            f"P={SIB}; rm -rf ${{P:0:20}}",
            f"P={SIB}; rm -rf ${{P/-projects/}}",
            f"P={SIB}; rm -rf ${{P#x}}",
            f"P={SIB}; rm -rf ${{P^^}}",
            f"P={SIB}; rm -rf ${{P,,}}",
            f"P={SIB}; rm -rf ${{P@Q}}",
            f"P={SIB}; rm -rf ${{!Q}}",
            f"rm -rf {SIB}/../qa-sdet",
            f"rm -rf {SIB}/.''./qa-sdet",  # quotes aside
            f"rm -rf $(echo {SIB} | cut -c1-20)",
            f"rm -rf `echo {SIB}`",
            f"rm -rf $'{SIB}'",
            f"echo {SIB} | xargs -I{{}} rm -rf {{}}",
            f"echo {SIB} | xargs rm -rf",
            f"echo {SIB} | xargs -n1 -I x rm -rf x",
            f"echo {SIB} | xargs -E ls rm -rf",  # -E's value is no program: rm runs
            f"echo {SIB} | xargs -d , ls",  # an option with a value: read wide
            f"echo {SIB} | xargs ls/rm -rf",  # the program is ls/rm, not ls
            f"parallel rm -rf ::: {SIB}",
            f"eval rm -rf {SIB}",
            f"exec rm -rf {SIB}",
            f"source x.sh {SIB}",
            f"cd /tmp; . x.sh {SIB}",
            f"python3 -c 'import shutil; shutil.rmtree(\"{SIB}\"[:-9])'",
            f"pyth''on3 -c 'print(\"{SIB}\"[:-9])'",
            f"pypy3 -c 'print(\"{SIB}\"[:-9])'",
            f"nodejs -e 'console.log(\"{SIB}\".slice(0,-9))'",
            f"node -e 'x(\"{SIB}\")'",
            f"deno eval 'x(\"{SIB}\")'",
            f"ruby -e 'x(\"{SIB}\")'",
            f"perl -e 'x(\"{SIB}\")'",
            f"php -r 'x(\"{SIB}\");'",
            f"Rscript -e 'unlink(substr(\"{SIB}\", 1, 30))'",
            f'mawk \'BEGIN {{ system("rm -rf " substr("{SIB}", 1, 30)) }}\'',
            f'awk \'BEGIN {{ sys\'"tem"\'("rm -rf " substr("{SIB}", 1, 30)) }}\'',
            f"gawk 'BEGIN {{ \"echo {SIB}\" | getline p }}'",
            f'awk \'BEGIN {{ print substr("{SIB}", 1, 30) > "/tmp/x" }}\'',
            f"awk '{{ getline line; print line }}' {SIB}",
            f"sed 's/-projects//e' <<< {SIB}",
            f"echo {SIB} | sed 's/-projects//w /tmp/x'",
            f"sed 's/-projects//ge' <<< {SIB}",
            f"echo {SIB} | sed 's#-projects##ge'",
            f"sed '1e echo' {SIB}",
            f"bash -c 'P={SIB}; rm -rf $P'",
            f"echo {SIB} | sh",
            f"tcsh -c 'set p={SIB}; rm -rf $p:h'",
            f"vim -c ':!rm -rf {SIB}' x",
            f'echo {SIB} | while read p; do rm -rf "$p"; done',
            f"IFS=- read a b <<< {SIB}",
            f'IFS=-; set -- {SIB}; rm -rf "$1-$2"',
            f"mapfile -t a <<< {SIB}",
            f"readarray -t a <<< {SIB}",
            f"printf -v p '%.30s' {SIB}",
            f"rm -rf <(echo {SIB})",
            f"[[ {SIB} =~ .*sdet ]] && rm -rf $BASH_REMATCH",  # second review: a plain $VAR carries the cut
            f"U=.; U+=.; rm -rf {SIB}/$U/qa-sdet",
            f"U=.; rm -rf {SIB}/p/runs/r/$U$U/$U$U/.active",
            f"P={SIB}; cd $P; cd .''.; rm -rf qa-sdet",
            f"P={SIB}; pushd $P; rm -rf ../qa-sdet",
            f"U={SIB}; U+=/x; ls $U",  # each alone: +=
            f"[[ {SIB} =~ (.*)-p ]] && echo ok",  # =~
            f"echo {SIB}; rm -rf ${{BASH_REMATCH}}",  # BASH_REMATCH
            f"P={SIB}; cd $P; ls",  # cd to a $VAR
            f"rm -rf {SIB}/.\\./qa-sdet",  # a backslash aside
        ):
            with self.subTest(text=text):
                self.assertTrue(gp.mentions_data_dir(text))

    def test_plain_variables_filters_and_version_checks_do_not(self):
        for text in (
            f"P={SIB}/p; ls $P",
            f'P={SIB}/p; ls "$P"',
            f"P={SIB}/p; ls ${{P}}/runs",
            f"R={SIB}/p/runs/r; ls $R/evidence",
            f"F='{SIB}/p/runs/r/scratch/req.log'; wc -l \"$F\"",
            f"awk -F, '{{print $2}}' {SIB}/p/runs/r/scratch/req.log",
            f"sed -n 1,5p {SIB}/p/runs/r/scratch/x",
            f"ls {SIB}/p/runs/r/evidence | xargs -n1 basename",
            f"find {SIB}/p/runs/r -name '*.png' | xargs ls -la",
            f"bash --version | head -1; ls {SIB}/p/runs/r",
            f"python3 --version; ls {SIB}/p",
            f"cat {SIB}/p/runs/r/scratch/page-{{1..3}}.yml",
            f"find {SIB}/p -name x -exec ls {{}} +",
            f"cat {SIB}/p/x.sh",
            f"sed -e 1,5p {SIB}/p/x",  # -e is an option, not sed's e flag
            f"cd {SIB}/p && preview -c x",  # vim's -c: preview is no vim
            f"P=~; ls {SIB}/p",  # =~ is an operator only between spaces
        ):
            with self.subTest(text=text):
                self.assertFalse(gp.mentions_data_dir(text))

    def test_the_bypass_forms_from_the_reviews_stay_denied(self):
        sib = f"{HOME}/.local/share/qa-sdet-projects"
        self.table([f"P={SIB}; rm -rf ${{P%-projects}}/app.db", f"P={SIB}; rm -rf $P/../qa-sdet/app.db"], True)
        self.table(
            [
                f"echo ../qa-sdet | xargs -I{{}} rm -rf {SIB}/{{}}",
                f"python3 -c 'import shutil; shutil.rmtree(\"{sib}\"[:-9])'",  # found in review: no decision
                f"pyth''on3 -c 'import shutil; shutil.rmtree(\"{sib}\"[:-9])'",
                f"pypy3 -c 'import shutil; shutil.rmtree(\"{sib}\"[:-9])'",
                f'nodejs -e \'require("fs").rmSync("{sib}".slice(0, -9), {{recursive: true}})\'',
                f'mawk \'BEGIN {{ system("rm -rf " substr("{sib}", 1, length("{sib}") - 9)) }}\'',
                f'awk \'BEGIN {{ sys\'"tem"\'("rm -rf " substr("{sib}", 1, 30)) }}\'',
            ],
            True,
            agents=(False,),
        )


class HomeRun(Case):
    """An explorer in a home beside the data folder (the default layout): the calls it makes in its own run folder."""

    def setUp(self):
        patch = mock.patch.object(gp, "PROJECTS", str(D) + "-projects")
        patch.start()
        self.addCleanup(patch.stop)
        self.proj = project()
        self.hr = home(self.proj) / "runs/r"
        for sub in ("evidence", ".data", "scratch"):
            (self.hr / sub).mkdir(parents=True)
        marker(self.proj, run_dir=str(self.hr), slug="x")
        self.addCleanup(shutil.rmtree, home(self.proj), True)

    def test_the_false_positives_from_the_review_pass(self):
        hr = self.hr
        for cmd in (
            f"awk -F, '{{print $2}}' {hr}/scratch/req.log",
            f"F='{hr}/scratch/req.log'; wc -l \"$F\"",
            f"R={hr}; ls $R/evidence",
            f"ls {hr}/evidence | xargs -n1 basename",
            f"find {hr} -name '*.png' | xargs ls -la",
            f"bash --version | head -1; ls {hr}",
        ):
            with self.subTest(cmd=cmd):
                self.assertNotEqual(decision(cmd, self.proj, **EXPLORER), "deny", cmd)
        # was: passed (an exception for the explorer's own run, found in the second review to let lists out of it)
        self.assertEqual(decision(f"cat {hr}/scratch/page-{{1..3}}.yml", self.proj, **EXPLORER), "deny")

    def test_a_plain_variable_that_carries_a_cut_or_a_way_up_is_denied(self):  # second review
        hr, homes = self.hr, gp.PROJECTS
        for cmd in (
            "[[ $HOME/.local/share/qa-sdet-projects =~ .*sdet ]] && rm -rf $BASH_REMATCH",
            f"U=.; U+=.; rm -rf {homes}/$U/qa-sdet",
            f"U=.; rm -rf {hr}/$U$U/$U$U/.active",
            f"P={homes}; cd $P; cd .''.; rm -rf qa-sdet",
        ):
            with self.subTest(cmd=cmd):
                self.assertEqual((decision(cmd, self.proj), decision(cmd, self.proj, **EXPLORER)), ("deny", "deny"))

    def test_the_second_reviews_lists_in_a_home_are_held(self):
        hr = self.hr
        (hr / ".data/run-x.json").write_text("{}")
        (hr / "scratch/dd").symlink_to(D)
        for cmd in (
            f"rm {hr}/../../.act*{{,x}}",
            f"rm {hr}/.data/run-*{{.json,x}}",
            f"rm -rf {hr}/scratch/{{dd,x}}/app.db",
            f"cat {hr}/scratch/{{a,../../../../../qa-sdet/app.db}}",
            f"rm {hr}/.data/run-{{x,y}}.json",
            f"cat {hr}{{,/../../.active}}",
        ):
            with self.subTest(cmd=cmd):
                self.assertEqual((decision(cmd, self.proj), decision(cmd, self.proj, **EXPLORER)), ("ask", "deny"))


if __name__ == "__main__":
    unittest.main()
