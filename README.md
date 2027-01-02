# Network-tester

Monitors the home internet connection and WiFi from **xmas-pi** (Raspberry Pi 4),
using the Plasma 2350 W boards and a workshop Pico W as WiFi test points.
Built from off-the-shelf tools plus a small MicroPython heartbeat.

**Start at the dashboard** (`netmon-web`, port 8080): one mobile-friendly page, no desktop
needed on xmas-pi. It shows live status for every check, says which layer is at fault
(ISP, router/LAN or WiFi), draws history charts (tap any row), and has controls:
pause monitoring, traceroute, run a speed test, and a change log whose entries appear
as markers on the charts (so you can see before and after a change, such as a new router).
It also links to the tools below.

| Tool | URL | Job |
|------|-----|-----|
| **Dashboard (netmon-web)** | `http://xmas-pi.local:8080` | status, diagnosis, history, controls |
| Uptime Kuma | `http://xmas-pi.local:3001` | ping/DNS/HTTP checks, Pico heartbeats, phone alerts |
| Smokeping | `http://xmas-pi.local:8081` | latency and packet-loss graphs |
| Speedtest Tracker | `http://xmas-pi.local:8082` | scheduled speed tests |

> Using Claude Code on the Pi or your computer? It reads `CLAUDE.md`, a handoff guide with the
> setup checklist and a list of what still needs testing on real hardware.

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
- To log only some boards, add `only = ["Unicorn", "Giraffe"]` there. The others are no longer recorded,
  shown or alerted on; what was recorded before is kept, and shows again when you take the line out.
- To tie a Plasma's ping row to its board's signal and events, set `board = "<name in the lights app>"`
  on the `wifi` target (it defaults to the label).
- If the lights page has a password, the log returns 401/403 and the dashboard says so; reading it
  with the lights app's update key is not implemented yet.
- Offline/online events are exact; rejoin and restart events come from the once-a-minute health lines, so they are accurate to about a minute.
- The lights log is read only; nothing is written to the lights app.

## Virgin hub line status

With `[hub] url` set in `targets.toml` (a Virgin Hub 3 at `http://192.168.100.1`), the dashboard reads the hub's
own status page every 5 minutes, without a login, and keeps:

- **Signal readings:** upstream and downstream power, downstream SNR, locked channels, error counters and the
  DOCSIS 3.1 MER. The "Virgin hub line" section marks each one OK or out of the range usually quoted for Virgin.
  High upstream power means the hub has to shout to be heard, which usually points at the cable.
- **The hub's event log:** the hub itself keeps only its last 50 events, so faults are copied here and kept for
  good. Line faults (Loss of Sync, ranging time-outs) are drawn as orange lines on the internet and hub charts.

MAC addresses are removed from event text before it is stored.

Phone alerts (both can be switched off under **Phone alerts → What to alert about → Virgin hub line**):

- **Line faults:** new faults in the hub's log, grouped into one message at most every 30 minutes.
- **Signal out of range:** when a reading is outside the usual range for two polls in a row, and again
  when it is back in range. Which readings were reported is saved, so a restart does not repeat them.

## Trends

The **Trends** dropdown has overview charts for 24 hours, 7, 30 or 90 days, with change-log notes marked
on each, so a network change shows up as a line:

1. **Drop-outs: line or Wi-Fi?** Minutes with lost pings per day (or hour), each counted once at the layer
   nearest home that lost them, next to Virgin line faults and lights board drop-outs.
2. **Lights boards by hour of day:** when each board drops out.
3. **Packet loss: router and WiFi points** (the `lan` targets).
4. **Virgin hub line over time:** the worst upstream power, SNR and downstream power per period, with the
   usual limits drawn in.
5. **Speed tests** from Speedtest Tracker (needs `SPEEDTEST_TOKEN` with read access).

## How long data is kept

| Data | Kept |
|------|------|
| Pings, Pico heartbeats, lights board health (one row a minute) | `KEEP_DAYS`, default 90 days |
| Virgin hub readings (one row every 5 minutes) | `HUB_KEEP_DAYS`, default 365 days |
| Lights events, hub events, alerts, change-log notes | for good |
| Smokeping | its own long-term archive |
| Speedtest Tracker | for good |

Charts offer 1 hour to 90 days; ranges over a day are averaged so phones stay fast.
Container logs are capped at 2 x 5 MB each.

## Phone alerts (ntfy)

1. Install the **ntfy** app on your phone (Android or iOS).
2. Pick an unguessable topic: `echo "netmon-$(openssl rand -hex 6)"`. Put it in `.env` as `NTFY_TOPIC`
   (anyone who knows the topic can read the alerts, so treat it like a password), then
   `docker compose up -d`. In the app, subscribe to the same topic.
3. On the dashboard press **Send test**.

What sends an alert: a layer's checks staying down for 30 s (one message per layer, with the diagnosis),
the same layer coming back (with how long it was down), a lights board going offline and coming back.
Flapping boards send at most one "offline" message per 5 minutes.

**Choose what you get** (the "What to alert about" tick boxes): alert types (recoveries, lights offline/online,
lights rejoined WiFi and restarted - the last two are off by default because they can be noisy), whole layers
(WAN / LAN / WiFi), each individual check, and each lights board. Changes apply straight away.

**Mute / quiet hours** (on the dashboard): mute for 1 h, 8 h or until 07:00, or set quiet hours (start,
end, days; windows past midnight belong to the day they start). Alerts raised while muted or quiet are
kept on the page and sent as one summary when it ends. Settings are stored in the database, so they
survive restarts.

**Limits**
- Phone alerts use the internet. If the home line is down, the message is queued and arrives when it is
  back, labelled with the time it happened. For an instant "internet is down" message you need a second
  route out (e.g. a phone hotspot or 4G dongle on the Pi).
- Away from home you get alerts anywhere, but the dashboard page is only reachable on the home network.
  Use Tailscale on the Pi and phone to reach it, never port forwarding, and set `ACTION_TOKEN` first.

Tests: `python3 -m unittest discover -s tests`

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

- Second wired probe (spare Pi) in the workshop once the Ethernet run exists.
- RSSI from the Plasmas would mean editing the `xmas-lights` device app - leave until last.

## Before/after log

Keep a dated note in `CHANGELOG.md` of every network change (new router, APs,
channel changes) so the graphs can be compared.
