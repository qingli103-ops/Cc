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
from datetime import date, datetime, timedelta, timezone
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import refresh_feed as rf  # noqa: E402
import upload_list  # noqa: E402
from indicators import carry, light_row, quote_row  # noqa: E402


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

    def test_a_refused_run_keeps_every_last_good_value(self):
        b = bars()
        row = quote_row("NASDAQ:NVDA", "NVIDIA", b, 200, 1)
        prev = {"asof": "2026-01-02", "quotes": [row], "sectors": [], "custom": [], "pf_quotes": [], "events": [{"id": "e"}],
                "spx_daily": [{"date": "2026-01-02", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1}]}
        breadth = {"n": 503, "s5fi": [["2026-01-02", 55.0]], "s5th": [], "add": []}
        p, o = tempfile.mkdtemp(), tempfile.mkdtemp()
        save(p, "snap__latest.json", prev)
        save(p, "feed__extra.json", {"breadth": breadth, "market": [{"id": "n"}], "news": {"NVDA": [{"id": "m"}]}})
        with mock.patch.object(rf.urllib.request, "urlopen", side_effect=lambda *a, **k: (_ for _ in ()).throw(refused())), \
                mock.patch.object(sys, "argv", ["x", "--prev", p, "--out", o, "--minutes", "0.01", "--pause", "0"]), mock.patch("builtins.print"):
            rf.main()
        s, x = load(o, "snap__latest.json"), load(o, "feed__extra.json")
        self.assertEqual((s["quotes"][0]["close"], s["asof"], s["events"]), (row["close"], "2026-01-02", [{"id": "e"}]))
        self.assertEqual((x["breadth"], x["market"], x["news"]), (breadth, [{"id": "n"}], {"NVDA": [{"id": "m"}]}))


    def test_a_quick_run_cut_short_keeps_todays_open_and_bars(self):
        b = bars()
        full = quote_row("NASDAQ:NVDA", "NVIDIA", b, 200, 1)
        full["st"] = carry(b, len(b["c"]) - 1)
        on = b["d"][-1]
        old_bars = {"d": on, "m": [0], "o": [1], "h": [1], "l": [1], "c": [1], "v": [1]}
        at = [int(datetime.fromisoformat(d + "T15:00:00").replace(tzinfo=timezone.utc).timestamp()) for d in b["d"]]
        meta = {"exchangeTimezoneName": "America/New_York", "regularMarketTime": at[-1], "regularMarketDayHigh": b["h"][-1],
                "regularMarketDayLow": b["l"][-1], "regularMarketVolume": 5, "fiftyTwoWeekHigh": full["hi52"], "fiftyTwoWeekLow": full["lo52"]}
        spark = {"spark": {"result": [{"symbol": "NVDA", "response": [{"meta": meta, "timestamp": at, "indicators": {"quote": [{"close": b["c"]}]}}]}]}}
        spy = {"chart": {"result": [{"meta": {}, "timestamp": [at[-1] - at[-1] % 86400 + 52200 + 3600 * h for h in (0, 1)],
                                     "indicators": {"quote": [{k: [2, 2] for k in ("open", "high", "low", "close", "volume")}]}}]}}
        p, o = tempfile.mkdtemp(), tempfile.mkdtemp()
        row = {**full, "symbol": "AMEX:SPY", "ticker": "SPY"}
        save(p, "snap__latest.json", {"quotes": [full, row], "sectors": [], "custom": [], "pf_quotes": []})
        save(p, "feed__today.json", {"b": {"NVDA": old_bars}})

        def answer(req, **k):
            url = req.full_url
            if "/spark" in url and "NVDA" in url:
                return Reply(json.dumps(spark).encode())
            if "/chart/SPY" in url and "5m" in url:
                return Reply(json.dumps(spy).encode())
            raise urllib.error.HTTPError(url, 404, "none", {}, None)
        with mock.patch.object(rf.urllib.request, "urlopen", side_effect=answer), mock.patch("builtins.print"), \
                mock.patch.object(sys, "argv", ["x", "--prev", p, "--out", o, "--mode", "quick", "--minutes", "1", "--pause", "0"]):
            rf.main()
        got = {r["ticker"]: r for r in load(o, "snap__latest.json")["quotes"]}["NVDA"]
        self.assertEqual((got["day_o"], got["gap"], got["volume"]), (full["day_o"], full["gap"], 5))
        kept = load(o, "feed__today.json")["b"]
        self.assertEqual(sorted(kept), ["NVDA", "SPY"])
        self.assertEqual(kept["NVDA"], old_bars)


class PublishTest(unittest.TestCase):
    """What an unattended run may upload."""

    def run_quick(self, market_time, answers=True):
        b = bars()
        full = {**quote_row("SP:SPX", "S&P 500", b, 200, 1), "st": carry(b, len(b["c"]) - 1)}
        d = tempfile.mkdtemp()
        with open(os.path.join(d, "snap"), "w", encoding="utf-8") as h:
            h.write(json.dumps({"notice": "x", "id": "latest", "version": 7, "data": {"quotes": [full], "sectors": []}}) + "\n")
        with open(os.path.join(d, "feed"), "w", encoding="utf-8") as h:
            h.write(json.dumps({"id": "extra", "version": 3, "data": {"market": [{"id": "n"}]}}) + "\n")
        at = [int(datetime.fromisoformat(x + "T15:00:00").replace(tzinfo=timezone.utc).timestamp()) for x in b["d"]]
        meta = {"exchangeTimezoneName": "America/New_York", "regularMarketTime": market_time, "regularMarketDayHigh": 1,
                "regularMarketDayLow": 1, "regularMarketVolume": 5, "fiftyTwoWeekHigh": 9, "fiftyTwoWeekLow": 1}
        at[-1] = market_time
        spark = {"spark": {"result": [{"symbol": "^GSPC", "response": [{"meta": meta, "timestamp": at, "indicators": {"quote": [{"close": b["c"]}]}}]}]}}

        def answer(req, **k):
            if answers and "/spark" in req.full_url and "GSPC" in req.full_url:
                return Reply(json.dumps(spark).encode())
            raise urllib.error.HTTPError(req.full_url, 404, "none", {}, None)
        saved = ["snap=" + os.path.join(d, "snap"), "feed=" + os.path.join(d, "feed")]
        with mock.patch.object(rf.urllib.request, "urlopen", side_effect=answer), mock.patch("builtins.print"), \
                mock.patch.object(sys, "argv", ["x", "--out", d, "--pause", "0", "--saved", *saved]):
            rf.main()
        said = []
        try:
            with mock.patch.object(sys, "argv", ["x", "--out", d, "--saved", *saved]), mock.patch("builtins.print", side_effect=said.append):
                upload_list.main()
        except SystemExit as e:
            said.append(str(e))
        return d, said

    def test_lists_each_write_with_the_version_it_replaces(self):
        d, said = self.run_quick(int(time.time()))
        self.assertEqual(said[0], "BATCH 1 OF 1")
        self.assertEqual({w["path"]: w.get("ifVersion") for w in json.loads(said[1])}, {"snap/latest": 7, "feed/extra": 3})
        self.assertTrue(all(os.path.isabs(w["file_path"]) and os.path.exists(w["file_path"]) for w in json.loads(said[1])))

    def test_takes_folders_of_documents_and_versions_by_hand(self):
        d, _ = self.run_quick(int(time.time()))
        folder = os.path.join(d, "db", "snap")
        os.makedirs(folder)
        save(folder, "latest.json", {"asof": "x"})
        self.assertEqual(rf.read_saved(["snap=" + folder]), {"snap/latest": ({"asof": "x"}, None)})
        said = []
        with mock.patch.object(sys, "argv", ["x", "--out", d, "--versions", "snap/latest=9", "feed/extra=4"]), \
                mock.patch("builtins.print", side_effect=said.append):
            upload_list.main()
        self.assertEqual({w["path"]: w["ifVersion"] for w in json.loads(said[1])}, {"snap/latest": 9, "feed/extra": 4})
        with mock.patch.object(sys, "argv", ["x", "--out", d, "--writes", "--versions", "snap/latest=9", "feed/extra=4"]), \
                mock.patch("builtins.print", side_effect=said.append):
            upload_list.main()
        self.assertEqual({(w["collection"], w["doc_id"], w["if_version"]) for w in json.loads(said[3])}, {("snap", "latest", 9), ("feed", "extra", 4)})

    def test_uploads_nothing_on_a_holiday_or_when_the_source_is_silent(self):
        self.assertIn("DO NOT UPLOAD: the US market has not traded today", self.run_quick(int(time.time()) - 3 * 86400)[1])
        self.assertIn("DO NOT UPLOAD: the source did not answer for the S&P 500", self.run_quick(0, answers=False)[1])

    def test_follows_the_watchlist_and_portfolio(self):
        saved = {"dash/params": ({"custom": ["NASDAQ:AMD"], "pf": ["AMEX:SPY"]}, 1), "user/monitor": ({"tickers": ["NYSE:BA", "NASDAQ:AMD"]}, 1),
                 "user/portfolio": ({"holdings": [{"sym": "NYSE:GE", "shares": 1}, {"sym": "bad one"}]}, 1)}
        self.assertEqual(rf.listed(saved), ["NASDAQ:AMD", "AMEX:SPY", "NYSE:BA", "NYSE:GE"])


class NumbersTest(unittest.TestCase):
    def test_light_row_equals_full_row(self):
        for seed in range(20):
            b = bars(seed=seed)
            full = quote_row("X:Y", "Y", b, 1e6, .01)
            old = quote_row("X:Y", "Y", {k: v[:-1] for k, v in b.items()}, 1e6, .01)
            old["st"] = carry(b, len(b["c"]) - 1)
            day = {"o": b["o"][-1], "h": b["h"][-1], "l": b["l"][-1], "v": b["v"][-1], "hi52": full["hi52"], "lo52": full["lo52"]}
            got = light_row(old, b["d"], b["c"], day, b["d"][-1])
            for k, v in full.items():
                self.assertAlmostEqual(got[k], v, 3, k) if isinstance(v, float) else self.assertEqual(got[k], v, k)

    def test_light_row_gives_up_when_a_session_is_missing(self):
        b = bars()
        old = {**quote_row("X:Y", "Y", b), "st": carry(b, len(b["c"]) - 3)}
        self.assertIsNone(light_row(old, b["d"], b["c"], {}, b["d"][-1]))

    def test_prices_carry_the_market_clock_not_the_build_time(self):
        at, built = (datetime(2026, 12, 22, h, m, tzinfo=timezone.utc) for h, m in ((15, 4), (15, 40)))
        self.assertEqual(rf.price_time(at.timestamp(), built), at.isoformat())
        close, evening = (datetime(2026, 12, 22, h, 5, tzinfo=timezone.utc) for h in (21, 22))
        self.assertEqual(rf.price_time(close.timestamp(), evening), evening.isoformat())
        self.assertIsNone(rf.price_time(None, built))

    def test_breadth_uses_trading_days_only(self):
        """Weekend dates (from something that trades every day) once turned the whole series into zeros."""
        cal = bars(300)["d"]
        ts = [int(datetime.fromisoformat(d + "T15:00:00").replace(tzinfo=timezone.utc).timestamp()) for d in cal]
        up = [100 + i for i in range(300)]
        spark = lambda names: json.dumps({"spark": {"result": [{"symbol": n, "response": [{"meta": {}, "timestamp": ts, "indicators": {  # noqa: E731
            "quote": [{"close": up if n != "D" else up[::-1]}]}}]} for n in names]}})
        f = mock.Mock()
        f.json = lambda path, **q: json.loads(spark(q["symbols"].split(",")))
        out, _ = rf.breadth(f, ["A", "B", "C", "D"], cal)
        self.assertEqual((out["n"], out["s5fi"][-1], out["s5th"][-1], out["add"][-1]), (4, [cal[-1], 75.0], [cal[-1], 75.0], [cal[-1], 2]))
        self.assertTrue(all(date.fromisoformat(d).weekday() < 5 for d, _ in out["s5fi"]))


if __name__ == "__main__":
    unittest.main()
