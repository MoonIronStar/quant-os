"""命令行入口：python3 -m qos <命令>。"""
import argparse
import json
import sys
from datetime import date, datetime

from . import backtest, compare, config, core, engine, ibcheck, live, notify, report, update
from .data import demo, prices, sp500
from .market import Stock
from .screener import screen
from .store import Store


def load_market(store, cfg):
    industry = store.get("industry", {})

    def one(symbol, spans=None):
        bars = store.bars(symbol)
        if not bars:
            raise ValueError("没有 %s 的行情，先运行 update" % symbol)
        return Stock(symbol, bars, store.facts(symbol), store.splits(symbol), spans,
                     industry.get(symbol, ""))

    if cfg["universe"] != "sp500":
        return {s: one(s) for s in cfg["universe"]}, one(cfg["benchmark"])
    members = store.get("sp500")
    if not members:
        raise ValueError("没有指数成分数据，先运行 update")
    stocks = {s: one(s, spans) for s, spans in sp500.spans_by_symbol(members["chains"]).items()
              if store.bars(s)}
    # 持仓和挂单即使查不到成分了也要能管（卖出、止损）；空区间表示不会再买。
    for key in ("paper", "ib"):
        account = store.get(key) or {}
        for s in set(account.get("positions", {})) | {o["symbol"] for o in account.get("orders", [])}:
            if s not in stocks and store.bars(s):
                stocks[s] = one(s, [])
    return stocks, one(cfg["benchmark"])


def pool_notes(store, cfg, stocks, days, full=False):
    """股票池这一项的偏差说明：固定名单有幸存者偏差；历史成分要说明缺了多少。"""
    if cfg["universe"] != "sp500":
        return [report.FIXED_POOL]
    return sp500.notes(sp500.coverage(store.get("sp500"), stocks, days), full)


def _ask(prompt):
    """没有人应答（输入被关掉）就当作没同意。"""
    try:
        return input(prompt).strip()
    except EOFError:
        print()
        return ""


def _day(text):
    try:
        if date.fromisoformat(text).isoformat() == text:
            return text
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("日期要写成 YYYY-MM-DD，不是 %r" % text)


def _rate(text):
    value = float(text)
    if not 0 <= value < 1:
        raise argparse.ArgumentTypeError("税率写成 0 到 1 之间的小数，如 0.2")
    return value


def _bps(text):
    value = float(text)
    if not 0 <= value <= 1000:
        raise argparse.ArgumentTypeError("滑点写成 0 到 1000 之间的 bp 数")
    return value


def cmd_init(args, cfg, store):
    path = config.home() / "config.json"
    if path.exists():
        print("已存在，不覆盖：%s" % path)
    else:
        path.write_text(json.dumps(config.DEFAULT, indent=2, ensure_ascii=False), encoding="utf-8")
        print("已生成配置：%s" % path)


def cmd_update(args, cfg, store):
    fundamentals, force = not args.no_fundamentals, getattr(args, "force", False)
    if cfg["universe"] == "sp500":
        update.index(store, cfg["benchmark"], args.years, fundamentals, force)
    else:
        update.fixed(store, cfg["universe"], cfg["benchmark"], args.years, fundamentals, force)


def cmd_import(args, cfg, store):
    store.save_prices(args.symbol.upper(), *prices.load_csv(args.path))
    update.forget(store, args.symbol.upper())
    print("已导入 %s" % args.symbol.upper())


def cmd_screen(args, cfg, store):
    stocks, bench = load_market(store, cfg)
    asof = args.date or bench.dates[-1]
    rows = screen(stocks, asof, cfg["screen"], bench)
    pool = sum(1 for s in stocks.values() if s.member(asof))
    print("%s 通过筛选 %d / %d" % (asof, len(rows), pool))

    def show(value, scale=1.0):
        return "—" if value is None else "%.1f" % (value * scale)

    for symbol, score, m in rows[:cfg["screen"]["top_n"]]:
        print("  %-6s 评分 %5.1f  PE %6s  营收增长 %6s%%  净利率 %5s%%  12月动量 %6s%%" % (
            symbol, score, show(m["pe"]), show(m["revenue_growth"], 100),
            show(m["net_margin"], 100), show(m["momentum_12m"], 100)))


def cmd_backtest(args, cfg, store, report_name="backtest.html"):
    stocks, bench = load_market(store, cfg)
    result = backtest.run(stocks, bench, cfg, args.start, args.end)
    for line in report.stats_lines(result["stats"], result["benchmark_stats"]):
        print(" ", line)
    days = [d for d, _ in result["account"]["equity"]]
    caveats = report.CAVEATS[1:]
    columns = [("策略", result["stats"]), ("基准", result["benchmark_stats"])]
    print("  分年收益（首尾年份可能不满一年）：")
    for year, ours, theirs in report.yearly_table(columns)[1:]:
        print("    %s  %7s（基准 %s）" % (year, ours, theirs))
    table = report.reason_table(result["stats"])
    if table:
        print("  按卖出原因：")
        for line in report.text_table(table):
            print("  " + line)
    extra = _extras(args, cfg, stocks, bench, result)
    for line in extra:
        print("  " + line)
    out = config.home() / report_name
    out.write_text(report.html_report(
        "回测报告", result["stats"], result["account"]["trades"], result["account"]["equity"],
        result["benchmark"], result["benchmark_stats"],
        extra + pool_notes(store, cfg, stocks, days, full=True) + caveats), encoding="utf-8")
    for note in pool_notes(store, cfg, stocks, days) + caveats:
        print("  注意：" + note)
    print("报告：%s" % out)


def _percent(stats):
    return "年化 %s / 最大回撤 %s / 夏普 %s" % (
        report.fmt(stats.get("cagr"), "pct"), report.fmt(stats.get("max_drawdown"), "pct"),
        report.fmt(stats.get("sharpe"), "num"))


def _extras(args, cfg, stocks, bench, result):
    """--cash-interest / --tax / --cost-bps：另外列出，上面的默认口径不动。"""
    out = []
    interest, tax = getattr(args, "cash_interest", False), getattr(args, "tax", None)
    if interest or tax:
        rates = []
        if interest:
            cache = config.home() / "core_cache"
            cache.mkdir(exist_ok=True)
            rates = core.load(cache, core.BILL, date.today())
            out.append("利率数据到 %s。" % rates[-1][0])
        ours, theirs = backtest.adjusted(result, rates, tax or 0.0)
        label = "+".join((["现金按 3 个月国库券计息"] if interest else []) +
                         (["资本利得税 %.0f%%" % (tax * 100)] if tax else []))
        out.append("%s：策略 %s；基准 %s" % (label, _percent(ours), _percent(theirs)))
    for bps in getattr(args, "cost_bps", None) or []:
        changed = config.merge(cfg, {"costs": {"slippage_bps": bps}})
        rerun = backtest.run({k: v.fresh() for k, v in stocks.items()}, bench.fresh(), changed,
                             args.start, args.end)
        out.append("单边滑点 %g bp：策略 %s" % (bps, _percent(rerun["stats"])))
    return out


def cmd_compare(args, cfg, store):
    overrides = None
    if args.variants:
        with open(args.variants, encoding="utf-8") as fh:
            overrides = json.load(fh)
    rules = compare.variants(cfg, overrides)
    stocks, bench = load_market(store, cfg)
    folds = whole = None
    if args.split:
        folds = compare.walk_forward(stocks, bench, rules, args.split, args.start, args.end,
                                     args.pick)
        notes = report.COMPARE_CAVEATS + report.SPLIT_CAVEATS
        first, last = folds[0]["train"]["start"], folds[-1]["test"]["end"]
    else:
        whole = compare.full(stocks, bench, rules, args.start, args.end)
        notes = report.COMPARE_CAVEATS + [
            "这是全区间对比。从里面挑最好的就是事后诸葛，要用 --split 做样本外检验。"]
        first, last = whole["start"], whole["end"]
    days = [d for d in bench.dates if first <= d <= last]
    full_notes = pool_notes(store, cfg, stocks, days, full=True) + notes
    notes = pool_notes(store, cfg, stocks, days) + notes
    for line in report.compare_text(folds, whole, args.pick):
        print(line)
    for note in notes:
        print("注意：" + note)
    out = config.home() / "compare.html"
    out.write_text(report.compare_report(folds, whole, args.pick, full_notes), encoding="utf-8")
    print("报告：%s" % out)


def _connect_ib(cfg):
    from .broker.ib import IBBroker
    return IBBroker(cfg["ib"])


def cmd_ibcheck(args, cfg, store):
    """IB 模拟账户联调清单。下单逐步确认，真实账户一律拒绝。"""
    results = ibcheck.run(cfg)
    out = config.home() / "ibcheck.txt"
    out.write_text("\n".join(line for _, _, line in results) + "\n", encoding="utf-8")
    print("结果：%s" % out)
    if any(ok is False for _, ok, _ in results):
        raise ValueError("有步骤没通过，测试股票可能还有持仓或挂单，到 IB 里核对")


def build_plan(cfg, store, broker_name):
    """出一份计划（不下单）。返回 (编号, 日期, 动作, 账户, 行情, 提醒)。"""
    stocks, bench = load_market(store, cfg)
    extra = []
    if broker_name == "ib":
        broker = _connect_ib(cfg)
        try:
            live.record_fills(store, broker.fills())
            account, extra = live.ib_account(store, broker, stocks, bench, cfg)
        finally:
            broker.close()
    else:
        account = live.sync_paper(store, stocks, bench, cfg)
    plan_id, asof, actions = live.make_plan(store, account, stocks, bench, cfg, broker_name, extra)
    alerts = live.data_warnings(account, stocks, bench)
    halted = store.get("halt")
    if halted:
        alerts.append("急停中（%s 起：%s），不出买单。" % (halted["since"], halted["reason"]))
    if account["halt_until"] > asof:
        alerts.append("回撤熔断中，%s 前不开新仓" % account["halt_until"])
    return plan_id, asof, actions, account, stocks, alerts


def show_plan(plan_id, asof, actions, broker_name, alerts):
    print("计划 #%d（%s 收盘，%s）" % (plan_id, asof, broker_name))
    for line in alerts:
        print("  ⚠ " + line)
    for a in actions:
        print("  " + live.describe(a))
    if actions:
        print("确认执行：python3 -m qos approve %d" % plan_id)
    else:
        print("  今天什么都不做。")


def cmd_plan(args, cfg, store):
    plan_id, asof, actions, _, _, alerts = build_plan(cfg, store, args.broker)
    show_plan(plan_id, asof, actions, args.broker, alerts)


def cmd_weekly(args, cfg, store):
    """更新 → 出计划 → 写周报 → 提醒。永远不下单。"""
    try:
        if not args.no_update:
            cmd_update(argparse.Namespace(years=args.years, no_fundamentals=args.no_fundamentals),
                       cfg, store)
        plan_id, asof, actions, account, stocks, alerts = build_plan(cfg, store, args.broker)
        if cfg["core"]["weekly"] and not args.no_update:
            problem = refresh_core(cfg, store)
            alerts += [problem] if problem else []
    except Exception as exc:  # 不管什么错，定时任务没出计划都要让人知道
        _notify(cfg, notify.message([], problem=str(exc), detail=cfg["notify"]["detail"]))
        raise
    show_plan(plan_id, asof, actions, args.broker, alerts)
    positions = [dict(p, symbol=s, price=stocks[s].close(asof))
                 for s, p in sorted(account["positions"].items())]
    out = config.home() / "weekly.html"
    out.write_text(report.weekly_html({
        "asof": asof, "alerts": alerts, "positions": positions,
        "actions": [live.describe(a) for a in actions],
        "core": core_lines(cfg, store),
        "stats": backtest.stats(account["equity"], account["trades"])}), encoding="utf-8")
    print("周报：%s" % out)
    _notify(cfg, notify.message(actions, bool(store.get("halt")), detail=cfg["notify"]["detail"]))


def core_lines(cfg, store):
    """上次算好的核心仓建议；关掉了或还没算过就是空的。"""
    snap = store.get("core")
    if not cfg["core"]["weekly"] or not snap:
        return []
    return ["数据截至 %s" % snap["asof"]] + core.lines(snap, cfg["core"]["value"])


def _notify(cfg, text):
    for error in notify.send(cfg["notify"], text):
        print("  提醒没发出去（%s）" % error, file=sys.stderr)


def cmd_halt(args, cfg, store):
    """急停：停止开仓、撤掉没成交的买单。卖单和止损单一律保留。"""
    cancelled_paper = live.halt(store, cfg, args.reason, datetime.now().date().isoformat())
    print("已急停：之后的计划不出买单。撤掉模拟盘挂单 %d 笔。" % cancelled_paper)
    if args.broker != "ib":
        print("注意：券商端的挂单没有动。要撤 IB 的买单：python3 -m qos halt 原因 --broker ib")
        return
    broker = _connect_ib(cfg)
    try:
        cancelled, stuck = broker.cancel_buys()
        _, _, positions, stops = broker.snapshot()
    finally:
        broker.close()
    print("IB 撤买单：%s" % (" ".join(cancelled) or "没有"))
    if stuck:
        print("⚠ 这些买单没撤掉（别的 client_id 或手动下的），到 IB 里手动撤：%s" % " ".join(stuck))
    bare = sorted(s for s, (qty, _) in positions.items() if stops.get(s, (0, 0))[1] < qty)
    if bare:
        print("⚠ 这些持仓的止损单不够数，马上 plan --broker ib 补挂：%s" % " ".join(bare))


def cmd_resume(args, cfg, store):
    halted = store.get("halt")
    if not halted:
        print("没有在急停中。")
        return
    print("急停于 %s：%s" % (halted["since"], halted["reason"]))
    if _ask("输入 yes 恢复开仓：") != "yes":
        print("保持急停。")
        return
    store.put("halt", None)
    print("已恢复。重新 plan 后生效。")


def cmd_approve(args, cfg, store):
    plan = store.plan(args.plan_id)
    live.check_approvable(plan, halted=store.get("halt"))
    if not plan["actions"]:
        print("这个计划没有动作。")
        return
    for a in plan["actions"]:
        print("  " + live.describe(a))
    broker_name = plan["actions"][0]["broker"]
    if _ask("输入 yes 确认下单（%s）：" % broker_name) != "yes":
        print("未执行。")
        return
    if broker_name == "paper":
        live.approve_paper(store, cfg, plan)
        print("模拟订单已挂，下一交易日开盘成交（update 后再 plan 即可看到）。")
        return
    broker = _connect_ib(cfg)
    try:
        store.set_plan_status(plan["id"], "submitting")  # 中途出错也不能整单重发
        failed = _submit_all(broker, plan["actions"])
        if failed:
            raise ValueError("没全部提交成功：%s。到 IB 里核对，然后重新 plan。" % "、".join(failed))
        store.set_plan_status(plan["id"], "approved")
    finally:
        broker.close()


def _submit_all(broker, actions):
    """逐个提交；一个出错不耽误其余的卖单和止损，但卖单或止损出过错就不再开新仓。"""
    failed, unprotected = [], False
    for a in actions:
        name = "%s %s" % (a["side"], a["symbol"])
        if a["side"] == "BUY" and unprotected:
            print("  %s 没提交：前面有卖单或止损出错" % name)
            failed.append(name)
            continue
        try:
            print("  " + broker.submit(a))
        except Exception as exc:  # ib_async 的异常类型不固定
            print("  %s ✗ %s" % (name, exc))
            failed.append(name)
            unprotected = unprotected or a["side"] != "BUY"
    return failed


def cmd_web(args, cfg, store):
    """本机网页：看持仓和计划，确认模拟盘计划、跳过、急停。"""
    from . import web
    web.serve(cfg, config.home() / "qos.db", args.port)


def cmd_skip(args, cfg, store):
    live.skip(store, args.plan_id, args.reason)
    print("已记录：跳过计划 #%d" % args.plan_id)


def cmd_review(args, cfg, store):
    extra = []
    if args.broker == "ib":
        fills = store.get("ib_fills", {}).values()
        trades, unmatched = live.fill_trades(fills, cfg["risk"]["stop_pct"])
        account = store.get("ib") or engine.new_account(0)
        account["trades"] = trades
        extra = ["成交来自每次连接时攒下的 IB 记录；超过券商保留期又没连过的会缺。R 按默认止损距离折算。"]
        if unmatched:
            extra.append("找不到买入记录的卖出：%s" % "、".join(
                "%s %g 股" % kv for kv in sorted(unmatched.items())))
    else:
        account = live.paper_account(store, cfg)
    stats = backtest.stats(account["equity"], account["trades"])
    plans = [p for p in store.plans() if p["actions"]]
    skipped = [p for p in plans if p["status"] == "skipped"]
    ignored = [p for p in plans if p["status"] == "expired"]
    notes = ["出过 %d 份有动作的计划：主动跳过 %d，过期没处理 %d。" % (len(plans), len(skipped), len(ignored))]
    reasons = store.get("skips", {})
    notes += ["跳过 #%d（%s）：%s" % (p["id"], p["asof"], reasons.get(str(p["id"]), "")) for p in skipped]
    notes += extra
    for line in report.stats_lines(stats) + notes:
        print(" ", line)
    for line in report.text_table(report.reason_table(stats)):
        print(line)
    for i, t in enumerate(account["trades"]):
        print("  [%d] %s %s→%s %+.0f (%.2fR, %s) %s" % (
            i, t["symbol"], t["entry_date"], t["exit_date"], t["pnl"], t["r"], t["reason"], t["note"]))
    out = config.home() / ("review.html" if args.broker == "paper" else "review_ib.html")
    title = "模拟盘复盘" if args.broker == "paper" else "IB 复盘"
    out.write_text(report.html_report(title, stats, account["trades"], account["equity"],
                                      notes=notes), encoding="utf-8")
    print("报告：%s" % out)


def cmd_note(args, cfg, store):
    account = live.paper_account(store, cfg)
    if not 0 <= args.trade < len(account["trades"]):
        raise ValueError("没有第 %d 笔成交" % args.trade)
    account["trades"][args.trade]["note"] = args.text
    store.put("paper", account)


def cmd_core(args, cfg, store):
    """核心仓本月目标比例。只显示，不下单，也不进个股账户。"""
    if args.history:
        last, periods = core.history(config.home() / "core_cache", date.today())
        print("长历史（数据到 %s；单边 5bp，未计税；夏普按超过现金的部分算）：" % last)
        for label, rows in periods:
            print("  " + label)
            table = [["规则", "年化", "最大回撤", "夏普", "最长套牢(年)"]] + [
                [name, "%.1f%%" % (c * 100), "%.1f%%" % (d * 100), "%.2f" % sh, "%.1f" % u]
                for name, (c, d, sh, u) in rows]
            for line in report.text_table(table):
                print("  " + line)
        print("核心仓的组合是看过结果后挑的，没有样本外证明。")
        return
    snap = core.snapshot(core.fetch(), date.today(), args.date)
    if not args.date:
        store.put("core", snap)
    value = args.value if args.value is not None else cfg["core"]["value"]
    for line in core.lines(snap, value):
        print(line)


def refresh_core(cfg, store):
    """周报顺带更新核心仓建议。失败只提醒，不影响个股计划。返回提醒文字或 None。"""
    try:
        store.put("core", core.snapshot(core.fetch(), date.today()))
    except Exception as exc:  # 网络、限流、数据问题都一样处理
        return "核心仓建议没更新（%s）。" % exc


def cmd_demo(args, cfg, _store):
    # 演示固定用默认规则和内存数据库，不碰个人配置和数据。
    cfg = config.merge(config.DEFAULT, {"universe": demo.SYMBOLS})
    store = Store(":memory:")
    demo.load(store)
    print("以下是合成数据，只用来体验流程，收益数字没有任何意义。")
    cmd_screen(argparse.Namespace(date=None), cfg, store)
    cmd_backtest(argparse.Namespace(start=None, end=None), cfg, store, "demo.html")


def build_parser():
    parser = argparse.ArgumentParser(prog="qos", description="个人量化操作系统")
    parser.add_argument("--config", help="配置文件，默认 ~/.quant-os/config.json")
    sub = parser.add_subparsers(dest="command", required=True)

    def add(name, fn, help_):
        p = sub.add_parser(name, help=help_)
        p.set_defaults(fn=fn)
        return p

    add("init", cmd_init, "生成个人配置")
    p = add("core", cmd_core, "核心仓（指数防守配置）本月目标比例，只看不下单")
    p.add_argument("--date", type=_day)
    p.add_argument("--value", type=float, help="核心仓金额，换算成各标的金额")
    p.add_argument("--history", action="store_true", help="长历史回测（首次要下载约 30 年数据）")
    add("demo", cmd_demo, "离线演示：筛选 + 回测")
    p = add("update", cmd_update, "拉取行情和财报")
    p.add_argument("--years", type=int, default=10)
    p.add_argument("--no-fundamentals", action="store_true")
    p.add_argument("--force", action="store_true", help="已是最新的也重拉")
    p = add("import", cmd_import, "从 CSV 导入行情")
    p.add_argument("symbol")
    p.add_argument("path")
    add("screen", cmd_screen, "筛选并排名").add_argument("--date", type=_day)
    p = add("backtest", cmd_backtest, "回测")
    p.add_argument("--start", type=_day)
    p.add_argument("--end", type=_day)
    p.add_argument("--cash-interest", action="store_true", help="另算一份：空仓现金按国库券计息")
    p.add_argument("--tax", type=_rate, help="另算一份：按这个税率（如 0.2）扣资本利得税")
    p.add_argument("--cost-bps", type=_bps, action="append", help="另用这个滑点重跑；可重复给")
    p = add("compare", cmd_compare, "多套规则对比；--split 做样本外检验")
    p.add_argument("--start", type=_day)
    p.add_argument("--end", type=_day)
    p.add_argument("--split", action="append", default=[], type=_day,
                   help="分段日期 YYYY-MM-DD，之前挑规则、之后检验；可重复给多个")
    p.add_argument("--pick", choices=sorted(compare.PICKS), default="sharpe", help="训练段按什么挑")
    p.add_argument("--variants", help="自定义规则 JSON：{名字: {strategy/regime/screen}}")
    add("plan", cmd_plan, "生成买卖计划").add_argument("--broker", choices=["paper", "ib"], default="paper")
    add("approve", cmd_approve, "确认并执行计划").add_argument("plan_id", type=int)
    p = add("skip", cmd_skip, "不执行计划并写下原因")
    p.add_argument("plan_id", type=int)
    p.add_argument("reason")
    add("review", cmd_review, "复盘").add_argument("--broker", choices=["paper", "ib"], default="paper")
    p = add("weekly", cmd_weekly, "每周例行：更新、出计划、写周报、提醒（不下单）")
    p.add_argument("--broker", choices=["paper", "ib"], default="paper")
    p.add_argument("--no-update", action="store_true")
    p.add_argument("--years", type=int, default=10)
    p.add_argument("--no-fundamentals", action="store_true")
    p = add("halt", cmd_halt, "急停：停止开仓并撤买单，保留止损")
    p.add_argument("reason")
    p.add_argument("--broker", choices=["paper", "ib"], default="paper")
    add("resume", cmd_resume, "解除急停")
    add("web", cmd_web, "本机网页界面（只监听 127.0.0.1）").add_argument("--port", type=int, default=8765)
    add("ibcheck", cmd_ibcheck, "IB 模拟账户联调清单（只认 DU 账户，逐步确认）")
    p = add("note", cmd_note, "给一笔成交写笔记")
    p.add_argument("trade", type=int)
    p.add_argument("text")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    store = None
    try:
        cfg = config.load(args.config)
        store = Store(config.home() / "qos.db")
        args.fn(args, cfg, store)
    except (ValueError, RuntimeError, OSError) as exc:
        print("错误：%s" % exc, file=sys.stderr)
        return 1
    finally:
        if store:
            store.close()
    return 0
