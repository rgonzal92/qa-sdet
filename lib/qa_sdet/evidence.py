"""Bug evidence images: `evidence` (a screenshot with the element boxed and labelled) and `console-card`."""

from __future__ import annotations

import io
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

from . import core, scrub, session

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from typing import Any

RED, WHITE = (224, 0, 0), (255, 255, 255)


def evidence_png(path, must_exist=True):
    """The real path of a .png inside <run>/evidence/ (a run in qa-out/tickets, qa-out/runs or qa-out), or BadInput. Its
    owner is the folder holding the run's qa-out as the path names it (the project); the png's real path must stay
    inside it (a link to another project's evidence, or a run folder linked elsewhere, is refused).
    must_exist=False: an image about to be taken."""
    shape = lambda q: q.suffix.lower() == ".png" and q.parent.name == "evidence" and core.is_run_dir(q.parent.parent)
    given = Path(os.path.abspath(os.path.expanduser(str(path))))  # lexical: links not followed yet
    p = Path(os.path.realpath(given))
    qa_out = next((a for a in given.parents if a.name == "qa-out"), None)  # lexical: the qa-out the path names
    project = Path(os.path.realpath(qa_out.parent)) if qa_out else None
    if not (shape(given) and shape(p) and project and p.is_relative_to(project)):
        raise core.BadInput(f"evidence: only .png files inside <run>/evidence/ of this project ({path})")
    if must_exist and not p.is_file():
        raise core.BadInput(f"evidence: no such image {path}")
    return p


# transparent: the overlay's own tint would dim the very text the image is taken for
HIGHLIGHT_STYLE = "outline: 3px solid red; background: transparent"
# 'instant': on a page with CSS `scroll-behavior: smooth` the element is still on its way when its box is read (found
# in an audit: the red box drawn where the element had been, with exit 0)
SCROLL = "el.scrollIntoView({block: 'center', behavior: 'instant'})"
BOX = "[r.x, r.y, Math.max(1, r.width), Math.max(1, r.height), innerWidth, innerHeight].map(Math.round).join(',')"


# evidence's one call: the element scrolled to and its box read (a CSS selector's first shown match through `find`, an
# eval's script; a snapshot ref through Playwright's locator, which reaches into a frame), then, when the box is on
# screen and Pillow will draw on it (png), the screenshot at once: nothing moves between the box and the image. Every
# value enters as JSON data (__DATA__); `got` is the box ('x,y,w,h,viewport width,viewport height'), 'hidden', or ''.
EVIDENCE_RC = """async page => { const D = __DATA__; let got;
  if (D.ref === null) got = await page.evaluate(D.find);
  else { const l = page.locator('aria-ref=' + D.ref); await l.evaluate(el => __SCROLL__);
    const r = await l.boundingBox(); if (!r || r.width <= 0 || r.height <= 0) return {got: 'hidden'};
    const [innerWidth, innerHeight] = await page.evaluate(() => [innerWidth, innerHeight]); got = __BOX__; }
  const [x, y, w, h, vw, vh] = String(got || '').split(',').map(Number);
  if (!D.png || !(x < vw && y < vh && x + w > 0 && y + h > 0)) return {got};
  try { await page.screenshot({path: D.png, type: 'png', scale: 'css'}); } catch (e) { return {got, error: String((e && e.message) || e).slice(0, 300)}; }
  return {got, shot: true}; }""".replace("__SCROLL__", SCROLL).replace("__BOX__", BOX)


def has_pillow():
    """Whether Pillow imports: checked before a screenshot only Pillow would draw on (without it, the browser draws the
    box and its screenshot is the image)."""
    try:
        from PIL import Image  # noqa: F401
    except ImportError:
        return False
    return True


def _numbers(text):
    """The six numbers of the page's 'x,y,w,h,viewport width,viewport height', or None."""
    try:
        x, y, w, h, vw, vh = (round(float(v)) for v in str(text).split(","))
    except (ValueError, OverflowError):
        return None
    return x, y, w, h, vw, vh


def on_screen(text):
    """(x, y, w, h) from the page's 'x,y,w,h,viewport width,viewport height', or None when the box lies outside the
    viewport: an element fixed off screen, or one in a container that stays shut."""
    n = _numbers(text)
    if n is None:
        return None
    x, y, w, h, vw, vh = n
    return None if x >= vw or y >= vh or x + w <= 0 or y + h <= 0 else (x, y, w, h)


def evidence(path, label, selector=None, ref=None):
    """The evidence image in one call (references/playwright-cli-tips.md, "Evidence image"): scroll to the element (a
    CSS selector's first shown match, or a snapshot ref, which reaches into a frame), take the screenshot and draw the
    box outside the element and the label in a strip above the image (Pillow). Without Pillow, or when the browser
    tool gives no box for a ref, the browser draws the box and `highlight --hide` always runs after, so no box leaks
    into the next image. Prints {path, annotated, method}; exit 1 when the element is missing, has no size or is off
    screen (nothing is saved then), or a browser command fails."""
    if ref is not None and not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_-]*", ref):  # an option would reach playwright-cli
        raise core.BadInput(f"evidence: --ref takes a snapshot ref such as e12 (from find or a snapshot), not {ref!r}")
    png = evidence_png(path, must_exist=False)
    env = session.pw_env()

    def pw(*a):
        try:
            r = session.pw_run(["-s=qa", *a], env, 60)
        except (OSError, subprocess.TimeoutExpired) as e:  # not installed, or hung: a failed command like any other
            return subprocess.CompletedProcess(["playwright-cli", "-s=qa", *a], 1, "", str(e))
        if r.returncode == 0 and (r.stdout or "").lstrip().startswith("### Error"):  # as session.pw reads it
            return subprocess.CompletedProcess(r.args, 1, r.stdout, r.stderr or r.stdout)
        return r

    def fail(what, r=None):
        detail = core.short((r.stderr or r.stdout or "").strip(), 200) if r is not None else ""
        print(f"evidence: {what}" + (f": {detail}" if detail else ""), file=sys.stderr)
        return 1

    # the selector reaches the page as a JSON string, never as code: its first match that is shown, as a hidden twin (an
    # old message, a template) shows no problem. Found in an audit: exit 2 with a message about `--box`, and an image
    # with no box left where the evidence belongs. A ref may sit in a frame, where a selector can't reach: its box in
    # the page's own coordinates takes Playwright's locator, so the one fixed script runs through `run-code` (the guard
    # keeps that verb from agents; the ref is checked above). Found in an audit: the browser's own highlight dimmed the
    # element and put a tooltip with an internal locator under it, over the error line the image was taken for.
    find = (
        f"(() => {{ const all = [...document.querySelectorAll({json.dumps(selector)})]; if (!all.length) return ''; "
        "const el = all.find(e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; }); "
        f"if (!el) return 'hidden'; {SCROLL}; const r = el.getBoundingClientRect(); return {BOX}; }})()"
    )
    pillow = has_pillow()
    data = {"find": find if selector is not None else None, "ref": ref, "png": str(png) if pillow else None}
    r = pw("--raw", "run-code", EVIDENCE_RC.replace("__DATA__", json.dumps(data)))
    res = session.raw_json(r.stdout) if r.returncode == 0 else None
    got = res.get("got") if res else None
    shot = lambda box: res is not None and res.get("shot") is True and annotate(png, [box], label)

    def unreadable(e):  # the screenshot left an image annotate can't read: no image rather than a wrong one
        png.unlink(missing_ok=True)
        return fail(str(e).removeprefix("evidence: "))

    if res is not None and res.get("error"):
        return fail(f"screenshot failed: {core.short(str(res['error']), 200)}")
    if selector is not None:
        if res is None:
            return fail("the element lookup failed", r)
        if not isinstance(got, str) or not got.strip():
            return fail(f"no element matches {selector!r} (in a frame? use --ref from `find`)")
        if got.strip() == "hidden":
            return fail(f"what matches {selector!r} has no size on the page (hidden, or empty): nothing saved")
        box = on_screen(got)
        if box is None:
            return fail(f"the element {selector!r} is not on screen after scrolling to it: nothing saved")
        try:
            drawn = shot(box)
        except core.BadInput as e:
            return unreadable(e)
        if drawn:
            print(json.dumps({"path": str(png), "annotated": True, "method": "pillow"}))
            return 0
        target = selector  # no Pillow: the screenshot with the browser's own box
    else:
        if isinstance(got, str) and got.strip() == "hidden":
            return fail(f"the element {ref!r} has no size on the page (hidden, or empty): nothing saved")
        box = on_screen(got) if isinstance(got, str) else None
        if box is None and _numbers(got) is not None:  # a box, but off screen: as for a selector, nothing saved
            return fail(f"the element {ref!r} is not on screen after scrolling to it: nothing saved")
        try:
            drawn = box is not None and shot(box)
        except core.BadInput as e:
            return unreadable(e)
        if drawn:
            print(json.dumps({"path": str(png), "annotated": True, "method": "pillow"}))
            return 0
        if (
            box is None
        ):  # the browser tool gave no box (an older one, a ref that is gone): scroll to it, or say it is gone
            r = pw("eval", f"el => {SCROLL}", ref)
            if r.returncode:
                return fail(f"no element {ref!r} (take a fresh `find`)", r)
        target = ref  # no Pillow, or no box: the browser's own box
    png.parent.mkdir(parents=True, exist_ok=True)
    try:
        r = pw("highlight", target, "--style", HIGHLIGHT_STYLE)
        if r.returncode:
            return fail("highlight failed", r)
        r = pw("screenshot", f"--filename={png}")
        if r.returncode:
            return fail("screenshot failed", r)
    finally:
        pw("highlight", "--hide")
    if not (png.is_file() and png.stat().st_size > 0):
        return fail("screenshot failed: no image was written")
    try:
        annotate(png, [], label)  # Pillow there: the label's strip above the browser's box
    except core.BadInput as e:
        return unreadable(e)
    print(json.dumps({"path": str(png), "annotated": True, "method": "highlight"}))
    return 0


def _font(ImageFont, size):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # Pillow < 10.1: fixed-size bitmap font
        return ImageFont.load_default()


def _shown(font, text):
    """text with each character the font has no glyph for (Pillow's bundled one has none for an accented letter, a
    euro sign, a dash, CJK) written as its code, \\u00e9: a box tells the reader nothing, the code does."""
    try:
        blank = bytes(font.getmask("\U0010ffff"))  # what the font draws for a character it lacks
        gone = {c for c in set(text) if not " " <= c <= "~" and bytes(font.getmask(c)) == blank}
    except (OSError, ValueError, TypeError):  # a bitmap font (Pillow < 10.1) can't say: the text as it is
        return text
    return "".join((f"\\u{ord(c):04x}" if ord(c) < 0x10000 else f"\\U{ord(c):08x}") if c in gone else c for c in text)


def _wrap(draw, text, font, width):
    """Lines of text no wider than width px (words kept whole unless one alone is too wide)."""
    lines, cur = [], ""
    for word in text.split(" "):
        while draw.textlength(word, font=font) > width and len(word) > 1:  # break an over-long word
            n, hi = 1, len(word) - 1  # the longest start that fits (at least one character): searched by halves
            while n < hi:
                mid = (n + hi + 1) // 2
                n, hi = (mid, hi) if draw.textlength(word[:mid], font=font) <= width else (n, mid - 1)
            if cur:
                lines.append(cur)
                cur = ""
            lines.append(word[:n])
            word = word[n:]
        cand = f"{cur} {word}" if cur else word
        if cur and draw.textlength(cand, font=font) > width:
            lines.append(cur)
            cur = word
        else:
            cur = cand
    return lines + ([cur] if cur else [])


@core.record
class Canvas:
    """The screenshot being annotated, and how thick to draw on it."""

    draw: Any  # Pillow's ImageDraw on the image
    width: int  # the image's size, in pixels
    height: int
    scale: float  # 1 up to a 1280px image, at most 4: the line width and the font grow with it
    lw: int  # the outline's width, in pixels


def _draw_outlines(boxes, cv: Canvas):
    """A red band on each side of every box, just outside it and clipped to the image; returns the areas now covered."""
    drawn = []
    for x, y, w, h in boxes:  # four bands just outside the element, each clipped to the image: at an image edge
        bx0, by0, bx1, by1 = x, y, x + w - 1, y + h - 1  # the band there is thinner, never moved onto the element
        ox0, oy0, ox1, oy1 = bx0 - cv.lw, by0 - cv.lw, bx1 + cv.lw, by1 + cv.lw
        for r in (
            (ox0, oy0, ox1, by0 - 1),
            (ox0, by1 + 1, ox1, oy1),
            (ox0, by0, bx0 - 1, by1),
            (bx1 + 1, by0, ox1, by1),
        ):
            cx0, cy0, cx1, cy1 = max(r[0], 0), max(r[1], 0), min(r[2], cv.width - 1), min(r[3], cv.height - 1)
            if cx0 <= cx1 and cy0 <= cy1:
                cv.draw.rectangle([cx0, cy0, cx1, cy1], fill=RED)
        drawn.append((max(ox0, 0), max(oy0, 0), min(ox1, cv.width - 1), min(oy1, cv.height - 1)))
    return drawn


def _draw_label(ImageDraw, ImageFont, text, img, cv: Canvas):
    """The image with a red strip above it holding the whole label in white, wrapped to the image's width: the page and
    its boxes move down by the strip's height, nothing on them is covered."""
    font, pad = _font(ImageFont, round(18 * cv.scale)), max(4, round(4 * cv.scale))
    lines = _wrap(cv.draw, _shown(font, text), font, max(1, cv.width - 2 * pad))
    asc, desc = font.getmetrics() if hasattr(font, "getmetrics") else (11, 0)
    lh = asc + desc + max(1, round(2 * cv.scale))
    sh = lh * len(lines) + 2 * pad
    out = img.crop((0, -sh, cv.width, cv.height))  # the page moved down; the new rows on top are the strip
    draw = ImageDraw.Draw(out)
    draw.rectangle([0, 0, cv.width - 1, sh - 1], fill=RED)
    for i, t in enumerate(lines):
        draw.text((pad, pad + i * lh), t, fill=WHITE, font=font)
    return out


def annotate(path, boxes, label):
    """Red outline drawn just OUTSIDE each box (so the element's own text stays readable) and the whole label, wrapped,
    in a red strip with white text added above the screenshot (the image grows taller; the page and its boxes are not
    covered). Line width and font grow with the image (a HiDPI 2560px screenshot gets 2x). Boxes are in the
    screenshot's pixels; a box wholly outside the image is refused. Returns False when Pillow is missing (image
    untouched)."""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return False
    try:
        img = Image.open(path)
        img.load()
    except (
        OSError,
        ValueError,
        Image.DecompressionBombError,
    ) as e:  # not a PNG, truncated, huge text chunk, or bomb: left as is
        raise core.BadInput(f"evidence: can't read {path.name} as an image ({e}); image left as is") from e
    W, H = img.size
    for x, y, w, h in boxes:
        if x >= W or y >= H or x + w <= 0 or y + h <= 0:
            raise core.BadInput(
                f"evidence: the box {x},{y},{w},{h} is outside the {W}x{H} image; boxes are in the "
                "screenshot's pixels (the box eval's numbers as is); image left as is"
            )
    if img.mode.startswith("I"):  # 16/32-bit grey: convert("RGB") clips every value > 255 to white
        img = img.convert("I").point(lambda v: v / 256).convert("L")
    alpha = "A" in img.getbands() or "transparency" in img.info  # palette/grey PNGs keep transparency in info
    img = img.convert("RGBA" if alpha else "RGB")
    scale = min(max(W / 1280, 1.0), 4.0)
    cv = Canvas(draw=ImageDraw.Draw(img), width=W, height=H, scale=scale, lw=max(2, round(3 * scale)))
    _draw_outlines(boxes, cv)
    # redacted as the console card is: an image is never scrubbed afterwards (scrub_tree reads text)
    text = " ".join(scrub.redact_json_text(scrub.redact(str(label))).split())
    if text:
        img = _draw_label(ImageDraw, ImageFont, text, img, cv)
    # a fresh temp file (O_EXCL): a planted .tmp symlink must not redirect the write outside evidence/
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            img.save(f, format="PNG")
        os.chmod(tmp, stat.S_IMODE(path.stat().st_mode))
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return True


# ---------- qa-mem console-card: a bug's console errors as an image ----------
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
    with where it came from, and a "more" counting the messages left out. [] when no error holds `match`."""
    from . import signals

    # as scrub_file redacts the saved console log: an image is never scrubbed afterwards
    groups = console_groups(signals.console_errors(scrub.redact_json_text(scrub.redact(text))), match)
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
    """The card as a PNG at path (its folder made if need be): a red heading, then each message wrapped to the card's
    width, never cut, its source in grey under it. False when Pillow is missing (nothing written)."""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return False
    fonts = {k: _font(ImageFont, size) for k, size in (("head", 24), ("msg", 20), ("src", 16), ("more", 16))}
    ink = {"head": WHITE, "msg": (32, 32, 32), "src": (96, 96, 96), "more": (96, 96, 96)}
    measure, room = ImageDraw.Draw(Image.new("RGB", (1, 1))), CARD_WIDTH - 2 * CARD_PAD
    rows, y, head_end = [], CARD_PAD // 2, 0
    for kind, text in lines:
        font = fonts[kind]
        asc, desc = font.getmetrics() if hasattr(font, "getmetrics") else (11, 0)
        y += CARD_PAD // 2 if kind == "msg" else 0  # a gap above each message
        for t in _wrap(measure, _shown(font, text), font, room):
            rows.append((kind, t, y))
            y += asc + desc + 4
        if kind == "head":
            y += CARD_PAD // 2
            head_end = y
    img = Image.new("RGB", (CARD_WIDTH, y + CARD_PAD), WHITE)
    draw = ImageDraw.Draw(img)
    draw.rectangle([0, 0, CARD_WIDTH - 1, head_end - 1], fill=RED)
    for kind, t, ty in rows:
        draw.text((CARD_PAD, ty), t, fill=ink[kind], font=fonts[kind])
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    path.parent.mkdir(parents=True, exist_ok=True)
    core.write(path, buf.getvalue())
    return True


def console_card(path, match=""):
    """The console-error evidence image (references/playwright-cli-tips.md, "Evidence image"): the open browser's
    console errors (`console error --all`), redacted, each different message once with its source and count, drawn as
    a card at path (<run>/evidence/<name>.png). Prints {path, made} (made false with a note when Pillow is missing: no
    image, the draft keeps its Console line); exit 1 when the console can't be read or no error holds `match` (nothing
    is saved then)."""

    png = evidence_png(path, must_exist=False)
    ok, said = session.pw(["console", "error", "--all"], CONSOLE_SECONDS)
    if not ok:
        print(f"console-card: the browser's console could not be read: {core.short(said, 200)}", file=sys.stderr)
        return 1
    lines = console_card_lines(said, match)
    if not lines:
        what = f" whose message holds {match!r}" if match else ""
        print(f"console-card: no console error{what} in this browser session: nothing saved", file=sys.stderr)
        return 1
    if not _draw_card(png, lines):
        print(json.dumps({"path": str(png), "made": False, "note": NO_PILLOW_CARD}))
        return 0
    print(json.dumps({"path": str(png), "made": True}))
    return 0
