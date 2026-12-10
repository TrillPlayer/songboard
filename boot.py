import network
import time

from secrets import WIFI_SSID, WIFI_PASSWORD
TIMEOUT = 5  # Seconds to wait for connection before giving up

wlan = network.WLAN(network.STA_IF)

def ensure_wifi(timeout=TIMEOUT):
    """Ensures Wi-Fi is connected. Connects or reconnects if down.

    Returns True if connected, False if connection timed out.
    """
    if wlan.isconnected():
        return True

    print("Connecting to Wi-Fi...")
    wlan.active(True)
    wlan.connect(WIFI_SSID, WIFI_PASSWORD)

    start_time = time.time()
    while not wlan.isconnected():
        if time.time() - start_time > timeout:
            print("\nWi-Fi connection timed out.")
            return False
        time.sleep(0.5)
        print(".", end="")

    print(f"\nConnected! IP: {wlan.ifconfig()[0]}")
    return True

# Trigger connection once on boot-up
ensure_wifi(timeout=10)
