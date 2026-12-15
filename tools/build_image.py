#!/usr/bin/env python3
# /// script
# requires-python = ">=3.9"
# dependencies = ["littlefs-python>=0.12"]
# ///
"""Build the Songboard filesystem image, and a full image for local use.

dist/songboard-fs.uf2 holds only Songboard's own files, on a filesystem laid
out for Pimoroni's MicroPython release below. It's what we publish: Trill
downloads Pimoroni's firmware from Pimoroni and adds this to it, so we never
redistribute their binary. dist/songboard.uf2 is both together, for flashing
from a local build (copy it to `songboard/` in Trill's data folder).

Trill then writes the board's own settings (Wi-Fi, Trill address, player,
OTA key). Run it with uv:

    uv run tools/build_image.py
"""
import argparse
import struct
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.request import urlopen

import littlefs

ROOT = Path(__file__).resolve().parents[1]
RELEASE = "v0.0.5"
UF2 = f"i75w_rp2040-{RELEASE}-micropython.uf2"
DOWNLOAD = f"https://github.com/pimoroni/interstate75/releases/download/{RELEASE}/{UF2}"
# The Pimoroni build is a MicroPython 1.25 preview; .mpy v6.3 covers 1.23 to 1.26.
MPY_CROSS = ["uvx", "--quiet", "--from", "mpy-cross==1.24.*", "mpy-cross"]
SOURCE = ("boot.py", "main.py")  # main.py and boot.py stay source
COMPILED = ("app.py", "ota.py")
RP2040 = 0xE48BFF56
BLOCK = 4096
PAGE = 256


def read_uf2(data):
    flash = {}
    for i in range(0, len(data), 512):
        m0, m1, flags, addr, size, _, _, family = struct.unpack("<8I", data[i:i + 32])
        if m0 != 0x0A324655 or m1 != 0x9E5D5157:
            sys.exit("Not a UF2 file")
        if not flags & 1:
            if flags & 0x2000 and family != RP2040:
                sys.exit("This UF2 isn't for the RP2040")
            flash[addr] = data[i + 32:i + 32 + size]
    return flash


def block_device(flash):
    """Finds MicroPython's filesystem in the firmware's binary info."""
    lo = min(flash)
    image = bytearray(b"\xff" * (max(a + len(d) for a, d in flash.items()) - lo))
    for addr, chunk in flash.items():
        image[addr - lo:addr - lo + len(chunk)] = chunk

    def read(addr, n):
        return bytes(image[addr - lo:addr - lo + n])

    pos = image.find(struct.pack("<I", 0x7188EBF2), 0, 4096)
    if pos < 0:
        sys.exit("No binary info in this firmware")
    start, end, mapping, marker = struct.unpack("<4I", image[pos + 4:pos + 20])
    if marker != 0xE71AA390:
        sys.exit("Unexpected binary info layout")
    maps = []
    while True:
        src, dst, dst_end = struct.unpack("<3I", read(mapping, 12))
        if not src:
            break
        maps.append((src, dst, dst_end))
        mapping += 12

    def flash_addr(ptr):
        for src, dst, dst_end in maps:
            if dst <= ptr < dst_end:
                return src + ptr - dst
        return ptr

    for entry in range(start, end, 4):
        at = flash_addr(struct.unpack("<I", read(entry, 4))[0])
        kind, _ = struct.unpack("<HH", read(at, 4))
        if kind == 7:  # BINARY_INFO_TYPE_BLOCK_DEVICE
            _, address, size = struct.unpack("<III", read(at + 4, 12))
            return address, size
    sys.exit("The firmware doesn't describe a filesystem")


def compile_modules(folder):
    out = {}
    for name in COMPILED:
        target = folder / (name[:-3] + ".mpy")
        subprocess.run([*MPY_CROSS, "-o", str(target), str(ROOT / name)], check=True)
        out[target.name] = target.read_bytes()
    return out


def filesystem(files, size):
    # rp2's _boot.py mounts VfsLfs2(bdev, progsize=256) with the default
    # 32-byte reads and lookahead. Disk version 2.0 suits older MicroPython.
    fs = littlefs.LittleFS(block_size=BLOCK, block_count=size // BLOCK, read_size=32,
                           prog_size=PAGE, lookahead_size=32, disk_version=0x00020000)
    for name, data in files.items():
        with fs.open(name, "wb") as f:
            f.write(data)
    return bytes(fs.context.buffer)


def write_uf2(chunks, path, order=None):
    blocks = []
    for addr in order or sorted(chunks):
        data = chunks[addr]
        for off in range(0, len(data), PAGE):
            page = data[off:off + PAGE]
            blocks.append((addr + off, page))
    out = bytearray()
    for number, (addr, page) in enumerate(blocks):
        out += struct.pack("<8I", 0x0A324655, 0x9E5D5157, 0x2000, addr, len(page), number, len(blocks), RP2040)
        out += page.ljust(476, b"\0") + struct.pack("<I", 0x0AB16F30)
    path.write_bytes(out)
    return len(blocks)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--uf2", type=Path, help="Pimoroni MicroPython UF2 to build on (default: download it)")
    parser.add_argument("--output", type=Path, default=ROOT / "dist")
    args = parser.parse_args()

    firmware = args.uf2.read_bytes() if args.uf2 else urlopen(DOWNLOAD, timeout=60).read()
    flash = read_uf2(firmware)
    address, size = block_device(flash)
    if max(a + len(d) for a, d in flash.items()) > address:
        sys.exit("The firmware overlaps its filesystem")

    with tempfile.TemporaryDirectory() as temp:
        files = {name: (ROOT / name).read_bytes() for name in SOURCE}
        files.update(compile_modules(Path(temp)))
    image = filesystem(files, size)

    # Write every page of each block that holds data, blank pages too: the
    # boot ROM doesn't promise to erase what it doesn't write, and stale
    # data from an earlier filesystem would corrupt this one.
    ours = {}
    for off in range(0, len(image), BLOCK):
        block = image[off:off + BLOCK]
        if block != b"\xff" * BLOCK:
            for page in range(0, BLOCK, PAGE):
                ours[address + off + page] = block[page:page + PAGE]
    args.output.mkdir(parents=True, exist_ok=True)
    write_uf2(ours, args.output / "songboard-fs.uf2")
    # The compiled modules on their own too: Trill compares them with each
    # board's and offers the update when they differ.
    for name in ("app.mpy", "ota.mpy"):
        (args.output / name).write_bytes(files[name])
    # Filesystem first: with MicroPython first, the RP2040 boot ROM restarts
    # before the filesystem is written.
    write_uf2({**ours, **flash}, args.output / "songboard.uf2", order=list(ours) + sorted(flash))
    print(f"Wrote songboard-fs.uf2 ({', '.join(sorted(files))} in a {size // 1024} KB filesystem at {address:#x}"
          f" for Pimoroni MicroPython {RELEASE}) and songboard.uf2 (both together) to {args.output}")


if __name__ == "__main__":
    main()
