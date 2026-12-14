# Network-tester

Monitors the home internet connection and WiFi from **xmas-pi** (Raspberry Pi 4),
using the Plasma 2350 W boards and a workshop Pico W as WiFi test points.
Built from off-the-shelf tools plus a small MicroPython heartbeat.

**Start at the dashboard** (`netmon-web`, port 8080): one mobile-friendly page, no desktop
needed on xmas-pi. It shows live status for every check, says which layer is at fault
(ISP, router/LAN or WiFi), draws history charts (tap any row), and has controls:
pause monitoring, traceroute, run a speed test, and a change log whose entries appear
as markers on the charts (so you can see before/after swapping the Decos for the Flint).
It also links to the tools below.

| Tool | URL | Job |
|------|-----|-----|
| **Dashboard (netmon-web)** | `http://xmas-pi.local:8080` | status, diagnosis, history, controls |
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
5. Targets: `cp targets.example.toml targets.toml` and edit the addresses (this drives the
   dashboard). Edit `smokeping/Targets` too, then
   `cp smokeping/Targets /srv/netmon/smokeping/config/Targets`.
6. Start: `docker compose up -d --build`, then open `http://xmas-pi.local:8080` on your phone.
7. Optional: open Uptime Kuma (port 3001), create the admin account, then add:
   - Ping monitors (a 20 s interval is fine to start): 1.1.1.1, 8.8.8.8, ISP first hop, router, second Deco, each Plasma
   - A DNS monitor and an HTTP monitor
   - A **Push** monitor for the workshop Pico W (copy its URL into `pico/secrets.py`)
   - A notification (ntfy.sh is free and goes to your phone)

## Pico W heartbeat

Copy `pico/main.py` and a filled-in `pico/secrets.py` (from `secrets.example.py`)
to the Pico W. It calls the dashboard (or a Kuma push URL) every `INTERVAL_S` seconds with its RSSI,
turns WiFi power-save off, and reboots itself if the network stays down.

## Lights log integration

The lights app on xmas-pi writes a debug log and serves it at `/api/log`. Once a minute it logs each
board's signal, uptime, last-heard age and how many times it has joined WiFi, and it logs an
event the moment a board stops answering or answers again. The dashboard reads the log every
30 seconds and shows: **went offline** and **back online after about N s** (exact times, from the
lights app's own events), **rejoined WiFi** (join count went up) and **restarted** (uptime went back). Each event is compared
with the wired checks at that moment, so the page tells you whether the network also lost packets
or the fault was WiFi/the board only. Events appear in the "Lights" section and as purple lines
on the charts, next to your own logged changes.

- Set `[lights] url` in `targets.toml` (default `http://host.docker.internal`, which reaches port 80 on the Pi).
- To tie a Plasma's ping row to its board's signal and events, set `board = "<name in the lights app>"`
  on the `wifi` target (it defaults to the label).
- If the lights page has a password, the log returns 401/403 and the dashboard says so; reading it
  with the lights app's update key is not implemented yet.
- Offline/online events are exact; rejoin and restart events come from the once-a-minute health lines, so they are accurate to about a minute.
- The lights log is read only; nothing is written to the lights app.

## Dashboard settings

- `ACTION_TOKEN` in `.env` (optional): password for the control buttons. The page asks once per browser.
- `SPEEDTEST_TOKEN` in `.env` (optional): makes the "Run speed test" button work. Create an API
  token in Speedtest Tracker. This button is untested against a real Speedtest Tracker.
- Pings are stored as one row per target per minute (14 days kept), so SD card wear is low.
- Traceroute only accepts targets listed in `targets.toml`.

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
