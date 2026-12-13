# Stable launcher. ota.py refuses to replace this file, so it must stay small
# and only change over USB. It rolls back a failed OTA update, then runs app.py.
import os
import sys
import time
import json
import machine

STATE_FILE = "ota_state.json"
MAX_TRIES = 3  # Boots an update gets to confirm itself before rollback


def _exists(path):
    try:
        os.stat(path)
        return True
    except OSError:
        return False


def _rollback(files):
    # Also repairs a commit that was interrupted part-way (status "applying")
    for name in files:
        if _exists(name + ".bak"):
            if _exists(name):
                os.remove(name)
            os.rename(name + ".bak", name)
        elif not _exists(name + ".new") and not _exists(name + ".del") and _exists(name):
            os.remove(name)  # The update added this file


def _boot_check():
    try:
        with open(STATE_FILE) as f:
            st = json.load(f)
    except (OSError, ValueError):
        st = None

    if st and st.get("status") in ("applying", "pending"):
        if st["status"] == "applying" or st.get("tries", 0) >= MAX_TRIES:
            print("OTA: update failed ({}); rolling back {}".format(st["status"], st["files"]))
            _rollback(st["files"])
            st["status"] = "rolled_back"
            with open(STATE_FILE, "w") as f:
                json.dump(st, f)
            machine.reset()
        st["tries"] = st.get("tries", 0) + 1
        with open(STATE_FILE, "w") as f:
            json.dump(st, f)
        print("OTA: running unconfirmed update, boot {}/{}".format(st["tries"], MAX_TRIES))

    # Uploads and removals that were never committed
    for name in os.listdir():
        if name.endswith(".new") or name.endswith(".del"):
            os.remove(name)


_boot_check()

if not (_exists("secrets.py") and _exists("device_config.py")):
    # A freshly flashed image waits at the REPL for Trill to set it up.
    # (SystemExit here would soft-reset and run main.py again.)
    print("Songboard isn't set up yet. In Trill, open Settings > Devices > Set up a Songboard.")
else:
    try:
        import app
        app.run()
    except Exception as e:  # KeyboardInterrupt is not an Exception, so Ctrl-C still reaches the REPL
        sys.print_exception(e)
        print("App crashed; resetting in 5 s (Ctrl-C for REPL)")
        time.sleep(5)
        machine.reset()
