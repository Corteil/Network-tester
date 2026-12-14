# Copy to secrets.py on the Pico W and fill in. secrets.py is gitignored.

WIFI_SSID = "your-ssid"
WIFI_PASSWORD = "your-password"

# Where to send heartbeats. Use the Pi's IP address, not xmas-pi.local
# (MicroPython can't resolve .local names). Either:
#   dashboard:  http://192.168.1.10:8080/api/heartbeat/workshop-pico
#   Uptime Kuma push monitor:  http://192.168.1.10:3001/api/push/YOUR_TOKEN
# (the name after /heartbeat/ must match a [[device]] in targets.toml)
HEARTBEAT_URL = "http://192.168.1.10:8080/api/heartbeat/workshop-pico"

# Seconds between heartbeats. Keep it equal to interval_s for the device in
# targets.toml; the dashboard calls it down after 3 missed beats.
INTERVAL_S = 20
