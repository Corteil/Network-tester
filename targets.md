# Monitoring targets

Fill this in at home, then mirror it into Uptime Kuma and `smokeping/Targets`.

| Layer | Name | Address | Check | Notes |
|-------|------|---------|-------|-------|
| WAN | Cloudflare | 1.1.1.1 | ping 1s | |
| WAN | Google | 8.8.8.8 | ping 1s | |
| WAN | ISP first hop | ? | ping 1s | `traceroute -n 1.1.1.1` |
| WAN | DNS lookup | via router | DNS | resolve example.com |
| WAN | HTTP | https://www.cloudflare.com | HTTP | |
| LAN | Router / main Deco | 192.168.1.1 | ping 1s | |
| LAN | Second Deco | ? | ping 1s | the one on the wireless link |
| WiFi | Plasma 1 | ? | ping 1s | location: ? |
| WiFi | Plasma 2 | ? | ping 1s | location: ? |
| WiFi | Workshop Pico W | n/a | Kuma push | see `pico/` |

## How to read the results

- Everything drops together (WAN + LAN + WiFi): router or its power/cable.
- Only WAN targets drop: ISP / Virgin line. Check the hub signal page.
- LAN fine, one Plasma drops: that WiFi node or its backhaul.
- All Plasmas drop, wired targets fine: WiFi/AP problem.

## Reservations

DHCP reservations to create on the router (so targets never move):
xmas-pi, each Plasma, workshop Pico W, second Deco.
