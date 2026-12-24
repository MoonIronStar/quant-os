"""核心仓的日常建议和长历史回测：过期/缺失数据不给结论，只读展示，研究和日常同一份规则。"""
import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

from qos import cli, config, core
from qos.data import demo
from qos.market import Stock
from qos.store import Bar, Store


def weekdays(start, end):
    d = date.fromisoformat(start)
    while d <= date.fromisoformat(end):
        if d.weekday() < 5:
            yield d.isoformat()
        d += timedelta(days=1)


def path(days, daily):
    value, out = 100.0, []
    for d in days:
        value *= daily
        out.append((d, value))
    return out


def stock(rows):
    return Stock("X", [Bar(d, v, v, v, v, 0, v) for d, v in rows])


def assets(end="2024-03-15", **daily):
    rates = dict({"us": 1.001, "intl": 1.0005, "bond": 1.0, "cash": 1.0001}, **daily)
    days = list(weekdays("2022-12-01", end))
    return {k: stock(path(days, r)) for k, r in rates.items()}


class Snapshot(unittest.TestCase):
    def test_uses_last_finished_month(self):
        snap = core.snapshot(assets(), date(2024, 3, 16))
        self.assertEqual((snap["asof"], snap["month_end"]), ("2024-03-15", "2024-02-29"))
        self.assertEqual(snap["weights"], {"SPY": 1.0})
        self.assertEqual(snap["warnings"], [])

    def test_stale_or_out_of_range_data_is_refused(self):
        with self.assertRaises(ValueError):
            core.snapshot(assets(), date(2024, 4, 10))
        with self.assertRaises(ValueError):
            core.snapshot(assets(), date(2024, 3, 16), "2024-05-01")

    def test_missing_month_end_is_flagged(self):
        """4 月 1 日运行，数据只到 3 月 28 日（3 月最后一天缺）：不能悄悄用 2 月的信号。"""
        snap = core.snapshot(assets("2024-03-27"), date(2024, 3, 31))
        self.assertEqual(snap["month_end"], "2024-02-29")
        self.assertIn("2024-03", snap["warnings"][0])

    def test_one_asset_lagging_uses_the_common_day(self):
        data = assets()
        data["cash"] = stock([(b.date, b.adj) for b in data["cash"].bars if b.date <= "2024-03-13"])
        self.assertEqual(core.snapshot(data, date(2024, 3, 16))["asof"], "2024-03-13")


def series():
    days = list(weekdays("1996-01-01", "2000-06-30"))
    return {core.US: path(days, 1.0004), core.INTL: path(days, 1.0002),
            core.BOND: path(days, 1.0001), core.BILL: [(d, 5.0) for d in days]}


class History(unittest.TestCase):
    def test_runs_from_cache_without_network(self):
        with tempfile.TemporaryDirectory() as tmp:
            for symbol, rows in series().items():
                (Path(tmp) / (symbol.strip("^") + ".csv")).write_text(
                    "".join("%s,%r\n" % r for r in rows))
            with mock.patch("qos.data.http.fetch", side_effect=AssertionError("不该联网")):
                last, out = core.history(tmp)
        self.assertEqual(last, "2000-06-30")
        label, rows = out[0]
        self.assertEqual([name for name, _ in rows], ["核心仓", "只持有标普500"])
        cagr, drawdown = rows[1][1][0], rows[1][1][1]
        self.assertAlmostEqual(cagr, 1.0004 ** 252 - 1, places=3)
        self.assertEqual(drawdown, 0)

    def test_stale_cache_is_refreshed_but_kept_when_offline(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "IRX.csv").write_text("2020-01-02,1.5\n")
            with mock.patch("qos.data.prices.fetch_rate", side_effect=OSError("断网")):
                self.assertEqual(core.load(tmp, core.BILL, date(2021, 1, 1)), [("2020-01-02", 1.5)])
            with mock.patch("qos.data.prices.fetch_rate", return_value=[("2020-12-31", 0.1)]) as got:
                self.assertEqual(core.load(tmp, core.BILL, date(2020, 1, 20)), [("2020-01-02", 1.5)])
                got.assert_not_called()
                self.assertEqual(core.load(tmp, core.BILL, date(2021, 1, 1)), [("2020-12-31", 0.1)])

    def test_signals_do_not_see_the_future(self):
        data = series()
        cut = "1999-03-31"
        short = {s: [r for r in rows if r[0] <= cut] for s, rows in data.items()}
        a, _ = core.simulate(core.Market(data), core.thirds, False, "1997-06-30")
        b, _ = core.simulate(core.Market(short), core.thirds, False, "1997-06-30")
        self.assertEqual(a[:len(b)], b)


class Cli(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        env = mock.patch.dict(os.environ, {"QOS_HOME": tmp.name})
        env.start()
        self.addCleanup(env.stop)
        (self.home / "config.json").write_text(json.dumps(
            {"universe": demo.SYMBOLS, "core": {"value": 30000}}))
        store = Store(self.home / "qos.db")
        demo.load(store)
        store.close()
        today = date.today()
        self.live = assets(today.isoformat())

    def run_cli(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = cli.main(list(argv))
        return code, out.getvalue()

    def test_core_command_prints_amounts_and_saves(self):
        with mock.patch.object(core, "fetch", return_value=self.live):
            code, text = self.run_cli("core")
        self.assertEqual(code, 0, text)
        self.assertIn("SPY 100%  约 30,000", text)
        store = Store(self.home / "qos.db")
        self.addCleanup(store.close)
        self.assertEqual(store.get("core")["weights"], {"SPY": 1.0})
        self.assertIsNone(store.get("paper"))

    def test_weekly_shows_core_and_survives_its_failure(self):
        with mock.patch.object(cli, "cmd_update"), \
                mock.patch.object(core, "fetch", return_value=self.live):
            code, text = self.run_cli("weekly")
        self.assertEqual(code, 0, text)
        self.assertIn("核心仓", (self.home / "weekly.html").read_text(encoding="utf-8"))
        with mock.patch.object(cli, "cmd_update"), \
                mock.patch.object(core, "fetch", side_effect=OSError("限流")):
            code, text = self.run_cli("weekly")
        self.assertEqual(code, 0, text)
        self.assertIn("核心仓建议没更新", text)

    def test_config_checks_core(self):
        for bad in ({"weekly": 1}, {"value": -5}, {"valu": 1}):
            with self.assertRaises(ValueError):
                config.validate(config.merge(config.DEFAULT, {"core": bad}))


if __name__ == "__main__":
    unittest.main()
