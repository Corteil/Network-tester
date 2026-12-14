# Network-tester

Monitors the home internet connection and WiFi from **xmas-pi** (Raspberry Pi 4),
using the Plasma 2350 W boards and a workshop Pico W as WiFi test points.
Built from off-the-shelf tools plus a small MicroPython heartbeat.

| Tool | URL | Job |
|------|-----|-----|
| Uptime Kuma | `http://xmas-pi.local:3001` | ping/DNS/HTTP checks, Pico heartbeats, phone alerts |
| Smokeping | `http://xmas-pi.local:8081` | latency and packet-loss graphs |
| Speedtest Tracker | `http://xmas-pi.local:8082` | scheduled speed tests |

## Not touching the lights

The `xmas-lights` app on the same Pi serves its web UI and Alexa discovery on
**port 80**. This stack avoids ports 80 and 1900, uses the default Docker bridge
network (never `network_mode: host`), and keeps data outside any xmas-lights
folder so its self-updates can't affect it. The Plasmas are only **pinged**;
their firmware and app are not modified.

## Setup (at home, on xmas-pi)

1. **Put xmas-pi on Ethernet.** Otherwise WAN and WiFi faults can't be told apart.
   Give it a DHCP reservation (its IP/MAC change), or turn off its WiFi once wired.
2. Check port 80 is the lights app and nothing else clashes:
   `sudo ss -tlnp | grep -E ':(80|3001|8081|8082)\b'`
3. Install Docker: `curl -fsSL https://get.docker.com | sh`, then `sudo usermod -aG docker $USER` and log in again.
4. Clone and configure:
   ```
   git clone https://github.com/Corteil/Network-tester.git
   cd Network-tester
   cp .env.example .env
   echo "base64:$(openssl rand -base64 32)"   # paste into SPEEDTEST_APP_KEY in .env
   sudo mkdir -p /srv/netmon/smokeping/config && sudo chown -R $USER /srv/netmon
   ```
5. Fill in real addresses in `smokeping/Targets` and `targets.md`, then
   `cp smokeping/Targets /srv/netmon/smokeping/config/Targets`.
6. Start: `docker compose up -d`
7. Open Uptime Kuma (port 3001), create the admin account, then add:
   - Ping monitors (a 20 s interval is fine to start): 1.1.1.1, 8.8.8.8, ISP first hop, router, second Deco, each Plasma
   - A DNS monitor and an HTTP monitor
   - A **Push** monitor for the workshop Pico W (copy its URL into `pico/secrets.py`)
   - A notification (ntfy.sh is free and goes to your phone)

## Pico W heartbeat

Copy `pico/main.py` and a filled-in `pico/secrets.py` (from `secrets.example.py`)
to the Pico W. It calls the Kuma push URL every `INTERVAL_S` seconds with its RSSI,
turns WiFi power-save off, and reboots itself if the network stays down.

## Updating

```
git pull
docker compose pull
docker compose up -d
```

## Later

- Scrape the Virgin hub status page (in modem mode it is usually at `http://192.168.100.1` - unconfirmed, check on your hub) for signal levels and uncorrectable errors, and push them to Kuma.
- Second wired probe (spare Pi) in the workshop once the Ethernet run exists.
- RSSI from the Plasmas would mean editing the `xmas-lights` device app - leave until last.

## Before/after log

Keep a dated note in `CHANGELOG.md` of every network change (new router, APs,
channel changes) so the graphs can be compared.
