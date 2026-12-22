#!/usr/bin/env python3
"""Build the saved market data the equity monitor page opens on. Standard library only.

    python3 refresh_feed.py --out DIR [--prev DIR] [--mode quick|full] [--symbols NYSE:BA,...]

full   everything, with the daily bars of every chart ticker: about 400 requests, once a day after the close
quick  prices, breadth, market headlines and the main tickers' 5-minute bars: about 70 requests, for use
       during the day. It leans on what the last full run kept.

--prev holds what is stored now (snap__latest.json, feed__extra.json). Anything the source refuses
keeps its last good value from there, so a rate limit makes data older, never blank.

The source limits requests by network address. One request goes out at a time, with a pause
between; a 429 stops everything for a wait that grows until a request gets through. Answers are cached in DIR/cache, so a run
that is cut short picks up where it stopped.
"""
import argparse
import csv
import hashlib
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from indicators import carry, light_row, quote_row, rnd  # noqa: E402

NY = ZoneInfo("America/New_York")
HOST = "https://query1.finance.yahoo.com"
AGENT = "equity-monitor-refresh/1.0"
CONSTITUENTS = "https://raw.githubusercontent.com/datasets/s-and-p-500-companies/main/data/constituents.csv"
HERE = os.path.dirname(os.path.abspath(__file__))

SOURCE_OF = {"SP:SPX": "^GSPC", "NASDAQ:NDX": "^NDX", "TVC:RUT": "^RUT", "TVC:VIX": "^VIX", "TVC:US10Y": "^TNX",
             "TVC:DXY": "DX-Y.NYB", "NYMEX:CL1!": "CL=F", "CME_MINI:ES1!": "ES=F", "CME_MINI:NQ1!": "NQ=F",
             "TVC:US02Y": None, "BITSTAMP:BTCUSD": "BTC-USD"}
EXCHANGE = {"NMS": "NASDAQ", "NGM": "NASDAQ", "NCM": "NASDAQ", "NYQ": "NYSE", "PCX": "AMEX", "ASE": "AMEX", "BTS": "CBOE"}
NO_INTRADAY = {"TVC:US10Y", "TVC:DXY", "TVC:US02Y", "TVC:VIX"}
NO_NEWS = NO_INTRADAY | {"CME_MINI:ES1!", "CME_MINI:NQ1!"}
MAIN = ["SP:SPX", "NASDAQ:NDX", "AMEX:SPY", "NASDAQ:QQQ", "AMEX:IWM", "NASDAQ:SMH", "NASDAQ:NVDA", "NASDAQ:AAPL", "NASDAQ:MSFT", "NASDAQ:GOOGL",
        "NASDAQ:AMZN", "NASDAQ:META", "NASDAQ:TSLA", "NASDAQ:AVGO", "CME_MINI:ES1!", "CME_MINI:NQ1!"]
MARKET_NEWS = ["^GSPC", "^IXIC", "Federal Reserve", "stock market", "SPY"]


class Feed:
    def __init__(self, cache, pause, minutes, ttl):
        self.cache, self.pause, self.ttl = cache, pause, ttl
        self.stop_at = time.time() + minutes * 60
        self.next_at = 0.0
        self.wait = 4.0
        self.stats = {"sent": 0, "cached": 0, "limited": 0, "failed": 0, "skipped": 0}
        os.makedirs(cache, exist_ok=True)

    def get(self, url):
        """The answer's text, or None when the source has nothing for this address or time is up."""
        f = os.path.join(self.cache, hashlib.sha1(url.encode()).hexdigest())
        if os.path.exists(f) and time.time() - os.path.getmtime(f) < self.ttl:
            self.stats["cached"] += 1
            with open(f, encoding="utf-8") as h:
                return h.read()
        for _ in range(10):
            now = time.time()
            if max(now, self.next_at) > self.stop_at:
                self.stats["skipped"] += 1
                return None
            time.sleep(max(0.0, self.next_at - now))
            self.next_at = time.time() + self.pause
            self.stats["sent"] += 1
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": AGENT}), timeout=20) as r:
                    text = r.read().decode("utf-8")
                self.wait = 4.0
                with open(f, "w", encoding="utf-8") as h:
                    h.write(text)
                return text
            except urllib.error.HTTPError as e:
                if e.code == 429:
                    self.stats["limited"] += 1
                    asked = e.headers.get("Retry-After") or ""
                    self.next_at = time.time() + (int(asked) if asked.isdigit() else self.wait)
                    self.wait = min(60.0, self.wait * 1.7)
                elif e.code in (400, 404, 422):
                    self.stats["failed"] += 1
                    return None
                else:
                    self.next_at = time.time() + 5
            except (urllib.error.URLError, TimeoutError, ConnectionError):
                self.next_at = time.time() + 5
        self.stats["failed"] += 1
        return None

    def json(self, path, **query):
        text = self.get(HOST + path + "?" + urllib.parse.urlencode(query))
        try:
            return json.loads(text) if text else None
        except ValueError:
            return None


def source_symbol(symbol):
    if symbol in SOURCE_OF:
        return SOURCE_OF[symbol]
    return symbol.split(":")[-1].replace(".", "-")


def key_of(symbol):
    return symbol.split(":")[-1].replace("!", "~")


def chart(feed, symbol, span, step):
    j = feed.json("/v8/finance/chart/" + urllib.parse.quote(symbol, safe=""), range=span, interval=step)
    res = ((j or {}).get("chart") or {}).get("result") or []
    if not res or not res[0].get("timestamp"):
        return None
    return res[0]


def daily(res):
    """Clean daily bars: one per local trading date, no gaps left as nulls."""
    tz = ZoneInfo(res["meta"].get("exchangeTimezoneName") or "America/New_York")
    q = res["indicators"]["quote"][0]
    by = {}
    for i, t in enumerate(res["timestamp"]):
        o, h, l, c = (q[k][i] for k in ("open", "high", "low", "close"))
        if c is None:
            continue
        o, h, l = o or c, h or c, l or c
        by[datetime.fromtimestamp(t, tz).date().isoformat()] = (o, max(h, o, c), min(l, o, c), c, q["volume"][i] or 0)
    days = sorted(by)
    out = {"d": days}
    for n, k in enumerate("ohlcv"):
        out[k] = [by[d][n] for d in days]
    return out


def pack_daily(b, source, keep=520):
    start = date.fromisoformat(b["d"][-keep:][0])
    r = lambda x: float(f"{x:.6g}")  # noqa: E731
    return {"start": start.isoformat(), "y": source, "d": [(date.fromisoformat(x) - start).days for x in b["d"][-keep:]],
            **{k: [r(x) for x in b[k][-keep:]] for k in "ohlc"}, "v": [int(float(f"{x:.4g}")) for x in b["v"][-keep:]]}


def sessions(res):
    """Regular-session 5-minute bars by New York date; m is the bar's place, counted from 9:30."""
    q = res["indicators"]["quote"][0]
    by = {}
    for i, t in enumerate(res["timestamp"]):
        n = datetime.fromtimestamp(t, NY)
        slot, odd = divmod(n.hour * 60 + n.minute - 570, 5)
        row = [q[k][i] for k in ("open", "high", "low", "close")]
        if odd or not 0 <= slot < 78 or n.weekday() > 4 or None in row:
            continue
        s = by.setdefault(n.date().isoformat(), {"m": [], "o": [], "h": [], "l": [], "c": [], "v": []})
        s["m"].append(slot)
        for k, x in zip("ohlc", row):
            s[k].append(float(f"{x:.6g}"))
        s["v"].append(int(q["volume"][i] or 0))
    return [{"d": d, **by[d]} for d in sorted(by)]


def session_vwap(s):
    vol = sum(s["v"])
    if not vol:
        return None
    return sum((s["h"][i] + s["l"][i] + s["c"][i]) / 3 * s["v"][i] for i in range(len(s["v"]))) / vol


def headlines(j):
    out = []
    for n in (j or {}).get("news") or []:
        if n.get("title") and n.get("providerPublishTime"):
            out.append({"id": n["uuid"][:18], "t": n["providerPublishTime"], "h": n["title"][:180], "p": n.get("publisher"), "u": n.get("link"),
                        "s": ", ".join((n.get("relatedTickers") or [])[:5]) or None})
    return out


def constituents(feed):
    """S&P 500 members: today's list, or the copy kept beside this script."""
    text = feed.get(CONSTITUENTS)
    if text and text.count("\n") > 450:
        return [r["Symbol"] for r in csv.DictReader(io.StringIO(text))]
    with open(os.path.join(HERE, "sp500.csv"), encoding="utf-8") as f:
        return [x.strip() for x in f if x.strip()]


def closes_of(feed, names):
    """Two years of closes and the day's figures, twenty tickers a request."""
    out = {}
    for i in range(0, len(names), 20):
        j = feed.json("/v7/finance/spark", symbols=",".join(names[i:i + 20]), range="2y", interval="1d")
        for r in ((j or {}).get("spark") or {}).get("result") or []:
            res = (r.get("response") or [{}])[0]
            if not res.get("timestamp"):
                continue
            tz = ZoneInfo(res["meta"].get("exchangeTimezoneName") or "America/New_York")
            c = res["indicators"]["quote"][0].get("close") or []
            out[r["symbol"]] = (res["meta"], {datetime.fromtimestamp(t, tz).date().isoformat(): x for t, x in zip(res["timestamp"], c) if x is not None})
    return out


def breadth(feed, names, calendar):
    """Share of the S&P 500 above its 50- and 200-day averages and net advances, one value per session."""
    names = [n.replace(".", "-") for n in names]
    got = closes_of(feed, names)
    closes = {k: by for k, (_, by) in got.items()}
    places = {k: m.get("exchangeName") for k, (m, _) in got.items()}
    out = {"n": len(closes), "s5fi": [], "s5th": [], "add": []}
    if len(closes) < 0.9 * len(names):
        return out, places
    tally = {d: [0, 0, 0, 0, 0, 0] for d in calendar}
    for by in closes.values():
        days = [d for d in calendar if d in by]
        x = [by[d] for d in days]
        run50 = run200 = 0.0
        for i, d in enumerate(days):
            run50 += x[i] - (x[i - 50] if i >= 50 else 0)
            run200 += x[i] - (x[i - 200] if i >= 200 else 0)
            t = tally[d]
            if i >= 49:
                t[0] += x[i] > run50 / 50
                t[1] += 1
            if i >= 199:
                t[2] += x[i] > run200 / 200
                t[3] += 1
            if i:
                t[4] += (x[i] > x[i - 1]) - (x[i] < x[i - 1])
                t[5] += 1
    need = 0.85 * len(closes)
    for d in calendar[-260:]:
        t = tally[d]
        if t[1] >= need:
            out["s5fi"].append([d, round(100 * t[0] / t[1], 1)])
        if t[3] >= need:
            out["s5th"].append([d, round(100 * t[2] / t[3], 1)])
        if t[5] >= need:
            out["add"].append([d, t[4]])
    return out, places


def price_time(at, made):
    """What the page may call the prices' time: the market's own clock while it is open, else when this was built."""
    if not at:
        return None
    at = datetime.fromtimestamp(at, NY)
    open_now = at.date() == made.astimezone(NY).date() and at.hour < 16
    return (at.astimezone(timezone.utc) if open_now else made).replace(microsecond=0).isoformat()


def load(folder, name):
    try:
        with open(os.path.join(folder, name), encoding="utf-8") as f:
            j = json.load(f)
        return j.get("data", j) if set(j) <= {"data", "id", "version", "updatedAt", "exists", "path"} else j
    except (OSError, ValueError, TypeError):
        return {}


def read_saved(specs):
    """{"snap/latest": (document, version)} from the page's collections: snap=/path feed=/path.

    A path is a folder of ID.json documents, or one file with a line for each {"id", "data", "version"}.
    """
    out = {}
    for spec in specs:
        name, _, path = spec.partition("=")
        if os.path.isdir(path):
            for f in sorted(os.listdir(path)):
                if f.endswith(".json"):
                    with open(os.path.join(path, f), encoding="utf-8") as h:
                        out[name + "/" + f[:-5]] = (json.load(h), None)
            continue
        with open(path, encoding="utf-8") as f:
            for line in f:
                if line.startswith("{"):
                    j = json.loads(line)
                    if "id" in j and "data" in j:
                        out[name + "/" + j["id"]] = (j["data"], j.get("version"))
    return out


def listed(saved):
    """Tickers on the page's watchlist and in its portfolio."""
    p = saved.get("dash/params", ({}, 0))[0]
    found = [s for k in ("custom", "pf") for s in (p.get(k) or [])]
    found += [x for x in saved.get("user/monitor", ({}, 0))[0].get("tickers") or []]
    found += [h.get("sym") for h in saved.get("user/portfolio", ({}, 0))[0].get("holdings") or []]
    return [s for s in dict.fromkeys(found) if isinstance(s, str) and re.fullmatch(r"[A-Z_]+:[A-Z0-9.!]+", s)]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--prev", default="")
    ap.add_argument("--saved", nargs="*", default=[], help="in place of --prev: the page's collections as saved files, snap=PATH feed=PATH dash=PATH")
    ap.add_argument("--mode", choices=["quick", "full"], default="quick")
    ap.add_argument("--symbols", default="", help="your watchlist and holdings, EXCHANGE:TICKER, comma-separated")
    ap.add_argument("--minutes", type=float, default=15, help="stop asking after this long and keep last good values")
    ap.add_argument("--pause", type=float, default=0.5)
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    saved = read_saved(a.saved)
    was_saved = lambda path: saved[path][0] if path in saved else load(a.prev, path.replace("/", "__") + ".json")  # noqa: E731
    prev, prevx = was_saved("snap/latest"), was_saved("feed/extra")
    if not prev.get("quotes"):
        sys.exit("needs the page's snap/latest document: it lists which symbols the page shows")
    feed = Feed(os.path.join(a.out, "cache"), a.pause, a.minutes, 3600 if a.mode == "full" else 600)
    made = datetime.now(timezone.utc).replace(microsecond=0)
    docs, kept = {}, []

    old = {r["symbol"]: r for k in ("quotes", "custom", "pf_quotes", "sectors") for r in prev.get(k) or []}
    groups = {k: [r["symbol"] for r in prev[k]] for k in ("quotes", "sectors")}
    mine = [s for s in dict.fromkeys([r["symbol"] for k in ("custom", "pf_quotes") for r in prev.get(k) or []]
                                     + listed(saved) + [s.strip().upper() for s in a.symbols.split(",") if ":" in s])]
    core = list(dict.fromkeys(groups["quotes"] + mine + groups["sectors"]))
    bars, rows, places, five = {}, {}, {}, {}
    extra, cal = {}, []
    quick = a.mode == "quick"
    priced = None

    def intraday(symbols, span):
        for s in symbols:
            if s in core and s not in NO_INTRADAY and source_symbol(s):
                res = chart(feed, source_symbol(s), span, "5m")
                if res:
                    five[key_of(s)] = sessions(res)

    light = closes_of(feed, [source_symbol(s) for s in core if source_symbol(s)]) if quick else {}
    if quick:
        intraday(MAIN + mine, "1d")
    for s in core:
        y = source_symbol(s)
        if y in light and s in old:
            meta, by = light[y]
            days = sorted(by)
            on = datetime.fromtimestamp(meta["regularMarketTime"], ZoneInfo(meta["exchangeTimezoneName"])).date().isoformat()
            s5 = (five.get(key_of(s)) or [{}])[-1]
            day = {"h": meta.get("regularMarketDayHigh"), "l": meta.get("regularMarketDayLow"), "v": meta.get("regularMarketVolume") or 0,
                   "hi52": meta.get("fiftyTwoWeekHigh"), "lo52": meta.get("fiftyTwoWeekLow")}
            if s5.get("d") == on and s5["m"][0] == 0:
                day.update(o=s5["o"][0], vwap=session_vwap(s5))
            if y.endswith(("=F", "-USD")):
                day["o"] = None  # opens before 9:30, where these 5-minute bars start
            if day.get("o") is None and old[s].get("date") == on:
                day["o"] = old[s].get("day_o")
            if None not in (day["h"], day["l"], day["hi52"], day["lo52"]):
                rows[s] = light_row(old[s], days, [by[d] for d in days], day, on)
            if s == "SP:SPX":
                cal = days
                priced = meta["regularMarketTime"]
        if y and not rows.get(s):
            rows.pop(s, None)
            res = chart(feed, y, "5y", "1d")
            if res:
                bars[s] = daily(res)
                places[key_of(s)] = res["meta"].get("exchangeName")
                if s == "SP:SPX":
                    priced = res["meta"].get("regularMarketTime")
    cal = cal or bars.get("SP:SPX", {}).get("d", [])
    if cal:
        extra["breadth"], more = breadth(feed, constituents(feed), cal[-500:])
        places.update({k.replace("-", "."): v for k, v in more.items()})
    seen, market = set(), []
    for q in MARKET_NEWS:
        for n in headlines(feed.json("/v1/finance/search", q=q, quotesCount=0, newsCount=15)):
            if n["id"] not in seen:
                seen.add(n["id"])
                market.append(n)
    extra["market"] = sorted(market, key=lambda n: -n["t"])[:40]
    if not quick:
        intraday(list(dict.fromkeys(MAIN + mine + core)), "1mo")
    by = {}
    for s in (mine if quick else core):
        if s not in NO_NEWS and source_symbol(s):
            got = headlines(feed.json("/v1/finance/search", q=source_symbol(s), quotesCount=0, newsCount=8))
            if got:
                by[key_of(s)] = got[:8]
    extra["news"] = by
    if a.mode == "full":
        rest = prev.get("bars_tickers") or []
        turn = made.toordinal() * 60 % max(1, len(rest))  # start elsewhere each day, so a run cut short skips different tickers
        for k in rest[turn:] + rest[:turn]:
            if any(key_of(s) == k for s in core):
                continue
            res = chart(feed, k.replace(".", "-"), "2y", "1d")
            if res:
                docs["snapbars/" + k] = pack_daily(daily(res), k.replace(".", "-"))
                places[k] = res["meta"].get("exchangeName")
    if feed.stats["skipped"]:
        kept.append("ran out of time")

    for s, b in bars.items():
        was = old.get(s) or {}
        ath, atl = was.get("ath"), was.get("atl")
        if s not in old:
            res = chart(feed, source_symbol(s), "max", "1mo")
            if res:
                m = daily(res)
                ath, atl = max(m["h"]), min(m["l"])
        today = (five.get(key_of(s)) or [None])[-1]
        vwap = session_vwap(today) if today and today["d"] == b["d"][-1] else None
        rows[s] = quote_row(s, was.get("name") or s.split(":")[-1], b, ath, atl, vwap)
        whole = b["d"][-1] < made.astimezone(NY).date().isoformat() or made.astimezone(NY).hour >= 17
        rows[s]["st"] = carry(b, len(b["c"]) - (0 if whole else 1))
        docs["snapbars/" + key_of(s)] = pack_daily(b, source_symbol(s))
    pick = lambda syms: [rows.get(s) or old[s] for s in syms if s in rows or s in old]  # noqa: E731
    missed = [s for s in core if s not in rows and source_symbol(s)]
    kept += missed
    market_day = priced and datetime.fromtimestamp(priced, NY).date() == made.astimezone(NY).date()
    hold = ("the source did not answer for the S&P 500" if not priced else "the US market has not traded today" if not market_day
            else f"only {len(core) - len(missed)} of {len(core)} symbols were refreshed" if len(missed) > 0.1 * len(core) else "")

    index = {}
    for name, s in (("spx_daily", "SP:SPX"), ("ndx_daily", "NASDAQ:NDX"), ("rut_daily", "TVC:RUT")):
        b = bars.get(s)
        index[name] = [{"date": b["d"][i], **{k: rnd(b[k][i], 2) for k in "ohlc"}, "v": b["v"][i]} for i in range(len(b["d"]))
                       if b["d"][i] >= "2025-01-01"] if b else prev.get(name) or []
        r = rows.get(s)
        if not b and r and r.get("day_o") and index[name]:
            bar = {"date": r["date"], "o": r["day_o"], "h": r["day_h"], "l": r["day_l"], "c": r["close"], "v": r["volume"]}
            index[name] = [x for x in index[name] if x["date"] < r["date"]] + [bar]
    br = extra.get("breadth") or {}
    if not br.get("s5fi"):
        br = prevx.get("breadth") or br
        kept.append("breadth")
    stamp = made.isoformat()
    asof = index["spx_daily"][-1]["date"] if index["spx_daily"] else prev.get("asof")
    as_rows = lambda k: [{"date": d, "c": c} for d, c in br.get(k) or []]  # noqa: E731
    docs["snap/latest"] = {
        "asof": asof, "made": price_time(priced, made) or prev.get("made") or stamp, "source": "Yahoo Finance bars, delayed. EMA, SMA, ATR 14, RSI 14, Bollinger 20/2 and Keltner 20/2 worked out from them. "
        "The US 2-year yield is not available from this source.",
        "breadth_note": f"Share of {br.get('n', 0)} S&P 500 members above their 50- and 200-day averages, and members up minus members down each day.",
        "bars_tickers": sorted(set(prev.get("bars_tickers") or []) | {k[9:] for k in docs if k.startswith("snapbars/")}),
        "quotes": pick(groups["quotes"]), "sectors": pick(groups["sectors"]),
        "custom": pick([r["symbol"] for r in prev.get("custom") or []] + [s for s in mine if s not in old]),
        "pf_quotes": pick([r["symbol"] for r in prev.get("pf_quotes") or []]),
        **index, "br_s5fi": as_rows("s5fi"), "br_s5th": as_rows("s5th"), "br_add": as_rows("add"),
        "events": prev.get("events") or [], "news": []}

    syms = dict(prevx.get("syms") or {})
    for k, v in places.items():
        if v in EXCHANGE:
            syms[k] = EXCHANGE[v] + ":" + k
    news = {**(prevx.get("news") or {}), **(extra.get("news") or {})}
    docs["feed/extra"] = {"made": stamp, "asof": asof, "breadth": br, "market": extra.get("market") or prevx.get("market") or [], "news": news, "syms": syms,
                          "five": sorted(set(prevx.get("five") or []) | set(five))}
    today = {k: s[-1] for k, s in five.items() if s}
    if today:
        latest = max(s["d"] for s in today.values())
        before = was_saved("feed/today").get("b") or {}
        today = {**{k: s for k, s in before.items() if s.get("d") == latest}, **today}
    if today:
        docs["feed/today"] = {"made": stamp, "b": today}
    for k, s in five.items():
        if len(s) > 1:
            docs["feed5m/" + k] = {"made": stamp, "s": s[-20:]}

    batches, size = [[]], 0
    for path in sorted(docs, key=lambda p: (not p.startswith(("snap/", "feed/")), p)):
        text = json.dumps(docs[path], separators=(",", ":"), ensure_ascii=False)
        n = len(text.encode())
        if n > 250_000:
            print("too large, left out:", path, n)
            continue
        name = path.replace("/", "__") + ".json"
        with open(os.path.join(a.out, name), "w", encoding="utf-8") as f:
            f.write(text)
        if batches[-1] and (size + n > 900_000 or len(batches[-1]) >= 45):
            batches.append([])
            size = 0
        batches[-1].append({"path": path, "file": name, "bytes": n})
        size += n
    with open(os.path.join(a.out, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump({"made": stamp, "asof": asof, "hold": hold, "batches": batches}, f, indent=1)
    print(json.dumps({"publish": not hold, "hold": hold, "asof": asof, "made": stamp, "rows": len(rows), "of": len(core), "breadth_names": br.get("n"), "docs": len(docs),
                      "batches": len(batches), "kept_last_good": kept, "requests": feed.stats}, indent=1))


if __name__ == "__main__":
    main()
