#!/usr/bin/env python3
"""Flash and configure a Songboard over USB."""
import argparse
import getpass
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
RELEASE = "v0.0.5"
UF2 = f"i75w_rp2040-{RELEASE}-micropython.uf2"
DOWNLOAD = f"https://github.com/pimoroni/interstate75/releases/download/{RELEASE}/{UF2}"
FIRMWARE = ("boot.py", "main.py", "ota.py", "app.py")
COLOUR = sys.stdout.isatty() and "NO_COLOR" not in os.environ


def heading(number, title):
    label = f"{number}  {title}"
    print(f"\n\033[1;36m{label}\033[0m" if COLOUR else f"\n{label}")


def trill_players(address):
    url = urlsplit(address if "://" in address else f"http://{address}")
    if url.scheme != "http" or not url.hostname or url.username or url.path not in ("", "/") or url.query or url.fragment:
        raise ValueError("Enter a local HTTP Trill address such as http://trill.local:9000.")
    if ":" in url.hostname:
        raise ValueError("Enter a hostname or IPv4 address for the Pico W.")
    host, port = url.hostname, url.port or 9000
    request = Request(f"http://{host}:{port}/jsonrpc.js", json.dumps({
        "id": 1, "method": "slim.request", "params": ["", ["players", 0, 1000]],
    }).encode(), {"Content-Type": "application/json"})
    with urlopen(request, timeout=8) as response:
        rows = json.load(response)["result"].get("players_loop", [])
    return host, port, rows


def choose_player():
    while True:
        try:
            host, port, players = trill_players(input("Trill address [trill.local:9000] ").strip() or "trill.local:9000")
            break
        except (OSError, ValueError, KeyError) as error:
            print(f"Couldn't list players. {error}")
    for number, player in enumerate(players, 1):
        print(f"  {number:>2}  {player.get('name') or player['playerid']}   ({player['playerid']})")
    while True:
        choice = input("Player number or ID ").strip()
        if choice.isdecimal() and 1 <= int(choice) <= len(players):
            choice = players[int(choice) - 1]["playerid"]
        if re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", choice):
            return host, port, choice
        print("Enter a listed number or a player ID.")


def boot_volume():
    return next((p for p in (
        Path("/Volumes/RPI-RP2"), Path("/media") / getpass.getuser() / "RPI-RP2",
        Path("/run/media") / getpass.getuser() / "RPI-RP2", Path("/media/RPI-RP2"),
        *(Path(f"{letter}:/") for letter in "DEFGHIJKLMNOPQRSTUVWXYZ" if os.name == "nt"),
    ) if (p / "INFO_UF2.TXT").is_file()), None)


def flash(args, temp):
    print("For the Pico W (RP2040) Interstate 75 W only.")
    image = args.uf2
    if image is None:
        image = temp / UF2
        print(f"Downloading Pimoroni firmware {RELEASE}…")
        with urlopen(DOWNLOAD, timeout=60) as source, image.open("wb") as destination:
            shutil.copyfileobj(source, destination)
    with image.open("rb") as data:
        if data.read(8) != bytes.fromhex("5546320a57515d9e"):
            raise ValueError("That file does not start with a UF2 header.")
    input("Hold BOOTSEL while tapping RST, then press Enter when RPI-RP2 appears. ")
    volume = args.boot_volume or boot_volume()
    if volume is None:
        volume = Path(input("Path to the mounted RPI-RP2 drive ").strip()).expanduser()
    info = volume / "INFO_UF2.TXT"
    if not info.is_file() or not re.search(r"\bRP2\b", info.read_text(errors="replace")):
        raise ValueError("The selected drive does not identify itself as an RP2040 bootloader.")
    shutil.copyfile(image, volume / image.name)
    print("Firmware copied. Waiting for the board to restart…")
    time.sleep(4)


def setup(args):
    if not shutil.which("mpremote"):
        raise ValueError("Install mpremote first, for example with pipx install mpremote.")
    print("♪  Songboard setup")
    heading("01", "Connect to Trill")
    host, port, player = choose_player()
    heading("02", "Connect to Wi-Fi")
    ssid = input("Wi-Fi network name ").strip()
    while not ssid:
        ssid = input("Wi-Fi network name ").strip()
    password = getpass.getpass("Wi-Fi password ")
    key = os.urandom(32).hex()

    key_dir = Path.home() / ".config" / "songboard"
    requested_key = args.key_file.expanduser() if args.key_file else None
    if requested_key is not None and requested_key.exists():
        raise ValueError("The chosen key file already exists. Choose a new path.")

    with tempfile.TemporaryDirectory(prefix="songboard-") as directory:
        temp = Path(directory)
        if not args.skip_flash:
            heading("03", "Flash the Interstate 75 W")
            flash(args, temp)
        heading("04", "Install Songboard")
        secrets_file = temp / "secrets.py"
        secrets_file.write_text(f"WIFI_SSID = {ssid!r}\nWIFI_PASSWORD = {password!r}\nOTA_KEY = {key!r}\n", encoding="utf-8")
        config = temp / "device_config.py"
        config.write_text(f"API_HOST = {host!r}\nAPI_PORT = {port}\nDEFAULT_PLAYER = {player!r}\n", encoding="utf-8")
        command = ["mpremote", "connect", args.port]
        cleanup = "import os\nfor f in os.listdir():\n if f in ('songboard.json', 'ota_state.json') or f.endswith(('.new', '.del')):\n  os.remove(f)"
        connect_wifi = "import boot; boot.ensure_wifi(timeout=10); print('SONGBOARD_IP=' + boot.wlan.ifconfig()[0])"
        folder = requested_key.parent if requested_key else key_dir
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        if requested_key:
            descriptor = os.open(requested_key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            key_file = requested_key
        else:
            descriptor, key_path = tempfile.mkstemp(prefix="setup-", suffix=".key", dir=folder)
            key_file = Path(key_path)
        with os.fdopen(descriptor, "w", encoding="ascii") as output:
            output.write(key + "\n")
        print(f"OTA key saved to {key_file}")
        result = subprocess.run([
            *command, "exec", "from interstate75 import Interstate75", "+", "fs", "cp",
            str(config), str(secrets_file), *(str(ROOT / name) for name in FIRMWARE), ":",
            "+", "exec", cleanup,
            "+", "exec", connect_wifi, "+", "reset",
        ], check=True, capture_output=True, text=True, timeout=60)
        match = re.search(r"SONGBOARD_IP=([\d.]+)", result.stdout)
        ip = match.group(1) if match and match.group(1) != "0.0.0.0" else None

    if ip:
        if not requested_key:
            target = key_dir / f"{ip}.key"
            os.replace(key_file, target)
            key_file = target
        print(f"\nSongboard connected at {ip}. Linked player {player}.")
        print(f"OTA key saved to {key_file}")
        for _ in range(5):
            try:
                with urlopen(f"http://{ip}:8080/", timeout=2) as response:
                    status = json.load(response)
                if status.get("songboard", {}).get("player") == player:
                    print("Songboard reported the selected player and is ready for OTA updates.")
                    break
            except (OSError, ValueError):
                time.sleep(1)
        else:
            print(f"Couldn't verify OTA over the network. Check with python3 tools/ota_push.py {ip} --status")
    else:
        print(f"\nFirmware installed, but Wi-Fi didn't connect. OTA key saved to {key_file}")
        raise ValueError("Check the Wi-Fi credentials and run setup again with --skip-flash.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", default="auto", help="mpremote serial port (default: auto-detect)")
    parser.add_argument("--uf2", type=Path, help="use a local Pico W Pimoroni UF2")
    parser.add_argument("--boot-volume", type=Path, help="mounted RPI-RP2 drive")
    parser.add_argument("--skip-flash", action="store_true", help="use the installed Pimoroni firmware")
    parser.add_argument("--key-file", type=Path, help="save the generated OTA key to this file")
    try:
        setup(parser.parse_args())
    except subprocess.CalledProcessError:
        sys.exit("USB setup failed. Check the data cable and mpremote port, then retry.")
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        sys.exit(str(error))
    except (KeyboardInterrupt, EOFError):
        sys.exit("\nSetup cancelled.")


if __name__ == "__main__":
    main()
