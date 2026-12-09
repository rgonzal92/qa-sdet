"""Bug evidence images (qa_sdet.evidence): `qa-mem evidence`, and the red boxes and label `evidence.annotate` draws."""

import builtins
import importlib.util
import json
import os
import stat
import struct
import subprocess
import sys
import unittest
import zlib
from pathlib import Path
from unittest import mock

from support import Base, FakeBrowser, cli, done

from qa_sdet import core, evidence, locators, run_folder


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


def text_chunks(data: bytes) -> list[bytes]:
    """The data of each tEXt chunk of a whole PNG, in order."""
    pos, found = 8, []
    while pos + 8 <= len(data):
        length, kind = struct.unpack(">I4s", data[pos : pos + 8])
        if kind == b"tEXt":
            found.append(data[pos + 8 : pos + 8 + length])
        pos += 12 + length
    return found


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
    """`evidence.annotate` draws in place (on the evidence/*.png `run_folder.evidence_png` lets through) and does
    nothing when Pillow is missing."""

    def png(self, w=200, h=120, data=None):
        p = self.rundir("r") / "evidence" / "BUG-1.png"
        p.write_bytes(data or white_png(w, h))
        return p

    def page(self, p, h):
        """The page part of an annotated image (the label's strip is added above it): its last h rows, as RGB."""
        from PIL import Image

        img = Image.open(p).convert("RGB")
        return img.crop((0, img.height - h, img.width, img.height))

    LIGHT, DARK = (0xEE, 0xEE, 0xEE), (0x22, 0x44, 0x88)  # sample_png's top half and its bottom half

    @unittest.skipUnless(HAVE_PIL, "Pillow not installed")
    def test_a_box_as_big_as_the_image_is_banded_just_inside_its_edge(self):
        """#73 A1: the band went only outside the box, so a box filling the image (a full-screen modal) had no red on
        it at all, yet was stamped annotated. A band that would leave the image is drawn just inside the edge."""
        p = self.png(data=sample_png(200, 120))
        self.assertTrue(evidence.annotate(p, [(0, 0, 200, 120)], LABEL))
        self.assertIs(evidence.png_annotated(p), True)
        page = self.page(p, 120)
        for xy in ((2, 90), (197, 90), (100, 2), (100, 117)):  # each side, inside the image's edge
            self.assertEqual(page.getpixel(xy), evidence.RED, xy)
        self.assertEqual(page.getpixel((100, 90)), self.DARK)  # the element itself stays clear

    @unittest.skipUnless(HAVE_PIL, "Pillow not installed")
    def test_a_box_on_one_edge_is_banded_inside_that_edge_and_outside_the_others(self):
        """#73 A1: a box touching one edge of the image lost that side's band."""
        p = self.png(data=sample_png(200, 120))
        evidence.annotate(p, [(0, 70, 50, 30)], LABEL)
        page = self.page(p, 120)
        self.assertEqual(page.getpixel((2, 85)), evidence.RED)  # left: on the image's edge, inside the box
        self.assertEqual(page.getpixel((52, 85)), evidence.RED)  # right: outside the box
        self.assertEqual(page.getpixel((25, 67)), evidence.RED)  # above it: outside
        self.assertEqual(page.getpixel((25, 85)), self.DARK)  # the element itself stays clear
        self.assertEqual(page.getpixel((5, 85)), self.DARK)

    @unittest.skipUnless(HAVE_PIL, "Pillow not installed")
    def test_the_band_has_a_white_edge_on_both_sides(self):
        """#73 change 2: a red band on a red or dark page is lost; a 1 px white edge on each side keeps it seen."""
        p = self.png(data=sample_png(200, 120))
        evidence.annotate(p, [(60, 70, 50, 30)], LABEL)
        page = self.page(p, 120)
        W, R, D = evidence.WHITE, evidence.RED, self.DARK
        self.assertEqual([page.getpixel((x, 85)) for x in range(54, 61)], [D, W, R, R, R, W, D])
        self.assertEqual([page.getpixel((x, 85)) for x in range(109, 116)], [D, W, R, R, R, W, D])

    @unittest.skipUnless(HAVE_PIL, "Pillow not installed")
    def test_a_band_is_never_drawn_inside_another_box(self):
        """#73 A8: two boxes side by side (two cells, a label and its field): the band outside one covered the
        other's edge. Every band is drawn, then the inside of every box is painted back."""
        p = self.png(data=sample_png(200, 120))
        before = self.page(p, 120)
        self.assertTrue(evidence.annotate(p, [(10, 10, 50, 20), (60, 10, 50, 20)], LABEL))
        page = self.page(p, 120)
        for box in ((10, 10, 60, 30), (60, 10, 110, 30)):
            self.assertEqual(page.crop(box).tobytes(), before.crop(box).tobytes(), box)
        self.assertEqual(page.getpixel((7, 20)), evidence.RED)  # the bands outside the pair stay
        self.assertEqual(page.getpixel((112, 20)), evidence.RED)

    @unittest.skipUnless(HAVE_PIL, "Pillow not installed")
    def test_a_box_inside_another_keeps_its_band(self):
        """A dialog and a field in it, both boxed: the field's band is inside the dialog's box, and stays."""
        p = self.png(data=sample_png(200, 120))
        evidence.annotate(p, [(20, 20, 160, 90), (60, 70, 40, 20)], LABEL)
        page = self.page(p, 120)
        self.assertEqual(page.getpixel((57, 80)), evidence.RED)  # the field's band
        self.assertEqual(page.getpixel((17, 80)), evidence.RED)  # the dialog's
        self.assertEqual(page.getpixel((30, 80)), self.DARK)  # inside the dialog, outside the field: clear
        self.assertEqual(page.getpixel((80, 80)), self.DARK)  # the field itself

    @unittest.skipUnless(HAVE_PIL, "Pillow not installed")
    def test_a_bitmap_font_writes_a_character_it_cannot_draw_as_its_code(self):
        """#73 A2: Pillow without FreeType draws with a bitmap font, which raised UnicodeEncodeError (a traceback) on
        an arrow or a dash in the label."""
        from PIL import ImageFont

        with mock.patch.object(evidence, "label_font", return_value=ImageFont.load_default_imagefont()):
            _, _, drawn = self.annotated(400, 120, [(10, 10, 20, 20)], "Saved 131 → limit is 130 — wrong")
        text = " ".join(t for _, t, _ in drawn)
        self.assertIn("131 \\u2192 limit", text)
        self.assertIn("\\u2014 wrong", text)

    def test_a_system_font_is_tried_before_the_bundled_one_on_each_os(self):
        """#73 change 5: DejaVu Sans or Noto Sans on Linux, Segoe UI or Arial on Windows, Arial Unicode on macOS draw
        more of a label's characters than Pillow's bundled font; that one is the last resort."""
        font = mock.Mock(truetype=mock.Mock(return_value="system"), load_default=mock.Mock(return_value="bundled"))
        windir = r"C:\Windows"
        found = {
            "linux": ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/noto/NotoSans-Regular.ttf"),
            "win32": (os.path.join(windir, "Fonts", "segoeui.ttf"), os.path.join(windir, "Fonts", "arial.ttf")),
            "darwin": ("/Library/Fonts/Arial Unicode.ttf",),
        }
        for platform, paths in found.items():
            for path in paths:
                with (
                    self.subTest(platform=platform, path=path),
                    mock.patch.object(sys, "platform", platform),
                    mock.patch.dict(os.environ, {"WINDIR": windir}),
                    mock.patch.object(os.path, "isfile", lambda f, path=path: f == path),
                ):
                    font.truetype.reset_mock()
                    self.assertEqual(evidence.label_font(font, 18), "system")
                    font.truetype.assert_called_once_with(path, 18)
        with mock.patch.object(os.path, "isfile", return_value=False):  # none installed
            self.assertEqual(evidence.label_font(font, 18), "bundled")
        font.truetype.side_effect = OSError("cannot open resource")  # one FreeType can't open (or no FreeType)
        with mock.patch.object(os.path, "isfile", return_value=True):
            self.assertEqual(evidence.label_font(font, 18), "bundled")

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
        self.assertEqual(img.getpixel((56, sh + 75)), evidence.RED)  # outline just outside the first box's left edge
        self.assertEqual(img.getpixel((58, sh + 75)), evidence.RED)  # 3px wide
        self.assertEqual(img.getpixel((59, sh + 75)), evidence.WHITE)  # its white edge, on both sides
        self.assertEqual(img.getpixel((55, sh + 75)), evidence.WHITE)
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
    # no system font: Pillow's bundled one
    @mock.patch.dict(evidence.SYSTEM_FONTS, dict.fromkeys(evidence.SYSTEM_FONTS, ()))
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
        self.assertEqual(img.getpixel((85, sh + 32)), evidence.RED)  # the band under it
        self.assertEqual(img.getpixel((85, sh + 2)), evidence.RED)  # the one above it would be off the page: inside
        self.assertEqual(img.getpixel((85, sh + 5)), evidence.WHITE)  # under that band, the element stays clear
        page = [img.getpixel((x, y)) for x in range(200) for y in range(sh, sh + 120)]
        self.assertEqual(page.count(evidence.RED), 58 * 33 - 52 * 27)  # the outline (3px, inside at the top) only

    @unittest.skipUnless(HAVE_PIL, "Pillow not installed")
    def test_a_box_at_the_image_edge_is_clipped_and_the_label_stays_off_the_page(self):
        from PIL import Image

        p = self.png()
        evidence.annotate(p, [(150, 0, 100, 20)], "x" * 200)  # top edge, sticks out on the right
        img = Image.open(p).convert("RGB")
        sh = img.height - 120
        self.assertEqual(img.getpixel((147, sh + 10)), evidence.RED)  # outline just outside the box
        self.assertEqual(img.getpixel((197, sh + 10)), evidence.RED)  # the box runs off the image: inside its edge
        self.assertEqual(img.getpixel((193, sh + 10)), evidence.WHITE)  # and the element inside that band is kept
        self.assertEqual(img.getpixel((170, sh + 22)), evidence.RED)  # the band under it is drawn
        below = [img.getpixel((x, y)) for x in range(0, 200) for y in range(sh + 25, sh + 45)]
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
            self.assertEqual(img.getpixel((8 * s - 1, sh + 149 * s)), evidence.WHITE, s)  # the outline's white edge
            self.assertEqual(img.getpixel((8 * s - 2, sh + 149 * s)), evidence.RED, s)  # the outline hugs it outside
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
                run_folder.evidence_png(target)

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
                run_folder.evidence_png(target)
            self.assertIn("of this project", str(e.exception))
        self.assertEqual((other / "a.png").read_bytes(), before)
        self.assertEqual(run_folder.evidence_png(other / "a.png"), (other / "a.png").resolve())  # its own project: fine
        (p.parent / "same.png").symlink_to(p)  # a link within the same project stays allowed, acted on by its own name
        self.assertEqual(run_folder.evidence_png(p.parent / "same.png"), p.parent.resolve() / "same.png")  # (#171)

    def test_a_ticket_run_in_tickets_is_this_projects(self):  # qa-out/tickets/<run-folder>/evidence: one folder deeper
        p = self.rundir("tickets/PROJ-1-speed") / "evidence" / "TC-1.png"
        p.write_bytes(white_png(20, 20))
        self.assertEqual(run_folder.evidence_png(p), p.resolve())
        self.assertEqual(
            run_folder.evidence_png(p.parent / "TC-2.png", must_exist=False), (p.parent / "TC-2.png").resolve()
        )
        other = self.t / "other" / "qa-out" / "tickets" / "r" / "evidence"
        other.mkdir(parents=True)
        (other / "a.png").write_bytes(p.read_bytes())
        (p.parent / "a.png").symlink_to(other / "a.png")  # another project's, through a link
        with self.assertRaisesRegex(core.BadInput, "of this project"):
            run_folder.evidence_png(p.parent / "a.png")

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
                run_folder.evidence_png(target)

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


NO_RUN_CODE = done(1, err="error: unknown command 'run-code'")  # an older browser tool: no image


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

    def test_a_label_in_any_script_is_accepted_and_a_generic_one_refused_in_any_case(self):
        """#73 A10: only [a-z0-9] was read, so a label wholly in another script (the app's own Japanese, Cyrillic or
        Arabic message) was empty and refused as a generic placeholder."""
        for label in ("保存されました", "Ошибка сохранения", "خطأ في الحفظ", "सहेजा नहीं गया"):
            with self.subTest(label=label):
                self.assertEqual(evidence.validate_label(label), label)
        for bad in ("TEST!", "Evidence.", "-----", "・・・・・"):
            with self.subTest(bad=bad), self.assertRaises(core.BadInput):
                evidence.validate_label(bad)

    def test_a_label_over_200_characters_is_refused(self):
        """#73 change 5: the strip above the page grows with the label; one past 200 characters is a paragraph."""
        self.assertEqual(evidence.validate_label("x" * 200), "x" * 200)
        with self.assertRaisesRegex(core.BadInput, "200 characters"):
            evidence.validate_label("x" * 201)

    @unittest.skipUnless(HAVE_PIL, "Pillow not installed")
    def test_a_one_colour_page_is_kept_with_no_box_and_said_blank(self):
        """#73 A7, decision 8: a "page goes blank" bug could not get its --no-box image with Pillow (refused as an
        unpainted render). With no box it is kept and said blank; with a box it is still refused."""
        self.png.write_bytes(white_png(1280, 720))
        self.assertIs(evidence.verify_capture(self.png, [], 1280, 720), True)
        with self.assertRaisesRegex(core.BadInput, "single solid color"):
            evidence.verify_capture(self.png, [(10, 10, 20, 20)], 1280, 720)
        self.png.write_bytes(sample_png(1280, 720))
        self.assertIs(evidence.verify_capture(self.png, [], 1280, 720), False)
        self.png.unlink()
        code, out, _, _, err = self.run_evidence(
            "--no-box", "--label", "Zones page went blank", outputs=[rc_res(boxes=[], shot=True)],
            png_bytes=white_png(1280, 720),
        )  # fmt: skip
        self.assertEqual((code, out["blank"], self.png.is_file()), (0, True, True), err)
        code, out, _, _, err = self.run_evidence("--no-box", "--label", "Zones page shown", outputs=[rc_res(boxes=[], shot=True)])  # fmt: skip
        self.assertEqual((code, "blank" in out), (0, False), err)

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

    def test_standalone_evidence_auto_frames_from_live_brief_and_records_framed_locator(self):
        """Standalone `qa-mem evidence --locator` passes the live brief's FRAME: prefixes to EVIDENCE_RC so unprefixed
        locators inside an iframe resolve automatically and save with their frame prefix in auto-locators."""
        import time

        self.config(qaBaseUrl="https://qa.example.com/app")
        run = self.rundir("2026-12-07-PROJ-1")
        frame = "locator('#tasks').contentFrame()."
        run_folder.brief(run, "tasks").write_text(
            f"# Explorer brief\nroute: /tasks\nslug: tasks\nmode: ticket\n\n"
            f"FRAME: this page loads in a frame: put `{frame}` in front of a locator that lacks it\n"
        )
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.proj)
        (self.home / ".active").write_text(
            json.dumps({"expires": time.time() + 3600, "run_dir": str(run), "slug": "tasks"})
        )
        res = rc_res(boxes=[[10, 20, 30, 40]], shot=True, href="https://qa.example.com/app/tasks", frames=[frame])
        code, _, calls, _, err = self.run_evidence(
            "--locator",
            "getByRole('button', { name: 'Save' })",
            "--label",
            LABEL,
            png=run / "evidence/TC-1.png",
            outputs=[res],
        )
        self.assertEqual(code, 0, err)
        data = json.loads(calls[-1][-1].split("const D = ", 1)[1].split(";\n", 1)[0])
        self.assertEqual(data["frames"], [[frame, [["css", "#tasks"], ["frame"]]]])
        lines = run_folder.browser_file(run, "tasks", "auto-locators").read_text().splitlines()
        self.assertEqual(
            [json.loads(x)["locator"] for x in lines],
            [f"{frame}getByRole('button', {{ name: 'Save' }})"],
        )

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

    def test_a_failed_evidence_leaves_no_earlier_image_under_its_name(self):
        """#68 C4: exit 1 saves nothing, and an image an earlier call saved under the name goes too (the explorer
        would cite it): evidence.finish's one failure rule (#77)."""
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

    def test_without_pillow_the_browser_outlines_every_target_in_the_one_call(self):
        """#70, decision 3: without Pillow the page script draws each box itself for its screenshot (mark), as
        run-cases' own images do: one call, every target (no "multiple targets require Pillow"), checked as with it."""
        marked = rc_res(boxes=[[10, 20, 100, 30], [300, 20, 80, 30]], shot=True, marked=True)
        code, out, calls, _, err = self.run_evidence(
            "--selector", "#speed", "--ref", "f1e4", "--label", LABEL, outputs=[marked], annotate=False
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(
            out, {"path": str(self.png), "annotated": True, "method": "highlight", "boxes": 2, "label_drawn": False,
                  "note": "Pillow not installed: label not drawn"},
        )  # fmt: skip
        self.assertEqual([c[2:4] for c in calls], [["--raw", "run-code"]])
        data = rc_data(calls[0][-1])
        self.assertEqual((data["png"], data["mark"]), (str(run_folder.staged(self.png)), evidence.HIGHLIGHT_STYLE))
        self.assertIs(evidence.png_annotated(self.png), True)

    def test_without_pillow_a_raw_copy_asked_for_is_kept_or_said_why(self):
        """#70 C8: without Pillow, --keep-raw and a BUG-* image kept no raw copy and said nothing: the browser's box is
        in the screenshot itself, so there is no unmodified image to keep."""
        png = self.png.with_name("BUG-1.png")
        marked = rc_res(boxes=[[1, 2, 3, 4]], shot=True, marked=True)
        code, out, _, _, err = self.run_evidence("--ref", "e12", "--label", LABEL, png=png, outputs=[marked],
                                                 annotate=False)  # fmt: skip
        self.assertEqual(code, 0, err)
        self.assertNotIn("raw_path", out)
        self.assertIn("no unmodified copy", out["note"])
        code, out, _, _, err = self.run_evidence("--no-box", "--keep-raw", "--label", LABEL, png=png, annotate=False)
        self.assertEqual(code, 0, err)  # the page alone, unmarked: kept as it is
        self.assertEqual(out["raw_path"], str(run_folder.raw(png.parent.parent) / "BUG-1.png"))

    def test_without_pillow_a_single_target_is_one_call_too(self):
        """Pillow is checked before the screenshot: without it the browser's outline is in that one screenshot (it was
        a lookup, a highlight, a screenshot and a hide), with a whole real PNG."""
        for how in (("--selector", "#msg"), ("--ref", "f1e3")):
            calls = []

            def fake(cmd, calls=calls, **kw):
                calls.append(cmd)
                shot_file(cmd).write_bytes(sample_png(1280, 720))
                return rc_res(boxes=[[1, 2, 3, 4]], shot=True, marked=True)

            with FakeBrowser(fake), mock.patch.object(builtins, "__import__", no_pillow):
                code, out, _ = cli("evidence", str(self.png), *how, "--label", LONG)
            self.assertEqual((code, json.loads(out)["method"]), (0, "highlight"), how)
            self.assertEqual([c[2:4] for c in calls], [["--raw", "run-code"]])
            self.assertEqual(self.png.read_bytes()[:16], sample_png(1280, 720)[:16])  # the browser's, as taken

    def test_a_browser_error_on_stdout_with_exit_0_is_a_failure(self):  # session.pw reads it so; evidence did not
        err_out = done(0, out="### Error\nTarget page, context or browser has been closed")
        for name, how in (("the lookup", ("--selector", "#msg")), ("the page alone", ("--no-box",))):
            with self.subTest(name):
                self.png.unlink(missing_ok=True)
                code, out, _, _, err = self.run_evidence(*how, "--label", LABEL, outputs=[err_out], annotate=False)
                self.assertEqual((code, out), (1, None), err)
                self.assertTrue(err.startswith("evidence: "), err)

    def test_a_screenshot_that_wrote_no_image_is_a_failure(self):
        code, out, _, _, err = self.run_evidence(
            "--selector", "#msg", "--label", LABEL, outputs=[rc_res(boxes=[[1, 2, 3, 4]], shot=True)], writes=False
        )
        self.assertEqual((code, out), (1, None))
        self.assertIn("no image was written", err)

    def test_the_evidence_folder_is_made_before_the_screenshot(self):
        self.png.parent.rmdir()
        made = []

        def fake(cmd, **kw):
            made.append(self.png.parent.is_dir())
            shot_file(cmd).write_bytes(sample_png(1280, 720))
            return rc_res(boxes=[[1, 2, 3, 4]], shot=True, marked=True)

        with FakeBrowser(fake), mock.patch.object(builtins, "__import__", no_pillow):
            code, out, err = cli("evidence", str(self.png), "--selector", "#msg", "--label", LABEL)
        self.assertEqual((code, made), (0, [True]), err)
        self.assertTrue(self.png.is_file())

    def test_an_image_annotate_cannot_read_is_removed_and_is_exit_1(self):
        self.png.write_bytes(b"")  # what the screenshot left
        outputs = [rc_res(boxes=[[10, 20, 30, 40]], shot=True)]
        code, out, _, _, err = self.run_evidence(
            "--selector", "#msg", "--label", LABEL, outputs=outputs, unreadable=True
        )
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
        # a browser tool without `run-code`: no image, never one no check read (#70 C1)
        code, out, calls, _, err = self.run_evidence("--ref", "e5", "--label", LABEL, outputs=[NO_RUN_CODE])
        self.assertEqual((code, out, len(calls)), (1, None, 1))
        self.assertIn("the element lookup failed: error: unknown command 'run-code'", err)
        self.assertIn("background: transparent", evidence.HIGHLIGHT_STYLE)  # the browser's outline hides nothing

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

    def test_a_cut_short_annotated_png_is_not_annotated(self):
        """#73 A9: the marker comes before the image data in a PNG Pillow writes, so a file cut short after it still
        read as annotated. Only a PNG read through to its end (IEND) is."""
        from support import png

        whole = png(annotated=True)
        self.png.write_bytes(whole)
        self.assertIs(evidence.png_annotated(self.png), True)
        self.png.write_bytes(whole[:-12])  # IEND cut off: the marker is there, the end is not
        self.assertIsNone(evidence.png_annotated(self.png))
        if evidence.has_pillow():
            self.png.write_bytes(sample_png(200, 120))
            self.assertTrue(evidence.annotate(self.png, [(10, 10, 20, 20)], LABEL))
            data = self.png.read_bytes()
            self.png.write_bytes(data[: len(data) // 2])
            self.assertIsNone(evidence.png_annotated(self.png))

    def test_png_annotation_marker_roundtrip_and_no_pillow_marked_stamp(self):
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

        # Without Pillow: the image the browser marked is stamped; --no-box stays unstamped
        def fake_pw(cmd, outs, **kw):
            if shot_file(cmd):
                shot_file(cmd).write_bytes(plain_bytes)
            return outs.pop(0) if outs else done(0)

        outs = [rc_res(boxes=[[0, 0, 1, 1]], shot=True, marked=True, vw=1, vh=1)]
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

    def test_the_raw_stamp_writes_the_one_marker(self):
        """#78: the Annotated marker is one keyword and text (ANNOTATED_TEXT); the raw stamp writes it as its tEXt
        chunk, and png_annotated reads it."""
        key, text = evidence.ANNOTATED_TEXT
        marker = f"{key}\0{text}".encode("latin-1")
        self.png.write_bytes(sample_png(20, 10))
        self.assertTrue(evidence.stamp_png_annotated(self.png))
        self.assertEqual(text_chunks(self.png.read_bytes()), [marker])
        self.assertIs(evidence.png_annotated(self.png), True)

    @unittest.skipUnless(HAVE_PIL, "Pillow not installed")
    def test_pillows_chunk_and_the_raw_stamp_write_the_same_marker(self):
        """#78: the marker Pillow writes (annotated_chunk: annotate's and the console card's) is the raw stamp's, byte
        for byte, and png_annotated reads both as True."""
        from PIL import Image

        stamped = self.png.with_name("stamped.png")
        stamped.write_bytes(sample_png(20, 10))
        self.assertTrue(evidence.stamp_png_annotated(stamped))
        Image.new("RGB", (20, 10), (10, 20, 30)).save(self.png, format="PNG", pnginfo=evidence.annotated_chunk())
        key, text = evidence.ANNOTATED_TEXT
        marker = f"{key}\0{text}".encode("latin-1")
        self.assertEqual(text_chunks(self.png.read_bytes()), [marker])
        self.assertEqual(text_chunks(stamped.read_bytes()), [marker])
        self.assertEqual((evidence.png_annotated(self.png), evidence.png_annotated(stamped)), (True, True))

    def test_125_png_validation_rejects_malformed_chunks_and_crcs(self):
        """#125(2): png_annotated and stamp_png_annotated require IHDR, IDAT, valid CRCs, and complete IEND."""
        import struct
        import zlib

        def chunk(kind: bytes, data: bytes, bad_crc: bool = False) -> bytes:
            crc = zlib.crc32(kind + data) & 0xFFFFFFFF
            if bad_crc:
                crc ^= 1
            return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)

        ihdr = chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
        idat = chunk(b"IDAT", zlib.compress(b"\x00\x00\x00\x00"))
        mark = chunk(b"tEXt", evidence.PNG_MARKER)
        iend = chunk(b"IEND", b"")
        cases = (
            ("no_ihdr_idat", evidence.PNG_SIG + mark + iend),
            (
                "bad_marker_crc",
                evidence.PNG_SIG + ihdr + idat + chunk(b"tEXt", evidence.PNG_MARKER, bad_crc=True) + iend,
            ),
            ("truncated_iend", evidence.PNG_SIG + ihdr + idat + mark + iend[:-2]),
            ("cut_after_marker", evidence.PNG_SIG + ihdr + idat + mark),
            ("iend_before_ihdr", evidence.PNG_SIG + iend + ihdr + idat),
        )
        for name, data in cases:
            with self.subTest(name=name):
                p = self.png.with_name(f"{name}.png")
                p.write_bytes(data)
                self.assertIsNone(evidence.png_annotated(p))
                self.assertFalse(evidence.stamp_png_annotated(p))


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
        with mock.patch.object(evidence, "annotate", return_value=pillow) as drawn:
            return evidence.finish(evidence.Shot(png=self.png, label=LABEL, pillow=pillow, **shot), res), drawn

    def test_only_a_lookup_that_finished_found_its_targets(self):
        """Found in review: a lookup that threw ({error}) counted as found, and its locators were saved. One that
        finished found its targets even when the image is refused after (#77: a locator that worked is still learned)."""
        res = {"boxes": [[1, 2, 3, 4]], "vw": 1280, "vh": 720, "shot": True}
        self.assertIs(self.finish(res | {"found": True})[0].targets_found, True)
        self.assertIs(self.finish(res)[0].targets_found, False)  # no word that it finished
        threw = {"boxes": [], "error": "Execution context was destroyed", "found": True}
        self.assertIs(self.finish(threw)[0].targets_found, False)
        self.assertIs(self.finish({"status": "missing", "target": "#msg"})[0].targets_found, False)
        refused, _ = self.finish(res | {"found": True, "vw": 640, "vh": 360})  # the size check refuses the image
        self.assertEqual((bool(refused.error), refused.targets_found), (True, True))

    def test_hidden_missing_offscreen_and_occluded_save_nothing_and_say_why(self):
        for res, want in (
            ({"status": "missing", "target": ".err"}, "no element matches"),
            ({"status": "hidden", "target": ".err"}, "has no size on the page"),
            ({"status": "offscreen", "target": "#far"}, "not on screen"),
            ({"status": "occluded", "target": "#far", "occluded": 'header#sticky "Nav"'}, "occluded"),
        ):
            with self.subTest(want=want):
                taken, drawn = self.finish(res)
                self.assertIn(want, taken.error)
                drawn.assert_not_called()
                self.assertFalse(self.png.exists())

    @unittest.skipUnless(HAVE_PIL, "Pillow not installed")
    def test_blank_single_color_and_viewport_mismatch_are_rejected_and_unlinked(self):
        shot = evidence.Shot(png=self.png.with_name("BUG-1.png"), label=LABEL, pillow=True)
        res = {"boxes": [[10, 20, 30, 40]], "vw": 1280, "vh": 720, "shot": True, "found": True}
        for image, want in ((white_png(1280, 720), "single solid color"),  # blank capture
                            (sample_png(640, 360), "viewport size mismatch")):  # fmt: skip  # a 2x image, 1x viewport
            with self.subTest(want):
                shot.staged.write_bytes(image)
                taken = evidence.finish(shot, res)
                self.assertIn(want, taken.error)
                self.assertFalse(shot.png.exists() or shot.staged.exists())
                self.assertFalse((run_folder.raw(self.png.parent.parent) / "BUG-1.png").exists())  # nor its raw copy

    def test_a_call_that_gave_no_answer_says_why_and_leaves_nothing(self):
        """#77, decision 4 of #74: finish(shot, None) is a call that gave no answer (a lookup cut, a screenshot command
        that failed): its dot-temp file goes, the caller's words are the error."""
        shot = evidence.Shot(png=self.png, label=LABEL, pillow=True)
        shot.staged.write_bytes(sample_png(1280, 720))  # a late write of the cut call
        taken = evidence.finish(shot, None, "the element lookup failed: boom")
        self.assertEqual(
            (taken.error, taken.targets_found, taken.href), ("the element lookup failed: boom", False, None)
        )
        self.assertFalse(shot.staged.exists())
        self.assertEqual(evidence.finish(shot, None).error, "the call gave no answer")

    def test_125_rare_inputs_do_not_raise(self):
        """#125(3): failed finish ignores matching dirs; _answer rejects non-list/bad boxes; wrap_text handles newlines."""
        dir_match = self.png.with_name(self.png.name.upper())
        dir_match.mkdir()
        taken = evidence.finish(evidence.Shot(png=self.png, label=LABEL, pillow=True), None, "boom")
        self.assertEqual(taken.error, "boom")
        self.assertTrue(dir_match.is_dir())
        for bad in (
            {"boxes": 5},
            {"boxes": True},
            {"boxes": [["1", "2", "3", "4"]]},
            {"boxes": [[True, 0, 5, 5]]},
            {"boxes": [[0, 0, -1, 5]]},
        ):
            with self.subTest(bad=bad):
                ans = evidence._answer(bad)
                self.assertTrue(ans.malformed, bad)
        if evidence.has_pillow():
            from PIL import Image, ImageDraw, ImageFont

            draw = ImageDraw.Draw(Image.new("RGB", (200, 100)))
            font = evidence.label_font(ImageFont, 14)
            self.assertEqual(evidence.wrap_text(draw, "line one\nline two", font, 180), ["line one", "line two"])
        # #124(2): _tool_read prioritizes strict-mode violation even when echoed element text says 'is not open'
        strict_err = 'Error: strict mode violation: getByText("Store") resolved to 2 elements:\n 1) <p>The store is not open today</p>'
        with FakeBrowser([done(1, err=strict_err)]):
            out = evidence._tool_read('getByText("Store")', evidence.TOOL_BOX_JS, 5, {})
        self.assertEqual(out, {"status": "strict", "target": 'getByText("Store")', "count": 2})

    def test_a_failed_image_leaves_nothing_under_its_evidence_name(self):
        """#77, decision 5 of #74: one failure rule, finish's, for every caller: whatever failed (the lookup, the
        screenshot, the page's answer, the checks, or no answer at all), an earlier image under the name goes with its
        dot-temp file (a case's end image kept it; `qa-mem evidence` and a capture step removed it themselves)."""
        staged = evidence.Shot(png=self.png, label=LABEL, pillow=True).staged
        for res in (
            {"status": "occluded", "target": "#msg", "occluded": "header#top"},  # the lookup refused it
            {"boxes": [], "error": "Target closed", "found": True},  # the screenshot threw
            {"boxes": [], "vw": 1280, "vh": 720},  # the page wrote no image
            {"boxes": [[1, 2, 3]], "vw": 1280, "vh": 720, "shot": True},  # a malformed box
            {"boxes": [[1, 2, 3, 4]], "vw": 640, "vh": 360, "shot": True},  # the checks refused it
            None,  # the call gave no answer
        ):
            with self.subTest(res=res):
                self.png.write_bytes(b"earlier")
                staged.write_bytes(sample_png(1280, 720))
                with mock.patch.object(evidence, "annotate", return_value=True):
                    taken = evidence.finish(
                        evidence.Shot(png=self.png, label=LABEL, pillow=True), res, "the call failed"
                    )
                self.assertTrue(taken.error)
                self.assertFalse(self.png.exists() or staged.exists())

    def lookup(
        self, answer, *targets, pillow=True, box="100,40,50,20,1280,720", covered="", missing=(),
        frame_box="10,5,1280,720,1280,720", **kw,
    ):  # fmt: skip
        """capture's Taken, the browser calls, the lookups' data and their time limits, for EVIDENCE_RC answering
        `answer` (a dict, or a done(...)); a screenshot command writes the image, and so does an answer saying shot.
        The tool's own read of an element answers `box` (and what `covered` it), of an iframe `frame_box` (its content
        box's place and size in the page, the page's viewport); a target in `missing` matches nothing."""
        calls, data = [], []

        def fake(cmd):
            calls.append(cmd[2:])
            if cmd[3:4] == ["run-code"]:
                data.append(rc_data(cmd[4]))
                if isinstance(answer, dict) and answer.get("shot"):
                    shot_file(cmd[2:]).write_bytes(sample_png(1280, 720))
                return done(0, out=json.dumps(answer) + "\n") if isinstance(answer, dict) else answer
            if cmd[3:4] == ["eval"] and cmd[5:6] and cmd[5] in missing:
                return done(1, err=f'### Error\n"{cmd[5]}" does not match any elements.')
            if cmd[3:4] == ["eval"]:  # the tool's own locator: its box, in that document
                read = {"box": box, "covered": covered} if "clientLeft" not in cmd[4] else {"box": frame_box}
                return done(0, out=json.dumps(json.dumps(read | {"href": "http://h/x"})) + "\n")
            if cmd[2] == "screenshot":
                shot_file(cmd).write_bytes(sample_png(1280, 720))
            return done(0)

        shot = evidence.Shot(png=self.png, label=LABEL, pillow=pillow)  # whether Pillow draws: the Shot says (#78)
        with (
            FakeBrowser(fake) as browser,
            mock.patch.object(evidence, "has_pillow", side_effect=AssertionError("capture asked has_pillow")),
            mock.patch.object(evidence, "annotate", return_value=pillow) as drawn,
        ):
            taken = evidence.capture(shot, [evidence.locator_target(t) for t in targets], 15, **kw)
        return taken, calls, data, browser.timeouts, drawn

    def test_whether_pillow_draws_is_decided_once_and_carried_on_the_shot(self):
        """#78: new_shot asks has_pillow once for its image and the Shot carries the answer; capture reads it there
        (lookup: has_pillow raises), the browser outlining the box only on a Shot Pillow won't draw on."""
        for pillow in (True, False):
            with self.subTest(pillow=pillow), mock.patch.object(evidence, "has_pillow", return_value=pillow) as asked:
                shot = evidence.new_shot(self.png, LABEL, keep_raw=True, fallback_plain=True)
                self.assertEqual(
                    (shot.pillow, shot.keep_raw, shot.fallback_plain, asked.call_count), (pillow, True, True, 1)
                )
        answer = {"boxes": [[1, 2, 3, 4]], "vw": 1280, "vh": 720, "found": True, "shot": True}
        _, _, data, *_ = self.lookup(answer, "#msg", pillow=False, mark=True)
        self.assertEqual(data[0].get("mark"), evidence.HIGHLIGHT_STYLE)
        _, _, data, *_ = self.lookup(answer, "#msg", pillow=True, mark=True)
        self.assertNotIn("mark", data[0])
        _, calls, *_ = self.lookup(answer, pillow=False)  # no target, no Pillow: the page alone
        self.assertEqual([c[0] for c in calls], ["screenshot"])

    def test_has_pillow_is_called_in_one_place(self):
        """#78: whether Pillow draws is asked in new_shot alone; every other module reads the Shot's pillow."""
        import ast

        lib = Path(evidence.__file__).parent
        callers = []
        for path in sorted(lib.glob("*.py")):
            tree = ast.parse(path.read_text())
            for fn in ast.walk(tree):
                if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    for node in ast.walk(fn):
                        f = node.func if isinstance(node, ast.Call) else None
                        if getattr(f, "id", None) == "has_pillow" or getattr(f, "attr", None) == "has_pillow":
                            callers.append(f"{path.stem}.{fn.name}")
        self.assertEqual(callers, ["evidence.new_shot"])

    def test_its_time_limit_is_the_callers(self):
        answer = {"boxes": [[1, 2, 3, 4]], "vw": 1280, "vh": 720, "found": True, "shot": True}
        *_, timeouts, _ = self.lookup(answer, "#msg")
        self.assertEqual(timeouts, [15])
        *_, timeouts, _ = self.lookup(answer, pillow=False)  # the page alone: one screenshot command
        self.assertEqual(timeouts, [15])

    def test_a_closed_browser_is_no_browser_open_and_any_other_failure_says_why(self):
        closed = done(1, err="Error: The browser 'qa' is not open, please run open first")
        taken, calls, *_ = self.lookup(closed, "e12")
        self.assertEqual((taken.error, len(calls)), ("no browser open", 1))
        taken, calls, *_ = self.lookup(done(0, out="what\n"), "e12")
        self.assertEqual(taken.error, "the element lookup failed: no answer from the page: what")
        self.assertEqual(len(calls), 1)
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
        """#68 C14: the page writes its screenshot under a dot-temp name beside the evidence name (Shot.staged), which
        no reader of evidence/ lists; finish renames it once checked and annotated. A refused one goes: a late write of
        a killed call never lands under the evidence name."""
        staged = evidence.Shot(png=self.png, label=LABEL, pillow=True).staged
        self.assertEqual(staged.parent, self.png.parent)
        self.assertTrue(staged.name.startswith(".") and not staged.name.endswith(".png"), staged.name)
        seen = []

        def drawn(path, boxes, label):
            seen.append((Path(path), self.png.exists()))
            return True

        res = {"boxes": [[1, 2, 3, 4]], "vw": 1280, "vh": 720, "shot": True, "found": True}
        staged.write_bytes(sample_png(1280, 720))
        with mock.patch.object(evidence, "annotate", side_effect=drawn):
            taken = evidence.finish(evidence.Shot(png=self.png, label=LABEL, pillow=True), res)
        self.assertEqual((taken.error, seen), ("", [(staged, False)]))  # annotated before it had the name
        self.assertTrue(self.png.is_file())
        self.assertFalse(staged.exists())
        self.png.write_bytes(b"earlier")
        staged.write_bytes(sample_png(1280, 720))
        with mock.patch.object(evidence, "annotate", side_effect=core.BadInput("evidence: can't read it")):
            taken = evidence.finish(evidence.Shot(png=self.png, label=LABEL, pillow=True), res)
        self.assertEqual(taken.error, "can't read it")
        self.assertFalse(staged.exists() or self.png.exists())  # nor an earlier one (#77)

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
        self.assertEqual((taken.targets_found, taken.href), (False, "h"))
        drawn.assert_not_called()
        taken, _ = self.finish({"boxes": [], "error": "Target closed", "found": True})
        self.assertEqual((taken.error, taken.targets_found), ("screenshot failed: Target closed", False))
        taken, _ = self.finish({"boxes": [], "vw": 1280, "vh": 720})  # the page said no shot
        self.assertEqual(taken.error, "screenshot failed: no image was written")

    def test_boxes_and_label_drawn_with_pillow(self):
        res = {"boxes": [[1, 2, 3, 4]], "vw": 1280, "vh": 720, "href": "http://h/x", "shot": True, "frames": ["f."]}
        res["found"] = True
        taken, drawn = self.finish(res)
        self.assertEqual((taken.error, taken.method, taken.boxes, taken.label_drawn), ("", "pillow", 1, True))
        self.assertEqual((taken.href, taken.found_in, taken.targets_found), ("http://h/x", ("f.",), True))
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
            shot = evidence.Shot(png=self.png, label=LABEL, pillow=True)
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
            taken = evidence.screenshot(evidence.Shot(png=self.png, label=LABEL, pillow=True), 15)
        self.assertEqual(calls, [["screenshot", f"--filename={run_folder.staged(self.png)}"]])
        self.assertEqual((taken.error, taken.method), ("", "pillow"))
        self.assertEqual(drawn.call_args.args[1:], ([], LABEL))

    def test_its_own_lookup_carries_a_framed_apps_frames_and_the_statuses_it_takes_unboxed(self):
        frame = "locator('#app').contentFrame()."
        frames = [[frame, [["css", "#app"], ["frame"]]]]
        calls, data = [], []
        shot_ = {"vw": 1280, "vh": 720, "href": "h", "shot": True}
        answers = [{"boxes": [[1, 2, 3, 4]], "frames": [frame], "found": True, "marked": True, **shot_},
                   {"boxes": [], "unboxed": "missing", **shot_}]  # fmt: skip

        def fake(cmd):
            calls.append(cmd[2:])
            data.append(rc_data(cmd[4]))
            shot_file(cmd).write_bytes(sample_png(1280, 720))
            return done(0, out=json.dumps(answers.pop(0)) + "\n")

        shot, msg = lambda: evidence.Shot(png=self.png, label=LABEL, pillow=False), [evidence.locator_target("#msg")]
        with FakeBrowser(fake), mock.patch.object(evidence, "annotate", return_value=False):
            taken = evidence.capture(shot(), msg, 15, frames=frames, mark=True)
            self.assertEqual((taken.method, taken.found_in, taken.targets_found), ("highlight", (frame,), True))
            taken = evidence.capture(shot(), msg, 15, plain=["missing"], mark=True)
        self.assertEqual((data[0]["frames"], data[1]["plain"]), (frames, ["missing"]))
        self.assertEqual([c[:2] for c in calls], [["--raw", "run-code"]] * 2)  # the browser outlines it in its frame
        self.assertEqual(taken.method, "screenshot")  # unboxed: the page alone

    def test_a_lookup_that_failed_is_an_error_never_an_unchecked_image(self):
        """#70 C1: a run-code that ran and threw (a navigation mid-shot, a screenshot's timeout), or a browser tool
        without run-code, fell back to playwright-cli highlight and a screenshot no check read."""
        for answer in (done(1, err="Error: page.screenshot: Timeout 30000ms exceeded."),
                       done(1, err="error: unknown command 'run-code'")):  # fmt: skip
            with self.subTest(answer.stderr):
                taken, calls, *_ = self.lookup(answer, "e12")
                self.assertEqual(taken.error, f"the element lookup failed: {answer.stderr}")
                self.assertEqual([c[:2] for c in calls], [["--raw", "run-code"]])
                self.assertFalse(self.png.exists() or run_folder.staged(self.png).exists())

    def test_a_closed_tab_is_not_no_browser_open(self):
        """#70 C18: the browser's own 'is not open' is no browser open; a page or tab closed under the lookup says so."""
        taken, *_ = self.lookup(done(1, err="Error: Target page, context or browser has been closed"), "#msg")
        self.assertEqual(
            taken.error, "the page closed during the capture: Error: Target page, context or browser has been closed"
        )

    def test_a_frame_locators_box_is_moved_by_its_frames_place_in_the_page(self):
        """#70 C2: playwright-cli reads frameLocator('#app') as the frame, as .contentFrame() is; its box is in the
        frame's pixels, so the iframe's own place is read too."""
        loc = "frameLocator('#app').getByRole('row', { name: /Total/ })"
        taken, calls, _, _, drawn = self.lookup({}, loc)
        self.assertEqual([c[3] for c in calls[:2]], [loc, "locator('#app')"])
        self.assertEqual((taken.error, drawn.call_args.args[1]), ("", [(110, 45, 50, 20)]))

    def test_a_frame_locators_box_is_scaled_as_its_frame_is_shown(self):
        """#246: a zoomed page around the iframe, or an iframe scaled by a transform, shows the frame's pixels smaller:
        the box read in the frame was moved by the frame's place but kept the frame's own size, and missed the element.
        The frame's content box in the page against its own viewport gives the scale."""
        loc = "frameLocator('#app').getByRole('row', { name: /Total/ })"
        taken, _, _, _, drawn = self.lookup({}, loc, box="100,40,50,20,600,400", frame_box="10,5,300,200,1280,720")
        self.assertEqual((taken.error, drawn.call_args.args[1]), ("", [(60, 25, 25, 10)]))
        self.assertIn("offsetWidth", evidence.FRAME_BOX_JS)
        self.assertIn("offsetWidth", evidence.TARGET_HELPERS_JS.split("const _hitCheck", 1)[0])  # _visInfo's too

    def test_a_tool_read_locator_on_a_framed_app_is_looked_for_in_its_frames_first(self):
        """#247: a locator only the tool reads (a regex name) was looked for in the top page alone: the element in the
        brief's frame was not found, and the image taken with no box. It is looked for in each frame, then the top
        document, as the page script's own lookup looks (_near); found in both, it is refused as ambiguous."""
        frame = "locator('#module').contentFrame()."
        frames = [[frame, [["css", "#module"], ["frame"]]]]
        loc = "getByRole('button', { name: /Save/i })"
        taken, calls, data, _, drawn = self.lookup({}, loc, frames=frames, plain=["missing"], missing={loc})
        self.assertEqual(data, [])
        evals = [c[3] for c in calls if c[:2] == ["--raw", "eval"]]
        self.assertEqual(evals, [frame + loc, loc, frame + loc, "locator('#module')"])
        self.assertEqual((taken.error, drawn.call_args.args[1]), ("", [(110, 45, 50, 20)]))
        taken, calls, *_ = self.lookup({}, loc, frames=frames)
        self.assertIn(f'"{loc}" matches in `{frame}` and the page outside its frames', taken.error)
        self.assertNotIn("screenshot", [c[0] for c in calls])
        taken, calls, *_ = self.lookup({}, loc, frames=frames, missing={loc, frame + loc}, plain=["missing"])
        self.assertEqual((taken.error, taken.boxes), ("", 0))  # nowhere: the statuses it takes unboxed
        for named in ("frameLocator('#app').getByText(/T/)", "e12"):  # its own frame, a ref: read as written
            with self.subTest(named):
                taken, calls, *_ = self.lookup({}, loc, named, frames=frames, missing={loc})
                evals = [c[3] for c in calls if c[:2] == ["--raw", "eval"]]
                self.assertEqual(evals[4], named)  # after loc's two looks, its box and its frame's place
                self.assertNotIn(frame + named, evals)

    def test_a_frame_in_a_frame_or_a_frames_ref_beside_a_tool_read_locator_is_refused_clearly(self):
        """#70 C2: the tool's read gives a box in its own frame's pixels; a frame inside a frame, or a frame's snapshot
        ref (f1e4), would be boxed in the wrong place."""
        for loc in ("frameLocator('#a').frameLocator('#b').getByRole('row', { name: /T/ })",
                    "locator('#a').contentFrame().frameLocator('#b').getByText(/T/)"):  # fmt: skip
            with self.subTest(loc):
                taken, calls, *_ = self.lookup({}, loc)
                self.assertIn("a frame inside a frame", taken.error)
                self.assertEqual(calls, [])
        taken, calls, *_ = self.lookup({}, "getByRole('row', { name: /T/ })", "f1e4")
        self.assertIn("'f1e4'", taken.error)
        self.assertIn("its locator", taken.error)
        self.assertNotIn("screenshot", [c[0] for c in calls])

    def test_a_hidden_or_covered_element_read_through_the_tools_locator_is_not_boxed(self):
        """#70 C3: a display:none element was read as 0,0,1,1 (Math.max(1, ...)) and boxed at the corner, and the
        tool's read checked neither visibility nor cover."""
        self.assertNotIn("Math.max(1", evidence.TOOL_BOX_JS)
        self.assertIn("checkVisibility", evidence.TOOL_BOX_JS)
        loc = "getByRole('checkbox', { checked: true })"
        taken, *_ = self.lookup({}, loc, box="0,0,0,0,1280,720")
        self.assertIn("has no size on the page", taken.error)
        taken, *_ = self.lookup({}, loc, covered="div#overlay")
        self.assertIn("occluded by div#overlay", taken.error)
        taken, calls, *_ = self.lookup({}, loc, box="0,0,0,0,1280,720", plain=["hidden"])  # a status it may drop
        self.assertEqual((taken.error, taken.boxes, calls[-1][0]), ("", 0, "screenshot"))

    def test_a_tool_read_box_keeps_the_viewport_for_the_size_check(self):
        """#70 A12: _tool_boxed dropped vw and vh, so an image of another size than the page was kept."""
        taken, *_ = self.lookup({}, "getByRole('row', { name: /T/ })", box="10,10,50,20,640,360")
        self.assertIn("viewport size mismatch", taken.error)

    def test_a_raw_copy_that_cannot_be_written_is_an_error_and_saves_nothing(self):
        """#70 C5: an OSError keeping the raw copy escaped finish as a traceback."""
        bug = self.png.with_name("BUG-1.png")
        run_folder.data(self.png.parent.parent).mkdir(parents=True)
        run_folder.raw(self.png.parent.parent).write_text("not a folder")  # its mkdir raises
        run_folder.staged(bug).write_bytes(sample_png(1280, 720))
        res = {"boxes": [[1, 2, 3, 4]], "vw": 1280, "vh": 720, "shot": True, "found": True}
        with mock.patch.object(evidence, "annotate", return_value=True):
            taken = evidence.finish(evidence.Shot(png=bug, label=LABEL, pillow=True), res)
        self.assertIn("can't keep the unmodified copy", taken.error)
        self.assertFalse(bug.exists() or run_folder.staged(bug).exists())

    def test_without_pillow_a_marked_image_is_annotated_only_once_stamped(self):
        """#70 A5: a stamp that failed (False, or an OSError that escaped) left the image reported as highlighted."""
        marked = {"boxes": [[1, 2, 3, 4]], "vw": 1280, "vh": 720, "shot": True, "marked": True}
        for stamp in (mock.Mock(return_value=False), mock.Mock(side_effect=OSError("disk full"))):
            with self.subTest(stamp=stamp), mock.patch.object(evidence, "stamp_png_annotated", stamp):
                taken, _ = self.finish(marked, pillow=False)
                self.assertEqual((taken.error, taken.method), ("", "screenshot"))
                self.assertIs(evidence.png_annotated(self.png), False)

    def test_without_pillow_the_image_is_still_checked(self):
        """#70 A5, A6: without Pillow verify_capture checked nothing; the PNG's own chunks (standard library) give
        whether it is whole, its size against the viewport and whether each box is inside it."""
        marked = {"boxes": [[1, 2, 3, 4]], "vw": 1280, "vh": 720, "shot": True, "marked": True}
        for image, box, want in (
            (sample_png(1280, 720)[:-12], [1, 2, 3, 4], "can't read"),  # no IEND: cut short
            (sample_png(100, 80), [1, 2, 3, 4], "viewport size mismatch"),
            (sample_png(1280, 720), [5000, 5000, 10, 10], "outside the 1280x720 image"),
        ):
            with self.subTest(want), mock.patch.object(builtins, "__import__", no_pillow):
                run_folder.staged(self.png).write_bytes(image)
                taken = evidence.finish(
                    evidence.Shot(png=self.png, label=LABEL, pillow=False), marked | {"boxes": [box]}
                )
                self.assertIn(want, taken.error)
                self.assertFalse(self.png.exists())

    def test_a_malformed_box_is_an_error_not_dropped(self):
        """#70 C18: a box the page gave in another shape was dropped, and the image kept without it."""
        for box in ([1, 2, 3], "1,2,3,4", [1, 2, "w", 4]):
            with self.subTest(box=box):
                taken, drawn = self.finish({"boxes": [box], "vw": 1280, "vh": 720, "shot": True})
                self.assertIn("malformed box", taken.error)
                drawn.assert_not_called()

    def test_each_refusal_says_what_to_do(self):
        """#70 C18, decision 6: a selector is looked for in every frame (no .contentFrame() hint), several shown matches
        are counted, and a target another target's scroll moved off screen says so."""
        said = evidence.status_error
        missing = said({"status": "missing", "target": "#x", "by": "selector"})
        self.assertNotIn("contentFrame", missing)
        self.assertIn("on the page or in its frames", missing)
        self.assertIn(".contentFrame()", said({"status": "missing", "target": "getByText('x')"}))
        self.assertIn(
            "matches 3 shown elements", said({"status": "strict", "target": ".err", "count": 3, "by": "selector"})
        )
        self.assertIn("another target's scroll", said({"status": "offscreen", "target": "#b", "others": True}))
        self.assertIn("moved", said({"status": "moving", "target": "#b", "detail": "it moved"}))

    def test_the_page_script_waits_two_frames_at_most_a_moment(self):
        """#70 C16: two animation frames never come in a tab the browser does not paint: the wait ends anyway."""
        raf2 = evidence.TARGET_HELPERS_JS.split("const _raf2", 1)[1].split("const _frameChain", 1)[0]
        self.assertIn("setTimeout", raf2)

    def test_the_box_is_measured_again_after_the_screenshot(self):
        """#70 C7, decision 4: animations: 'disabled' runs a transition to its end for the screenshot, so a box read
        before it lands where the element was; read again after it, a box that moved more than 2 px, an element gone
        or another URL takes the image again once, then refuses it."""
        shoot = evidence.TARGET_HELPERS_JS.split("const _shoot", 1)[1]
        after = shoot.split("page.screenshot(", 1)[1]
        self.assertIn("_boxesNow(resolved", after)
        self.assertIn("page.url() !== href", after)
        self.assertIn("status: 'moving'", after)


class LocatorText(unittest.TestCase):
    """parse_locator reads a locator's strings and options as JavaScript does."""

    def test_js_string_escapes_decode_as_javascript_does(self):  # #70 C9
        p = locators.parse_locator
        self.assertEqual(p("getByText('\\x41')"), ["text", "A", False])
        self.assertEqual(p("getByText('a\\rb\\vc\\0')"), ["text", "a\rb\vc\0", False])
        self.assertEqual(p("getByText('\\u{1F600} \\u00e9')"), ["text", "\U0001f600 é", False])
        self.assertEqual(p("getByText('it\\'s \\q')"), ["text", "it's q", False])

    def test_options_without_a_comma_between_them_are_refused(self):  # #70 C10: Playwright refuses them too
        self.assertIsNone(locators.parse_locator("getByRole('button', { name: 'a' exact: true })"))
        self.assertEqual(
            locators.parse_locator("getByRole('button', { name: 'a', exact: true, })"), ["role", "button", "a", True]
        )


if __name__ == "__main__":
    unittest.main()
