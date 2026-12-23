"""配置写错、输入不对、没人应答时，要么说清楚，要么按最保守的来。"""
import contextlib
import http.client
import io
import json
import os
import tempfile
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

from qos import cli, config, engine
from qos.data import demo, http as fetcher, prices
from qos.store import Store


def load(override):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "c.json"
        path.write_text(json.dumps(override), encoding="utf-8")
        return config.load(path)


class BadConfig(unittest.TestCase):
    def test_refused_with_a_message(self):
        entry = lambda rule: {"strategy": {"entry": [rule]}}
        screen = lambda **kw: {"screen": kw}
        for override in (
                {"ib": {"allow_live": "false"}}, {"ib": {"allow_live": 1}}, {"ib": {"prot": 1}},
                {"notify": {"command": "notify-send"}}, {"notify": {"detail": "no"}},
                {"risk": None}, {"costs": None}, {"risk": {"max_chase": "0.1"}},
                {"risk": {"halt_days": -1}}, {"risk": {"max_positions": True}},
                {"costs": {"per_share": -1}}, {"costs": {"slippage": 5}}, {"initial_cash": 0},
                {"universe": []}, {"universe": "AAPL"},
                screen(filter=[]), screen(top_n=0),
                screen(filters=[{"field": "p_e", "op": "<", "value": 1}]),
                screen(filters=[{"field": "pe", "op": "=<", "value": 1}]),
                screen(filters=[{"field": "pe", "op": "between", "value": 1}]),
                screen(rank=[{"field": "pe", "weight": -1, "higher": True}]),
                entry({"type": "ema_cros", "fast": 3, "slow": 5, "timeframe": "W"}),
                entry({"type": "ema_cross", "timeframe": "W"}),
                entry({"type": "breakout", "period": 20, "timeframe": "Y"}),
                entry({"type": "price_above_sma", "period": 0, "timeframe": "W"}),
                {"regime": {"type": "breakout", "timeframe": "W"}}):
            with self.assertRaises(ValueError, msg=override):
                load(override)

    def test_new_regime_type_is_not_mixed_with_the_old_parameters(self):
        rule = {"type": "ema_cross", "fast": 3, "slow": 5, "timeframe": "W"}
        self.assertEqual(load({"regime": rule})["regime"], rule)
        self.assertEqual(load({"regime": {"period": 8}})["regime"]["period"], 8)
        self.assertIsNone(load({"regime": None})["regime"])

    def test_default_and_comments_still_load(self):
        load({})
        load({"_note": "x", "screen": {"_why": "y"}})


class Commands(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        env = mock.patch.dict(os.environ, {"QOS_HOME": tmp.name})
        env.start()
        self.addCleanup(env.stop)

    def run_cli(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                code = cli.main(list(argv))
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue()

    def test_demo_does_not_overwrite_the_real_report(self):
        (self.home / "backtest.html").write_text("mine", encoding="utf-8")
        self.assertEqual(self.run_cli("demo")[0], 0)
        self.assertEqual((self.home / "backtest.html").read_text(encoding="utf-8"), "mine")

    def test_closed_stdin_means_no(self):
        self.run_cli("halt", "x")
        with mock.patch("builtins.input", side_effect=EOFError):
            code, text = self.run_cli("resume")
        self.assertEqual(code, 0, text)
        self.assertIn("保持急停", text)

    def test_dates_must_be_iso(self):
        for argv in (["backtest", "--start", "2018-1-1"], ["screen", "--date", "yesterday"],
                     ["compare", "--split", "2022/01/01"]):
            code, text = self.run_cli(*argv)
            self.assertEqual(code, 2, text)
            self.assertIn("YYYY-MM-DD", text)

    def test_bad_csv_is_a_message_not_a_traceback(self):
        path = self.home / "x.csv"
        for body in ("d,o\n1,2\n", "date,open,high,low,close,volume\n01/02/2024,1,1,1,1,1\n",
                     "date,open,high,low,close,volume\n2024-01-02,0,1,1,1,1\n",
                     "date,open,high,low,close,volume\n2024-01-02,1,1,1,,1\n"):
            path.write_text(body, encoding="utf-8")
            code, text = self.run_cli("import", "X", str(path))
            self.assertEqual(code, 1, text)
            self.assertIn("CSV", text)

    def test_weekly_notifies_on_any_failure(self):
        with mock.patch.object(cli, "_notify") as sent, \
                mock.patch.object(cli, "build_plan", side_effect=KeyError("boom")):
            with self.assertRaises(KeyError):
                cli.main(["weekly", "--no-update"])
        self.assertIn("出错", sent.call_args[0][1])


class Holdings(unittest.TestCase):
    def test_holding_that_dropped_out_of_the_membership_is_still_managed(self):
        store = Store(":memory:")
        demo.load(store)
        store.put("sp500", {"chains": [
            {"symbol": "DEMO1", "names": ["a"], "spans": [["2000-01-01", ""]], "ok": True},
            {"symbol": "DEMO2", "names": ["b"], "spans": [["2000-01-01", "2019-01-01"]], "ok": False}]})
        account = engine.new_account(1000)
        account["positions"]["DEMO2"] = {}
        store.put("paper", account)
        cfg = config.merge(config.DEFAULT, {"universe": "sp500"})
        stocks, _ = cli.load_market(store, cfg)
        self.assertIn("DEMO2", stocks)
        self.assertFalse(stocks["DEMO2"].member("2020-01-01"))  # 只管卖出，不会再买


class Truncated(unittest.TestCase):
    def test_half_downloaded_body_is_retried(self):
        class Body:
            headers = {}
            calls = 0

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                Body.calls += 1
                if Body.calls == 1:
                    raise http.client.IncompleteRead(b"")
                return b"ok"

        with mock.patch("urllib.request.urlopen", return_value=Body()), mock.patch("time.sleep"):
            self.assertEqual(fetcher.fetch(urllib.request.Request("https://x.test/"))[0], b"ok")

    def test_truncation_that_never_recovers_is_an_os_error(self):
        with mock.patch("urllib.request.urlopen",
                        side_effect=http.client.IncompleteRead(b"")), mock.patch("time.sleep"):
            with self.assertRaises(OSError):
                fetcher.fetch(urllib.request.Request("https://x.test/"))


if __name__ == "__main__":
    unittest.main()
