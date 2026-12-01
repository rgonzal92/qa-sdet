"""The guard's run rules: nobody changes the data folder (R5); the run marker gates faults and API writes (R6)."""

import json
import os
import shlex
import time
import unittest
from unittest import mock

from guard_support import (
    DB,
    EVIL,
    EX,
    HOME,
    MK,
    PROJ,
    RH,
    RUN,
    Case,
    D,
    Q,
    bash,
    decision,
    gp,
    home,
    marker,
    project,
    restore_env,
    tool,
    use_env,
)

setUpModule, tearDownModule = use_env, restore_env  # this module's tests run in the guard's sandbox


class R5DataFolder(Case):
    share = D.parent
    DENY = [
        f"rm -rf {D}",
        f"rm {DB}",
        f"sqlite3 {DB} 'DELETE FROM bugs'",
        f"find {D} -delete",
        f"rm -rf {share}",
        f"rm -rf {D}*",
        f"cp /dev/null {DB}",
        f": > {DB}",
        f"sudo -u root rm -rf {D}",
        f"timeout -s KILL 5 rm -rf {D}",
        f"timeout -vs KILL 5 rm -rf {D}",  # a cluster that ends in a value option: its value is no program
        f"env -iu X rm -rf {D}",
        f"sudo -nu root rm -rf {D}",
        f"ionice -tc 3 rm -rf {D}",
        f"cd {share} && rm -rf qa-sdet",
        f"dd if=/dev/zero of={DB}",
        f"echo x>{DB}",
        f": >| {DB}",
        f"cp -t {D} /tmp/x",
        f"echo x | tee {DB} /dev/null",
        f"sqlite3 'file:{DB}' 'DELETE FROM bugs'",
        f"cd {share} && (cd /tmp); rm -rf qa-sdet",
        f"cd -P {share} && rm -rf qa-sdet",
        f"find {share} -name 'app.db*' -delete",
        f"find {HOME} -name 'app.d[^x]' -delete",  # bash and find read [^x] as [!x]
        f"find {share} -iname '*.DB' -delete",
        f"trash-put {D}",
        f"gio trash {D}",
        f"playwright-cli -s=qa screenshot --filename={D}/x.png",
        f"playwright-cli -s=qa video-start {D}/v.webm",
        f"mv {D} /tmp/x",
        f"mv {share} /tmp/x",
        f"mv x.db {D}/default.db",
        f"mv -t /tmp {D}",
        f"sed -i 's/a/b/' {DB}",
        f"perl -pi -e 's/a/b/' {DB}",
        f"python3 -c \"open('{DB}', 'w')\"",
        f"rsync -a --delete /tmp/empty/ {share}/",
        f"tar xzf a.tgz -C {D}",
        f"unzip -o a.zip -d {D}",
        f"cd {D} && tar xf /tmp/a.tar",
        f"echo x 2>&1 >{DB}",
        "playwright-cli -s=qa delete-data",
        f"rm -rf ${{QA_NO_SUCH_VAR:-{D}}}",
        f"rm -rf {HOME}/.*",
        f"rm -rf {share}/qa-*",
        f"rm {D}/*.db",
        f"mv {share}/q* /tmp",
        f"rm {share}/*/*.db",
        f"rm -rf {D} \\",
        f"curl -o {DB} https://qa.traffic.example/x",
        f"wget -qO {DB} https://qa.traffic.example/x",
        f"curl -sc {DB} https://qa.traffic.example/x",
    ]
    ALLOW = [
        "rm -rf qa-out/form/evidence",
        f"sqlite3 -readonly {DB} .tables",
        f"find {D} -name '*.db'",
        f"grep -c rm {DB}",
        f"cp {DB} /tmp/backup.db",
        f"cd {D} && ls",
        "mv report.pdf ~/",
        "mv report.pdf ~",
        f"mv a b {HOME}",
        f"rm -f {HOME}/*.log",
        f"find {HOME} -name '*.pyc' -delete",
        f"grep -c '>' {D}/notes.txt",
        f"mv {HOME}/*.pdf /tmp/docs/",
        f"trash {HOME}/*.zip",
        f"rm -r {HOME}/screenshot-*",
        f"rm -rf {HOME}/*",
        "sed -i 's/a/b/' README.md",
        "rsync -a --delete build/ /tmp/site/",
        "find . -iname '*.pyc' -delete",
        "tar xzf a.tgz -C /tmp/out",
        "unzip -o a.zip -d out",
        "dd if=/dev/zero of=/tmp/x count=1",
        "rm -rf ${QA_NO_SUCH_VAR:-/tmp/qa-x}/build",
        "X=/tmp/build; rm -rf $X",
        "rm -rf /tmp/qa-x \\",
    ]

    def test_data_folder_stays_intact(self):
        self.table(self.DENY, True)
        self.table(self.ALLOW, False)
        self.table(["rm -f *.tmp", "find . -name '*.pyc' -delete"], False, cwd=HOME)
        self.table(["rm -rf ../qa-sdet"], True, cwd=D / "sub")
        with mock.patch.dict(os.environ, QA_TEST_DIR=str(self.share)):
            self.table(['rm -rf "$QA_TEST_DIR/qa-sdet"'], True)

    def test_the_project_homes_beside_the_data_folder_are_not_it(self):
        """QA_SDET_PROJECTS defaults to ~/.local/share/qa-sdet-projects, whose name starts with the data folder's: the
        data folder written out is named only when a /, the end, a glob or a separator follows it, never a -, a . or a
        letter (a computed path: test_a_path_computed_from_the_project_homes_name_is_the_data_folder)."""
        homes = "~/.local/share/qa-sdet-projects/p-12345678"
        for text in (
            f"rm -rf {D}-projects/p",
            f"rm -rf {homes}/runs/old",
            f"cat {D}.bak",
            f"ls {D}_old",
            f"ls {D}2",
            # a plain $X is the path written (was: named, any `$` counted): only an operator cuts it, ${X%-projects}
            # (found in review: `R=<home>/runs/r; ls $R/evidence` was denied to an explorer in its own run)
            f"X={homes}; rm -rf $X/runs/old",
        ):
            with self.subTest(text=text):
                self.assertFalse(gp.mentions_data_dir(text))
                self.assertFalse(gp.mentions_guarded(text, True))
        for text in (
            f"rm -rf {D}",
            f"rm -rf {D}/",
            f"rm {D}*",
            f"ls {D}?",
            f"ls {D}[a]",
            f'X="{D}"; rm -rf $X',
            f"X={D}; rm -rf $X",
            "X=~/.local/share/qa-sdet; rm -rf $X",
            "X=$HOME/.local/share/qa-sdet/app.db; rm $X",
            "X=${HOME}/.local/share/qa-sdet",
            f"X={homes}; rm -rf ${{X%-projects}}/runs/old",
        ):
            with self.subTest(text=text):
                self.assertTrue(gp.mentions_data_dir(text))
        self.table([f"rm -rf {homes}/runs/old", f"ls {D}-projects/p/init"], False)  # written out: the explorer's too
        self.table(["X=~/.local/share/qa-sdet; rm -rf $X", f"X={D}/; rm -rf $X"], True)
        self.assertTrue(gp.mentions("x credentials.json.bak", "credentials.json"))  # other callers: plain substrings

    def test_a_path_computed_from_the_project_homes_name_is_the_data_folder(self):  # found in review
        """The data folder's name is a prefix of the homes' folder: a path computed from the homes' (cut by ${…}, up
        through .., in inline code or through xargs) can be the data folder, so those forms count as naming it."""
        sib = "~/.local/share/qa-sdet-projects"
        deny = [
            f"P={sib}; rm -rf ${{P%-projects}}/app.db",
            f"P={sib}; rm -rf $P/../qa-sdet/app.db",
        ]
        main_deny = [
            f"f={sib}; echo x > ${{f%-projects}}/app.db",
            f"python3 -c \"shutil.rmtree('{HOME}/.local/share/qa-sdet-projects/../qa-sdet')\"",
            f"echo ../qa-sdet | xargs -I{{}} rm -rf {sib}/{{}}",
        ]
        self.table(deny, True)
        self.table(main_deny, True, agents=(False,))

    def test_a_brace_list_that_may_make_the_data_folder_is_held(self):  # found in review
        """The guard expands no list: one in a call that names ~/.local/share (by plain prefix: the data folder, the
        homes' folder, or a folder above either) is denied to the explorer and asked of the main session. Was: denied to
        both, each word written out (0.8.0's expander, which misread forms bash reads otherwise and crashed or ran past
        the hook's time: found in review); the user now confirms the words the shell makes."""
        for cmd in (
            "rm -rf ~/.local/share/qa-sdet{,-projects}",
            "rm -rf ~/.local/share/{qa-sdet,qa-sdet-projects}",
            "rm -rf ~/.local/share/qa-sd{e,f}{t,u}{,a}{,b}{,c}{,d}{,e}",  # one word of 2^7 = 128
            "rm -rf ~/.local/share/qa-sde{s..u}",  # a sequence of letters
            "rm -rf ~/.local/share/qa-sdet-projects/{a,b}",  # was: no decision; the homes' folder is beside the data's
        ):
            with self.subTest(cmd=cmd):
                self.assertEqual((decision(cmd), decision(cmd, agent_type=EX)), ("ask", "deny"))
        cmd = "mkdir -p build/{a,b}/{c,d}"  # explorer: was None; it writes no list at all (second review)
        self.assertEqual((decision(cmd), decision(cmd, agent_type=EX)), (None, "deny"))

    def test_a_spaced_redirection_to_both_streams_names_its_file(self):  # found in audit: `>& f` wrote the DB unchecked
        """bash reads `>& word` and `1>& word` as `&> word` when the word is no fd; the guard read the word as the
        command's own argument and the redirection as having none."""
        self.table([f"echo x >& {DB}", f"sqlite3 -readonly {DB} .dump 1>& {DB}", f"true >&  {DB}"], True)
        self.table(["playwright-cli -s=qa snapshot >& src/s.txt"], True, cwd=RUN, agents=(True,))
        self.table(["playwright-cli -s=qa snapshot >& qa-out/r/scratch/s.txt"], False, cwd=RUN, agents=(True,))
        self.table(["playwright-cli -s=qa snapshot 2>& 1", "playwright-cli -s=qa snapshot >& 2"], False, cwd=RUN)
        self.assertEqual(decision("playwright-cli -s=qa snapshot 2>& 1", agent_type=EX), "allow")

    def test_the_shells_own_folder_words_name_where_it_runs(self):  # found in audit
        """$PWD, ~+ and /proc/self/cwd are the folder the shell is in after its cd, $OLDPWD and ~- the one before:
        the hook's own process has other values for them (Claude Code's folder)."""
        share = self.share
        self.table(
            [
                f'cd {share} && rm -rf "$PWD/qa-sdet"',
                f"cd {D} && rm -f $PWD/app.db",
                f"cd {D} && rm -f ${{PWD}}/app.db",
                f"cd {share}; rm -rf ~+/qa-sdet",
                f"cd {share} && rm -rf /proc/self/cwd/qa-sdet",
                f"cd {D} && rm -f /proc/thread-self/cwd/app.db",
                f"cd {share}; cd /tmp; cd $OLDPWD; rm -rf qa-sdet",
                f'cd {share}; cd /tmp; cd "${{OLDPWD}}" && rm -rf qa-sdet',
                f"cd /tmp; cd {D}; cd /tmp; cd ~-; rm app.db",
            ],
            True,
        )
        self.table(['cd /tmp && rm -rf "$PWD/build"', "rm -f /proc/self/cwd/x.tmp", "cd /tmp; cd ~-; ls"], False)
        for cmd in (f"cd {RH} && rm -f $PWD/.active", f"cd {RH} && rm -f /proc/self/cwd/.active"):
            self.assertIn("coordinator", bash(cmd, RUN, True) or "", cmd)

    def test_where_a_popd_an_or_cd_or_a_second_env_chdir_leaves_the_shell(self):  # found in audit
        """popd returns to the folder before its pushd, a cd after `||` runs only when the one before it failed, and
        `env -C a env -C b` runs in a/b: the guard read the call's start, the second cd, and b alone."""
        share = self.share
        self.table(
            [
                f"cd {share}; pushd /tmp; popd; rm -rf qa-sdet",
                f"pushd {D}; pushd /tmp; popd; rm app.db",
                f"cd {share} || cd /tmp; rm -rf qa-sdet",
                f"env -C {HOME}/.local env -C share rm -rf qa-sdet",
                f"env -C {HOME}/.local env --chdir share rm -rf qa-sdet",
            ],
            True,
        )
        self.table(["pushd /tmp; popd; rm -f x.tmp", "cd /tmp || exit 1; rm -rf build", "env -C /tmp rm -f x"], False)
        self.assertIn("coordinator", bash(f"cd {RH}; pushd runs; popd; rm .active", RUN, True) or "")

    def test_a_cd_that_cdpath_sends_elsewhere(self):  # found in audit
        """With CDPATH set, `cd qa-sdet` goes to the first CDPATH folder holding qa-sdet, not ./qa-sdet."""
        share = self.share
        self.table([f"CDPATH={share} cd qa-sdet && rm app.db", f"export CDPATH=:{share}; cd qa-sdet; rm app.db"], True)
        with mock.patch.dict(os.environ, CDPATH=str(share)):
            self.table(["cd qa-sdet && rm app.db"], True)
        self.table([f"CDPATH={share} cd ./build && rm -f x.o", "cd qa-sdet && rm app.db"], False)

    def test_a_video_path_after_a_flag_is_still_the_video(self):
        """playwright-cli 0.1.24 reads `--cursor` as a flag (its booleanOptions): the word after it is video-start's
        filename, the file it writes."""
        self.table(
            [f"playwright-cli -s=qa video-start --cursor {DB}", f"playwright-cli -s=qa --cursor video-start {DB}"], True
        )
        self.table(["playwright-cli -s=qa video-start --cursor src/v.webm"], True, cwd=RUN, agents=(True,))
        self.table(
            ["playwright-cli -s=qa video-start --cursor qa-out/r/evidence/v.webm"], False, cwd=RUN, agents=(True,)
        )

    def test_write_tools(self):
        for agent in ("", EX):
            self.assertIsNotNone(tool("Write", agent, file_path=f"{D}/x.db", content="x"), agent)
            self.assertIsNotNone(tool("Edit", agent, file_path=str(DB), old_string="a", new_string="b"), agent)


class R6Marker(Case):
    def test_browser_commands_are_never_counted_or_capped(self):  # every run goes until the agent's verdict
        cwd = project(budget=2, used=2, deadline=time.time() - 5, max_turns=1)  # keys an older marker may still hold
        before = home(cwd).joinpath(".active").read_text()
        for cmd in (
            "playwright-cli -s=qa goto http://localhost:1/a",
            " && ".join(["playwright-cli -s=qa click e1"] * 9),
            "for b in ID Road; do playwright-cli -s=qa find $b; done",  # a click on e$b is refused: its ref is unread
            "snap() { playwright-cli -s=qa snapshot; }; snap; snap",
            "for u in a b; do qa-mem browser-open https://qa.traffic.example/$u; done",
            "qa-mem api-probe GET https://qa.traffic.example/api/zones",
        ):
            for explorer in (False, True):
                self.assertIsNone(bash(cmd, cwd, explorer), cmd)
        self.assertEqual(home(cwd).joinpath(".active").read_text(), before)
        self.assertIsNotNone(bash(EVIL, cwd))  # the host check holds

    def test_a_call_with_a_denied_part_is_denied(self):
        self.assertIsNotNone(bash(f"playwright-cli -s=qa click e1 && rm -rf {D}", RUN))
        self.assertIsNotNone(bash("qa-mem browser-open https://evil.com", RUN))
        self.assertIsNone(bash('t=$(playwright-cli -s=qa --raw eval "document.title")', RUN))
        self.assertIsNone(bash(f"python3 {Q} browser-open https://qa.traffic.example/", RUN))

    def test_the_explorer_saves_its_signals_into_its_run_folder(self):  # step 9
        for cmd in (
            f"playwright-cli -s=qa requests --all > '{RUN}/qa-out/r/.data/requests-form.log'",
            f"playwright-cli -s=qa console error --all > '{RUN}/qa-out/r/.data/console-form.log'",
        ):
            self.assertIsNone(bash(cmd, RUN, True), cmd)

    def test_the_explorer_has_a_scratch_folder_in_its_run(self):
        """A snapshot to grep, a throwaway screenshot: explorers kept saving those to /tmp or .data/ and were denied.
        <run>/scratch/ takes any file; teardown empties it."""
        for cmd in (
            f"playwright-cli -s=qa snapshot > '{RUN}/qa-out/r/scratch/page.yml'",
            f"playwright-cli -s=qa screenshot --filename='{RUN}/qa-out/r/scratch/look.png'",
            f"playwright-cli -s=qa snapshot > '{RUN}/qa-out/r/scratch/page.yml'; grep -n Save '{RUN}/qa-out/r/scratch/page.yml'",
        ):
            self.assertIsNone(bash(cmd, RUN, True), cmd)
            self.assertEqual(decision(cmd, agent_type="qa-explorer"), "allow", cmd)
        for cmd in (
            "playwright-cli -s=qa snapshot > /tmp/page.yml",
            f"playwright-cli -s=qa screenshot --filename='{RUN}/qa-out/r/.data/look.png'",
            f"playwright-cli -s=qa snapshot > '{RUN}/qa-out/r/scratch/deep/page.yml'",  # one level, like the others
            f"playwright-cli -s=qa snapshot > '{RUN}/qa-out/scratch/page.yml'",  # in a run, not beside the runs
        ):
            self.assertIn("writes only", bash(cmd, RUN, True) or "", cmd)
        self.assertIsNone(tool("Write", "qa-explorer", RUN, file_path=f"{RUN}/qa-out/r/scratch/notes.txt", content="x"))

    def test_page_start_and_evidence_are_hosts_checked(self):
        cwd = project()
        self.assertIn("non-allowlisted host", bash("qa-mem page-start https://evil.com/", cwd, True))
        self.assertIsNone(bash("qa-mem page-start https://qa.traffic.example/form", cwd, True))
        self.assertIsNone(
            bash(f"qa-mem evidence '{cwd}/qa-out/r/evidence/TC-1.png' --selector '#msg' --label 'ok'", cwd, True)
        )
        self.assertIsNone(bash(f"qa-mem evidence {cwd}/qa-out/r/evidence/BUG-2.png --ref e5 --label x", cwd))

    def test_faults_gate(self):
        cwd = project()
        for cmd in ("playwright-cli -s=qa route '**/api/**'", "playwright-cli -s=qa network-state-set offline"):
            self.assertIsNotNone(bash(cmd, cwd), cmd)  # no marker: no faults
        for m, ok in (
            ({"faults": False}, False),
            ({"faults": True, "expires": time.time() - 1}, False),
            ({"faults": True}, True),
        ):
            marker(cwd, **m)
            self.assertEqual(bash("playwright-cli -s=qa route '**/api/**'", cwd) is None, ok, m)
        with mock.patch.dict(os.environ, CLAUDE_PROJECT_DIR=str(cwd)):  # the marker found via the project folder
            self.assertIsNone(bash("playwright-cli -s=qa route '**/api/**'", project()))

    def test_api_probe_is_hosts_checked_and_header_checked(self):
        cwd = project()
        url = "https://qa.traffic.example/api/zones"
        for explorer in (False, True):
            self.assertIn(
                "non-allowlisted host", bash("qa-mem api-probe GET https://evil.com/api/zones", cwd, explorer)
            )
            self.assertIn(
                "non-allowlisted host",
                bash("qa-mem api-probe GET https://qa.traffic.example@evil.com/api", cwd, explorer),
            )
            for h in ("Authorization: Bearer x", "cookie: sid=1", "  Proxy-Authorization : x", "AUTHORIZATION:x"):
                for form in (f"--header '{h}'", f"--header='{h}'"):
                    self.assertIn("refused", bash(f"qa-mem api-probe GET {url} {form}", cwd, explorer) or "", h)
            self.assertIsNotNone(bash("qa-mem api-probe GET", cwd, explorer))  # no URL to check
            self.assertIsNotNone(bash("qa-mem api-probe GET $URL", cwd, explorer))
        for cmd in (
            f"qa-mem api-probe GET {url}",
            f"qa-mem api-probe head {url}/1",
            f"qa-mem api-probe OPTIONS {url}",
            f"qa-mem api-probe GET {url} --header 'Accept: application/json' --header 'X-Trace: 1'",
            f"python3 {Q} api-probe GET {url}",
        ):
            self.assertIsNone(bash(cmd, cwd, True), cmd)
        for ok in (
            '--json \'{"name": "qa-sdet-a"}\'',
            '--json \'{"url": "https://evil.com/x"}\'',  # a body is data, not a URL
            "--content-type text/plain",
        ):
            self.assertIsNone(bash(f"qa-mem api-probe GET {url} {ok}", cwd, True), ok)

    def test_api_probe_writes_need_the_run_flag(self):
        url, body = "https://qa.traffic.example/api/zones", '--json \'{"name": "qa-sdet-z"}\''
        writes = ("POST", "put", "PATCH", "DELETE")
        for why, m in (
            ("no marker", None),
            ("flag off", {"api_writes": False}),
            ("flag absent", {}),
            ("expired", {"api_writes": True, "expires": time.time() - 5}),
        ):
            cwd = project()
            if m is not None:
                marker(cwd, **m)
            for explorer in (False, True):
                for method in writes:
                    self.assertIn(
                        "--api-writes",
                        bash(f"qa-mem api-probe {method} {url}/1 {body}", cwd, explorer) or "",
                        (why, method),
                    )
            for method in ("GET", "HEAD", "OPTIONS"):
                self.assertIsNone(bash(f"qa-mem api-probe {method} {url}", cwd, True), (why, method))
        cwd = project(api_writes=True)
        for method in writes:
            self.assertIsNone(bash(f"qa-mem api-probe {method} {url}/1 {body}", cwd, True), method)
        self.assertIsNotNone(
            bash(f"qa-mem api-probe DELETE https://evil.com/api/zones/1 {body}", cwd, True)
        )  # the host check holds
        self.assertIsNotNone(bash(f"qa-mem api-probe POST {url} --header 'Cookie: a=b' {body}", cwd, True))

    def test_the_explorer_cannot_turn_on_api_writes(self):  # only the coordinator's marker may say it
        for cmd in (
            f"qa-mem dispatch '{RUN}/qa-out/r' --route /x --api-writes",
            f"qa-mem marker start '{RUN}' --api-writes",
            f"python3 {Q} marker start . --api-writes",
            f'echo \'{{"expires": 9, "api_writes": true}}\' > {MK}',
            f'sed -i \'s/"api_writes": false/"api_writes": true/\' {MK}',
            f"tee {MK} < /tmp/m",
        ):
            self.assertIsNotNone(bash(cmd, RUN, explorer=True), cmd)
        cwd = project(api_writes=False)  # a marker the explorer can't change keeps writes off
        self.assertIn(
            "--api-writes", bash("qa-mem api-probe DELETE https://qa.traffic.example/api/zones/1", cwd, True) or ""
        )
        self.assertIsNone(bash(f"qa-mem marker start '{RUN}' --api-writes", RUN))  # the main session may

    EVAL_WRITES = [
        "fetch('/api/zones', {method: 'POST', body: '{}'})",
        'fetch(u,{method:"put"})',
        "fetch(u, { 'method' : `PATCH` })",
        'fetch(u, {"method":"DELETE", credentials: \'include\'})',
        "fetch (u, {headers: h, method: 'Post'})",
        "fetch(new Request(u, {method: 'DELETE'}))",
        "(async()=>{ const o = {}; o.method = 'POST'; await fetch(u, o) })()",
        "fetch(u, {method\n:\n'post'})",
        "var x = new XMLHttpRequest(); x.open('GET', u); x.send()",
        "navigator.sendBeacon('/api/log', 'x')",
        "navigator . sendBeacon(u)",
        "new window.XMLHttpRequest()",
    ]
    EVAL_OK = [
        "fetch(u).then(r => r.headers.get('content-type'))",
        "fetch(u, {method: 'GET'}).then(r => r.status)",
        "fetch(u, {method: 'head'}).then(r => r.headers.get('etag'))",
        "fetch(u, {method: 'OPTIONS'}).then(r => r.headers.get('allow'))",
        "document.querySelector('form').requestSubmit()",
        "document.querySelector('form').noValidate = true",
        "document.querySelector('[name=speed]').removeAttribute('max')",
        "document.body.innerText.includes('POST')",
        "[...document.forms].map(f => f.method)",
    ]

    def test_raw_eval_writes_are_denied_for_every_role_even_with_api_writes(self):
        cwd = project(api_writes=True)
        for js in self.EVAL_WRITES:
            for verb in ("eval", "--raw eval"):
                cmd = f"playwright-cli -s=qa {verb} {shlex.quote(js)}"
                for explorer in (False, True):
                    self.assertIn("qa-mem api-probe", bash(cmd, cwd, explorer) or "", cmd)
        self.assertIn(
            "qa-mem api-probe", bash(f"playwright-cli -s=qa --raw eval {shlex.quote(self.EVAL_WRITES[0])}", PROJ) or ""
        )
        self.table([f"playwright-cli -s=qa --raw eval {shlex.quote(js)}" for js in self.EVAL_OK], False, cwd=cwd)

    def test_malformed_markers_are_no_run(self):
        cwd = project(faults=True)
        ms = int(time.time() * 1000)
        for text in (
            json.dumps({"expires": ms + 7200000}),  # epoch milliseconds: it would never expire
            "{oops",
            json.dumps({"faults": True}),
            json.dumps({"expires": "soon"}),
            "[1]",
            '{"expires": Infinity}',
            '{"expires": NaN}',
            json.dumps({"expires": -1}),
            json.dumps({"expires": time.time() + 600, "faults": "yes"}),
            json.dumps({"expires": time.time() + 600, "api_writes": "yes"}),
            json.dumps({"expires": time.time() + 600, "api_writes": 1}),
        ):
            home(cwd).joinpath(".active").write_text(text)
            self.assertEqual(gp.read_marker(str(cwd)), (None, None), text)
            self.assertIsNotNone(bash("playwright-cli -s=qa route '**/api/**'", cwd), text)  # no run: no faults


if __name__ == "__main__":
    unittest.main()
