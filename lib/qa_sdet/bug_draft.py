"""A bug draft (GLOSSARY; `<run-folder>/bugs/BUG-<n>.md`, the format references/bug-draft.md gives): every reader of a
draft reads it here. Its text read leniently (`parse`, `read`: the first `# ` line is the title, a heading counts by its
first word), its lint strict to the format (`lint`: the title on line 1 (`first_title`), `## Steps`), where its file is
(`file`, and `resolve` for the path memory stores), a bug's one name (`name`: its draft's title, else its run file's
title) and its evidence files (`evidence`). Renderers word and link what it reads in their own way."""

from __future__ import annotations

import os
import re
from pathlib import Path

from . import core, run_folder

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from .contracts import JsonObj

READ_CAP = 200_000  # a draft is read up to this many characters (a page or two is a draft): the rest is cut
SECTIONS = ("steps", "expected", "actual", "impact", "notes")  # the sections a reader reads, by a heading's first word
_TITLE_RE = re.compile(r"#[ \t]+(\S.*)")
_STEP_MARK_RE = re.compile(r"^[ \t]*(?:\d{1,3}[.)]|[-*+])[ \t]+")
_FENCE_OPEN_RE = re.compile(r"^[ \t]*(`{3,}|~{3,})")


def _iter_lines(text: str):
    """Yield `(line, in_fence)` for each line of `text`, tracking CommonMark backtick/tilde fences."""
    fence_ch, fence_len = "", 0
    for line in text.splitlines():
        if not fence_ch:
            m = _FENCE_OPEN_RE.match(line)
            if m and (m.group(1)[0] == "~" or "`" not in line[m.end() :]):
                fence_ch, fence_len = m.group(1)[0], len(m.group(1))
                yield line, True
                continue
            yield line, False
        else:
            yield line, True
            stripped = line.lstrip(" \t")
            if stripped.startswith(fence_ch * fence_len) and not stripped.lstrip(fence_ch).strip():
                fence_ch, fence_len = "", 0


@core.record
class Draft:
    """What a bug draft says, read leniently; '' or [] for a part it lacks (a draft from before the format, or none)."""

    title: str  # its first `# ` line, on one line
    steps: list[str]  # its Steps section, a step a line, without their numbers or bullets
    steps_said: str  # its Steps section as written (numbers and all), on one line
    expected: str  # its Expected section on one line, its Oracle in it
    oracle: str  # what follows `**Oracle:**`: an AC with its quoted text, a rule or an invariant
    actual: str  # its Actual section on one line
    impact: str  # its Impact section on one line
    notes: str  # its Notes section on one line: a possible cause, a hypothesis
    ticket: str  # the key its `**Ticket:**` names
    cases: list[str]  # the TC-n its `**Case:**` names, upper case, each once
    hash: str  # its `**qa-mem hash:**`, as written
    route: str  # its `**Route:**`
    network: str  # the call its Evidence's Network line names: `POST /api/zones`
    classification: str = ""  # its `**Classification:**`, upper case (CONFIRMED / SUSPECTED), else ''


def _one_line(lines: list[str]) -> str:
    return " ".join(" ".join(lines).split())


def _first(pattern: str, text: str) -> str:
    m = re.search(pattern, text)
    return m.group(1).strip() if m else ""


def parse(text: str) -> Draft:
    """A draft's text read leniently: the first `# ` line is its title wherever it is, and a `## ` heading counts by
    its first word (`## Steps to reproduce` is Steps). Lines inside fenced code blocks never count as headings."""
    title, part, parts = "", None, {}
    for line, fenced in _iter_lines(text):
        if not fenced and not title and (m := _TITLE_RE.match(line)):
            title = " ".join(m.group(1).split())
        elif not fenced and line.startswith("## "):
            word = (core.norm(line[3:]).split() or [""])[0]
            part = word if word in SECTIONS else None
        elif part and line.strip():
            parts.setdefault(part, []).append(line.strip())
    steps = [_STEP_MARK_RE.sub("", x) for x in parts.get("steps", [])]
    cases = _first(r"\*\*Case:\*\*([^·\n]*)", text)
    return Draft(
        title=title,
        steps=[x for x in steps if x],
        steps_said=_one_line(parts.get("steps", [])),
        expected=_one_line(parts.get("expected", [])),
        oracle=_first(r"\*\*Oracle:\*\*(.*)", text),
        actual=_one_line(parts.get("actual", [])),
        impact=_one_line(parts.get("impact", [])),
        notes=_one_line(parts.get("notes", [])),
        ticket=_first(r"\*\*Ticket:\*\*\s*([A-Za-z]\w*-\d+)", text),
        cases=list(dict.fromkeys(x.upper() for x in re.findall(r"\bTC-\d+\b", cases, re.I))),
        hash=_first(r"\*\*qa-mem hash:\*\*\s*`?#?([0-9a-fA-F]{4,12})\b", text),
        route=_first(r"\*\*Route:\*\*\s*(\S+)", text),
        network=_first(r"Network:\s*`?([A-Z]+ /[^\s`]+)", text),
        classification=_first(r"\*\*Classification:\*\*\s*([A-Za-z]+)", text).upper(),
    )


def load(path: str | Path) -> str:
    """The text of the draft at `path`, a leading BOM dropped and cut at READ_CAP; '' when it can't be read."""
    try:
        # not a vulnerability (S2083): it only reads, a run folder's bugs/<name>.md or the draft path memory stored
        with Path(path).open(encoding="utf-8-sig", errors="replace") as f:  # NOSONAR
            return f.read(READ_CAP)
    except (OSError, ValueError):  # gone, a folder, a NUL in the path
        return ""


def read(path: str | Path) -> Draft:
    """The draft at `path`, parsed; every part empty when it can't be read."""
    return parse(load(path))


def head_and_body(text: str) -> tuple[str, str]:
    """(the first line with text, what follows it): a blank line before the title is no line of the draft (found by
    audit: the lint and bug-stage refused a draft parse read)."""
    head, _, body = text.lstrip(" \t\r\n").partition("\n")
    return head, body


def first_title(text: str) -> str:
    """The title on the draft's first line (its first with text), as references/bug-draft.md puts it; '' when that is
    no `# ` title. What must not guess (the lint, the write-time match advice) reads this, never parse's title found
    further down."""
    m = _TITLE_RE.match(head_and_body(text)[0])
    return " ".join(m.group(1).split()) if m else ""


# references/bug-draft.md as checks: the sections it must have
LINT_SECTIONS = ("## Steps", "## Expected", "## Actual", "## Evidence")


def _first_step_text(text: str) -> str | None:
    """The first list item in the unfenced `## Steps` section (including wrapped continuation lines), or None."""
    in_steps = False
    collected: list[str] = []
    for line, fenced in _iter_lines(text):
        if not fenced and re.match(r"^##\s", line):
            if in_steps:
                break
            in_steps = bool(re.match(r"^## Steps\b", line))
            continue
        if not in_steps:
            continue
        if not collected:
            if not fenced and (m := _STEP_MARK_RE.match(line)):
                collected.append(line[m.end() :].strip())
        elif fenced or not line.strip() or _STEP_MARK_RE.match(line):
            break
        else:
            collected.append(line.strip())
    return " ".join(collected) if collected else None


def lint(text: str) -> list[tuple[bool, str]]:
    """[(critical, problem)] of a draft's form, strict to references/bug-draft.md: the title on line 1 and the headings
    as it spells them, where `parse` takes them anywhere and by their first word (the hash is checked by
    audit.audit_bugs, the oracle against the plan by audit.oracle_issues)."""
    unfenced = [line for line, fenced in _iter_lines(text) if not fenced]
    unfenced_text = "\n".join(unfenced)
    out = [] if first_title(text) else [(False, "draft has no '# <title>' first line")]
    if first_title(text) and not text.startswith("#"):
        out.append((False, "draft starts with a blank line: put its '# <title>' on line 1"))
    out += [
        (False, f"draft has no {h} section")
        for h in LINT_SECTIONS
        if not any(re.match(rf"^{re.escape(h)}\b", line) for line in unfenced)
    ]
    if "**Oracle:**" not in unfenced_text:
        out.append((False, "draft names no **Oracle:** (AC, rule or invariant) for the expected result"))
    step1 = _first_step_text(text)
    if step1 is not None and not re.search(r"https?://", step1):
        out.append((False, "draft Step 1 doesn't open the full URL"))
    if re.search(r"\*\*Classification:\*\*\s*CONFIRMED", unfenced_text) and re.search(
        r"\*\*Repro:\*\*\s*1/", unfenced_text
    ):
        out.append((False, "draft says CONFIRMED with Repro 1/…: one hit is SUSPECTED"))
    return out


def file(run_dir: str | Path, bid: str) -> Path:
    """The draft of bug `bid` (BUG-n) in its run folder: bugs/BUG-n.md."""
    return Path(run_dir) / "bugs" / f"{bid}.md"


def resolve(path: object, run_dir: str | Path | None) -> str | None:
    """The absolute path memory stores for a run file's `draft_path`: the DB is per app and shared by projects, so a
    relative path would be ambiguous. A relative path is tried against the project (the parent of qa-out/), then the
    run folder. An absolute path that is gone (its folder moved into qa-out/tickets/ since the run file was written)
    is the run's own bugs/<name> when that exists. None for no path: a re-sighting must not wipe the one memory has."""
    if not path:
        return None
    if run_dir is None:
        return str(path)
    p = Path(os.path.expanduser(str(path)))
    run_dir = Path(run_dir).resolve()
    in_data = run_dir.name == run_folder.DATA  # a run file's folder: drafts sit in <run-folder>/bugs/
    if p.is_absolute():
        own = (run_dir.parent if in_data else run_dir) / "bugs" / p.name
        return str(own) if not p.exists() and p.parent.name == "bugs" and own.is_file() else str(p)
    tries = [run_dir / p]
    if in_data:
        tries.insert(0, run_dir.parent / p)
    for anc in (run_dir, *run_dir.parents):
        if anc.name == "qa-out":
            tries.insert(0, anc.parent / p)
            break
    return str(next((t for t in tries if t.exists()), tries[0]))


def name(b: JsonObj, run_dir: str | Path) -> str:
    """A bug's one name, on one line: its draft's title, else its run file's title; '' for a bug with neither, which a
    renderer names by its id or as untitled."""
    bid = core.as_text(b.get("id"))
    said = read(file(run_dir, bid)).title if bid else ""
    return said or " ".join(core.as_text(b.get("title")).split())


def has_image(p: Path) -> bool:
    """A non-empty file: an interrupted screenshot leaves an empty one, which is no image."""
    return p.is_file() and p.stat().st_size > 0


def _own_file(run_dir: Path, rel: str) -> bool:
    """A non-empty file of the run folder itself: neither it nor its folder (evidence/, repro/) a link, which could
    lead out of the folder to a file the scrub never read (audit.scrub_run skips a link)."""
    p = run_dir / rel
    return not p.is_symlink() and not p.parent.is_symlink() and has_image(p)


def _more_images(bid: str, listed: tuple[str, ...]) -> list[str]:
    """The names of the additional BUG-<n>-<slug>.png screenshots in evidence/, in any letter case (not its console
    image; non-empty and never a link: _evidence checks), sorted naturally so BUG-1-2.png precedes BUG-1-10.png."""
    found = [x for x in listed if run_folder.image_slug(x, bid) and not run_folder.is_console_card(x, bid)]
    return sorted(found, key=lambda x: [int(n) if n.isdigit() else n for n in re.split(r"(\d+)", x.lower())])


def evidence(run_dir: str | Path, b: JsonObj, names: tuple[str, ...] | None = None) -> list[tuple[str, str]]:
    """[(path in the run folder, kind)] of each non-empty evidence file bug `b` has, each once, in this order: its
    image (`image`), its additional screenshots (`more`), the image its `evidence` names (`named`; its name only,
    never a path out of evidence/, and one of the bug's own files keeps its own kind), its console image (`console`),
    video (`video`), network capture (`network`) and repro spec (`spec`): the order its files are attached in. Never
    `.data/raw/*`, a link (or a file in a linked folder), or a text file the scrub can't read (`unscrubbable`): it
    would be attached unscrubbed. `names`: the evidence folder's listing (run_folder.evidence_names), when the caller
    has it."""
    return _evidence(Path(run_dir), b, names)[0]


def unscrubbable(run_dir: str | Path, b: JsonObj, names: tuple[str, ...] | None = None) -> list[str]:
    """The paths in the run folder of bug `b`'s evidence files that `evidence` leaves out: text the scrub can't read as
    its kind (scrub.scrubbable), so their secrets may be in them still."""
    return [rel for rel, _ in _evidence(Path(run_dir), b, names)[1]]


def _evidence(
    run_dir: Path, b: JsonObj, names: tuple[str, ...] | None = None
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """(bug `b`'s evidence files the scrub can read, the ones it can't): `evidence`'s files and order."""
    bid = core.as_text(b.get("id"))
    named = Path(core.as_text(b.get("evidence"))).name
    # its images in any letter case (run_folder.find_image): only a BUG-n id is looked up in the folder's listing
    is_bug = re.fullmatch(r"BUG-\d+", bid) is not None
    listed = (run_folder.evidence_names(run_dir) if names is None else names) if is_bug else ()
    ev = run_folder.evidence_rel

    def _find_listed(want: str) -> str:
        if want in listed:
            return want
        low = want.lower()
        return next((x for x in listed if x.lower() == low), want)

    rest = (
        [
            (ev(run_folder.find_image(listed, bid, run_folder.CONSOLE)), "console"),
            (ev(_find_listed(f"{bid}.webm")), "video"),
            (ev(_find_listed(f"{bid}-network.txt")), "network"),
            (f"repro/{bid}.spec.ts", "spec"),
        ]
        if bid
        else []
    )
    files = [(ev(run_folder.find_image(listed, bid)), "image")] if bid else []
    files += [(ev(x), "more") for x in _more_images(bid, listed)]
    own = is_bug and run_folder.image_slug(named, bid) is not None  # one of its images, listed above in any case
    if named not in ("", ".", "..") and not own and ev(named).lower() not in {rel.lower() for rel, _ in rest}:
        files.append((ev(named), "named"))  # ...keeps its own kind
    out: list[tuple[str, str]] = []
    for rel, kind in files + rest:
        if rel not in {x for x, _ in out} and _own_file(run_dir, rel):
            out.append((rel, kind))
    if not out:
        return [], []
    from . import scrub  # ~2 ms where it is not loaded yet: only a bug with files pays it

    ok = [scrub.scrubbable(run_dir / rel) for rel, _ in out]
    return [x for x, y in zip(out, ok, strict=True) if y], [x for x, y in zip(out, ok, strict=True) if not y]
