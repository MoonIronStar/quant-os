"""历史指数成分股票池：某天只能用那天已经生效的成分，缺行情的要数得出来。"""
import contextlib
import copy
import io
import tempfile
import unittest
import urllib.error
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from qos import backtest, cli, compare, config, engine
from qos.data import demo, prices, sp500
from qos.market import Stock
from qos.screener import screen
from qos.store import Bar, Store

INTERVALS = """ticker,company,start_date,end_date
AAL,Alexander & Alexander Services,1996-01-02,1997-01-15
AAL,American Airlines Group,2015-03-23,2024-09-23
FB,Facebook,2013-12-23,2022-06-09
META,Meta Platforms,2022-06-09,
WLTW,Willis Towers Watson,2016-01-05,2022-01-10
WTW,Willis Towers Watson,2022-01-10,
PSKY,Paramount Skydance,2025-08-08,2026-10-06
BRK.B,Berkshire Hathaway,2010-02-16,
TWTR,Twitter,2018-06-07,2022-11-01
"""
CHANGES = """date,action,ticker,company,reason,related,note,source
2022-06-09,add,META,Meta Platforms,rename,FB,,
2022-06-09,remove,FB,Meta Platforms,rename,META,,
2022-01-10,add,WTW,Willis Towers Watson,replacement,WLTW,,
2022-01-10,remove,WLTW,Willis Towers Watson,acquired,WTW,,
2024-09-23,add,PLTR,Palantir,market cap,AAL,,
2024-09-23,remove,AAL,American Airlines Group,market cap,PLTR,,
2026-10-06,remove,PSKY,Paramount Skydance,rename,SKYD,,
"""


def chains():
    return {(c["symbol"], c["names"][-1]): c for c in sp500.parse(INTERVALS, CHANGES)}


class Parse(unittest.TestCase):
    def test_rename_joins_into_one_company(self):
        c = chains()[("META", "Meta Platforms")]
        self.assertEqual(c["spans"], [["2013-12-23", ""]])
        self.assertIn("Facebook", c["names"])

    def test_rename_logged_as_replacement_with_same_name(self):
        self.assertEqual(chains()[("WTW", "Willis Towers Watson")]["spans"], [["2016-01-05", ""]])

    def test_rename_after_leaving_index_moves_data_symbol(self):
        self.assertIn(("SKYD", "Paramount Skydance"), chains())

    def test_replacement_is_not_a_rename(self):
        c = chains()[("AAL", "American Airlines Group")]
        self.assertEqual(c["spans"], [["2015-03-23", "2024-09-23"]])

    def test_share_class_uses_dash(self):
        self.assertIn(("BRK-B", "Berkshire Hathaway"), chains())


class Identity(unittest.TestCase):
    def test_reused_ticker_is_rejected(self):
        old = chains()[("AAL", "Alexander & Alexander Services")]
        new = chains()[("AAL", "American Airlines Group")]
        self.assertFalse(sp500.same_company(old, "American Airlines Group Inc.", "EQUITY"))
        self.assertTrue(sp500.same_company(new, "American Airlines Group Inc.", "EQUITY"))

    def test_fund_or_unknown_name_is_rejected_after_leaving(self):
        c = chains()[("TWTR", "Twitter")]
        self.assertFalse(sp500.same_company(c, "Twitter Daily Buffer ETF", "ETF"))
        self.assertFalse(sp500.same_company(c, None, "EQUITY"))

    def test_current_member_is_trusted(self):
        self.assertTrue(sp500.same_company(chains()[("META", "Meta Platforms")], None, "EQUITY"))

    def test_punctuation_and_suffixes_are_ignored(self):
        self.assertTrue(sp500.names_match("VF Corporation", "V.F. Corporation"))
        self.assertTrue(sp500.names_match("The Western Union Company", "Western Union Co"))
        self.assertFalse(sp500.names_match("Paramount Global", "Parabolic Technologies, Inc."))
        self.assertFalse(sp500.names_match("General Growth Properties", "General Mills"))


def flat(days, price=100.0):
    return [Bar(d, price, price, price, price, 1e6, price) for d in days]


DAYS = ["2024-01-%02d" % d for d in (2, 3, 4, 5, 8, 9, 10, 11, 12, 15, 16, 17, 18, 19, 22, 23)]


class Membership(unittest.TestCase):
    def test_spans_are_half_open(self):
        stock = Stock("X", flat(DAYS), spans=[["2024-01-04", "2024-01-09"]])
        self.assertEqual([stock.member(d) for d in DAYS[1:6]], [False, True, True, True, False])
        self.assertTrue(Stock("X", flat(DAYS)).member("1990-01-01"))

    def rules(self):
        cfg = copy.deepcopy(config.DEFAULT)
        cfg["screen"] = {"filters": [], "rank": [], "top_n": 10}
        cfg["strategy"] = {"entry": [{"type": "price_above_sma", "period": 1, "timeframe": "D"}],
                           "exit": [{"type": "price_above_sma", "period": 1, "timeframe": "D"}]}
        cfg["regime"] = None
        return cfg

    def test_screen_and_decide_only_see_members_of_that_day(self):
        cfg = self.rules()
        cfg["strategy"]["entry"] = [{"type": "breakout", "period": 1, "timeframe": "D"}]
        cfg["strategy"]["exit"] = cfg["strategy"]["entry"]
        stocks = {"IN": Stock("IN", flat(DAYS), spans=[["2000-01-01", ""]]),
                  "LATE": Stock("LATE", flat(DAYS), spans=[["2024-01-10", ""]])}
        self.assertEqual([r[0] for r in screen(stocks, "2024-01-09", cfg["screen"])], ["IN"])
        self.assertEqual([r[0] for r in screen(stocks, "2024-01-10", cfg["screen"])],
                         ["IN", "LATE"])
        bench = Stock("SPY", flat(DAYS))
        bought = {a["symbol"] for a in engine.decide(engine.new_account(1e5), stocks, bench,
                                                     "2024-01-09", cfg) if a["side"] == "BUY"}
        self.assertNotIn("LATE", bought)

    def test_later_membership_changes_do_not_affect_earlier_results(self):
        store = Store(":memory:")
        demo.load(store)
        cfg = config.merge(config.DEFAULT, {"universe": demo.SYMBOLS})
        bench = Stock("SPY", store.bars("SPY"))
        cut = bench.dates[900]

        def run(end):
            stocks = {s: Stock(s, store.bars(s), store.facts(s), spans=[["2000-01-01", end]])
                      for s in demo.SYMBOLS}
            return backtest.run(stocks, bench, cfg, end=bench.dates[899])["account"]["equity"]

        self.assertEqual(run(""), run(cut))

    def test_compare_keeps_spans(self):
        store = Store(":memory:")
        demo.load(store)
        cfg = config.merge(config.DEFAULT, {"universe": demo.SYMBOLS})
        stocks = {s: Stock(s, store.bars(s), store.facts(s), spans=[]) for s in demo.SYMBOLS}
        rows = compare.full(stocks, Stock("SPY", store.bars("SPY")), [("x", cfg)])["rows"]
        self.assertEqual(rows[0][1].get("trades", 0), 0)

    def test_delisted_holding_is_closed_at_last_price(self):
        account = engine.new_account(1000)
        account["positions"]["X"] = {"qty": 10, "entry": 100.0, "date": DAYS[0], "stop": 50.0,
                                     "high": 100.0, "risk": 50.0, "fee": 0}
        stock = Stock("X", flat(DAYS[:2], 90.0), spans=[["2000-01-01", ""]])
        cfg = config.DEFAULT
        engine.step(account, {"X": stock}, DAYS[2], cfg)
        self.assertIn("X", account["positions"])  # 短暂停牌不动
        engine.step(account, {"X": stock}, DAYS[-1], cfg)
        self.assertEqual(account["positions"], {})
        self.assertEqual(account["trades"][0]["reason"], "delisted")


class Coverage(unittest.TestCase):
    def test_counts_missing_member_days(self):
        members = {"chains": [
            {"symbol": "A", "names": ["A"], "spans": [["2000-01-01", ""]], "ok": True},
            {"symbol": "B", "names": ["Bee"], "spans": [["2000-01-01", DAYS[8]]], "ok": False},
            {"symbol": "C", "names": ["C"], "spans": [["2000-01-01", "2001-01-01"]], "ok": False}]}
        stocks = {"A": Stock("A", flat(DAYS), facts=[])}
        out = sp500.coverage(members, stocks, DAYS)
        self.assertEqual(out["companies"], 2)
        self.assertEqual(out["missing"], [("B", "Bee", 8)])
        self.assertAlmostEqual(out["missing_share"], 8 / 24)
        self.assertEqual(out["no_facts"], ["A"])


class Yahoo(unittest.TestCase):
    def test_empty_history_is_not_a_crash(self):
        payload = {"chart": {"result": [{"meta": {"longName": "Gone Inc"}, "indicators": {
            "quote": [{}], "adjclose": [{}]}}]}}
        meta = {}
        bars, _ = prices.parse_yahoo(payload, datetime(2024, 1, 2, tzinfo=timezone.utc), meta)
        self.assertEqual((bars, meta["longName"]), ([], "Gone Inc"))


class Command(unittest.TestCase):
    def fetch(self, symbol, years=12, now=None, meta=None):
        if symbol == "TWTR":
            raise urllib.error.HTTPError("u", 404, "Not Found", None, None)
        meta = {} if meta is None else meta
        meta.update(longName={"META": "Meta Platforms, Inc."}.get(symbol, symbol),
                    instrumentType="EQUITY")
        return demo.series(len(symbol), start="2018-01-01"), []

    def test_update_then_backtest_reports_what_is_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "c.json"
            path.write_text('{"universe": "sp500"}', encoding="utf-8")
            out = io.StringIO()
            with mock.patch.dict("os.environ", {"QOS_HOME": tmp}), \
                    mock.patch.object(sp500, "download", return_value=(INTERVALS, CHANGES)), \
                    mock.patch.object(prices, "fetch_yahoo", self.fetch), \
                    contextlib.redirect_stdout(out):
                self.assertEqual(cli.main(["--config", str(path), "update",
                                           "--no-fundamentals"]), 0, out.getvalue())
                self.assertEqual(cli.main(["--config", str(path), "backtest",
                                           "--start", "2019-01-01"]), 0, out.getvalue())
            self.assertIn("TWTR", out.getvalue())
            self.assertIn("没有行情", out.getvalue())
            self.assertNotIn("今天挑的名单", out.getvalue())
            self.assertIn("TWTR", (Path(tmp) / "backtest.html").read_text(encoding="utf-8"))

    def test_universe_string_must_be_known(self):
        with self.assertRaises(ValueError):
            config.validate(config.merge(config.DEFAULT, {"universe": "nasdaq"}))


if __name__ == "__main__":
    unittest.main()
