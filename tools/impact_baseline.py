#!/usr/bin/env python3
"""`python3 tools/impact_baseline.py [--model sonnet] [--budget 5] [--minutes 25] [--out FILE]`: one live
`/qa-sdet:qa-plan PROJ-1234` session on the agency-label fixture (tests/fixture-impact), scored against its answer key.

Developer tooling only (the plugin never runs it). --budget and --minutes cap this tool's spend on a live model; they
are no run budget of the plugin's own (ADR 0004 is about explorers). The plugin is this checkout's HEAD (`git
archive`, without tests/ and tools/), so commit what you mean to measure. Everything else is a sandbox in a temporary
folder:
- the config and the memory DB, through QA_SDET_CONFIG and QA_SDET_DATA, and the real ones denied by --settings;
  the user's own Claude settings and MCP servers are not loaded;
- the traced source: a copy of tests/fixture-impact/app as its own git repo, with the ticket's change in a commit
  that names PROJ-1234 (git log, show and diff are allowed);
- `acli`: a stub first on PATH, which answers the fixture's ticket and no comments and reaches no Jira.

It prints, and with --out writes (with the plan as <out>-plan.json), the session's cost, time, turns and tokens
beside the plan's score (tools/impact_score.py). No browser and no code map: qa-plan opens no browser, and the
session starts with an empty memory."""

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

ACLI_STUB = """#!/bin/sh
# acli stub for a sandboxed run: the fixture's ticket, no comments, no search hits; never a real Jira.
case "$*" in
  *"workitem view"*) cat '{ticket}' ;;
  *"comment list"*) echo '{{"comments": []}}' ;;
  *"workitem search"*) echo '[]' ;;
  *"auth status"*) echo 'Logged in (stub)' ;;
  *) echo "acli stub: no answer for: $*" >&2; exit 1 ;;
esac
"""


def git(cwd, *args):
    env = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null", "PATH": os.environ["PATH"]}
    ident = ["-c", "user.name=qa", "-c", "user.email=qa@example.com", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", *ident, *args], cwd=cwd, env=env, check=True, capture_output=True)


def source_repo(dst, key):
    """The fixture app as a git repo: the app before the ticket, then the ticket's change in a commit naming it."""
    shutil.copytree(IMPACT / "app", dst)
    change = set(key["origin"]["change_files"])
    git(dst, "init", "-q", "-b", "main")
    git(
        dst,
        "add",
        *sorted(
            str(p.relative_to(dst)) for p in dst.rglob("*") if p.is_file() and str(p.relative_to(dst)) not in change
        ),
    )
    git(dst, "commit", "-q", "-m", "agency pages: signals, schedule, reports, audit")
    git(dst, "add", "-A")
    git(dst, "commit", "-q", "-m", f"{key['ticket']}: agency admins choose what timing patterns are called")


def sandbox(tmp, key):
    src, project, data, stub = tmp / "src", tmp / "project", tmp / "data", tmp / "bin"
    source_repo(src, key)
    for d in (project, data, stub):
        d.mkdir(parents=True)
    git(project, "init", "-q")
    config = tmp / "config.json"
    config.write_text(json.dumps({
        "app": "traffic-ui", "browser": "chrome", "qaBaseUrl": "http://127.0.0.1:8765/agency/",
        "allowedHosts": ["127.0.0.1"], "sourcePaths": [str(src)],
    }))  # fmt: skip
    acli = stub / "acli"
    acli.write_text(ACLI_STUB.format(ticket=IMPACT / "ticket.json"))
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


def run(args):
    key = json.loads((IMPACT / "expected-impact.json").read_text())
    with tempfile.TemporaryDirectory(prefix="qa-impact-") as t:
        tmp = Path(t)
        src, project, data, stub, config, plugin = sandbox(tmp, key)
        home = Path.home()
        settings = {"permissions": {"deny": [
            f"Read({home}/.config/qa-sdet/**)", f"Read({home}/.local/share/qa-sdet/**)",
            f"Edit({home}/.config/qa-sdet/**)", f"Edit({home}/.local/share/qa-sdet/**)",
        ]}}  # fmt: skip
        env = {
            **{k: v for k, v in os.environ.items() if not k.startswith("QA_SDET")},
            "QA_SDET_CONFIG": str(config), "QA_SDET_DATA": str(data),
            "PATH": f"{stub}:{os.environ['PATH']}",
        }  # fmt: skip
        found = subprocess.run(["sh", "-c", "command -v acli"], env=env, capture_output=True, text=True).stdout.strip()
        if found != str(stub / "acli"):
            sys.exit(f"acli resolves to {found!r}, not the stub: stopping before any Jira call")
        cmd = [
            "claude", "-p", f"/qa-sdet:qa-plan {key['ticket']} --repo {src}",
            "--plugin-dir", str(plugin), "--model", args.model, "--output-format", "json",
            "--max-budget-usd", str(args.budget), "--add-dir", str(src), "--settings", json.dumps(settings),
            "--permission-mode", "acceptEdits", "--setting-sources", "project,local", "--strict-mcp-config",
            "--allowedTools", "Bash(qa-mem:*)", "Bash(git log:*)", "Bash(git show:*)", "Bash(git diff:*)",
            "Read", "Grep", "Glob", "Write", "Edit",
        ]  # fmt: skip
        t0 = time.monotonic()
        try:
            proc = subprocess.run(cmd, cwd=project, env=env, capture_output=True, text=True, timeout=args.minutes * 60)
            meta = json.loads(proc.stdout)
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
            "plan_written": bool(plans),
            "cost_usd": meta.get("total_cost_usd"),
            "wall_seconds": wall,
            "turns": meta.get("num_turns"),
            "tokens": {k: usage.get(k) for k in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")},
            "score": impact_score.score(plan, key),
            "impact_map": [{k: x.get(k) for k in ("id", "area", "route")} for x in plan.get("impact_map") or [] if isinstance(x, dict)],
            "case_routes": sorted({str(c.get("route")) for c in plan.get("cases") or [] if isinstance(c, dict)}),
            "reply": str(meta.get("result") or meta.get("error") or "")[-1500:],
        }  # fmt: skip
        return out, plan


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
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
