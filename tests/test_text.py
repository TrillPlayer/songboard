"""Host tests for the text the board draws. Run: python3 -m unittest discover tests"""
import asyncio
import sys
import types
import unicodedata
import unittest
from pathlib import Path

# Widths of Pimoroni's bitmap6 glyphs, space to tilde.
WIDTHS = ("31355561223313135244545555113334655454454344455555545555444232332554544543444555555455554443133")


class Graphics:
    """PicoGraphics text as bitmap6 lays it out: glyph width plus one pixel."""

    def __init__(self):
        self.drawn = []

    def create_pen(self, r, g, b):
        return r << 16 | g << 8 | b

    def measure_text(self, text, scale=1):
        return sum(int(WIDTHS[ord(c) - 32]) + 1 for c in text)

    def text(self, text, x, y, scale=1):
        self.measure_text(text)  # Fails on anything but ASCII
        self.drawn.append((text, x, y))

    def __getattr__(self, name):
        return lambda *args, **kwargs: None


def load_app():
    graphics = Graphics()

    class Interstate75:
        DISPLAY_INTERSTATE75_128X32 = 0

        def __init__(self, display):
            self.display = graphics

        def update(self, _):
            pass

    stubs = {
        "uasyncio": asyncio,
        "boot": types.SimpleNamespace(ensure_wifi=lambda: None),
        "ota": types.SimpleNamespace(BOARD_ID="test"),
        "interstate75": types.SimpleNamespace(Interstate75=Interstate75),
        "device_config": types.SimpleNamespace(API_HOST="x", API_PORT=1, DEFAULT_PLAYER="x"),
    }
    sys.modules.update(stubs)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import app
    app.time = types.SimpleNamespace(ticks_ms=lambda: 0, ticks_diff=lambda a, b: a - b)
    return app, graphics


app, graphics = load_app()


class PlainText(unittest.TestCase):
    def check(self, text, plain):
        for form in ("NFC", "NFD"):
            self.assertEqual(app.plain_text(unicodedata.normalize(form, text)), plain, form)

    def test_accents_composed_and_decomposed(self):
        self.check("Božičević", "Bozicevic")
        self.check("BOŽIČEVIĆ", "BOZICEVIC")
        self.check("Sigur Rós, Dvořák, Beyoncé, Tiësto, Việt Nam, Țară, Ōkami",
                   "Sigur Ros, Dvorak, Beyonce, Tiesto, Viet Nam, Tara, Okami")

    def test_letters_that_do_not_decompose(self):
        self.check("Straße Ærø æ œuvre Łódź đ Þór ð ı ŋ ħ ŧ ẞ ə ɛ ɔ",
                   "Strasse AEro ae oeuvre Lodz d Thor d i n h t SS e e o")

    def test_every_latin_letter_of_a_real_alphabet(self):
        clicks_and_tones = set("ƄƅƍƛƧƨƪƻƼƽƾǀǁǂǃȸȹɁɂ")
        for code in [*range(0xc0, 0x250), *range(0x1e00, 0x1eff)]:
            char = chr(code)
            base = unicodedata.normalize("NFD", char)[0]
            plain = app.plain_text(char)
            if char in clicks_and_tones or char in "ẟỺỻ":
                continue
            self.assertNotIn("?", plain, char)
            if base.isascii():
                self.assertEqual(plain, base, char)

    def test_punctuation_and_invisible_characters(self):
        self.check("“Don’t”…\u00a0a–b—c", '"Don\'t"... a-b-c')
        self.check("a\u200bb\u200dc\ufeffd\u00ade\u2060f", "abcdef")
        self.check("7½ £5 20°", "7 1/2 £5 20°")
        self.check("ﬁn ＡＢ", "fin AB")

    def test_unsupported_scripts_and_music_signs(self):
        self.check("日本", "??")
        self.assertEqual(app.plain_text("♪ F♯"), "♪ F♯")


class Layout(unittest.TestCase):
    def test_metadata_is_plain_and_never_mojibake(self):
        for form in ("NFC", "NFD"):
            line = "stop\t0\t0\tk\t" + unicodedata.normalize(form, "Straße\tBožičević")
            app.apply_event(line)
            self.assertEqual((app.state["title"], app.state["artist"]), ("Strasse", "Bozicevic"))
        app.state["duration"] = 0
        graphics.drawn.clear()
        app.render_now_playing(0, 0)
        self.assertEqual([t for t, _, _ in graphics.drawn], ["Strasse", "Bozicevic"])

    def test_lyrics_wrap_and_centre_on_what_is_drawn(self):
        text = "Božičević große Straße weiß Æsir Œuvre groß Fuß Łódź"
        layouts = []
        for source in (text, unicodedata.normalize("NFD", text), app.plain_text(text)):
            store = app.lyric_store
            store.clear()
            store.add(0, source)
            layouts.append([(store.text[i], store.x[i]) for i in range(store.lines)])
        self.assertEqual(layouts[0], layouts[1])
        self.assertEqual(layouts[0], layouts[2])
        self.assertGreater(len(layouts[0]), 1)
        for line, x in layouts[0]:
            width = app.measure_text_custom(line)
            self.assertLessEqual(width, 128)
            self.assertEqual(x, (128 - width) // 2)


if __name__ == "__main__":
    unittest.main()
