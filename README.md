![Songboard, a Trill project](branding/songboard.svg)

Songboard is a 128×32 LED display for [Trill](https://github.com/TrillPlayer/trill). It follows one player and scrolls synced lyrics as the song plays. When lyrics are unavailable, it shows cover art and now playing information.

## Get started

You’ll need a **Pimoroni Interstate 75 W with a Pico W (RP2040)**, two 64×32 HUB75 panels, a USB data cable, and a running Trill server that the board can reach over your local network.

Plug the board into a computer, open Trill in Chrome or Edge, and go to **Settings → Devices → Set up a Songboard**. Trill flashes MicroPython and Songboard over USB, even onto a blank board, and links it to the player you choose. You only type your Wi-Fi details.

Without a supported browser, use the [command-line installer](docs/install.md#command-line-installer).

- [Installation and recovery](docs/install.md)
- [OTA updates and Trill device management](docs/updates.md)
- [Firmware architecture and hardware constraints](AGENTS.md)

## Licence

Songboard is licensed under the [Apache License 2.0](LICENSE). Releases publish only Songboard’s own files: `songboard-fs.uf2`, plus `app.mpy` and `ota.mpy`, which Trill uses to offer updates to boards already installed. Trill downloads Pimoroni’s MicroPython firmware from [Pimoroni’s releases](https://github.com/pimoroni/interstate75/releases) under its own terms.
