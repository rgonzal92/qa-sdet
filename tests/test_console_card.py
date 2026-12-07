"""The console card (qa_sdet.console_card): `qa-mem console-card`, a bug's console errors drawn as an evidence image."""

import builtins
import importlib.util
import json
import unittest
from unittest import mock

from support import Base, FakeBrowser, cli, done

from qa_sdet import console_card, evidence

HAVE_PIL = importlib.util.find_spec("PIL") is not None
SECRET = "abc123secret"  # planted: the card must show it redacted
# `console error` as playwright-cli prints it: one uncaught TypeError on each of three loads, a [ERROR] message
# with a token in its URL, and a failed resource (the request log has those)
CONSOLE_LOG = f"""### Result
Total messages: 6 (Errors: 6, Warnings: 0)
Returning 6 messages for level "error"

TypeError: rows is undefined
    at renderRows (http://localhost:8765/src/ZoneList.jsx:12:5)
    at ZoneList (http://localhost:8765/src/ZoneList.jsx:30:3)
[ERROR] Zone sync failed for https://api.qa.example/zones?token={SECRET} @ http://localhost:8765/src/sync.js:44
[ERROR] Failed to load resource: the server responded with a status of 500 () @ http://localhost:8765/api/zones:1
TypeError: rows is undefined
    at renderRows (http://localhost:8765/src/ZoneList.jsx:12:5)
TypeError: rows is undefined
    at renderRows (http://localhost:8765/src/ZoneList.jsx:12:5)
"""
TYPE_ERROR_SOURCE = "at renderRows (http://localhost:8765/src/ZoneList.jsx:12:5)"


class Measure:
    """A stand-in for Pillow's ImageDraw: every character one pixel wide."""

    def textlength(self, text, font=None):
        return len(text)


class CardText(unittest.TestCase):
    """What the card says, before any drawing: the pure helpers, no Pillow needed."""

    def test_the_same_message_from_one_source_is_one_group_with_its_count_in_the_order_first_seen(self):
        seen = [("a", "s1"), ("b", "s2"), ("a", "s1"), ("a", "s3"), ("a", "s1")]
        self.assertEqual(console_card.console_groups(seen), [("a", "s1", 3), ("b", "s2", 1), ("a", "s3", 1)])
        self.assertEqual(console_card.console_groups(seen, "A"), [("a", "s1", 3), ("a", "s3", 1)])  # any case
        self.assertEqual(console_card.console_groups([("Zone 5 failed", "")], "zone 5"), [("Zone 5 failed", "", 1)])
        self.assertEqual(console_card.console_groups(seen, "c"), [])
        self.assertEqual(console_card.console_groups([]), [])

    def test_the_card_shows_each_message_its_source_and_count_with_secrets_redacted(self):
        lines = console_card.console_card_lines(CONSOLE_LOG)
        self.assertEqual(
            lines,
            [
                ("head", "4 console errors, 2 different"),
                ("msg", "3x  TypeError: rows is undefined"),
                ("src", f"source: {TYPE_ERROR_SOURCE}"),
                ("msg", "1x  Zone sync failed for https://api.qa.example/zones?token=[REDACTED]"),
                ("src", "source: http://localhost:8765/src/sync.js:44"),
            ],
        )
        self.assertNotIn(SECRET, json.dumps(lines))
        # the card's own words are ASCII (and "…"): Pillow's bundled font draws a box for a multiplication sign, a dash or an umlaut
        log = "[ERROR] " + "e" * (console_card.CONSOLE_CHARS + 1) + "\n" + "".join(f"[ERROR] {i}\n" for i in range(20))
        own = "".join(t for _, t in console_card.console_card_lines(log))
        self.assertTrue(all(c.isascii() or c == "…" for c in own), own)

    def test_match_keeps_the_bugs_own_error(self):
        self.assertEqual(
            console_card.console_card_lines(CONSOLE_LOG, "typeerror: ROWS"),
            [
                ("head", "3 console errors"),
                ("msg", "3x  TypeError: rows is undefined"),
                ("src", f"source: {TYPE_ERROR_SOURCE}"),
            ],
        )
        self.assertEqual(
            console_card.console_card_lines("[ERROR] one @ :1\n"),
            [("head", "1 console error"), *[("msg", "1x  one"), ("src", "source: :1")]],
        )
        self.assertEqual(console_card.console_card_lines(CONSOLE_LOG, "no such text"), [])
        # #73 A3: --match was compared with the redacted message, so the message as the console showed it, a token
        # in it, never matched: it is redacted the same way first
        self.assertEqual(
            console_card.console_card_lines(CONSOLE_LOG, f"zones?token={SECRET}")[1],
            ("msg", "1x  Zone sync failed for https://api.qa.example/zones?token=[REDACTED]"),
        )
        self.assertEqual(console_card.console_card_lines("### Result\nTotal messages: 0\n"), [])
        self.assertEqual(console_card.console_card_lines(""), [])

    def test_a_secret_split_over_lines_or_in_the_source_is_redacted_too(self):
        log = f"[ERROR] call failed @ https://api.qa.example/x?token={SECRET}:1\nTypeError: x\n    at f (https://h.example/a.js?api_key={SECRET}:1:2)\n"
        lines = console_card.console_card_lines(log)
        self.assertNotIn(SECRET, json.dumps(lines))
        self.assertIn(("src", "source: https://api.qa.example/x?token=[REDACTED]"), lines)

    def test_a_secret_in_a_json_body_the_message_logs_is_redacted_as_the_saved_console_log_redacts_it(self):
        # the card is an image: nothing scrubs it afterwards (scrub_tree reads text), so it needs the same redaction
        # the console log and the draft get (scrub.redact_json_text on top of scrub.redact)
        body = json.dumps({"email": "a@b.example", "password": SECRET})
        lines = console_card.console_card_lines(f"[ERROR] Login failed {body} @ http://localhost:8765/src/login.js:9\n")
        self.assertNotIn(SECRET, json.dumps(lines))
        self.assertIn("a@b.example", json.dumps(lines))  # only the secret-named key's value goes

    def test_a_secret_names_value_in_a_message_is_redacted(self):  # #69: `password=…` reached the card as it was
        lines = console_card.console_card_lines(
            f"[ERROR] login failed password={SECRET} @ http://localhost:8765/a.js:9\n"
        )
        self.assertNotIn(SECRET, json.dumps(lines))
        self.assertIn(("msg", "1x  login failed password=[REDACTED]"), lines)

    def test_a_message_is_cut_only_past_the_cap_and_messages_past_the_shown_ones_are_counted(self):
        cap = console_card.CONSOLE_CHARS
        whole = "x" * cap
        self.assertEqual(console_card.console_card_lines(f"[ERROR] {whole}\n")[1], ("msg", f"1x  {whole}"))
        self.assertEqual(
            console_card.console_card_lines(f"[ERROR] {whole}yz\tw\n")[1],
            ("msg", f"1x  {whole}… (+4 characters, see the console log)"),
        )
        self.assertEqual(
            console_card.console_card_lines("[ERROR] a \t  b\n"),
            [("head", "1 console error"), ("msg", "1x  a b"), ("src", "source: not given")],
        )
        n = console_card.CONSOLE_SHOWN
        log = "".join(f"[ERROR] e{i} @ :1\n" for i in range(n + 2)) + "[ERROR] e0 @ :1\n"
        lines = console_card.console_card_lines(log)
        self.assertEqual(lines[0], ("head", f"{n + 3} console errors, {n + 2} different"))
        self.assertEqual(lines[1], ("msg", "2x  e0"))
        self.assertEqual([t for k, t in lines if k == "msg"][-1], f"1x  e{n - 1}")
        self.assertEqual(lines[-1], ("more", "+2 more different messages, not shown: see the console log"))
        one_more = "".join(f"[ERROR] e{i} @ :1\n" for i in range(n + 1))
        self.assertEqual(
            console_card.console_card_lines(one_more)[-1],
            ("more", "+1 more different message, not shown: see the console log"),
        )
        self.assertEqual(len(console_card.console_card_lines(one_more[: one_more.rindex("[ERROR]")])), 1 + 2 * n)

    def test_wrapping_keeps_every_character_and_each_line_within_the_width(self):
        """The card wraps a long message, never cuts it: words stay whole when they fit, an over-long one (a URL) is
        broken, and the lines together hold the whole text."""
        text = "TypeError: cannot read properties of undefined (reading 'rows') at " + "https://x.example/" + "a" * 70
        lines = evidence.wrap_text(Measure(), text, None, 30)
        self.assertTrue(all(len(t) <= 30 for t in lines), lines)
        self.assertEqual("".join(lines).replace(" ", ""), text.replace(" ", ""))
        self.assertEqual(lines[:3], ["TypeError: cannot read", "properties of undefined", "(reading 'rows') at"])
        self.assertEqual(lines[3], "https://x.example/aaaaaaaaaaaa")
        self.assertEqual(evidence.wrap_text(Measure(), "ab cd", None, 5), ["ab cd"])  # exactly the width fits
        self.assertEqual(evidence.wrap_text(Measure(), "ab cde", None, 5), ["ab", "cde"])
        self.assertEqual(evidence.wrap_text(Measure(), "abcdefg h", None, 3), ["abc", "def", "g h"])
        self.assertEqual(evidence.wrap_text(Measure(), "", None, 3), [])
        # mutation testing: the font is measured, spaces are kept as written, a word as wide as the line stays whole
        wide = type("Wide", (), {"textlength": lambda self, t, font: len(t) * font})()
        self.assertEqual(evidence.wrap_text(wide, "abc de fghijk", 2, 8), ["abc", "de", "fghi", "jk"])
        self.assertEqual(evidence.wrap_text(Measure(), "3x  TypeError", None, 40), ["3x  TypeError"])
        self.assertEqual(evidence.wrap_text(Measure(), "abcde", None, 5), ["abcde"])
        self.assertEqual(evidence.wrap_text(Measure(), "ab", None, 1), ["a", "b"])

    def test_wrapping_never_splits_a_characters_code_or_a_letter_from_its_mark(self):
        """#73 A14: an over-long word was broken at any character: inside the \\u code written for a character the
        font lacks (`\\u00` then `e9`), or between a letter and the combining mark drawn on it."""
        self.assertEqual(evidence.wrap_text(Measure(), "ab\\u00e9cd", None, 6), ["ab", "\\u00e9", "cd"])
        self.assertEqual(evidence.wrap_text(Measure(), "x\\U0001f600y", None, 8), ["x", "\\U0001f600", "y"])
        self.assertEqual(evidence.wrap_text(Measure(), "\\u00e9", None, 4), ["\\u00e9"])  # wider than a line: whole
        self.assertEqual(evidence.wrap_text(Measure(), "abcdéf", None, 5), ["abcd", "éf"])
        self.assertEqual(evidence.wrap_text(Measure(), "é́́x", None, 2), ["é́́", "x"])

    def test_an_unbroken_message_wraps_in_few_measurements(self):
        """Found trying a 5000-character message with no space (a minified bundle's error, base64): 12 s to draw,
        as each line was found by measuring every shorter prefix. The break is searched by halves."""
        m = Measure()
        with mock.patch.object(m, "textlength", wraps=m.textlength) as measured:
            lines = evidence.wrap_text(m, "y" * 5000, None, 97)
        self.assertEqual(lines, ["y" * 97] * 51 + ["y" * 53])
        self.assertLess(measured.call_count, 52 * 16)
        uneven = type("Uneven", (), {"textlength": lambda self, t, font=None: sum(2 if c == "W" else 1 for c in t)})()
        self.assertEqual(evidence.wrap_text(uneven, "aWaWaWa", None, 4), ["aWa", "Wa", "Wa"])


class ConsoleCardCommand(Base):
    """`qa-mem console-card <png> [--match <text>]`: the open browser's console errors as an evidence image."""

    def setUp(self):
        super().setUp()
        self.png = self.proj / "qa-out/r/evidence/BUG-1-console.png"
        self.png.parent.mkdir(parents=True)

    def card(self, *args, console=CONSOLE_LOG, said=None, png=None):
        calls = []

        def fake(cmd, **kw):
            calls.append(cmd)
            return said or done(0, console)

        with FakeBrowser(fake):
            code, out, err = cli("console-card", str(png or self.png), *args)
        return code, (json.loads(out) if out.strip() else None), err, calls

    def drawn(self, *args, **kw):
        """(exit code, JSON, the texts drawn on the image with their fonts)."""
        from PIL import ImageDraw

        texts, real = [], ImageDraw.ImageDraw.text

        def spy(draw, xy, text, *a, **k):
            texts.append((text, k.get("font")))
            return real(draw, xy, text, *a, **k)

        with mock.patch.object(ImageDraw.ImageDraw, "text", spy):
            code, out, _, _ = self.card(*args, **kw)
        return code, out, texts

    @unittest.skipUnless(HAVE_PIL, "Pillow not installed")
    def test_the_card_shows_the_message_source_and_count_and_no_secret(self):
        from PIL import Image

        code, out, texts = self.drawn()
        self.assertEqual((code, out), (0, {"path": str(self.png), "made": True}))
        drawn = "\n".join(t for t, _ in texts)
        for part in (
            "4 console errors, 2 different",
            "3x  TypeError: rows is undefined",
            TYPE_ERROR_SOURCE,
            "[REDACTED]",
        ):
            self.assertIn(part, drawn)
        self.assertNotIn(SECRET, drawn)
        with Image.open(self.png) as img:
            self.assertEqual((img.format, img.width), ("PNG", console_card.CARD_WIDTH))
        self.assertEqual(list(self.png.parent.iterdir()), [self.png])  # no temp file left

    def test_it_reads_the_console_of_the_page_since_it_last_loaded(self):
        """#73 A11, decision 11: `console error --all` was every error since the session began: on page B the card
        listed page A's errors. A card shows the current page's alone."""
        _, _, _, calls = self.card()
        self.assertEqual(calls[0], ["playwright-cli", "-s=qa", "console", "error"])

    @unittest.skipUnless(HAVE_PIL, "Pillow not installed")
    def test_the_card_is_an_annotated_image(self):
        """#73 change 8: the card is qa-sdet's own drawing, stamped as an Annotated image: no reader has to know it by
        its `-console.png` name."""
        code, out, _, _ = self.card()
        self.assertEqual((code, out["made"]), (0, True))
        self.assertIs(evidence.png_annotated(self.png), True)

    @unittest.skipUnless(HAVE_PIL, "Pillow not installed")
    def test_a_long_message_wraps_within_the_card_and_is_not_cut(self):
        from PIL import Image, ImageDraw

        words = " ".join(f"word{i}" for i in range(150))
        url = "https://qa.example/" + "p" * 400
        code, _, texts = self.drawn(console=f"[ERROR] {words} {url} @ :1\n")
        self.assertEqual(code, 0)
        measure = ImageDraw.Draw(Image.new("RGB", (1, 1)))
        room = console_card.CARD_WIDTH - 2 * console_card.CARD_PAD
        self.assertTrue(all(measure.textlength(t, font=f) <= room for t, f in texts), texts)
        msg_lines = [t for t, _ in texts][1:-1]  # between the heading and the source
        self.assertGreater(len(msg_lines), 5)
        self.assertEqual("".join(msg_lines).replace(" ", ""), f"1x{words}{url}".replace(" ", ""))

    @unittest.skipUnless(HAVE_PIL, "Pillow not installed")
    # no system font: Pillow's bundled one
    @mock.patch.dict(evidence.SYSTEM_FONTS, dict.fromkeys(evidence.SYSTEM_FONTS, ()))
    def test_a_character_the_bundled_font_cannot_draw_is_written_as_its_code_not_left_a_box(self):
        # an app in German or Spanish logs "\u00fcberschneidet", "est\u00e1": the bundled font drew a box for each
        code, _, texts = self.drawn(console="[ERROR] Zone \u00fcberschneidet sich: no est\u00e1 \u4fdd\u5b58 @ :1\n")
        self.assertEqual(code, 0)
        font = texts[1][1]
        box = bytes(font.getmask("\U0010ffff"))
        drawn = " ".join(t for t, _ in texts)
        self.assertEqual([c for c in drawn if bytes(font.getmask(c)) == box], [])
        self.assertIn("\\u00fcberschneidet", drawn)
        self.assertIn("est\\u00e1", drawn)

    @unittest.skipUnless(HAVE_PIL, "Pillow not installed")
    def test_match_and_a_missing_evidence_folder(self):  # the folder is made on the first image
        self.png.parent.rmdir()
        code, out, texts = self.drawn("--match", "Zone sync")
        self.assertEqual((code, out["made"]), (0, True))
        self.assertTrue(self.png.is_file())
        self.assertNotIn("TypeError", "\n".join(t for t, _ in texts))

    def test_without_pillow_no_image_is_made_and_it_says_so(self):
        real = builtins.__import__

        def fake(name, *a, **k):
            if name == "PIL" or name.startswith("PIL."):
                raise ImportError(name)
            return real(name, *a, **k)

        with mock.patch.object(builtins, "__import__", fake):
            code, out, _, _ = self.card()
        self.assertEqual((code, out), (0, {"path": str(self.png), "made": False, "note": console_card.NO_PILLOW_CARD}))
        self.assertIn("no console image", console_card.NO_PILLOW_CARD)
        self.assertFalse(self.png.exists())

    def test_nothing_to_show_or_no_browser_saves_nothing_and_says_why(self):
        code, out, err, _ = self.card(console="### Result\nTotal messages: 0\n")
        self.assertEqual((code, out), (1, None))
        self.assertIn("no console error", err)
        code, out, err, _ = self.card("--match", "nowhere")
        self.assertEqual((code, out), (1, None))
        self.assertIn("'nowhere'", err)
        code, out, err, _ = self.card(said=done(1, err="no browser session 'qa'"))
        self.assertEqual((code, out), (1, None))
        self.assertIn("no browser session", err)
        code, out, err, _ = self.card(said=done(0, "### Error\nbrowser closed"))
        self.assertEqual((code, out), (1, None))
        self.assertFalse(self.png.exists())

    def test_only_a_png_in_a_runs_evidence_folder(self):
        for p in (self.proj / "qa-out/r/bugs/x.png", self.proj / "qa-out/r/evidence/x.txt", self.t / "elsewhere/x.png"):
            code, _, err, calls = self.card(png=p)
            self.assertEqual((code, calls), (2, []), p)
        self.assertEqual(cli("console-card", str(self.png), "--box", "1,1,1,1")[0], 2)
        self.assertEqual(cli("console-card")[0], 2)


if __name__ == "__main__":
    unittest.main()
