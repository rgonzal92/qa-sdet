"""`qa-mem console-card`: the console card, a bug's console errors drawn as an evidence image. It draws with evidence's
fonts and text wrapping (`label_font`, `wrap_text`) and stamps the card an Annotated image (`annotated_chunk`)."""

from __future__ import annotations

import io
import json
import re
import sys

from . import core, evidence, run_folder, scrub, session

# OAuth/SSO query params that must never be drawn into a Jira-attached console card PNG (#122)
_OAUTH_QUERY_RE = re.compile(
    r"(?i)([?&#]|%3f|%26|%23)(client_id|state|nonce|code|code_verifier|session_state)(=|%3d)"
    r"(?:[^&\s'\"<>)\]#%]+|%(?!26|23|22|27|20|3e|3c|29|5d)[0-9a-f]{2})+"
)

CONSOLE_SHOWN = 12  # different messages on one card; the rest are counted in its last line
CONSOLE_CHARS = 2000  # a longer message is cut there, saying how much is left out (the card stays a readable size)
CONSOLE_SECONDS = 30
CARD_WIDTH, CARD_PAD = 1200, 24
NO_PILLOW_CARD = (
    "no console image: Pillow is not installed (python3 -m pip install --user pillow); the draft's Console line stays"
)


def console_groups(entries, match=""):
    """[(message, source, count)] of console errors [(message, source)]: the same message from the same source once,
    with how often it came, in the order first seen; only those whose message holds `match` (any case)."""
    groups: dict[tuple[str, str], int] = {}
    for msg, source in entries:
        if match.lower() in msg.lower():
            groups[(msg, source)] = groups.get((msg, source), 0) + 1
    return [(msg, source, n) for (msg, source), n in groups.items()]


def console_card_lines(text, match=""):
    """The card's lines [(kind, text)] from a console log as playwright-cli prints it, secrets redacted: a "head" with
    the count of errors, then for each different message (CONSOLE_SHOWN at most) a "msg" with its count and a "src"
    with where it came from, and a "more" counting the messages left out. [] when no error holds `match` (redacted
    as the messages are: the message as the console showed it, a token in it, still matches)."""
    from . import signals

    # Parse before redacting so line-ending redactions (Set-Cookie, Authorization) never eat ` @ <source>` (#124),
    # and strip OAuth query params (client_id, state, nonce, code) because the rendered PNG isn't scrubbed after (#122).
    redact = lambda s: _OAUTH_QUERY_RE.sub(r"\1\2\3[REDACTED]", scrub.redact_json_text(scrub.redact_evidence(s)))
    parsed = [(redact(msg), redact(src)) for msg, src in signals.console_errors(text)]
    groups = console_groups(parsed, redact(match))
    if not groups:
        return []
    total = sum(n for _, _, n in groups)
    head = f"{total} console error{'s' if total != 1 else ''}" + (
        f", {len(groups)} different" if len(groups) > 1 else ""
    )
    lines = [("head", head)]
    for msg, source, n in groups[:CONSOLE_SHOWN]:
        msg = " ".join(msg.split())
        if len(msg) > CONSOLE_CHARS:
            msg = f"{msg[:CONSOLE_CHARS]}… (+{len(msg) - CONSOLE_CHARS} characters, see the console log)"
        lines += [("msg", f"{n}x  {msg}"), ("src", f"source: {source or 'not given'}")]
    left = len(groups) - CONSOLE_SHOWN
    if left > 0:
        lines.append(
            ("more", f"+{left} more different message{'s' if left != 1 else ''}, not shown: see the console log")
        )
    return lines


def _draw_card(path, lines):
    """The card as a PNG at path (its folder made if need be), stamped an Annotated image: a red heading, then each
    message wrapped to the card's width, never cut, its source in grey under it. False when Pillow is missing (nothing
    written)."""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return False
    fonts = {
        k: evidence.label_font(ImageFont, size) for k, size in (("head", 24), ("msg", 20), ("src", 16), ("more", 16))
    }
    ink = {"head": evidence.WHITE, "msg": (32, 32, 32), "src": (96, 96, 96), "more": (96, 96, 96)}
    measure, room = ImageDraw.Draw(Image.new("RGB", (1, 1))), CARD_WIDTH - 2 * CARD_PAD
    rows, y, head_end = [], CARD_PAD // 2, 0
    for kind, text in lines:
        font = fonts[kind]
        asc, desc = font.getmetrics() if hasattr(font, "getmetrics") else (11, 0)
        y += CARD_PAD // 2 if kind == "msg" else 0  # a gap above each message
        for t in evidence.wrap_text(measure, text, font, room):
            rows.append((kind, t, y))
            y += asc + desc + 4
        if kind == "head":
            y += CARD_PAD // 2
            head_end = y
    img = Image.new("RGB", (CARD_WIDTH, y + CARD_PAD), evidence.WHITE)
    draw = ImageDraw.Draw(img)
    draw.rectangle([0, 0, CARD_WIDTH - 1, head_end - 1], fill=evidence.RED)
    for kind, t, ty in rows:
        draw.text((CARD_PAD, ty), t, fill=ink[kind], font=fonts[kind])
    buf = io.BytesIO()
    img.save(buf, format="PNG", pnginfo=evidence.annotated_chunk())
    path.parent.mkdir(parents=True, exist_ok=True)
    core.write(path, buf.getvalue())
    return True


def console_card(path, match=""):
    """The console-error evidence image (references/playwright-cli-tips.md, "Evidence image"): the open page's console
    errors since it last loaded (`console error`: never an earlier page's, decision 11 of #67), redacted, each
    different message once with its source and count, drawn as a card at path (<run-folder>/evidence/<name>.png).
    Prints {path, made} (made false with a note when Pillow is missing: no image, the draft keeps its Console line);
    exit 1 when the console can't be read or no error holds `match` (nothing is saved then)."""

    png = run_folder.evidence_png(path, must_exist=False)
    ok, said = session.pw(["console", "error"], CONSOLE_SECONDS)
    if not ok:
        print(f"console-card: the browser's console could not be read: {core.short(said, 200)}", file=sys.stderr)
        return 1
    lines = console_card_lines(said, match)
    if not lines:
        what = f" whose message holds {match!r}" if match else ""
        print(f"console-card: no console error{what} on this page since it last loaded: nothing saved", file=sys.stderr)
        return 1
    if not _draw_card(png, lines):
        print(json.dumps({"path": str(png), "made": False, "note": NO_PILLOW_CARD}))
        return 0
    print(json.dumps({"path": str(png), "made": True}))
    return 0
