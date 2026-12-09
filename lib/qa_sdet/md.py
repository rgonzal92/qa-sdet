"""Text made safe for Markdown: table cells and rows, list lines, paragraphs and a Jira comment's
lines (jira_text); and the code names text written for people must not hold (code_names)."""

import functools
import re


def cell(v):
    """Text for one table cell or line: `|` escaped, newlines as <br>, and no raw HTML, entities, images or links (an XSS
    payload, `<!--` or `[text](https://…)` typed into a form must show as text, not hide the report or become a
    hidden-URL link; a page's `&amp;` must show as typed, not as `&`, #200; breaking `](` and `]:` stops inline links,
    images and reference definitions while `[BLOCKING]` stays readable). Escapes plain text once: never give it text
    an md function escaped already."""
    return (
        str(v if v is not None else "")
        .replace("\\", "\\\\")
        .replace("|", "\\|")
        .replace("\r", "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace("](", "]\\(")
        .replace("]:", "]\\:")
        .strip()
        .replace("\n", "<br>")
    )


class Raw(str):
    """Already Markdown (a link): row() puts it in as is."""


def one_line(v):
    """Text for a heading or list line: whitespace and newlines collapsed, `|` escaped."""
    return cell(" ".join(str(v if v is not None else "").split()))


def summary(v):
    """Text for a <summary> line, which Markdown leaves as HTML: one line, `&`, `<` and `>` as entities."""
    s = " ".join(str(v if v is not None else "").split())
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def heading(v):
    """one_line() text that ends a heading: a trailing ` #` would be read as its closing sequence and dropped."""
    s = one_line(v)
    m = re.search(r"\s(#+)$", s)
    return s[: m.start(1)] + "\\" + s[m.start(1) :] if m else s


def row(*cols):
    return "| " + " | ".join(c if isinstance(c, Raw) else cell(c) for c in cols) + " |"


def paragraph(v):
    """cell() text that starts a line or a list item: a leading ``` or # would fence off or head the rest of the report,
    and a leading `- ` or `1. ` would open a list inside the item."""
    s = cell(v)
    if m := re.match(r"\d{1,9}(?=[.)](\s|$))", s):  # a number marker: its `.` or `)` escaped
        return s[: m.end()] + "\\" + s[m.end() :]
    return ("\\" if s[:1] in tuple("#`~>-+*=_") else "") + s


_JIRA_ESCAPE_RE = re.compile(r"([\\*_`~])")


def jira_text(v):
    """Text on one line for a Jira Cloud comment's paste: its emphasis, code and link marks escaped (no HTML entities:
    those paste literally); '' for None or a bool."""
    s = "" if v is None or isinstance(v, bool) else " ".join(str(v).split())
    return _JIRA_ESCAPE_RE.sub(r"\\\1", s).replace("](", "]\\(")


# a source file's extension, as files are named (lowercase); `.html` is a page's URL, not code
_SOURCE_EXT = r"(?:jsx?|mjs|cjs|tsx?|mts|cts|py|cs|java|kt|vue|svelte|go|rb|php|rs|swift|scss|sass|less|css|sql)"
_PATH_START = r"(?<![\w/:.-])"  # not inside a word, a path or a URL: a route or a link's own path is no source path
_CODE_NAMES = (  # what text for people must not hold, past a run folder's data folder (_code_name_res)
    rf"{_PATH_START}/?(?:[\w.-]+/)*[\w-]+\.{_SOURCE_EXT}(?![\w-])"  # a source file, with its folders
    rf"|{_PATH_START}(?:/(?:[\w.-]+/)+|(?:[\w.-]+/)*)(?:src|lib)/[\w./-]*\w"  # a path through a source folder
    r"|\b[\w./-]+@[0-9a-f]{7,40}\b"  # a revision: main@abc1234 (a bare hash may be an app's own id)
)


@functools.cache
def _code_name_res() -> tuple[re.Pattern[str], re.Pattern[str]]:
    """(code names with backticked code, without): a run folder's data folder (run_folder.DATA, its one spelling) first."""
    from . import run_folder  # below this module: it names the folder

    data = rf"{_PATH_START}(?:[\w.-]+/)*{re.escape(run_folder.DATA)}/(?:[\w./-]*[\w/])?"
    names = f"{data}|{_CODE_NAMES}"
    return re.compile(r"`[^`\n]+`|" + names), re.compile(names)


def code_names(text: object, backticks: bool = True) -> list[str]:
    """The code names in text written for people (the plan's overview and affected-location fields, a report), in order,
    each once: backticked code (unless `backticks` is False: a report formats what a user types as code), `.data/`, a
    source file (`main.js`, `src/x.js`), a path through a `src` or `lib` folder, or a revision (`main@abc1234`). A route (`/agency/signals.html`), a URL, quoted on-screen text and camelCase words are not code names."""
    found = _code_name_res()[0 if backticks else 1].finditer(str(text or ""))
    return list(dict.fromkeys(m.group() for m in found))


REVISION_HASH_RE = re.compile(r"\b[0-9a-f]{7,40}\b")  # a commit hash in source_analysis.revision


def revision_hashes(source_analysis: object) -> list[str]:
    """Commit hashes named in a plan's `source_analysis.revision`, each once: never shown in user-facing text."""
    if not isinstance(source_analysis, dict):
        return []
    raw = source_analysis.get("revision")
    return list(dict.fromkeys(REVISION_HASH_RE.findall(raw if isinstance(raw, str) else "")))
