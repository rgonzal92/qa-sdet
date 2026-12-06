"""Bug evidence images (qa_sdet.evidence): `qa-mem evidence`, and the red boxes and label `evidence.annotate` draws."""

import builtins
import importlib.util
import json
import os
import stat
import struct
import subprocess
import unittest
import zlib
from pathlib import Path
from unittest import mock

from support import Base, FakeBrowser, cli, done

from qa_sdet import core, evidence, run_folder


def white_png(w, h):
    """A plain white RGB PNG, built without Pillow (it is optional at runtime)."""
    chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    raw = b"".join(b"\0" + b"\xff" * 3 * w for _ in range(h))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def sample_png(w=1280, h=720):
    """A two-color (non-blank) RGB PNG, built without Pillow."""
    chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    top = b"\0" + b"\xee\xee\xee" * w
    bot = b"\0" + b"\x22\x44\x88" * w
    raw = top * (h // 2) + bot * (h - h // 2)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


LABEL = "TC-1 PASS: 130 saved"


HAVE_PIL = importlib.util.find_spec("PIL") is not None
LONG = (  # 194 characters: cut at 80 before, or at the image's edge
    "Saved at 131 km/h although the limit field says 130 is the maximum; the list shows 131 after a reload, "
    "the detail page shows 130, and no error message or warning appears anywhere on the form"
)


def no_pillow(name, *a, real=builtins.__import__, **k):
    if name == "PIL" or name.startswith("PIL."):
        raise ImportError(name)
    return real(name, *a, **k)


class Annotate(Base):
    """`evidence.annotate` draws in place (on the evidence/*.png `evidence_png` lets through) and does nothing when
    Pillow is missing."""

    def png(self, w=200, h=120):
        p = self.rundir("r") / "evidence" / "BUG-1.png"
        p.write_bytes(white_png(w, h))
        return p

    @unittest.skipUnless(HAVE_PIL, "Pillow not installed")
    def test_a_label_alone_is_a_caption_in_a_corner(self):  # an iframe shot the browser boxed: the label still fits
        from PIL import Image

        p = self.png()
        self.assertTrue(evidence.annotate(p, [], "POST /api/zones 500 shown as Saved"))
        img = Image.open(p).convert("RGB")
        self.assertEqual(img.getpixel((2, 2)), evidence.RED)  # the quiet top-left corner of a blank page
        self.assertIn(evidence.WHITE, [img.getpixel((x, y)) for x in range(0, 120) for y in range(0, 30)])

    @unittest.skipUnless(HAVE_PIL, "Pillow not installed")
    def test_box_and_label(self):
        from PIL import Image

        p = self.png()
        self.assertTrue(evidence.annotate(p, [(60, 60, 50, 30), (5, 5, 10, 10)], "Speed accepts 999"))
        img = Image.open(p).convert("RGB")
        sh = img.height - 120  # the label's strip on top: the page and its boxes moved down by it
        self.assertEqual(img.getpixel((57, sh + 75)), evidence.RED)  # outline just outside the first box's left edge
        self.assertEqual(img.getpixel((59, sh + 75)), evidence.RED)  # 3px wide
        self.assertEqual(img.getpixel((60, sh + 75)), (255, 255, 255))  # the element itself stays clear
        self.assertEqual(img.getpixel((85, sh + 75)), (255, 255, 255))
        self.assertEqual(img.getpixel((3, sh + 10)), evidence.RED)  # second box
        tag = [img.getpixel((x, y)) for x in range(0, 200) for y in range(0, sh)]
        self.assertGreater(tag.count(evidence.RED), 200)  # the label's strip sits above the page
        self.assertIn(evidence.WHITE, tag)  # with white text on it
        self.assertEqual(list(p.parent.iterdir()), [p])  # written in place, no temp file left

    def annotated(self, w, h, boxes, label, page=None):
        """(the image, the strip's height, each line drawn as ((x, y), text, font)) after annotate on a w x h page."""
        from PIL import Image, ImageDraw

        p = self.png(w, h) if page is None else page
        real, drawn = ImageDraw.ImageDraw.text, []

        def text(draw, xy, t, *a, **k):
            drawn.append((xy, t, k.get("font")))
            return real(draw, xy, t, *a, **k)

        with mock.patch.object(ImageDraw.ImageDraw, "text", text):
            self.assertTrue(evidence.annotate(p, boxes, label))
        img = Image.open(p).convert("RGB")
        self.assertEqual(img.width, w)
        return img, img.height - h, drawn

    @unittest.skipUnless(HAVE_PIL, "Pillow not installed")
    def test_a_long_label_sits_whole_in_a_strip_above_the_page(self):  # labels were cut at 80 chars or the image edge
        from PIL import Image, ImageDraw

        p = self.png(400, 300)
        page = Image.open(p).convert("RGB")
        d = ImageDraw.Draw(page)
        d.rectangle([0, 0, 399, 40], fill=(200, 200, 200))  # a page header, where a tag went before
        d.rectangle([20, 100, 120, 130], fill=(0, 0, 0))
        page.save(p)
        img, sh, drawn = self.annotated(400, 300, [], LONG, page=p)
        self.assertGreater(sh, 0)  # the image grew
        self.assertGreater(len(drawn), 2)
        self.assertEqual(" ".join(t for _, t, _ in drawn), LONG)  # every character, no …
        for (x, y), t, font in drawn:  # each line inside the strip
            left, top, right, bottom = ImageDraw.Draw(img).textbbox((x, y), t, font=font)
            self.assertEqual((min(left, 0), max(right, 400), min(top, 0), max(bottom, sh)), (0, 400, 0, sh), t)
        self.assertEqual(img.crop((0, sh, 400, sh + 300)).tobytes(), page.tobytes())  # the page below, unchanged
        strip = [img.getpixel((x, y)) for x in range(400) for y in range(sh)]
        self.assertGreater(strip.count(evidence.RED), len(strip) // 2)  # the strip is the label, not the page
        self.assertNotIn((200, 200, 200), strip)

    @unittest.skipUnless(HAVE_PIL, "Pillow not installed")
    def test_the_label_is_redacted_as_the_console_card_is_before_it_is_drawn(self):
        # the image is never scrubbed afterwards (scrub_tree reads text): a label that quotes a request, a URL or a
        # JSON body reaches the file as it is drawn
        label = (
            'POST /x?token=abc123secret answered {"password": "abc123secret", "name": "Ann"} 500 password=abc123secret'
        )
        _, _, drawn = self.annotated(1200, 300, [], label)
        shown = " ".join(t for _, t, _ in drawn)
        self.assertNotIn("abc123secret", shown)
        self.assertIn("token=[REDACTED]", shown)
        self.assertIn("password=[REDACTED]", shown)  # a secret name's value outside a URL (#69)
        self.assertIn("Ann", shown)  # only the secret-named key's value goes

    @unittest.skipUnless(HAVE_PIL, "Pillow not installed")
    def test_a_character_the_bundled_font_cannot_draw_is_written_as_its_code_not_left_a_box(self):
        # Pillow's bundled font has no glyph for an accented letter, a euro sign or a dash: each came out as a box
        label = "Zone \u00fcberschneidet sich \u2013 Preis 5 \u20ac, \u00bfqu\u00e9?"
        _, _, drawn = self.annotated(400, 300, [], label)
        font = drawn[0][2]
        box = bytes(font.getmask("\U0010ffff"))
        text = " ".join(t for _, t, _ in drawn)
        self.assertEqual([c for c in text if bytes(font.getmask(c)) == box], [])
        self.assertIn("\\u00fcberschneidet", text)  # and the reader can still tell which character it was
        self.assertIn("\\u20ac", text)
        kept = " ".join(t for _, t, _ in self.annotated(400, 300, [], "130 km/h \u00b0 \u2019")[2])
        self.assertEqual(kept, "130 km/h \u00b0 \u2019")  # a character the font does draw stays as it is

    @unittest.skipUnless(HAVE_PIL, "Pillow not installed")
    def test_the_strip_grows_a_line_at_a_time(self):
        _, short, one = self.annotated(400, 300, [], "Saved at 131")
        _, tall, many = self.annotated(400, 300, [], LONG)
        self.assertEqual(len(one), 1)
        self.assertGreater(len(many), 2)
        lh = many[1][0][1] - many[0][0][1]
        self.assertGreater(lh, 0)
        self.assertEqual(tall - short, (len(many) - 1) * lh)

    @unittest.skipUnless(HAVE_PIL, "Pillow not installed")
    def test_the_box_moves_down_with_the_page_and_the_label_covers_none_of_it(self):
        img, sh, _ = self.annotated(200, 120, [(60, 0, 50, 30)], LONG)  # a box at the top edge, where a tag went
        self.assertGreater(sh, 0)
        self.assertEqual(img.getpixel((57, sh + 15)), evidence.RED)  # the left band, moved down by the strip
        self.assertEqual(img.getpixel((60, sh + 15)), evidence.WHITE)  # the element itself stays clear
        self.assertEqual(img.getpixel((85, sh + 31)), evidence.RED)  # the band under it
        self.assertEqual(img.getpixel((85, sh)), evidence.WHITE)  # the band above it is off the page: none drawn
        page = [img.getpixel((x, y)) for x in range(200) for y in range(sh, sh + 120)]
        self.assertEqual(page.count(evidence.RED), 56 * 33 - 50 * 30)  # the outline (3px, clipped at the top) only

    @unittest.skipUnless(HAVE_PIL, "Pillow not installed")
    def test_a_box_at_the_image_edge_is_clipped_and_the_label_stays_off_the_page(self):
        from PIL import Image

        p = self.png()
        evidence.annotate(p, [(150, 0, 100, 20)], "x" * 200)  # top edge, sticks out on the right
        img = Image.open(p).convert("RGB")
        sh = img.height - 120
        self.assertEqual(img.getpixel((148, sh + 10)), evidence.RED)  # outline just outside the box
        self.assertNotEqual(
            img.getpixel((199, sh + 10)), evidence.RED
        )  # the box runs off the image: no band there, element kept
        self.assertEqual(img.getpixel((170, sh + 21)), evidence.RED)  # the band under it is drawn
        below = [img.getpixel((x, y)) for x in range(0, 200) for y in range(sh + 23, sh + 45)]
        self.assertEqual(below.count(evidence.RED), 0)  # the label is not on the page
        strip = [img.getpixel((x, y)) for x in range(0, 200) for y in range(0, sh)]
        self.assertGreater(strip.count(evidence.RED), 200)

    @unittest.skipUnless(HAVE_PIL, "Pillow not installed")
    def test_label_never_covers_another_box(self):
        from PIL import Image

        p = self.png(300, 160)  # the 46-char label wraps to two lines at 300px
        # live case: the 2nd box sits right above the 1st, where the label would go
        evidence.annotate(p, [(10, 60, 280, 16), (40, 30, 60, 20)], "0 closures shown although the API returned 404")
        img = Image.open(p).convert("RGB")
        sh = img.height - 160
        inside = [img.getpixel((x, y)) for x in range(44, 97) for y in range(sh + 34, sh + 47)]
        self.assertEqual(inside.count(evidence.RED), 0)  # inside of the 2nd box stays clear
        below = [img.getpixel((x, y)) for x in range(10, 290) for y in range(sh + 83, sh + 140)]
        self.assertEqual(below.count(evidence.RED), 0)  # nor anywhere on the page: the label is in the strip
        strip = [img.getpixel((x, y)) for x in range(0, 300) for y in range(0, sh)]
        self.assertGreater(strip.count(evidence.RED), 200)

    @unittest.skipUnless(HAVE_PIL, "Pillow not installed")
    def test_outline_outside_text_label_off_page_content_and_hidpi(self):  # outline hid the first glyph,
        from PIL import Image, ImageDraw  # label covered the Layer dropdown, 18px label unreadable at 2x

        for s in (1, 2):
            p = self.png(1280 * s, 720 * s)
            img = Image.open(p).convert("RGB")
            d = ImageDraw.Draw(img)
            d.rectangle([49 * s, 106 * s, 124 * s, 125 * s], outline=(128, 128, 128), fill=(200, 200, 200))  # dropdown
            d.rectangle([8 * s, 141 * s, 9 * s, 157 * s], fill=(0, 0, 0))  # first glyph of "0 closures shown"
            img.save(p)
            evidence.annotate(
                p, [(8 * s, 141 * s, 110 * s, 17 * s)], 'Closures API 404 shown as a plain "0 closures shown"'
            )
            img = Image.open(p).convert("RGB")
            sh = img.height - 720 * s  # the page moved down by the label's strip
            self.assertEqual(img.getpixel((8 * s, sh + 149 * s)), (0, 0, 0), s)  # the glyph is not painted over
            self.assertEqual(img.getpixel((8 * s - 1, sh + 149 * s)), evidence.RED, s)  # the outline hugs it outside
            drop = [img.getpixel((x, y)) for x in range(49 * s, 125 * s) for y in range(sh + 106 * s, sh + 126 * s)]
            self.assertEqual(drop.count(evidence.RED), 0, s)  # dropdown left visible
            strip = [img.getpixel((x, y)) for x in range(125 * s, 700 * s) for y in range(0, sh)]
            self.assertIn(evidence.WHITE, strip, s)  # the label's text, in its strip
            self.assertGreaterEqual(sh, 20 * s, s)  # the strip grows with the image
            lw = sum(img.getpixel((x, sh + 149 * s)) == evidence.RED for x in range(0, 8 * s))
            self.assertGreaterEqual(lw, 2 * s, s)

    @unittest.skipUnless(HAVE_PIL, "Pillow not installed")
    def test_long_label_wraps_on_a_narrow_image_and_box_off_image_is_refused(self):
        from PIL import Image

        p = self.png(390, 844)
        label = "Saved at 131 km/h; max is 130 and the error message never appears on mobile view"
        evidence.annotate(p, [(8, 400, 250, 20)], label)
        img = Image.open(p).convert("RGB")
        reds = [x for x in range(390) for y in range(0, 844, 2) if img.getpixel((x, y)) == evidence.RED]
        self.assertLessEqual(max(reds), 389)
        tag_rows = [y for y in range(844) if sum(img.getpixel((x, y)) == evidence.RED for x in range(20, 200)) > 90]
        self.assertGreater(len(tag_rows), 40)  # two lines tall, not one line clipped at the right edge
        before = p.read_bytes()
        with self.assertRaises(core.BadInput) as e:
            evidence.annotate(p, [(800, 1700, 100, 40)], "x")  # a 2x box on a 1x image
        self.assertEqual(p.read_bytes(), before)
        self.assertIn(f"outside the 390x{img.height} image", str(e.exception))  # the image as it is now, strip included

    def test_no_pillow(self):
        p = self.png()
        before = p.read_bytes()
        real = builtins.__import__

        def fake(name, *a, **k):
            if name == "PIL" or name.startswith("PIL."):
                raise ImportError(name)
            return real(name, *a, **k)

        with mock.patch.object(builtins, "__import__", fake):
            self.assertFalse(evidence.annotate(p, [(1, 1, 5, 5)], "x"))
        self.assertEqual(p.read_bytes(), before)

    def test_refuses_paths_outside_evidence(self):
        p = self.png()
        other = self.t / "x.png"
        other.write_bytes(p.read_bytes())
        (p.parent.parent / "bugs" / "a.png").write_bytes(p.read_bytes())
        (p.parent / "notes.txt").write_text("x")
        (p.parent / "link.png").symlink_to(other)
        for target in (
            other,
            p.parent.parent / "bugs" / "a.png",
            p.parent / "notes.txt",
            p.parent / "link.png",
            p.parent / "missing.png",
        ):
            with self.assertRaises(core.BadInput, msg=target):
                evidence.evidence_png(target)

    def test_refuses_another_projects_evidence(self):  # a link to another project's evidence png was drawn on
        p = self.png()
        other = self.t / "other" / "qa-out" / "r" / "evidence"
        other.mkdir(parents=True)
        (other / "a.png").write_bytes(p.read_bytes())
        (p.parent / "a.png").symlink_to(other / "a.png")
        (self.proj / "qa-out" / "r2").symlink_to(other.parent)  # a whole run folder linked to the other project
        before = (other / "a.png").read_bytes()
        for target in (p.parent / "a.png", self.proj / "qa-out" / "r2" / "evidence" / "a.png"):
            with self.assertRaises(core.BadInput, msg=target) as e:
                evidence.evidence_png(target)
            self.assertIn("of this project", str(e.exception))
        self.assertEqual((other / "a.png").read_bytes(), before)
        self.assertEqual(evidence.evidence_png(other / "a.png"), (other / "a.png").resolve())  # its own project: fine
        (p.parent / "same.png").symlink_to(p)  # a link within the same project stays allowed
        self.assertEqual(evidence.evidence_png(p.parent / "same.png"), p.resolve())

    def test_a_ticket_run_in_tickets_is_this_projects(self):  # qa-out/tickets/<run-folder>/evidence: one folder deeper
        p = self.rundir("tickets/PROJ-1-speed") / "evidence" / "TC-1.png"
        p.write_bytes(white_png(20, 20))
        self.assertEqual(evidence.evidence_png(p), p.resolve())
        self.assertEqual(
            evidence.evidence_png(p.parent / "TC-2.png", must_exist=False), (p.parent / "TC-2.png").resolve()
        )
        other = self.t / "other" / "qa-out" / "tickets" / "r" / "evidence"
        other.mkdir(parents=True)
        (other / "a.png").write_bytes(p.read_bytes())
        (p.parent / "a.png").symlink_to(other / "a.png")  # another project's, through a link
        with self.assertRaisesRegex(core.BadInput, "of this project"):
            evidence.evidence_png(p.parent / "a.png")

    def test_refuses_all_but_a_png_in_a_run_evidence_folder(self):
        p = self.png()
        ev, other, loose = p.parent, self.t / "other", self.proj / "qa-out" / "evidence"
        for d in (other, ev / "sub", loose):
            d.mkdir()
        (ev / "linkdir").symlink_to(other)
        for f in (other / "x.png", ev / "BUG-1.jpg", ev / "BUG-1.png.sh", ev / "sub" / "x.png", loose / "x.png"):
            f.write_bytes(p.read_bytes())
        for target in (
            ev / "BUG-1.jpg",
            ev / "BUG-1.png.sh",
            ev / "sub" / "x.png",
            ev / "linkdir" / "x.png",
            ev,
            loose / "x.png",
            f"{ev}/../../../x.png",
            ev / "*.png",
            "-x.png",
        ):
            with self.assertRaises(core.BadInput, msg=target):
                evidence.evidence_png(target)

    @unittest.skipUnless(HAVE_PIL, "Pillow not installed")
    def test_an_unreadable_image_is_bad_input_and_kept(self):  # non-PNG, truncated, huge -> tracebacks
        from PIL import Image

        p = self.png()
        fake, cut = p.parent / "fake.png", p.parent / "cut.png"
        fake.write_text("<html>not a png</html>")
        cut.write_bytes(p.read_bytes()[:60])
        for f in (fake, cut):
            before = f.read_bytes()
            with self.assertRaises(core.BadInput, msg=f) as e:
                evidence.annotate(f, [(1, 1, 5, 5)], "x")
            self.assertEqual(f.read_bytes(), before, f)
            self.assertIn("can't read", str(e.exception))
        with mock.patch.object(Image, "MAX_IMAGE_PIXELS", 100), self.assertRaises(core.BadInput):  # decompression bomb
            evidence.annotate(p, [(1, 1, 5, 5)], "x")
        self.assertEqual(sorted(x.name for x in p.parent.iterdir()), ["BUG-1.png", "cut.png", "fake.png"])

    @unittest.skipUnless(HAVE_PIL, "Pillow not installed")
    def test_planted_temp_link_is_not_written_through(self):  # .BUG-1.png.tmp -> outside file was overwritten
        p = self.png()
        victim = self.t / "victim.txt"
        victim.write_text("keep")
        (p.parent / ".BUG-1.png.tmp").symlink_to(victim)
        os.chmod(p, 0o644)
        self.assertTrue(evidence.annotate(p, [(1, 1, 5, 5)], "x"))
        self.assertEqual(victim.read_text(), "keep")
        self.assertFalse(p.is_symlink())
        self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o644)  # mode kept

    @unittest.skipUnless(HAVE_PIL, "Pillow not installed")
    def test_palette_and_16_bit_pngs(self):  # transparent palette went black, 16-bit grey went all white
        from PIL import Image

        p = self.png()
        im = Image.new("P", (40, 40), 0)
        im.save(p, transparency=0)
        evidence.annotate(p, [(1, 1, 5, 5)], "x")
        img = Image.open(p).convert("RGBA")
        self.assertEqual(img.getpixel((30, img.height - 40 + 30))[3], 0)  # still transparent, below the label's strip
        Image.new("I;16", (40, 40), 32768).save(p)
        evidence.annotate(p, [(1, 1, 5, 5)], "x")
        img = Image.open(p).convert("RGB")
        self.assertEqual(img.getpixel((30, img.height - 40 + 30)), (128, 128, 128))

    @unittest.skipUnless(HAVE_PIL, "Pillow not installed")
    def test_label_strip_has_dark_divider_above_viewport(self):
        from PIL import Image

        p = self.png(200, 100)
        self.assertTrue(evidence.annotate(p, [], "Saved at 131; max is 130"))
        img = Image.open(p).convert("RGB")
        sh = img.height - 100
        self.assertGreater(sh, 10)
        self.assertEqual(img.getpixel((10, sh - 1)), evidence.DIVIDER)
        self.assertEqual(img.getpixel((10, sh)), (255, 255, 255))  # viewport pixels untouched


def rc_res(boxes=None, status=None, shot=False, **extra):
    """What evidence's run-code prints: resolved boxes (or error status) and whether it captured the screenshot."""
    payload = {"vw": extra.pop("vw", 1280), "vh": extra.pop("vh", 720)}
    if boxes is not None:
        payload["boxes"] = boxes
    if status is not None:
        payload["status"] = status
    elif boxes is not None and "unboxed" not in extra:
        payload["found"] = True  # the lookup finished: every target found
    if shot:
        payload["shot"] = True
    payload.update({k: v for k, v in extra.items() if v is not None})
    return done(0, out=json.dumps(payload) + "\n")


NO_RUN_CODE = done(1, err="error: unknown command 'run-code'")  # an older browser tool: the ref's highlight instead


def rc_data(code):
    """The JSON data a fixed run-code script carries."""
    return json.loads(code.split("const D = ", 1)[1].split(";\n", 1)[0])


def shot_file(cmd):
    """Where a faked browser command writes its screenshot: a screenshot command's --filename, a run-code's data
    `png` (the staged name, run_folder.staged), else None."""
    for word in cmd:
        if str(word).startswith("--filename="):
            return Path(word.split("=", 1)[1])
    if "run-code" in cmd:
        png = rc_data(cmd[-1]).get("png")
        return Path(png) if png else None
    return None


class Evidence(Base):
    """`qa-mem evidence <png> ([--selector <css>]... [--locator <loc>]... [--ref <ref>]... | --no-box) [--keep-raw] --label <text>`."""

    def setUp(self):
        super().setUp()
        self.png = self.proj / "qa-out/r/evidence/TC-1.png"
        self.png.parent.mkdir(parents=True)

    def run_evidence(
        self,
        *args,
        png=None,
        outputs=(),
        annotate=True,
        writes=True,
        unreadable=False,
        png_bytes=None,
    ):
        """unreadable: annotate refuses the image (core.BadInput), as for an empty or cut-short file."""
        target_png = png or self.png
        calls, outs = [], list(outputs)
        raw_bytes = png_bytes if png_bytes is not None else sample_png(1280, 720)

        def fake(cmd, **kw):
            calls.append(cmd)
            res = outs.pop(0) if outs else done(0)
            if writes and ("screenshot" in cmd or ("run-code" in cmd and '"shot": true' in (res.stdout or ""))):
                target_png.parent.mkdir(parents=True, exist_ok=True)
                (shot_file(cmd) or target_png).write_bytes(raw_bytes)
            return res

        refused = core.BadInput(f"evidence: can't read {target_png}")
        with (
            FakeBrowser(fake),
            mock.patch.object(
                evidence, "annotate", return_value=annotate, side_effect=refused if unreadable else None
            ) as ann,
            mock.patch.object(evidence, "has_pillow", return_value=annotate),  # annotate draws only with Pillow
        ):
            code, out, err = cli("evidence", str(target_png), *args)
        return code, (json.loads(out) if out.strip() else None), calls, ann, err

    def test_validate_label_rejects_blank_short_and_generic_placeholders(self):
        for bad in (
            "",
            "   ",
            "x",
            "abcd",
            "test",
            "Test result",
            "Test result.",
            "Screenshot",
            "Screenshot evidence!",
            "evidence",
            "Passed",
            "FAILED",
            "pass",
            "fail",
            "ok",
            "bug",
            "error",
            ".....",
        ):
            with self.subTest(bad=bad):
                code, out, calls, _, err = self.run_evidence("--selector", "#msg", "--label", bad)
                self.assertEqual((code, calls), (2, []), (bad, err))
                self.assertIn("--label", err)
        self.assertEqual(evidence.validate_label("  TC-1 PASS: 130 saved  "), "TC-1 PASS: 130 saved")

    def test_a_ref_that_looks_like_an_option_is_refused(self):  # it would reach playwright-cli as one
        code, out, calls, _, err = self.run_evidence("--ref", "--config=/tmp/x.json", "--label", LABEL)
        self.assertEqual((code, calls), (2, []))
        self.assertIn("--ref", err)

    def test_an_unparseable_locator_is_refused(self):
        code, out, calls, _, err = self.run_evidence("--locator", "page.evaluate(() => alert(1))", "--label", LABEL)
        self.assertEqual((code, calls), (2, []))
        self.assertIn("--locator", err)

    def test_a_browser_command_that_hangs_or_is_not_installed_is_exit_1_with_a_message_not_a_traceback(self):
        """`evidence` says exit 1 when a browser command fails; session.pw (console-card, finish) already turns a timeout
        and a missing playwright-cli into its failure, but `evidence` let both escape as a traceback."""
        for exc in (subprocess.TimeoutExpired("playwright-cli", 60), FileNotFoundError("playwright-cli")):
            for how in (("--selector", "#msg"), ("--ref", "e12"), ("--locator", "getByRole('status')")):
                with self.subTest(exc=type(exc).__name__, how=how[0]):
                    with FakeBrowser(exc):
                        code, out, err = cli("evidence", str(self.png), *how, "--label", LABEL)
                    self.assertEqual((code, out), (1, ""))
                    self.assertTrue(err.startswith("evidence: "), err)

    def test_a_locator_the_live_runs_evidence_found_goes_to_its_sidecar(self):
        """Found live: a run proved its framed locators through evidence alone, and none reached memory."""
        import time

        self.config(qaBaseUrl="https://qa.example.com/app")
        run = self.rundir("2026-11-30-PROJ-1")
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.proj)
        (self.home / ".active").write_text(
            json.dumps({"expires": time.time() + 3600, "run_dir": str(run), "slug": "zones"})
        )
        loc = "locator('#app').contentFrame().getByTestId('save')"
        for png in (run / "evidence/TC-1.png", self.png):  # another run's folder: nothing saved
            res = rc_res(boxes=[[10, 20, 30, 40]], shot=True, href="https://qa.example.com/app/zones?tab=1")
            code, *_ = self.run_evidence("--locator", loc, "--label", LABEL, png=png, outputs=[res])
            self.assertEqual(code, 0)
        lines = run_folder.browser_file(run, "zones", "auto-locators").read_text().splitlines()
        self.assertEqual(
            [json.loads(x) for x in lines], [{"route": "/zones", "locator": loc, "source": "evidence", "exact": True}]
        )
        # the screenshot failed after the lookup: nothing more saved (as before the pipeline)
        res = rc_res(boxes=[[10, 20, 30, 40]], href="https://qa.example.com/app/zones", error="Target crashed")
        code, *_ = self.run_evidence("--locator", loc, "--label", LABEL, png=run / "evidence/TC-2.png", outputs=[res])
        self.assertEqual(code, 1)
        self.assertEqual(len(run_folder.browser_file(run, "zones", "auto-locators").read_text().splitlines()), 1)

    def test_a_locator_found_on_a_sections_host_page_goes_to_the_section(self):
        """#28, ADR 0015: page-start leaves a section's run on its host page's URL; what evidence found there is the
        brief's section's, not the host page's."""
        import time

        route = "/workspace#/section/group-a/settings/general"
        self.config(qaBaseUrl="https://qa.example.com/app", sectionHosts=["/workspace"])
        run = self.rundir("2026-12-04-PROJ-1")
        run_folder.brief(run, "sec").write_text(f"# Explorer brief\nroute: {route}\nslug: sec\nmode: ticket\n")
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.proj)
        (self.home / ".active").write_text(
            json.dumps({"expires": time.time() + 3600, "run_dir": str(run), "slug": "sec"})
        )
        for n, href in enumerate(("https://qa.example.com/app/workspace", "https://qa.example.com/app/other")):
            res = rc_res(boxes=[[10, 20, 30, 40]], shot=True, href=href)
            code, *_ = self.run_evidence(
                "--locator", "getByLabel('Name')", "--label", LABEL, png=run / f"evidence/TC-{n}.png", outputs=[res]
            )
            self.assertEqual(code, 0)
        lines = run_folder.browser_file(run, "sec", "auto-locators").read_text().splitlines()
        self.assertEqual([json.loads(x)["route"] for x in lines], [route, "/other"])

    def test_selector_box_and_screenshot_are_one_call_drawn_with_pillow(self):
        """Scroll, box and screenshot in one fixed run-code: one settle wait, and nothing moves between the box and the
        image. The selector and the image's path enter as JSON data only."""
        sel = "a[title=\"it's\"]'); process.exit(1); //`${x}`"
        code, out, calls, ann, err = self.run_evidence(
            "--selector", sel, "--label", LABEL, outputs=[rc_res(boxes=[[10, 20, 30, 40]], shot=True)]
        )
        self.assertEqual(
            (code, out),
            (0, {"path": str(self.png), "annotated": True, "method": "pillow", "boxes": 1, "label_drawn": True}),
            err,
        )
        self.assertEqual([c[2:4] for c in calls], [["--raw", "run-code"]])  # no screenshot command of its own
        data = rc_data(calls[0][-1])
        self.assertEqual(data["targets"], [{"kind": "selector", "value": sel, "raw": sel}])
        self.assertEqual(data["png"], str(run_folder.staged(self.png)))  # its evidence name once checked
        self.assertEqual(calls[0][-1].replace(json.dumps(data), "__DATA__"), evidence.EVIDENCE_RC)
        self.assertEqual(ann.call_args[0][1:], ([(10, 20, 30, 40)], LABEL))
        code, out, calls, _, err = self.run_evidence(
            "--selector",
            "#msg",
            "--label",
            LABEL,
            outputs=[rc_res(boxes=[[1, 2, 3, 4]], error="disk")],
        )
        self.assertEqual((code, out, len(calls)), (1, None, 1))
        self.assertIn("screenshot failed: disk", err)

    def test_multi_target_selector_locator_and_ref_pass_multiple_boxes(self):
        code, out, calls, ann, err = self.run_evidence(
            "--selector",
            "#speed",
            "--locator",
            "getByRole('alert')",
            "--ref",
            "f1e4",
            "--label",
            "Invalid speed highlights input and alert",
            outputs=[rc_res(boxes=[[10, 20, 100, 30], [10, 60, 200, 24], [300, 20, 80, 30]], shot=True)],
        )
        self.assertEqual(
            (code, out),
            (0, {"path": str(self.png), "annotated": True, "method": "pillow", "boxes": 3, "label_drawn": True}),
            err,
        )
        data = rc_data(calls[0][-1])
        self.assertEqual(
            data["targets"],
            [
                {"kind": "selector", "value": "#speed", "raw": "#speed"},
                {"kind": "locator", "value": [["role", "alert", None, False]], "raw": "getByRole('alert')"},
                {"kind": "ref", "value": "f1e4", "raw": "f1e4"},
            ],
        )
        self.assertEqual(
            ann.call_args[0][1:],
            ([(10, 20, 100, 30), (10, 60, 200, 24), (300, 20, 80, 30)], "Invalid speed highlights input and alert"),
        )

    def test_no_box_captures_label_only_with_and_without_pillow(self):
        code, out, calls, ann, err = self.run_evidence(
            "--no-box", "--label", "Dropdown menu expanded on form", outputs=[rc_res(boxes=[], shot=True)]
        )
        self.assertEqual(
            (code, out),
            (0, {"path": str(self.png), "annotated": True, "method": "pillow", "boxes": 0, "label_drawn": True}),
            err,
        )
        self.assertEqual(rc_data(calls[0][-1])["targets"], [])
        self.assertEqual(ann.call_args[0][1:], ([], "Dropdown menu expanded on form"))
        # Without Pillow: plain screenshot, annotated False, label_drawn False
        code, out, calls, _, err = self.run_evidence(
            "--no-box", "--label", "Dropdown menu expanded on form", annotate=False
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(
            (out["annotated"], out["method"], out["boxes"], out["label_drawn"]),
            (False, "screenshot", 0, False),
        )
        self.assertIn("Pillow not installed", out["note"])
        self.assertTrue(any("screenshot" in c for c in calls), calls)

    def test_the_page_is_scrolled_at_once_with_inline_center_and_raf_settle(self):
        """Scroll uses block+inline center instant, checks visibility/occlusion, hides overlays, disables animations."""
        for snippet in (
            "block: 'center', inline: 'center', behavior: 'instant'",
            "requestAnimationFrame",
            "checkVisibility",
            "elementsFromPoint",
            "hideOverlays",
            "animations: 'disabled'",
            "scale: 'css'",
            "page.frames()",
        ):
            self.assertIn(snippet, evidence.EVIDENCE_RC, snippet)

    def test_hidden_missing_offscreen_and_occluded_save_nothing_and_say_why(self):
        cases = (
            (rc_res(status="missing", target=".err"), "no element matches"),
            (rc_res(status="hidden", target=".err"), "has no size on the page"),
            (rc_res(status="offscreen", target="#far"), "not on screen"),
            (rc_res(status="occluded", target="#far", occluded='header#sticky "Nav"'), "occluded"),
        )
        for res, want in cases:
            with self.subTest(want=want):
                self.png.unlink(missing_ok=True)
                code, out, calls, _, err = self.run_evidence("--selector", ".err", "--label", LABEL, outputs=[res])
                self.assertEqual((code, out, len(calls)), (1, None, 1), err)
                self.assertIn(want, err)
                self.assertFalse(self.png.exists())

    def test_a_failed_evidence_leaves_no_earlier_image_under_its_name(self):
        """#68 C4: exit 1 saves nothing, and an image an earlier call saved under the name goes too (the explorer
        would cite it), as run-cases removes its own."""
        self.png.write_bytes(sample_png(1280, 720))
        missing = {"status": "missing", "target": "#msg"}
        with (
            FakeBrowser(lambda cmd: done(0, out=json.dumps(missing) + "\n")),
            mock.patch.object(evidence, "has_pillow", return_value=True),
        ):
            code, _, _ = cli("evidence", str(self.png), "--selector", "#msg", "--label", LABEL)
        self.assertEqual(code, 1)
        self.assertFalse(self.png.exists(), "the earlier image is still there after exit 1")

    @unittest.skipUnless(HAVE_PIL, "Pillow not installed")
    def test_blank_single_color_and_viewport_mismatch_are_rejected_and_unlinked(self):
        def capture(raw_png, vw=1280, vh=720, boxes=None):
            boxes = [[10, 20, 30, 40]] if boxes is None else boxes

            def fake(cmd, **kw):
                shot_file(cmd).write_bytes(raw_png)
                return rc_res(boxes=boxes, shot=True, vw=vw, vh=vh)

            with FakeBrowser(fake):
                return cli("evidence", str(self.png), "--selector", "#msg", "--label", LABEL)

        # Single-color blank capture
        code, out, err = capture(white_png(1280, 720))
        self.assertEqual((code, out), (1, ""), err)
        self.assertIn("blank", err.lower())
        self.assertFalse(self.png.exists())
        self.assertFalse((run_folder.raw(self.png.parent.parent) / "TC-1.png").exists())
        # Viewport size mismatch (2x HiDPI image vs 1x CSS viewport)
        code, out, err = capture(sample_png(640, 360), vw=1280, vh=720)
        self.assertEqual((code, out), (1, ""), err)
        self.assertIn("viewport", err.lower())
        self.assertFalse(self.png.exists())

    @unittest.skipUnless(HAVE_PIL, "Pillow not installed")
    def test_raw_original_saved_automatically_for_bug_and_with_keep_raw_for_case(self):
        from PIL import Image

        raw_bytes = sample_png(200, 120)

        def run_real(png_path, *extra):
            def fake(cmd, **kw):
                png_path.parent.mkdir(parents=True, exist_ok=True)
                shot_file(cmd).write_bytes(raw_bytes)
                return rc_res(boxes=[[40, 40, 50, 30]], shot=True, vw=200, vh=120)

            with FakeBrowser(fake):
                return cli("evidence", str(png_path), "--selector", "#msg", *extra, "--label", LABEL)

        # BUG-1.png auto-saves unmodified copy to .data/raw/BUG-1.png before annotating
        bug_png = self.proj / "qa-out/r/evidence/BUG-1.png"
        code, out, err = run_real(bug_png)
        self.assertEqual(code, 0, err)
        res = json.loads(out)
        raw_bug = run_folder.raw(self.proj / "qa-out/r") / "BUG-1.png"
        self.assertEqual(res.get("raw_path"), str(raw_bug))
        self.assertTrue(raw_bug.is_file())
        self.assertEqual(raw_bug.read_bytes(), raw_bytes)  # unmodified original
        with Image.open(bug_png) as im:
            self.assertGreater(im.height, 120)  # annotated copy has top strip
        with Image.open(raw_bug) as im:
            self.assertEqual(im.size, (200, 120))  # raw copy has no strip or box

        # TC-1.png does NOT save .data/raw/TC-1.png by default
        tc_png = self.proj / "qa-out/r/evidence/TC-1.png"
        code, out, err = run_real(tc_png)
        self.assertEqual(code, 0, err)
        self.assertNotIn("raw_path", json.loads(out))
        self.assertFalse((run_folder.raw(self.proj / "qa-out/r") / "TC-1.png").exists())

        # TC-2.png WITH --keep-raw DOES save .data/raw/TC-2.png
        tc2_png = self.proj / "qa-out/r/evidence/TC-2.png"
        code, out, err = run_real(tc2_png, "--keep-raw")
        self.assertEqual(code, 0, err)
        raw_tc2 = run_folder.raw(self.proj / "qa-out/r") / "TC-2.png"
        self.assertEqual(json.loads(out).get("raw_path"), str(raw_tc2))
        self.assertEqual(raw_tc2.read_bytes(), raw_bytes)

    def test_without_pillow_or_with_a_ref_the_browser_draws_the_box_and_always_hides_it(self):
        code, out, calls, _, _ = self.run_evidence(
            "--selector", "#msg", "--label", LABEL, outputs=[rc_res(boxes=[[1, 2, 3, 4]])], annotate=False
        )
        self.assertEqual((code, out["method"], out["annotated"], out["label_drawn"]), (0, "highlight", True, False))
        self.assertEqual(calls[-1], ["playwright-cli", "-s=qa", "highlight", "--hide"])
        self.assertIn(["playwright-cli", "-s=qa", "highlight", "#msg", "--style", evidence.HIGHLIGHT_STYLE], calls)
        code, out, calls, _, err = self.run_evidence(  # no run-code in the tool: scroll, highlight, screenshot
            "--ref",
            "f1e15",
            "--label",
            LABEL,
            outputs=[NO_RUN_CODE, done(0), done(0), done(1, err="screenshot failed")],
        )
        self.assertEqual(code, 1)
        self.assertIn("screenshot failed", err)
        self.assertEqual(
            calls[-1], ["playwright-cli", "-s=qa", "highlight", "--hide"]
        )  # no red box left for the next image

    def test_without_pillow_the_browser_draws_the_box_and_the_image_is_kept(self):
        outs = [rc_res(boxes=[[1, 2, 3, 4]])]
        calls = []

        def fake(cmd, **kw):
            calls.append(cmd)
            if "screenshot" in cmd:
                shot_file(cmd).write_bytes(b"png")
            return outs.pop(0) if outs else done(0)

        with (
            FakeBrowser(fake),
            mock.patch.object(builtins, "__import__", no_pillow),
        ):
            code, out, _ = cli("evidence", str(self.png), "--selector", "#msg", "--label", LONG)
        self.assertEqual((code, json.loads(out)["method"]), (0, "highlight"))
        self.assertIn(["playwright-cli", "-s=qa", "highlight", "#msg", "--style", evidence.HIGHLIGHT_STYLE], calls)
        self.assertEqual(calls[-1], ["playwright-cli", "-s=qa", "highlight", "--hide"])
        self.assertEqual(self.png.read_bytes(), b"png")  # the browser's screenshot, as taken

    def test_without_pillow_one_screenshot_is_taken(self):
        """Pillow is checked before the first screenshot: without it, that screenshot was taken, dropped and taken again
        with the browser's box."""
        for how in (("--selector", "#msg"), ("--ref", "f1e3")):
            outs, calls = [rc_res(boxes=[[1, 2, 3, 4]])], []

            def fake(cmd, outs=outs, calls=calls, **kw):
                calls.append(cmd)
                if "screenshot" in cmd:
                    shot_file(cmd).write_bytes(b"png")
                return outs.pop(0) if outs else done(0)

            with (
                FakeBrowser(fake),
                mock.patch.object(builtins, "__import__", no_pillow),
            ):
                code, out, _ = cli("evidence", str(self.png), *how, "--label", LABEL)
            self.assertEqual((code, json.loads(out)["method"]), (0, "highlight"), how)
            self.assertEqual(sum("screenshot" in c for c in calls), 1, calls)
            self.assertEqual(calls[-1], ["playwright-cli", "-s=qa", "highlight", "--hide"])

    def test_a_browser_error_on_stdout_with_exit_0_is_a_failure(self):  # session.pw reads it so; evidence did not
        err_out = done(0, out="### Error\nTarget page, context or browser has been closed")
        on_screen = rc_res(boxes=[[1, 2, 3, 4]])
        for name, how, outputs in (
            ("highlight", ("--selector", "#msg"), [on_screen, err_out]),
            ("screenshot", ("--selector", "#msg"), [on_screen, done(0), err_out]),
            ("the ref's scroll", ("--ref", "e5"), [done(0), err_out]),
        ):
            with self.subTest(name):
                self.png.unlink(missing_ok=True)
                code, out, _, _, err = self.run_evidence(*how, "--label", LABEL, outputs=outputs, annotate=False)
                self.assertEqual((code, out), (1, None), err)
                self.assertTrue(err.startswith("evidence: "), err)

    def test_a_screenshot_that_wrote_no_image_is_a_failure(self):
        code, out, _, _, err = self.run_evidence(
            "--selector", "#msg", "--label", LABEL, outputs=[rc_res(boxes=[[1, 2, 3, 4]])], annotate=False, writes=False
        )
        self.assertEqual((code, out), (1, None))
        self.assertIn("no image was written", err)

    def test_the_browser_screenshot_makes_a_missing_evidence_folder(self):
        self.png.parent.rmdir()
        code, out, _, _, err = self.run_evidence(
            "--selector", "#msg", "--label", LABEL, outputs=[rc_res(boxes=[[1, 2, 3, 4]])], annotate=False
        )
        self.assertEqual((code, out["method"]), (0, "highlight"), err)
        self.assertTrue(self.png.is_file())

    def test_an_image_annotate_cannot_read_is_removed_and_is_exit_1(self):
        for name, how, outputs in (
            ("pillow", ("--selector", "#msg"), [rc_res(boxes=[[10, 20, 30, 40]], shot=True)]),
            ("highlight", ("--ref", "e5"), [NO_RUN_CODE]),  # the browser's highlight, then the label's strip
        ):
            with self.subTest(name):
                self.png.write_bytes(b"")  # what the screenshot left
                code, out, _, _, err = self.run_evidence(*how, "--label", LABEL, outputs=outputs, unreadable=True)
                self.assertEqual((code, out), (1, None), err)
                self.assertTrue(err.startswith("evidence: can't read"), err)
                self.assertFalse(self.png.exists())

    def test_a_ref_gets_the_same_box_and_label_as_a_selector(self):
        code, out, calls, ann, err = self.run_evidence(
            "--ref", "f1e15", "--label", "TC-1 FAIL: 131", outputs=[rc_res(boxes=[[83, 160, 75, 21]], shot=True)]
        )
        self.assertEqual((code, out["method"]), (0, "pillow"), err)
        self.assertEqual([c[2:4] for c in calls], [["--raw", "run-code"]])
        self.assertEqual(rc_data(calls[0][-1])["targets"], [{"kind": "ref", "value": "f1e15", "raw": "f1e15"}])
        self.assertIn("aria-ref=", calls[0][-1])
        self.assertEqual(ann.call_args[0][1:], ([(83, 160, 75, 21)], "TC-1 FAIL: 131"))
        code, out, calls, _, err = self.run_evidence(
            "--ref", "e5", "--label", LABEL, outputs=[rc_res(status="hidden", target="e5")]
        )
        self.assertEqual((code, out, len(calls)), (1, None, 1))
        self.assertIn("has no size on the page", err)
        # a browser tool without `run-code`: the browser's own box, with a clear overlay over the element
        code, out, calls, _, _ = self.run_evidence(
            "--ref", "e5", "--label", LABEL, outputs=[done(1, err="error: unknown command 'run-code'")]
        )
        self.assertEqual((code, out["method"]), (0, "highlight"))
        self.assertIn(["playwright-cli", "-s=qa", "highlight", "e5", "--style", evidence.HIGHLIGHT_STYLE], calls)
        self.assertIn("background: transparent", evidence.HIGHLIGHT_STYLE)

    def test_a_ref_image_the_browser_boxed_gets_its_label_as_a_caption(self):  # no run-code in the tool
        code, out, calls, ann, _ = self.run_evidence("--ref", "f1e15", "--label", "Saved at 131", outputs=[NO_RUN_CODE])
        self.assertEqual((code, out["method"], out["label_drawn"]), (0, "highlight", True))
        self.assertEqual(ann.call_args[0][1:], ([], "Saved at 131"))

    def test_refusals(self):
        code, _, calls, _, err = self.run_evidence(
            "--selector", "#none", "--label", LABEL, outputs=[rc_res(status="missing", target="#none")]
        )
        self.assertEqual(code, 1)
        self.assertIn("no element matches", err)
        outside = self.proj / "qa-out/r/bugs/x.png"
        for args in (
            ["--selector", "#a"],
            ["--label", LABEL],  # neither target nor --no-box
            ["--selector", "#a", "--no-box", "--label", LABEL],  # mutually exclusive
            ["--locator", "getByRole('button')", "--no-box", "--label", LABEL],
            ["--ref", "e1", "--no-box", "--label", LABEL],
        ):
            self.assertEqual(cli("evidence", str(self.png), *args)[0], 2, args)
        self.assertEqual(cli("evidence", str(outside), "--selector", "#a", "--label", LABEL)[0], 2)

    def test_png_annotation_marker_roundtrip_and_no_pillow_highlight_stamp(self):
        import base64

        plain_bytes = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
        )
        # Plain PNG -> False; non-PNG stub -> None; missing file -> None
        self.png.write_bytes(plain_bytes)
        self.assertIs(evidence.png_annotated(self.png), False)
        stub = self.png.with_name("stub.png")
        stub.write_bytes(b"png")
        self.assertIsNone(evidence.png_annotated(stub))
        self.assertIs(evidence.stamp_png_annotated(stub), False)
        self.assertEqual(stub.read_bytes(), b"png")
        self.assertIsNone(evidence.png_annotated(self.png.with_name("missing.png")))

        # Pillow annotate() stamps the marker
        if evidence.has_pillow():
            from PIL import Image

            Image.new("RGB", (100, 80), (10, 20, 30)).save(self.png, format="PNG")
            self.assertIs(evidence.png_annotated(self.png), False)
            self.assertTrue(evidence.annotate(self.png, [(10, 10, 20, 20)], LABEL))
            self.assertIs(evidence.png_annotated(self.png), True)

        # Without Pillow: highlight fallback stamps real PNG; --no-box stays unstamped
        def fake_pw(cmd, outs, **kw):
            if "screenshot" in cmd:
                shot_file(cmd).write_bytes(plain_bytes)
            return outs.pop(0) if outs else done(0)

        outs = [rc_res(boxes=[[1, 2, 3, 4]])]
        with (
            FakeBrowser(lambda c, **kw: fake_pw(c, outs, **kw)),
            mock.patch.object(builtins, "__import__", no_pillow),
        ):
            code, out, _ = cli("evidence", str(self.png), "--selector", "#msg", "--label", LABEL)
        self.assertEqual((code, json.loads(out)["annotated"]), (0, True))
        self.assertIs(evidence.png_annotated(self.png), True)

        outs2 = [done(0)]
        with (
            FakeBrowser(lambda c, **kw: fake_pw(c, outs2, **kw)),
            mock.patch.object(builtins, "__import__", no_pillow),
        ):
            code, out, _ = cli("evidence", str(self.png), "--no-box", "--label", LABEL)
        self.assertEqual((code, json.loads(out)["annotated"]), (0, False))
        self.assertIs(evidence.png_annotated(self.png), False)


class Pipeline(Base):
    """evidence's public pipeline, the one every run-cases image goes through: finish (a screenshot the page took,
    checked and annotated), screenshot (the page alone) and capture (its own lookup)."""

    def setUp(self):
        super().setUp()
        self.png = self.proj / "qa-out/r/evidence/TC-1.png"
        self.png.parent.mkdir(parents=True)

    def finish(self, res, pillow=True, **shot):
        """finish's Taken for the page's answer `res` (its screenshot written when it says shot), and annotate's mock."""
        if res.get("shot"):
            run_folder.staged(self.png).write_bytes(sample_png(1280, 720))
        with (
            mock.patch.object(evidence, "has_pillow", return_value=pillow),
            mock.patch.object(evidence, "annotate", return_value=pillow) as drawn,
        ):
            return evidence.finish(evidence.Shot(png=self.png, label=LABEL, **shot), res), drawn

    def test_only_a_lookup_that_finished_found_its_targets(self):
        """Found in review: a lookup that threw ({error}) counted as found, and its locators were saved."""
        res = {"boxes": [[1, 2, 3, 4]], "vw": 1280, "vh": 720, "shot": True}
        self.assertIs(self.finish(res | {"found": True})[0].found, True)
        self.assertIs(self.finish(res)[0].found, False)  # no word that it finished
        self.assertIs(
            self.finish({"boxes": [], "error": "Execution context was destroyed", "found": True})[0].found, False
        )
        self.assertIs(self.finish({"status": "missing", "target": "#msg"})[0].found, False)

    def test_a_failed_lookup_leaves_an_earlier_image_alone(self):
        """finish removes only an image it refused: a lookup that took none leaves the file as it was (the
        capture step that wants a stale one gone removes it itself)."""
        self.png.write_bytes(b"earlier")
        taken, _ = self.finish({"status": "occluded", "target": "#msg", "occluded": "header#top"})
        self.assertTrue(taken.error)
        self.assertEqual(self.png.read_bytes(), b"earlier")

    def lookup(self, answer, *targets, pillow=True, **kw):
        """capture's Taken, the browser calls, the lookups' data and their time limits, for EVIDENCE_RC answering
        `answer` (a dict, or a done(...)); a screenshot command writes the image, and so does an answer saying shot."""
        calls, data = [], []

        def fake(cmd):
            calls.append(cmd[2:])
            if cmd[3:4] == ["run-code"]:
                data.append(rc_data(cmd[4]))
                if isinstance(answer, dict) and answer.get("shot"):
                    shot_file(cmd[2:]).write_bytes(sample_png(1280, 720))
                return done(0, out=json.dumps(answer) + "\n") if isinstance(answer, dict) else answer
            if cmd[3:4] == ["eval"]:  # the tool's own locator: its box, in that document
                box = "100,40,50,20,1280,720" if "clientLeft" not in cmd[4] else "10,5,600,400,1280,720"
                return done(0, out=json.dumps(json.dumps({"box": box, "href": "http://h/x"})) + "\n")
            if cmd[2] == "screenshot":
                shot_file(cmd).write_bytes(sample_png(1280, 720))
            return done(0)

        shot = evidence.Shot(png=self.png, label=LABEL)
        with (
            FakeBrowser(fake) as browser,
            mock.patch.object(evidence, "has_pillow", return_value=pillow),
            mock.patch.object(evidence, "annotate", return_value=pillow) as drawn,
        ):
            taken = evidence.capture(shot, [evidence.locator_target(t) for t in targets], 15, **kw)
        return taken, calls, data, browser.timeouts, drawn

    def test_its_time_limit_is_the_callers(self):
        answer = {"boxes": [[1, 2, 3, 4]], "vw": 1280, "vh": 720, "found": True, "shot": True}
        *_, timeouts, _ = self.lookup(answer, "#msg")
        self.assertEqual(timeouts, [15])
        *_, timeouts, _ = self.lookup(answer, pillow=False)  # the page alone: one screenshot command
        self.assertEqual(timeouts, [15])

    def test_a_closed_browser_is_no_browser_open_and_only_a_tool_failure_tries_the_highlight(self):
        closed = done(1, err="Error: The browser 'qa' is not open, please run open first")
        taken, calls, *_ = self.lookup(closed, "e12")
        self.assertEqual((taken.error, len(calls)), ("no browser open", 1))
        taken, calls, *_ = self.lookup(done(0, out="what\n"), "e12")  # no answer: not an older tool
        self.assertEqual(taken.error, "the element lookup failed: no answer from the page: what")
        self.assertEqual(len(calls), 1)
        taken, calls, *_ = self.lookup(done(1, err="unknown command: run-code"), "e12")  # an older browser tool
        self.assertEqual([c[0] for c in calls], ["--raw", "eval", "highlight", "screenshot", "highlight"])
        taken, *_ = self.lookup(done(1), "#msg")
        self.assertEqual(taken.error, "the element lookup failed: the browser tool printed nothing")

    def test_with_mark_and_no_pillow_the_browser_draws_the_box_in_the_one_call(self):
        """run-cases' own-call image without Pillow: one run-code, as many calls as before (it was the box's read and
        a screenshot), not a lookup, a highlight, a screenshot and a hide."""
        answer = {"boxes": [[1, 2, 3, 4]], "vw": 1280, "vh": 720, "found": True, "shot": True, "marked": True}
        taken, calls, (data,), _, _ = self.lookup(answer, "#msg", pillow=False, mark=True)
        self.assertEqual(len(calls), 1)
        self.assertEqual((data["png"], data["mark"]), (str(run_folder.staged(self.png)), evidence.HIGHLIGHT_STYLE))
        self.assertEqual(taken.method, "highlight")

    def test_a_locator_the_lookup_cannot_build_is_boxed_through_the_tools_own_locator(self):
        """Found in review: a check's locator outside parse_locator_chain's grammar (an option, a regex name) came out
        unboxed with no word why; before the pipeline the box came from playwright-cli's own read of it."""
        loc = "getByRole('checkbox', { checked: true })"
        taken, calls, data, timeouts, drawn = self.lookup({}, loc, plain=["missing"])
        self.assertEqual(data, [])  # no lookup of its own: the tool reads the locator
        shot = ["screenshot", f"--filename={run_folder.staged(self.png)}"]
        self.assertEqual([c[:2] for c in calls], [["--raw", "eval"], shot])
        self.assertEqual(calls[0][3], loc)
        self.assertEqual((taken.error, taken.boxes, taken.href), ("", 1, "http://h/x"))
        self.assertEqual(drawn.call_args.args[1], [(100, 40, 50, 20)])
        self.assertEqual(timeouts, [15, 15])
        framed = "locator('#app').contentFrame().getByRole('row', { name: /Total/ })"
        taken, calls, *_ = self.lookup({}, framed, plain=["missing"])
        self.assertEqual([c[3] for c in calls[:2]], [framed, "locator('#app')"])  # the frame's own place added
        self.assertEqual(taken.boxes, 1)

    def test_a_locator_or_a_ref_is_a_lookup_target(self):
        self.assertEqual(evidence.locator_target("e12"), {"kind": "ref", "value": "e12", "raw": "e12"})
        self.assertEqual(evidence.locator_target("f1e3")["kind"], "ref")
        self.assertEqual(evidence.locator_target("#msg")["value"], [["css", "#msg"]])
        self.assertIsNone(evidence.locator_target("frameLocator('#f').getByRole('button')")["value"])  # its lookup
        # says it is invalid

    def test_an_image_gets_its_evidence_name_only_once_checked_and_annotated(self):
        """#68 C14: the page writes its screenshot under a dot-temp name beside the evidence name (run_folder.staged),
        which no reader of evidence/ lists; finish renames it once checked and annotated. A refused one goes, and the
        evidence name keeps what it had: a late write of a killed call never lands under it."""
        staged = run_folder.staged(self.png)
        self.assertEqual(staged.parent, self.png.parent)
        self.assertTrue(staged.name.startswith(".") and not staged.name.endswith(".png"), staged.name)
        seen = []

        def drawn(path, boxes, label):
            seen.append((Path(path), self.png.exists()))
            return True

        res = {"boxes": [[1, 2, 3, 4]], "vw": 1280, "vh": 720, "shot": True, "found": True}
        staged.write_bytes(sample_png(1280, 720))
        with mock.patch.object(evidence, "annotate", side_effect=drawn):
            taken = evidence.finish(evidence.Shot(png=self.png, label=LABEL), res)
        self.assertEqual((taken.error, seen), ("", [(staged, False)]))  # annotated before it had the name
        self.assertTrue(self.png.is_file())
        self.assertFalse(staged.exists())
        self.png.write_bytes(b"earlier")
        staged.write_bytes(sample_png(1280, 720))
        with mock.patch.object(evidence, "annotate", side_effect=core.BadInput("evidence: can't read it")):
            taken = evidence.finish(evidence.Shot(png=self.png, label=LABEL), res)
        self.assertEqual(taken.error, "can't read it")
        self.assertFalse(staged.exists())
        self.assertEqual(self.png.read_bytes(), b"earlier")

    def test_the_page_writes_its_screenshot_to_the_temp_name_within_a_shorter_time_than_the_call(self):
        """#68 C14: the lookup's data names the temp file, never the evidence name; page.screenshot has its own
        timeout, shorter than the shortest call that runs it (run-cases' own image), so it ends inside the call."""
        from qa_sdet import steps

        answer = {"boxes": [[1, 2, 3, 4]], "vw": 1280, "vh": 720, "found": True, "shot": True}
        taken, _, (data,), _, _ = self.lookup(answer, "#msg")
        self.assertEqual((taken.error, data["png"]), ("", str(run_folder.staged(self.png))))
        self.assertTrue(self.png.is_file())
        self.assertLess(evidence.SHOT_MS, steps.CLOSE_SECONDS * 1000)
        for script in (evidence.EVIDENCE_RC, steps.BATCH_JS):
            self.assertIn(f"timeout: {evidence.SHOT_MS}", script)

    def test_a_lookup_that_failed_saves_nothing_and_says_why(self):
        self.png.write_bytes(b"stale")
        taken, drawn = self.finish({"status": "occluded", "target": "#msg", "occluded": "header#top", "href": "h"})
        self.assertEqual(taken.error, "the element '#msg' is occluded by header#top: nothing saved")
        self.assertEqual((taken.found, taken.href), (False, "h"))
        drawn.assert_not_called()
        taken, _ = self.finish({"boxes": [], "error": "Target closed", "found": True})
        self.assertEqual((taken.error, taken.found), ("screenshot failed: Target closed", False))
        taken, _ = self.finish({"boxes": [], "vw": 1280, "vh": 720})  # the page said no shot
        self.assertEqual(taken.error, "screenshot failed: no image was written")

    def test_boxes_and_label_drawn_with_pillow(self):
        res = {"boxes": [[1, 2, 3, 4]], "vw": 1280, "vh": 720, "href": "http://h/x", "shot": True, "frames": ["f."]}
        res["found"] = True
        taken, drawn = self.finish(res)
        self.assertEqual((taken.error, taken.method, taken.boxes, taken.label_drawn), ("", "pillow", 1, True))
        self.assertEqual((taken.href, taken.found_in, taken.found), ("http://h/x", ("f.",), True))
        self.assertEqual(drawn.call_args.args[1:], ([(1, 2, 3, 4)], LABEL))

    def test_without_pillow_an_image_the_browser_marked_is_stamped_annotated(self):
        marked = {"boxes": [[1, 2, 3, 4]], "vw": 1280, "vh": 720, "shot": True, "marked": True}
        taken, _ = self.finish(marked, pillow=False)
        self.assertEqual((taken.method, taken.boxes, taken.label_drawn), ("highlight", 1, False))
        self.assertIs(evidence.png_annotated(self.png), True)
        taken, _ = self.finish({"boxes": [], "vw": 1280, "vh": 720, "shot": True}, pillow=False)
        self.assertEqual(taken.method, "screenshot")
        self.assertIs(evidence.png_annotated(self.png), False)

    @unittest.skipUnless(HAVE_PIL, "Pillow not installed")
    def test_fallback_plain_drops_a_box_the_checks_refuse(self):
        off = {"boxes": [[5000, 5000, 10, 10]], "vw": 1280, "vh": 720, "shot": True}
        with mock.patch.object(evidence, "annotate", return_value=True) as drawn:
            shot = evidence.Shot(png=self.png, label=LABEL)
            run_folder.staged(self.png).write_bytes(sample_png(1280, 720))
            self.assertIn("outside the 1280x720 image", evidence.finish(shot, off).error)
            self.assertFalse(self.png.exists())
            self.assertFalse(run_folder.staged(self.png).exists())
            shot.fallback_plain = True
            run_folder.staged(self.png).write_bytes(sample_png(1280, 720))
            taken = evidence.finish(shot, off)
        self.assertEqual((taken.error, taken.boxes), ("", 0))
        self.assertEqual(drawn.call_args.args[1:], ([], LABEL))

    def test_the_page_alone_is_one_screenshot_command(self):
        calls = []

        def fake(cmd):
            calls.append(cmd[2:])
            shot_file(cmd).write_bytes(sample_png(1280, 720))
            return done(0)

        with FakeBrowser(fake), mock.patch.object(evidence, "annotate", return_value=True) as drawn:
            taken = evidence.screenshot(evidence.Shot(png=self.png, label=LABEL), 15)
        self.assertEqual(calls, [["screenshot", f"--filename={run_folder.staged(self.png)}"]])
        self.assertEqual((taken.error, taken.method), ("", "pillow"))
        self.assertEqual(drawn.call_args.args[1:], ([], LABEL))

    def test_its_own_lookup_carries_a_framed_apps_frames_and_the_statuses_it_takes_unboxed(self):
        frame = "locator('#app').contentFrame()."
        frames = [[frame, [["css", "#app"], ["frame"]]]]
        calls, data = [], []
        answers = [{"boxes": [[1, 2, 3, 4]], "vw": 1280, "vh": 720, "href": "h", "frames": [frame], "found": True},
                   {"boxes": [], "vw": 1280, "vh": 720, "href": "h", "unboxed": "missing"}]  # fmt: skip

        def fake(cmd):
            calls.append(cmd[2:])
            if cmd[3:4] == ["run-code"]:
                data.append(rc_data(cmd[4]))
                return done(0, out=json.dumps(answers.pop(0)) + "\n")
            if cmd[2] == "screenshot":
                shot_file(cmd).write_bytes(sample_png(1280, 720))
            return done(0)

        shot, msg = lambda: evidence.Shot(png=self.png, label=LABEL), [evidence.locator_target("#msg")]
        with (
            FakeBrowser(fake),
            mock.patch.object(evidence, "has_pillow", return_value=False),
            mock.patch.object(evidence, "annotate", return_value=False),
        ):
            taken = evidence.capture(shot(), msg, 15, frames=frames)
            self.assertIn(["highlight", f"{frame}locator('#msg')", "--style", evidence.HIGHLIGHT_STYLE], calls)
            self.assertEqual((taken.method, taken.found_in, taken.found), ("highlight", (frame,), True))
            calls.clear()
            taken = evidence.capture(shot(), msg, 15, plain=["missing"])
        self.assertEqual((data[0]["frames"], data[1]["plain"]), (frames, ["missing"]))
        self.assertEqual([c[0] for c in calls], ["--raw", "screenshot"])  # unboxed: the page alone
        self.assertEqual(taken.method, "screenshot")


if __name__ == "__main__":
    unittest.main()
