#!/usr/bin/env python3
"""`python3 tools/bench_browser.py [--json] [--repeat N] [--modes wrapper,default]`: how long qa-sdet's browser work takes
against tests/fixture in a real browser (playwright-cli and Chrome or Edge), and the guard hook's latency.

Developer tooling only (the plugin never runs it). Everything runs in a temporary folder: HOME, the XDG folders, the
config, the data folder and the memory DB are the sandbox's, so neither the user's QA sign-in nor a browser of a live
run is touched, and its browser is closed whatever happens. qa-mem's commands run in this process against the lib/ of
the checkout this file sits in (a copy in another checkout measures that one); between two runs the client's caches
are dropped, as a new qa-mem process starts without them.

Per scenario it prints the median, min and max time, the browser commands qa-mem sent (`calls`) and how many of them
started a process (`spawns`), the `.playwright-cli/page-*.yml` snapshots written, and whether the result was right.
Modes: `wrapper` (QA_SDET_PW_CLIENT=0: playwright-cli itself), `node` (its client through node), `default` (what a run
uses)."""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import io
import json
import os
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SANDBOX_VARS = ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_RUNTIME_DIR")
CLIENT_ENV = "QA_SDET_PW_CLIENT"
MODES = {"wrapper": "0", "default": None}  # playwright-cli itself; its client started with node
TWO_SOURCES = [{"type": "selector", "value": "#build"}, {"type": "url", "value": "/modules/version.txt"}]
HOOK_SAMPLES = 10


def sandbox(t: Path) -> None:
    """Every folder qa-sdet and playwright-cli use, inside t; set before qa_sdet is imported (it reads them then)."""
    for k in SANDBOX_VARS:
        (t / k.lower()).mkdir(mode=0o700)
        os.environ[k] = str(t / k.lower())
    os.environ.update(
        QA_SDET_CONFIG=str(t / "config" / "config.json"),
        QA_SDET_DATA=str(t / "data" / "qa-sdet"),
        QA_MEM_DB=str(t / "m.db"),
    )
    for k in ("CLAUDE_PROJECT_DIR", "PLAYWRIGHT_CLI_SESSION", "PWTEST_DAEMON_SESSION_DIR", CLIENT_ENV):
        os.environ.pop(k, None)


def load_lib():
    """qa_sdet from this checkout's lib/ and the fixture server module."""
    sys.path.insert(0, str(ROOT / "lib"))
    from qa_sdet import cli, core, doctor, session

    spec = importlib.util.spec_from_file_location("fixture_serve", ROOT / "tests" / "fixture" / "serve.py")
    serve = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(serve)  # type: ignore[union-attr]
    return cli, core, doctor, session, serve


class Bench:
    """The sandbox's browser, fixture server and project folder, and the samples taken."""

    def __init__(self, t: Path, repeat: int):
        self.t, self.repeat, self.results = t, repeat, []
        self.cli, self.core, doctor, self.session, serve = load_lib()
        self.browser = next((b for b, (ok, _) in doctor.installed_browsers(("chrome", "msedge")).items() if ok), None)
        self.httpd = serve.server()
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.proj = t / "proj"
        (self.proj / "qa-out").mkdir(parents=True)
        os.chdir(self.proj)  # playwright-cli writes .playwright-cli/ into the folder it runs in
        self.run_dir = self.proj / "qa-out" / "2026-12-02-bench"
        for sub in ("bugs", "evidence", "repro", ".data", "scratch"):
            (self.run_dir / sub).mkdir(parents=True)
        self.config()
        self.sample: dict = {}
        self.n = 0

    def config(self, **extra):
        cfg = {
            "app": "fixture",
            "browser": self.browser,
            "qaBaseUrl": self.base,
            "allowedHosts": ["127.0.0.1", "localhost"],
            "ssoHost": "login.example.com",
            "buildSource": {"type": "selector", "value": "#build"},
        }
        self.core.CONFIG.parent.mkdir(parents=True, exist_ok=True)
        self.core.CONFIG.write_text(json.dumps(cfg | extra))

    def mode(self, name: str) -> None:
        """The client mode for the next commands, with every cache of the client dropped (a fresh qa-mem process)."""
        value = MODES[name]
        if value is None:
            os.environ.pop(CLIENT_ENV, None)
        else:
            os.environ[CLIENT_ENV] = value
        self.fresh()

    def fresh(self) -> None:
        self.session._client_found.clear()

    def open(self, path: str) -> dict:
        cfg, hosts = self.session.qa_config("bench")
        return self.session.start_at(cfg, hosts, self.base + path)

    def qa_mem(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def snapshots(self) -> int:
        return len(list((self.proj / ".playwright-cli").glob("page-*.yml")))

    def timed(self, fn):
        """fn() timed, with the browser commands it sent and the processes those started counted."""
        session, counts = self.session, {"calls": 0, "spawns": 0}
        real_pw_run, real_run = session.pw_run, subprocess.run

        def pw_run(*a, **kw):
            counts["calls"] += 1
            return real_pw_run(*a, **kw)

        def run(*a, **kw):
            counts["spawns"] += 1
            return real_run(*a, **kw)

        session.pw_run, subprocess.run = pw_run, run
        yml, start = self.snapshots(), time.perf_counter()
        try:
            return fn()
        finally:
            self.sample = {"ms": (time.perf_counter() - start) * 1000, **counts, "yml": self.snapshots() - yml}
            session.pw_run, subprocess.run = real_pw_run, real_run

    def measure(self, name: str, mode: str, scenario) -> None:
        """scenario(self, n) -> (ok, detail), `repeat` times in `mode`; one sample each from its timed() call. n is new
        on every run of every scenario: what one run saves (a note, a slug's bodies) never meets the next."""
        samples, ok, detail = [], True, ""
        for _ in range(self.repeat):
            self.mode(mode)
            self.n += 1
            try:
                good, said = scenario(self, self.n)
            except Exception as e:  # noqa: BLE001 - a scenario that breaks is a failed result, not a stopped bench
                good, said = False, f"{type(e).__name__}: {e}"
            samples.append(self.sample)
            ok, detail = ok and good, detail or ("" if good else said)
        self.results.append(summary(name, mode, samples, ok, detail))

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self.session.close_qa(self.session.pw_env())
        self.fresh()
        self.httpd.shutdown()
        self.httpd.server_close()


def summary(name: str, mode: str, samples: list[dict], ok: bool, detail: str) -> dict:
    ms = [s.get("ms", 0.0) for s in samples] or [0.0]
    last = samples[-1] if samples else {}
    return {
        "scenario": name,
        "mode": mode,
        "median_ms": round(statistics.median(ms), 1),
        "min_ms": round(min(ms), 1),
        "max_ms": round(max(ms), 1),
        "calls": last.get("calls", 0),
        "spawns": last.get("spawns", 0),
        "yml": last.get("yml", 0),
        "ok": ok,
        "detail": detail[:200],
    }


# ---------- the scenarios: each (bench, repetition) -> (ok, what went wrong) ----------
def pw_command(*args: str, want: str):
    def scenario(b: Bench, _n: int):
        b.open("/gql.html")
        b.fresh()
        r = b.timed(lambda: b.session.pw_run(["-s=qa", *args], b.session.pw_env(), 60))
        return r.returncode == 0 and want in r.stdout, f"exit {r.returncode}: {(r.stderr or r.stdout)[:120]}"

    return scenario


def page_start(warm: bool):
    def scenario(b: Bench, _rep: int):
        b.config(buildSource=TWO_SOURCES)
        try:
            if warm:
                b.open("/index.html")
            else:
                b.session.close_qa(b.session.pw_env())
            b.fresh()
            code, out, err = b.timed(lambda: b.qa_mem("page-start", b.base + "/console/schedules"))
        finally:
            b.config()
        res = json.loads(out or "{}")
        return code == 0 and res.get("build") == "1.0.0+schedules-1.0", f"exit {code}: {(err or out)[:120]}"

    return scenario


def qa_mem_on(path: str, argv: tuple, check):
    """One qa-mem command on a page opened before the timing starts; check(code, out, err) says whether it is right."""

    def scenario(b: Bench, n: int):
        b.open(path)
        b.fresh()
        words = [a.replace("<BASE>", b.base).replace("<RUN>", str(b.run_dir)).replace("<N>", str(n)) for a in argv]
        code, out, err = b.timed(lambda: b.qa_mem(*words))
        return check(code, out, err), f"exit {code}: {(err or out)[:160]}"

    return scenario


def probe_json(key: str, want):
    def check(code, out, _err):
        return code == 0 and want(json.loads(out).get(key))

    return check


def run_cases(path: str, script, want: str, may_change=None):
    """`qa-mem run-cases` on a page dispatched for it; script(rep) is the step script."""

    def scenario(b: Bench, rep: int):
        slug = dispatch(b, path, may_change)
        b.open(path)
        b.fresh()
        steps = json.dumps(script(rep))
        code, out, err = b.timed(lambda: b.qa_mem("run-cases", str(b.run_dir), "--slug", slug, "--steps", steps))
        return code == 0 and want in out.replace(f"b{rep}", "b<n>"), f"exit {code}: {(err or out)[-200:]}"

    return scenario


def dispatch(b: Bench, route: str, may_change=None) -> str:
    case = {"ticket": "P-1", "ac": "AC-1", "route": route, "steps": ["Open"], "expected": "Shown"}
    plan = {
        "kind": "ticket",
        "tickets": [{"key": "P-1", "summary": "Bench", "acs": [{"id": "AC-1", "text": "Bench"}]}],
        "cases": [{**case, "id": "TC-1", "title": "One"}],
        "approvals": {"reviewed": True, "items": []},  # the run's approval review happened: it needs none
        **({"may_change": may_change} if may_change else {}),
    }
    (b.run_dir / ".data" / "plan.json").write_text(json.dumps(plan))
    code, out, err = b.qa_mem("dispatch", str(b.run_dir), "--route", route, "--mode", "ticket")
    if code:
        raise RuntimeError(f"dispatch failed: {err}")
    return json.loads(out)["slug"]


FRAME = 'locator("#prefs").contentFrame().'
PREFERENCES = lambda _rep: {
    "TC-1": [
        ["select", FRAME + 'getByLabel("Time zone")', "Europe/Madrid"],
        {"check": FRAME + 'getByLabel("Time zone")', "read": "value", "expect": "Europe/Madrid"},
        {"check": FRAME + 'getByRole("heading")', "read": "text", "expect": "Preferences"},
        {"check": FRAME + 'getByRole("option")', "read": "count", "expect": "2"},
    ]
}
SEARCH = lambda _rep: {
    "TC-1": [
        ["type", 'getByLabel("Search devices")', "Camera"],
        {"check": 'locator("#count")', "read": "text", "expect": "2 devices"},
        {"check": 'getByRole("listitem")', "read": "count", "expect": "2"},
        ["type", 'getByLabel("Search devices")', "S"],
        {"check": 'locator("#count")', "read": "text", "expect": "3 devices"},
    ]
}
BUTTON = 'getByRole("button", {{ name: "{}" }})'.format
# late.html: a NO MATCH in a dialog a later step closes (its image), and captures right after a type and a hover
LATE_NO_MATCH = lambda _rep: {
    "TC-1": [["click", BUTTON("Edit limit")], {"check": 'locator("#speed")', "read": "value", "expect": "130",
             "timeout": 0.5}, ["click", BUTTON("Close")]],
}  # fmt: skip
LATE_CAPTURES = lambda _rep: {
    "TC-1": [["type", 'getByLabel("Search")', "Camera"],
             {"capture": "filtered", "target": 'locator("#list")', "label": "List filtered to cameras"},
             ["hover", BUTTON("Info")], {"capture": "tip", "target": 'locator("#tip")', "label": "Tooltip on hover"}],
}  # fmt: skip


def notes(rep: int) -> dict:
    """notes.html's lost edit (tests/test_browser.py RunCases): save, edit, save, reload; a name per repetition."""
    name = f"qa-sdet-b{rep}"
    press = lambda label: ["click", f'getByRole("button", {{ name: "{label}" }})']
    row = f'getByRole("row", {{ name: "{name}" }})'
    priority = {"check": f'{row}.locator("td").nth(1)', "read": "text", "expect": "normal", "timeout": 2}
    return {
        "TC-1": [press("Add note"), ["type", 'getByLabel("Name")', name], ["select", 'getByLabel("Priority")', "high"],
                 press("Save"), {"check": 'locator("#toast")', "read": "text", "expect": f"Saved note {name}"},
                 ["click", f'{row}.getByRole("button", {{ name: "Edit" }})'],
                 ["select", 'getByLabel("Priority")', "normal"], press("Save"), priority, ["reload"], priority],
    }  # fmt: skip


def browser_scenarios() -> list:
    """(name, scenario, modes): the single commands in every mode, the workflows in the run's own and node."""
    json_ok = probe_json
    return [
        ("open /gql.html", lambda b, _r: (bool(b.timed(lambda: b.open("/gql.html")).get("build")), ""), ("default",)),
        ("cmd requests --all", pw_command("requests", "--all", want="/graphql"), ("wrapper", "default")),
        (
            "cmd eval document.title",
            pw_command("--raw", "eval", "document.title", want="Notes"),
            ("wrapper", "default"),
        ),
        ("cmd snapshot", pw_command("snapshot", want="- "), ("wrapper", "default")),
        ("page-start cold /console/schedules", page_start(False), None),
        ("page-start warm /console/schedules", page_start(True), None),
        ("probe broken /leaks.html", qa_mem_on("/leaks.html", ("probe", "broken"), json_ok("hits", bool)), None),
        ("probe narrow /form.html", qa_mem_on("/form.html", ("probe", "narrow"), json_ok("restored", bool)), None),
        ("probe dark /form.html", qa_mem_on("/form.html", ("probe", "dark"), json_ok("light", bool)), None),
        ("probe map /map.html", qa_mem_on("/map.html", ("probe", "map"), json_ok("links", bool)), None),
        (
            "api-probe /remote.html (frame)",
            qa_mem_on("/remote.html", ("api-probe", "GET", "<BASE>/api/notes"), json_ok("status", (200).__eq__)),
            None,
        ),
        (
            "body-check --all /gql.html",
            qa_mem_on(
                "/gql.html",
                ("body-check", "<RUN>", "--slug", "bench<N>", "--all"),
                lambda code, out, _e: code == 0 and "4 bodies read, 3 with a finding" in out,
            ),
            None,
        ),
        ("run-cases /console/preferences", run_cases("/console/preferences", PREFERENCES, "'2' match"), None),
        ("run-cases /search.html (debounce)", run_cases("/search.html", SEARCH, "'3 devices' match"), None),
        (
            "run-cases /notes.html 11 steps",
            run_cases("/notes.html", notes, "'high' NO MATCH ('normal')", ["create and edit notes named qa-sdet-b<n>"]),
            None,
        ),
        ("run-cases /late.html NO MATCH image", run_cases("/late.html", LATE_NO_MATCH, "evidence/TC-1.png"), None),
        ("run-cases /late.html captures", run_cases("/late.html", LATE_CAPTURES, "evidence/TC-1-tip.png"), None),
    ]


def evidence_scenario(b: Bench, _rep: int):
    b.open("/evidence.html")
    b.fresh()
    png = b.run_dir / "evidence" / "BUG-1.png"
    png.unlink(missing_ok=True)
    code, out, err = b.timed(lambda: b.qa_mem("evidence", str(png), "--selector", "#late", "--label", "bench"))
    return code == 0 and png.is_file(), f"exit {code}: {(err or out)[:160]}"


def run_browser(b: Bench, modes: list[str], only: list[str]) -> None:
    scenarios = browser_scenarios()
    if importlib.util.find_spec("PIL"):  # without Pillow, evidence takes the highlight path: another workflow
        scenarios.append(("evidence --selector /evidence.html", evidence_scenario, None))
    for name, scenario, own_modes in scenarios:
        for mode in (own_modes or modes) if not only or any(w in name for w in only) else ():
            b.measure(name, mode, scenario)
            print(f"  {name} [{mode}]: {b.results[-1]['median_ms']} ms", file=sys.stderr, flush=True)


# ---------- the guard hook ----------
HOOK_CALLS = {
    "hook non-QA Bash (ls)": {"tool_name": "Bash", "tool_input": {"command": "ls -la"}},
    "hook QA Bash (snapshot)": {"tool_name": "Bash", "tool_input": {"command": "playwright-cli -s=qa snapshot"}},
    "hook QA Bash 6 segments": {
        "tool_name": "Bash",
        "tool_input": {
            "command": "playwright-cli -s=qa snapshot && playwright-cli -s=qa find 'Save' && date -u && "
            "qa-mem probe broken && sleep 1 && playwright-cli -s=qa console error"
        },
    },
    "hook explorer Read": {"tool_name": "Read", "tool_input": {"file_path": "<RUN>/bugs/BUG-1.md"}},
    "hook explorer jq .env": {"tool_name": "Bash", "tool_input": {"command": "jq -r '.env.url' <RUN>/.data/plan.json"}},
}


def run_hooks(b: Bench) -> None:
    """pretooluse.py as Claude Code starts it (a new process a call), from the bench's project folder."""
    for name, call in HOOK_CALLS.items():
        data = json.loads(json.dumps(call).replace("<RUN>", str(b.run_dir)))
        data |= {"cwd": str(b.proj)} | ({"agent_type": "qa-explorer"} if "explorer" in name else {})
        times, decisions = [], set()
        for _ in range(HOOK_SAMPLES):
            start = time.perf_counter()
            r = subprocess.run(
                [sys.executable, str(ROOT / "hooks" / "pretooluse.py")],
                input=json.dumps(data),
                capture_output=True,
                text=True,
                timeout=30,
            )
            times.append({"ms": (time.perf_counter() - start) * 1000})
            out = json.loads(r.stdout) if r.stdout.strip() else {}
            decisions.add(out.get("hookSpecificOutput", {}).get("permissionDecision", "none"))
        b.results.append(summary(name, "decision=" + ",".join(sorted(decisions)), times, r.returncode == 0, ""))


def table(results: list[dict]) -> str:
    head = f"{'scenario':42} {'mode':16} {'median':>8} {'min':>8} {'max':>8} {'calls':>5} {'spawns':>6} {'yml':>4}  ok"
    rows = [
        f"{r['scenario'][:42]:42} {r['mode'][:16]:16} {r['median_ms']:8.1f} {r['min_ms']:8.1f} {r['max_ms']:8.1f} "
        f"{r['calls']:5} {r['spawns']:6} {r['yml']:4}  {'ok' if r['ok'] else 'FAIL ' + r['detail']}"
        for r in results
    ]
    return "\n".join([head, *rows])


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--json", action="store_true", help="print the results as JSON")
    ap.add_argument("--repeat", type=int, default=3, help="runs of each browser scenario (default 3)")
    ap.add_argument(
        "--modes", default="wrapper,default", help="the client modes of the workflows (default wrapper,default)"
    )
    ap.add_argument("--no-browser", action="store_true", help="the guard hook only")
    ap.add_argument("--only", default="", help="comma-separated words: only the browser scenarios naming one")
    args = ap.parse_args(argv)
    modes = [m for m in args.modes.split(",") if m]
    if bad := [m for m in modes if m not in MODES]:
        ap.error(f"unknown mode {bad[0]!r}: one of {', '.join(MODES)}")
    cwd = os.getcwd()
    with tempfile.TemporaryDirectory(prefix="qa-sdet-bench-") as tmp:
        sandbox(Path(tmp))
        b = Bench(Path(tmp), max(1, args.repeat))
        try:
            run_hooks(b)
            if not args.no_browser and b.browser:
                run_browser(b, modes, [w for w in args.only.split(",") if w])
            elif not args.no_browser:
                print("bench: no Chrome or Edge found: browser scenarios skipped", file=sys.stderr)
        finally:
            b.close()
            os.chdir(cwd)
    print(json.dumps(b.results, indent=1) if args.json else table(b.results))
    return 0 if all(r["ok"] for r in b.results) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
