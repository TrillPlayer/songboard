# Authenticated push OTA. tools/ota_push.py is the client.
#
# Protocol (HTTP/1.0, one request per connection):
#   GET  /         JSON status: file hashes, OTA state, free heap
#   GET  /nonce    single-use nonce for the next signed request
#   PUT  /f/<name> upload to <name>.new (signed)
#   DELETE /f/<name> stage removal as <name>.del (signed)
#   POST /check    verify the OTA key (signed)
#   POST /commit   apply all .new/.del files and reboot (signed)
#   POST /reset    reboot (signed)
# Signed requests carry X-Auth: hex(HMAC-SHA256(OTA_KEY, nonce\nMETHOD\npath\nsha256hex(body))).
#
# The board also checks in with Trill (GET /board/songboard/<id>/hello) at boot
# and hourly. Trill then confirms it holds the key with a signed POST /check,
# so it can follow the board when its IP changes.
#
# After a commit, main.py counts boots; this module confirms the update once the
# app has run for HEALTHY_AFTER_MS with the server up and the display loop alive.
import os
import gc
import sys
import json
import time
import machine
import uasyncio as asyncio
from hashlib import sha256
from binascii import hexlify

try:
    from secrets import OTA_KEY
    OTA_KEY = OTA_KEY.encode()
except (ImportError, AttributeError):
    OTA_KEY = None

PORT = 8080
STATE_FILE = "ota_state.json"
MAX_UPLOAD = 96 * 1024
HEALTHY_AFTER_MS = 30000
REQUEST_TIMEOUT = 30
CHUNK = 512
# main.py holds the rollback logic, so it can only be replaced over USB
RESERVED = ("main.py", STATE_FILE)
HIDDEN = ("secrets.py", "device_config.py")  # USB setup only
BOARD_ID = hexlify(machine.unique_id()).decode()

_nonce = None
_serving = False
_last_beat = None
_player = None


def set_player(player):
    global _player
    _player = player


def heartbeat():
    """Called from the display loop; proves the app is running for confirmation."""
    global _last_beat
    _last_beat = time.ticks_ms()


def _load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _save_state(st):
    with open(STATE_FILE, "w") as f:
        json.dump(st, f)


def _exists(path):
    try:
        os.stat(path)
        return True
    except OSError:
        return False


def _hmac(key, msg):
    if len(key) > 64:
        key = sha256(key).digest()
    key = key + bytes(64 - len(key))
    inner = sha256(bytes(b ^ 0x36 for b in key))
    inner.update(msg)
    outer = sha256(bytes(b ^ 0x5C for b in key))
    outer.update(inner.digest())
    return outer.digest()


def _eq(a, b):
    if len(a) != len(b):
        return False
    r = 0
    for x, y in zip(a, b):
        r |= x ^ y
    return r == 0


def _take_nonce():
    global _nonce
    n = _nonce
    _nonce = None
    return n


def _signed_ok(nonce, method, path, body_hash, sig):
    if not nonce or not sig:
        return False
    msg = b"\n".join((nonce, method.encode(), path.encode(), body_hash))
    return _eq(hexlify(_hmac(OTA_KEY, msg)), sig.encode())


def _valid_name(name):
    if not name or name[0] == "." or name in RESERVED:
        return False
    if name.endswith(".new") or name.endswith(".bak") or name.endswith(".del"):
        return False
    for c in name:
        if not (c.isalpha() or c.isdigit() or c in "_.-"):
            return False
    return True


def _file_hash(name):
    h = sha256()
    with open(name, "rb") as f:
        while True:
            b = f.read(CHUNK)
            if not b:
                break
            h.update(b)
    return hexlify(h.digest()).decode()


def _reset_cause():
    cause = machine.reset_cause()
    for name in ("PWRON_RESET", "WDT_RESET", "HARD_RESET", "SOFT_RESET", "DEEPSLEEP_RESET"):
        if getattr(machine, name, None) == cause:
            return name
    return cause


def _read_crash_log():
    try:
        with open("crash.log") as f:
            return f.read()
    except OSError:
        return None


def _status():
    files = {}
    for name in os.listdir():
        if name in HIDDEN:
            files[name] = None
        elif _valid_name(name) and (os.stat(name)[0] & 0x8000):
            files[name] = _file_hash(name)
    gc.collect()
    impl = sys.implementation
    return json.dumps({
        "id": BOARD_ID,
        "files": files,
        "version": list(impl.version[:3]),
        "mpy": getattr(impl, "_mpy", None),  # .mpy files must match this ABI
        "ota": _load_state(),
        # With no fixed player the board follows whichever one Trill sets.
        "songboard": {"player": _player} if _player else {"follows": "trill"},
        "staged": [name for name in os.listdir() if name.endswith(".new") or name.endswith(".del")],
        "mem_free": gc.mem_free(),
        "uptime_s": time.ticks_ms() // 1000,
        "reset_cause": _reset_cause(),
        "crash_log": _read_crash_log(),
    })


def _commit():
    names = []
    for n in os.listdir():
        if (n.endswith(".new") or n.endswith(".del")) and n[:-4] not in names:
            names.append(n[:-4])
    if not names:
        return False
    # Old backups go first, before the state file exists; losing them is harmless
    for name in names:
        if _exists(name + ".bak"):
            os.remove(name + ".bak")
    _save_state({"status": "applying", "files": names, "tries": 0})
    for name in names:
        if _exists(name):
            os.rename(name, name + ".bak")
        if _exists(name + ".new"):
            os.rename(name + ".new", name)
        if _exists(name + ".del"):
            os.remove(name + ".del")
    _save_state({"status": "pending", "files": names, "tries": 0})
    print("OTA: committed", names)
    return True


async def _reset_soon():
    await asyncio.sleep_ms(500)
    machine.reset()


async def _read_upload(reader, tmp, length):
    h = sha256()
    remaining = length
    with open(tmp, "wb") as f:
        while remaining:
            chunk = await reader.read(min(CHUNK, remaining))
            if not chunk:
                raise OSError("short body")
            f.write(chunk)
            h.update(chunk)
            remaining -= len(chunk)
    return hexlify(h.digest())


async def _route(method, path, headers, reader):
    global _nonce
    if method == "GET" and path == "/":
        return 200, _status()
    if method == "GET" and path == "/nonce":
        _nonce = hexlify(os.urandom(16))
        return 200, _nonce

    # Everything below is signed; the nonce is spent whatever the outcome
    nonce = _take_nonce()
    sig = headers.get("x-auth")
    if not nonce or not sig:
        return 401, "fetch /nonce and sign the request"

    if method == "PUT" and path.startswith("/f/"):
        name = path[3:]
        if not _valid_name(name) or name in HIDDEN:
            return 400, "bad file name"
        try:
            length = int(headers.get("content-length", ""))
        except ValueError:
            return 411, "content-length required"
        st = os.statvfs("/")
        if length < 0 or length > MAX_UPLOAD or length + 8192 > st[0] * st[3]:
            return 413, "too large"
        tmp = ".upload-" + nonce.decode()
        try:
            body_hash = await _read_upload(reader, tmp, length)
            if not _signed_ok(nonce, method, path, body_hash, sig):
                return 401, "bad signature"
            os.rename(tmp, name + ".new")
        finally:
            if _exists(tmp):
                os.remove(tmp)
        print("OTA: received {} ({} B)".format(name, length))
        return 200, body_hash

    empty_hash = hexlify(sha256(b"").digest())
    if not _signed_ok(nonce, method, path, empty_hash, sig):
        return 401, "bad signature"
    if method == "POST" and path == "/check":
        return 200, "ok"
    if method == "DELETE" and path.startswith("/f/"):
        name = path[3:]
        if not _valid_name(name) or name in HIDDEN:
            return 400, "bad file name"
        if not _exists(name):
            return 404, "no such file"
        open(name + ".del", "w").close()
        print("OTA: staged removal of", name)
        return 200, "staged"
    if method == "POST" and path == "/commit":
        if not _commit():
            return 400, "nothing uploaded"
        asyncio.create_task(_reset_soon())
        return 200, "committed; rebooting"
    if method == "POST" and path == "/reset":
        asyncio.create_task(_reset_soon())
        return 200, "rebooting"
    return 404, "not found"


async def _serve_one(reader, writer):
    line = await reader.readline()
    parts = line.decode().split()
    if len(parts) < 2:
        return
    method, path = parts[0], parts[1]
    headers = {}
    while True:
        h = await reader.readline()
        if not h or h in (b"\r\n", b"\n"):
            break
        k, _, v = h.decode().partition(":")
        headers[k.strip().lower()] = v.strip()

    try:
        code, body = await _route(method, path, headers, reader)
    except Exception as e:
        print("OTA request error:", e)
        code, body = 500, "{}: {}".format(type(e).__name__, e)
    if isinstance(body, str):
        body = body.encode()
    ctype = "application/json" if path == "/" and code == 200 else "text/plain"
    writer.write("HTTP/1.0 {} {}\r\nContent-Type: {}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n".format(
        code, "OK" if code == 200 else "Error", ctype, len(body)).encode())
    writer.write(body)
    await writer.drain()


async def _handle(reader, writer):
    try:
        await asyncio.wait_for(_serve_one(reader, writer), REQUEST_TIMEOUT)
    except Exception as e:
        print("OTA connection error:", e)
    finally:
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass
        gc.collect()


async def _confirm_when_healthy():
    st = _load_state()
    if not st or st.get("status") != "pending":
        return
    await asyncio.sleep_ms(HEALTHY_AFTER_MS)
    # Healthy once the server and display loop have both run recently. The
    # display can stall for a few seconds while it fetches a song's lyrics,
    # so keep looking for a minute before calling the update bad.
    for _ in range(60):
        alive = _last_beat is not None and time.ticks_diff(time.ticks_ms(), _last_beat) < 5000
        if _serving and alive:
            break
        await asyncio.sleep_ms(1000)
    if _serving and alive:
        st["status"] = "ok"
        _save_state(st)
        print("OTA: update confirmed")
    else:
        print("OTA: update unhealthy (server={}, display={}); rebooting".format(_serving, alive))
        machine.reset()  # main.py counts the boot and rolls back after MAX_TRIES


async def _hello():
    """Tells Trill where this board is, at boot and then hourly."""
    try:
        from device_config import API_HOST, API_PORT
    except ImportError:
        return
    request = "GET /board/songboard/{}/hello HTTP/1.0\r\nHost: {}\r\n\r\n".format(BOARD_ID, API_HOST).encode()
    retry = 10
    while True:
        ok = False
        writer = None
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection(API_HOST, API_PORT), 10)
            writer.write(request)
            await writer.drain()
            line = await asyncio.wait_for(reader.readline(), 10)
            ok = line[9:10] == b"2"
        except Exception as e:
            print("Trill check-in failed:", e)
        finally:
            if writer:
                try:
                    writer.close()
                    await writer.wait_closed()
                except Exception:
                    pass
            gc.collect()
        await asyncio.sleep(3600 if ok else retry)
        retry = 10 if ok else min(retry * 2, 600)


async def serve():
    """Starts the OTA server in the background and confirms a pending update."""
    global _serving
    asyncio.create_task(_confirm_when_healthy())
    if not OTA_KEY:
        print("OTA disabled: set OTA_KEY in secrets.py")
        return
    for name in os.listdir():
        if name.startswith(".upload-"):
            os.remove(name)
    try:
        await asyncio.start_server(_handle, "0.0.0.0", PORT)
    except Exception as e:
        print("OTA server failed to start:", e)
        return
    _serving = True
    print("OTA listening on port", PORT)
    asyncio.create_task(_hello())
