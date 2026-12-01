"""Text made safe for Markdown: table cells and rows, list lines, paragraphs and <summary> lines."""

import html
import re


def cell(v):
    """Text for one table cell or line: `|` escaped, newlines as <br>, and no raw HTML, images or links (an XSS payload,
    `<!--` or `[text](https://…)` typed into a form must show as text, not hide the report or become a hidden-URL link;
    breaking `](` and `]:` stops inline links, images and reference definitions while `[BLOCKING]` stays readable)."""
    return (
        str(v if v is not None else "")
        .replace("\\", "\\\\")
        .replace("|", "\\|")
        .replace("\r", "")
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


def summary_text(v):
    """Text for a <details><summary> line: that line is an HTML block, where Markdown escapes (`\\|`) show as typed,
    so it gets HTML escaping only (no tags, entities as text) and one line."""
    return html.escape(" ".join(str(v if v is not None else "").split()), quote=False)
