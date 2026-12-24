"""本机网页界面。只监听 127.0.0.1，确认下单的要求不低于命令行。

- 访问要带启动时随机生成的 key；别的网页拿不到它，也就伪造不了请求。
- 查 Host 和 Origin，挡 DNS 重绑定和跨站提交。
- 确认下单同样要手输 yes，走同一套过期、急停检查；只能确认模拟盘，IB 计划回命令行。
- 页面里没有任何能改配置或放宽风控的东西。
"""
import hmac
import html
import secrets
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlsplit

from . import backtest, live, report
from .store import Store

HOST = "127.0.0.1"
MAX_BODY = 10000

PAGE = """<!doctype html><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>quant-os</title>
<style>body{font:15px system-ui;max-width:760px;margin:16px auto;padding:0 8px}
table{border-collapse:collapse;display:block;overflow-x:auto;font-size:13px}td,th{padding:4px 6px;
border-bottom:1px solid #8884;text-align:right;white-space:nowrap}form{margin:8px 0}
input,button{font:inherit;padding:4px 8px}.alert{border:2px solid #d97706;padding:8px}
@media(prefers-color-scheme:dark){body{background:#111;color:#eee}}</style>
<h1>quant-os</h1>%s"""


class App:
    def __init__(self, cfg, db_path, key=None):
        self.cfg, self.db_path = cfg, db_path
        self.key = key or secrets.token_urlsafe(24)

    def _form(self, action, body, button):
        return ('<form method="post" action="/%s"><input type="hidden" name="key" value="%s">%s '
                '<button>%s</button></form>') % (action, self.key, body, button)

    def page(self, store, message=""):
        out = ['<p class="alert">%s</p>' % html.escape(message)] if message else []
        halted = store.get("halt")
        if halted:
            out.append('<p class="alert">急停中（%s 起：%s）</p>' % (
                html.escape(halted["since"]), html.escape(halted["reason"])))
        account = live.paper_account(store, self.cfg)
        out.append("<h2>模拟盘</h2><p>现金 %.0f，数据截至 %s</p>" % (
            account["cash"], html.escape(account["asof"] or "—")))
        rows = [["代码", "股数", "成本", "止损"]] + [
            [s, "%g" % round(p["qty"], 2), "%.2f" % p["entry"], "%.2f" % p["stop"]]
            for s, p in sorted(account["positions"].items())]
        out.append(report.html_table(rows) if len(rows) > 1 else "<p>空仓。</p>")
        stats = report.stats_lines(backtest.stats(account["equity"], account["trades"]))
        out.append("<ul>%s</ul>" % "".join("<li>%s</li>" % html.escape(x) for x in stats))
        from . import cli
        core = cli.core_lines(self.cfg, store)
        if core:
            out.append("<h2>核心仓（只看不下单）</h2>%s" % "".join(
                "<div>%s</div>" % html.escape(x) for x in core))
        out.append("<h2>计划</h2>" + self._form("plan", "", "按现有数据出一份模拟盘计划"))
        out.append(self._pending(store))
        if halted:
            out.append("<h2>恢复</h2>" + self._form(
                "resume", '输入 yes <input name="confirm" autocomplete="off">', "恢复开仓"))
        else:
            out.append("<h2>急停</h2>" + self._form(
                "halt", '原因 <input name="reason" required>', "停止开仓并撤模拟盘买单"))
        out.append("<p>更新行情用 <code>python3 -m qos update</code>；IB 的计划和撤单只在命令行里做。</p>")
        return PAGE % "".join(out)

    def _pending(self, store):
        plans = [p for p in store.plans() if p["status"] == "pending"]
        if not plans:
            return "<p>没有待确认的计划。</p>"
        plan = plans[-1]
        out = ["<h3>计划 #%d（%s 收盘）</h3>" % (plan["id"], html.escape(plan["asof"]))]
        if not plan["actions"]:
            return out[0] + "<p>什么都不做。</p>"
        out.append("<ul>%s</ul>" % "".join(
            "<li>%s</li>" % html.escape(live.describe(a)) for a in plan["actions"]))
        hidden = '<input type="hidden" name="plan" value="%d">' % plan["id"]
        if any(a["broker"] != "paper" for a in plan["actions"]):
            out.append("<p>这是券商计划：在命令行里 <code>python3 -m qos approve %d</code>。</p>" % plan["id"])
        else:
            out.append(self._form(
                "approve", hidden + '看清楚后输入 yes <input name="confirm" autocomplete="off">',
                "确认下单（模拟盘）"))
        out.append(self._form("skip", hidden + '原因 <input name="reason" required>', "跳过"))
        return "".join(out)

    def act(self, store, action, form):
        """执行一个提交，返回给用户看的话。"""
        from . import cli  # cli 也会引用本模块

        confirmed = form.get("confirm", "").strip() == "yes"
        if action == "plan":
            plan_id, _, _, _, _, alerts = cli.build_plan(self.cfg, store, "paper")
            return " ".join(["已出计划 #%d。" % plan_id] + alerts)
        if action == "approve":
            plan = store.plan(int(form.get("plan", "0")))
            live.check_approvable(plan, halted=store.get("halt"))
            if any(a["broker"] != "paper" for a in plan["actions"]):
                raise ValueError("券商计划只能在命令行里确认")
            if not plan["actions"]:
                return "这个计划没有动作。"
            if not confirmed:
                return "没有输入 yes，未执行。"
            live.approve_paper(store, self.cfg, plan)
            return "模拟订单已挂，下一交易日开盘成交。"
        if action == "skip":
            live.skip(store, int(form.get("plan", "0")), form.get("reason", ""))
            return "已记录跳过。"
        if action == "halt":
            reason = form.get("reason", "").strip() or "网页急停"
            count = live.halt(store, self.cfg, reason, datetime.now().date().isoformat())
            return "已急停，撤掉模拟盘挂单 %d 笔。IB 的挂单没有动。" % count
        if action == "resume":
            if not confirmed:
                return "没有输入 yes，保持急停。"
            store.put("halt", None)
            return "已恢复。重新出计划后生效。"
        raise ValueError("没有这个操作")


def handler(app):
    class Handler(BaseHTTPRequestHandler):
        def _local(self):
            """请求确实是冲着本机这个端口来的，不是别的网页转来的。"""
            port = self.server.server_address[1]
            names = {"%s:%d" % (h, port) for h in (HOST, "localhost")}
            origin = self.headers.get("Origin")
            return self.headers.get("Host") in names and \
                (origin is None or origin in {"http://" + n for n in names})

        def _send(self, code, body):
            data = body.encode("utf-8")
            self.send_response(code)
            for name, value in (
                    ("Content-Type", "text/html; charset=utf-8"), ("Content-Length", str(len(data))),
                    ("Cache-Control", "no-store"), ("Referrer-Policy", "same-origin"),
                    ("X-Frame-Options", "DENY"),
                    ("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; "
                     "form-action 'self'; frame-ancestors 'none'")):
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(data)

        def _allowed(self, key):
            return self._local() and hmac.compare_digest(key.encode(), app.key.encode())

        def _serve(self, action=None, form=None):
            store, message, code = Store(app.db_path), "", 200
            try:
                if action:
                    try:
                        message = app.act(store, action, form)
                    except (ValueError, RuntimeError, OSError) as exc:
                        message, code = "没做成：%s" % exc, 400
                self._send(code, app.page(store, message))
            finally:
                store.close()

        def do_GET(self):
            url = urlsplit(self.path)
            key = parse_qs(url.query).get("key", [""])[0]
            if url.path != "/" or not self._allowed(key):
                return self._send(403, PAGE % "<p>用启动时打印的完整网址打开。</p>")
            self._serve()

        def do_POST(self):
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = -1
            if not 0 <= length <= MAX_BODY:
                return self._send(413, PAGE % "<p>请求太大。</p>")
            body = self.rfile.read(length).decode("utf-8", "replace")
            form = {k: v[0] for k, v in parse_qs(body).items()}
            if not self._allowed(form.get("key", "")):
                return self._send(403, PAGE % "<p>拒绝。</p>")
            self._serve(urlsplit(self.path).path.strip("/"), form)

        def log_message(self, *args):
            pass  # 默认会把带 key 的网址打到终端

    return Handler


def make_server(app, port):
    return HTTPServer((HOST, port), handler(app))


def serve(cfg, db_path, port):
    app = App(cfg, db_path)
    with make_server(app, port) as server:
        print("打开：http://%s:%d/?key=%s" % (HOST, server.server_address[1], app.key))
        print("Ctrl+C 停止。这个网址能确认下单，别发给别人。", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\n已停止。")
