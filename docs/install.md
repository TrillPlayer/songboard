# Install Songboard

## Connect the display

Mount the two 64×32 HUB75 panels side by side. Connect the Interstate 75 W’s output to the first panel’s input, then connect its output to the second panel’s input. Follow the board and panel documentation for the orientation of the connectors and the 5 V power supply. Check the combined panel current rating before choosing the supply. [Pimoroni Interstate 75 firmware and hardware resources](https://github.com/pimoroni/interstate75)

This setup targets the Interstate 75 W **Pico W / RP2040** board. Its boot drive is named `RPI-RP2`. The RP2350 version uses a different firmware image and hasn’t been validated with Songboard.

## Run the USB wizard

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
