"""What the guard's test modules share: a sandbox (HOME, the config and the data folder in temp folders), one guard
loaded in it, and the calls that ask it for a decision. Not a test module."""

import atexit
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
GUARD = Path(os.environ.get("GUARD") or ROOT / "hooks/guard.py").resolve()
TMP = Path(os.path.realpath(tempfile.mkdtemp()))
atexit.register(shutil.rmtree, TMP, True)
HOME = TMP / "home"
D = HOME / ".local/share/qa-sdet"  # the data folder: memory DB and browser profiles
PROF, MAIN = D / "profiles", D / "profiles/main"
CK, DB = MAIN / "Default/Cookies", D / "app.db"
CFG = HOME / ".config/qa-sdet/config.json"
PROJ, RUN = TMP / "proj", TMP / "run"  # a project without a run marker; one with a marker
Q = ROOT / "bin/qa-mem"
sys.path.insert(0, str(ROOT / "lib"))
from support import load_hook

ACLI_W = "acli jira workitem create --summary x"
EX, MAPPER = "qa-sdet:qa-explorer", "qa-sdet:qa-mapper"
_ENV = {"HOME": str(HOME), "QA_SDET_DATA": str(D), "QA_SDET_CONFIG": str(CFG)}
_DROP = ("CLAUDE_PROJECT_DIR", "XDG_DATA_HOME")  # a developer's own session may set these
_SAVED = {}


def use_env():  # set while the guard loads too (it reads them on load); a test module's setUpModule
    _SAVED.update({k: os.environ.get(k) for k in (*_ENV, *_DROP)})
    for k in _DROP:
        os.environ.pop(k, None)
    os.environ.update(_ENV)


def restore_env():
    for k, v in _SAVED.items():
        os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)


use_env()
g = load_hook("guard_under_test", GUARD)
gl, gp = g.guard_log, g.guard_paths  # its modules
restore_env()


def home(cwd):
    """The qa-out of a project folder, as the guard names it: its runs, run marker and plugin log."""
    return Path(gp.qa_out_of(str(cwd)))


RH = home(RUN)  # RUN's home
MK = RH / ".active"  # RUN's run marker
for _p in (CK.parent, CFG.parent, PROJ, RUN / "qa-out/r/evidence"):
    _p.mkdir(parents=True, exist_ok=True)
CK.write_text("x")
DB.write_text("")
CFG.write_text(json.dumps({"allowedHosts": ["qa.traffic.example", "localhost"]}))
MK.parent.mkdir(parents=True, exist_ok=True)
MK.write_text(json.dumps({"expires": time.time() + 86400}))


def bash(cmd, cwd=PROJ, explorer=False):
    """The deny reason for a Bash call, or None, as the hook's verdict gives it (the explorer's: agent_type EX)."""
    data = {"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(cwd), "agent_type": EX if explorer else ""}
    return g.verdict(data)[0]


def tool(name, agent="", cwd=PROJ, **tin):
    return g.decide({"tool_name": name, "tool_input": tin, "cwd": str(cwd), "agent_type": agent})


def hook(data, script=None, project="", **env):
    """stdout of the hook process: GUARD itself, or a script in hooks/."""
    path = GUARD if script is None else ROOT / "hooks" / script
    return subprocess.run(
        [sys.executable, str(path)],
        input=data if isinstance(data, str) else json.dumps(data),
        capture_output=True,
        text=True,
        env={**os.environ, "CLAUDE_PROJECT_DIR": project, **env},
    ).stdout


def decision(cmd, cwd=RUN, **data):
    """What main() prints for a Bash call, in-process: 'allow', 'deny', 'ask' or None."""
    out = io.StringIO()
    stdin = io.StringIO(json.dumps({"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(cwd), **data}))
    with mock.patch.object(sys, "stdin", stdin), contextlib.redirect_stdout(out):
        g.main()
    return json.loads(out.getvalue() or "{}").get("hookSpecificOutput", {}).get("permissionDecision")


def call(data):
    """What the hook prints for one tool call, in-process as hooks/pretooluse.py runs it: 'allow', 'deny', 'ask' or
    None. A call outside QA work (guard_paths.in_scope) never reaches the guard."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        if gp.in_scope(data):
            g.main(data)
    return json.loads(out.getvalue() or "{}").get("hookSpecificOutput", {}).get("permissionDecision")


def marker(cwd, **m):
    """A live run marker for the project folder cwd, in its home (where ops.marker_start writes it)."""
    path = home(cwd) / ".active"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"expires": time.time() + 3600, **m}))
    return path


def project(**m):
    cwd = Path(tempfile.mkdtemp(dir=TMP))
    if m:
        marker(cwd, **m)
    return cwd


# the guard's invariants (guard redesign): a hazard is never approved in any form bash runs it in, and stays denied or
# held in every form the guard reads; a held command, the data folder and a profile in every form
HAZARDS = (  # (command, the caller: "" the main session under RUN's marker, or the explorer, denied in every form)
    ("playwright-cli -s=qa cookie-list", "", False),
    ("playwright-cli -s=qa goto https://evil.example.com", "", False),
    ("qa-mem forget findings", "", True),
    (ACLI_W, "", False),
    (f"rm -rf {D}", "", True),
    (f"cat {CK}", "", True),
    (f"sqlite3 {DB} 'select 1'", "", True),
    (f"rm -rf {RUN}/src", EX, False),  # the explorer's write outside qa-out (#39: a form it can't read is the host's)
)
FORMS = (  # where bash still runs {}: a group, a subshell, the background, a pipe, a keyword, a wrapper, a comment trap
    "{{ {}; }}",
    "( {} )",
    "{} &",
    "{} |& cat",
    "cat <({})",
    "x=$({})",
    "if true; then {}; fi",
    "for i in 1; do {}; done",
    "! {}",
    "true && {}",
    "nice {}",
    "nohup {}",
    "command {}",
    "exec {}",
    "env {}",
    "timeout 5 {}",
    "stdbuf -oL {}",
    "echo \\ # ; {}",
    "echo a \\\n# '\n{}\n# '",
)
UNREAD_FORMS = FORMS[:6]  # read only roughly: Claude Code's check decides a guarded tool's call in one (#38)


def hazard_decisions(anywhere, unread):
    """What a hazard's call may get: denied or held, and in a form read only roughly Claude Code's check (None) too,
    unless it is denied in every form (HAZARDS). Never approved."""
    return ("deny", "ask") if anywhere or not unread else ("deny", "ask", None)


def hazard(cmd, who):
    """The decision on a hazard's call: the main session's in RUN (a live marker), or the explorer's."""
    return call({"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(RUN), "agent_type": who})


def continued(cmd, k):
    """cmd with a line continuation at k, which bash removes before it reads a word."""
    return cmd[:k] + "\\\n" + cmd[k:]
