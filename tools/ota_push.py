#!/usr/bin/env python3
"""Push changed files to the display over Wi-Fi (see ota.py for the protocol).

    python3 tools/ota_push.py 192.0.2.40              # push changed default files
    python3 tools/ota_push.py 192.0.2.40 app.py       # push specific files
    python3 tools/ota_push.py 192.0.2.40 --status     # show device state

Modules are precompiled to .mpy (saves the device compiling them into its heap) with
an mpy-cross matching the device's MicroPython version, fetched via uvx. The stale
.py/.mpy twin of each pushed module is removed, since MicroPython prefers .py.

The installer saves the per-board key under ~/.config/songboard/. You can also
pass --key-file or set OTA_KEY in your environment.
"""
import argparse
import ast
import hashlib
import hmac
import http.client
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_FILES = ["app.py", "ota.py", "boot.py"]
# Run as scripts by name (or edited in place), so never compiled
NEVER_COMPILE = {"main.py", "boot.py", "secrets.py"}
USB_ONLY = {"main", "secrets", "device_config", "songboard"}


def load_key(host, key_file):
    if key_file is not None:
        return key_file.expanduser().read_bytes().strip()
    key = os.environ.get("OTA_KEY")
    if key:
        return key.encode()
    if Path(host).name == host and host not in ("", ".", ".."):
        saved_key = Path.home() / ".config" / "songboard" / f"{host}.key"
        if saved_key.is_file():
            return saved_key.read_bytes().strip()
    path = os.path.join(ROOT, "secrets.py")
    try:
        tree = ast.parse(open(path).read())
    except OSError:
        tree = None
    for node in tree.body if tree else []:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "OTA_KEY" for t in node.targets):
            return ast.literal_eval(node.value).encode()
    sys.exit("No OTA key found. Pass --key-file or set OTA_KEY.")


class Device:
    def __init__(self, host, port, key, timeout=30):
        self.host, self.port, self.key, self.timeout = host, port, key, timeout

    def request(self, method, path, body=b"", headers=None):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            return resp.status, resp.read()
        finally:
            conn.close()

    def status(self):
        code, body = self.request("GET", "/")
        if code != 200:
            raise RuntimeError(f"status failed: {code} {body!r}")
        return json.loads(body)

    def signed(self, method, path, body=b""):
        code, nonce = self.request("GET", "/nonce")
        if code != 200:
            raise RuntimeError(f"nonce failed: {code}")
        msg = b"\n".join((nonce, method.encode(), path.encode(), hashlib.sha256(body).hexdigest().encode()))
        sig = hmac.new(self.key, msg, hashlib.sha256).hexdigest()
        code, resp = self.request(method, path, body, {"X-Auth": sig, "Content-Length": str(len(body))})
        if code != 200:
            raise RuntimeError(f"{method} {path} failed: {code} {resp.decode(errors='replace')}")
        return resp


def mpy_cross_cmd(override, version):
    if override:
        return override.split()
    if not version:
        sys.exit("Device didn't report its MicroPython version; pass --mpy-cross or --no-compile")
    if not shutil.which("uvx"):
        sys.exit("uvx not found; install uv, or pass --mpy-cross / --no-compile")
    return ["uvx", "--quiet", "--from", f"mpy-cross=={version[0]}.{version[1]}.*", "mpy-cross"]


def compile_mpy(cmd, src, out_dir, device_mpy):
    out = os.path.join(out_dir, os.path.basename(src)[:-3] + ".mpy")
    subprocess.run(cmd + ["-o", out, src], check=True)
    data = open(out, "rb").read()
    # Header is b"M", version, flags. Bytecode-only files (no native code) need only the
    # major version to match; the device reports it in the low byte of sys.implementation._mpy.
    if device_mpy is not None and (data[0] != ord("M") or data[1] != device_mpy & 0xFF):
        sys.exit(f"{out}: .mpy v{data[1]} doesn't match device v{device_mpy & 0xFF}; "
                 "pass a matching --mpy-cross")
    return out


def wait_for_confirmation(dev, timeout, expected):
    """The device reboots, runs the update and confirms it after ~30 s, or rolls back."""
    deadline = time.time() + timeout
    time.sleep(5)
    last = None
    while time.time() < deadline:
        try:
            info = dev.status()
            st = info.get("ota") or {}
        except (OSError, RuntimeError, ValueError):
            st = {"status": "offline"}
        status = st.get("status")
        if status != last:
            print(f"  device: {status}" + (f" (boot {st['tries']})" if status == "pending" else ""))
            last = status
        if status == "ok" and all(info.get("files", {}).get(name) == digest for name, digest in expected.items()):
            return True
        if status == "rolled_back":
            return False
        time.sleep(3)
    print("  timed out waiting for the device")
    return False


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("host")
    ap.add_argument("files", nargs="*", help=f"default: {' '.join(DEFAULT_FILES)}")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--force", action="store_true", help="upload even if unchanged")
    ap.add_argument("--status", action="store_true", help="print device status and exit")
    ap.add_argument("--reset", action="store_true", help="reboot the device and exit")
    ap.add_argument("--timeout", type=int, default=240, help="seconds to wait for confirmation")
    ap.add_argument("--no-compile", action="store_true", help="push .py sources instead of .mpy")
    ap.add_argument("--mpy-cross", help="mpy-cross command to use instead of uvx")
    ap.add_argument("--key-file", type=Path, help="read the OTA key from this file")
    ap.add_argument("--build-dir", type=Path, help="compile app.mpy and ota.mpy here for Trill without uploading")
    args = ap.parse_intermixed_args()

    dev = Device(args.host, args.port, b"")

    if args.status:
        st = dev.status()
        crash_log = st.pop("crash_log", None)
        print(json.dumps(st, indent=2))
        if crash_log:
            print("\ncrash.log:\n" + crash_log)
        return
    if args.reset:
        dev.key = load_key(args.host, args.key_file)
        print(dev.signed("POST", "/reset").decode())
        return

    info = dev.status()
    if args.build_dir:
        if args.files or args.no_compile:
            ap.error("--build-dir builds app.mpy and ota.mpy for the connected board")
        args.build_dir.mkdir(parents=True, exist_ok=True)
        compiler = mpy_cross_cmd(args.mpy_cross, info.get("version"))
        for name in ("app.py", "ota.py"):
            dest = compile_mpy(compiler, os.path.join(ROOT, name), args.build_dir, info.get("mpy"))
            print(f"  {dest}")
        return
    if (info.get("ota") or {}).get("status") in ("applying", "pending") or info.get("staged"):
        sys.exit("Songboard has an update in progress or staged files. Check --status before retrying.")
    dev.key = load_key(args.host, args.key_file)
    remote = info.get("files", {})
    cmd = None
    changed = {}
    paths = [os.path.join(ROOT, name) for name in args.files or DEFAULT_FILES]
    for path in paths:
        if Path(path).stem in USB_ONLY or not Path(path).is_file():
            ap.error(f"Cannot push {Path(path).name} over OTA")
    build = tempfile.mkdtemp(prefix="ota-mpy-")
    try:
        for path in paths:
            if path.endswith(".py") and not args.no_compile and os.path.basename(path) not in NEVER_COMPILE:
                cmd = cmd or mpy_cross_cmd(args.mpy_cross, info.get("version"))
                path = compile_mpy(cmd, path, build, info.get("mpy"))
            dest = os.path.basename(path)
            data = open(path, "rb").read()
            digest = hashlib.sha256(data).hexdigest()
            if not args.force and remote.get(dest) == digest:
                print(f"  {dest}: unchanged")
            else:
                if dev.signed("PUT", f"/f/{dest}", data) != digest.encode():
                    sys.exit(f"Songboard did not confirm the uploaded hash for {dest}")
                print(f"  {dest}: uploaded ({len(data)} B)")
                changed[dest] = digest
            stem, ext = os.path.splitext(dest)
            twin = stem + (".py" if ext == ".mpy" else ".mpy")
            if ext in (".py", ".mpy") and twin in remote and twin not in NEVER_COMPILE:
                dev.signed("DELETE", f"/f/{twin}")
                print(f"  {twin}: removing")
                changed[twin] = None
    finally:
        shutil.rmtree(build, ignore_errors=True)

    if not changed:
        print("Nothing to update.")
        return

    print(dev.signed("POST", "/commit").decode())
    if wait_for_confirmation(dev, args.timeout, changed):
        print("Update confirmed.")
    else:
        sys.exit("Update NOT confirmed; check the device log (it rolls back after 3 failed boots).")


if __name__ == "__main__":
    main()
