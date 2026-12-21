# AGENTS.md

Songboard is a MicroPython app for a Pimoroni Interstate 75 W (Pico W + HUB75) driving two panels as a single 128x32 display. It shows the state of one Trill player (`PLAYER_MAC`).

## Files
- `main.py`: stable launcher. Rolls back a failed OTA update, runs `app.run()`, and resets if the app crashes. OTA refuses to replace it, so keep it tiny and change it only over USB.
- `app.py`: the whole app (asyncio tasks: `player_events_task`, `track_manager_task`, `display_task`).
- `ota.py`: authenticated push-OTA HTTP server (port 8080) and update confirmation.
- `tools/ota_push.py`: host-side (CPython) OTA client. Not needed on the device.
- `urllib.py`: minimal `quote`/`unquote` (no stdlib urllib on MicroPython). Not used by `app.py` any more; harmless to keep.
- Trill serves these endpoints over plain HTTP/1.0 from `src/board.rs` (`API_HOST:API_PORT`, configured at install time).
  - `GET /board/<mac>/events`: one long response, a line per player change and at least every 5 s: `mode<TAB>position<TAB>duration<TAB>song key<TAB>title<TAB>artist` (mode play/pause/stop; seconds; for radio the position is into the current song). A new song key means fetch lyrics and cover again.
  - `GET /board/<mac>/lyrics`: the current song's synced lyrics as TSV `seconds<TAB>text` (404 if none). Includes songs heard on radio.
  - `GET /board/<mac>/cover?size=32&dim=<0-100>`: current cover as raw RGB888 (`size*size*3` bytes), square-cropped, dimmed, transparency onto black. Works for radio/podcast art too.
- `boot.py`: Wi-Fi bootstrap, provides `ensure_wifi()`.
- `tests/test_text.py`: host tests for text conversion and layout, with stub hardware modules.
- `tools/build_image.py` (run with `uv run`): builds `dist/songboard-fs.uf2`, `dist/app.mpy` and `dist/ota.mpy` (all three published in each release; Trill offers an Update button when a board's modules differ from the latest release; never publish Pimoroni's binary) and the local-only `dist/songboard.uf2`, Pimoroni's MicroPython UF2 plus a littlefs image (VfsLfs2, 4 KB blocks, progsize 256) holding `boot.py`, `main.py`, `app.mpy` and `ota.mpy`, at the filesystem address read from the firmware's binary info. Trill's Settings → Devices writes it to the RPI-RP2 drive (File System Access API, no WebUSB or udev rules), then writes `secrets.py` and `device_config.py` over Web Serial (`web/songboard-install.js` in Trill). `main.py` waits at the REPL until both exist. In a combined UF2 the filesystem blocks must come first: with MicroPython first, the RP2040 boot ROM restarts before the filesystem is written (seen on real hardware 2026-12-15). Filesystem blocks are written whole, blank pages included.
- `ota.py` also reports the board's hardware ID (`machine.unique_id()`) in its status and checks in with `GET /board/songboard/<id>/hello` at boot and hourly; Trill proves the key with a signed `/check` before updating the board's address.
- `tools/install.py`: host-side USB installer (fallback without Web Serial). Generates gitignored `secrets.py` (Wi-Fi and OTA key) and `device_config.py` (Trill address and initial player). Do not log secrets.
- `songboard.json` (gitignored): linked-player override set by Trill over authenticated OTA.

## OTA updates
- First install is over USB with `python3 tools/install.py`. See [the installation guide](docs/install.md).
- After that: `python3 tools/ota_push.py <device-ip>`. It uploads only changed files (default `app.py ota.py boot.py`), commits, and waits for the device to confirm. `--status` and `--reset` are also available. Use `--build-dir` to prepare compiled artifacts for Trill.
- Modules are pushed precompiled as `.mpy` (`main.py`, `boot.py` and `secrets.py` stay source). The tool runs `mpy-cross` via `uvx`, pinned to the device's reported MicroPython version, checks the `.mpy` version against the device, and deletes the `.py` twin, which MicroPython would otherwise import first. Uploading `.py` files over USB (e.g. MicroPico "upload project") shadows the `.mpy` again; that's harmless, but you lose the RAM saving until the next push. `--no-compile` pushes sources.
- Requests are signed with HMAC-SHA256 over a single-use nonce. Files are staged as `<name>.new` (or `<name>.del` for removals) and applied on commit; the old versions are kept as `<name>.bak`.
- The device confirms an update after it has run for 30 s with the OTA server listening and `display_task` calling `ota.heartbeat()`. If that doesn't happen within 3 boots (crashes reset the board), `main.py` restores the `.bak` files. A hung board needs a power cycle to count as a boot.
- Don't remove `ota.heartbeat()` from `display_task` or the `ota.serve()` call from `main()`, or every update will roll back.

## Behaviour
- Modes (`state['mode']`): `BLANK` (not playing), `STATUS` (fetch progress), `LYRICS`, `NOW_PLAYING`.
- Lyrics are preferred (TSV `seconds<TAB>text` streamed from the API). If none are found, fall back to Now Playing: 32x32 cover art, marquee title/artist, progress bar. If the cover fails, `cover_error` is shown instead of the bar.
- Playback position is interpolated from the last event line (`server_pos` + elapsed ticks).
- Player changes come from the events stream; `apply_event` updates `state` and sets `track_changed_event`, which wakes `track_manager_task`. If no line arrives for `EVENTS_TIMEOUT` the connection is dropped and reopened.

## RAM constraints (critical)
- Pico W has very little free heap. Call `gc.collect()` before and after network fetches.
- Trill decodes, resizes, and dims cover art. The device copies the raw pixels.
- Long-lived buffers are allocated once at import, before the heap fragments: `lyric_store` (`LyricStore`, capacity `MAX_LYRICS`/`MAX_LINES`, longer songs truncate), `_cover_rgb` and `_cover_pens`. Reuse them; don't replace them per track.
- Preallocate arrays with `array(t, [0] * n)`. `array(t, bytes(n))` is n raw bytes, not n items.
- Lyrics are stream-parsed line by line from the socket straight into `lyric_store`, wrapped as they arrive; never read the whole body into memory.
- The cover is only downloaded when there are no lyrics. It must be exactly `COVER_PIXELS * 3` bytes.
- All fetches go through `http_get()`: plain HTTP/1.0 to `API_HOST:API_PORT` (no chunked encoding, no TLS; TLS needs ~17 KB of contiguous heap).
- Avoid per-frame allocations in render paths. `BLANK` is drawn once, not every frame.
- Reuse cached lyrics/art if the same track resumes (`loaded_track_key`).

## Conventions
- Never block the event loop: use `await asyncio.sleep*`, not `time.sleep` (note `ensure_wifi` does block briefly).
- Hardware code (`interstate75`, `pngdec`, `uasyncio`, `machine`) is only testable on-device. `ota.py` and the launcher can be exercised on the host with stub `machine`/`uasyncio` modules.
- Wrapped lyric lines carry a precomputed centred x (`lyric_store.x`), so render paths don't re-measure them.
- All incoming text goes through `plain_text()` once, before it is measured, wrapped or stored: titles and artists in `apply_event`, lyrics in `LyricStore.add`. It returns only ASCII and `_EXTRA_GLYPHS`, so widths always match what is drawn. Accented Latin letters become plain ones ("Božičević" shows as "Bozicevic", ß as "ss"), because `bitmap6` letters are five rows tall and accents at that size are unreadable. Scripts without a Latin form show one "?" per character. Run `python3 -m unittest discover tests` after changing it.
- Custom text spacing: always use `measure_text_custom` / `draw_text_custom` / `wrap_text_custom` (space width `SPACE_WIDTH`), not `graphics.text` directly.
- The board follows the player Trill has it set to, via `/board/songboard/<id>/…` (Trill keeps the player in `songboards.json`). Its status reports `"songboard": {"follows": "trill"}`. If Trill answers 404, it falls back to `/board/<mac>/…` for `songboard.json` or `DEFAULT_PLAYER`. MicroPython lacks some CPython str methods (`isalnum`, `endswith` with a tuple): both crashed real boards.
