#!/usr/bin/env python3
"""`python3 tools/impact_baseline.py [--fixture DIR] [--memory-db seed.py|db] [--model sonnet] [--budget 5] [--minutes 25]
[--out FILE]`: one live `/qa-sdet:qa-plan <its ticket>` session on a fixture (default tests/fixture-impact, the
agency-label one), scored against its answer key.

Developer tooling only (the plugin never runs it). --budget and --minutes cap this tool's spend on a live model; they
are no run budget of the plugin's own (ADR 0004 is about explorers). The plugin is this checkout's HEAD (`git
archive`, without tests/ and tools/), so commit what you mean to measure. Everything else is a sandbox in a temporary
folder:
- the config and the memory DB, through QA_SDET_CONFIG and QA_SDET_DATA, and the real ones denied by --settings;
  the user's own Claude settings and MCP servers are not loaded;
- the traced source: a copy of the fixture's app/ as its own git repo, with the ticket's change in a commit that names
  the ticket (git log, show and diff are allowed); a file in the fixture's before/ is committed first as it was;
- `acli`: a stub first on PATH, which answers the fixture's ticket.json and comments.json (none without one), no
  search hits, and reaches no Jira;
- with --memory-db, the memory the run starts with: a seed script run against the sandbox (the plugin copy's lib/ on
  PYTHONPATH, the traced folder as its argument), or a DB file copied in.

It prints, and with --out writes (with the plan as <out>-plan.json), the session's cost, time, turns and tokens
beside the plan's score (tools/impact_score.py), the plan lint's warnings on the run folder, the consumer finder's
saved walk, REPORT.md and the session's tool calls by name. No browser and no code map: qa-plan opens no browser."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import impact_score

ROOT = Path(__file__).resolve().parents[1]
IMPACT = ROOT / "tests/fixture-impact"
NO_COMMENTS = '{"comments": []}'

ACLI_STUB = """#!/bin/sh
# acli stub for a sandboxed run: the fixture's ticket and comments, no search hits; never a real Jira.
case "$*" in
  *"workitem view"*) cat '{ticket}' ;;
  *"comment list"*) cat '{comments}' ;;
  *"workitem search"*) echo '[]' ;;
  *"auth status"*) echo 'Logged in (stub)' ;;
  *) echo "acli stub: no answer for: $*" >&2; exit 1 ;;
esac
"""


def git(cwd, *args):
    env = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null", "PATH": os.environ["PATH"]}
    ident = ["-c", "user.name=qa", "-c", "user.email=qa@example.com", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", *ident, *args], cwd=cwd, env=env, check=True, capture_output=True)


def source_repo(dst, key, fixture=IMPACT):
    """The fixture app as a git repo: the app before the ticket (a change file in before/ as it was there, else
    absent), then the ticket's change in a commit naming it."""
    shutil.copytree(fixture / "app", dst)
    change = set(key["origin"]["change_files"])
    before = fixture / "before"
    old = {str(p.relative_to(before)) for p in before.rglob("*") if p.is_file()} if before.is_dir() else set()
    for rel in old:
        shutil.copy(before / rel, dst / rel)
    git(dst, "init", "-q", "-b", "main")
    git(
        dst,
        "add",
        *sorted(
            str(p.relative_to(dst))
            for p in dst.rglob("*")
            if p.is_file() and (str(p.relative_to(dst)) not in change or str(p.relative_to(dst)) in old)
        ),
    )
    git(dst, "commit", "-q", "-m", "the app before the ticket")
    for rel in old:
        shutil.copy(fixture / "app" / rel, dst / rel)
    git(dst, "add", "-A")
    git(
        dst,
        "commit",
        "-q",
        "-m",
        f"{key['ticket']}: {key.get('summary', 'agency admins choose what timing patterns are called')}",
    )


def sandbox(tmp, key, fixture=IMPACT):
    src, project, data, stub = tmp / "src", tmp / "project", tmp / "data", tmp / "bin"
    source_repo(src, key, fixture)
    for d in (project, data, stub):
        d.mkdir(parents=True)
    git(project, "init", "-q")
    config = tmp / "config/config.json"  # its own folder: the config's folder is never read as source (repo_forbidden)
    config.parent.mkdir()
    config.write_text(json.dumps({
        "app": "traffic-ui", "browser": "chrome", "qaBaseUrl": "http://127.0.0.1:8765/agency/",
        "allowedHosts": ["127.0.0.1"], "sourcePaths": [str(src)], **key.get("config", {}),
    }))  # fmt: skip
    comments = fixture / "comments.json"
    if not comments.is_file():
        comments = stub / "comments.json"
        comments.write_text(NO_COMMENTS)
    acli = stub / "acli"
    acli.write_text(ACLI_STUB.format(ticket=fixture / "ticket.json", comments=comments))
    acli.chmod(0o755)
    plugin = tmp / "plugin"
    plugin.mkdir()
    # the plugin without tests/ and tools/: the answer key and the last baseline must not be readable by the run
    paths = ["--", ".", ":(exclude)tests", ":(exclude)tools"]
    archive = subprocess.run(["git", "archive", "HEAD", *paths], cwd=ROOT, check=True, capture_output=True).stdout
    subprocess.run(["tar", "-x", "-C", str(plugin)], input=archive, check=True)
    if list(plugin.rglob("expected-impact.json")):
        sys.exit("the plugin copy holds the answer key: stopping")
    return src, project, data, stub, config, plugin


def seed_memory(memory_db, env, src, plugin, data, cfg):
    """The memory the run starts with: a seed script's writes, or a DB file copied to where qa-mem opens it."""
    seed = Path(memory_db).resolve()
    if seed.suffix == ".py":
        done = subprocess.run([sys.executable, str(seed), str(src)], env={**env, "PYTHONPATH": str(plugin / "lib")},
                              capture_output=True, text=True)  # fmt: skip
        if done.returncode:
            sys.exit(f"the memory seed failed: {done.stderr.strip()[-1500:]}")
    else:
        shutil.copy(seed, data / f"{cfg['app']}.db")


def diagnostics(project, plan, env=None, plugin=None):
    """What the run folder says beside the plan: the plan lint's warnings, the saved walk, REPORT.md and the report's
    validation warnings (the handoff's, from the sandbox's own qa-mem, after REPORT.md is read: it renders it again)."""
    sys.path.insert(0, str(ROOT / "lib"))
    from qa_sdet import plan_lint

    folders = sorted(p.parents[1] for p in project.glob("qa-out/tickets/*/.data/plan.json"))
    if not folders:
        return {"lint_warnings": [], "consumers": None, "report": "", "report_warnings": None}
    walk, report = folders[-1] / ".data/consumers.json", folders[-1] / "REPORT.md"
    written = report.read_text() if report.is_file() else ""
    handoff = ""
    if env and plugin:
        handoff = subprocess.run([str(plugin / "bin/qa-mem"), "report", "--handoff", str(folders[-1])], cwd=project,
                                 env=env, capture_output=True, text=True).stdout  # fmt: skip
    said = handoff.partition("## Report validation warnings")[2].split("\n## ")[0]
    return {
        "report_warnings": [x[2:] for x in said.splitlines() if x.startswith("- ")] if handoff else None,
        "lint_warnings": plan_lint.write_warnings(plan, folders[-1]),
        "consumers": json.loads(walk.read_text()) if walk.is_file() else None,
        "report": written,
    }


def stream(stdout):
    """(the session's result, its tool calls by name) from claude's stream-json output."""
    meta, tools = {}, {}
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get("type") == "result":
            meta = event
        for part in (event.get("message") or {}).get("content") or [] if event.get("type") == "assistant" else []:
            if isinstance(part, dict) and part.get("type") == "tool_use":
                tools[part.get("name")] = tools.get(part.get("name"), 0) + 1
    if not meta:
        raise ValueError("no result event")
    return meta, tools


def run(args):
    fixture = Path(args.fixture).resolve()
    key = json.loads((fixture / "expected-impact.json").read_text())
    with tempfile.TemporaryDirectory(prefix="qa-impact-") as t:
        tmp = Path(t)
        src, project, data, stub, config, plugin = sandbox(tmp, key, fixture)
        home = Path.home()
        settings = {"permissions": {"deny": [
            f"Read({home}/.config/qa-sdet/**)", f"Read({home}/.local/share/qa-sdet/**)",
            f"Edit({home}/.config/qa-sdet/**)", f"Edit({home}/.local/share/qa-sdet/**)",
        ]}}  # fmt: skip
        env = {
            **{k: v for k, v in os.environ.items() if not k.startswith(("QA_SDET", "QA_MEM"))},  # QA_MEM_DB: the real DB
            "QA_SDET_CONFIG": str(config), "QA_SDET_DATA": str(data),
            "PATH": f"{stub}:{os.environ['PATH']}",
        }  # fmt: skip
        found = subprocess.run(["sh", "-c", "command -v acli"], env=env, capture_output=True, text=True).stdout.strip()
        if found != str(stub / "acli"):
            sys.exit(f"acli resolves to {found!r}, not the stub: stopping before any Jira call")
        if args.memory_db:
            seed_memory(args.memory_db, env, src, plugin, data, json.loads(config.read_text()))
        cmd = [
            "claude", "-p", f"/qa-sdet:qa-plan {key['ticket']} --repo {src}",
            "--plugin-dir", str(plugin), "--model", args.model, "--output-format", "stream-json", "--verbose",
            "--max-budget-usd", str(args.budget), "--add-dir", str(src), "--settings", json.dumps(settings),
            "--permission-mode", "acceptEdits", "--setting-sources", "project,local", "--strict-mcp-config",
            "--allowedTools", "Bash(qa-mem:*)", "Bash(git log:*)", "Bash(git show:*)", "Bash(git diff:*)",
            "Read", "Grep", "Glob", "Write", "Edit",
        ]  # fmt: skip
        t0 = time.monotonic()
        tools: dict = {}
        try:
            proc = subprocess.run(cmd, cwd=project, env=env, capture_output=True, text=True, timeout=args.minutes * 60)
            meta, tools = stream(proc.stdout)
        except subprocess.TimeoutExpired:
            meta = {"error": f"stopped after {args.minutes} minutes"}
        except ValueError:
            meta = {"error": proc.stdout[-2000:] + proc.stderr[-2000:]}
        wall = round(time.monotonic() - t0)
        plans = sorted(project.glob("qa-out/tickets/*/.data/plan.json"))
        plan = json.loads(plans[-1].read_text()) if plans else {}
        usage = meta.get("usage") or {}
        out = {
            "date": time.strftime("%Y-%m-%d"),
            "plugin": subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip(),
            "model": args.model,
            "fixture": fixture.name,
            "memory_db": bool(args.memory_db),
            "plan_written": bool(plans),
            "cost_usd": meta.get("total_cost_usd"),
            "wall_seconds": wall,
            "turns": meta.get("num_turns"),
            "tokens": {k: usage.get(k) for k in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")},
            "score": impact_score.score(plan, key),
            "impact_map": [{k: x.get(k) for k in ("id", "area", "route")} for x in plan.get("impact_map") or [] if isinstance(x, dict)],
            "case_routes": sorted({str(c.get("route")) for c in plan.get("cases") or [] if isinstance(c, dict)}),
            "reply": str(meta.get("result") or meta.get("error") or "")[-1500:],
            "tool_calls": tools,
            "memory_corrections": (plan.get("source_analysis") or {}).get("memory_corrections") if isinstance(plan.get("source_analysis"), dict) else None,
            **diagnostics(project, plan, env, plugin),
        }  # fmt: skip
        return out, plan


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--fixture", default=str(IMPACT))
    ap.add_argument("--memory-db")
    ap.add_argument("--model", default="sonnet")
    ap.add_argument("--budget", type=float, default=5.0)
    ap.add_argument("--minutes", type=int, default=25)
    ap.add_argument("--out")
    args = ap.parse_args()
    out, plan = run(args)
    text = json.dumps(out, indent=2)
    print(text)
    if args.out:  # the plan beside its score, so a later scorer can read it again
        Path(args.out).write_text(text + "\n")
        Path(args.out).with_name(Path(args.out).stem + "-plan.json").write_text(json.dumps(plan, indent=2) + "\n")


if __name__ == "__main__":
    main()
