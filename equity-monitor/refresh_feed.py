#!/usr/bin/env python3
"""Build the closing prices the equity monitor page opens on. Standard library only.

    python3 refresh_feed.py --out DIR --saved feed=PATH packs=PATH user=PATH

Run once after the US close. A run asks for about 90 answers, most of them for many tickers at once, and writes a handful
of documents, for two uploads:

feed/core        quotes and technical columns, index bars, breadth
feed/extra       breadth, headlines, exchange of each ticker
feed/days        the sessions since each ticker's saved history was last rebuilt, and which history document holds it
feed/smart       the smart list: each company as it was listed (tier, sector, market cap, indexes) with its latest close and
                 trend figures. A ticker added to its rows gets prices and a chart from the next run on
packs/NN         two years of daily bars for twelve tickers. Two of these a night take in the days since, in turn, mostly
                 without asking for anything. A split, a new ticker or a history that starts late has its document asked for
                 again

Only finished sessions count: a run while the market is open stops at the day before. Anything the source refuses keeps
its last good value, so a rate limit makes data older, never blank.

The source limits requests by network address. One request goes out at a time, with a pause between; a refusal stops
everything for a wait that grows until a request gets through. Answers are cached in DIR/cache, so the same command run
again picks up where it stopped.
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
from indicators import carry, close_row, quote_row, rnd  # noqa: E402

NY = ZoneInfo("America/New_York")
HOST = "https://query1.finance.yahoo.com"
AGENT = "equity-monitor-refresh/1.0"
CONSTITUENTS = "https://raw.githubusercontent.com/datasets/s-and-p-500-companies/main/data/constituents.csv"
HERE = os.path.dirname(os.path.abspath(__file__))

SOURCE_OF = {"SP:SPX": "^GSPC", "NASDAQ:NDX": "^NDX", "TVC:RUT": "^RUT", "TVC:VIX": "^VIX", "TVC:US10Y": "^TNX",
             "TVC:DXY": "DX-Y.NYB", "NYMEX:CL1!": "CL=F", "CME_MINI:ES1!": "ES=F", "CME_MINI:NQ1!": "NQ=F",
             "TVC:US02Y": "2YY=F", "BITSTAMP:BTCUSD": "BTC-USD"}
EXCHANGE = {"NMS": "NASDAQ", "NGM": "NASDAQ", "NCM": "NASDAQ", "NYQ": "NYSE", "PCX": "AMEX", "ASE": "AMEX", "BTS": "CBOE"}
NO_NEWS = {"TVC:US10Y", "TVC:DXY", "TVC:US02Y", "TVC:VIX", "CME_MINI:ES1!", "CME_MINI:NQ1!"}
PACK = 12  # tickers in one history document
ROOM = 500_000  # bytes of history documents in one night, so that they fit in one upload with feed/days
MARKET_NEWS = ["^GSPC", "^IXIC", "Federal Reserve", "stock market", "SPY"]


class Feed:
    def __init__(self, cache, pause, minutes, ttl):
        self.cache, self.pause, self.ttl = cache, pause, ttl
        self.stop_at = time.time() + minutes * 60
        self.next_at = 0.0
        self.wait = 4.0
        self.gone = set()  # addresses the source says do not exist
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
                    self.gone.add(url)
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


def chart(feed, symbol, span, step, **more):
    j = feed.json("/v8/finance/chart/" + urllib.parse.quote(symbol, safe=""), range=span, interval=step, **more)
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


def grown(b, t, bars, sessions, until, keep=520):
    """A ticker's saved history with the sessions since taken in, and its new last date and close.

    Stops before the first session that has no bar, or whose open is still to come.
    """
    start, new = date.fromisoformat(b["start"]), []
    for d in sorted(x for x in sessions if t["b"] < x <= until):
        if d not in bars or None in bars[d][:4]:
            break
        new.append(d)
    days = [(start + timedelta(days=n)).isoformat() for n in b["d"]] + new
    if not new or days != sorted(set(days)):
        return b, {"b": t["b"], "bc": t["bc"]}
    cols = {k: b[k] + [bars[d][n] or 0 for d in new] for n, k in enumerate("ohlcv")}
    return pack_daily({"d": days, **cols}, b["y"], keep), {"b": new[-1], "bc": bars[new[-1]][3]}


def saved_closes(b, t):
    """{date: close} from a ticker's saved history and the sessions after it."""
    out = {}
    for start, x in ((b.get("start"), b), (t.get("b"), t)):
        if start and x.get("d"):
            out.update({(date.fromisoformat(start) + timedelta(days=n)).isoformat(): c for n, c in zip(x["d"], x["c"])})
    return out


def mended(by, sessions, known):
    """Closes with no session left out. The source drops a day of one stock in six, which would shift every return counted in
    sessions. known() gives the closes saved earlier; a day that is not there either repeats the close before it.
    """
    first, last = min(by, default=""), max(by, default="")
    gaps = [d for d in sessions if first < d < last and d not in by]
    if not gaps:
        return by
    have, out = known(), dict(by)
    for d in gaps:
        out[d] = have.get(d) or out[max(x for x in out if x < d)]
    return {d: out[d] for d in sorted(out)}


def smart_row(r, got, sym, row=None):
    """A listed company with its latest close and what follows from two years of closes. Keeps the old figures without them.

    row: the same ticker's row on the page's own lists. Its figures win, so that two screens never disagree.
    """
    meta, by = got or ({}, {})
    days = sorted(by)
    if not days:
        return r
    c = [by[d] for d in days]
    q = quote_row(sym, r["name"], {"d": days, "o": c, "h": c, "l": c, "c": c, "v": [0] * len(c)})
    if date_of(meta) == days[-1]:
        q["hi52"], q["lo52"] = max(q["hi52"], meta.get("fiftyTwoWeekHigh") or 0), min(q["lo52"], meta.get("fiftyTwoWeekLow") or q["lo52"])
    if row and row["date"] == q["date"]:
        q = row
    return {**r, "sym": sym, "date": q["date"], "close": q["close"], "chg": q["change"], "hi52": rnd(q["hi52"], 4), "lo52": rnd(q["lo52"], 4),
            **{k: q[k] for k in ("perf_w", "perf_1m", "perf_3m", "perf_ytd", "perf_y", "ema20", "ema50", "ema200", "rsi")}}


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


def closes_of(feed, names, into):
    """Two years of closes and the last session's figures, twenty tickers a request."""
    names = [n for n in dict.fromkeys(names) if n not in into]
    for i in range(0, len(names), 20):
        j = feed.json("/v7/finance/spark", symbols=",".join(names[i:i + 20]), range="2y", interval="1d")
        for r in ((j or {}).get("spark") or {}).get("result") or []:
            res = (r.get("response") or [{}])[0]
            if not res.get("timestamp"):
                continue
            tz = ZoneInfo(res["meta"].get("exchangeTimezoneName") or "America/New_York")
            c = res["indicators"]["quote"][0].get("close") or []
            into[r["symbol"]] = (res["meta"], {datetime.fromtimestamp(t, tz).date().isoformat(): x for t, x in zip(res["timestamp"], c) if x is not None})


def ranges_of(feed, names, into):
    """A month of opens, highs, lows and closes by date, six tickers a request."""
    names = [n for n in dict.fromkeys(names) if n not in into]
    dollar = [n for n in names if re.fullmatch(r"[A-Z-]+", n) and not n.endswith("-USD")]  # same sessions, so they can share an answer
    groups = [dollar[i:i + 6] for i in range(0, len(dollar), 6)] + [[n] for n in names if n not in dollar]
    for first, *more in groups:
        res = chart(feed, first, "1mo", "1d", **({"comparisons": ",".join(more)} if more else {}))
        if not res:
            continue
        tz = ZoneInfo(res["meta"].get("exchangeTimezoneName") or "America/New_York")
        days = [datetime.fromtimestamp(t, tz).date().isoformat() for t in res["timestamp"]]
        for name, q in [(first, res["indicators"]["quote"][0])] + [(c["symbol"], c) for c in res.get("comparisons") or []]:
            cols = [q.get(k) or [] for k in ("open", "high", "low", "close")]
            if all(len(c) == len(days) for c in cols):
                vol = q.get("volume") or [None] * len(days)
                into[name] = {d: (*row, v) for d, v, *row in zip(days, vol, *cols) if None not in row}


def breadth(got, names, calendar):
    """Share of the S&P 500 above its 50- and 200-day averages and net advances, one value per session."""
    closes = {n: got[n][1] for n in names if n in got}
    out = {"n": len(closes), "s5fi": [], "s5th": [], "add": []}
    if len(closes) < 0.9 * len(names):
        return out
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
    return out


def last_finished(now):
    """The newest date whose US session has ended."""
    n = now.astimezone(NY)
    return (n.date() if n.hour * 60 + n.minute >= 970 else n.date() - timedelta(days=1)).isoformat()


def date_of(meta):
    tz = ZoneInfo(meta.get("exchangeTimezoneName") or "America/New_York")
    return datetime.fromtimestamp(meta["regularMarketTime"], tz).date().isoformat() if meta.get("regularMarketTime") else ""


def through(b, day):
    """The bars up to and including a date."""
    n = sum(d <= day for d in b["d"])
    return {k: v[:n] for k, v in b.items()}


def missed(t, got, on):
    """Sessions since a ticker's saved history that its later bars do not have, the newest one left out."""
    have = {(date.fromisoformat(t["b"]) + timedelta(days=n)).isoformat() for n in t.get("d") or []}
    return len([d for d in (got or ({}, {}))[1] if t["b"] < d <= on and d not in have][:-1])


def short(x):
    return None if x is None else float(f"{x:.6g}")


def read_saved(specs):
    """{"feed/core": (document, version)} from the page's collections: feed=/path user=/path.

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
        if not os.path.exists(path):  # history that is not at hand is asked for again; without feed/core the run says so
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
    ap.add_argument("--saved", nargs="+", required=True, help="the page's collections as saved files: feed=PATH packs=PATH user=PATH")
    ap.add_argument("--minutes", type=float, default=15, help="stop asking after this long and keep last good values")
    ap.add_argument("--pause", type=float, default=0.5)
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    saved = read_saved(a.saved)
    prev, prevx, prevd = (saved.get(k, ({}, 0))[0] for k in ("feed/core", "feed/extra", "feed/days"))
    if not prev.get("quotes"):
        sys.exit("needs the page's feed/core document: it lists which symbols the page shows")
    feed = Feed(os.path.join(a.out, "cache"), a.pause, a.minutes, 3600)
    made = datetime.now(timezone.utc).replace(microsecond=0)
    on = last_finished(made)
    eve = (date.fromisoformat(on) - timedelta(days=1)).isoformat()
    whole = lambda y: eve if y.endswith(("=F", "-USD")) else on  # noqa: E731  these trade on past the close

    old = {r["symbol"]: r for k in ("quotes", "custom", "pf_quotes", "sectors") for r in prev.get(k) or []}
    groups = {k: [r["symbol"] for r in prev.get(k) or []] for k in ("quotes", "sectors")}
    mine = list(dict.fromkeys([r["symbol"] for k in ("custom", "pf_quotes") for r in prev.get(k) or []] + listed(saved)))
    core = [s for s in dict.fromkeys(groups["quotes"] + mine + groups["sectors"]) if source_symbol(s)]
    source = {key_of(s): source_symbol(s) for s in core}
    smart = saved.get("feed/smart", ({}, 0))[0]
    tail = dict(prevd.get("t") or {})
    for k in [*tail, *(r["t"] for r in smart.get("rows") or [])]:
        source.setdefault(k, k.replace(".", "-"))

    # Prices, the page's own symbols first, so a run cut short still has those.
    closes, spans = {}, {}
    members = [n.replace(".", "-") for n in constituents(feed)]
    closes_of(feed, [source_symbol(s) for s in core], closes)
    ranges_of(feed, [source_symbol(s) for s in core], spans)
    closes_of(feed, [*members, *source.values()], closes)
    closes = {y: (m, {d: c for d, c in by.items() if d <= on}) for y, (m, by) in closes.items()}
    cal = sorted(closes.get("^GSPC", ({}, {}))[1])
    key = {y: k for k, y in source.items()}
    past = lambda k: saved_closes((saved.get("packs/" + (tail.get(k) or {}).get("p", ""), ({}, 0))[0].get("t") or {}).get(k) or {}, tail.get(k) or {})  # noqa: E731
    for y, (m, by) in closes.items():
        if re.fullmatch(r"[A-Z-]+", y) and not y.endswith("-USD"):  # US stocks and funds, which share the index's sessions
            closes[y] = (m, mended(by, cal, lambda: past(key.get(y))))
    # The closes come with the last session's high, low and volume. Only its open is missing, so the other tickers take turns
    # asking for a month of whole bars: first the ones with the most sessions still incomplete.
    core_y = {source_symbol(s) for s in core}
    holes = lambda k: sum(None in row for row in zip(*(tail[k].get(c) or [] for c in "ohlc"))) + missed(tail[k], closes.get(source[k]), on)  # noqa: E731
    rest = sorted((k for k in tail if source[k] not in core_y), key=holes, reverse=True)
    ranges_of(feed, [source[k] for k in rest[:48]], spans)

    def bars_of(y, k):
        """{date: (open, high, low, close, volume)} for the last few weeks. Only the newest session's volume is always known."""
        t, got = tail.get(k) or {}, {}
        if t.get("d"):
            start = date.fromisoformat(t["b"])
            got = {(start + timedelta(days=n)).isoformat(): row for n, *row in zip(t["d"], t["o"], t["h"], t["l"], t["c"], t["v"])}
        for d, (o, h, l, c, v) in (spans.get(y) or {}).items():
            if d <= on:
                got[d] = (o, h, l, c, v or (got.get(d) or [None])[-1])
        meta, by = closes.get(y) or ({}, {})
        d = max(by, default="")
        if d and date_of(meta) == d:
            was = got.get(d) or (None, meta.get("regularMarketDayHigh"), meta.get("regularMarketDayLow"))
            if None not in was[1:3]:
                got[d] = (was[0], max(was[1], by[d]), min(was[2], by[d]), by[d], meta.get("regularMarketVolume") or 0)
        return got

    recent = {k: bars_of(y, k) for k, y in source.items()}
    rows, kept, docs = {}, [], {}
    for s in core:
        y, was = source_symbol(s), old.get(s) or {}
        meta, by = closes.get(y) or ({}, {})
        days, row = sorted(by), None
        if days and (was.get("date"), (was.get("st") or {}).get("d")) == (days[-1], days[-1]):
            row = was
        elif days and was:
            year = (meta.get("fiftyTwoWeekHigh"), meta.get("fiftyTwoWeekLow")) if date_of(meta) == days[-1] else (None, None)
            row = close_row(was, days, [by[d] for d in days], recent[key_of(s)], whole(y), None if None in year else year)
        if not row:
            res = chart(feed, y, "5y", "1d")
            b = through(daily(res), on) if res else {"d": []}
            if len(b["d"]) > 1:
                ath, atl = was.get("ath"), was.get("atl")
                if not was:
                    res = chart(feed, y, "max", "1mo")
                    if res:
                        m = daily(res)
                        ath, atl = max(m["h"]), min(m["l"])
                row = quote_row(s, was.get("name") or res["meta"].get("shortName") or s.split(":")[-1], b, ath, atl)
                row["st"] = carry(b, len(through(b, whole(y))["d"]))
            elif days and days[-1] >= (date.fromisoformat(on) - timedelta(days=7)).isoformat():  # a last price and no history
                row = {**{k: None for k in was}, "symbol": s, "ticker": s.split(":")[-1], "name": was.get("name"), "date": days[-1], "close": by[days[-1]]}
        if row:
            rows[s] = row
        else:
            kept.append(s)

    # Saved history: ask again for the documents a split or a new ticker touches, and move two others on to today.
    packs = {}
    for k, t in tail.items():
        packs.setdefault(t["p"], []).append(k)
    split = [k for k, t in tail.items() if t["b"] in closes.get(source[k], ({}, {}))[1] and abs(closes[source[k]][1][t["b"]] / t["bc"] - 1) > .01]
    due = list(dict.fromkeys(tail[k]["p"] for k in split))
    for k in source:
        if k not in tail and len(closes.get(source[k], ({}, {}))[1]) > 1:
            p = next(p for p in (f"{i:02d}" for i in range(999)) if len(packs.get(p, ())) < PACK)
            packs.setdefault(p, []).append(k)
            due = [p] + [x for x in due if x != p]
    turn = sorted((p for p in packs if p not in due), key=lambda p: (max(tail[k]["b"] for k in packs[p]), p))[:2]
    room = ROOM - ROOM // 2 * len(due[:2])
    thin, behind = False, (date.fromisoformat(on) - timedelta(days=35)).isoformat()
    for p in turn:
        doc = saved.get("packs/" + p, ({}, 0))[0].get("t") or {}
        if any(k not in doc for k in packs[p]):
            due.append(p)  # its saved copy is not at hand, or not whole
            continue
        days_of = {k: closes.get(source[k], ({}, {}))[1] for k in packs[p]}
        got = {k: grown(doc[k], tail[k], recent[k], days_of[k], whole(source[k])) for k in packs[p]}
        if any(t["b"] < behind < max(days_of[k], default="") for k, (_, t) in got.items()):
            due.append(p)  # a session is missing that a month of bars no longer reaches
            continue
        if not thin and any(doc[k]["start"] > (date.fromisoformat(min(days_of[k], default=on)) + timedelta(days=60)).isoformat() for k in packs[p]):
            thin, room = True, room - ROOM // 2
            due.append(p)  # it was first saved with less than two years: ask for the rest, one document a night
            continue
        room -= len(json.dumps(doc, separators=(",", ":")))
        if room < 0 and any(x.startswith("packs/") for x in docs):
            break
        if any(t["b"] != tail[k]["b"] for k, (_, t) in got.items()):
            docs["packs/" + p] = {"made": made.isoformat(), "t": {k: b for k, (b, _) in got.items()}}
            tail.update({k: {"p": p, **t} for k, (_, t) in got.items()})
    for p in due[:2]:
        got = {}
        for k in packs[p]:
            res = chart(feed, source[k], "2y", "1d")
            b = through(daily(res), whole(source[k])) if res else {"d": []}
            if b["d"]:
                got[k] = b
            elif not any("/chart/" + urllib.parse.quote(source[k], safe="") + "?" in u for u in feed.gone):
                break  # no answer this time, as opposed to no such ticker
        else:
            docs["packs/" + p] = {"made": made.isoformat(), "t": {k: pack_daily(b, source[k]) for k, b in got.items()}}
            for k in packs[p]:
                tail.pop(k, None)
            tail.update({k: {"p": p, "b": b["d"][-1], "bc": b["c"][-1]} for k, b in got.items()})
            continue
        kept.append("history document " + p)
    for k, t in tail.items():
        start = date.fromisoformat(t["b"])
        after = sorted(d for d in recent.get(k) or {} if d > t["b"])
        cols = list(zip(*(recent[k][d] for d in after))) or [()] * 5
        tail[k] = {"p": t["p"], "b": t["b"], "bc": short(t["bc"]), "d": [(date.fromisoformat(d) - start).days for d in after],
                   **{c: [short(x) for x in col] for c, col in zip("ohlc", cols)}, "v": [x and int(float(f"{x:.4g}")) for x in cols[4]]}

    br = breadth(closes, members, cal[-500:])
    if not br["s5fi"]:
        br = prevx.get("breadth") or br
        kept.append("breadth")
    market = {}
    for q in MARKET_NEWS:
        for n in headlines(feed.json("/v1/finance/search", q=q, quotesCount=0, newsCount=15)):
            market.setdefault(n["id"], n)
    news = dict(prevx.get("news") or {})
    others = [s for s in core if s not in mine]
    for s in mine + others[made.toordinal() % 3::3]:  # yours every night, the rest every third
        got = [] if s in NO_NEWS else headlines(feed.json("/v1/finance/search", q=source_symbol(s), quotesCount=0, newsCount=8))
        if got:
            news[key_of(s)] = got[:8]
    if feed.stats["skipped"]:
        kept.append("ran out of time")

    index = {}
    for name, s in (("spx_daily", "SP:SPX"), ("ndx_daily", "NASDAQ:NDX"), ("rut_daily", "TVC:RUT")):
        have = {x["date"]: x for x in prev.get(name) or [] if x["date"] <= on}
        for d, (o, h, l, c, v) in recent.get(key_of(s), {}).items():
            if o is not None:
                have[d] = {"date": d, "o": rnd(o, 2), "h": rnd(h, 2), "l": rnd(l, 2), "c": rnd(c, 2), "v": v or (have.get(d) or {}).get("v") or 0}
        index[name] = [have[d] for d in sorted(have)]
    stamp, asof = made.isoformat(), cal[-1] if cal else None
    pick = lambda syms: [rows.get(s) or old[s] for s in syms if s in rows or s in old]  # noqa: E731
    as_rows = lambda k: [{"date": d, "c": c} for d, c in br.get(k) or []]  # noqa: E731
    hold = ("the source did not answer for the S&P 500" if not cal else f"no session has finished since {asof}, which is already saved" if prevd.get("asof") == asof
            else f"only {len(rows)} of {len(core)} symbols were refreshed" if len(rows) < 0.9 * len(core) else "")
    docs["feed/core"] = {
        "asof": asof, "made": stamp, "source": "Yahoo Finance daily bars. EMA, SMA, ATR 14, RSI 14, Bollinger 20/2 and Keltner 20/2 worked out from them. "
        "The 2-year yield is the CME 2-year yield future.",
        "breadth_note": f"Share of {br.get('n', 0)} S&P 500 members above their 50- and 200-day averages, and members up minus members down each day.",
        "quotes": pick(groups["quotes"]), "sectors": pick(groups["sectors"]),
        "custom": pick([r["symbol"] for r in prev.get("custom") or []] + [s for s in mine if s not in old]),
        "pf_quotes": pick([r["symbol"] for r in prev.get("pf_quotes") or []]),
        **index, "br_s5fi": as_rows("s5fi"), "br_s5th": as_rows("s5th"), "br_add": as_rows("add"),
        "events": prev.get("events") or [], "news": []}
    syms = {**(prevx.get("syms") or {}), **{y.replace("-", "."): EXCHANGE[m["exchangeName"]] + ":" + y.replace("-", ".")
                                            for y, (m, _) in closes.items() if m.get("exchangeName") in EXCHANGE}}
    docs["feed/extra"] = {"made": stamp, "asof": asof, "breadth": br, "market": sorted(market.values(), key=lambda n: -n["t"])[:40] or prevx.get("market") or [],
                          "news": news, "syms": syms}
    docs["feed/days"] = {"made": stamp, "asof": asof, "t": tail}
    if smart.get("rows"):
        full = {r["ticker"]: r for r in rows.values()}
        docs["feed/smart"] = {**smart, "made": stamp, "asof": asof, "rows": [
            smart_row(r, closes.get(source[r["t"]]), syms.get(r["t"]) or r.get("sym") or r["t"], full.get(r["t"])) for r in smart["rows"]]}

    writes = []
    for path in sorted(docs):
        text = json.dumps(docs[path], separators=(",", ":"), ensure_ascii=False)
        if len(text.encode()) > 255_000:
            sys.exit(f"DO NOT UPLOAD: {path} is too large, {len(text.encode())} bytes")
        name = path.replace("/", "__") + ".json"
        with open(os.path.join(a.out, name), "w", encoding="utf-8") as f:
            f.write(text)
        writes.append({"path": path, "file": name, "bytes": len(text.encode())})
    with open(os.path.join(a.out, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump({"made": stamp, "asof": asof, "hold": hold, "writes": writes}, f, indent=1)
    print(json.dumps({"hold": hold, "asof": asof, "rows": len(rows), "of": len(core), "breadth_names": br.get("n"), "charts": len(tail),
                      "kept_last_good": kept, "requests": feed.stats, "bytes": {w["path"]: w["bytes"] for w in writes}}))


if __name__ == "__main__":
    main()
