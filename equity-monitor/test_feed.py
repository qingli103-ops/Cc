"""Offline checks: python3 equity-monitor/test_feed.py"""
import io
import json
import os
import random
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import refresh_feed as rf  # noqa: E402
import upload_list  # noqa: E402
from indicators import ago, carry, close_row, quote_row  # noqa: E402


def bars(n=300, seed=1, daily=False):
    rnd, d, c, out = random.Random(seed), date(2025, 1, 1), 100.0, {k: [] for k in "dohlcv"}
    while len(out["d"]) < n:
        if daily or d.weekday() < 5:
            o = c * (1 + rnd.uniform(-.01, .01))
            c = o * (1 + rnd.uniform(-.02, .02))
            for k, x in zip("dohlcv", (d.isoformat(), o, max(o, c) * 1.005, min(o, c) * .995, c, rnd.randint(1000, 9000))):
                out[k].append(x)
        d += timedelta(days=1)
    return out


def save(folder, name, data):
    with open(os.path.join(folder, name), "w", encoding="utf-8") as h:
        json.dump(data, h)


def load(folder, name):
    with open(os.path.join(folder, name), encoding="utf-8") as h:
        return json.load(h)


class Reply(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


def refused(url="https://example.com/u"):
    return urllib.error.HTTPError(url, 429, "Too Many Requests", {}, None)


class FeedTest(unittest.TestCase):
    def feed(self, **k):
        return rf.Feed(tempfile.mkdtemp(), 0, k.get("minutes", 1), 600)

    def test_waits_longer_after_each_refusal_then_recovers(self):
        f, naps = self.feed(), []
        clock = [1000.0]
        with mock.patch.object(rf.time, "time", lambda: clock[0]), \
                mock.patch.object(rf.time, "sleep", lambda s: (naps.append(round(s, 1)), clock.__setitem__(0, clock[0] + s))), \
                mock.patch.object(rf.urllib.request, "urlopen", side_effect=[refused(), refused(), refused(), Reply(b"ok")]):
            f.stop_at = clock[0] + 600
            self.assertEqual(f.get("https://example.com/u"), "ok")
        self.assertEqual([n for n in naps if n], [4.0, 6.8, 11.6])
        self.assertEqual((f.stats["limited"], f.wait), (3, 4.0))

    def test_stops_when_time_is_up_and_reuses_what_it_has(self):
        f = self.feed()
        with mock.patch.object(rf.urllib.request, "urlopen", return_value=Reply(b"kept")):
            f.get("https://example.com/a")
        f.stop_at = time.time() - 1
        self.assertEqual(f.get("https://example.com/a"), "kept")
        with mock.patch.object(rf.urllib.request, "urlopen", side_effect=AssertionError("sent a request after the deadline")):
            self.assertIsNone(f.get("https://example.com/b"))
        self.assertEqual(f.stats["skipped"], 1)


class Source:
    """A stand-in for the price source: daily bars per ticker, answered the way the real one does."""

    def __init__(self, bars, until, meta=None):
        self.bars, self.until, self.meta, self.asked, self.drops = bars, until, meta or {}, [], {}

    def ts(self, d):
        return int(datetime.fromisoformat(d + "T20:00:00").replace(tzinfo=timezone.utc).timestamp())

    def cut(self, name):
        b = self.bars[name]
        n = sum(d <= self.until for d in b["d"])
        return {k: v[:n] for k, v in b.items()}

    def about(self, name):
        b = self.cut(name)
        year = sum(d > ago(b["d"][-1], 365) for d in b["d"])
        return {"exchangeTimezoneName": "America/New_York", "exchangeName": "NMS", "regularMarketTime": self.ts(b["d"][-1]), "regularMarketDayHigh": b["h"][-1],
                "regularMarketDayLow": b["l"][-1], "regularMarketVolume": b["v"][-1], "fiftyTwoWeekHigh": max(b["h"][-year:]), "fiftyTwoWeekLow": min(b["l"][-year:])}

    def __call__(self, req, **k):
        u = urllib.parse.urlparse(req.full_url)
        q = dict(urllib.parse.parse_qsl(u.query))
        self.asked.append(req.full_url)
        if u.path.endswith("/spark"):
            names = [n for n in q["symbols"].split(",") if n in self.bars]
            return Reply(json.dumps({"spark": {"result": [{"symbol": n, "response": [{"meta": self.about(n), "timestamp": [self.ts(d) for d in self.cut(n)["d"] if d not in self.drops.get(n, ())],
                         "indicators": {"quote": [{"close": [c for d, c in zip(*(self.cut(n)[k] for k in "dc")) if d not in self.drops.get(n, ())]}]}}]} for n in names]}}).encode())
        name = urllib.parse.unquote(u.path.rsplit("/", 1)[-1])
        if "/chart/" not in u.path or name not in self.bars:
            raise urllib.error.HTTPError(req.full_url, 404, "none", {}, None)
        last = {"1mo": 21, "2y": 502}.get(q["range"], 9999)
        long = dict(zip("ohlcv", ("open", "high", "low", "close", "volume")))
        col = lambda n, ks: {long[k]: self.cut(n)[k][-last:] for k in ks}  # noqa: E731
        more = [{"symbol": n, **col(n, "ohlc")} for n in q.get("comparisons", "").split(",") if n in self.bars]
        return Reply(json.dumps({"chart": {"result": [{"meta": self.about(name), "timestamp": [self.ts(d) for d in self.cut(name)["d"][-last:]],
                     "indicators": {"quote": [col(name, "ohlcv")]}, "comparisons": more}]}}).encode())


class NightTest(unittest.TestCase):
    """Whole runs, one night after another, against the stand-in source."""

    def setUp(self):
        self.names = ["^GSPC", "AAA", "BBB", "CCC", "DDD"]
        self.bars = {n: bars(420, i) for i, n in enumerate(self.names)}
        self.days = self.bars["AAA"]["d"]
        self.saved = {}

    def night(self, day, source=None, listed=()):
        source = source or Source(self.bars, day)
        d = tempfile.mkdtemp()
        store = dict(self.saved)
        store.setdefault("feed/core", {"quotes": [{"symbol": "SP:SPX", "name": "S&P 500", "ath": 9e9, "atl": 1}, {"symbol": "NASDAQ:AAA", "name": "A", "ath": 9e9, "atl": 1}], "events": [{"id": "e"}]})
        if listed:
            store["user/monitor"] = {"tickers": list(listed)}
        for path, doc in store.items():
            os.makedirs(os.path.join(d, os.path.dirname(path)), exist_ok=True)
            save(d, path + ".json", doc)
        where = [f"{c}={os.path.join(d, c)}" for c in {p.split("/")[0] for p in store}]
        with mock.patch.object(rf.urllib.request, "urlopen", side_effect=source), mock.patch.object(rf, "last_finished", return_value=day), \
                mock.patch.object(rf, "constituents", return_value=["AAA", "BBB", "CCC", "DDD"]), mock.patch("builtins.print"), \
                mock.patch.object(sys, "argv", ["x", "--out", d, "--pause", "0", "--minutes", "0.05", "--saved", *where]):
            rf.main()
        man = load(d, "manifest.json")
        if not man["hold"]:
            self.saved.update({w["path"]: load(d, w["file"]) for w in man["writes"]})
        return d, man, source

    def chart_rows(self, k):
        """What the page draws: the saved history, then the days after it."""
        t = self.saved["feed/days"]["t"][k]
        b = self.saved["packs/" + t["p"]]["t"][k]
        whole = {(date.fromisoformat(b["start"]) + timedelta(days=n)).isoformat(): c for n, c in zip(b["d"], b["c"])}
        whole.update({(date.fromisoformat(t["b"]) + timedelta(days=n)).isoformat(): c for n, c in zip(t["d"], t["c"])})
        return [(d, whole[d]) for d in sorted(whole)]

    def test_nightly_rows_and_charts_equal_a_full_rebuild(self):
        with mock.patch.object(rf, "PACK", 1):
            for day in self.days[-8:-5] + self.days[-4:]:  # one night is missed
                _, man, src = self.night(day)
                self.assertEqual(man["hold"], "")
        self.assertEqual(sum("range=5y" in u for u in src.asked), 0)
        b = self.bars["AAA"]
        want, got = quote_row("NASDAQ:AAA", "A", b, 9e9, 1), self.saved["feed/core"]["quotes"][1]
        for k, v in want.items():
            if k != "rvol" and v is not None:  # one volume of the ten is missing after the missed night
                self.assertAlmostEqual(got[k], v, 3, k) if isinstance(v, float) else self.assertEqual(got[k], v, k)
        self.assertEqual(self.chart_rows("AAA"), [(d, float(f"{c:.6g}")) for d, c in zip(b["d"], b["c"])][-len(self.chart_rows("AAA")):])
        self.assertEqual([x["date"] for x in self.saved["feed/core"]["spx_daily"]][-1], self.days[-1])
        self.assertEqual(self.saved["feed/core"]["events"], [{"id": "e"}])

    def test_a_night_without_whole_bars_still_has_high_low_and_close(self):
        """Tickers off the page's own lists get their open a few nights later."""
        real = rf.ranges_of
        with mock.patch.object(rf, "PACK", 1):
            for day in self.days[-4:-2]:  # two history documents a night, so the third ticker waits for the second
                self.night(day, listed=["NYSE:DDD"])
            self.saved["feed/core"]["custom"] = []
            with mock.patch.object(rf, "ranges_of", side_effect=lambda f, names, into: real(f, [n for n in names if n != "DDD"], into)):
                self.night(self.days[-2])
            t, b = self.saved["feed/days"]["t"]["DDD"], self.bars["DDD"]
            self.assertEqual([t[k][-1] for k in "ohlc"], [None] + [float(f"{b[k][-2]:.6g}") for k in "hlc"])
            self.assertEqual(t["b"], self.days[-3])  # its history waits for the open
            with mock.patch.object(rf, "grown", side_effect=lambda b, t, *a: (b, {"b": t["b"], "bc": t["bc"]})):
                self.night(self.days[-1])
        t = self.saved["feed/days"]["t"]["DDD"]
        self.assertEqual([t[k] for k in "ohlc"], [[float(f"{x:.6g}") for x in b[k][-2:]] for k in "ohlc"])

    def test_history_takes_in_the_days_since_without_asking_again(self):
        with mock.patch.object(rf, "PACK", 2):
            self.night(self.days[-9], listed=["NYSE:CCC", "NYSE:DDD"])
            for day in self.days[-8:]:
                _, man, src = self.night(day)
                self.assertEqual([u for u in src.asked if "range=2y" in u and "/chart/" in u], [])
        for k in ("AAA", "CCC", "DDD"):
            t, b = self.saved["feed/days"]["t"][k], self.bars[k]
            self.assertGreaterEqual(t["b"], self.days[-2], k)
            self.assertEqual(self.chart_rows(k), [(d, float(f"{c:.6g}")) for d, c in zip(b["d"], b["c"])][-len(self.chart_rows(k)):])
            p = self.saved["packs/" + t["p"]]["t"][k]
            n = b["d"].index(t["b"]) + 1
            for c in "ohl":
                self.assertEqual(p[c], [float(f"{x:.6g}") for x in b[c][:n]][-len(p[c]):], (k, c))

    def test_history_that_is_not_at_hand_is_asked_for_again(self):
        self.night(self.days[-3])
        packs = {k: self.saved.pop(k) for k in list(self.saved) if k.startswith("packs/")}
        self.assertEqual(rf.read_saved(["packs=/no/such/folder"]), {})
        _, man, src = self.night(self.days[-2])
        self.assertTrue([u for u in src.asked if "range=2y" in u and "/chart/AAA" in u])
        self.assertEqual((man["hold"], sorted(k for k in self.saved if k.startswith("packs/"))), ("", sorted(packs)))
        self.assertEqual(self.chart_rows("AAA")[-1][0], self.days[-2])

    def test_a_day_the_source_drops_moves_no_return(self):
        self.saved["feed/smart"] = {"rows": [{"tier": 1, "n": 1, "t": "BBB", "name": "B", "sector": "x", "cap": 1, "in": "Dow"}]}
        self.night(self.days[-3])
        for day in self.days[-2:]:
            src = Source(self.bars, day)
            src.drops = {"AAA": [self.days[-30], self.days[-90]], "BBB": [self.days[-10], self.days[-2]]}
            self.assertEqual(self.night(day, src)[1]["hold"], "")
        for got, k in ((self.saved["feed/core"]["quotes"][1], "AAA"), (self.saved["feed/smart"]["rows"][0], "BBB")):
            want = quote_row("NASDAQ:" + k, k, self.bars[k], 9e9, 1)
            for c in ("close", "perf_w", "perf_1m", "perf_3m", "perf_y", "ema20", "ema50", "ema200", "rsi"):
                self.assertAlmostEqual(got[c], want[c], 2, (k, c))
        self.assertEqual(rf.mended({"2026-01-05": 1, "2026-01-07": 3}, ["2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08"], dict), {"2026-01-05": 1, "2026-01-06": 1, "2026-01-07": 3})

    def test_a_history_that_starts_late_is_filled_in(self):
        with mock.patch.object(rf, "PACK", 1):
            for day in self.days[-9:-6]:
                self.night(day, listed=["NYSE:CCC"])
            for p in ("00", "01"):
                for b in self.saved["packs/" + p]["t"].values():
                    b.update({k: b[k][200:] for k in "dohlcv"}, start=self.days[200], d=[n - b["d"][200] for n in b["d"][200:]])
            asked = [sum("range=2y" in u and "/chart/" in u for u in self.night(day)[2].asked) for day in self.days[-6:]]
        self.assertEqual((sum(asked), max(asked)), (2, 1))
        for k in ("AAA", "CCC"):
            b = self.bars[k]
            self.assertEqual(self.chart_rows(k), [(d, float(f"{c:.6g}")) for d, c in zip(b["d"], b["c"])], k)

    def test_history_left_behind_for_weeks_is_asked_for_again(self):
        self.night(self.days[-40])
        _, _, src = self.night(self.days[-1])
        self.assertTrue([u for u in src.asked if "range=2y" in u and "/chart/AAA" in u])
        self.assertEqual([d for d, _ in self.chart_rows("AAA")], self.days[-len(self.chart_rows("AAA")):])

    def test_a_skipped_history_document_never_lends_its_number_to_another(self):
        with mock.patch.object(rf, "PACK", 1):
            for day in self.days[-3:]:
                self.night(day, listed=["NYSE:CCC", "NYSE:DDD"])
        t = self.saved["feed/days"]["t"]
        self.assertEqual((len(t), len({x["p"] for x in t.values()})), (4, 4))

    def test_the_smart_list_gets_prices_and_charts_and_keeps_what_was_listed(self):
        rows = [{"tier": 1, "n": 1, "t": "AAA", "name": "A co", "sector": "Energy", "cap": 12.5, "in": "Dow"}, {"tier": 2, "n": 1, "t": "BBB", "name": "B co", "sector": "Energy", "cap": None, "in": "SOX"},
                {"tier": 4, "n": 1, "t": "GONE", "name": "Gone co", "sector": "Energy", "cap": 1, "in": "S&P", "close": 7}]
        self.saved["feed/smart"] = {"listed": "2026-12-22", "note": "kept", "rows": rows}
        self.night(self.days[-2])
        self.night(self.days[-1])
        got = self.saved["feed/smart"]
        self.assertEqual((got["note"], got["listed"], got["asof"]), ("kept", "2026-12-22", self.days[-1]))
        self.assertEqual([{k: r[k] for k in rows[0]} for r in got["rows"]], [{k: r[k] for k in rows[0]} for r in rows])
        b = self.bars["BBB"]
        full = quote_row("NASDAQ:BBB", "B co", b)
        self.assertEqual({k: got["rows"][1][k] for k in ("sym", "date", "close", "chg", "perf_1m", "ema50", "ema200", "rsi", "hi52", "lo52")},
                         {**{k: full[k] for k in ("date", "close", "perf_1m", "ema50", "ema200", "rsi", "hi52", "lo52")}, "sym": "NASDAQ:BBB", "chg": full["change"]})
        core = self.saved["feed/core"]["quotes"][1]
        self.assertEqual((got["rows"][0]["ema200"], got["rows"][0]["hi52"]), (core["ema200"], core["hi52"]))
        self.assertEqual(got["rows"][2], rows[2])
        self.assertEqual(self.chart_rows("BBB")[-1][0], self.days[-1])
        self.assertNotIn("GONE", self.saved["feed/days"]["t"])

    def test_a_split_and_a_new_ticker_get_fresh_history_the_same_night(self):
        self.night(self.days[-3])
        half = {k: ([x / 2 for x in v] if k in "ohlc" else v) for k, v in self.bars["AAA"].items()}
        self.night(self.days[-2], Source({**self.bars, "AAA": half}, self.days[-2]), listed=["NYSE:CCC"])
        self.assertAlmostEqual(self.chart_rows("AAA")[0][1], float(f"{half['c'][0]:.6g}"), 3)
        self.assertEqual(self.chart_rows("CCC")[-1][0], self.days[-2])
        self.assertEqual([r["symbol"] for r in self.saved["feed/core"]["custom"]], ["NYSE:CCC"])

    def test_a_ticker_with_a_price_but_no_history_never_holds_up_the_rest(self):
        self.bars["2YY=F"] = {k: v[-2:-1] for k, v in self.bars["AAA"].items()}
        self.night(self.days[-3])
        self.saved["feed/core"]["quotes"].append({"symbol": "TVC:US02Y", "close": None})
        d, man, _ = self.night(self.days[-2])
        self.assertIn("packs/00", [w["path"] for w in man["writes"]])
        row = self.saved["feed/core"]["quotes"][-1]
        self.assertEqual((row["symbol"], row["date"], row["close"]), ("TVC:US02Y", self.days[-2], self.bars["AAA"]["c"][-2]))
        self.assertNotIn("US02Y", self.saved["feed/days"]["t"])

    def test_nothing_goes_up_twice_or_when_the_source_is_silent(self):
        self.night(self.days[-2])
        self.assertIn("no session has finished", self.night(self.days[-2])[1]["hold"])
        before = json.dumps(self.saved)
        d, man, _ = self.night(self.days[-1], source=lambda *a, **k: (_ for _ in ()).throw(refused()))
        self.assertIn("did not answer", man["hold"])
        self.assertEqual(json.dumps(self.saved), before)
        with mock.patch.object(sys, "argv", ["x", "--out", d]), self.assertRaises(SystemExit) as e:
            upload_list.main()
        self.assertIn("DO NOT UPLOAD", str(e.exception))

    def test_lists_each_write_with_the_version_it_replaces(self):
        d, man, _ = self.night(self.days[-1])
        said = []
        with mock.patch.object(sys, "argv", ["x", "--out", d, "--versions", "feed/core=9"]), mock.patch("builtins.print", side_effect=said.append):
            upload_list.main()
        first, last = map(json.loads, said)
        self.assertEqual([(w["collection"], w["doc_id"], w.get("if_version")) for w in first], [("feed", "core", 9), ("feed", "extra", None)])
        self.assertEqual([(w["collection"], w["doc_id"], w.get("if_version")) for w in last], [("feed", "days", None), ("packs", "00", None)])
        self.assertTrue(all(os.path.exists(w["file_path"]) for w in first + last))

    def test_a_lost_second_upload_is_made_up_the_next_time(self):
        self.night(self.days[-3])
        self.night(self.days[-2])
        kept = {k: v for k, v in self.saved.items() if k.startswith("packs/") or k == "feed/days"}
        self.night(self.days[-1])
        self.saved.update(kept)
        self.assertEqual(self.night(self.days[-1])[1]["hold"], "")
        self.assertEqual(self.chart_rows("AAA")[-1][0], self.days[-1])

    def test_follows_the_watchlist_and_portfolio(self):
        saved = {"dash/params": ({"custom": ["NASDAQ:AMD"], "pf": ["AMEX:SPY"]}, 1), "user/monitor": ({"tickers": ["NYSE:BA", "NASDAQ:AMD"]}, 1),
                 "user/portfolio": ({"holdings": [{"sym": "NYSE:GE", "shares": 1}, {"sym": "bad one"}]}, 1)}
        self.assertEqual(rf.listed(saved), ["NASDAQ:AMD", "AMEX:SPY", "NYSE:BA", "NYSE:GE"])


class NumbersTest(unittest.TestCase):
    def test_close_row_equals_full_row(self):
        for seed in range(20):
            for back in (1, 4):
                b = bars(seed=seed)
                n = len(b["c"]) - back
                old = quote_row("X:Y", "Y", {k: v[:n] for k, v in b.items()}, 1e6, .01)
                old["st"] = carry(b, n)
                full = quote_row("X:Y", "Y", b, 1e6, .01)
                since = {d: row for d, *row in zip(*(b[k] for k in "dohlcv"))}
                got = close_row(old, b["d"], b["c"], since, None, (full["hi52"], full["lo52"]))
                for k, v in full.items():
                    self.assertAlmostEqual(got[k], v, 3, k) if isinstance(v, float) else self.assertEqual(got[k], v, k)
                self.assertEqual(got["st"]["d"], b["d"][-1])
                self.assertEqual(close_row(old, b["d"], b["c"], since, b["d"][-2])["st"]["d"], b["d"][-2] if back > 1 else b["d"][n - 1])

    def test_close_row_gives_up_when_a_session_is_missing_or_split(self):
        b = bars()
        old = {**quote_row("X:Y", "Y", b), "st": carry(b, len(b["c"]) - 3)}
        since = {d: row for d, *row in zip(*(b[k] for k in "dohlcv"))}
        self.assertIsNone(close_row(old, b["d"], b["c"], {b["d"][-1]: since[b["d"][-1]]}))
        self.assertIsNone(close_row(old, b["d"], [x / 2 for x in b["c"]], since))
        self.assertIsNotNone(close_row(old, b["d"], b["c"], since))

    def test_only_finished_sessions_count(self):
        at = lambda *x: rf.last_finished(datetime(2026, 12, *x, tzinfo=timezone.utc))  # noqa: E731
        self.assertEqual((at(22, 18, 0), at(22, 21, 5), at(22, 22, 37), at(23, 3, 0)), ("2026-12-21", "2026-12-21", "2026-12-22", "2026-12-22"))

    def test_breadth_uses_trading_days_only(self):
        """Weekend dates (from something that trades every day) once turned the whole series into zeros."""
        cal = bars(300)["d"]
        up = [100 + i for i in range(300)]
        got = {n: ({}, dict(zip(cal, up if n != "D" else up[::-1]))) for n in "ABCD"}
        out = rf.breadth(got, ["A", "B", "C", "D"], cal)
        self.assertEqual((out["n"], out["s5fi"][-1], out["s5th"][-1], out["add"][-1]), (4, [cal[-1], 75.0], [cal[-1], 75.0], [cal[-1], 2]))
        self.assertTrue(all(date.fromisoformat(d).weekday() < 5 for d, _ in out["s5fi"]))


if __name__ == "__main__":
    unittest.main()
