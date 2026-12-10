![Songboard, a Trill project](branding/songboard.svg)

Songboard is a 128×32 LED display for [Trill](https://github.com/TrillPlayer/trill). It follows one player and scrolls synced lyrics as the song plays. When lyrics are unavailable, it shows cover art and now playing information.

## Get started

You’ll need a **Pimoroni Interstate 75 W with a Pico W (RP2040)**, two 64×32 HUB75 panels, a USB data cable, and a running Trill server that the board can reach over your local network.

Install Python 3.9 or later and [mpremote](https://docs.micropython.org/en/latest/reference/mpremote.html). From this checkout, run:

```sh
python3 tools/install.py
```

The installer asks for your Trill address, player, and Wi-Fi details. It guides you through BOOTSEL, flashes Pimoroni’s MicroPython firmware, and puts Songboard on the board.

- [Installation and recovery](docs/install.md)
- [OTA updates and Trill device management](docs/updates.md)
- [Firmware architecture and hardware constraints](AGENTS.md)
