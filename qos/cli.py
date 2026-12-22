"""命令行入口：python3 -m qos <命令>。"""
import argparse
import json
import sys

from . import backtest, compare, config, live, report
from .data import demo, prices, sec
from .market import Stock
from .screener import screen
from .store import Store


def load_market(store, cfg):
    def one(symbol):
        bars = store.bars(symbol)
        if not bars:
            raise ValueError("没有 %s 的行情，先运行 update" % symbol)
        return Stock(symbol, bars, store.facts(symbol), store.splits(symbol))
    return {s: one(s) for s in cfg["universe"]}, one(cfg["benchmark"])


def cmd_init(args, cfg, store):
    path = config.home() / "config.json"
    if path.exists():
        print("已存在，不覆盖：%s" % path)
    else:
        path.write_text(json.dumps(config.DEFAULT, indent=2, ensure_ascii=False), encoding="utf-8")
        print("已生成配置：%s" % path)


def cmd_update(args, cfg, store):
    failed = []
    cik = None if args.no_fundamentals else sec.ticker_map()
    for symbol in [cfg["benchmark"]] + cfg["universe"]:
        try:
            store.save_prices(symbol, *prices.fetch_yahoo(symbol, args.years))
            if cik is not None and symbol != cfg["benchmark"]:
                if symbol in cik:
                    store.save_facts(symbol, sec.fetch_facts(cik[symbol]))
                else:
                    print("  %s 在 SEC 没有记录" % symbol)
            print("  %s ✓" % symbol)
        except Exception as exc:  # 单只失败不影响其他，最后汇总
            failed.append(symbol)
            print("  %s ✗ %s" % (symbol, exc))
    if failed:
        raise ValueError("更新失败：%s（旧数据保留，出计划前请重试）" % " ".join(failed))


def cmd_import(args, cfg, store):
    store.save_prices(args.symbol.upper(), *prices.load_csv(args.path))
    print("已导入 %s" % args.symbol.upper())


def cmd_screen(args, cfg, store):
    stocks, bench = load_market(store, cfg)
    asof = args.date or bench.dates[-1]
    rows = screen(stocks, asof, cfg["screen"])
    print("%s 通过筛选 %d / %d" % (asof, len(rows), len(stocks)))

    def show(value, scale=1.0):
        return "—" if value is None else "%.1f" % (value * scale)

    for symbol, score, m in rows[:cfg["screen"]["top_n"]]:
        print("  %-6s 评分 %5.1f  PE %6s  营收增长 %6s%%  净利率 %5s%%  12月动量 %6s%%" % (
            symbol, score, show(m["pe"]), show(m["revenue_growth"], 100),
            show(m["net_margin"], 100), show(m["momentum_12m"], 100)))


def cmd_backtest(args, cfg, store):
    stocks, bench = load_market(store, cfg)
    result = backtest.run(stocks, bench, cfg, args.start, args.end)
    for line in report.stats_lines(result["stats"], result["benchmark_stats"]):
        print(" ", line)
    columns = [("策略", result["stats"]), ("基准", result["benchmark_stats"])]
    print("  分年收益（首尾年份可能不满一年）：")
    for year, ours, theirs in report.yearly_table(columns)[1:]:
        print("    %s  %7s（基准 %s）" % (year, ours, theirs))
    out = config.home() / "backtest.html"
    out.write_text(report.html_report(
        "回测报告", result["stats"], result["account"]["trades"], result["account"]["equity"],
        result["benchmark"], result["benchmark_stats"], report.CAVEATS), encoding="utf-8")
    for note in report.CAVEATS:
        print("  注意：" + note)
    print("报告：%s" % out)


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
    else:
        whole = compare.full(stocks, bench, rules, args.start, args.end)
        notes = report.COMPARE_CAVEATS + [
            "这是全区间对比。从里面挑最好的就是事后诸葛，要用 --split 做样本外检验。"]
    for line in report.compare_text(folds, whole, args.pick):
        print(line)
    for note in notes:
        print("注意：" + note)
    out = config.home() / "compare.html"
    out.write_text(report.compare_report(folds, whole, args.pick, notes), encoding="utf-8")
    print("报告：%s" % out)


def _connect_ib(cfg):
    from .broker.ib import IBBroker
    return IBBroker(cfg["ib"])


def cmd_plan(args, cfg, store):
    stocks, bench = load_market(store, cfg)
    extra = []
    if args.broker == "ib":
        broker = _connect_ib(cfg)
        try:
            account, extra = live.ib_account(store, broker, stocks, bench, cfg)
        finally:
            broker.close()
    else:
        account = live.sync_paper(store, stocks, bench, cfg)
    plan_id, asof, actions = live.make_plan(store, account, stocks, bench, cfg, args.broker, extra)
    print("计划 #%d（%s 收盘，%s）" % (plan_id, asof, args.broker))
    if account["halt_until"] > asof:
        print("  回撤熔断中，%s 前不开新仓" % account["halt_until"])
    for a in actions:
        print("  " + live.describe(a))
    if actions:
        print("确认执行：python3 -m qos approve %d" % plan_id)
    else:
        print("  今天什么都不做。")


def cmd_approve(args, cfg, store):
    plan = store.plan(args.plan_id)
    live.check_approvable(plan)
    if not plan["actions"]:
        print("这个计划没有动作。")
        return
    for a in plan["actions"]:
        print("  " + live.describe(a))
    broker_name = plan["actions"][0]["broker"]
    if input("输入 yes 确认下单（%s）：" % broker_name).strip() != "yes":
        print("未执行。")
        return
    if broker_name == "paper":
        live.approve_paper(store, cfg, plan)
        print("模拟订单已挂，下一交易日开盘成交（update 后再 plan 即可看到）。")
        return
    broker = _connect_ib(cfg)
    try:
        store.set_plan_status(plan["id"], "submitting")  # 中途出错也不能整单重发
        for a in plan["actions"]:
            print("  " + broker.submit(a))
        store.set_plan_status(plan["id"], "approved")
    finally:
        broker.close()


def cmd_skip(args, cfg, store):
    plan = store.plan(args.plan_id)
    if not plan or plan["status"] != "pending":
        raise ValueError("只能跳过待确认的计划")
    store.set_plan_status(plan["id"], "skipped")
    notes = store.get("skips", {})
    notes[str(plan["id"])] = args.reason
    store.put("skips", notes)
    print("已记录：跳过计划 #%d" % plan["id"])


def cmd_review(args, cfg, store):
    account = live.paper_account(store, cfg)
    stats = backtest.stats(account["equity"], account["trades"])
    plans = [p for p in store.plans() if p["actions"]]
    skipped = [p for p in plans if p["status"] == "skipped"]
    ignored = [p for p in plans if p["status"] == "expired"]
    notes = ["出过 %d 份有动作的计划：主动跳过 %d，过期没处理 %d。" % (len(plans), len(skipped), len(ignored))]
    reasons = store.get("skips", {})
    notes += ["跳过 #%d（%s）：%s" % (p["id"], p["asof"], reasons.get(str(p["id"]), "")) for p in skipped]
    for line in report.stats_lines(stats) + notes:
        print(" ", line)
    for i, t in enumerate(account["trades"]):
        print("  [%d] %s %s→%s %+.0f (%.2fR, %s) %s" % (
            i, t["symbol"], t["entry_date"], t["exit_date"], t["pnl"], t["r"], t["reason"], t["note"]))
    out = config.home() / "review.html"
    out.write_text(report.html_report("模拟盘复盘", stats, account["trades"], account["equity"],
                                      notes=notes), encoding="utf-8")
    print("报告：%s" % out)


def cmd_note(args, cfg, store):
    account = live.paper_account(store, cfg)
    if not 0 <= args.trade < len(account["trades"]):
        raise ValueError("没有第 %d 笔成交" % args.trade)
    account["trades"][args.trade]["note"] = args.text
    store.put("paper", account)


def cmd_demo(args, cfg, _store):
    # 演示固定用默认规则和内存数据库，不碰个人配置和数据。
    cfg = config.merge(config.DEFAULT, {"universe": demo.SYMBOLS})
    store = Store(":memory:")
    demo.load(store)
    print("以下是合成数据，只用来体验流程，收益数字没有任何意义。")
    cmd_screen(argparse.Namespace(date=None), cfg, store)
    cmd_backtest(argparse.Namespace(start=None, end=None), cfg, store)


def build_parser():
    parser = argparse.ArgumentParser(prog="qos", description="个人量化操作系统")
    parser.add_argument("--config", help="配置文件，默认 ~/.quant-os/config.json")
    sub = parser.add_subparsers(dest="command", required=True)

    def add(name, fn, help_):
        p = sub.add_parser(name, help=help_)
        p.set_defaults(fn=fn)
        return p

    add("init", cmd_init, "生成个人配置")
    add("demo", cmd_demo, "离线演示：筛选 + 回测")
    p = add("update", cmd_update, "拉取行情和财报")
    p.add_argument("--years", type=int, default=10)
    p.add_argument("--no-fundamentals", action="store_true")
    p = add("import", cmd_import, "从 CSV 导入行情")
    p.add_argument("symbol")
    p.add_argument("path")
    add("screen", cmd_screen, "筛选并排名").add_argument("--date")
    p = add("backtest", cmd_backtest, "回测")
    p.add_argument("--start")
    p.add_argument("--end")
    p = add("compare", cmd_compare, "多套规则对比；--split 做样本外检验")
    p.add_argument("--start")
    p.add_argument("--end")
    p.add_argument("--split", action="append", default=[],
                   help="分段日期 YYYY-MM-DD，之前挑规则、之后检验；可重复给多个")
    p.add_argument("--pick", choices=sorted(compare.PICKS), default="sharpe", help="训练段按什么挑")
    p.add_argument("--variants", help="自定义规则 JSON：{名字: {strategy/regime/screen}}")
    add("plan", cmd_plan, "生成买卖计划").add_argument("--broker", choices=["paper", "ib"], default="paper")
    add("approve", cmd_approve, "确认并执行计划").add_argument("plan_id", type=int)
    p = add("skip", cmd_skip, "不执行计划并写下原因")
    p.add_argument("plan_id", type=int)
    p.add_argument("reason")
    add("review", cmd_review, "复盘模拟盘")
    p = add("note", cmd_note, "给一笔成交写笔记")
    p.add_argument("trade", type=int)
    p.add_argument("text")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        cfg = config.load(args.config)
        args.fn(args, cfg, Store(config.home() / "qos.db"))
    except (ValueError, RuntimeError, OSError) as exc:
        print("错误：%s" % exc, file=sys.stderr)
        return 1
    return 0
