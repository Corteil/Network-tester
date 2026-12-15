# Network change log

Record every change here with date and time so graphs can be compared before and after.

- 2026-12-14: Repo created. Network at this point: TP-Link PX50 router + two Deco units
  (one on a wireless link), Virgin Hub in modem mode. Baseline monitoring not started yet.
- 2026-12-15 01:29: **Baseline started** on xmas-pi (dashboard, Smokeping, Speedtest Tracker, Uptime Kuma 2).
  Measured setup, which corrects the entry above:
  - The Virgin Hub is in **router mode**, not modem mode, so it is double NAT behind the main Deco.
    It is monitored as its own `hub` layer.
  - Main Deco wired. There are two satellite Decos, Bedroom and Toy room. Bedroom pings about 5-10 ms
    against about 1 ms for the others, so it is probably the one on the wireless link.
  - xmas-pi is on Ethernet and also on Wi-Fi, which the lights boards and Echos use.
  - First speed test: 940 Mbps down, 99 Mbps up, 15 ms ping.
  - Three lights boards (Dots, Long dots, Short dots) are off the network and not monitored.
  - Hub reboot test at 23:00 on 2026-12-14: the hub was down about 3 min and the internet about
    4 min, and the main and Bedroom Decos dropped briefly as the hub came back.
