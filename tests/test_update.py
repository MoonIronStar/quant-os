"""update 在限流和中断下要能跑完：退避、续传、汇总，且不把失败当成功。"""
import contextlib
import io
import unittest
import urllib.error
import urllib.request
from unittest import mock

from qos import update
from qos.data import http, prices, sec
from qos.store import Bar, Store


def error(code, headers=None):
    return urllib.error.HTTPError("u", code, "x", headers, None)


class Response:
    headers = {}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return b"ok"


class Http(unittest.TestCase):
    def fetch(self, effects):
        waits = []
        req = urllib.request.Request("https://example.test/")
        with mock.patch("urllib.request.urlopen", side_effect=effects) as opened, \
                mock.patch("time.sleep", waits.append):
            try:
                return http.fetch(req)[0], waits, opened.call_count
            except OSError as exc:
                return exc, waits, opened.call_count

    def test_rate_limit_backs_off_then_succeeds(self):
        body, waits, calls = self.fetch([error(429), error(429), Response()])
        self.assertEqual((body, waits, calls), (b"ok", list(http.WAITS[:2]), 3))

    def test_retry_after_header_is_honoured_and_capped(self):
        _, waits, _ = self.fetch([error(429, {"Retry-After": "50"}),
                                  error(429, {"Retry-After": "9999"}), Response()])
        self.assertEqual(waits, [50, http.RETRY_AFTER_CAP])

    def test_gives_up_after_last_wait(self):
        out, waits, calls = self.fetch([error(429)] * 20)
        self.assertEqual((out.code, waits, calls), (429, list(http.WAITS), len(http.WAITS) + 1))

    def test_not_found_is_not_retried(self):
        out, waits, calls = self.fetch([error(404)])
        self.assertEqual((out.code, waits, calls), (404, [], 1))

    def test_server_and_network_errors_are_retried(self):
        body, _, calls = self.fetch([error(500), ConnectionResetError(), Response()])
        self.assertEqual((body, calls), (b"ok", 3))

    def test_requests_to_one_host_are_spaced(self):
        waits = []
        req = urllib.request.Request("https://gap.test/")
        with mock.patch("urllib.request.urlopen", return_value=Response()), \
                mock.patch("time.sleep", waits.append), \
                mock.patch("time.monotonic", return_value=100.0):
            http.fetch(req, gap=2.0)
            http.fetch(req, gap=2.0)
        self.assertEqual(waits, [2.0])

    def test_error_payload_is_a_clear_message(self):
        with self.assertRaises(ValueError):
            prices.parse_yahoo({"chart": {"result": None, "error": "boom"}}, None)


class Resume(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        self.calls, self.broken, self.day = [], {}, "2024-01-03"
        self.addCleanup(self.store.db.close)

    def fetch(self, symbol, years=12, now=None, meta=None):
        self.calls.append(symbol)
        if symbol in self.broken:
            raise self.broken[symbol]
        return [Bar(self.day, 1, 1, 1, 1, 1, 1)], []

    def run_update(self, symbols, **kw):
        self.calls, out = [], io.StringIO()
        with mock.patch.object(prices, "fetch_yahoo", self.fetch), contextlib.redirect_stdout(out):
            try:
                update.fixed(self.store, list(symbols), "SPY", 10, False, **kw)
            except ValueError as exc:
                print(exc)
        return out.getvalue()

    def test_rerun_only_fetches_what_failed(self):
        self.broken["B"] = error(429)
        text = self.run_update("ABC")
        self.assertIn("更新失败 1 只：B（限流（429） 1）", text)
        self.broken = {}
        self.run_update("ABC")
        self.assertEqual(self.calls, ["SPY", "B"])

    def test_new_trading_day_or_force_refetches(self):
        self.run_update("A")
        self.run_update("A")
        self.assertEqual(self.calls, ["SPY"])
        self.run_update("A", force=True)
        self.assertEqual(self.calls, ["SPY", "A"])
        self.day = "2024-01-04"
        self.run_update("A")
        self.assertEqual(self.calls, ["SPY", "A"])

    def test_lagging_symbol_is_fetched_again(self):
        self.run_update("A")
        self.day = "2024-01-02"  # 基准到 01-03，个股只给到 01-02

        def fetch(symbol, years=12, now=None, meta=None):
            self.calls.append(symbol)
            return [Bar("2024-01-03" if symbol == "SPY" else "2024-01-02", 1, 1, 1, 1, 1, 1)], []

        self.fetch = fetch
        self.run_update("Z")
        self.run_update("Z")
        self.assertEqual(self.calls, ["SPY", "Z"])

    def test_stops_after_a_streak_of_rate_limits(self):
        symbols = "ABCDEFGH"
        self.broken = {s: error(429) for s in symbols}
        text = self.run_update(symbols)
        self.assertEqual(len(self.calls), 1 + update.MAX_STREAK)
        self.assertIn("没试", text)

    def test_stops_when_the_network_is_down(self):
        symbols = "ABCDEFGH"
        self.broken = {s: urllib.error.URLError("down") for s in symbols}
        self.run_update(symbols)
        self.assertEqual(len(self.calls), 1 + update.MAX_STREAK)

    def test_import_makes_update_fetch_again(self):
        self.run_update("A")
        update.forget(self.store, "A")
        self.run_update("A")
        self.assertEqual(self.calls, ["SPY", "A"])

    def test_transient_failure_is_retried_in_the_same_run(self):
        flaky = [error(500)]

        def fetch(symbol, years=12, now=None, meta=None):
            self.calls.append(symbol)
            if symbol == "A" and flaky:
                raise flaky.pop()
            return [Bar(self.day, 1, 1, 1, 1, 1, 1)], []

        self.fetch = fetch
        text = self.run_update("AB")
        self.assertNotIn("更新失败", text)
        self.assertEqual(self.calls, ["SPY", "A", "B", "A"])

    def test_cached_ticker_map_when_sec_refuses(self):
        self.store.put("cik", {"A": 1})
        with mock.patch.object(sec, "ticker_map", side_effect=error(403)), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(update.Job(self.store, 10, True, False).cik, {"A": 1})


if __name__ == "__main__":
    unittest.main()
