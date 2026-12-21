import uasyncio as asyncio
import gc
import json
import os
import sys
from array import array
import time
from boot import ensure_wifi
import ota
from interstate75 import Interstate75
from device_config import API_HOST, API_PORT, DEFAULT_PLAYER


def configured_player():
    try:
        with open("songboard.json") as config:
            player = json.load(config)["player"]
            if isinstance(player, str) and player and len(player) <= 128:
                if all(c.isalpha() or c.isdigit() or c in ":._-" for c in player):
                    return player
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return DEFAULT_PLAYER

PLAYER_MAC = configured_player()
if hasattr(ota, "set_player") and not hasattr(ota, "BOARD_ID"):
    ota.set_player(PLAYER_MAC)
# Trill serves player events, lyrics and covers under /board/songboard/<id>/
# for the player it has this board set to, so changing the player needs no
# restart. Boards Trill doesn't know fall back to /board/<mac>/ for the player
# in songboard.json or device_config.py.
BOARD_PATH = "/board/songboard/" + ota.BOARD_ID if hasattr(ota, "BOARD_ID") else "/board/" + PLAYER_MAC
# The board uses plain HTTP because TLS needs ~17 KB of contiguous heap.
BRIGHTNESS = 1.0
SPACE_WIDTH = 2  # Custom space width in pixels
COVER_DIM = 80  # Cover art brightness, percent
LYRIC_PROGRESS = "fill"  # "fill": faint background sweep behind the text; "border": rainbow edge
PROGRESS_FILL_LEVEL = 0.2  # Fill brightness, 0-1; tune on the panel
FETCH_TIMEOUT = 15  # Seconds per HTTP fetch
BLANK_DELAY_MS = 8000  # Keep the last frame this long before blanking
STARTUP_LOGO_MS = 1000
STARTUP_TIMEOUT_MS = 8000
EVENTS_TIMEOUT = 20  # the server sends a line at least every 5 s
MAX_LYRICS = 256  # Lyric store capacity; longer songs are truncated
MAX_LINES = 384   # Wrapped display lines
COVER_PIXELS = 32 * 32

i75 = Interstate75(display=Interstate75.DISPLAY_INTERSTATE75_128X32)
graphics = i75.display
# Per font: (glyph height, lyric line pitch, lyric rows, now-playing line pitch, now-playing rows)
FONTS = {
    "bitmap8": (8, 10, 3, 9, 3),
    "bitmap6": (6, 7, 4, 7, 4),
}
FONT = "bitmap6"
FONT_H, LYRIC_PITCH, LYRIC_ROWS, NP_LINE_H, NP_ROWS = FONTS[FONT]
LYRIC_GAP = 1  # Extra blank pixel row between lyrics, including wrapped lyrics
# Lyric rows are centred vertically on the full panel
LYRIC_TOP = (32 - ((LYRIC_ROWS - 1) * (LYRIC_PITCH + LYRIC_GAP) + FONT_H)) // 2
LYRIC_MAX_Y = 32 - FONT_H  # Lowest y at which a whole line fits
graphics.set_font(FONT)

COLOR_BG = graphics.create_pen(0, 0, 0)
COLOR_TEXT = graphics.create_pen(
    int(255 * BRIGHTNESS),
    int(255 * BRIGHTNESS),
    int(255 * BRIGHTNESS)
)
COLOR_DIM = graphics.create_pen(
    int(255 * 0.4),
    int(255 * 0.4),
    int(230 * 0.4)
)
COLOR_ERR = graphics.create_pen(
    int(255 * BRIGHTNESS),
    int(80 * BRIGHTNESS),
    int(80 * BRIGHTNESS)
)
COLOR_BAR_BG = graphics.create_pen(30, 30, 30)
COLOR_COVER_PLACEHOLDER = graphics.create_pen(60, 60, 60)
COLOR_BAR_FG = graphics.create_pen(
    int(255 * BRIGHTNESS),
    int(200 * BRIGHTNESS),
    int(50 * BRIGHTNESS)
)

state = {
    'is_playing': False,
    'artist': None,
    'title': None,
    'song_key': None,  # changes when the song does (from the server)
    'server_pos': 0.0,
    'duration': 0.0,
    'last_poll_ticks': 0,
    'has_valid_cover': False,
    'cover_loading': False,
    'cover_error': None,
    'active_lyric_idx': -1,
    'status_items': [],
    'mode': 'BLANK',  # Options: 'BLANK', 'LYRICS', 'NOW_PLAYING', 'STATUS'
    'track_key': None,
    'loaded_track_key': None
}

track_changed_event = asyncio.Event()

# Fixed buffers allocated at boot, before the heap fragments
_cover_rgb = bytearray(COVER_PIXELS * 3)  # Raw RGB888 from the API, already dimmed
_cover_pens = array('L', [0] * COVER_PIXELS)
_blank_drawn = False
_blank_since = None

async def close_writer(writer):
    try:
        writer.close()
        # MicroPython only closes the socket in wait_closed()
        await writer.wait_closed()
    except Exception:
        pass

def current_track_key():
    return (state['artist'], state['title'], state['song_key'])

def hsv_to_rgb(h, s, v):
    """Converts HSV color space values (0.0 to 1.0) to RGB tuple (0 to 255)."""
    if s == 0.0:
        return int(v * 255), int(v * 255), int(v * 255)
    i = int(h * 6.0)
    f = (h * 6.0) - i
    p = v * (1.0 - s)
    q = v * (1.0 - s * f)
    t = v * (1.0 - s * (1.0 - f))
    i %= 6
    if i == 0: r, g, b = v, t, p
    elif i == 1: r, g, b = q, v, p
    elif i == 2: r, g, b = p, v, t
    elif i == 3: r, g, b = p, q, v
    elif i == 4: r, g, b = t, p, v
    elif i == 5: r, g, b = v, p, q
    return int(r * 255), int(g * 255), int(b * 255)

def get_rainbow_pen(ticks_ms, cycle_ms=12000):
    """Generates a dynamic pen color cycling smoothly through the rainbow."""
    hue = (ticks_ms % cycle_ms) / float(cycle_ms)
    r, g, b = hsv_to_rgb(hue, 1.0, BRIGHTNESS)
    return graphics.create_pen(r, g, b)

def apply_event(line):
    """Applies one line from the events stream:
    mode<TAB>position<TAB>duration<TAB>song key<TAB>title<TAB>artist."""
    parts = line.split('\t')
    if len(parts) < 6:
        return
    mode, pos, dur, key, title, artist = parts[:6]
    try:
        pos = float(pos)
    except ValueError:
        pos = 0.0
    try:
        dur = float(dur)
    except ValueError:
        dur = 0.0
    title = plain_text(title) or None
    artist = plain_text(artist) or None
    is_playing = mode == 'play'
    metadata_changed = key != state['song_key'] or title != state['title'] or artist != state['artist']

    state['is_playing'] = is_playing
    state['server_pos'] = pos
    state['duration'] = dur
    state['last_poll_ticks'] = time.ticks_ms()
    state['artist'] = artist
    state['title'] = title
    state['song_key'] = key

    if metadata_changed or (is_playing and state['mode'] == 'BLANK'):
        print("Player: {} {!r} by {!r} at {:.1f}/{:.1f}s; track update queued".format(mode, title, artist, pos, dur))
        track_changed_event.set()

async def player_events_task():
    """Follows the player through Trill's board events stream.

    Trill sends a line when the player changes and at least every 5 s
    to resync the clock and help detect a dead connection.
    """
    global BOARD_PATH
    while True:
        writer = None
        try:
            if not ensure_wifi(timeout=2):
                await asyncio.sleep(2)
                continue
            print(f"Following {BOARD_PATH} via {API_HOST}:{API_PORT}")
            reader, writer, status, _ = await http_get(BOARD_PATH + "/events")
            if status == 404 and not BOARD_PATH.endswith(PLAYER_MAC):
                print("Trill doesn't know this board; following", PLAYER_MAC)
                BOARD_PATH = "/board/" + PLAYER_MAC
                ota.set_player(PLAYER_MAC)
            elif status != 200:
                print("Events HTTP status:", status)
            else:
                while True:
                    line_bytes = await asyncio.wait_for(reader.readline(), EVENTS_TIMEOUT)
                    if not line_bytes:
                        print("Events stream closed by the server.")
                        break
                    apply_event(line_bytes.decode('utf-8', 'ignore').rstrip('\r\n'))
        except Exception as e:
            print("Events stream error:", e)

        if writer:
            await close_writer(writer)
        gc.collect()

        # Stale playback state must not stay on screen while disconnected
        state['is_playing'] = False
        await asyncio.sleep(3)

async def http_get(path):
    """Sends an HTTP/1.0 GET to the API and reads the headers (HTTP/1.0 avoids chunked bodies).

    Returns (reader, writer, status, content_length or -1); the caller must close_writer(writer).
    """
    reader, writer = await asyncio.open_connection(API_HOST, API_PORT)
    try:
        writer.write(f"GET {path} HTTP/1.0\r\nHost: {API_HOST}\r\nUser-Agent: PicoLyricDisplay/1.0\r\n\r\n".encode('utf-8'))
        await writer.drain()

        status_line = await reader.readline()
        parts = status_line.split(None, 2) if status_line else []
        status = int(parts[1]) if len(parts) > 1 else 0
        length = -1
        while True:
            line = await reader.readline()
            if not line or line == b"\r\n" or line == b"\n":
                break
            if line[:15].lower() == b"content-length:":
                try:
                    length = int(line[15:].strip())
                except ValueError:
                    pass
    except Exception:
        await close_writer(writer)
        raise
    return reader, writer, status, length

async def _fetch_lyrics(path):
    """Streams TSV lyrics (seconds<TAB>text per line) straight into lyric_store.

    Returns the number of lyrics stored, or None if the fetch failed.
    """
    reader, writer, status, _ = await http_get(path)
    try:
        if status != 200:
            print("Lyrics fetch HTTP status:", status)
            return 0 if status == 404 else None
        added = 0
        while True:
            line_bytes = await reader.readline()
            if not line_bytes:
                break
            parts = line_bytes.decode('utf-8', 'ignore').strip('\r\n').split('\t', 1)
            try:
                ts = float(parts[0])
            except ValueError:
                continue
            if not lyric_store.add(ts, parts[1] if len(parts) == 2 else ""):
                print("Lyric store full; truncating at", added)
                break
            added += 1
        return added
    finally:
        await close_writer(writer)

async def async_get_lyrics(artist, title):
    """Loads the current song's synced lyrics into lyric_store, after an
    artist - title intro line.

    Returns the number of lyrics found (0 if none exist), or None if the fetch failed.
    """
    lyric_store.clear()
    if not artist or not title:
        return 0

    path = BOARD_PATH + "/lyrics"
    print(f"Fetching lyrics: {artist} - {title}")
    lyric_store.add(0.0, f"{artist} - {title}")

    try:
        gc.collect()
        found = await asyncio.wait_for(_fetch_lyrics(path), FETCH_TIMEOUT)
        if found is not None:
            print(f"Lyrics parsed: {found} synced lines, {lyric_store.lines} display lines")
        return found
    except Exception as e:
        print("Lyric fetch error:", type(e).__name__, e)
        return None
    finally:
        gc.collect()

async def _fetch_cover():
    """Reads the raw cover into _cover_rgb. Returns None on success, else an error string."""
    path = f"{BOARD_PATH}/cover?size=32&dim={COVER_DIM}"
    reader, writer, status, length = await http_get(path)
    try:
        if status != 200:
            return f"HTTP {status}"
        if length != len(_cover_rgb):
            return f"Bad size {length}"
        view = memoryview(_cover_rgb)
        filled = 0
        while filled < length:
            chunk = await reader.read(min(512, length - filled))
            if not chunk:
                return "Short read"
            view[filled:filled + len(chunk)] = chunk
            filled += len(chunk)
        return None
    finally:
        await close_writer(writer)

async def async_download_cover():
    """Fetches the 32x32 cover (resized and dimmed by the API) into the fixed pen buffer."""
    state['has_valid_cover'] = False
    state['cover_loading'] = True
    state['cover_error'] = None
    try:
        err = await asyncio.wait_for(_fetch_cover(), FETCH_TIMEOUT)
        if err:
            print("Cover fetch failed:", err)
            state['cover_error'] = err
            return
        rgb = _cover_rgb
        for i in range(COVER_PIXELS):
            o = i * 3
            _cover_pens[i] = graphics.create_pen(rgb[o], rgb[o + 1], rgb[o + 2])
        state['has_valid_cover'] = True
    except Exception as e:
        print("Cover fetch error:", type(e).__name__, e)
        state['cover_error'] = f"Err: {type(e).__name__}"
    finally:
        state['cover_loading'] = False
        gc.collect()

# Six-row glyphs for musical notation missing from the PicoGraphics bitmap fonts,
# and two symbols.
_CROTCHET = (4, b"\x02\x02\x02\x02\x0e\x0c")
_QUAVER = (5, b"\x04\x06\x05\x05\x1c\x18")
_SEMIQUAVER = (5, b"\x06\x05\x06\x05\x1c\x18")
_QUAVER_PAIR = (6, b"\x1f\x11\x11\x11\x33\x22")
_SEMIQUAVER_PAIR = (6, b"\x1f\x11\x1f\x11\x33\x22")
_EXTRA_GLYPHS = {
    "♩": _CROTCHET, "♪": _QUAVER, "♫": _QUAVER_PAIR, "♬": _SEMIQUAVER_PAIR,
    "𝅘𝅥": _CROTCHET, "𝅘𝅥𝅮": _QUAVER, "𝅘𝅥𝅯": _SEMIQUAVER,
    "♭": (4, b"\x04\x04\x06\x05\x06\x04"),
    "♮": (4, b"\x04\x07\x05\x07\x01\x01"),
    "♯": (5, b"\x0a\x1f\x0a\x0a\x1f\x0a"),
    "£": (4, b"\x00\x03\x04\x0e\x04\x0f"),
    "°": (3, b"\x00\x02\x05\x02\x00\x00"),
}

# bitmap6 letters are five rows tall with one spare row above, too small for
# readable accents, so accented letters are shown as plain ones ("Božičević" as
# "Bozicevic"). Characters that don't become exactly one letter:
_PLAIN_TEXT = (
    ("\u00a0\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u202f\u205f\u3000\u2028\u2029", " "),
    ("‘’‚‛′‹›´ʹʻʼʽˈ", "'"), ("“”„‟″«»", '"'), ("‐‑‒–—―−", "-"), ("…", "..."),
    ("·‧", "."), ("•", "*"), ("×", "x"), ("÷", "/"), ("¡", "!"), ("¿", "?"), ("€", "EUR"),
    ("ß", "ss"), ("ẞ", "SS"), ("æǣǽ", "ae"), ("ÆǢǼ", "AE"), ("œ", "oe"), ("Œ", "OE"),
    ("þ", "th"), ("Þ", "Th"), ("ĳ", "ij"), ("Ĳ", "IJ"), ("ŉ", "'n"),
    ("ǆǳ", "dz"), ("ǅǲ", "Dz"), ("ǄǱ", "DZ"), ("ǉ", "lj"), ("ǈ", "Lj"), ("Ǉ", "LJ"),
    ("ǌ", "nj"), ("ǋ", "Nj"), ("Ǌ", "NJ"), ("ȣ", "ou"), ("Ȣ", "OU"), ("ƕ", "hv"), ("Ƕ", "Hv"),
    ("ﬀ", "ff"), ("ﬁ", "fi"), ("ﬂ", "fl"), ("ﬃ", "ffi"), ("ﬄ", "ffl"), ("ﬅﬆ", "st"),
    ("º", "o"), ("ª", "a"), ("¹", "1"), ("²", "2"), ("³", "3"),
    ("¼", " 1/4"), ("½", " 1/2"), ("¾", " 3/4"), ("©", "(c)"), ("®", "(r)"), ("™", "TM"),
)
# One plain letter per code point from each start; "?" where there isn't one.
_LATIN_PLAIN = (
    (0x00c0,
        b"AAAAAA?CEEEEIIIIDNOOOOO?OUUUUY??aaaaaa?ceeeeiiiidnooooo?ouuuuy?yAaAaAaCcCcCcCcDdDdEeEeEe"
        b"EeEeGgGgGgGgHhHhIiIiIiIiIi??JjKkkLlLlLlLlLlNnNnNn?NnOoOoOo??RrRrRrSsSsSsSsTtTtTtUuUuUuUu"
        b"UuUuWwYyYZzZzZzsbBBb??OCcDDDd?EEEFfGG?IIKkl?MNnOOoGgPpR??S?tTtTUuUVYyZzZZzz????w?????D??"
        b"L??N?AaIiOoUuUuUuUuUueAaAa??GgGgKkOoOoZzj?D?Gg?WNnAa??OoAaAaEeEeIiIiOoOoRrRrUuUuSsTtYyHh"
        b"Nd??ZzAaEeOoOoOoOoYylntj??ACcLTsz??BUVEeJjQqRrYyaaabocddeeeeeeejgggg?hh?iiilll?mmmnnno??"
        b"?rrrrrrrrrssjsstt?uvvwyyzzzz?????beghjklq?????????????hh"),
    (0x1e00,
        b"AaBbBbBbCcDdDdDdDdDdEeEeEeEeEeFfGgHhHhHhHhHhIiIiKkKkKkLlLlLlLlMmMmMmNnNnNnNnOoOoOoOoPpPp"
        b"RrRrRrRrSsSsSsSsSsTtTtTtTtUuUuUuUuUuVvVvWwWwWwWwWwXxXxYyZzZzZzhtwyasss??AaAaAaAaAaAaAaAa"
        b"AaAaAaAaEeEeEeEeEeEeEeEeIiIiOoOoOoOoOoOoOoOoOoOoOoOoUuUuUuUuUuUuUuYyYyYyYy??VvYy"),
    (0x2c60,
        b"LlLPRatHhKkZzAMAAvWwvHh?eroe??SZ"),
)

# Combining marks, soft hyphen, zero-width and direction characters, and
# emoji/text selectors: nothing to draw.
_INVISIBLE = (
    (0x7f, 0x9f), (0xad, 0xad), (0x300, 0x36f), (0x1ab0, 0x1aff), (0x1dc0, 0x1dff),
    (0x200b, 0x200f), (0x202a, 0x202e), (0x2060, 0x206f), (0x20d0, 0x20ff),
    (0xfe00, 0xfe0f), (0xfe20, 0xfe2f), (0xfeff, 0xfeff),
)


def _plain_char(char):
    code = ord(char)
    if code < 127 or char in _EXTRA_GLYPHS:
        return char
    for first, last in _INVISIBLE:
        if first <= code <= last:
            return ""
    for chars, plain in _PLAIN_TEXT:
        if char in chars:
            return plain
    for first, letters in _LATIN_PLAIN:
        if first <= code < first + len(letters):
            return chr(letters[code - first])
    if 0xff01 <= code <= 0xff5e:
        return chr(code - 0xfee0)  # Full-width ASCII
    return "?"


def plain_text(text):
    """Text as the board can draw it: ASCII plus _EXTRA_GLYPHS.

    Run once on all incoming text, before measuring or wrapping, so widths
    match what is drawn even where one letter becomes two."""
    for char in text:
        if ord(char) >= 127:
            return "".join([_plain_char(c) for c in text])
    return text


def _word(text, x=None, y=0):
    """Measure a word, or draw it in the current pen and return the same width."""
    width = 0
    start = 0
    for i, char in enumerate(text):
        code = ord(char)
        if code < 127:
            continue
        if start < i:
            plain = text[start:i]
            if x is not None:
                graphics.text(plain, x + width, y, scale=1)
            width += graphics.measure_text(plain, scale=1)
        start = i + 1

        glyph = _EXTRA_GLYPHS.get(char)
        if glyph:
            cols, rows = glyph
            if x is not None:
                for dy, bits in enumerate(rows):
                    for dx in range(cols):
                        if bits & (1 << (cols - 1 - dx)):
                            graphics.pixel(x + width + dx, y + FONT_H - 6 + dy)
            width += cols + 1
        else:
            plain = "?"
            if x is not None:
                graphics.text(plain, x + width, y, scale=1)
            width += graphics.measure_text(plain, scale=1)
    tail = text[start:] if start else text
    if tail:
        if x is not None:
            graphics.text(tail, x + width, y, scale=1)
        width += graphics.measure_text(tail, scale=1)
    return width


def measure_text_custom(text, space_w=SPACE_WIDTH):
    """Measures total text width in pixels using custom space width."""
    if not text:
        return 0
    words = text.split(" ")
    total_w = 0
    for i, w in enumerate(words):
        if w:
            total_w += _word(w)
        if i < len(words) - 1:
            total_w += space_w
    return total_w

def draw_text_custom(text, x, y, pen, space_w=SPACE_WIDTH):
    """Renders text with custom space spacing."""
    graphics.set_pen(pen)
    words = text.split(" ")
    cur_x = x
    for i, w in enumerate(words):
        if w:
            cur_x += _word(w, cur_x, y)
        if i < len(words) - 1:
            cur_x += space_w

def wrap_text_custom(text, max_w=128, space_w=SPACE_WIDTH):
    """Splits text into lines using custom space width and max bounding width."""
    if not text:
        return []
    words = text.split(" ")
    lines = []
    current_words = []
    current_w = 0

    for word in words:
        word_w = _word(word)
        space = space_w if current_words else 0

        if current_w + space + word_w <= max_w:
            current_words.append(word)
            current_w += space + word_w
        else:
            if current_words:
                lines.append(" ".join(current_words))
            current_words = [word]
            current_w = word_w

    if current_words:
        if lines and len(current_words) == 1 and current_words[0]:
            previous, _, word = lines[-1].rpartition(" ")
            if previous.strip() and word:
                last_line = word + " " + current_words[0]
                if measure_text_custom(last_line, space_w) <= max_w:
                    lines[-1] = previous
                    lines.append(last_line)
                    return lines
        lines.append(" ".join(current_words))

    return lines

def get_marquee_offset(text_w, max_w, ticks_ms, speed_ms_per_px=45, pause_ms=1800):
    """Calculates smooth ping-pong marquee horizontal scroll offset for text exceeding max_w."""
    if text_w <= max_w:
        return 0
    excess = text_w - max_w
    travel_ms = int(excess * speed_ms_per_px)
    total_cycle = (pause_ms * 2) + (travel_ms * 2)
    phase = ticks_ms % total_cycle

    if phase < pause_ms:
        return 0
    elif phase < pause_ms + travel_ms:
        progress = (phase - pause_ms) / float(travel_ms)
        return int(progress * excess)
    elif phase < (pause_ms * 2) + travel_ms:
        return excess
    else:
        progress = (phase - (pause_ms * 2) - travel_ms) / float(travel_ms)
        return int((1.0 - progress) * excess)

def draw_lyric_progress_fill(position, duration, ticks_ms):
    """Fills the background left to right with a faint, slowly cycling hue.

    The leading column is drawn at partial brightness so the edge creeps rather than jumps.
    """
    exact = 128 * min(1.0, max(0.0, position / duration))
    full = int(exact)
    hue = (ticks_ms % 12000) / 12000.0
    r, g, b = hsv_to_rgb(hue, 1.0, PROGRESS_FILL_LEVEL)
    if full:
        graphics.set_pen(graphics.create_pen(r, g, b))
        graphics.rectangle(0, 0, full, 32)
    frac = exact - full
    if full < 128 and frac > 0:
        graphics.set_pen(graphics.create_pen(int(r * frac), int(g * frac), int(b * frac)))
        graphics.rectangle(full, 0, 1, 32)

def draw_lyric_progress(position, duration, ticks_ms):
    """Draws track progress behind the lyrics in the LYRIC_PROGRESS style."""
    if duration <= 0:
        return
    if LYRIC_PROGRESS == "fill":
        draw_lyric_progress_fill(position, duration, ticks_ms)
    else:
        draw_lyric_progress_border(position, duration, ticks_ms)

def draw_lyric_progress_border(position, duration, ticks_ms):
    """Draws a dual progress bar along the display border from top-left to bottom-right."""
    if duration <= 0:
        return

    progress = min(1.0, max(0.0, position / duration))
    max_steps = 158  # 127 top + 31 right
    steps = int(max_steps * progress)

    pen = get_rainbow_pen(ticks_ms)
    graphics.set_pen(pen)

    for k in range(steps + 1):
        if k <= 127:
            x1, y1 = k, 0
        else:
            x1, y1 = 127, k - 127

        if k <= 31:
            x2, y2 = 0, k
        else:
            x2, y2 = k - 31, 31

        graphics.pixel(x1, y1)
        graphics.pixel(x2, y2)

def render_blank():
    """Clears the display completely when nothing is playing."""
    graphics.set_pen(COLOR_BG)
    graphics.clear()
    i75.update(graphics)

# Trill's dark horizontal logo reduced to the panel's four-colour palette.
# Each byte encodes the colour in its top two bits and a horizontal run of 1–64 pixels.
_STARTUP_LOGO = (
    b"\x3f\x3f\x3f\x3f\x3f\x3f\x31\x81\x3f\x0b\x30\x81\x3f\x0c\x16\x41\x17\x81\x00\x80"
    b"\x3f\x0a\x16\x42\x15\x81\x00\x82\x3f\x09\x16\x43\x16\x82\x1c\x82\x2a\x16\x43\x0d"
    b"\x43\x23\x84\x01\x83\x04\x82\x1b\x16\x44\x0b\x47\x20\x84\x01\x83\x03\x84\x1a\x16"
    b"\x44\x0a\x42\xc2\x42\x0c\x83\x0f\x84\x01\x83\x03\x84\x1a\x17\x44\x08\x43\xc0\x44"
    b"\x0c\x83\x11\x80\x03\x83\x03\x84\x1a\x17\x44\x07\x48\x80\x0d\x83\x16\x83\x03\x84"
    b"\x1a\x18\x44\x03\x4a\x81\x0c\x86\x03\x82\x02\x81\x02\x81\x03\x83\x03\x84\x1a\x18"
    b"\x44\x01\x4b\x82\x0a\x8a\x00\x89\x00\x83\x02\x83\x03\x84\x1a\x19\x50\x83\x0a\x8a"
    b"\x00\x89\x00\x84\x01\x83\x03\x84\x1a\x19\x50\x83\x0b\x89\x00\x89\x00\x84\x01\x83"
    b"\x03\x84\x1a\x1a\x4a\xc0\x42\x83\x0e\x83\x04\x86\x03\x84\x01\x83\x03\x84\x1a\x1a"
    b"\x48\xc1\x42\x84\x0e\x83\x04\x84\x05\x84\x01\x83\x03\x84\x1a\x1a\x42\xc6\x43\x84"
    b"\x0e\x83\x04\x84\x05\x84\x01\x83\x03\x84\x1a\x1a\x4c\x85\x0e\x83\x04\x84\x05\x84"
    b"\x01\x83\x03\x84\x1a\x1b\x4a\x85\x0f\x83\x04\x84\x05\x84\x01\x84\x02\x84\x1a\x1c"
    b"\x47\x86\x10\x84\x03\x84\x05\x84\x01\x84\x02\x85\x19\x1d\x44\x88\x10\x87\x00\x84"
    b"\x05\x84\x01\x86\x01\x86\x17\x1e\x8a\x13\x86\x00\x84\x05\x84\x02\x85\x01\x86\x17"
    b"\x20\x87\x15\x85\x01\x83\x05\x83\x03\x85\x02\x85\x17\x21\x40\x01\x41\x3f\x18\x25"
    b"\x40\x3f\x18\x21\x42\x00\x42\x3f\x16\x3f\x3f\x3f\x3f\x3f\x3f"
)


def render_startup_logo():
    pens = (COLOR_BG, graphics.create_pen(255, 175, 31),
            graphics.create_pen(252, 240, 223), graphics.create_pen(108, 72, 23))
    graphics.set_pen(COLOR_BG)
    graphics.clear()
    x = y = 0
    for run in _STARTUP_LOGO:
        width = (run & 63) + 1
        color = run >> 6
        if color:
            graphics.set_pen(pens[color])
            graphics.rectangle(x, y, width, 1)
        x += width
        if x == 128:
            x = 0
            y += 1
    i75.update(graphics)


def render_status():
    """Renders status and progress messages centered on screen."""
    graphics.set_pen(COLOR_BG)
    graphics.clear()

    items = state['status_items']
    if not items:
        i75.update(graphics)
        return

    num_lines = len(items)
    line_h = FONT_H
    gap = 2
    total_h = (num_lines * line_h) + ((num_lines - 1) * gap)
    start_y = max(0, (32 - total_h) // 2)

    for i, item in enumerate(items):
        text_str, pen = item[0], item[1]
        if text_str:
            w = measure_text_custom(text_str)
            x_pos = max(0, (128 - w) // 2)
            y_pos = start_y + (i * (line_h + gap))
            draw_text_custom(text_str, x_pos, y_pos, pen)

    i75.update(graphics)

NP_TOP = 1
_np_key = None
_np_start = 0
_np_lines = []

def get_np_lines(max_w):
    """Wraps title and artist into display lines, using a combined marquee when needed."""
    global _np_key, _np_lines, _np_start
    title = state['title'] or "Unknown Title"
    artist = state['artist'] or "Unknown Artist"
    key = (title, artist, max_w)
    if key == _np_key:
        return _np_lines
    _np_start = time.ticks_ms()

    title_words = [(w, True) for w in title.split(" ") if w]
    artist_words = [(w, False) for w in artist.split(" ") if w]

    def wrap_words(words):
        lines = []
        current_line = []
        current_width = 0
        for item in words:
            word_width = _word(item[0])
            space_width = SPACE_WIDTH if current_line else 0
            if current_line and current_width + space_width + word_width > max_w:
                lines.append(current_line)
                current_line = []
                space_width = 0
                current_width = 0
            current_line.append(item)
            current_width += space_width + word_width
        if current_line:
            lines.append(current_line)
        return lines

    separate_lines = wrap_words(title_words) + wrap_words(artist_words)
    combined_words = title_words + [("-", False)] + artist_words
    combined_lines = wrap_words(combined_words)
    lines = separate_lines
    if len(separate_lines) > NP_ROWS and len(combined_lines) > NP_ROWS:
        lines = combined_lines

    _np_key = key
    _np_lines = lines
    return lines

def draw_cover():
    """Draws the 32x32 cover from the pen buffer, skipping black pixels."""
    i = 0
    for y in range(32):
        for x in range(32):
            p = _cover_pens[i]
            i += 1
            if p != COLOR_BG:
                graphics.set_pen(p)
                graphics.pixel(x, y)

def render_now_playing(position, ticks_ms):
    """Renders Now Playing view: cover art (or a grey placeholder) with the progress bar
    overlaid along its bottom edge, marquee text to the right, and debug errors."""
    graphics.set_pen(COLOR_BG)
    graphics.clear()

    if state['has_valid_cover']:
        draw_cover()
    else:
        graphics.set_pen(COLOR_COVER_PLACEHOLDER)
        graphics.rectangle(0, 0, 32, 32)
    offset_x = 34
    max_w = 128 - offset_x

    lines = get_np_lines(max_w)
    n_lines = len(lines)
    content_h = n_lines * NP_LINE_H
    scrolling = n_lines > NP_ROWS
    v_off = (max(0, time.ticks_diff(ticks_ms, _np_start)) // 240) % content_h if scrolling else 0

    # The text column uses the full panel height, so scrolling lines enter at the very
    # bottom edge and leave at the very top.
    try:
        graphics.set_clip(offset_x, 0, max_w, 32)
    except AttributeError:
        pass

    for li in range(n_lines):
        y = NP_TOP + li * NP_LINE_H - v_off
        if scrolling:
            # Wrap into [-NP_LINE_H, content_h - NP_LINE_H); a second copy one loop
            # further down fills the bottom edge when the content is barely taller
            # than the panel.
            y = (y + NP_LINE_H) % content_h - NP_LINE_H
        copies = 2 if scrolling else 1
        for k in range(copies):
            yy = y + k * content_h
            if yy <= -NP_LINE_H or yy >= 32:
                continue
            cur_x = offset_x
            for word, bright in lines[li]:
                graphics.set_pen(COLOR_TEXT if bright else COLOR_DIM)
                cur_x += _word(word, cur_x, yy) + SPACE_WIDTH

    try:
        graphics.remove_clip()
    except AttributeError:
        pass

    # Progress bar overlaid on the art: 2px tall, inset 1px from the bottom and sides.
    # Nothing is drawn when the duration is unknown (e.g. a stream).
    dur = state['duration']
    if dur > 0:
        bar_x, bar_w, bar_h = 1, 30, 2
        bar_y = 32 - 1 - bar_h
        fill_w = int(bar_w * min(1.0, max(0.0, position / dur)))

        graphics.set_pen(COLOR_BAR_BG)
        graphics.rectangle(bar_x, bar_y, bar_w, bar_h)

        if fill_w > 0:
            graphics.set_pen(COLOR_BAR_FG)
            graphics.rectangle(bar_x, bar_y, fill_w, bar_h)

    if not state['has_valid_cover'] and state['cover_error'] and not state['cover_loading']:
        graphics.set_pen(COLOR_BG)
        graphics.rectangle(offset_x, 31 - FONT_H, max_w, FONT_H + 1)
        draw_text_custom(state['cover_error'], offset_x, 32 - FONT_H, COLOR_ERR)

    i75.update(graphics)

class LyricStore:
    """Fixed-capacity wrapped lyrics, allocated once at boot so loading a track doesn't
    fragment the heap. Lyric i is display lines first[i] .. first[i + 1] - 1."""

    def __init__(self, max_lyrics, max_lines):
        # Not array(t, bytes(n)): that's n raw bytes, not n items
        self.times = array('f', [0] * max_lyrics)
        self.first = array('H', [0] * max_lyrics)
        self.text = [None] * max_lines
        self.owner = array('H', [0] * max_lines)  # Lyric index of each display line
        self.x = array('B', [0] * max_lines)      # Centred x of each display line
        self.count = 0
        self.lines = 0

    def clear(self):
        for i in range(self.lines):
            self.text[i] = None
        self.count = 0
        self.lines = 0

    def add(self, ts, text):
        """Wraps and appends one lyric; False if the store is full."""
        wrapped = wrap_text_custom(plain_text(text), max_w=128) or [""]
        if self.count >= len(self.times) or self.lines + len(wrapped) > len(self.text):
            return False
        i = self.count
        self.times[i] = ts
        self.first[i] = self.lines
        for line in wrapped:
            n = self.lines
            self.text[n] = line
            self.owner[n] = i
            self.x[n] = max(0, (128 - measure_text_custom(line)) // 2)
            self.lines += 1
        self.count += 1
        return True

    def line_count(self, i):
        end = self.first[i + 1] if i + 1 < self.count else self.lines
        return end - self.first[i]

    def index_at(self, pos):
        """Index of the last lyric starting at or before pos, or -1."""
        idx = -1
        times = self.times
        for i in range(self.count):
            if times[i] <= pos:
                idx = i
            else:
                break
        return idx

lyric_store = LyricStore(MAX_LYRICS, MAX_LINES)

def get_target_y(line_idx, active_lyric_idx):
    """Y pixel coordinate of display line line_idx when active_lyric_idx is current."""
    store = lyric_store
    first = store.first[active_lyric_idx]
    # Keep the previous line visible above the active lyric when it leaves room for one after
    target_slot = 1 if store.line_count(active_lyric_idx) <= LYRIC_ROWS - 2 else 0
    lyric_offset = store.owner[line_idx] - active_lyric_idx + target_slot
    return LYRIC_TOP + (line_idx - first + target_slot) * LYRIC_PITCH + lyric_offset * LYRIC_GAP

def render_lyric_state(active_lyric_idx, pos, dur, ticks_ms):
    """Renders static lyric frame with progress border."""
    graphics.set_pen(COLOR_BG)
    graphics.clear()

    draw_lyric_progress(pos, dur, ticks_ms)

    s = lyric_store
    if 0 <= active_lyric_idx < s.count:
        first_active = s.first[active_lyric_idx]
        for i in range(max(0, first_active - 3), min(s.lines, first_active + LYRIC_ROWS + 2)):
            text_str = s.text[i]
            if not text_str:
                continue
            y_pos = get_target_y(i, active_lyric_idx)
            if 0 <= y_pos <= LYRIC_MAX_Y:
                pen = COLOR_TEXT if s.owner[i] == active_lyric_idx else COLOR_DIM
                draw_text_custom(text_str, s.x[i], y_pos, pen)

    i75.update(graphics)

async def async_animate_lyric_transition(old_lyric_idx, new_lyric_idx, pos, dur, steps=8, step_delay_ms=22):
    """Performs smooth non-blocking scroll transition between lyric states."""
    s = lyric_store
    if old_lyric_idx >= s.count or new_lyric_idx >= s.count:
        return

    old_first = s.first[old_lyric_idx]
    new_first = s.first[new_lyric_idx]

    if abs(new_first - old_first) > 3:
        render_lyric_state(new_lyric_idx, pos, dur, time.ticks_ms())
        return

    start_idx = max(0, min(old_first, new_first) - 3)
    end_idx = min(s.lines, max(old_first, new_first) + LYRIC_ROWS + 2)

    for step in range(1, steps + 1):
        # The track manager may swap the store out while we sleep
        if state['mode'] != 'LYRICS':
            return
        t = step / steps
        now_ticks = time.ticks_ms()
        graphics.set_pen(COLOR_BG)
        graphics.clear()

        draw_lyric_progress(pos, dur, now_ticks)

        active_for_color = old_lyric_idx if t < 0.5 else new_lyric_idx

        for i in range(start_idx, end_idx):
            text_str = s.text[i]
            if not text_str:
                continue

            old_y = get_target_y(i, old_lyric_idx)
            new_y = get_target_y(i, new_lyric_idx)
            curr_y = old_y + t * (new_y - old_y)

            # Lines fully on screen at either end slide in or out across the panel edge
            if (0 <= old_y <= LYRIC_MAX_Y or 0 <= new_y <= LYRIC_MAX_Y) and -FONT_H < curr_y < 32:
                pen = COLOR_TEXT if s.owner[i] == active_for_color else COLOR_DIM
                draw_text_custom(text_str, s.x[i], int(curr_y), pen)

        i75.update(graphics)
        await asyncio.sleep_ms(step_delay_ms)

async def display_task(splash_start):
    """Main rendering loop executing asynchronously at ~50 FPS."""
    while True:
        ota.heartbeat()
        mode = state['mode']
        now_ticks = time.ticks_ms()

        if state['is_playing']:
            elapsed = time.ticks_diff(now_ticks, state['last_poll_ticks']) / 1000.0 if state['last_poll_ticks'] else 0.0
            pos = state['server_pos'] + elapsed + 0.3  # Lead timing offset
        else:
            pos = state['server_pos']

        dur = state['duration']

        global _blank_drawn, _blank_since
        # Backstop if LMS never reports the stop at end of playlist
        finished = dur > 0 and pos > dur + 3
        if splash_start is not None:
            elapsed = time.ticks_diff(now_ticks, splash_start)
            if elapsed < STARTUP_LOGO_MS or (state['song_key'] is None and elapsed < STARTUP_TIMEOUT_MS):
                await asyncio.sleep_ms(100)
                continue
            splash_start = None
            if mode == 'BLANK' or not state['is_playing'] or finished:
                render_blank()
                _blank_drawn = True
        if mode == 'BLANK' or not state['is_playing'] or finished:
            # Hold the last frame through short gaps (e.g. between radio programmes,
            # where LMS briefly reports no title or the old programme overruns) rather
            # than flashing black.
            if _blank_since is None:
                _blank_since = now_ticks
            if not _blank_drawn and time.ticks_diff(now_ticks, _blank_since) >= BLANK_DELAY_MS:
                render_blank()
                _blank_drawn = True
            await asyncio.sleep_ms(100)
            continue
        _blank_drawn = False
        _blank_since = None

        if mode == 'STATUS':
            render_status()
        elif mode == 'NOW_PLAYING':
            render_now_playing(pos, now_ticks)
        elif mode == 'LYRICS' and lyric_store.count:
            target_idx = lyric_store.index_at(pos)
            active = state['active_lyric_idx']

            if target_idx != active and target_idx != -1:
                if active != -1:
                    await async_animate_lyric_transition(active, target_idx, pos, dur)
                else:
                    render_lyric_state(target_idx, pos, dur, now_ticks)
                if state['mode'] == 'LYRICS':
                    state['active_lyric_idx'] = target_idx
            elif active != -1:
                render_lyric_state(active, pos, dur, now_ticks)

        await asyncio.sleep_ms(20)

async def track_manager_task():
    """Handles track change events, checks for cached track data on resume, or fetches art/lyrics."""
    while True:
        await track_changed_event.wait()
        track_changed_event.clear()

        try:
            artist = state['artist']
            title = state['title']

            if not state['is_playing'] or not artist or not title:
                state['mode'] = 'BLANK'
                if not state['is_playing']:
                    print("Display decision: BLANK (player is not playing)")
                else:
                    print("Display decision: BLANK (missing {}{})".format(
                        "artist" if not artist else "",
                        " and title" if not title and not artist else ("title" if not title else "")))
                continue

            current_key = current_track_key()

            if state['loaded_track_key'] == current_key and state['loaded_track_key'] is not None:
                state['active_lyric_idx'] = -1
                if lyric_store.count:
                    state['mode'] = 'LYRICS'
                    print("Display decision: LYRICS (resuming cached track: {})".format(title))
                else:
                    state['mode'] = 'NOW_PLAYING'
                    print("Display decision: NOW_PLAYING (resuming cached track: {})".format(title))
                continue

            state['status_items'] = [
                ("Fetching lyrics...", COLOR_TEXT),
                (title, COLOR_DIM), (artist, COLOR_DIM)
            ]
            state['mode'] = 'STATUS'
            state['active_lyric_idx'] = -1

            state['has_valid_cover'] = False
            state['loaded_track_key'] = None
            lyric_store.clear()
            gc.collect()

            print("Display decision: STATUS (fetching lyrics for {} - {})".format(artist, title))
            found = await async_get_lyrics(artist, title)
            if found is None and current_track_key() == current_key:
                print("Lyrics fetch failed; retrying once")
                await asyncio.sleep(1)
                found = await async_get_lyrics(artist, title)

            if current_track_key() != current_key:
                print("Track changed during fetch; discarding result")
                lyric_store.clear()
                continue

            lyrics_failed = found is None
            if found:
                state['active_lyric_idx'] = -1
                state['loaded_track_key'] = current_key
                state['mode'] = 'LYRICS'
                print("Display decision: LYRICS ({} synced lines found)".format(found))
            else:
                lyric_store.clear()
                # No lyrics found: fallback to Now Playing view and download cover art
                print("Display decision: NOW_PLAYING ({}; fetching cover for {})".format(
                    "lyrics fetch failed" if lyrics_failed else "no synced lyrics", title))
                gc.collect()
                state['mode'] = 'NOW_PLAYING'
                await async_download_cover()

                # A failed fetch is not cached, so a resume of this track retries
                state['loaded_track_key'] = None if lyrics_failed else current_key
                gc.collect()
                print("Cover result: {} (free heap {} B)".format(
                    "available" if state['has_valid_cover'] else state['cover_error'] or "unavailable",
                    gc.mem_free()))
        except Exception as e:
            print("Track manager loop error:", e)
        finally:
            gc.collect()

CRASH_LOG = "crash.log"  # Read back with tools/ota_push.py --status

def log_crash(where, exc):
    """Appends a traceback to CRASH_LOG (restarted past 4 KB); never raises."""
    try:
        try:
            if os.stat(CRASH_LOG)[6] > 4096:
                os.remove(CRASH_LOG)
        except OSError:
            pass
        with open(CRASH_LOG, "a") as f:
            f.write("--- {} at uptime {} s, free {} B\n".format(
                where, time.ticks_ms() // 1000, gc.mem_free()))
            sys.print_exception(exc, f)
    except Exception:
        pass

def _task_exception(loop, context):
    # A task that dies silently leaves the display frozen; record it
    exc = context.get("exception")
    if exc is not None:
        log_crash("task", exc)
    loop.default_exception_handler(loop, context)

async def main():
    gc.collect()
    print("Starting Songboard...")
    asyncio.get_event_loop().set_exception_handler(_task_exception)

    render_startup_logo()
    splash_start = time.ticks_ms()
    ensure_wifi(timeout=10)
    asyncio.create_task(display_task(splash_start))
    asyncio.create_task(player_events_task())
    asyncio.create_task(track_manager_task())
    await ota.serve()

    while True:
        await asyncio.sleep(10)

def run():
    """Entry point used by main.py, which reboots if this raises."""
    try:
        asyncio.run(main())
    except Exception as e:
        log_crash("main", e)
        raise

if __name__ == "__main__":
    try:
        run()
    except KeyboardInterrupt:
        print("Stopped by user.")
