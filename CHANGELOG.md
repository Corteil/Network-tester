# Network change log

Record every change here with date and time so graphs can be compared before and after.

- 2026-12-14: Repo created. Network at this point: TP-Link PX50 router + two Deco units
  (one on a wireless link), Virgin Hub in modem mode. Baseline monitoring not started yet.
- 2026-12-15 01:29: **Baseline started** on xmas-pi (dashboard, Smokeping, Speedtest Tracker, Uptime Kuma 2).
  Measured setup:
  - Virgin Hub 3 (ARRIS): it was still in **router mode** when monitoring started (double NAT behind the
    main Deco). At the reset at 23:00 on 2026-12-14 it was switched to **modem mode**, so it is now a
    bridge and the main Deco is the only router. It is monitored as its own `hub` layer, at its
    modem-mode status address.
  - Main Deco wired. There are two satellite Decos, Bedroom and Toy room. Bedroom pings about 5-10 ms
    against about 1 ms for the others, so it is probably the one on the wireless link.
  - xmas-pi is on Ethernet and also on Wi-Fi, which the lights boards and Echos use.
  - First speed test: 940 Mbps down, 99 Mbps up, 15 ms ping.
  - Three lights boards (Dots, Long dots, Short dots) are off the network and not monitored.
  - Hub reset at 23:00 on 2026-12-14 (the mode change above): the hub was down about 3 min and the
    internet about 4 min, and the main and Bedroom Decos dropped briefly as the hub came back.
  - The hub's own log shows line faults (Loss of Sync and T3 ranging time-outs): one each on 5, 8, 9
    and 13 Dec, and 9 at 22:19 on 14 Dec. At that time the dashboard saw about 500 ms pings and 25%
    loss to the internet while the LAN and hub stayed clean, so it was the Virgin line itself.
    Upstream power is high (47.8 to 52.3 dBmV); downstream power, SNR and errors are fine.
- 2027-01-01: **The Decos were replaced by one GL.iNet Flint 2** (GL-MT6000), the only router now; the three
  Decos are off. The Virgin hub stays in modem mode. The Main Deco's check became "Flint" and its history
  carries on; the Bedroom and Toy room Deco checks were removed.
  - WiFi heartbeats from two Picos: front bedroom (Pico 2 W) and workshop (Pico W, very weak signal at first).
  - Christmas lights packed away: only Unicorn and Giraffe are checked and logged (`[lights] only`).
- 2027-01-02, about 08:30: **Wired Zyxel NWA50AX access point added in the workshop**, with the same WiFi names as
  the Flint. The workshop Pico's signal went from about -90 dBm to about -32 dBm. Overnight before the change
  (20:35 to 08:08) the Pico had no drop-outs over a minute, at a typical -88 dBm. The access point now has its
  own check, "Workshop Zyxel", in the `lan` layer and in Smokeping.
