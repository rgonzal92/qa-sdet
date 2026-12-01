"""What the guard's test modules share: a sandbox (HOME, the config and the data folder in temp folders), one guard
loaded in it, the calls that ask it for a decision, and the table-driven base class. Not a test module."""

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
import unittest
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
from support import core, load_hook

EVIL, ACLI_W = "playwright-cli -s=qa goto https://evil.com", "acli jira workitem create --summary x"
EX, MAPPER = "qa-sdet:qa-explorer", "qa-sdet:qa-mapper"
PROJECTS = Path(
    os.path.realpath(core.PROJECTS)
)  # the project homes (lib's, in tests): marker, plugin log, explore runs
_ENV = {"HOME": str(HOME), "QA_SDET_DATA": str(D), "QA_SDET_CONFIG": str(CFG), "QA_SDET_PROJECTS": str(PROJECTS)}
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
gb, gf, gl, gp, gt = g.guard_bash, g.guard_files, g.guard_log, g.guard_paths, g.guard_bash.guard_tools  # its modules
restore_env()


def home(cwd):
    """The project home of a project folder, as the guard names it: its run marker, plugin log and explore runs."""
    return Path(gp.project_home(str(cwd)))


RH = home(RUN)  # RUN's home
MK, MKP = RH / ".active", RH / ".active.progress"  # RUN's run marker, and the hooks' count of its calls
MKR = os.path.relpath(MK, RUN)  # the marker as a path from RUN: ../projects/run-<hash>/.active
HR = RH / "runs/r"  # an explore run in the home (RUN/qa-out/r is a ticket's)
for _p in (
    CK.parent,
    CFG.parent,
    PROJ,
    RUN / "qa-out/r/evidence",
    RUN / "qa-out/r/.data",
    HR / "evidence",
    HR / ".data",
):
    _p.mkdir(parents=True, exist_ok=True)
for _p in (HR / "bugs", HR / "repro", HR / "scratch"):
    _p.mkdir(exist_ok=True)
CK.write_text("x")
DB.write_text("")
CFG.write_text(json.dumps({"allowedHosts": ["qa.traffic.example", "localhost"]}))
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
    """What main() prints for a Bash call, in-process: 'allow', 'deny' or None."""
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


class Case(unittest.TestCase):
    def table(self, cmds, denied, cwd=PROJ, agents=(False, True)):
        for explorer in agents:
            for cmd in cmds:
                with self.subTest(cmd=cmd, explorer=explorer):
                    (self.assertIsNotNone if denied else self.assertIsNone)(bash(cmd, cwd, explorer), cmd)
