# Copy to secrets.py on the Pico W and fill in. secrets.py is gitignored.

WIFI_SSID = "your-ssid"
WIFI_PASSWORD = "your-password"

# In Uptime Kuma: Add New Monitor -> type "Push" -> copy the token from the URL.
# Use the Pi's IP address, not xmas-pi.local (MicroPython can't resolve .local).
KUMA_PUSH_URL = "http://192.168.1.10:3001/api/push/YOUR_TOKEN"

# Seconds between heartbeats. Set the Kuma monitor's heartbeat interval to
# at least 3x this so one missed beat doesn't trigger an alert.
INTERVAL_S = 20
