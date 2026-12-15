"""Data for the dashboard's Trends section: pure functions over rows from the database.

Buckets are either a number of seconds or "day" (a local calendar day, so a day bar runs
midnight to midnight even across the clock change).
"""
import time

DAY = "day"
# Chart 1 categories, from the outside in. A minute is counted once, under the layer nearest home
# that lost packets: a home-network fault also cuts the internet, so it must not count twice.
CATS = ("line", "internet", "hub", "home", "wifi")
NEAREST_FIRST = (("lan", "home"), ("hub", "hub"), ("wan", "internet"))


def bucket_start(ts, step):
    if step == DAY:
        t = time.localtime(ts)
        return int(time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1)))
    return int(ts) // step * step


def buckets(since, until, step):
    """Start times of every bucket from the one holding `since` to the one holding `until`."""
    out, b = [], bucket_start(since, step)
    while b <= until:
        out.append(b)
        b = bucket_start(b + (26 * 3600 if step == DAY else step), step)   # 26 h: safe over clock changes
    return out


def steps_for(days):
    """(bar step, line step) for a range: bars per hour for a day, per day beyond."""
    if days <= 1:
        return 3600, 900
    if days <= 7:
        return DAY, 3600
    if days <= 30:
        return DAY, 3 * 3600
    return DAY, 6 * 3600


def drop_counts(keys, step, loss_minutes, layer_of, fault_times, wifi_drop_times):
    """Chart 1. loss_minutes: (ts, check name) for every stored minute where a check lost pings.
    Returns {category: [count per bucket]}: minutes with loss for line/internet/hub/home,
    minutes with a Virgin line fault for 'line', board drop-outs for 'wifi'."""
    idx = {k: i for i, k in enumerate(keys)}
    out = {c: [0] * len(keys) for c in CATS}

    def add(cat, ts):
        i = idx.get(bucket_start(ts, step))
        if i is not None:
            out[cat][i] += 1

    lost = {}
    for ts, name in loss_minutes:
        layer = layer_of.get(name)
        if layer:
            lost.setdefault(ts // 60 * 60, set()).add(layer)
    for minute, layers in lost.items():
        for layer, cat in NEAREST_FIRST:
            if layer in layers:
                add(cat, minute)
                break
    for minute in {int(ts) // 60 * 60 for ts in fault_times}:   # faults come in bursts: count minutes
        add("line", minute)
    for ts in wifi_drop_times:
        add("wifi", ts)
    return out


def heatmap(drops):
    """Chart 2. drops: (ts, board) for each time a lights board went offline.
    Returns {board: [count for each hour of the day 0-23]}."""
    out = {}
    for ts, board in drops:
        out.setdefault(board, [0] * 24)[time.localtime(ts).tm_hour] += 1
    return dict(sorted(out.items()))


def loss_lines(keys, rows):
    """Chart 3. rows: (bucket ts, name, sent, lost) already summed per bucket.
    Returns {name: [loss % per bucket, None where nothing was sent]}."""
    idx = {k: i for i, k in enumerate(keys)}
    out = {}
    for ts, name, sent, lost in rows:
        line = out.setdefault(name, [None] * len(keys))
        i = idx.get(ts)
        if i is not None and sent:
            line[i] = round(100.0 * lost / sent, 2)
    return out


HUB_WORST = {"us_pmax": max, "us_pmin": min, "ds_pmin": min, "ds_pmax": max, "ds_snr_min": min, "ofdm_mer": min}


def hub_series(keys, step, readings):
    """Chart 4. readings: (ts, summary dict). Each bucket keeps the worst value seen in it, which is
    what matters as evidence: the highest upstream power, the lowest SNR, ..."""
    idx = {k: i for i, k in enumerate(keys)}
    out = {f: [None] * len(keys) for f in HUB_WORST}
    for ts, s in readings:
        i = idx.get(bucket_start(ts, step))
        if i is None:
            continue
        for f, worst in HUB_WORST.items():
            v = s.get(f)
            if v is not None:
                out[f][i] = v if out[f][i] is None else worst(out[f][i], v)
    return out


def speed_points(results, since):
    """Chart 5. results: Speedtest Tracker API rows. Returns [[ts, down Mbps, up Mbps, ping ms]]
    for completed tests since `since`, oldest first."""
    pts = []
    for r in results:
        if r.get("status") != "completed":
            continue
        try:
            ts = int(time.mktime(time.strptime(r["created_at"], "%Y-%m-%d %H:%M:%S")))
        except (KeyError, TypeError, ValueError):
            continue
        if ts < since:
            continue
        down, up = r.get("download_bits"), r.get("upload_bits")
        pts.append([ts, round(down / 1e6, 1) if down else None, round(up / 1e6, 1) if up else None,
                    round(r["ping"], 1) if r.get("ping") is not None else None])
    return sorted(pts)
