"""网页确认下单不能比命令行松：要 key、要本机、要手输 yes，过期和急停照挡。"""
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, timedelta
from pathlib import Path

from qos import config, web
from qos.data import demo
from qos.store import Store

OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class Web(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "qos.db"
        self.cfg = config.merge(config.DEFAULT, {"universe": demo.SYMBOLS})
        self.store = Store(self.path)
        self.addCleanup(self.store.close)
        demo.load(self.store)
        self.app = web.App(self.cfg, self.path)
        server = web.make_server(self.app, 0)
        self.address = server.server_address
        self.url = "http://127.0.0.1:%d/" % server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

    def call(self, path="", data=None, headers=None):
        body = urllib.parse.urlencode(data).encode() if data is not None else None
        req = urllib.request.Request(self.url + path, data=body, headers=headers or {})
        try:
            with OPENER.open(req, timeout=10) as resp:
                return resp.status, resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, exc.read().decode("utf-8")

    def post(self, action, headers=None, **form):
        return self.call(action, dict({"key": self.app.key}, **form), headers)

    def plan(self, broker="paper", age=0):
        day = (date.today() - timedelta(days=age)).isoformat()
        self.store.put("paper", dict(self.account(), asof=day))
        return self.store.add_plan(day, [{
            "side": "BUY", "symbol": "DEMO1", "qty": 1, "limit": 10.0, "stop": 9.0, "score": 1,
            "reason": "entry", "price": 9.8, "broker": broker}])

    def account(self):
        return {"cash": 1000.0, "positions": {}, "orders": [], "trades": [], "peak": 1000.0,
                "halt_until": "", "cooldown": {}, "equity": [], "asof": ""}

    def test_core_advice_is_shown_without_any_form(self):
        self.assertNotIn("核心仓", self.call("?key=" + self.app.key)[1])
        self.store.put("core", {"asof": "2024-03-15", "month_end": "2024-02-29",
                                "sleeves": [["趋势", "SPY"]], "weights": {"SPY": 1.0},
                                "warnings": []})
        page = self.call("?key=" + self.app.key)[1]
        self.assertIn("核心仓（只看不下单）", page)
        self.assertIn("SPY 100%", page)

    def status(self, plan_id):
        return self.store.plan(plan_id)["status"]

    def test_listens_on_loopback_only(self):
        self.assertEqual(self.address[0], "127.0.0.1")

    def test_page_needs_the_key(self):
        self.plan()
        self.assertEqual(self.call()[0], 403)
        self.assertEqual(self.call("?key=guess")[0], 403)
        code, text = self.call("?key=" + self.app.key)
        self.assertEqual(code, 200)
        self.assertIn("DEMO1", text)
        self.assertNotIn("DEMO1", self.call()[1])

    def test_approve_needs_key_local_origin_and_yes(self):
        plan = self.plan()
        refused = [
            self.call("approve", {"plan": plan, "confirm": "yes"}),
            self.post("approve", {"Origin": "https://evil.example"}, plan=plan, confirm="yes"),
            self.post("approve", {"Host": "evil.example"}, plan=plan, confirm="yes")]
        self.assertEqual([c for c, _ in refused], [403, 403, 403])
        self.post("approve", plan=plan, confirm="y")
        self.post("approve", plan=plan)
        self.assertEqual(self.status(plan), "pending")
        code, text = self.post("approve", plan=plan, confirm="yes")
        self.assertEqual((code, self.status(plan)), (200, "approved"), text)
        self.assertEqual(len(self.store.get("paper")["orders"]), 1)
        self.assertEqual(self.post("approve", plan=plan, confirm="yes")[0], 400)  # 不能执行两次

    def test_broker_plans_cannot_be_approved_here(self):
        plan = self.plan(broker="ib")
        self.assertNotIn("确认下单", self.call("?key=" + self.app.key)[1])
        self.assertEqual(self.post("approve", plan=plan, confirm="yes")[0], 400)
        self.assertEqual(self.status(plan), "pending")

    def test_old_plan_and_halt_are_enforced(self):
        old = self.plan(age=30)
        self.assertEqual(self.post("approve", plan=old, confirm="yes")[0], 400)
        plan = self.plan()
        self.post("halt", reason="<b>停</b>")
        code, text = self.post("approve", plan=plan, confirm="yes")
        self.assertEqual((code, self.status(plan)), (400, "pending"))
        self.assertIn("&lt;b&gt;", text)
        self.assertNotIn("<b>", text)
        self.post("resume", confirm="no")
        self.assertTrue(self.store.get("halt"))
        self.post("resume", confirm="yes")
        self.assertFalse(self.store.get("halt"))

    def test_plan_and_skip(self):
        code, text = self.post("plan")
        self.assertEqual(code, 200, text)
        plan = self.store.plans()[-1]["id"]
        self.assertEqual(self.post("skip", plan=plan, reason=" ")[0], 400)
        self.post("skip", plan=plan, reason="不想买")
        self.assertEqual(self.status(plan), "skipped")

    def test_oversized_and_unknown_requests(self):
        self.assertEqual(self.post("approve", plan="x" * 20000)[0], 413)
        self.assertEqual(self.post("delete-everything")[0], 400)


if __name__ == "__main__":
    unittest.main()
