# CLAUDE.md - handoff guide for Network-tester

Read this first. The owner (Brian, GitHub `Corteil`, UK) is a maker who prefers **Python, MicroPython
and CircuitPython**. This project was written remotely while he was away from home, with no access to the
real Raspberry Pi, the Plasma boards, the Pico W or the home network. **Nothing has been run on real
hardware or in Docker.** Your job at home is to get it running for real, fix what breaks, and finish
the open items below. Be honest in your reports about what you have and have not verified.

## What this is

Monitors the home internet and WiFi from **xmas-pi** (Raspberry Pi 4, 64-bit Raspberry Pi OS Lite,
headless, no desktop). One mobile-friendly dashboard shows status and a diagnosis (is the fault the ISP,
the router/LAN, or WiFi?), history charts, controls, and sends phone alerts. Brian suspects his TP-Link Deco
units cause dropouts and plans to replace the router/APs, so a **before/after baseline** is the point:
start logging early and use the dashboard's change log when the network changes.

xmas-pi also runs Brian's separate **xmas-lights** server (`github.com/Corteil/xmas-lights`) for Pimoroni
Plasma 2350 W boards. That is live and must not be disturbed (see Rules).

## Repo map

| Path | What it is |
|------|-----------|
| `docker-compose.yml` | netmon-web (ours), Uptime Kuma, Smokeping, Speedtest Tracker |
| `app/app.py` | Flask dashboard: pings targets, heartbeats, SQLite history, diagnosis, lights-log poller, API |
| `app/alerts.py` | ntfy phone alerts: grouping, queue, mute, quiet hours, selectable options |
| `app/trends.py` | shapes the Trends charts' data (`/api/trends?days=`); pure functions, tested |
| `app/hub.py` | Virgin Hub 3 line status: parses its status JSON (signal, errors, event log); polled by app.py |
| `app/static/index.html` | the single-page UI (vanilla JS, no build step) |
| `app/Dockerfile`, `requirements.txt` | python:3.12-slim + iputils-ping + traceroute, gunicorn 1 worker |
| `targets.example.toml` | copy to `targets.toml` (gitignored): targets, devices, links, lights URL |
| `.env.example` | copy to `.env` (gitignored): ports/paths/tokens/ntfy topic |
| `pico/main.py`, `secrets.example.py` | MicroPython WiFi heartbeat probe for a workshop Pico W |
| `smokeping/Targets` | Smokeping target list (copied into the container's config dir) |
| `tests/` | unit tests for alert logic and `diagnose()` (`python3 -m unittest discover -s tests`) |
| `targets.md`, `CHANGELOG.md` | planning notes (partly superseded by `targets.toml`); change log |

## Design in one paragraph

netmon-web runs one ping thread per target (default every 5 s), keeps the last 720 samples in memory and
writes **one aggregated row per target per minute** to SQLite (low SD-card wear, 14 days kept). Targets
have a layer (`wan`/`hub`/`lan`/`wifi`); `diagnose()` turns layer states into a plain-English verdict. WiFi
devices without ICMP (the Pico W) send HTTP GET heartbeats to `/api/heartbeat/<name>?rssi=...`. A poller
reads the lights app's `GET /api/log?after=N` every 30 s and extracts: `X stopped answering` /
`X is answering again` (exact events), and per-board health lines (`signal`, `up`, `joined N times`) from
which it derives rejoin and restart events. Each lights event is cross-checked against wired-target
packet loss in the same window. Alerts go through ntfy (`NTFY_TOPIC`), are grouped per layer, queued when
the internet is down, and respect mute / quiet hours / per-item choices. Everything user-changeable lives
in SQLite `settings` (mute, schedule, prefs) or `targets.toml`.

## Rules (do not break these)

1. **Do not disturb xmas-lights.** It serves HTTP on **port 80** and Alexa/Hue discovery (SSDP, UDP 1900) on
   xmas-pi. Never bind those ports, never use `network_mode: host`, never put files in its install
   folders. Check `sudo ss -tlnp` before assuming a port is free. Our ports: 8080 (dashboard), 3001
   (Kuma), 8081 (Smokeping), 8082 (Speedtest Tracker).
2. **Do not modify xmas-lights or the Plasma boards' firmware/app** unless Brian asks. The Plasmas are
   pinged only. (If `Corteil/xmas-lights` is attached with push access, still open a branch/PR, never push
   to `main` there without being asked.)
3. **Never commit secrets**: `.env`, `targets.toml`, `pico/secrets.py`, ntfy topic, tokens, Wi-Fi
   passwords. The repo is **public**.
4. Monitoring data lives in `DATA_DIR` (default `/srv/netmon`) **outside the repo**, so `git pull` is safe.
5. Keep SD-card writes low (no per-second DB writes; use a good card or USB SSD).
6. Brian's preferred languages are Python/MicroPython. Keep the app dependency-light (Flask only).
7. Ask before anything destructive or network-affecting (changing router settings, DHCP, firewall).

## Setup checklist at home (do these in order)

1. SSH to xmas-pi. Confirm 64-bit OS (`uname -m` = `aarch64`) and free disk space.
2. **Put xmas-pi on Ethernet.** Otherwise WAN and WiFi faults cannot be told apart. Give it a DHCP
   reservation (its IP/MAC change), or disable its WiFi once wired. Check the lights boards and Alexa
   still find the server afterwards (they may find it by IP; unknown).
3. Give each Plasma, the Pico W and the second Deco DHCP reservations. Record the addresses.
4. Install Docker (`curl -fsSL https://get.docker.com | sh`, add user to `docker` group, re-login).
5. `git clone https://github.com/Corteil/Network-tester.git && cd Network-tester`
6. `cp .env.example .env`; set `SPEEDTEST_APP_KEY` (`echo "base64:$(openssl rand -base64 32)"`),
   `NTFY_TOPIC` (`echo "netmon-$(openssl rand -hex 6)"`), and `ACTION_TOKEN` (controls password).
   `id` to confirm `PUID`/`PGID`. `sudo mkdir -p /srv/netmon && sudo chown -R $USER /srv/netmon`.
7. `cp targets.example.toml targets.toml`. Find the ISP first hop with `traceroute -n 1.1.1.1` (first public
   IP). Fill in router, Deco, Plasma addresses, and set `board = "..."` on each wifi target to the board
   name shown in the lights app. Edit `smokeping/Targets` the same way and copy it to
   `/srv/netmon/smokeping/config/Targets`.
8. `docker compose up -d --build`, then `docker compose ps` and `docker compose logs --tail=50` for each service.
9. Open `http://xmas-pi.local:8080` from a phone and walk the verification list below.
10. Phone: install the ntfy app, subscribe to the topic, press **Send test** on the dashboard.
11. Pico W: copy `pico/main.py` and a filled `pico/secrets.py`; use the Pi's **IP** in `HEARTBEAT_URL`
    (MicroPython cannot resolve `.local`).
12. Optional: Tailscale on the Pi and phone to reach the dashboard away from home (no port forwarding).
13. Add a first note on the dashboard ("baseline started, Deco setup") and a line in `CHANGELOG.md`.

## Verification list (things that were never tested for real)

Report each as pass/fail with evidence; fix failures and commit.

- [ ] `docker compose up` works on a Pi 4: all four containers healthy, no restart loops.
- [ ] linuxserver Speedtest Tracker env vars are right (`APP_KEY`, `DB_CONNECTION=sqlite`,
      `SPEEDTEST_SCHEDULE`, `DISPLAY_TIMEZONE`) - check the current docs, they change between versions.
- [ ] The dashboard's **Run speed test** button: it calls `POST /api/v1/speedtests/run` with a bearer
      token (`SPEEDTEST_TOKEN`). That endpoint is from memory and **unverified**.
- [ ] Ping works inside the netmon-web container (`NET_RAW`), real RTTs appear, loss detection works
      (unplug something and watch the verdict change).
- [ ] Smokeping reads the copied `Targets` and draws graphs; Uptime Kuma v2 starts (`:2`; v1 is end of life).
- [ ] **Lights log integration**: `GET http://host.docker.internal/api/log?after=0` works from the
      container (`extra_hosts: host-gateway`). Compare real log lines with the regexes in `app/app.py`
      (`LINE_RE`, `HEALTH_RE`, `OFFLINE_RE`, `ONLINE_RE`); they were written from `pi/debuglog.py` and
      `device/app/server.py` in the xmas-lights repo, not from a real log. Confirm board names in
      health lines match the `board =` values, and that event timestamps use the same timezone as the
      container (`TZ`).
- [ ] If the lights page has a **password**, `/api/log` returns 401/403. Reading it needs an
      `X-Lights-Proof` header signed with the lights app's `UPDATE_KEY` (see `pi/sender.py`
      `call()` and `update.sign` in xmas-lights). Not implemented. Implement only if needed.
- [ ] Pico W: `wlan.status("rssi")`, `wlan.config(pm=0xA11140)`, `urequests`/`requests` availability,
      and WDT behaviour (RP2040 max timeout is ~8.3 s) on the actual board and MicroPython build.
- [ ] Heartbeats appear on the dashboard with RSSI, and the device row goes red after 3 missed beats.
- [ ] ntfy alerts: real phone receives the test, a down alert (pause a target / unplug) and the "back"
      message. Mute, quiet hours and the per-item tick boxes behave as the UI says.
- [x] Virgin Media Hub 3 in modem mode: status page at `http://192.168.100.1`; its data comes from
      `/php/ajaxGet_device_networkstatus_data.php` without a login (other `*_data.php` pages need one).
- [ ] Docker memory/CPU is fine alongside the lights server (watch the lights app's own `/log` health lines).

## Known gaps / open items

- Virgin hub: readings are shown and kept, but there are no phone alerts for line faults or out-of-range signal yet.
- **Second wired probe** (spare Pi in the workshop) once the Ethernet run/AP exists.
- Alerts only reach the phone through the internet: a WAN outage is queued and sent when the line
  returns. An instant outage alert needs a second route out (4G dongle or hotspot). Brian knows.
- No per-target "active hours" (Plasmas run 24/7, so not needed now).
- The lights app logs offline events without a duration; the dashboard estimates it. An optional
  one-line change in xmas-lights `device/app/server.py` `_compare()` could log it (not needed).
- Dashboard `Run speed test` and the Speedtest Tracker env names: see verification list.
- No automated tests for `app/app.py` itself (only `alerts.py`); manual testing used a fake `ping` script
  and a fake lights server. Consider adding pytest-style tests using Flask's test client.

## Local development without the Pi

`app/app.py` needs `ping`/`traceroute` on PATH and a `targets.toml`. To test on a laptop: set
`TARGETS_FILE`, `DB_FILE` and `PORT`, optionally put fake `ping`/`traceroute` scripts first on `PATH`, and
point `[lights] url` at a small fake server that returns `{"next": N, "lines": [...], "board": "X"}`. Log
lines look like `2026-12-14 19:00:00.123  health  Plasma1: last heard 1.2 s ago, signal -62, up 3000 s,
joined 3 times, ...` (kind padded to 7 chars; a `!` replaces the leading space for bad lines).

## Style

Small, readable Python; stdlib where possible; no frontend build step; comments explain *why*. Commit
messages say what changed and why. After changes: run the unit tests, check the page JS parses, and
re-run the relevant verification items on the Pi.
