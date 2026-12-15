# Install Songboard

## Connect the display

Mount the two 64×32 HUB75 panels side by side. Connect the Interstate 75 W’s output to the first panel’s input, then connect its output to the second panel’s input. Follow the board and panel documentation for the orientation of the connectors and the 5 V power supply. Check the combined panel current rating before choosing the supply. [Pimoroni Interstate 75 firmware and hardware resources](https://github.com/pimoroni/interstate75)

This setup targets the Interstate 75 W **Pico W / RP2040** board. Its boot drive is named `RPI-RP2`. The RP2350 version uses a different firmware image and hasn’t been validated with Songboard.

## Set up from Trill

You need Chrome or Edge on a computer, with Trill opened over HTTPS or at `localhost` on the computer running Trill. Browsers only allow USB access on secure pages.

1. Sign in to Trill as an administrator, open **Settings → Devices**, and choose **Set up a Songboard**.
2. Plug the board in. For a brand-new board choose **New board**. For a board that already runs MicroPython choose **Connect** and pick it: Trill restarts it ready for installing.
3. The board shows up as a USB drive called `RPI-RP2` (on a new board that doesn’t, hold BOOT while tapping RST). Choose **Install** and pick that drive. Trill writes the Songboard image to it, Pimoroni’s MicroPython with Songboard already on it, and the board restarts by itself. You can also download `songboard.uf2` from the same screen and drag it onto the drive.
4. Pick the board once more if the browser asks. Name the board, choose its player, and enter your Wi-Fi network and password. The board needs a 2.4 GHz network. Choose **Finish**. Trill checks the board can join Wi-Fi and reach Trill, writes its settings and a new OTA key, and restarts it. The Wi-Fi password goes from the browser to the board over USB, and Trill doesn’t keep it.

Connecting a board that already has Songboard goes straight to its settings, with **Reinstall Songboard** for a fresh copy. Nothing needs drivers or udev rules: the drive is an ordinary USB drive and the board’s serial port is an ordinary serial port.

The board checks in with Trill when it starts and every hour after that. Trill confirms it holds its key, then follows it if its IP address changes, so you don’t need a DHCP reservation.

### The image

`uv run tools/build_image.py` builds two files in `dist`, with `app.py` and `ota.py` precompiled. `songboard-fs.uf2` holds only Songboard’s files, laid out for Pimoroni’s MicroPython v0.0.5, and is what each release publishes. Trill downloads Pimoroni’s firmware from Pimoroni and this file from the latest release, and flashes both, so this project never redistributes Pimoroni’s binary. `songboard.uf2` is both together: to use a local build, put it at `songboard/songboard.uf2` in Trill’s data folder.

## Command-line installer

```sh
pipx install mpremote
python3 tools/install.py
```

1. Enter a plain HTTP Trill address reachable from the board. The default port is 9000.
2. Pick a player by name from the numbered list, or enter its ID. Turn on the player if it isn’t listed.
3. Enter the Pico W’s Wi-Fi network name and password. The password prompt hides input.
4. Hold BOOTSEL while tapping RST, then follow the prompt to flash the board. The wizard installs Songboard over serial after the board restarts.
5. Note the board’s IP and the path to its per-board OTA key. The default key location is `~/.config/songboard/<board-ip>.key`.

The wizard downloads the regular RP2040 Pico W image from a pinned Pimoroni release. Use `--uf2 path/to/firmware.uf2` for a local copy. Use `--skip-flash` if the board already runs compatible Pimoroni MicroPython, `--boot-volume` for a custom mount point, or `--port` if automatic serial selection is ambiguous. [Pimoroni Interstate 75 firmware v0.0.5](https://github.com/pimoroni/interstate75/releases/tag/v0.0.5)

## Recover or reconfigure

If USB detection fails, try a data-capable cable and close other serial applications. Run `mpremote devs` to list serial ports, then pass the matching port to the installer. If the panels stay dark, check power and cable direction, bring the linked player online and start a track, then check OTA status.

For an older display with the Trill address and player set in code, run this wizard once over USB to migrate to device configuration. Re-running the wizard sets a new OTA key and restores the player selected in the wizard. In Trill, forget the old registration and add the board again with the new key.

See [OTA updates](updates.md) for recovering from an interrupted update.
