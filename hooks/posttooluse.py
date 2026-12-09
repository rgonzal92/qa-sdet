"""PostToolUse and PostToolUseFailure entry point (hooks.json): feedback an agent can still act on, as additionalContext.
A failed Bash call fires only PostToolUseFailure.
- A qa-mapper hears at once when the code map it just wrote can't be saved. At its stop it could be too late: a parallel
  mapper's stop hook may have read the file first.
- A file written or edited in a run folder is checked as it lands: a bug draft or repro spec (references/bug-draft.md),
  a plan.json (case ids, may_change, approvals), so the agent fixes it while its context is still there; a plan.json is saved to
  memory at once (no main-session Stop hook does it later). A bug draft that looks like a NOT A BUG or an already fixed
  bug in memory says so (a read-only lookup; it never blocks the write).
- During a live run an explorer's calls get one line each in qa-out/.active.progress, the time the call ended: with the
  guard's request line it is the run's call trace (run-cases' first-case skip, plugin-log analyze). No nudges: a run
  goes until the agent reaches its verdict (AGENTS.md).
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

if sys.version_info < (3, 12):  # noqa: UP036 - lib needs 3.12: an older python3 gets no note, no traceback
    sys.exit(0)

HERE = os.path.dirname(os.path.realpath(__file__))
CODE_MAP = re.compile(r"code-map-(frontend|backend|tests)(-\d+)?\.json")
AGENTS = ("qa-explorer",)
PW_CALL = re.compile(r"playwright-cli\s+(?:-s=\S+\s+)?(?:--raw\s+)?([\w-]+)(?:\s+(\S+))?")
# every verb a call ran, for the trace: a browser verb as it is, a qa-mem one as qa-mem:<verb>; never an argument
VERBS = re.compile(
    r"playwright-cli\s+(?:-s=\S+\s+)?(?:--raw\s+)?([a-z][a-z-]*)|(?<![\w.-])qa-mem[\"']?\s+([a-z][a-z-]*)"
)
QA_TOOL_RE = re.compile(r"(?<![.\w])playwright-cli|\bacli\b|(?<![\w.-])qa-mem(?![\w-])")


def _qa_out(data):
    """The project's qa-out, where the plugin log is: the nearest one at or above the project (or the working folder,
    a run folder too), as lib finds it (guard_paths.qa_out_of)."""
    sys.path.insert(0, HERE)
    import guard_paths

    proj = os.environ.get("CLAUDE_PROJECT_DIR") or (data.get("cwd") if isinstance(data, dict) else None) or os.getcwd()
    return guard_paths.qa_out_of(str(proj))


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
    _lib()
    from pathlib import Path

    from qa_sdet import codemap

    p = Path(str(data.get("cwd") or os.getcwd()), os.path.expanduser(f))  # Pi sends `~/…` as written
    try:  # this file alone, in memory: no DB, no lock, no sibling's map (SubagentStop saves it)
        cm = json.loads(p.read_text(encoding="utf-8-sig"))
        codemap.validate_codemap(cm, codemap.load_scan(cm, p))
        return None
    except OSError:
        return None
    except (ValueError, RecursionError) as e:
        err = f"not valid JSON ({e})" if isinstance(e, json.JSONDecodeError) else str(e)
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
    from qa_sdet import bug_draft

    # only a title on line 1, as the format puts it: a `# ` line further down may be anything (a fenced comment), and
    # advice on it would be wrong; the lint asks for the title, and the next write is matched
    title, draft = bug_draft.first_title(text), bug_draft.parse(text)
    if not title or not draft.route:
        return None
    try:
        from qa_sdet import core, memory

        con = core.connect_ro(timeout=1)
        if con is None:
            return None
        try:
            hits = [
                x
                for _, x in memory.bug_matches(con, draft.route, f"{title} {draft.actual[:300]}", draft.network or None)
                if x["status"] in memory.MATCH_ADVICE
            ][:2]
        finally:
            con.close()
    except Exception:  # noqa: BLE001 - a lookup that fails is no advice
        return None
    if not hits:
        return None
    cmd = f"`qa-mem bug-match '{draft.route}' '<symptom>'`"
    # what to do when it is that bug: qa-explorer.md (a fixed one back is a regression, a NOT A BUG is left out) and the
    # stop check (audit.owed: every draft left in bugs/ is listed in the run file's bugs)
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


def file_lint(data):
    """Problems of a draft, spec or plan.json just written or edited in a run folder, as one note; else None. A valid
    plan.json is saved to memory at once."""
    tin = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
    f = tin.get("file_path")
    if not isinstance(f, str):
        return None
    from pathlib import Path

    p = Path(str(data.get("cwd") or os.getcwd()), os.path.expanduser(f))  # Pi sends `~/…` as written
    where, name = p.parent.name, p.name
    kind = (
        "draft"
        if where == "bugs" and re.fullmatch(r"BUG-\d+\.md", name)
        else "spec"
        if where == "repro" and re.fullmatch(r"BUG-\d+\.spec\.ts", name)
        else "plan"
        if name == "plan.json"  # in a run folder's data folder: checked once lib is loaded
        else None
    )
    if not kind:
        return None
    _lib()
    from qa_sdet import core, run_folder

    if kind == "plan" and p != run_folder.plan(p.parent.parent):
        return None
    if not core.is_run_dir(p.parent.parent):  # a run folder in qa-out/tickets/, qa-out/runs/ or qa-out/
        return None
    try:
        text = p.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return None
    _lib()
    from qa_sdet import audit, bug_draft, ingest

    qa_out, run_name = core.qa_out_of(p.parent.parent), p.parent.parent.name
    lint_note, match_note = None, None
    if kind in ("draft", "spec"):
        problems = [t for _, t in (bug_draft.lint(text) if kind == "draft" else audit.spec_issues(text))]
        rules = os.path.join(os.path.dirname(HERE), "references", "bug-draft.md")
        lint_note = (
            f"qa-sdet: {name}: {'; '.join(problems)}. Fix it (rules: {rules}) with Edit or Write." if problems else None
        )
        match_note = draft_match(name, text) if kind == "draft" else None
        note = " ".join(x for x in (lint_note, match_note) if x) or None
    else:
        from qa_sdet import plan_file, plan_lint

        try:
            doc = plan_file.parse(text)  # scrubbed: the lint quotes the plan's words
        except (ValueError, RecursionError) as e:
            lint_note = f"qa-sdet: {name} is not valid JSON ({e}); Write the whole file again."
        else:
            warnings = plan_lint.write_warnings(doc, p.parent.parent)
            lint_note = f"qa-sdet: {name}: {' '.join(warnings)}" if warnings else None
            with contextlib.redirect_stderr(io.StringIO()):  # its notes are the user's terminal's
                ingest.ingest_pending(qa_out, only=p)
            held = _trace_held(p) if name == "plan.json" else ""
            if held:
                lint_note = " ".join(x for x in (lint_note, held) if x)
        note = lint_note
    who = role(data) or "main"
    if lint_note:
        _log_event(
            qa_out,
            "nudge",
            {"agent": who, "kind": "file_lint", "file_kind": kind, "run": run_name, "detail": lint_note},
        )
    if match_note:
        _log_event(
            qa_out,
            "nudge",
            {"agent": who, "kind": "draft_match", "run": run_name, "detail": match_note},
        )
    return note


def _trace_held(plan):
    """The note for a plan whose trace a dirty repo held back or that skipped anchoring files, else ''."""
    from qa_sdet import ingest

    why = ingest.held_trace(plan)
    if why:
        return f"qa-sdet: plan.json's trace was not kept in memory ({why}); it is kept at the next ingest once that repo is clean."
    skipped = ingest.skipped_trace(plan)
    if skipped:
        return (
            f"qa-sdet: plan.json's trace was not stored in memory ({skipped}); use explicit "
            '{"repo": "<abs>", "src": "<rel>"} entries for traced files.'
        )
    return ""


def append_progress(path, expires, rec):
    """One O_APPEND write of one short line: calls running in parallel add to it without losing each other's lines."""
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps({"e": expires, **rec}, separators=(",", ":")) + "\n")
    except OSError:
        pass


# guard.PW_VALUE_OPTS: playwright-cli's options before the verb that take a value (the guard is not loaded here)
PW_VALUE_OPTS = set("-s --session --browser --config --device --profile --user-data-dir --cdp --endpoint".split())
SHELL_OPS = set(";&|()")  # a word of these only: a list or pipeline operator (a redirection has < or > too)
TO_FILE = (">", ">>", ">|", "&>", "&>>")  # a redirection of the output to a file


def _shell_words(raw):
    """The command's words, each operator and redirection a word of its own; plain words when a quote is left open."""
    try:
        lex = shlex.shlex(raw.replace("\n", ";"), posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        return list(lex)
    except ValueError:
        return raw.split()


def _pw_args(words):
    """(the words of one playwright-cli call up to the next command, whether its output went to a file): a
    redirection, its file descriptor and its target are no word of the call."""
    args, to_file, k = [], False, 0
    while k < len(words) and not (words[k] and set(words[k]) <= SHELL_OPS):
        if set(words[k]) <= set("<>&|") and set(words[k]) & set("<>"):
            fd = args.pop() if args and args[-1].isdigit() else "1"
            to_file |= fd == "1" and words[k] in TO_FILE
            k += 2
            continue
        args.append(words[k])
        k += 1
    return args, to_file


def _after_options(args, value_opts):
    """(the options, the index of each positional word) of `args`: an option's value is neither."""
    opts, pos, skip = set(), [], False
    for n, a in enumerate(args):
        if skip:
            skip = False
        elif a.startswith("-"):
            opts.add(a.split("=", 1)[0])
            skip = a in value_opts
        else:
            pos.append(n)
    return opts, pos


TARGETED = {"click": 1, "dblclick": 1, "hover": 1, "select": 1, "check": 1, "uncheck": 1, "fill": 1, "drag": 2}
PW_VERB_VALUE_OPTS = {"--button", "--modifiers", "--position", "--timeout", "--delay"}
LEAVES = {"go-back", "go-forward", "tab-select"}  # to a page the hook can't name
LOCATOR_FORM = re.compile(r"(?:[A-Za-z_$][\w$]*\.)*(?:getBy\w+|locator)\(")


def _pw_targets(raw):
    """[(verb, [its locator words], url)] of each playwright-cli call in the command: a targeted act's locator(s), an
    eval's element; a goto's URL. Never a ref."""
    words, out = _shell_words(raw), []
    for i, w in enumerate(words):
        if os.path.basename(w) != "playwright-cli":
            continue
        args = _pw_args(words[i + 1 :])[0]
        pos = _after_options(args, PW_VALUE_OPTS)[1]
        if not pos:
            continue
        verb = args[pos[0]]
        rest = [args[pos[0] + 1 + n] for n in _after_options(args[pos[0] + 1 :], PW_VERB_VALUE_OPTS)[1]]
        locs = rest[: TARGETED[verb]] if verb in TARGETED else rest[1:2] if verb == "eval" else []
        url = rest[0] if verb == "goto" and rest else ""
        out.append((verb, [x for x in locs if LOCATOR_FORM.match(x)], url))
    return out


def _response_text(data):
    r = data.get("tool_response")
    if isinstance(r, dict):
        return " ".join(str(r.get(k) or "") for k in ("stdout", "stderr"))
    return r if isinstance(r, str) else ""


# playwright-cli's page section after an action (the URL of the page the call ended on); --raw prints none
PAGE_URL_RE = re.compile(r"^### Page[ \t]*\r?\n- Page URL: (\S+)", re.M)


def _printed_page(data):
    """The URL of the page the call ended on, as playwright-cli printed it (Pi sends only that URL: page_url), or None
    when it printed none."""
    found = PAGE_URL_RE.findall(_response_text(data))
    url = found[-1] if found else data.get("page_url")
    return url if isinstance(url, str) and url else None


def capture_locators(data):
    """The locators the explorer's own playwright-cli calls used, when the call worked, into the run's auto-locators
    sidecar (ingest saves them: the code map corroborates the page each was on), with the page it went to by goto or,
    when playwright-cli printed it, the page the call ended on (found live: a click on a shell's menu left the run on
    another page, and 97 locators were saved on the brief's). Each stays a guess the code map checks (a move inside a
    frame leaves the top URL as it was); after a move, one it can't place is dropped, not filed on the wrong page.
    shortcut: fill, check, uncheck and eval print no page; read the frame's URL if moves inside frames lose too many."""
    failed = data.get("has_error_banner") is True or "### Error" in _response_text(data)  # Pi: a flag, no text
    if data.get("hook_event_name") == "PostToolUseFailure" or failed:
        return
    tin = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
    calls = _pw_targets(str(tin.get("command") or "")) if "playwright-cli" in str(tin.get("command") or "") else []
    printed = _printed_page(data) if calls else None
    if printed is None and not any(locs or verb == "goto" or verb in LEAVES for verb, locs, _ in calls):
        return
    sys.path.insert(0, HERE)
    import guard_paths

    _, m = guard_paths.read_marker(guard_paths.cwd_of(data))
    if not (m and m.get("run_dir") and m.get("slug")):
        return
    _lib()
    from qa_sdet import locators, run_folder, workspace

    run, slug = str(m["run_dir"]), str(m["slug"])
    fields = run_folder.brief_fields(run, slug)
    home = workspace.run_page_route(fields.route, fields.route)
    hints = [r["route_hint"] for r in locators.read_auto_locators(run, slug) if "route_hint" in r]
    # with a printed page: page-start opened the brief's target (an --open-record run's list page, not its route)
    start = workspace.run_page_route(fields.target, home) if printed is not None and fields.target else home
    route = hints[-1] if hints else start
    recs, last, acts = [], [], 0  # in call order; `last`, `acts`: the lines and acts after the command's last goto
    for verb, locs, url in calls:
        if verb == "goto" or verb in LEAVES:
            went = workspace.run_page_route(url, home) if verb == "goto" else ""  # a section's host is it
            if went != route:  # the next call starts there
                recs.append({"route_hint": went})
            route, last, acts = went, [], 0
        lines = [{"route": route, "locator": loc, "source": "pw", "exact": False} for loc in locs]
        recs += lines
        last += lines
        acts += bool(locs)
    seen = None if printed is None else workspace.run_page_route(printed, home)
    if seen is not None and seen != route:
        for line in last if acts > 1 else []:  # the call ended elsewhere: which act came before the move is unknown
            line["route"] = ""
        recs.append({"route_hint": seen})
    for rec in recs:
        locators.append_auto_locator(run, slug, rec)


def snapshot_modes(raw):
    """{inline, file, depth, scoped, boxes}: how this call's playwright-cli snapshots were taken, one count each
    (file: --filename or its output redirected; depth: --depth; scoped: a target; inline: the whole page into the
    prompt; boxes: --boxes besides). Counts only, never an argument."""
    words, counts = _shell_words(raw), {}
    for i, w in enumerate(words):
        if os.path.basename(w) != "playwright-cli":
            continue
        args, to_file = _pw_args(words[i + 1 :])
        pos = _after_options(args, PW_VALUE_OPTS)[1]
        if not pos or args[pos[0]] != "snapshot":
            continue
        opts, target = _after_options(args[pos[0] + 1 :], {"--filename", "--depth"})
        kind = (
            "file"
            if to_file or "--filename" in opts
            else "depth"
            if "--depth" in opts
            else "scoped"
            if target
            else "inline"
        )
        for k in (kind, "boxes") if "--boxes" in opts else (kind,):
            counts[k] = counts.get(k, 0) + 1
    return counts


def response_size(data):
    """What the call printed, in UTF-8 bytes: the count Pi sends (response_bytes), else the size of Claude Code's
    tool_response (text, or a result's stdout and stderr); None without either. Never the text, never an error."""
    n = data.get("response_bytes")
    if isinstance(n, int) and not isinstance(n, bool) and n >= 0:
        return n
    r = data.get("tool_response")
    size = lambda s: len(s.encode("utf-8", "replace"))
    try:
        if r is None:
            return None
        if isinstance(r, str):
            return size(r)
        if isinstance(r, dict) and any(isinstance(r.get(k), str) for k in ("stdout", "stderr")):
            return sum(size(r[k]) for k in ("stdout", "stderr") if isinstance(r.get(k), str))
        return size(json.dumps(r, ensure_ascii=False, default=str))
    except (TypeError, ValueError, RecursionError):
        return None


def classify(data):
    """What this call was, for the trace: w a file written, pw a browser call (s: its first verb and word), o the rest;
    k the command's key, ok whether it ran, v the verbs it ran; a browser call's sn (snapshot_modes) and rb
    (response_size), when there are any."""
    tin = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
    if data.get("tool_name") in ("Write", "Edit"):
        return {"t": "w"}
    raw = str(tin.get("command") or "")
    cmd = " ".join(raw.split())
    ok = data.get("hook_event_name") != "PostToolUseFailure"
    calls = PW_CALL.findall(cmd)
    # never the text: it can hold a typed value (guard_log.call_key: the request line's key, so the trace pairs the two)
    key = hashlib.sha1(cmd.encode("utf-8", "replace"), usedforsecurity=False).hexdigest()[:12]
    ran = " ".join(pw or f"qa-mem:{mem}" for pw, mem in VERBS.findall(cmd)[:12])
    rec = {"t": "pw", "s": " ".join(x for x in calls[0] if x)} if calls else {"t": "o"}
    if calls:
        if sn := snapshot_modes(raw):
            rec["sn"] = sn
        if (rb := response_size(data)) is not None:
            rec["rb"] = rb
    return {**rec, "k": key, "ok": int(ok), **({"v": ran} if ran else {})}


def record_call(data):
    """The explorer's call, one line of the live run's trace; nothing outside a run."""
    sys.path.insert(0, HERE)
    import guard_paths

    path, m = guard_paths.read_marker(guard_paths.cwd_of(data))
    if not path:
        return
    rec = classify(data) | {"ts": round(time.time(), 3)}
    if data.get("tool_use_id"):
        rec["id"] = guard_paths.clean(data["tool_use_id"])[:64]
    append_progress(path.with_name(".active.progress"), m.get("expires"), rec)


def empty_search(raw, err):
    """grep found nothing: exit 1 with no other text (Claude Code's `Exit code 1` or Pi's `(no output)\\n\\nCommand
    exited with code 1`), and grep is the last command of the call's last pipeline (whose exit the shell reports for
    the whole call). An answer, not a failure."""
    if not isinstance(err, str) or not re.fullmatch(
        r"(?i)\s*(?:\(no output\)\s*)?(?:(?:command\s+)?exit(?:ed)?(?:\s+with)?(?:\s+code)?:?\s*1)?\s*", err
    ):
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


def bare_qa_mem(raw):
    """A call that is one qa-mem command and nothing else (no list, pipe or redirection): qa-mem logged its own failure
    (usage.log_cli_error), so a tool_fail would count it twice."""
    try:
        lex = shlex.shlex(raw.replace("\n", ";"), posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        words = list(lex)
    except ValueError:
        return False
    if any(w and set(w) <= set(";&|()<>") for w in words):
        return False
    prog = next((w for w in words if os.path.basename(w) not in ("python3", "python")), "")
    return os.path.basename(prog) == "qa-mem"


def _error_excerpt(err, keep=400):
    """The part of a failed call's output the log's 400 characters keep: from its last `### Error` on, else a long
    `### Page` output's end (found in a digest: a chained playwright-cli call's first commands filled them)."""
    at = err.rfind("### Error")
    if at >= 0:
        return err[at : at + keep]
    if len(err) > keep and err.lstrip().startswith("### Page"):
        return err[-keep:]
    return err


def _log_tool_failure(data, who):
    """A failed call worth a `tool_fail`: a QA agent's, or a Bash call of a QA tool; a Write or Edit with its file."""
    tin = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
    raw = str(tin.get("command") or "")
    cmd = " ".join(raw.split())
    tool = data.get("tool_name")
    if who not in ("qa-explorer", "qa-mapper") and (tool != "Bash" or not QA_TOOL_RE.search(cmd)):
        return
    err = data.get("error") or data.get("tool_response") or ""
    if tool == "Bash" and (empty_search(raw, err) or bare_qa_mem(raw)):
        return
    if isinstance(err, (dict, list)):
        err = json.dumps(err, ensure_ascii=False, default=str)
    what = (
        {"cmd": cmd} if tool == "Bash" else {"tool": tool, "file": str(tin.get("file_path") or tin.get("path") or "")}
    )
    _log_event(_qa_out(data), "tool_fail", {"agent": who or "main", **what, "error": _error_excerpt(str(err))})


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
        if who in AGENTS:
            record_call(data)
        if who == "qa-explorer" and tool == "Bash":
            capture_locators(data)
        if tool in ("Write", "Edit") and who == "qa-mapper":  # Edit: its fix of a rejected map
            note = code_map_feedback(data)
        elif tool in ("Write", "Edit"):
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
