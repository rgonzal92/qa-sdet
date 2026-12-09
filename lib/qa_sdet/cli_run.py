"""Handlers of the `qa-mem` commands that need no memory DB: run folders, the browser session, reports, browser
signals and the plugin log. One function per command; `HANDLERS` maps the command names to them."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

# the rest load in the commands that use them (start-up time)
from . import core, usage  # run_folder and workspace too, in the handlers that use them (#207)

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from typing import Any


def cmd_rundir(args: list[str]) -> int | None:
    from . import ops, workspace

    o = usage.parse("rundir", args)
    if len(o["_"]) != 1 or sum(k in o for k in ("--keys", "--route", "--label")) != 1:
        raise core.BadInput(f"usage: qa-mem rundir {usage.COMMANDS['rundir']}")
    if (o.get("--init-explore") and ("--keys" in o or "--prefix" in o)) or (
        "--title" in o and not o.get("--init-explore") and "--keys" not in o
    ):
        raise core.BadInput(
            "rundir: --title names a ticket's folder (--keys) or an explore run's plan (--init-explore, for --route "
            "or --label)"
        )
    if "--target" in o and not (o.get("--init-explore") and "--label" in o):
        raise core.BadInput(
            "rundir: --target names an exploration's pages, for --init-explore with --label (--route is its one page)"
        )
    if o.get("--rename") and not ("--keys" in o and "--title" in o):
        raise core.BadInput(
            "rundir: --rename moves a ticket's folder to the name its --title gives (--keys KEY --title)"
        )
    if "--keys" in o:  # a ticket's folder is <KEY>-<slug>, reused by every re-run: one ticket each, a plan in it too
        keys = workspace.expand_keys([o["--keys"]], core.config().get("jiraKeyPrefix"))
        if len(keys) > 1:
            raise core.BadInput(
                f"rundir: one folder per ticket; make one `qa-mem rundir --keys` call per ticket ({', '.join(keys)})"
            )
        if "--prefix" in o:
            raise core.BadInput("rundir: --prefix is for --route and --label; a ticket's plan goes in its folder")
        print(ops.ticket_rundir(o["_"][0], keys[0], o.get("--title"), bool(o.get("--rename"))))
    else:
        label = workspace.run_label(None, o.get("--route"), o.get("--label"), o.get("--prefix") or "")
        run = ops.make_rundir(o["_"][0], label, plan=o.get("--prefix") == "plan-")  # a plan in qa-out, else qa-out/runs
        if o.get("--init-explore"):
            # found by audit: an empty --target read as no target, so every route was explored
            targets = [o["--route"]] if "--route" in o else [t for t in o.get("--target", []) if t.strip()]
            title = o.get("--title") or ", ".join(targets) or o["--label"]
            ops.init_explore_plan(run, o.get("--route"), title, o.get("--objective"), targets)
        print(run)
    return 0


def cmd_marker(args: list[str]) -> int | None:
    from . import ops

    o = usage.parse("marker", args[1:])
    if not args or args[0] not in ("start", "stop") or len(o["_"]) != 1:
        raise core.BadInput(f"usage: qa-mem marker {usage.COMMANDS['marker']}")
    if args[0] == "start":
        print(json.dumps(ops.marker_start(o["_"][0], o.get("--faults", False))))
    else:
        if len(o) > 1:
            raise core.BadOption("marker stop takes no options")
        ops.marker_stop(o["_"][0], reset=True)
        print("marker removed")
    return 0


def cmd_browser_open(args: list[str]) -> int | None:
    from . import session

    o = usage.parse("browser-open", args)
    if len(o["_"]) > 1:
        raise core.BadOption(f"browser-open: unexpected argument {o['_'][1]!r}")
    return session.browser_open(o["_"][0] if o["_"] else None, o.get("--session", "qa"), bool(o.get("--headed")))


def cmd_session_check(args: list[str]) -> int | None:
    from . import session

    o = usage.parse("session-check", args)
    if o["_"]:
        raise core.BadOption("session-check takes no positional arguments")
    return session.session_check(
        record=o.get("--record", False), read_build=o.get("--build", False), keep_open=o.get("--keep-open", False)
    )


def cmd_page_start(args: list[str]) -> int | None:
    from . import ops

    if len(args) != 1:
        raise core.BadInput(f"usage: qa-mem page-start {usage.COMMANDS['page-start']}")
    return ops.page_start(args[0])


def cmd_api_probe(args: list[str]) -> int | None:
    from . import probe

    o = usage.parse("api-probe", args)
    if len(o["_"]) != 2:
        raise core.BadInput(f"usage: qa-mem api-probe {usage.COMMANDS['api-probe']}")
    return probe.api_probe(o["_"][0], o["_"][1], o.get("--header", []))


def cmd_probe(args: list[str]) -> int | None:
    from . import probe

    kind, rest = (args[0], args[1:]) if args else ("", [])
    takes = kind in ("canary", "rows")  # the text typed, or the row's selector
    if kind not in probe.PAGE_PROBES or len(rest) != int(takes) or (takes and not rest[0].strip()):
        raise core.BadInput(f"usage: qa-mem probe {usage.COMMANDS['probe']}")
    res, problem = probe.page_probe(kind, rest[0] if takes else None)
    if problem:
        print(problem, file=sys.stderr)
        return 1
    print(json.dumps(res, ensure_ascii=False))
    return 0


def cmd_evidence(args: list[str]) -> int | None:
    from . import evidence

    o = usage.parse("evidence", args)
    if len(o["_"]) != 1 or "--label" not in o:
        raise core.BadInput(f"usage: qa-mem evidence {usage.COMMANDS['evidence']}")
    req = evidence.CaptureRequest(  # its targets or --no-box, one or the other: evidence._parse_targets
        selectors=tuple(o.get("--selector") or ()),
        locators=tuple(o.get("--locator") or ()),
        refs=tuple(o.get("--ref") or ()),
        no_box=bool(o.get("--no-box")),
        keep_raw=bool(o.get("--keep-raw")),
    )
    return evidence.evidence(o["_"][0], o["--label"], req)


def cmd_teardown(args: list[str]) -> int | None:
    from . import ops

    o = usage.parse("teardown", args)
    if len(o["_"]) != 3:
        raise core.BadInput(f"usage: qa-mem teardown {usage.COMMANDS['teardown']}")
    project, run, slug = o["_"]
    return ops.teardown(project, run, slug, index=not o.get("--no-index"))


def cmd_console_card(args: list[str]) -> int | None:
    from . import console_card

    o = usage.parse("console-card", args)
    if len(o["_"]) != 1:
        raise core.BadInput(f"usage: qa-mem console-card {usage.COMMANDS['console-card']}")
    return console_card.console_card(o["_"][0], o.get("--match") or "")


def cmd_report(args: list[str]) -> int | None:
    from . import run_folder

    o = usage.parse("report", args)
    if len(o["_"]) != 1:
        raise core.BadInput(f"usage: qa-mem report {usage.COMMANDS['report']}")
    from . import report, scrub

    releases: object = None
    if "--releases" in o:
        rel_path = Path(o["--releases"])
        if rel_path.is_symlink() or not rel_path.is_file():
            raise core.BadInput(f"report: --releases file not found: {rel_path}")
        raw, why = run_folder.read(rel_path)
        if why:
            raise core.BadInput(f"report: --releases {rel_path} unreadable ({why})")
        releases = scrub.redact_json(raw)
    if not o.get("--handoff"):
        print(report.write_report(o["_"][0], releases=releases))
        return 0
    path, handoff = report.write_report_with_handoff(o["_"][0], releases=releases)
    from . import approvals, runstate

    approvals.reset_run_approvals(o["_"][0])  # after the handoff, which lists this run's (ADR 0007)
    runstate.close_batch(o["_"][0])
    print(handoff + f"\nREPORT: {path}")
    return 0


def cmd_body_check(args: list[str]) -> int | None:
    from . import run_folder

    o = usage.parse("body-check", args)
    pos, want = o["_"], 1 if o.get("--all") else 2  # the run folder, and without --all the request's number
    if not o.get("--slug") or len(pos) != want or (want == 2 and not pos[1].isdigit()):
        raise core.BadInput(f"usage: qa-mem body-check {usage.COMMANDS['body-check']}")
    run_folder.require_dir(pos[0], "body-check")
    if o.get("--all"):
        from . import signals

        r = signals.sweep_bodies(o["_"][0], o["--slug"])
        bad = [x for x in r["checked"] if x[2]]
        print(
            f"body-check --all: {len(r['checked'])} bodies read, {len(bad)} with a finding"
            + (
                f", {r['gone']} with no body left (the browser drops a call's answer when the page navigates: run "
                "this before a reload)"
                if r["gone"]
                else ""
            )
            + (f", {r['unread']} not read ({r['why']})" if r["unread"] else "")
            + (f", {r['left']} left (run it again)" if r["left"] else "")
        )
        for index, what, findings in bad:
            print(f"- #{index} {what}: " + "; ".join(findings))
        if bad:
            print("A real failure is a bug; a harmless one goes in notes by its method and path as printed here.")
        return 0
    from . import signals

    if signals.credential_request(o["_"][0], o["--slug"], o["_"][1]):  # stdin left unread: nothing to store or echo
        raise core.BadInput(
            f"body-check #{o['_'][1]}: a credential call's body is never read (a sign-in, token or profile call)"
        )
    what, findings = signals.check_body(o["_"][0], o["--slug"], o["_"][1], sys.stdin.read(200_000))
    print(
        f"body-check #{o['_'][1]}"
        + (f" {what}" if what else "")
        + ": "
        + (
            "no body left to read (the browser drops a call's answer when the page navigates): not judged. Read "
            "answers before a reload, all at once: qa-mem body-check <run-folder> --slug <slug> --all"
            if findings is None
            else "nothing suspicious (no error envelope, HTML page or leak signature)"
            if not findings
            else "\n"
            + "\n".join(f"- {f}" for f in findings)
            + "\nA real failure is a bug; a harmless one goes in notes by method and path."
        )
    )
    return 0


def cmd_precheck_record(args: list[str]) -> int | None:
    o = usage.parse("precheck-record", args)
    if len(o["_"]) != 4 or "--observed" not in o:
        raise core.BadInput(f"usage: qa-mem precheck-record {usage.COMMANDS['precheck-record']}")
    try:
        idx = int(o["_"][2])
    except ValueError as e:
        raise core.BadInput(f"precheck-record: check index must be an integer >= 1, got {o['_'][2]!r}") from e
    from . import precheck

    print(
        precheck.record_check(
            o["_"][0],
            precheck.RecordInput(
                case_id=o["_"][1],
                index=idx,
                status=o["_"][3],
                observed=o["--observed"],
                tenant=o.get("--tenant") or "",
                build=o.get("--build") or "",
                busy=tuple(o.get("--busy") or ()),
                candidates=tuple(o.get("--candidate") or ()),
                timezone=o.get("--tz") or "",
            ),
        )
    )
    return 0


def cmd_precheck_block(args: list[str]) -> int | None:
    o = usage.parse("precheck-block", args)
    if len(o["_"]) != 2:
        raise core.BadInput(f"usage: qa-mem precheck-block {usage.COMMANDS['precheck-block']}")
    from . import precheck

    print(precheck.block_case(o["_"][0], o["_"][1], note=o.get("--note") or ""))
    return 0


def cmd_precheck_plans(args: list[str]) -> int | None:
    from . import run_folder

    o = usage.parse("precheck-plans", args)
    if len(o["_"]) != 1:
        raise core.BadInput(f"usage: qa-mem precheck-plans {usage.COMMANDS['precheck-plans']}")
    from . import plan_file, precheck, resolution_plans

    run = run_folder.require_dir(o["_"][0], "precheck-plans")
    plan, why = plan_file.read(run)
    if not isinstance(plan, dict):
        raise core.BadInput(f"precheck-plans: {run_folder.plan(run)} is {why or 'no JSON object'}")
    blockers = resolution_plans.propose(plan, run, tz=o.get("--tz") or "")
    unreadable = precheck.load(run).unreadable  # then propose stored nothing: said after the plans
    unstored = f"precheck-plans: nothing stored: {precheck.unreadable_said(run, unreadable)}" if unreadable else ""
    if o.get("--json"):
        print(json.dumps([b.to_json() for b in blockers], indent=1, ensure_ascii=False))
        if unstored:
            print(unstored, file=sys.stderr)
    else:
        if not blockers:
            missing = [ev for ev in precheck.evaluate(plan, run) if ev.state == "missing"]
            if missing:
                routes = ", ".join(dict.fromkeys(ev.item.route or "<route>" for ev in missing))
                print(
                    f"No failed prechecks yet; {len(missing)} live check(s) still missing a precheck result on "
                    f"{routes}. Run `qa-mem dispatch '{run}' --route '<route>' --mode precheck` first."
                )
                return 0
        print(resolution_plans.format_plans(blockers, run))
        if unstored:
            print(f"\n{unstored}")
    return 0


def cmd_precheck_apply(args: list[str]) -> int | None:
    o = usage.parse("precheck-apply", args)
    if len(o["_"]) != 3:
        raise core.BadInput(f"usage: qa-mem precheck-apply {usage.COMMANDS['precheck-apply']}")
    from . import resolution_plans

    print(resolution_plans.apply(o["_"][0], o["_"][1], o["_"][2], tz=o.get("--tz") or ""))
    return 0


def cmd_case(args: list[str]) -> int | None:
    o = usage.parse("case", args)
    if len(o["_"]) != 3 or not o.get("--slug") or "--note" not in o:
        raise core.BadInput(f"usage: qa-mem case {usage.COMMANDS['case']}")
    if "--evidence-error" in o and not o["--evidence-error"].strip():
        raise core.BadInput("case: --evidence-error needs a short reason why screenshot capture failed")
    from . import runfile

    said = runfile.CaseResult(
        o["_"][1],
        o["_"][2],
        o["--note"],
        tuple(o.get("--evidence") or ()),
        o.get("--bug") or "",
        o.get("--unannotated", False),
        o.get("--evidence-error") or "",
        o.get("--blocked-by") or "",
        tuple(o.get("--check") or ()),
        o.get("--assumption") or "",
    )
    print(runfile.set_case(o["_"][0], o["--slug"], said))
    return 0


def cmd_record(args: list[str]) -> int | None:
    o = usage.parse("record", args)
    if len(o["_"]) != 2 or not o.get("--slug"):
        raise core.BadInput(f"usage: qa-mem record {usage.COMMANDS['record']}")
    from . import runfile

    print(runfile.merge(o["_"][0], o["--slug"], o["_"][1]))
    return 0


def cmd_finish(args: list[str]) -> int | None:
    o = usage.parse("finish", args)
    if len(o["_"]) != 1 or not o.get("--slug"):
        raise core.BadInput(f"usage: qa-mem finish {usage.COMMANDS['finish']}")
    from . import runfile

    return runfile.finish(o["_"][0], o["--slug"], close=o.get("--close", False))


def cmd_run_cases(args: list[str]) -> int | None:
    o = usage.parse("run-cases", args)
    if len(o["_"]) != 1 or not o.get("--slug") or "--steps" not in o:
        raise core.BadInput(f"usage: qa-mem run-cases {usage.COMMANDS['run-cases']}")
    from . import steps

    return steps.run_cases(o["_"][0], o["--slug"], o["--steps"])


def cmd_dup_check(args: list[str]) -> int | None:
    from . import jira_dups, run_folder

    o = usage.parse("dup-check", args)
    pos, bad = o["_"], f"usage: qa-mem dup-check {usage.COMMANDS['dup-check']}"
    if o.get("--no-report") and not o.get("--all"):
        raise core.BadInput("dup-check: --no-report is only valid with --all")
    modes = sum(bool(x) for x in ("--query" in o, o.get("--all"), "--assess" in o))
    if modes > 1:
        raise core.BadInput(bad)
    if "--query" in o:
        if pos or any(k in o for k in ("--match", "--reason")):
            raise core.BadInput(bad)
        excl = [o["--exclude"]] if "--exclude" in o else []
        print(
            jira_dups.dup_query(
                o["--query"],
                jira_project=o.get("--jira-project", ""),
                exclude=excl,
                searches=o.get("--search", ()),
                enrich=not o.get("--no-enrich"),
                as_json=bool(o.get("--json")),
            )
        )
        return 0
    if o.get("--all"):
        if len(pos) != 1 or any(
            k in o for k in ("--match", "--reason", "--search", "--jira-project", "--exclude", "--no-enrich")
        ):
            raise core.BadInput(bad)
        run = run_folder.require_dir(pos[0], "dup-check")
        said, wrote = jira_dups.dup_check_all(pos[0], as_json=bool(o.get("--json")))
        if wrote and not o.get("--no-report"):  # hits saved: render report unless caller passes --no-report
            from . import report

            report.write_report(run)
        print(said)
        return 0
    if "--assess" in o:
        if len(pos) != 2 or any(k in o for k in ("--search", "--json", "--jira-project", "--exclude", "--no-enrich")):
            raise core.BadInput(bad)
        run_folder.require_dir(pos[0], "dup-check")
        print(
            jira_dups.dup_assess(
                pos[0],
                pos[1],
                o["--assess"],
                match=o.get("--match", ""),
                reason=o.get("--reason", ""),
            )
        )
        return 0
    if "--search" in o:
        if (
            len(pos) != 2
            or not re.fullmatch(r"BUG-\d+", pos[1])
            or any(k in o for k in ("--match", "--reason", "--jira-project", "--exclude", "--no-enrich"))
        ):
            raise core.BadInput(bad)
        run_folder.require_dir(pos[0], "dup-check")
        print(jira_dups.dup_check_bug(pos[0], pos[1], o["--search"], as_json=bool(o.get("--json"))))
        return 0
    # Legacy stdin pipe mode: <acli search JSON> | qa-mem dup-check <run-folder> <BUG-n>
    if len(o) > 1 or len(pos) != 2 or not re.fullmatch(r"BUG-\d+", pos[1]):
        raise core.BadInput(bad)
    run_folder.require_dir(pos[0], "dup-check")
    try:
        data = json.loads(sys.stdin.read() or "[]")
    except ValueError as e:
        raise core.BadInput(f"dup-check: stdin is not the acli search JSON ({e})") from e
    entry = jira_dups.save_dups(pos[0], {pos[1]: data})[pos[1]]
    print(jira_dups.format_summary(pos[1], entry))
    return 0


def cmd_audit_bugs(args: list[str]) -> int | None:
    from . import run_folder

    if len(args) != 1:
        raise core.BadInput(f"usage: qa-mem audit-bugs {usage.COMMANDS['audit-bugs']}")
    run_folder.require_dir(args[0], "audit-bugs", need_data=False)  # a folder made before its plan: nothing to audit
    from . import audit

    found = audit.audit_bugs(args[0])
    print(
        "\n".join(
            f"{bid}: {'CRITICAL ' if crit else ''}{text}" for bid, issues in found.items() for crit, text in issues
        )
        or "bug drafts and repro specs: nothing to fix"
    )
    return 0


def cmd_plan_find(args: list[str]) -> int | None:
    from . import runstate, workspace

    o = usage.parse("plan-find", args)
    if len(o["_"]) != 1 or sum(k in o for k in ("--keys", "--run")) != 1:
        raise core.BadInput(f"usage: qa-mem plan-find {usage.COMMANDS['plan-find']}")
    keys = workspace.expand_keys([o["--keys"]], core.config().get("jiraKeyPrefix")) if "--keys" in o else None
    print(json.dumps(runstate.plan_find(o["_"][0], keys=keys, run_dir=o.get("--run")), indent=1))
    return 0


def cmd_plan_lint(args: list[str]) -> int | None:
    """A run folder's plan lint before its run approvals are asked (references/run-setup.md, Run approvals): its test
    data, needed approvals, the dispatch gate's refusals and every warning, read only and with no memory DB made."""
    from . import plan_file, plan_lint, run_folder

    o = usage.parse("plan-lint", args)
    if len(o["_"]) != 1:
        return usage.error("plan-lint", "give one run folder")
    ids = [x for x in re.split(r"[,\s]+", o["--cases"]) if x] if "--cases" in o else None
    if ids == []:
        return usage.error("plan-lint", "--cases names no case id")
    target = Path(o["_"][0])
    if target.name == "plan.json" and target.parent.name == run_folder.DATA and not target.is_symlink():
        target = target.parent.parent
    run = run_folder.require_dir(target, "plan-lint")
    plan, why = plan_file.read(run)
    if not isinstance(plan, dict):
        raise core.BadInput(f"plan-lint: {run_folder.plan(run)} is {why or 'no JSON object'}")
    summary = plan_lint.audit_summary(plan, run, ids)
    print(json.dumps(summary, indent=1) if o.get("--json") else plan_lint.format_audit(summary))
    return 0


def cmd_trace_context(args: list[str]) -> int | None:
    """/qa-sdet:qa-plan --trace's read-only bundle: here, not in cli_memory, so a machine with no memory DB gets none made."""
    from . import trace

    o = usage.parse("trace-context", args)
    tickets, query = o.get("--tickets", "").strip(), o.get("--query", "").strip()
    if len(o["_"]) != 1 or not (tickets or query):
        raise core.BadInput(f"usage: qa-mem trace-context {usage.COMMANDS['trace-context']} (--tickets or --query)")
    bundle = trace.trace_context(
        o["_"][0], ticket_args=[tickets] if tickets else (), query=query, repos=o.get("--repo", ())
    )
    print(json.dumps(bundle, indent=1))
    return 0


def cmd_consumers(args: list[str]) -> int | None:
    """The consumer finder (ADR 0014): here, not in cli_memory, so no memory DB is made; it reads the code map's route
    and endpoint rows when there is one. `--ticket` seeds it from the commits naming the key too. `--route` walks from a
    page instead, alone, over the --repo folders, config's sourcePaths and the code map's folders. `--save` writes the
    JSON it prints to <run-folder>/.data/consumers.json."""
    from . import consumers, saved_walk, ticket_bundle, ticket_change, workspace

    o = usage.parse("consumers", args)
    if o.get("--down"):
        if {"--save", "--ticket", "--dirty"} & set(o):
            raise core.BadInput(
                "--down is a separate read-only component walk (run --ticket --save separately for the impact walk; "
                "no --save, --ticket or --dirty with --down)"
            )
        route_arg = o.get("--route", "")
        if "--route" in o:
            if o["_"] or not route_arg.strip():
                raise core.BadInput("--down --route takes one route and no file/identifier seeds")
        elif not o["_"]:
            raise core.BadInput("--down needs a file/identifier seed or --route <route>")
        repos = consumers.route_repos(ticket_bundle.explicit_repos(o.get("--repo", [])))
        if not repos:
            raise core.BadInput("--down: no source folder: give --repo <dir>, or set sourcePaths in the config")
        workspaces = o.get("--workspace", [])
        for ws in workspaces:
            if not Path(ws).expanduser().resolve().is_dir():
                raise core.BadInput(f"--workspace: folder does not exist: {ws}")
        roots = [*core.strs(core.config(), "sourceRoots"), *workspaces]
        found = consumers.find_down(o["_"], repos, route=route_arg, roots=roots)
        print(json.dumps(found, indent=1, ensure_ascii=False))
        return 0
    if "--route" in o:
        if o["_"] or {"--ticket", "--workspace", "--dirty"} & set(o):
            raise core.BadInput(
                "--route walks from one route alone: no seeds, --ticket, --workspace or --dirty with it"
            )
        if not o["--route"].strip():
            raise core.BadInput("--route needs a route: /zones, a shell route, or a section route")
        if "--save" in o:
            saved_walk.target(o["--save"], route=True)  # a wrong folder fails before the walk
        repos = consumers.route_repos(ticket_bundle.explicit_repos(o.get("--repo", [])))
        if not repos:
            raise core.BadInput("--route: no source folder: give --repo <dir>, or set sourcePaths in the config")
        found = consumers.find_route(o["--route"], repos)
        if "--save" in o:
            saved_walk.save(o["--save"], found)
        print(json.dumps(found, indent=1, ensure_ascii=False))
        return 0
    if not (o["_"] or "--ticket" in o or "--dirty" in o) or not o.get("--repo"):
        raise core.BadInput(f"usage: qa-mem consumers {usage.COMMANDS['consumers']}")
    ticket = workspace.ticket_key(o["--ticket"]) if "--ticket" in o else ""
    if "--workspace" in o and not ticket:
        raise core.BadInput("--workspace needs --ticket: its siblings are the repos whose commits name it")
    if "--save" in o:
        saved_walk.target(o["--save"])  # a wrong folder fails before the walk
    repos = ticket_bundle.explicit_repos(o["--repo"])
    roots = [*core.strs(core.config(), "sourceRoots"), *o.get("--workspace", [])] if ticket else []
    change = ticket_change.read(repos, ticket, roots, dirty="--dirty" in o)
    found = consumers.find(o["_"], change, "--dirty" in o)
    if "--save" in o:
        saved_walk.save(o["--save"], found)
    print(json.dumps(found, indent=1, ensure_ascii=False))
    return 0


def cmd_trace_out(args: list[str]) -> int | None:
    from . import trace, workspace

    o = usage.parse("trace-out", args)
    if len(o["_"]) != 1 or ("--keys" in o) == ("--label" in o) or ("--title" in o and "--keys" not in o):
        raise core.BadInput(f"usage: qa-mem trace-out {usage.COMMANDS['trace-out']}")
    keys = workspace.expand_keys([o["--keys"]], core.config().get("jiraKeyPrefix")) if "--keys" in o else []
    print(trace.trace_out(o["_"][0], keys=keys, title=o.get("--title"), label=o.get("--label")))
    return 0


def cmd_bug_context(args: list[str]) -> int | None:
    from . import bug_ticket

    o = usage.parse("bug-context", args)
    pos = o["_"]
    picked = [bool(pos[1:]), "--run" in o, "--ticket" in o, "--query" in o]
    if not pos or len(pos) > 2 or sum(picked) != 1 or (("--run" in o or "--ticket" in o) != ("--bug" in o)):
        raise core.BadInput(f"usage: qa-mem bug-context {usage.COMMANDS['bug-context']}")
    req = bug_ticket.ContextRequest(
        file=Path(pos[1]) if pos[1:] else None,
        run=o.get("--run"),
        ticket=o.get("--ticket"),
        bug=o.get("--bug"),
        query=o.get("--query", ""),
        route=o.get("--route", ""),
        dup_check=not o.get("--no-dup-check"),
        jira_project=o.get("--jira-project", ""),
        searches=tuple(o.get("--search", ())),
    )
    print(json.dumps(bug_ticket.bug_context(pos[0], req), indent=1, ensure_ascii=False))
    return 0


def cmd_bug_stage(args: list[str]) -> int | None:
    from . import bug_ticket

    o = usage.parse("bug-stage", args)
    pos, bad = o["_"], f"usage: qa-mem bug-stage {usage.COMMANDS['bug-stage']}"
    if "--discard" in o:
        if len(pos) != 1 or len(o) != 2:
            raise core.BadInput(bad)
        bug_ticket.discard_staged(pos[0], o["--discard"])
        print(f"discarded {o['--discard']}: nothing was sent to Jira")
        return 0
    if len(pos) != 2 or ("--run" in o) != ("--bug" in o):
        raise core.BadInput(bad)
    req = bug_ticket.StageRequest(
        ticket=Path(pos[1]),
        jira_project=o.get("--jira-project", ""),
        parent=o.get("--parent", ""),
        link=o.get("--link", ""),
        labels=tuple(x.strip() for v in o.get("--label", []) for x in v.split(",") if x.strip()),
        priority=o.get("--priority", ""),
        bug_hash=o.get("--bug-hash", ""),
        run=o.get("--run"),
        bug=o.get("--bug"),
        allow_duplicate=bool(o.get("--allow-duplicate")),
    )
    print(json.dumps(bug_ticket.stage_ticket(pos[0], req), indent=1, ensure_ascii=False))
    return 0


def cmd_bug_submit(args: list[str]) -> int | None:
    from . import bug_ticket

    o = usage.parse("bug-submit", args)
    if len(o["_"]) != 2 or "--confirm-hash" not in o:
        raise core.BadInput(f"usage: qa-mem bug-submit {usage.COMMANDS['bug-submit']}")
    print(json.dumps(bug_ticket.submit_ticket(o["_"][0], o["_"][1], o["--confirm-hash"]), indent=1, ensure_ascii=False))
    return 0


def cmd_setup_permissions(args: list[str]) -> int | None:

    from . import doctor

    o = usage.parse("setup-permissions", args)
    if o["_"]:
        raise core.BadInput(f"usage: qa-mem setup-permissions {usage.COMMANDS['setup-permissions']}")
    if not o.get("--apply"):
        print("\n".join(doctor.PERMISSION_RULES))
        return 0
    if "--settings" in o and not o["--settings"].strip():
        raise core.BadOption("--settings needs a path")  # an empty shell variable must not fall back to the real file
    settings = o.get("--settings") or "~/.claude/settings.json"
    added, removed = doctor.merge_permissions(settings)
    remaining = doctor.remaining_broad_rules(settings)
    done = (("added to", added), ("removed from", removed))
    lines = [f"{what} permissions.allow:\n" + "\n".join(rules) for what, rules in done if rules]
    if remaining:
        lines.append(
            "broad allow rule(s) still in permissions.allow (remove by hand; runs calls unchecked):\n"
            + "\n".join(remaining)
        )
    print("\n".join(lines) or "all rules already present, no broad rule; nothing changed")
    return 0


def _log_opts(sub: str, rest: list[str]) -> dict[str, Any]:
    """A plugin-log subcommand's options, as its part of the usage line names them; it takes no positional argument."""
    o = usage.parse("plugin-log", rest, sub)
    if o["_"]:
        raise core.BadOption(f"plugin-log {sub} takes no positional arguments")
    if o.get("--all") and "--since" in o:
        raise core.BadOption("give either --all or --since, not both")
    return o


def _log_note(rest: list[str]) -> None:
    from . import plugin_log

    o = usage.parse("plugin-log", rest, "note")
    proj = plugin_log.resolve_project(o.get("--project"))
    rec = plugin_log.add_note(proj, " ".join(o["_"]), kind=o.get("--kind") or "nuisance", severity=o.get("--severity"))
    tag = rec["kind"] + (f"/{rec['severity']}" if rec.get("severity") else "")
    ctx = f" ({rec['run']})" if rec.get("run") else ""
    print(f"logged [{tag}]{ctx} to {core.qa_out_of(proj) / plugin_log.LOG_NAME}")


def _log_analyze(rest: list[str]) -> None:
    """The whole log by default: triage right after an export still sees it; --all says the same."""
    from . import diagnostics, plugin_log

    o = _log_opts("analyze", rest)
    proj = plugin_log.resolve_project(o.get("--project"))
    print(diagnostics.analyze_project(proj, since=o.get("--since"), as_json=o.get("--json", False)), end="")


def _log_export(rest: list[str]) -> None:
    from . import digest, plugin_log

    o = _log_opts("export", rest)
    if o.get("--clear") and o.get("--preview"):
        raise core.BadOption("--clear drops what an export reported, and --preview reports nothing")
    res = digest.export_digest(
        plugin_log.resolve_project(o.get("--project")),
        all_events=o.get("--all", False),
        since=o.get("--since"),
        preview=o.get("--preview", False),
        stdout=o.get("--stdout", False),
        clear=o.get("--clear", False),
    )
    if (o.get("--preview") or o.get("--stdout")) and res["markdown"]:
        print(res["markdown"], end="")
    else:
        print(res["summary"])


def _log_show(rest: list[str]) -> None:
    from . import plugin_log

    o = _log_opts("show", rest)
    limit = usage.count(o, "--limit", 2000) if "--limit" in o else 30
    if "--limit" in o and limit < 1:
        raise core.BadInput("--limit must be a whole number >= 1")
    proj = plugin_log.resolve_project(o.get("--project"))
    print(plugin_log.show_log(proj, limit=limit, event_type=o.get("--type"), run=o.get("--run")))


def _log_clear(rest: list[str]) -> None:
    from . import plugin_log

    o = _log_opts("clear", rest)
    print(plugin_log.clear_log(plugin_log.resolve_project(o.get("--project"))))


PLUGIN_LOG = {"note": _log_note, "analyze": _log_analyze, "export": _log_export, "show": _log_show, "clear": _log_clear}


def cmd_plugin_log(args: list[str]) -> int | None:
    if not args or args[0] not in PLUGIN_LOG:
        raise core.BadInput(f"usage: qa-mem plugin-log {usage.COMMANDS['plugin-log']}")
    PLUGIN_LOG[args[0]](args[1:])
    return 0


def cmd_init_status(args: list[str]) -> int | None:
    from . import ingest

    if len(args) != 1:
        return usage.error("init-status")
    print(json.dumps(ingest.init_status(args[0]), indent=1))
    return 0


def cmd_doctor(args: list[str]) -> int | None:
    from . import doctor

    o = usage.parse("doctor", args)
    if o["_"]:
        raise core.BadOption(f"unexpected argument {o['_'][0]!r}")
    return 1 if doctor.doctor(as_json=bool(o.get("--json"))) else 0  # 1: setup gaps (usage.ANSWER_EXITS)


def cmd_browsers(args: list[str]) -> int | None:  # what C1 offers when it asks which browser to use
    from . import doctor

    for name, (ok, how) in doctor.installed_browsers().items():
        print(f"{name:8} {'installed' if ok else 'missing  '}  {how}")
    print("(firefox and webkit mean Playwright's own builds; a system Firefox can't be driven)")
    return 0


def cmd_hash(args: list[str]) -> int | None:  # same normalisation as ingest, so draft and DB hashes match
    from . import bug_memory, scrub

    if len(args) < 2:
        return usage.error("hash")
    route, symptom = core.norm_route(args[0]), core.cap(scrub.redact(" ".join(args[1:])))
    con = core.connect_ro()  # read-only: another page's bug may hold this hash (#182); no DB, no bug yet
    if con is None:
        print(core.bug_hash(route, symptom))
        return 0
    try:
        print(bug_memory.new_hash(con, route, symptom))
    finally:
        con.close()
    return 0


def cmd_agents(args: list[str]) -> int | None:
    from . import subagents

    o = usage.parse("agents", args)
    if o["_"]:
        raise core.BadOption(f"unexpected argument {o['_'][0]!r}")
    platform = o.get("--platform") or "active"
    if platform not in ("active", "all", *subagents.PLATFORMS):
        raise core.BadOption(f"--platform takes claude, pi or all, not {platform!r}")
    text, bad = subagents.format_table(core.config(), platform, as_json=bool(o.get("--json")))
    print(text)
    return 1 if bad else 0  # 1: an agent can't run with this config (usage.ANSWER_EXITS)


def cmd_login_finish(args: list[str]) -> int | None:
    from . import session

    o = usage.parse("login-finish", args)
    if o["_"]:
        raise core.BadOption(f"unexpected argument {o['_'][0]!r}")
    return session.login_finish(read_build=bool(o.get("--build")))


def cmd_session_close(args: list[str]) -> int | None:
    from . import session

    if args:
        raise core.BadOption(f"unexpected argument {args[0]!r}")
    return session.session_close()


def cmd_session_reset(args: list[str]) -> int | None:
    from . import session

    if args:
        raise core.BadOption(f"unexpected argument {args[0]!r}")
    return session.session_reset()


def cmd_codemap_scan(args: list[str]) -> int | None:
    """`qa-mem codemap-scan`: here, not only in cli_memory, so `--dry-run` stays read-only with no DB created."""
    from . import cli_memory

    if usage.parse("codemap-scan", args).get("--dry-run"):
        return cli_memory.cmd_codemap_scan_dry(args)
    con = core.connect()
    try:
        return cli_memory.cmd_codemap_scan(con, "codemap-scan", args)
    finally:
        con.close()


def cmd_where(args: list[str]) -> int | None:
    print(core.db_path())
    return 0


def cmd_inbox(args: list[str]) -> int | None:
    from . import inbox

    o = usage.parse("inbox", args)
    if len(o["_"]) != 1:
        return usage.error("inbox")
    if not o.get("--stdin"):  # the search and bug-sync with acli itself
        from . import cli_memory

        con = core.connect()
        try:
            return cli_memory.cmd_inbox_sync(con, o["_"][0])
        finally:
            con.close()
    try:
        data = json.loads(sys.stdin.read())
    except (OSError, ValueError, RecursionError) as e:  # RecursionError: garbage nested too deep
        raise core.BadInput(f"inbox: can't read Jira JSON ({e})") from e
    parsed = inbox.parse_inbox(data)  # bad input fails before the DB is opened
    con = core.connect()
    try:
        text, archive_res = inbox.inbox_run(con, o["_"][0], parsed, core.config().get("jiraKeyPrefix"))
        # as the sync prints it, all on stdout: the inbox and its Next line, then the archive lines, then the path
        note = inbox.format_archive_summary(archive_res)
        print(text.rstrip("\n") + "\n")
        if note:
            print(note)
        print(f"qa-mem inbox: wrote {inbox.inbox_path(Path(o['_'][0]).resolve())}")
    finally:
        con.close()
    return 0


HANDLERS = {
    "bug-context": cmd_bug_context,
    "bug-stage": cmd_bug_stage,
    "bug-submit": cmd_bug_submit,
    "codemap-scan": cmd_codemap_scan,
    "init-status": cmd_init_status,
    "doctor": cmd_doctor,
    "browsers": cmd_browsers,
    "hash": cmd_hash,
    "where": cmd_where,
    "login-finish": cmd_login_finish,
    "session-close": cmd_session_close,
    "session-reset": cmd_session_reset,
    "agents": cmd_agents,
    "inbox": cmd_inbox,  # the commands that need no memory DB
    "rundir": cmd_rundir,
    "marker": cmd_marker,
    "browser-open": cmd_browser_open,
    "session-check": cmd_session_check,
    "page-start": cmd_page_start,
    "api-probe": cmd_api_probe,
    "probe": cmd_probe,
    "evidence": cmd_evidence,
    "teardown": cmd_teardown,
    "console-card": cmd_console_card,
    "report": cmd_report,
    "body-check": cmd_body_check,
    "case": cmd_case,
    "precheck-record": cmd_precheck_record,
    "precheck-block": cmd_precheck_block,
    "precheck-plans": cmd_precheck_plans,
    "precheck-apply": cmd_precheck_apply,
    "record": cmd_record,
    "finish": cmd_finish,
    "run-cases": cmd_run_cases,
    "dup-check": cmd_dup_check,
    "audit-bugs": cmd_audit_bugs,
    "plan-find": cmd_plan_find,
    "plan-lint": cmd_plan_lint,
    "trace-context": cmd_trace_context,
    "consumers": cmd_consumers,
    "trace-out": cmd_trace_out,
    "setup-permissions": cmd_setup_permissions,
    "plugin-log": cmd_plugin_log,
}
