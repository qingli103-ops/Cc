"""Quote columns worked out from daily bars, matching the names the monitor page reads.

A bar series is a dict of equal-length lists: d (ISO dates), o, h, l, c, v.
"""
from datetime import date, timedelta


def ema(x, n):
    if len(x) < n:
        return None
    e = sum(x[:n]) / n
    k = 2 / (n + 1)
    for v in x[n:]:
        e = v * k + e * (1 - k)
    return e


def sma(x, n):
    return sum(x[-n:]) / n if len(x) >= n else None


def rma(x, n):
    """Wilder smoothing, seeded with a simple mean."""
    if len(x) < n:
        return None
    r = sum(x[:n]) / n
    for v in x[n:]:
        r = (r * (n - 1) + v) / n
    return r


def true_ranges(b):
    h, l, c = b["h"], b["l"], b["c"]
    return [h[0] - l[0]] + [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])) for i in range(1, len(c))]


def rsi(c, n=14):
    if len(c) <= n:
        return None
    ch = [c[i] - c[i - 1] for i in range(1, len(c))]
    up, dn = rma([max(x, 0) for x in ch], n), rma([max(-x, 0) for x in ch], n)
    return 100.0 if dn == 0 else 100 - 100 / (1 + up / dn)


def ago(d, days):
    return (date.fromisoformat(d) - timedelta(days=days)).isoformat()


def close_at(b, d):
    """Last close on or before date d."""
    for i in range(len(b["d"]) - 1, -1, -1):
        if b["d"][i] <= d:
            return b["c"][i]
    return None


def rnd(v, n):
    return None if v is None else round(v, n)


def pct(a, b):
    return None if a is None or not b else (a / b - 1) * 100


def carry(b, n):
    """What later runs need from the first n bars: smoothed values that depend on past highs and lows, and ten volumes."""
    x = {k: v[:n] for k, v in b.items()}
    tr = true_ranges(x)
    return {"d": x["d"][-1], "c": x["c"][-1], "atr": rma(tr, 14), "a10": rma(tr, 10), "e200": ema(x["c"], 200), "v": [k or 0 for k in x["v"][-10:]]}


def close_row(old, days, c, bars, whole=None, year=None):
    """The row for the last date of days from two years of closes, the state kept earlier, and the bars since.

    bars: {date: (open, high, low, close, volume)}; open and volume may be None. The state moves on through the date
    whole (all of them by default). year: the 52-week high and low, when the source gives them. None when a session
    since the state was kept has no bar: that needs full history.
    """
    st = dict(old.get("st") or {})
    if st.get("d") not in days or len(c) < 210:
        return None
    new = days[days.index(st["d"]) + 1:]
    if not new or any(d not in bars or None in bars[d][1:4] for d in new) or abs(c[days.index(st["d"])] / st["c"] - 1) > .01:
        return None
    vols = list(st.get("v") or [st.get("v10") or 0] * 10)
    keep, ath, atl = st, old.get("ath"), old.get("atl")
    for d in new:
        o, h, l, last, v = bars[d]
        h, l = max(h, last), min(l, last)
        pc, avg = st["c"], sum(vols) / len(vols) if vols else 0
        tr = max(h - l, abs(h - pc), abs(l - pc))
        step = lambda k, n: None if st.get(k) is None else (st[k] * (n - 1) + tr) / n  # noqa: E731
        st = {"d": d, "c": last, "atr": step("atr", 14), "a10": step("a10", 10),
              "e200": None if st.get("e200") is None else last * 2 / 201 + st["e200"] * 199 / 201}
        ath, atl = max(ath, h) if ath else None, min(atl, l) if atl else None
        rvol = v / avg if v and avg else None
        vols = (vols + [v or avg])[-10:]
        st["v"] = vols
        if whole is None or d <= whole:
            keep = st
    row = quote_row(old["symbol"], old["name"], {"d": days, "c": c, "o": c, "h": c, "l": c, "v": [0] * len(c)})
    hi52, lo52 = year or (old["hi52"], old["lo52"])
    row.update(
        volume=v or 0, rvol=rnd(rvol, 2), ath=rnd(ath, 4), atl=rnd(atl, 4),
        hi52=rnd(max(hi52, *(max(bars[d][1], bars[d][3]) for d in new)), 4), lo52=rnd(min(lo52, *(min(bars[d][2], bars[d][3]) for d in new)), 4),
        atr=rnd(st["atr"], 4), ema200=rnd(st["e200"], 4),
        kc_up=None if st["a10"] is None else rnd(row["ema20"] + 2 * st["a10"], 4), kc_lo=None if st["a10"] is None else rnd(row["ema20"] - 2 * st["a10"], 4),
        gap=rnd(pct(o, pc), 2), day_o=rnd(o, 4), day_h=rnd(h, 4), day_l=rnd(l, 4), st=keep)
    return row


def quote_row(symbol, name, b, ath=None, atl=None):
    """One row of quote and technical columns for the last bar of b."""
    c, h, l, v = b["c"], b["h"], b["l"], b["v"]
    last, d = c[-1], b["d"][-1]
    prev = c[-2] if len(c) > 1 else None
    yr_ago = ago(d, 365)
    yr = [i for i in range(len(c)) if b["d"][i] > yr_ago]
    hi52, lo52 = max(h[i] for i in yr), min(l[i] for i in yr)
    mid = sma(c, 20)
    sd = (sum((x - mid) ** 2 for x in c[-20:]) / 20) ** 0.5 if mid is not None else None
    tr = true_ranges(b)
    e20, a10 = ema(c, 20), rma(tr, 10)
    vols = [x or 0 for x in v[-11:-1]]
    avg = sum(vols) / len(vols) if vols else 0
    row = {
        "symbol": symbol, "ticker": symbol.split(":")[-1], "name": name, "date": d,
        "close": rnd(last, 4), "change": rnd(pct(last, prev), 2), "volume": v[-1],
        "ath": rnd(max(ath, hi52), 4) if ath else None, "atl": rnd(min(atl, lo52), 4) if atl else None,
        "hi52": rnd(hi52, 4), "lo52": rnd(lo52, 4),
        "ema20": rnd(e20, 4), "ema50": rnd(ema(c, 50), 4), "ema200": rnd(ema(c, 200), 4),
        "sma50": rnd(sma(c, 50), 4), "sma200": rnd(sma(c, 200), 4),
        "atr": rnd(rma(tr, 14), 4), "rsi": rnd(rsi(c), 1),
        "rvol": rnd(v[-1] / avg, 2) if avg and v[-1] else None,
        "bb_up": rnd(mid + 2 * sd, 4) if mid is not None else None,
        "bb_lo": rnd(mid - 2 * sd, 4) if mid is not None else None,
        "kc_up": rnd(e20 + 2 * a10, 4) if e20 is not None and a10 is not None else None,
        "kc_lo": rnd(e20 - 2 * a10, 4) if e20 is not None and a10 is not None else None,
        "gap": rnd(pct(b["o"][-1], prev), 2), "pre": None, "post": None,
        "feed": "saved", "day_o": rnd(b["o"][-1], 4), "day_h": rnd(h[-1], 4), "day_l": rnd(l[-1], 4),
    }
    # Trading sessions back; for something that trades every day, the same span in calendar days.
    daily = any(date.fromisoformat(x).weekday() > 4 for x in b["d"][-7:])
    for k, bars, days in (("perf_w", 5, 7), ("perf_1m", 21, 30), ("perf_3m", 63, 91), ("perf_6m", 126, 182), ("perf_y", 252, 365)):
        n = days if daily else bars
        row[k] = rnd(pct(last, c[-1 - n]), 2) if len(c) > n else None
    row["perf_ytd"] = rnd(pct(last, close_at(b, f"{int(d[:4]) - 1}-12-31")), 2) if b["d"][0] < d[:4] else None
    return row
