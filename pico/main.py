"""WiFi heartbeat probe for a Pico W / Pico 2 W (MicroPython).

Joins WiFi, then calls HEARTBEAT_URL (the netmon-web dashboard, or an Uptime
Kuma "push" URL) every INTERVAL_S seconds with the signal strength (RSSI) and
time taken for the previous request. The receiver alerts if heartbeats stop. Reconnects and resets itself if WiFi
or the network stays down.
"""
import time

import machine
import network

try:
    import urequests as requests
except ImportError:  # newer MicroPython builds
    import requests

import secrets

WDT_TIMEOUT_MS = 8000  # RP2040 watchdog max is ~8.3 s
RESET_AFTER_FAILS = 15  # consecutive failed beats before a hard reset

wlan = network.WLAN(network.STA_IF)
led = machine.Pin("LED", machine.Pin.OUT)
wdt = None  # created in main(); fed inside long waits


def feed():
    if wdt is not None:
        wdt.feed()


def connect(timeout_s=20):
    wlan.active(True)
    # Disable WiFi power-save so latency readings aren't distorted.
    try:
        wlan.config(pm=0xA11140)
    except (ValueError, OSError):
        pass
    if wlan.isconnected():
        return True
    wlan.connect(secrets.WIFI_SSID, secrets.WIFI_PASSWORD)
    deadline = time.ticks_add(time.ticks_ms(), timeout_s * 1000)
    while not wlan.isconnected():
        if time.ticks_diff(deadline, time.ticks_ms()) <= 0:
            return False
        feed()
        time.sleep_ms(250)
    return True


def rssi():
    try:
        return wlan.status("rssi")
    except (ValueError, OSError):
        return 0


def beat(last_ms):
    # status/msg/ping are for Uptime Kuma push monitors; rssi is for the dashboard.
    r_ = rssi()
    url = "{}?status=up&msg=rssi%20{}dBm&ping={}&rssi={}".format(
        secrets.HEARTBEAT_URL, r_, last_ms, r_
    )
    t0 = time.ticks_ms()
    r = requests.get(url, timeout=5)
    try:
        ok = r.status_code == 200
    finally:
        r.close()
    return ok, time.ticks_diff(time.ticks_ms(), t0)


def main():
    global wdt
    wdt = machine.WDT(timeout=WDT_TIMEOUT_MS)
    fails = 0
    last_ms = 0
    while True:
        feed()
        try:
            if not wlan.isconnected():
                connect()
            feed()
            ok, last_ms = beat(last_ms)
        except Exception as e:  # network errors, DNS, timeouts
            print("beat failed:", e)
            ok = False
        if ok:
            fails = 0
            led.toggle()
        else:
            fails += 1
            if fails >= RESET_AFTER_FAILS:
                machine.reset()
        # Sleep in short slices so the watchdog keeps being fed.
        for _ in range(secrets.INTERVAL_S * 2):
            feed()
            time.sleep_ms(500)


main()
