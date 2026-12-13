# Update Songboard

## Command line

Run the updater from the Songboard checkout you want to install. It compares file hashes, uploads changed firmware, restarts the board, and waits for it to confirm the update.

```sh
python3 tools/ota_push.py BOARD_IP --status
python3 tools/ota_push.py BOARD_IP
```

The updater uses [uvx](https://docs.astral.sh/uv/guides/tools/) to run the MicroPython compiler matching the device. Supply a local compiler with `--mpy-cross` or use `--no-compile` to send Python sources. The updater reads the OTA key saved by the USB installer. If the board’s IP changed or you chose a non-default key path, use `--key-file FILE`.

Pass file names after the address to update specific modules. A normal update leaves the board’s Wi-Fi, Trill address, and linked player in place. Initial installation and launcher recovery use USB.

## In Trill

Boards set up from Trill appear in **Settings → Devices → Songboards** straight away. To add a board set up with the command-line installer, open **Add a board set up with the command-line installer** and enter its private IPv4 address and OTA key. Current firmware reports its hardware ID and linked player, and checks in with Trill at startup and hourly, so Trill follows it when its IP address changes. For older firmware, select the player already configured on the board when you add it, and use a DHCP reservation so its address stays the same.

Choose a player and select **Apply** to change the linked player on current firmware. A board can also be restarted or removed from the Trill list. To prepare update files for Trill:

```sh
python3 tools/ota_push.py BOARD_IP --build-dir dist
```

In the board’s row select **Install update** and pick `app.mpy` or `ota.mpy` from `dist`. Trill checks the board’s bytecode format and waits for confirmation. Use the command-line updater for a release that changes several modules together.

## Check a failed update

The board confirms after 30 seconds of healthy display and OTA activity. The launcher restores its previous files after three failed boots. If the board hangs, cycle its power to let the launcher count the attempt.

Use `--status` to see OTA status, available heap, the last reset cause, and any crash log. If an upload was interrupted and status still shows staged files, run `--reset` to clear the uncommitted upload, then retry. If the board stays unreachable, use the [USB installer](install.md).
