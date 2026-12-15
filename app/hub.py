"""Cable line status from a Virgin Media Hub 3 (ARRIS TG2492), read without a login.

In modem mode the hub's status page (http://192.168.100.1) loads its numbers from
/php/ajaxGet_device_networkstatus_data.php, which answers without a password. The reply is a JSON
list; the parts used here (checked on a real Hub 3, firmware of Oct 2026):

  [20] downstream SC-QAM channels: [id, freq Hz, power dBmV, SNR dB, modulation, lock, SNR, corrected, uncorrectable]
  [21] upstream channels:          [id, freq Hz, power dBmV, symbol rate, modulation, type, ...]
  [22] event log, newest first:    [time "Mon Dec 14 23:03:55 2026", priority, text]
  [23] DOCSIS 3.1 OFDM downstream: [id, ..., lock, MER dB, power dBmV, ...]

Tables 20-23 arrive as JSON strings inside the list. Anything missing or odd is skipped, so a
firmware change makes fields go blank rather than crashing the dashboard.
Pure functions here; the polling thread and storage live in app.py.
"""
import json
import re
import time

STATUS_PATH = "/php/ajaxGet_device_networkstatus_data.php"

# Ranges commonly quoted for Virgin Media hubs. Outside them the line is worth reporting to Virgin.
LIMITS = {
    "ds_power": (-6.0, 10.0),    # downstream power, dBmV
    "ds_snr_min": 33.0,          # downstream SNR, dB (QAM256)
    "us_power": (35.0, 51.0),    # upstream power, dBmV: high = the hub is shouting to be heard
}
FAULT_PRIORITY = 3   # syslog-style: 3 = error (Loss of Sync, T3/T4 time-outs); 5-6 are routine notices

_PRIVATE = re.compile(r";\s*(CM-MAC|CMTS-MAC)=.*$")   # MAC addresses: not needed, keep them out of the DB


def num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _table(raw, i):
    v = raw[i] if isinstance(raw, list) and len(raw) > i else None
    if isinstance(v, str) and v.startswith("["):
        try:
            v = json.loads(v)
        except ValueError:
            return []
    return [r for r in v if isinstance(r, list)] if isinstance(v, list) else []


def _col(rows, i):
    return [x for x in (num(r[i]) for r in rows if len(r) > i) if x is not None]


def _span(vals):
    return (round(min(vals), 1), round(max(vals), 1)) if vals else (None, None)


def summary(raw):
    """One reading: the numbers worth keeping, as a flat dict (None where the hub gave nothing)."""
    ds, us, ofdm = _table(raw, 20), _table(raw, 21), _table(raw, 23)
    ds_pmin, ds_pmax = _span(_col(ds, 2))
    snr_min, snr_max = _span(_col(ds, 3))
    us_pmin, us_pmax = _span(_col(us, 2))
    corr, uncorr = _col(ds, 7), _col(ds, 8)
    s = {
        "ds_n": len(ds), "ds_locked": sum(1 for r in ds if len(r) > 5 and r[5] == "Locked"),
        "ds_pmin": ds_pmin, "ds_pmax": ds_pmax, "ds_snr_min": snr_min, "ds_snr_max": snr_max,
        "ds_corr": int(sum(corr)) if corr else None, "ds_uncorr": int(sum(uncorr)) if uncorr else None,
        "us_n": len(us), "us_pmin": us_pmin, "us_pmax": us_pmax,
        "ofdm_mer": None, "ofdm_power": None,
    }
    if ofdm and len(ofdm[0]) > 8:
        s["ofdm_mer"], s["ofdm_power"] = num(ofdm[0][7]), num(ofdm[0][8])
    return s


def events(raw):
    """The hub's event log as [(ts, priority, text)], oldest first. Entries stamped before the hub
    had the time (1970) are dropped: they cannot be placed on a chart."""
    out = []
    for r in _table(raw, 22):
        if len(r) < 3:
            continue
        try:
            ts = int(time.mktime(time.strptime(" ".join(str(r[0]).split()), "%a %b %d %H:%M:%S %Y")))
        except ValueError:
            continue
        if ts < 1577836800:      # before 2020: clock not set yet
            continue
        prio = int(num(r[1]) or 0)
        text = _PRIVATE.sub("", str(r[2])).strip().rstrip(";.").strip()[:200]
        out.append((ts, prio, text))
    return sorted(set(out))


def judge(s):
    """Plain verdicts on a summary: {field: 'ok' | 'warn'}, only for fields with a value."""
    v = {}
    lo, hi = LIMITS["ds_power"]
    if s.get("ds_pmin") is not None:
        v["ds_power"] = "ok" if s["ds_pmin"] >= lo and s["ds_pmax"] <= hi else "warn"
    if s.get("ds_snr_min") is not None:
        v["ds_snr"] = "ok" if s["ds_snr_min"] >= LIMITS["ds_snr_min"] else "warn"
    lo, hi = LIMITS["us_power"]
    if s.get("us_pmin") is not None:
        v["us_power"] = "ok" if s["us_pmin"] >= lo and s["us_pmax"] <= hi else "warn"
    if s.get("ds_n"):
        v["ds_locked"] = "ok" if s["ds_locked"] == s["ds_n"] else "warn"
    return v


def counter_rise(first, last):
    """Growth of a cumulative error counter between two readings. The hub zeroes its counters when
    it restarts, so a drop means 'restarted': count from zero."""
    if first is None or last is None:
        return None
    return last - first if last >= first else last


WHY = {"us_power": "High upstream power means the hub has to shout to be heard: usually the cable, a "
                   "connector or a splitter.",
       "ds_power": "Usually the cable, a connector or a splitter.",
       "ds_snr": "Noise on the line: usually a cable or connector problem.",
       "ds_locked": "The hub has lost some channels."}


def describe(s):
    """{field: one-line reading with its usual range}, for phone alerts."""
    def r(a, b):
        return "%.1f" % a if a == b else "%.1f to %.1f" % (a, b)
    out = {}
    if s.get("us_pmin") is not None:
        out["us_power"] = "Upstream power %s dBmV (fine %g to %g)." % (r(s["us_pmin"], s["us_pmax"]), *LIMITS["us_power"])
    if s.get("ds_pmin") is not None:
        out["ds_power"] = "Downstream power %s dBmV (fine %g to %g)." % (r(s["ds_pmin"], s["ds_pmax"]), *LIMITS["ds_power"])
    if s.get("ds_snr_min") is not None:
        out["ds_snr"] = "Downstream SNR lowest %.1f dB (fine above %g)." % (s["ds_snr_min"], LIMITS["ds_snr_min"])
    if s.get("ds_n"):
        out["ds_locked"] = "%d of %d downstream channels locked." % (s["ds_locked"], s["ds_n"])
    return out
