"""The guard's tool rules: Jira stays read-only (R1), the browser goes only to allowed hosts (R2), session secrets
stay out (R3)."""

import json
import os
import re
import shlex
import shutil
import time
import unittest
from pathlib import Path
from unittest import mock

from guard_support import (
    ACLI_W,
    CFG,
    CK,
    DB,
    EVIL,
    EX,
    HOME,
    MAIN,
    PROF,
    PROJ,
    ROOT,
    RUN,
    TMP,
    Case,
    D,
    Q,
    bash,
    decision,
    gt,
    marker,
    project,
    restore_env,
    tool,
    use_env,
)

setUpModule, tearDownModule = use_env, restore_env  # this module's tests run in the guard's sandbox


class R1Jira(Case):
    DENY = [
        ACLI_W,
        "acli jira workitem transition --key P-1 --status Done",
        "acli jira workitem comment create --key P-1",
        "acli jira workitem create-bulk --from-csv x.csv",
        "acli jira workitem create view",
        "acli jira auth logout",
        "acli jira workitem create --project P --summary -h",
        "acli --profile p jira workitem create --summary x",
        "acli jira workitem --json create",
        "acli jira workitem create --summary list-sprints",
        "acli jira board create-sprint x",
        "acli jira workitem link create --out A-1 --in A-2 --type Blocks",
        "acli jira workitem link delete --id 5",
        "acli jira project restore --key P",
        "acli admin user delete",
        "acli jira filter change-owner --id 1",
        "acli rovodev run",
        "acli jira workitem cre --summary x",
        "acli jira workitem create --summary x -- --help",
        "acli jira workitem comment --key X-1",
        "acli jira workitem create auth login --summary s",
        # a read word after a write verb the guard's list missed: acli takes the extra word and runs the write
        "acli jira project restore view --key P",
        "acli admin user deactivate list",
        "acli jira auth switch status",
        "acli jira workitem create-bulk view --from-csv x.csv",
        "acli jira filter change-owner get --id 1",
        "acli feedback view --summary x --attachments notes.txt",
        "acli rovodev run view",
        "acli config gov-cloud view",
        "python3 -c \"import os; os.system('acli jira workitem create')\"",
        "node -e \"require('child_process').execSync('acli jira workitem delete --key X-1')\"",
        "awk 'BEGIN{system(\"acli jira workitem transition --key X-1\")}'",
    ]
    ALLOW = [
        "acli jira workitem view PROJ-1 --json",
        'acli jira workitem search --jql "project = P AND text ~ \\"x\\""',
        "acli jira workitem comment list --key P-1",
        "acli jira workitem view --help",
        "acli --version 2>&1 | head -1",
        "acli",
        "acli jira auth status",
        "acli jira auth login",
        'acli jira workitem view "$KEY"',
        "acli version",
        "acli jira board list-sprints --id 7",
        "acli jira sprint list-workitems --sprint 3 --json",
        "acli jira workitem link list --key T-1",
        "acli jira workitem link type",
        "acli help jira workitem create",
        'acli jira workitem search --jql "project = X" --json | qa-mem inbox .',
        "grep -rn 'acli jira workitem create' skills",
    ]

    def test_acli_reads_only(self):
        self.table(self.DENY, True)
        self.table(self.ALLOW, False)

    def test_jira_mcp_reads_only(self):
        for t in (
            "mcp__atlassian__getJiraIssue",
            "mcp__atlassian__searchJiraIssuesUsingJql",
            "mcp__atlassian__fetch",
            "mcp__atlassian__atlassianUserInfo",
            "mcp__mcp-atlassian__jira_batch_get_changelogs",
            "mcp__mcp-atlassian__jira_download_attachments",
            "mcp__corp__getJiraIssue",
            "mcp__grafana__query",
            "mcp__claude_ai_Gmail__send_message",
        ):
            self.assertIsNone(tool(t, issueIdOrKey="X-1"), t)
        for t in (
            "mcp__atlassian__createJiraIssue",
            "mcp__mcp-atlassian__jira_batch_create_issues",
            "mcp__atlassian__getJiraIssueWithEdit",
            "mcp__atlassian__lookupAndDelete",
            "mcp__corp__JIRA_create_issue",
            "mcp__jira__batch_get_changelogs_and_delete",
            "mcp__tools__confluence_update_page",
            "mcp__atlassian__addCommentToJiraIssue",
        ):
            for agent in ("", EX):
                self.assertIsNotNone(tool(t, agent, issueIdOrKey="X-1"), (t, agent))


class R2Hosts(Case):
    DENY = [
        "playwright-cli -s=qa goto https://prod.traffic.example/form",
        "playwright-cli open https://evil.com",
        "playwright-cli -s=qa tab-new evil.com",
        "npx playwright-cli goto https://evil.com",
        f"cd x && {EVIL}",
        "playwright-cli eval \"location.href='https://evil.com'\"",
        "playwright-cli goto https://qa.traffic.example.evil.com",
        "playwright-cli -s qa goto evil.com",
        "playwright-cli goto file:///etc/passwd",
        "npx @playwright/cli goto https://evil.com",
        "npx playwright-cli@latest goto https://evil.com",
        "playwright-cli goto 'https://evil.com\\@qa.traffic.example'",
        "playwright-cli goto https://evil.com@qa.traffic.example/",
        "playwright-cli goto https://qa.traffic.example@evil.com/",
        "playwright-cli goto https://u:p@evil.com",
        "playwright-cli goto about:srcdoc",
        "playwright-cli goto data:text/html,hi",
        "playwright-cli goto 'javascript://localhost/%0Alocation.href=1'",
        "playwright-cli goto view-source:http://localhost/",
        "playwright-cli goto 'https://evil.com%23.qa.traffic.example'",
        "playwright-cli -s=qa route x && " + EVIL,
        "playwright-cli tab-new --isolated-context anon https://evil.com",
        "playwright-cli tab-new --isolated-context localhost evil.com",
        "playwright-cli -s=qa eval \"location.href='//evil.com'\"",
        "playwright-cli -s=qa eval 'fetch(`https://evil.com/api`)'",
        "playwright-cli -s=qa eval \"window.open('https://evil.com')\"",
        "playwright-cli -s=qa eval 'location.assign(`//evil.com/x`)'",
        f"python3 {Q} browser-open https://evil.com",
        "qa-mem browser-open --headed evil.com",
        "qa-mem browser-open -s https://evil.com",
        "qa-mem browser-open 'https://evil.com@qa.traffic.example/'",
        "qa-mem browser-open -- javascript:alert(1)",
        "playwright-cli -s=qa open --config /tmp/c.json",
        "playwright-cli -s=qa open --config=/tmp/c.json",
        "playwright-cli -s=qa open --extension",
        "playwright-cli -s=qa open --cdp=http://localhost:9222",
        "playwright-cli -s=qa open --endpoint ws://localhost:1234",
        "npx @playwright/cli open --extension",
        "playwright-cli attach x",
        "playwright-cli install",
        "playwright-cli -s=qa install --skills --global",  # a workspace config, or skills in .claude
        "playwright-cli show --port 9000 --host 0.0.0.0",
        "playwright-cli show --host=192.168.1.5",
        "playwright-cli show --host 0.0.0.0 -s -h",
        "playwright-cli -s=qa open https://evil.example -- --help",
        "playwright-cli -s=qa goto https://evil.com --help false",
        "playwright-cli -s=qa --raw true goto https://evil.com",
        "playwright-cli -s -h goto https://evil.com",
        "playwright-cli --filename --help goto https://evil.com",
        "playwright-cli -s=qa --status 500 route '**'",
        # env vars playwright-cli reads, in a call that runs it
        "PLAYWRIGHT_MCP_USER_DATA_DIR=/tmp/o playwright-cli -s=qa open",
        "env PLAYWRIGHT_MCP_USER_DATA_DIR=/tmp/o playwright-cli open",
        "export PLAYWRIGHT_MCP_USER_DATA_DIR=/tmp/o; playwright-cli -s=qa open",
        "declare -x PLAYWRIGHT_MCP_EXTENSION=1; playwright-cli open",
        "export 'PLAYWRIGHT_MCP_CONFIG'=/tmp/c.json && playwright-cli -s=qa open",
        "PWTEST_CLI_GLOBAL_CONFIG=/tmp playwright-cli open",
        "set -a; PLAYWRIGHT_MCP_CDP_ENDPOINT=http://localhost:9222; playwright-cli -s=qa open",
        "bash -c 'PLAYWRIGHT_MCP_CONFIG=/tmp/c.json playwright-cli -s=qa open'",
        f"PLAYWRIGHT_MCP_USER_DATA_DIR=/tmp/o python3 {Q} browser-open https://qa.traffic.example/",
        # --profile: only `open`, only the main profile, spelled out
        "playwright-cli -s=qa open --profile /tmp/other",
        f"playwright-cli -s=qa open --profile={PROF}",
        f"playwright-cli -s=qa open --profile {MAIN}/Default",
        f"playwright-cli -s=qa goto --profile {MAIN} https://qa.traffic.example/",
        f"playwright-cli -s=qa open --profile {MAIN} https://evil.com",
        "playwright-cli -s=qa open --user-data-dir /tmp/x",
        "playwright-cli -s=qa open --user-data-dir=~/.config/google-chrome",
        'playwright-cli -s=qa open --profile "$X"',
        f"playwright-cli -s=qa open --profile {PROF}/ma*",
        "playwright-cli -s=qa open --profile",
        f"P={MAIN}; playwright-cli open --profile $P",
        f"cd {PROF} && playwright-cli -s=qa open --profile main",
        f"playwright-cli -s=qa open --profile {MAIN} --profile /tmp/x",
        "playwright-cli -s=qa open --profile ~/.local/share/qa-sdet/profiles/main/Default",
    ]
    EVAL_URL_DENY = [  # found in audit: a fetched URL dressed as a CSS attribute selector was skipped as one
        "fetch([u = 'https://evil.example.com/x'][0])",
        "document.querySelectorAll('a'); fetch([h = 'https://evil.example.com/'][0])",
        "document.querySelectorAll(`${fetch([u = 'https://evil.example.com/'][0])}`)",
    ]

    def test_a_url_dressed_as_a_selector_is_still_checked(self):
        self.table([f"playwright-cli -s=qa --raw eval {shlex.quote(js)}" for js in self.EVAL_URL_DENY], True)

    EVAL_DOTLESS_DENY = [  # found in audit: '//host' without a dot was taken for XPath; no XPath name has a digit first or a port
        "location.href = '//0xa9fea9fe/latest/meta-data/'",
        "location.href = '//2852039166/'",
        "fetch('//intranet:8080/admin')",
        "window.open(`//0x7f000001:9222/json`)",
    ]

    def test_a_dotless_numeric_or_ported_host_in_eval_is_checked(self):
        self.table([f"playwright-cli -s=qa --raw eval {shlex.quote(js)}" for js in self.EVAL_DOTLESS_DENY], True)
        self.table(
            ["playwright-cli -s=qa --raw eval " + shlex.quote("document.evaluate('//svg:rect', document)")], False
        )

    EVAL_SLASHLESS_DENY = [  # found in audit: no `://` written, and a browser goes to evil.example all the same
        "location.href = 'https:\\/\\/evil.example\\/x'",  # slashes escaped as in JSON
        "fetch('http:evil.example/api')",  # from an https page: a scheme of its own, slashes or not
        "location.href = 'http:/evil.example'",
        "location.href = '\\\\\\\\evil.example'",  # a backslash is a slash to a browser
    ]

    def test_an_eval_url_spelled_without_its_slashes_is_checked(self):
        self.table([f"playwright-cli -s=qa --raw eval {shlex.quote(js)}" for js in self.EVAL_SLASHLESS_DENY], True)
        allowed = [
            "location.href = 'https:\\/\\/qa.traffic.example\\/x'",
            "location.protocol === 'http:'",
            "/^https:\\/\\/qa\\.traffic\\.example\\//.test(location.href)",
        ]
        self.table([f"playwright-cli -s=qa --raw eval {shlex.quote(js)}" for js in allowed], False)

    ALLOW = [
        "playwright-cli -s=qa goto https://qa.traffic.example/form",
        "playwright-cli -s=qa goto https://api.qa.traffic.example/x",
        "playwright-cli -s=qa goto http://localhost:8000/form.html",
        'playwright-cli --session qa --raw eval "document.title"',
        "playwright-cli -s=qa goto https://api.qa.traffic.example/x 2>&1",
        "playwright-cli goto http://[::1]:8765/",
        "playwright-cli goto https://qa.traffic.example./x",
        "playwright-cli -s=qa goto about:blank",
        "playwright-cli -s=qa fill e12 'https://example.org/x'",
        "playwright-cli -s=qa eval \"fetch('//qa.traffic.example/api')\"",
        "playwright-cli -s=qa --raw eval \"fetch('//localhost:8765/api/x')\"",
        "playwright-cli -s=qa --raw eval 'document.evaluate(\"//td[2]\", document, null, 9, null).singleNodeValue'",
        "playwright-cli -s=qa --raw eval \"document.createElementNS('http://www.w3.org/2000/svg','svg').namespaceURI\"",
        "playwright-cli -s=qa --raw eval \"[...document.links].filter(a => a.href.startsWith('https://docs.example.org/')).length\"",
        "playwright-cli -s=qa --raw eval \"location.origin === 'https://other.example.com'\"",
        "playwright-cli -s=qa --raw eval "
        + shlex.quote("[...document.querySelectorAll('a[href^=\"https://docs.x.org/\"]')].length"),
        "playwright-cli -s=qa --raw eval "
        + shlex.quote('document.querySelectorAll(\'a[target="_blank"][href*="https://docs.x.org"]\').length'),
        "playwright-cli -s=qa --raw eval " + shlex.quote("!!document.querySelector(`a[href$='https://docs.x.org/a']`)"),
        "playwright-cli -s=qa goto 'https://qa.traffic.example?email=a@b.com'",
        "playwright-cli -s=qa goto 'https://qa.traffic.example/a%20b'",
        "playwright-cli show",
        "playwright-cli show --port 9000 --host localhost",
        "playwright-cli -s=qa goto --help",
        "playwright-cli route --help | head -30",
        "playwright-cli --help open 2>&1 | head -30",
        "playwright-cli goto https://evil.com --help",
        "playwright-cli -s=qa --raw eval true",
        "playwright-cli -s=qa tab-new --isolated-context anon https://qa.traffic.example/admin",
        "export FOO=1; playwright-cli -s=qa snapshot",
        "export PLAYWRIGHT_MCP_HEADLESS=1",
        f"python3 {Q} browser-open https://qa.traffic.example/form",
        "qa-mem browser-open --session=qa-login --headed https://qa.traffic.example/",
        "qa-mem browser-open",
        'echo https://github.com/x; playwright-cli -s=qa goto "https://qa.traffic.example/$P"',
        # --profile with the main profile, on open
        f"playwright-cli -s=qa open --browser=chrome --profile {MAIN} https://qa.traffic.example/",
        f"playwright-cli -s=qa open --profile={MAIN}",
        f"playwright-cli -s=qa open --profile {MAIN}/",
        f"playwright-cli --session qa open --profile '{MAIN}' --headed",
        f"playwright-cli -s=qa-login open --headed --profile {MAIN}/../main http://localhost:8765/",
        f"playwright-cli open --user-data-dir {MAIN}",
        "playwright-cli -s=qa open --profile ~/.local/share/qa-sdet/profiles/main",
        "playwright-cli open --profile=$HOME/.local/share/qa-sdet/profiles/main",
        'playwright-cli --session qa open --profile "${HOME}/.local/share/qa-sdet/profiles/main/"',
        f"env -u PLAYWRIGHT_MCP_STORAGE_STATE playwright-cli -s=qa open --profile {MAIN}",
    ]

    # a new browser without the main profile: the main session may, the explorer navigates its own browser with goto
    BARE_OPEN = [
        "playwright-cli -s=qa open --browser=firefox",
        "playwright-cli -s qa open --browser firefox http://localhost:8765/",
        "env -u PLAYWRIGHT_MCP_STORAGE_STATE playwright-cli -s=qa open --browser chrome",
    ]

    def test_navigation_and_browser_sources(self):
        self.table(self.DENY, True)
        self.table(self.ALLOW, False)
        self.table(self.BARE_OPEN, False, agents=(False,))
        self.table(self.BARE_OPEN, True, agents=(True,))

    def test_env_vars_in_any_spelling(self):
        """Found in an audit: `NAME+=v`, a name the shell rejoins (`PLAYWRIGHT""_MCP_…`, `PLAYWRIGHT_MCP\\_…` for env,
        export or declare) and a name set under `set -a` by read or printf -v passed the check of the raw text, so the
        signed-in browser started with another config, CDP endpoint or init script."""
        opened = f"playwright-cli -s=qa open --profile {MAIN} https://qa.traffic.example/"
        for cmd in (
            f"PLAYWRIGHT_MCP_CONFIG+=/tmp/c.json {opened}",
            f"PLAYWRIGHT_MCP_INIT_SCRIPT+=qa-out/r/evidence/x.js {opened}",
            f'env PLAYWRIGHT""_MCP_CONFIG=/tmp/c.json {opened}',
            f"env PLAYWRIGHT\\_MCP_CONFIG=/tmp/c.json {opened}",
            f"export PLAYWRIGHT''_MCP_CDP_ENDPOINT=http://localhost:9222; {opened}",
            f"declare -x PLAYWRIGHT_MCP\\_CONFIG=/tmp/c.json; {opened}",
            f"set -a; read PLAYWRIGHT_MCP_CONFIG <<< /tmp/c.json; {opened}",
            f"set -a; printf -v PLAYWRIGHT_MCP_CONFIG %s /tmp/c.json; {opened}",
            f"set -a; : ${{PLAYWRIGHT_MCP_CONFIG:=/tmp/c.json}}; {opened}",
            f"export PLAYWRIGHT_MCP_\\\nCONFIG=/tmp/c.json; {opened}",
            "PWTEST_DAEMON_SESSION_DIR+=/tmp/d playwright-cli -s=qa snapshot",
        ):
            for explorer in (False, True):
                with self.subTest(cmd=cmd, explorer=explorer):
                    self.assertIn("PLAYWRIGHT_MCP_", bash(cmd, RUN, explorer) or "")
        for cmd in (  # unsetting one, or a name that only ends so, sets none
            f"env -u PLAYWRIGHT_MCP_STORAGE_STATE -u PWTEST_X {opened}",
            f"env --unset=PLAYWRIGHT_MCP_CONFIG {opened}",
            f"MY_PWTEST_X=1 {opened}",
        ):
            with self.subTest(cmd=cmd):
                self.assertIsNone(bash(cmd, RUN))

    def test_config_decides_hosts(self):
        try:
            for bad in ({"allowedHosts": None}, {"allowedHosts": "qa.traffic.example"}):  # broken: no navigation at all
                CFG.write_text(json.dumps(bad))
                self.assertIsNone(bash("ls"))
                self.assertIsNotNone(bash("playwright-cli goto https://qa.traffic.example/"), bad)
            CFG.write_text("{oops")
            self.assertIsNotNone(bash("playwright-cli goto https://qa.traffic.example/"))
            CFG.write_text(json.dumps({"allowedHosts": ["qa.traffic.example"]}))  # localhost only when listed
            for cmd in ("playwright-cli goto http://localhost:631/", "playwright-cli goto http://127.0.0.1:8080/"):
                self.assertIsNotNone(bash(cmd), cmd)
        finally:
            CFG.write_text(json.dumps({"allowedHosts": ["qa.traffic.example", "localhost"]}))

    def test_xdg_profile_folder(self):
        xdg = TMP / "xdg"
        with mock.patch.dict(os.environ, XDG_DATA_HOME=str(xdg)):
            self.assertIsNotNone(bash(f"cat {xdg}/qa-sdet/profiles/main/Default/Cookies"))
            self.assertIsNone(bash(f"playwright-cli -s=qa open --profile {xdg}/qa-sdet/profiles/main"))
            self.assertIsNotNone(bash(f"playwright-cli -s=qa open --profile {xdg}/qa-sdet/profiles/other"))


class R3Secrets(Case):
    PW_DENY = [
        "cookie-list",
        "cookie-get sid",
        "localstorage-list",
        "localstorage-get t",
        "sessionstorage-list",
        "sessionstorage-get t",
        "request 1",
        "request-headers 2",
        "response-headers 3",
        "tracing-start",
        "state-save",
        "state-save /tmp/s.json",
        "--session=qa state-save --filename=x.json",
        "run-code 'async page => 1'",
        "run-code --filename x.js",
        "run-code -- --help",
        "delete-data",
        "--raw true cookie-list",
    ]
    JS_DENY = [
        "document.cookie",
        "document['cookie']",
        "cookieStore.getAll()",
        "JSON.stringify(localStorage)",
        "localStorage.getItem('t')",
        "Object.entries(sessionStorage)",
        "({...localStorage})",
        "localStorage",
        "() => window.sessionStorage",
        "localStorage.authToken",
        "JSON.parse(localStorage.user).token",
        "Object.values(localStorage)",
        "localStorage['t']",
        "Reflect.get(document,'cookie')",
        "(({cookie}) => cookie)(document)",
        "const d=document; d.cookie",
        "with (document) { cookie }",  # found in audit: `with` names cookie without document.cookie
        "const d = document; with (d) fetch('/api?c=' + cookie)",
        "window['localStorage'].getItem('t')",
        "indexedDB.open('firebaseLocalStorageDb')",
        "indexedDB?.open('firebaseLocalStorageDb')",  # found in audit: optional chaining, brackets or a name for it
        "window.indexedDB?.open('x')",
        "indexedDB['open']('x')",
        "const f = indexedDB; f.open('x')",
        "Object.getOwnPropertyDescriptor(Document.prototype, 'cookie').get.call(document)",
        "var xin = 1; xin" + "\n" * 250 + "localStorage.token",
        "'k' in" + " " * 250 + "localStorage",
        " " * 5000 + "localStorage.t",
    ]
    JS_ALLOW = [
        "Object.keys(localStorage)",
        "localStorage.key(0) + sessionStorage.length",
        "document.body.innerText.includes('localStorage')",
        "localStorage.length",
        "localStorage.setItem('qa', '1')",
        "typeof localStorage",
        "for (const k in localStorage) {}",
        "document.cookie.length",
        "'token' in localStorage",
        "document.body.innerText.includes('cookie')",
        "document.querySelector('.cookie-banner').innerText",
        "document.title.startsWith('Sign in with (SSO)')",
        "!!document.querySelector('#cookie')",
        "indexedDB.databases()",
        "(async () => (await indexedDB?.databases()).map(d => d.name))()",
        "typeof indexedDB",
        "document.body.innerText.includes('indexedDB')",
        "Object.keys(localStorage).length",
        "document.body.innerHTML",
    ]
    ck, rel = str(CK), "~/.local/share/qa-sdet/profiles/main"
    PATH_DENY = [
        f"cat {ck}",
        f"cat '{ck}'",
        f'head "{ck}"',
        f"cp -r {MAIN} /tmp/x",
        f"cp {ck} /tmp/c",
        f"tar czf /tmp/p.tgz {MAIN}",
        f"tar czf /tmp/p.tgz {D}",
        f"zip -r /tmp/p.zip {PROF}",
        f"rsync -a {D}/ /tmp/bak",
        f"sqlite3 {ck} .dump",
        f"sqlite3 -readonly {ck} 'select * from cookies'",
        f"find {PROF}",
        f"ls {MAIN}",
        f"ls -R {D}",
        f"tree {D}",
        f"du -a {D}",
        f"stat {ck}",
        f"xxd {ck}",
        f"base64 {ck}",
        f"grep -r token {D}",
        f"grep -a SID {ck}",
        f"cat {MAIN}/../main/Default/Cookies",
        f"cat {D}//profiles/./main/Default/Cookies",
        f"cat {D}/prof*/main/Default/Cookies",
        f"cat {D}/pro[^x]iles/main/Default/Cookies",  # bash reads [^x] as [!x], and knows [:alpha:]
        f"cat {D}/pro[[:alpha:]]iles/main/Default/Cookies",
        f"cat {D}/*/*/Default/Cookies",
        f"cat {D}/**/Cookies",
        f"cd {MAIN} && cat Default/Cookies",
        f"cd {MAIN} && ls",
        f"cd {PROF}; tar c .",
        f"env -C {MAIN} cat Default/Cookies",
        f"dd if={ck} of=/tmp/x",
        f"cat < {ck}",
        f"jq . --rawfile c {ck}",
        f"diff --from-file={ck} /dev/null",
        f"python3 -c \"print(open('{ck}').read())\"",
        f"python3 - <<'EOF'\nprint(open('{ck}').read())\nEOF",
        f"node -e \"require('fs').readFileSync('{ck}')\"",
        f"bash -c 'cat {ck}'",
        f"echo $(cat {ck})",
        f"rm -rf {MAIN}",
        f"mv {MAIN} /tmp/m",
        f"mkdir -p {MAIN}/x",
        f"cat {rel}/Default/Cookies",
        "cat $HOME/.local/share/qa-sdet/profiles/main/Default/Cookies",
        'cat "${HOME}/.local/share/qa-sdet/profiles/main/Default/Cookies"',
        "tar c ~/.local/share/qa-sdet",
        "grep -r sid ~/.local/share",
        f"cp -r {rel} .",
        f"ln -s {D} /tmp/q",
        f"ln -sf -t /tmp {D}",
        f"git -C {D} add -A",
        f"cd {D} && git init && git add .",
        "cd ~/.local/share && git add qa-sdet",
        f"python3 -c \"open(__import__('os').path.expanduser('{rel}/Default/Cookies'))\"",
        "find ~/.local -name Cookies -exec cat {} +",
        f"find {D.parent} -name Cookies -execdir base64 {{}} \\;",
        f"tar czf /tmp/x.tgz -C {HOME} .local",
        f"tar czf /tmp/x.tgz --directory={HOME} .local/share",
    ]
    PATH_ALLOW = [
        f"echo {MAIN}",
        f"test -d {MAIN} && echo yes",
        f"[ -d {MAIN} ]",
        f"ls {D}",
        f"ls -la {D}",
        f"find {D} -name '*.db'",
        f"sqlite3 -readonly {D}/app.db .tables",
        'grep -rn "qa-sdet/profiles" skills agents',
        f'grep -n "{MAIN}" README.md',
        "ls -R src",
        "cd ~ && git status",
        f"git commit -m 'guard: protect {PROF}'",
        "ln -s /tmp/a /tmp/b",
        f"echo $(printf %s {MAIN})",
        "find ~/.local -name '*.db'",
        "tar czf /tmp/s.tgz -C skills .",
    ]

    def test_playwright_secret_verbs_and_page_js(self):
        self.table([f"playwright-cli -s=qa {v}" for v in self.PW_DENY], True)
        self.table(
            [
                "playwright-cli -s=qa requests",
                "playwright-cli -s=qa response-body 3",
                "playwright-cli -s=qa tracing-stop",
                "playwright-cli -s=qa requests --filter /api/",
                "playwright-cli -s=qa screenshot --type png --filename=qa-out/r/evidence/x.png",
            ],
            False,
        )
        self.table([f"playwright-cli -s=qa --raw eval {shlex.quote(js)}" for js in self.JS_DENY], True)
        self.table([f"playwright-cli -s=qa --raw eval {shlex.quote(js)}" for js in self.JS_ALLOW], False)
        self.table(["playwright-cli -s=qa --raw eval '() => `${document.cookie}`'"], True)

    def test_value_options_of_video_show_actions_do_not_hide_the_verb(self):
        """`--position top-right` and the other values are options' values, not the verb: else `--duration 300 state-save`
        read as verb 300. `--cursor` is a flag to playwright-cli 0.1.24 (booleanOptions): `--cursor none` runs `none`."""
        for opt in ("--position top-right", "--duration 300", "--cursor=none", "--duration=300"):
            self.table([f"playwright-cli -s=qa {opt} state-save", f"playwright-cli -s=qa {opt} cookie-list"], True)
        self.table(
            [
                "playwright-cli -s=qa video-show-actions --position top-right --duration 800 --highlight-style 'outline: 3px solid red'"
            ],
            False,
        )
        self.assertEqual(
            gt.pw_args(["-s=qa", "--cursor", "none", "--position", "top", "--duration", "9", "video-show-actions"]),
            ["none", "video-show-actions"],
        )

    EXPLORER_ONLY_DENY = [
        "webmcp-call lookup",
        "cookie-clear",
        "cookie-delete sid",
        "state-load /tmp/s.json",
        "cookie-set sid x",
        "localstorage-clear",
        "sessionstorage-clear",
        "localstorage-delete token",
        "sessionstorage-delete token",
        "install-browser firefox",
        "--raw webmcp-call lookup",
        "--session=qa cookie-delete sid",
    ]

    def test_an_option_value_in_front_does_not_hide_the_verb(self):
        """playwright-cli 0.1.24 (minimist) gives every option it doesn't know as a flag the next word: `--params '{}'
        webmcp-call x` runs webmcp-call, `--skills claude install` runs install."""
        self.table(
            [
                "playwright-cli -s=qa --params '{}' webmcp-call deleteRecord",
                "playwright-cli -s=qa --frame main webmcp-call x",
            ],
            True,
            cwd=RUN,
            agents=(True,),
        )
        self.table(
            ["playwright-cli --skills claude install", "playwright-cli -s=qa --skills agents install"], True, cwd=RUN
        )

    def test_a_short_option_cluster_in_front_does_not_hide_the_verb(self):
        """playwright-cli 0.1.24 (minimist) gives the last letter of a cluster the next word: `-ss qa cookie-list` runs
        cookie-list in session qa, `-gs qa install` runs install --global. Only `-g` of the letters is a flag."""
        self.table(
            [
                "playwright-cli -ss qa cookie-list",
                "playwright-cli -ss qa goto https://evil.com",
                "playwright-cli -ss qa run-code 'async page => 1'",
                "playwright-cli -gs qa install",
            ],
            True,
            cwd=RUN,
        )
        self.assertEqual(gt.pw_args(["-ss", "qa", "click", "e15"]), ["click", "e15"])
        self.assertEqual(gt.pw_args(["-sg", "click", "e15"]), ["click", "e15"])  # -g is a flag: click is the verb
        self.assertEqual(gt.pw_args(["-ss=qa", "click", "e15"]), ["click", "e15"])  # its value is glued on
        self.table(["playwright-cli -ss qa snapshot", "playwright-cli -ss=qa snapshot"], False, cwd=RUN)

    def test_a_dash_word_minimist_reads_as_an_argument_is_a_file_it_uploads_or_writes(self):
        """minimist (playwright-cli 0.1.24) reads a word as an option only when it starts `--` or `-<letter>`, and gives an
        option the next word only when that one does not start `-<not dash>`: `-/../<path>` is upload's or
        video-start's file, and path.resolve walks it to <path>."""
        up = "-/" + "../" * 30  # resolves to / from any folder
        self.table(
            [
                f"playwright-cli -s=qa upload {up}{HOME}/.ssh/id_rsa",
                f"playwright-cli -s=qa upload ./a.png {up}{DB}",
                f"playwright-cli -s=qa upload {up}{CFG}",
                f"playwright-cli -s=qa video-start {up}{DB}",
            ],
            True,
            cwd=RUN,
        )
        self.table([f"playwright-cli -s=qa video-start {up}{HOME}/v.webm"], True, cwd=RUN, agents=(True,))
        self.assertEqual(gt.pw_args(["upload", "-/x", "-1"]), ["upload", "-/x", "-1"])
        self.assertEqual(gt.pw_args(["video-start", "--size", "-/x"]), ["video-start", "-/x"])  # no value for --size
        self.assertEqual(gt.pw_args(["video-start", "--size", "800x600", "v.webm"]), ["video-start", "v.webm"])
        self.table(["playwright-cli -s=qa video-start qa-out/r/evidence/v.webm"], False, cwd=RUN)

    def test_a_value_option_followed_by_an_option_word_takes_no_value(self):
        """minimist (playwright-cli 0.1.24) gives a value option the next word only when that one does not start
        `-<not dash>` or `--<not dash>`: in `--session --session qa run-code x` the first --session gets no value, the
        second takes qa, and run-code is the verb."""
        self.table(
            [
                "playwright-cli --session --session qa run-code 'async page => 1'",
                "playwright-cli -s -s qa goto https://evil.com",
                "playwright-cli --idle-timeout --session qa attach",
                "playwright-cli --filename --filename x cookie-list",
            ],
            True,
            cwd=RUN,
        )
        self.assertEqual(gt.pw_args(["--session", "--raw", "click", "e15"]), ["click", "e15"])
        self.assertEqual(gt.pw_args(["--session", "-ss", "qa", "click", "e15"]), ["click", "e15"])
        self.assertEqual(gt.pw_args(["--session", "---x", "click"]), ["click"])  # `---x` is the value
        self.assertEqual(gt.pw_args(["--session", "qa", "true", "click"]), ["true", "click"])  # the value was qa
        self.assertEqual(gt.pw_args(["snapshot", "--no-raw", "false"]), ["snapshot", "false"])  # --no-x takes nothing
        self.assertEqual(gt.pw_args(["snapshot", "--raw", "false"]), ["snapshot"])  # a flag takes true/false
        self.assertEqual(gt.pw_args(["upload", "-s", "", "a.png"]), ["upload", "", "a.png"])  # a cluster takes no ''
        self.assertEqual(gt.pw_args(["upload", "--session", "", "a.png"]), ["upload", "a.png"])  # a long option does

    def test_value_options_match_the_installed_cli(self):
        """PW_VALUE_OPTS is the installed playwright-cli's value options: every flag in help.json that is not one of
        its booleanOptions or program.js's own; of the short letters only `g` is a flag (pw_takes_value)."""
        exe = shutil.which("playwright-cli")
        up = Path(os.path.realpath(exe)).parents if exe else ()  # the package, then the folders npm may hoist it to
        core = next((d for d in up if (d / "node_modules/playwright-core").is_dir()), None)
        if core is None:
            self.skipTest("playwright-cli is not installed")
        cli = core / "node_modules/playwright-core/lib/tools/cli-client"
        h = json.loads((cli / "help.json").read_text())
        own = re.search(r"const booleanOptions = \[([^\]]*)\]", (cli / "program.js").read_text())
        bools = set(h["booleanOptions"]) | set(re.findall(r'"([^"]+)"', own.group(1)))
        flags = {f for c in h["commands"].values() for f in c["flags"]} | {"session"}  # session: a global option
        self.assertEqual({f"--{f}" for f in flags - bools}, gt.PW_VALUE_OPTS - {"-s", "--user-data-dir"})
        self.assertEqual({b for b in bools if len(b) == 1}, {"g"})

    def test_explorers_cannot_wipe_the_login_call_page_tools_or_download_a_browser(self):
        cmds = [f"playwright-cli -s=qa {v}" for v in self.EXPLORER_ONLY_DENY]
        self.table(cmds, True, cwd=RUN, agents=(True,))
        self.table(cmds[:10], False, cwd=RUN, agents=(False,))  # the main session keeps them (the user's own call)
        self.table(["playwright-cli install-browser firefox"], False, agents=(False,))  # qa-mem doctor's fix
        self.table(
            [  # a page tool's list, and a key set: no reset (a test may set a flag)
                "playwright-cli -s=qa webmcp-list",
                "playwright-cli -s=qa localstorage-set qa 1",
                "playwright-cli -s=qa sessionstorage-set qa 1",
            ],
            False,
            cwd=RUN,
            agents=(True,),
        )

    JS_RESETS = [  # the main session may run these: none reads a value
        "localStorage.clear()",
        "sessionStorage.clear()",
        "window.localStorage.clear()",
        "self.sessionStorage.clear()",
        "globalThis.localStorage.clear()",
        "localStorage . clear ( )",
        "localStorage\n  .clear()",
        "localStorage.removeItem('token')",
        "Object.keys(sessionStorage).forEach(k => sessionStorage.removeItem(k))",
        "caches.delete('v1')",
        "caches.keys().then(ks => Promise.all(ks.map(k => window.caches.delete(k))))",
        "caches['delete']('v1')",
    ]
    JS_RESETS_READ = [  # refused to every role already, as reads: the explorer hears why it may not reset them
        "localStorage['clear']()",
        "localStorage?.removeItem('t')",
        "window['sessionStorage'].clear()",
        "document.cookie = 'sid=; expires=Thu, 01 Jan 1970 00:00:00 GMT'",
        "document['cookie'] = 'sid=x'",
        "document.cookie += 'a=b'",
        "indexedDB.deleteDatabase('firebaseLocalStorageDb')",
        "window.indexedDB['deleteDatabase']('x')",
        "cookieStore.delete('sid')",
        "cookieStore.set('sid', 'x')",
    ]

    def test_explorers_cannot_reset_storage_or_cookies_from_eval(self):
        """The eval forms of cookie-clear and localstorage-clear: clearing or removing a storage key, setting
        document.cookie, deleting an IndexedDB database, a cache or a cookieStore cookie could sign the QA browser out."""
        evals = lambda js: [f"playwright-cli -s=qa --raw eval {shlex.quote(j)}" for j in js]
        for cmd in evals(self.JS_RESETS + self.JS_RESETS_READ):
            with self.subTest(cmd=cmd):
                self.assertIn("could sign the QA browser out", bash(cmd, RUN, explorer=True) or "", cmd)
        self.table(evals(self.JS_RESETS), False, cwd=RUN, agents=(False,))  # the main session keeps eval as it was
        self.table(evals(self.JS_RESETS_READ), True, cwd=RUN, agents=(False,))
        self.table(
            evals(
                [  # key names, lengths, a set, the cache names, the word in page text
                    "Object.keys(localStorage)",
                    "localStorage.length + document.cookie.length",
                    "localStorage.setItem('qa', '1')",
                    "caches.keys()",
                    "caches.has('v1')",
                    "document.querySelector('.cookie-banner .clear').click()",
                    "document.body.innerText.includes('cookie')",
                    "!!document.querySelector('[data-cookie=accepted]')",
                    "document.querySelectorAll('.cookie').length === 0",
                ]
            ),
            False,
            cwd=RUN,
            agents=(True,),
        )
        for js in ("localStorage.getItem('t')", "document.cookie"):  # a read is refused as one, to every role
            with self.subTest(js=js):
                self.assertIn("reading cookie or web storage values", bash(evals([js])[0], RUN, explorer=True) or "")
        start = time.perf_counter()  # found: `\s*` on both sides of a bracket backtracked for minutes over 2000 spaces
        self.assertIsNone(bash(evals(["caches" + " " * 5000 + ".keys()"])[0], RUN, explorer=True))
        self.assertLess(time.perf_counter() - start, 1)

    def test_a_module_frame_is_read_by_eval_on_a_frame_target_not_run_code(self):
        """An app shell loads its pages in a cross-origin iframe `document` can't reach: the way in is eval with a
        frame-piercing target (qa-mem crawl's too); the frame's own cookie stays closed and run-code stays denied."""
        frame = "'iframe >> internal:control=enter-frame >> :root'"
        check = "\"el => { const document = el.ownerDocument; return !!document.querySelector('[data-testid=x]'); }\""
        allow = [
            f"playwright-cli -s=qa --raw eval {check} {frame}",
            f"playwright-cli -s=qa goto 'https://qa.traffic.example/zones'; playwright-cli -s=qa --raw eval "
            f"\"!!document.querySelector('#menu')\"; playwright-cli -s=qa --raw eval {check} {frame}",
        ]
        deny = [
            f'playwright-cli -s=qa --raw eval "el => el.ownerDocument.cookie" {frame}',
            'playwright-cli -s=qa run-code "async page => page.frames()[1].content()"',
        ]
        for agent in ("qa-sdet:qa-explorer",):
            for cmd in allow:
                self.assertIsNone(tool("Bash", agent, RUN, command=cmd), (agent, cmd))
            for cmd in deny:
                self.assertIsNotNone(tool("Bash", agent, RUN, command=cmd), (agent, cmd))

    def test_profile_folder_stays_closed(self):
        self.table(self.PATH_DENY, True)
        self.table(self.PATH_ALLOW, False, cwd=ROOT)

    def test_file_tools_and_the_profile(self):
        for agent in ("", EX):
            for name, tin in [
                ("Read", {"file_path": str(CK)}),
                ("Grep", {"pattern": "sid", "path": str(MAIN)}),
                ("Glob", {"pattern": "**/*", "path": str(MAIN)}),
                ("Glob", {"pattern": "profiles/main/**", "path": str(D)}),
                ("Glob", {"pattern": "*/main/**", "path": str(D)}),
                ("Glob", {"pattern": "**/Cookies", "path": str(D)}),
                ("Glob", {"pattern": "p*/**", "path": str(D)}),
                ("Edit", {"file_path": str(CK), "old_string": "a"}),
                ("Write", {"file_path": f"{MAIN}/x.json"}),
                ("LS", {"path": str(MAIN)}),
                ("Grep", {"pattern": "sid", "path": str(D), "output_mode": "content"}),
                ("Grep", {"pattern": "sid", "path": str(HOME), "output_mode": "content"}),
                ("Glob", {"pattern": "**/Cookies", "path": str(HOME / ".local")}),
                ("Glob", {"pattern": "**/profiles/**", "path": str(HOME)}),
            ]:
                self.assertIsNotNone(tool(name, agent, **tin), (name, tin, agent))
        self.assertIsNone(tool("Glob", pattern="**/*.md", path=str(ROOT)))
        self.assertIsNone(tool("Read", file_path=str(DB)))
        self.assertIsNone(tool("Write", file_path=f"{PROJ}/notes.md", content="x"))

    def test_recursive_glob_above_a_large_profile(self):
        """A Chrome profile holds thousands of files, and Cookies sits deep in it (Default/Network/Cookies): a `**`
        Glob rooted at ~ that matches it is refused however many files os.walk reaches first."""
        xdg = HOME / "xdg-large"
        main = xdg / "qa-sdet/profiles/main"
        (main / "Default/Network").mkdir(parents=True, exist_ok=True)
        for i in range(600):  # the files of main come before any of its folders in a top-down walk
            (main / f"f{i}").touch()
        (main / "Default/Network/Cookies").write_text("x")
        with mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(xdg)}):
            for agent in ("", EX):
                self.assertIsNotNone(tool("Glob", agent, pattern="**/Network/Cookies", path=str(HOME)), agent)
                self.assertIsNone(tool("Glob", agent, pattern="**/*.md", path=str(ROOT)), agent)

    def test_search_path_is_read_as_claude_code_reads_it(self):
        """Claude Code resolves a Grep or Glob `path` lexically (`a/link/..` is `a`), the guard through the links: a
        `..` after a symlink to another depth (/bin -> usr/bin, pnpm's node_modules) names the profile to the tool only."""
        deep = TMP / "deeplink"
        (TMP / "d1/d2").mkdir(parents=True, exist_ok=True)
        if not deep.is_symlink():
            deep.symlink_to(TMP / "d1/d2")
        lexical = f"{deep}/../{os.path.relpath(MAIN, TMP)}"
        self.assertEqual(os.path.normpath(lexical), str(MAIN))
        for agent in ("", EX, "qa-sdet:qa-mapper"):
            for name, tin in [
                ("Grep", {"pattern": "sid", "path": lexical, "output_mode": "content"}),
                ("Glob", {"pattern": "**/*", "path": lexical}),
            ]:
                self.assertIsNotNone(tool(name, agent, PROJ, **tin), (name, agent))
        self.assertIsNone(tool("Grep", "", PROJ, pattern="sid", path=f"{deep}/../d1", output_mode="content"))

    def test_uploads_never_send_secrets(self):
        cwd = project()
        Path(cwd, ".env").write_text("X=1")
        Path(cwd, "qa-out/r/.data").mkdir(parents=True)
        Path(cwd, "notes.txt").write_text("x")
        self.table(
            [
                f"playwright-cli -s=qa upload {f}"
                for f in ("~/.ssh/id_rsa", f"{cwd}/.env", DB, CFG, "./.en*", "qa-out/*.csv")
            ]
            + ["playwright-cli -s=qa drop e5 --path .env", "playwright-cli -s=qa drop e5 --path=.env"],
            True,
            cwd,
        )
        self.table(
            ["playwright-cli -s=qa upload qa-out/r/.data/in.csv", "playwright-cli -s=qa drop e5 --path notes.txt"],
            False,
            cwd,
        )


class RunCases(Case):
    """`qa-mem run-cases` runs a whole step script from Python: the guard reads every step as the playwright-cli call it
    becomes (hosts, verbs, files), and holds a Delete or Remove click for the user as it holds a direct one."""

    GO = ["goto", "https://qa.traffic.example/form"]
    SAVED = {"check": 'getByRole("status")', "read": "text", "expect": "Saved"}

    def setUp(self):
        self.cwd = project()
        self.out = self.cwd / "qa-out/r"
        (self.out / ".data").mkdir(parents=True)
        marker(self.cwd, run_dir=str(self.out), slug="form", mode="ticket")

    def call(self, script, slug="form", out=None):
        steps = script if isinstance(script, str) else json.dumps(script)
        return f"qa-mem run-cases '{out or self.out}' --slug {slug} --steps '{steps}'"

    def said(self, script, explorer=True, **kw):
        """(the guard's deny reason, its decision) for one run-cases call."""
        cmd = self.call(script, **kw)
        return bash(cmd, self.cwd, explorer), decision(cmd, self.cwd, **({"agent_type": EX} if explorer else {}))

    def test_a_script_of_reads_and_acts_runs_at_once(self):
        script = {
            "TC-1": [self.GO, ["fill", 'getByLabel("Speed")', "O'Brien"], ["press", "Enter"], self.SAVED],
            "TC-2": [["click", 'locator("#prefs").contentFrame().getByRole("tab", { name: "Archived" })', "--modifiers", "Shift"],
                     {"check": 'getByRole("row")', "read": "count", "expect": "3", "timeout": 8}],
        }  # fmt: skip
        quoted = json.dumps(script).replace("'", "'\\''")  # page text with a ' in it: '\''
        self.assertEqual(self.said(quoted), (None, "allow"))

    def test_a_delete_or_remove_click_is_held_for_the_user(self):
        for step in (
            ["click", 'getByRole("button", { name: "Delete" })'],
            ["dblclick", 'getByTestId("zone-remove-button")'],
        ):
            with self.subTest(step=step):
                for explorer in (True, False):
                    self.assertEqual(self.said({"TC-1": [self.GO, step]}, explorer), (None, "ask"))
        snaps = self.cwd / ".playwright-cli"
        snaps.mkdir()
        (snaps / "page-1.yml").write_text('- button "Delete" [ref=e12]\n- button "Edit" [ref=e14]\n')
        self.assertEqual(self.said({"TC-1": [["click", "e12"]]})[1], "ask")  # a ref a saved snapshot names Delete
        self.assertEqual(self.said({"TC-1": [["click", "e14"]]})[1], "allow")

    def test_a_mouse_button_press_is_no_step_and_would_be_held(self):
        self.assertIn("mousedown", self.said({"TC-1": [["mousedown"]]})[0] or "")
        with mock.patch.object(gt, "STEP_VERBS", gt.STEP_VERBS | {"mousedown"}):  # every step meets held_word
            self.assertEqual(self.said({"TC-1": [["mousedown"]]}), (None, "ask"))

    def test_a_step_outside_the_step_verbs_or_with_a_file_is_denied(self):
        for step in (
            ["eval", "document.title"],
            ["run-code", "async page => 1"],
            ["cookie-list"],
            ["screenshot"],
            ["dialog-accept"],
            ["find", "Saved", "--filename=/tmp/x.md"],
            ["find", "Saved", "--filename", "/tmp/x.md"],
            ["click", "e1", "-s=other"],
            ["click", "e1", "--raw"],
            ["fill", "e1", "--", "x"],
            [],
            [7],
        ):
            for explorer in (True, False):
                with self.subTest(step=step, explorer=explorer):
                    self.assertIsNotNone(self.said({"TC-1": [step]}, explorer)[0])

    def test_a_step_to_another_host_is_denied(self):
        for step in (["goto", "https://evil.com/x"], ["goto", "https://qa.traffic.example.evil.com/"]):
            for explorer in (True, False):
                with self.subTest(step=step, explorer=explorer):
                    self.assertIn("non-allowlisted", self.said({"TC-1": [step]}, explorer)[0] or "")

    def test_a_dollar_in_the_script_is_denied_and_the_reason_says_how_to_write_it(self):
        """A price in a fill or a check's expect is a literal `$` in '…': the guard can't tell it from an expansion and
        refuses the whole call, so its reason must name the way through, the JSON escape \\u0024 (also in the docs)."""
        for step in (
            ["fill", 'getByLabel("Price")', "$12.50"],
            {"check": 'getByTestId("total")', "read": "text", "expect": "$1,234"},
        ):
            with self.subTest(step=step):
                reason = self.said({"TC-1": [step]})[0] or ""
                self.assertIn("\\u0024", reason)
        escaped = '{"TC-1": [["fill", "getByLabel(\\"Price\\")", "\\u002412.50"]]}'
        self.assertEqual(self.said(escaped), (None, "allow"))
        self.assertEqual(json.loads(escaped)["TC-1"][0][2], "$12.50")

    def test_a_script_the_guard_cant_read_is_denied(self):
        for steps in ("{'TC-1': []}", '{"TC-1": [["click", "e1"]]', "[]", '{"TC-1": "click e1"}', '{"TC-1": [{"read": "text"}]}',
                      '{"TC-1": [["goto", "$URL"]]}'):  # fmt: skip
            for explorer in (True, False):
                with self.subTest(steps=steps, explorer=explorer):
                    self.assertIsNotNone(self.said(steps, explorer)[0])
        for cmd in (
            f"qa-mem run-cases '{self.out}' --slug form",
            f"qa-mem run-cases '{self.out}' --slug form --steps a --steps b",
        ):
            self.assertIsNotNone(bash(cmd, self.cwd, True), cmd)

    def test_only_the_markers_run_folder_and_slug(self):
        script = {"TC-1": [["reload"]]}
        self.assertIn("your own run file only", self.said(script, slug="other")[0] or "")  # never the marker's slug
        self.assertIn("--slug form", self.said(script, out=self.cwd / "qa-out/other")[0] or "")
        self.assertIsNone(self.said(script, explorer=False, slug="other")[0])  # the main session's own call


if __name__ == "__main__":
    unittest.main()
