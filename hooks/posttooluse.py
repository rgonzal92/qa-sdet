"""PostToolUse and PostToolUseFailure entry point (hooks.json): feedback an agent can still act on, as additionalContext.
A failed Bash call fires only PostToolUseFailure.
- A qa-mapper hears at once when the code map it just wrote can't be saved. At its stop it could be too late: a parallel
  mapper's stop hook may have read the file first.
- A file written in a run folder is checked as it lands: a bug draft or repro spec (references/bug-draft.md), a run JSON
  (the shape ingest needs), a plan.json (case ids), so the agent fixes it while its context is still there. A bug draft
  that looks like a NOT A BUG or an already fixed bug in memory says so (a read-only lookup; it never blocks the write).
- An explorer's Bash and Write calls are counted in qa-out/.active.progress: one whose same playwright-cli command failed
  3 times since its last real progress hears to change approach, and 8 browser calls in a row without progress (a spin)
  get one nudge. Each line has the time the call ended: with the guard's request line it is the run's trace. In ticket
  mode, 10 calls or 2 minutes after every given case has a status get one nudge to run `qa-mem finish`. A browser call
  that skipped a person's action (a fill, a mousedown, an eval that clicks, submits or sends events) gets one nudge a
  kind naming the person's way.
Feedback is best effort: any problem here means no feedback, never a failed tool call."""

import contextlib
import hashlib
import io
import json
import os
import re
import shlex
import sys
import time

HERE = os.path.dirname(os.path.realpath(__file__))
CODE_MAP = re.compile(r"code-map-(frontend|backend|tests)(-\d+)?\.json")
STUCK_AFTER = 3
SPIN_AFTER = 8  # playwright-cli calls in a row with no progress
NOVELTY_WINDOW = 12  # a call repeated within this many playwright-cli calls is no progress
# ticket mode: the calls, or seconds, after every given case has a status before the explorer hears to run qa-mem finish
EXTRAS_CALLS, EXTRAS_S = 10, 120
AGENTS = ("qa-explorer",)
# calls that only look: they are never progress by themselves
OBSERVE = {"snapshot", "find", "eval", "requests", "console", "screenshot", "tab-list", "network", "pdf"}
PROGRESS_CAP = 1 << 20
PW_CALL = re.compile(r"playwright-cli\s+(?:-s=\S+\s+)?(?:--raw\s+)?([\w-]+)(?:\s+(\S+))?")
# every verb a call ran, for the trace: a browser verb as it is, a qa-mem one as qa-mem:<verb>; never an argument
VERBS = re.compile(
    r"playwright-cli\s+(?:-s=\S+\s+)?(?:--raw\s+)?([a-z][a-z-]*)|(?<![\w.-])qa-mem[\"']?\s+([a-z][a-z-]*)"
)
RESULT_CALL = re.compile(r"(?<![\w.-])qa-mem[\"']?\s+(case|record)\b")  # a call that records a result in the run file
# an eval that acts for the user: a script's click, submit or event, or a value set past the field's own setter
DOM_ACT = re.compile(r"\.(?:dispatchEvent|requestSubmit|submit|click)\s*\(|getOwnPropertyDescriptor")
# a browser call that skipped a person's action, and the person's way (each a nudge once a run: it can be a justified
# exception, references/playwright-cli-tips.md "Human-like interaction and exceptions", so it is never refused)
SHORTCUTS = {
    "fill": "qa-sdet: `fill` sets a whole value without a key, so a field that reacts to keys (a mask, a time of parts, "
    "an autocomplete) hides its bug. Type as a person: `click` the field, `press Control+a` and `press Backspace` when "
    'it holds text, then `type \'<text>\'` (run-cases: `["type", "<locator>", "<text>"]`). Keep `fill` for a color, '
    "date or range input no key can set, or setup that is not under test.",
    "mousedown": "qa-sdet: `mousedown` presses wherever the pointer is, past the checks a click makes (shown, enabled, "
    "not covered). Act on the element: `click`, `dblclick`, `drag`, `hover`, and `mousewheel` to scroll.",
    "eval_dom": "qa-sdet: that eval clicked, submitted or sent events by script, which skips what a person meets (a "
    "covered or disabled control, the keys and pointer events). Act with `click`, `type`, `press`, `select`; a script "
    'submit only for a server-boundary probe whose keys the page blocks (tips file, "Server-boundary probes").',
}
QA_TOOL_RE = re.compile(r"(?<![.\w])playwright-cli|\bacli\b|(?<![\w.-])qa-mem(?![\w-])")


def _qa_out(data):
    """The project's qa-out, where the plugin log is."""
    proj = os.environ.get("CLAUDE_PROJECT_DIR") or (data.get("cwd") if isinstance(data, dict) else None) or os.getcwd()
    return os.path.join(str(proj), "qa-out")


def _log_event(qa_out, event_type, fields):
    """One plugin-log event; during a live run, of that run (no `run`, or the same one): its run, slug and run id."""
    try:
        _lib()
        from qa_sdet import plugin_log

        live = plugin_log.active_run_context(qa_out)
        if live and fields.get("run") in (None, live["run"]):
            fields = {**live, **{k: v for k, v in fields.items() if v is not None}}
        plugin_log.append_event(qa_out, event_type, fields, create=False)
    except Exception:  # noqa: BLE001, S110 - logging is best effort
        pass


def role(data):
    return str(data.get("agent_type") or "").strip().lower().split(":")[-1].strip()


def code_map_feedback(data):
    tin = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
    f = tin.get("file_path")
    if not isinstance(f, str) or not CODE_MAP.fullmatch(os.path.basename(f)):
        return None
    sys.path.insert(0, os.path.join(os.path.dirname(HERE), "lib"))
    from pathlib import Path

    from qa_sdet import ingest

    p = Path(str(data.get("cwd") or os.getcwd()), f)
    with contextlib.redirect_stderr(
        io.StringIO()
    ):  # its notes are for the user's terminal; the agent gets the error below
        ingest.ingest_pending(p.parent)
    err = ingest.parked(p)  # whoever read it first: a sibling's hook may have parked it a moment ago
    if not err:
        return None
    _log_event(
        p.parent.parent if p.parent.name == "init" else _qa_out(data),
        "nudge",
        {"agent": "qa-mapper", "kind": "code_map_lint", "run": "init", "detail": f"{p.name}: {err}"},
    )
    refs = os.path.join(os.path.dirname(HERE), "references", "code-map.md")
    return (
        f"qa-sdet memory could not save {p.name}: {err}. Fix the rows or fields it names (rules: {refs}) with Edit, "
        "or Write the whole file again; it is re-read automatically."
    )


def _lib():
    lib = os.path.join(os.path.dirname(HERE), "lib")
    if lib not in sys.path:
        sys.path.insert(0, lib)


def draft_match(name, text):
    """Advice when the bug draft just written looks like a bug the user marked NOT A BUG, or one fixed before: a read-only
    look at the memory DB (qa-mem bug-match's lookup), never a block. None for no match, no DB, a busy or broken one."""
    title, route = re.match(r"#[ \t]+(.+)", text), re.search(r"\*\*Route:\*\*\s*(\S+)", text)
    if not title or not route:
        return None
    actual = re.search(r"^## Actual[ \t]*\n(.*?)(?=(?:^## )|\Z)", text, re.M | re.S)
    net = re.search(r"Network:\s*`?([A-Z]+ /[^\s`]+)", text)
    try:
        from qa_sdet import core, memory

        con = core.connect_ro(timeout=1)
        if con is None:
            return None
        try:
            hits = [
                x
                for _, x in memory.bug_matches(
                    con,
                    route.group(1),
                    f"{title.group(1)} {(actual.group(1) if actual else '')[:300]}",
                    net.group(1) if net else None,
                )
                if x["status"] in memory.MATCH_ADVICE
            ][:2]
        finally:
            con.close()
    except Exception:  # noqa: BLE001 - a lookup that fails is no advice
        return None
    if not hits:
        return None
    cmd = f"`qa-mem bug-match '{route.group(1)}' '<symptom>'`"
    # what to do when it is that bug: qa-explorer.md (a fixed one back is a regression, a NOT A BUG is left out) and the
    # stop check (audit.verify_run: every draft left in bugs/ is listed in the run file's bugs)
    then = {
        "FIXED": "record it in `bugs` (qa-mem record) with its hash {h}, its card severity, classification CONFIRMED and "
        f"draft_path bugs/{name}, and keep this draft short, saying it is back, with **qa-mem hash:** {{h}}",
        "INVALID": "remove this draft and its spec, leave it out of `bugs` and say so in notes",
    }
    return (
        f"qa-sdet: {name[:-3]} looks like "
        + "; ".join(
            f"{x['hash']} ({x['page']} {memory.core.short(x['title'], 60)}): {memory.MATCH_ADVICE[x['status']]}"
            for x in hits
        )
        + f". Check it with {cmd}; "
        + "; ".join(f"if it is {x['hash']}, " + then[x["status"]].format(h=x["hash"]) for x in hits)
        + "."
    )


def may_change_cut(ops, plan):
    """What of plan.json's `may_change` no brief passes on to the explorer, as warnings. Found by audit: lines past the
    limit never reached the brief's MAY CHANGE block, and the cases that needed them ended BLOCKED with no word why."""
    extra, long = ops.may_change_cut(plan)
    n, chars = ops.MAY_CHANGE_LINES, ops.LINE_CHARS
    out = []
    if extra:
        out.append(
            f"`may_change` has {n + extra} lines: a brief passes on only the first {n}; the other {extra} are not passed "
            "to the explorer, so a case that needs one ends BLOCKED. Merge or drop lines."
        )
    if long:
        what, rest, it = (
            ("1 `may_change` line is", "the rest of it is", "it")
            if long == 1
            else (f"{long} `may_change` lines are", "the rest of each is", "them")
        )
        out.append(
            f"{what} over {chars} characters: a brief passes on only the first {chars}; {rest} not passed to the "
            f"explorer. Shorten {it}."
        )
    return out


def file_lint(data):
    """Problems of a draft, spec, run JSON or plan.json just written into a run folder, as one note; else None."""
    tin = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
    f = tin.get("file_path")
    if not isinstance(f, str):
        return None
    from pathlib import Path

    p = Path(str(data.get("cwd") or os.getcwd()), f)
    where, name = p.parent.name, p.name
    kind = (
        "draft"
        if where == "bugs" and re.fullmatch(r"BUG-\d+\.md", name)
        else "spec"
        if where == "repro" and re.fullmatch(r"BUG-\d+\.spec\.ts", name)
        else "run"
        if where == ".data" and re.fullmatch(r"run-.+\.json", name)
        else "plan"
        if where == ".data" and name == "plan.json"
        else None
    )
    if not kind:
        return None
    _lib()
    from qa_sdet import core

    if not core.is_run_dir(p.parent.parent):  # qa-out/<run>/ or qa-out/runs/<run>/
        return None
    try:
        text = p.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return None
    _lib()
    from qa_sdet import audit, ingest, results

    qa_out, run_name = p.parent.parent.parent, p.parent.parent.name
    note = None
    if kind in ("draft", "spec"):
        problems = [t for _, t in (audit.draft_issues(text) if kind == "draft" else audit.spec_issues(text))]
        rules = os.path.join(os.path.dirname(HERE), "references", "bug-draft.md")
        notes = [
            f"qa-sdet: {name}: {'; '.join(problems)}. Fix it (rules: {rules}) and Write it again."
            if problems
            else None,
            draft_match(name, text) if kind == "draft" else None,
        ]
        note = " ".join(x for x in notes if x) or None
    else:
        try:
            doc = json.loads(text)
        except (ValueError, RecursionError) as e:
            note = f"qa-sdet: {name} is not valid JSON ({e}); Write the whole file again."
        else:
            if kind == "run":
                try:
                    ingest.check_run(doc)
                except ValueError as e:
                    rules = os.path.join(os.path.dirname(HERE), "references", "run-json.md")
                    note = f"qa-sdet: memory can't save {name}: {e}. Fix that field (rules: {rules}) and Write the whole file again."
            else:
                from qa_sdet import ops

                warnings = []
                results.merged_cases(doc if isinstance(doc, dict) else {}, [], warnings)
                if isinstance(doc, dict) and ops.may_change(doc)[1]:  # an approval the tool can't read approves nothing
                    warnings.append(
                        "`may_change` must be a list of plain lines, one change the user approved each (no `none`, no "
                        "number, no object): the brief says MAY CHANGE: nothing for what it can't read."
                    )
                if isinstance(doc, dict):
                    warnings += may_change_cut(ops, doc)
                note = f"qa-sdet: {name}: {' '.join(warnings)}" if warnings else None
    if note:
        _log_event(
            qa_out,
            "nudge",
            {"agent": role(data) or "main", "kind": "file_lint", "file_kind": kind, "run": run_name, "detail": note},
        )
    return note


def read_progress(path, expires):
    """This run's records in qa-out/.active.progress (one JSON object per line), not through a planted link or FIFO."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            text = f.read(PROGRESS_CAP).decode("utf-8", "replace")
    except OSError:
        return []
    recs = []
    for line in text.splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if isinstance(r, dict) and r.get("e") == expires:
            recs.append(r)
    return recs


def append_progress(path, expires, rec):
    """One O_APPEND write of one short line: calls running in parallel add to it without losing each other's lines."""
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps({"e": expires, **rec}, separators=(",", ":")) + "\n")
    except OSError:
        pass


def classify(data, recs):
    """What this call was, for the progress file. p: real progress (a file written, or a successful interaction that
    isn't a repeat of one of the last NOVELTY_WINDOW playwright-cli calls): it clears the failure and spin counts."""
    tin = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
    if data.get("tool_name") == "Write":
        return {"t": "w", "p": 1}  # a new file
    cmd = " ".join(str(tin.get("command") or "").split())
    ok = data.get("hook_event_name") != "PostToolUseFailure"
    calls = PW_CALL.findall(cmd)
    # never the text: it can hold a typed value (guard_log.call_key: the request line's key, so the trace pairs the two)
    key = hashlib.sha1(cmd.encode("utf-8", "replace"), usedforsecurity=False).hexdigest()[:12]
    ran = " ".join(pw or f"qa-mem:{mem}" for pw, mem in VERBS.findall(cmd)[:12])
    verbs = {"v": ran} if ran else {}
    if not calls:  # qa-mem and the rest: a turn, but not a browser call; an evidence image or a result is new
        return {
            "t": "o",
            "k": key,
            "ok": int(ok),
            "p": int(ok and bool(re.search(r"\bqa-mem\s+(evidence|case|record|run-cases)\b", cmd))),
            **verbs,
        }
    seen = {r.get("k") for r in [r for r in recs if r.get("t") == "pw"][-NOVELTY_WINDOW:]}
    interacts = any(verb not in OBSERVE for verb, _ in calls)
    return {
        "t": "pw",
        "s": " ".join(x for x in calls[0] if x),
        "k": key,
        "ok": int(ok),
        "p": int(ok and interacts and key not in seen),
        **verbs,
    }


def replay(recs):
    """(playwright-cli calls since the last progress, failures per call since then, nudges given)."""
    spin = 0
    fails, given = {}, set()
    for r in recs:
        if r.get("t") == "q":  # the guard's request line: the trace's, never a turn of its own
            continue
        if r.get("t") == "n":
            if r.get("n") == "stuck":
                fails.pop(r.get("k") or r.get("s"), None)
            else:
                given.add(r.get("n"))
            continue
        if r.get("p"):
            fails.clear()
            spin = 0
        elif r.get("t") == "pw":
            spin += 1
            if not r.get("ok"):
                same = r.get("k") or r.get("s")  # the whole call: `s` cuts a locator at its first space
                fails[same] = fails.get(same, 0) + 1
    return spin, fails, given


def slow_word(data, recs, rec):
    """What kept the guard from approving this Bash call, so that Claude Code's own permission check ran (a program
    such as `jq`, a shape such as a loop, or the held kind of a call the user was asked about), as the guard's request
    line for it says (guard_log.trace_request: `w` of a line with d c). The line is this call's (`rec`, its result
    line) by tool_use_id, else by the command's key, the newest first (the pairing ops._trace_totals uses). None for an
    approved or a denied call, and when the guard wrote no line for it."""
    if data.get("tool_name") != "Bash":
        return None
    asked = [r for r in reversed(recs) if r.get("t") == "q"]
    tid, key = rec.get("id"), rec.get("k")
    line = next((r for r in asked if tid and r.get("id") == tid), None) or next(
        (r for r in asked if key and r.get("k") == key), None
    )
    return str(line["w"]) if line and line.get("d") == "c" and line.get("w") else None


def cases_done(data, m, recs=()):
    """The given cases are done as of this call, so the trace's time after its line is what the run spent beyond them:
    a `qa-mem case` or `record` that left every case the brief gave (this attempt's, on a resumed page) with a status
    in the run file, the first time only; or a Write of the run file (an explorer from before the tool wrote it)."""
    tin = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
    if not (m.get("run_dir") and m.get("slug")):
        return False
    want = os.path.join(str(m["run_dir"]), ".data", f"run-{m['slug']}.json")
    if data.get("tool_name") == "Write":
        f = tin.get("file_path")
        import guard_paths

        return isinstance(f, str) and os.path.realpath(
            os.path.join(guard_paths.cwd_of(data), guard_paths.clean(f))
        ) == os.path.realpath(want)
    if (
        data.get("hook_event_name") == "PostToolUseFailure"
        or not RESULT_CALL.search(str(tin.get("command") or ""))
        or any(r.get("f") == "run" for r in recs)
    ):
        return False
    _lib()
    from qa_sdet import core, results

    given = results.given_cases(m["run_dir"], str(m["slug"]))
    prior = results.load_json(os.path.join(str(m["run_dir"]), ".data", f"prior-{m['slug']}.json"), [])
    if isinstance(prior, dict) and isinstance(prior.get("given"), list):
        given = [c for c in given if c in {str(x) for x in prior["given"]}]
    run = results.load_json(want, [])
    said = {str(c.get("id")) for c in results.entries(run, "cases") if core.case_status(c.get("status"))}
    return bool(given) and set(given) <= said


def extras_note(path, m, recs, who, given):
    """Ticket mode, once: the given cases have a status (cases_done's mark) and the calls since then reached
    EXTRAS_CALLS, or EXTRAS_S seconds by their progress times, with no `qa-mem finish` among them. A nudge, never a deny:
    the time after the cases was half a measured ticket run."""
    if m.get("mode") != "ticket" or not (m.get("run_dir") and m.get("slug")) or "extras" in given:
        return None
    at = next((i for i, r in enumerate(recs) if r.get("f") == "run"), None)
    after = [r for r in recs[at + 1 :] if r.get("t") in ("pw", "w", "o")] if at is not None else []
    # a finish that failed (`ok` 0: a PostToolUseFailure) saved nothing and closed nothing: it is no finish
    if not after or any("qa-mem:finish" in str(r.get("v") or "").split() and r.get("ok", 1) for r in after):
        return None
    try:
        secs = float(after[-1]["ts"]) - float(recs[at]["ts"])
    except (KeyError, TypeError, ValueError):
        secs = 0.0
    if len(after) < EXTRAS_CALLS and secs < EXTRAS_S:
        return None
    state, claim = path.with_name(".active.progress"), f"{os.getpid()}-{time.time_ns()}"
    append_progress(state, m.get("expires"), {"t": "n", "n": "extras", "c": claim})
    # calls sent together run their hooks side by side, each having read the file before the other's line: the first
    # claim in the file speaks, the others stay silent
    first = next(
        (r for r in read_progress(state, m.get("expires")) if r.get("t") == "n" and r.get("n") == "extras"), None
    )
    if first is not None and first.get("c") != claim:
        return None
    _log_event(
        path.parent,
        "nudge",
        {
            "agent": who,
            "kind": "extras",
            "detail": f"{len(after)} calls, {round(secs)} s after the given cases",
            "count": len(after),
            "run": os.path.basename(str(m["run_dir"])),
            "slug": m["slug"],
        },
    )
    out = str(m["run_dir"]).replace("'", "'\\''")
    return f"qa-sdet: extras budget spent: run qa-mem finish '{out}' --slug {m['slug']}"


def shortcut_notes(data, path, m, who, given):
    """The nudge for each kind of shortcut (SHORTCUTS) this successful call took that the run has not heard yet; each
    one is marked in the progress file and logged."""
    tin = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
    cmd = str(tin.get("command") or "")
    if data.get("hook_event_name") == "PostToolUseFailure" or "playwright-cli" not in cmd:
        return []
    verbs = {pw for pw, _ in VERBS.findall(cmd) if pw}
    took = {
        "fill": "fill" in verbs,
        "mousedown": "mousedown" in verbs,
        "eval_dom": "eval" in verbs and DOM_ACT.search(cmd),
    }
    notes = []
    for kind in (k for k in SHORTCUTS if took[k] and f"shortcut:{k}" not in given):
        notes.append(SHORTCUTS[kind])
        append_progress(path.with_name(".active.progress"), m.get("expires"), {"t": "n", "n": f"shortcut:{kind}"})
        run = os.path.basename(m["run_dir"]) if m.get("run_dir") else None
        fields = {"agent": who, "kind": "interaction_shortcut", "shortcut": kind, "detail": kind, "run": run}
        _log_event(path.parent, "nudge", {**fields, "slug": m.get("slug")})
    return notes


def run_feedback(data, who):
    """Count this call in the run's progress file, then: the same failing call repeated, or a spin; a word that sent it
    to the slow check; a ticket run's extras budget spent."""
    sys.path.insert(0, HERE)
    import guard_paths

    path, m = guard_paths.read_marker(guard_paths.cwd_of(data))
    if not path:
        return None
    state, expires = path.with_name(".active.progress"), m.get("expires")
    recs = read_progress(state, expires)
    rec = classify(data, recs) | {"ts": round(time.time(), 3)}
    if data.get("tool_use_id"):
        rec["id"] = guard_paths.clean(data["tool_use_id"])[:64]
    if cases_done(data, m, recs):
        rec["f"] = "run"
    append_progress(state, expires, rec)
    spin, fails, given = replay(recs + [rec])
    notes, sig, same = [], rec.get("s"), rec.get("k") or rec.get("s")
    run_name = os.path.basename(m["run_dir"]) if m.get("run_dir") else None
    if sig and fails.get(same, 0) >= STUCK_AFTER:
        # a chain's exit is its last command's: never name the look in front of it as what failed
        tin = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
        label = (
            f"`{sig}`" if len(PW_CALL.findall(str(tin.get("command") or ""))) < 2 else f"this call (`{rec.get('v')}`)"
        )
        notes.append(
            f"qa-sdet: {label} failed {fails[same]} times since you last got anywhere. Change approach: take a fresh "
            "`snapshot` or `find '<text on the element>'` for its ref (an element in a frame needs a ref), or mark "
            "the case BLOCKED with why and go on."
        )
        append_progress(state, expires, {"t": "n", "n": "stuck", "s": sig, "k": same})  # it counts again from here
        _log_event(
            path.parent,
            "nudge",
            {
                "agent": who,
                "kind": "stuck",
                "detail": sig,
                "count": fails[same],
                "run": run_name,
                "slug": m.get("slug"),
            },
        )
    elif spin >= SPIN_AFTER and "spin" not in given:
        notes.append(
            f"qa-sdet: your last {spin} browser calls opened no new page state, sent no new interaction and wrote no "
            "file. If you are not in the middle of a check, change approach: another heuristic or element, or wrap up "
            "and list what you did not test in not_tested."
        )
        append_progress(state, expires, {"t": "n", "n": "spin"})
        _log_event(
            path.parent,
            "nudge",
            {
                "agent": who,
                "kind": "spin",
                "detail": f"{spin} calls without progress",
                "count": spin,
                "run": run_name,
                "slug": m.get("slug"),
            },
        )
    word = slow_word(data, recs, rec)
    held = {guard_paths.RISKY_WORD: "a click on a control named Delete or Remove"}
    if word not in held and os.environ.get("QA_SDET_HOST") == "pi":
        word = None  # Pi has no permission check of its own to wait for
    if word and f"slow:{word}" not in given:
        notes.append(
            f"qa-sdet: {held[word]} is never approved at once: the user is asked to confirm it."
            if word in held
            else f"qa-sdet: `{word}` sent that call to Claude Code's own permission check (about 5 s, against under 1 "
            "for an approved call). Approved at once: `playwright-cli`, `qa-mem` and `sleep` up to 30, joined by `;` or "
            "`&&` and piped into `grep`, `head`, `tail`, `sed -n 'N,Mp'`, `cut`, `sort`, `uniq`, `wc`, `tr`, `awk` or `jq` "
            "(printing options only), with `|| true` and no variable, loop, `$(…)`, `{a,b}` list or `cd` to another folder."
        )
        append_progress(state, expires, {"t": "n", "n": f"slow:{word}"})
        _log_event(
            path.parent,
            "nudge",
            {"agent": who, "kind": "slow_call", "detail": word, "run": run_name, "slug": m.get("slug")},
        )
    notes += shortcut_notes(data, path, m, who, given)
    notes.append(extras_note(path, m, recs + [rec], who, given))
    return " ".join(x for x in notes if x) or None


def empty_search(raw, err):
    """grep found nothing: exit 1 with no other text, and grep is the last command of the call's last pipeline (whose
    exit the shell reports for the whole call). An answer, not a failure."""
    if not isinstance(err, str) or not re.fullmatch(r"(?i)\s*(?:exit(?: code)?:?\s*1)?\s*", err):
        return False
    try:
        lex = shlex.shlex(raw.replace("\n", ";"), posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        words = list(lex)
    except ValueError:  # an unclosed quote: whatever failed, it wasn't only a search
        return False
    last, start = None, True
    for w in words:
        if w and set(w) <= set(";&|()"):  # a list or pipeline operator: the next word runs a command
            start = True
        elif start:
            last, start = w, False
    return os.path.basename(last or "") in ("grep", "egrep", "fgrep")


def _log_tool_failure(data, who):
    """A failed call worth a `tool_fail`: a QA agent's, or a Bash call of a QA tool; a Write or Edit with its file."""
    tin = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
    raw = str(tin.get("command") or "")
    cmd = " ".join(raw.split())
    tool = data.get("tool_name")
    if who not in ("qa-explorer", "qa-mapper") and (tool != "Bash" or not QA_TOOL_RE.search(cmd)):
        return
    err = data.get("error") or data.get("tool_response") or ""
    if tool == "Bash" and empty_search(raw, err):
        return
    if isinstance(err, (dict, list)):
        err = json.dumps(err, ensure_ascii=False, default=str)
    what = (
        {"cmd": cmd} if tool == "Bash" else {"tool": tool, "file": str(tin.get("file_path") or tin.get("path") or "")}
    )
    _log_event(_qa_out(data), "tool_fail", {"agent": who or "main", **what, "error": str(err)})


def main():
    data = None
    try:
        data = json.load(sys.stdin)
        note = None
        who = role(data) if isinstance(data, dict) else ""
        tool = data.get("tool_name") if isinstance(data, dict) else None
        if isinstance(data, dict) and data.get("hook_event_name") == "PostToolUseFailure":
            _log_tool_failure(data, who)
            if tool != "Bash":  # a Write or Edit that failed wrote nothing: nothing to count or check
                return 0
        if tool in ("Bash", "Write") and who in AGENTS:
            note = (
                " ".join(x for x in (run_feedback(data, who), file_lint(data) if tool == "Write" else None) if x)
                or None
            )
        elif tool in ("Write", "Edit") and who == "qa-mapper":  # Edit: its fix of a rejected map
            note = code_map_feedback(data)
        elif tool == "Write":
            note = file_lint(data)
        if note:
            event = "PostToolUseFailure" if data.get("hook_event_name") == "PostToolUseFailure" else "PostToolUse"
            print(json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": note}}))
    except Exception as e:  # noqa: BLE001 - feedback is best effort
        try:
            _log_event(
                _qa_out(data),
                "hook_error",
                {
                    "hook": "posttooluse",
                    "agent": role(data) if isinstance(data, dict) else "main",
                    "error_type": type(e).__name__,
                    "detail": str(e),
                },
            )
        except Exception:  # noqa: BLE001, S110
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
