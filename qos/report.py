"""回测与复盘报告：一个自包含的 HTML。"""
import html
import unicodedata

from .compare import PICKS, stitched

LABELS = [("total_return", "总收益", "pct"), ("cagr", "年化", "pct"), ("max_drawdown", "最大回撤", "pct"),
          ("sharpe", "夏普", "num"), ("exposure", "持仓占用率", "pct"), ("trades", "交易笔数", "int"), ("win_rate", "胜率", "pct"),
          ("profit_factor", "盈亏比(总盈/总亏)", "num"), ("expectancy_r", "每笔期望(R)", "num"),
          ("worst_r", "最差一笔(R)", "num")]

FIXED_POOL = "股票池是今天挑的名单，含幸存者偏差，回测收益偏高。和 SPY 比时尤其要打折扣。"

CAVEATS = [
    FIXED_POOL,
    "按日线模拟成交和止损，真实滑点、跳空和税费可能更差。",
    "在同一段历史上反复调参会过拟合。调参后要用没看过的时间段验证。",
]

COMPARE_CAVEATS = [
    CAVEATS[1],
    "现金按 0 利息算；持仓占用率低的规则，收益和回撤都会偏小。",
]

SPLIT_CAVEATS = [
    "只有“训练段挑中的那套”的检验段成绩算样本外；看了检验段再换规则或分段日期，就不算了。",
    "每个检验段都从空仓、初始资金重新开始。",
]

COLUMNS = [("cagr", "年化", "pct"), ("total_return", "总收益", "pct"), ("max_drawdown", "最大回撤", "pct"),
           ("sharpe", "夏普", "num"), ("exposure", "占用率", "pct"), ("trades", "笔数", "int")]

SPY_NAME = "只持有SPY"


def fmt(value, kind):
    if value is None:
        return "—"
    if kind == "pct":
        return "%.1f%%" % (value * 100)
    return ("%d" if kind == "int" else "%.2f") % value


def stats_lines(stats, bench=None):
    out = []
    for key, label, kind in LABELS:
        if key in stats:
            line = "%s：%s" % (label, fmt(stats[key], kind))
            if bench and key in bench:
                line += "（基准 %s）" % fmt(bench[key], kind)
            out.append(line)
    return out


REASONS = {"stop": "止损", "signal": "卖出信号", "regime": "大盘转弱", "delisted": "退市", "ib": "IB 成交"}


def reason_table(stats):
    rows = [["卖出原因", "笔数", "胜率", "总盈亏", "平均R", "平均持有天数"]]
    for reason, n, win, pnl, r, days in stats.get("by_reason", []):
        rows.append([REASONS.get(reason, reason), "%d" % n, fmt(win, "pct"), "%+.0f" % pnl,
                     "%.2f" % r, "%.0f" % days])
    return rows if len(rows) > 1 else []


def text_table(table):
    if not table:
        return []
    widths = [max(_width(row[c]) for row in table) for c in range(len(table[0]))]
    return ["  " + "  ".join(_pad(v, w) for v, w in zip(row, widths)).rstrip() for row in table]


def html_table(rows):
    if not rows:
        return ""
    return "<table>%s</table>" % "".join(
        "<tr>%s</tr>" % "".join("<%s>%s</%s>" % (tag, html.escape(str(v)), tag) for v in row)
        for tag, row in zip(["th"] + ["td"] * len(rows), rows))


def yearly_table(columns):
    """columns: [(名字, stats)] → 一行一年的二维表，第一行是表头。"""
    maps = [dict(s.get("yearly", [])) for _, s in columns]
    years = sorted({y for m in maps for y in m})
    return [["年份"] + [n for n, _ in columns]] + [
        [y] + [fmt(m.get(y), "pct") for m in maps] for y in years]


def _metric_table(segment, chosen=None):
    rows = [["规则"] + [label for _, label, _ in COLUMNS]]
    for name, stats in segment["rows"] + [(SPY_NAME, segment["benchmark"])]:
        # 一笔没成交的规则没有 trades 字段，显示 0 而不是缺失。
        rows.append([name + (" ★" if name == chosen else "")] + [
            fmt(stats.get(key, 0 if kind == "int" and name != SPY_NAME else None), kind)
            for key, _, kind in COLUMNS])
    return rows


def _sections(folds=None, whole=None, pick="sharpe"):
    """对比结果 → [(标题, 表格)]，终端和 HTML 共用。"""
    out = []
    if whole:
        span = "%s ~ %s" % (whole["start"], whole["end"])
        out.append(("全区间 " + span, _metric_table(whole)))
        out.append(("分年收益", yearly_table(whole["rows"] + [(SPY_NAME, whole["benchmark"])])))
    for i, fold in enumerate(folds or [], 1):
        train, test, chosen = fold["train"], fold["test"], fold["chosen"]
        out.append(("第%d段 训练 %s ~ %s（按%s挑中★ %s）" % (
            i, train["start"], train["end"], PICKS[pick], chosen), _metric_table(train, chosen)))
        out.append(("第%d段 检验 %s ~ %s（没参与挑选）" % (i, test["start"], test["end"]),
                    _metric_table(test, chosen)))
        picked = [(chosen, dict(test["rows"])[chosen]), (SPY_NAME, test["benchmark"])]
        out.append(("第%d段 检验段分年收益" % i, yearly_table(picked)))
    return out


def _summary(folds):
    if not folds or len(folds) < 2:
        return []
    ours, bench = stitched(folds)
    return ["各检验段连起来：挑中的规则总收益 %s，%s %s。" % (
        fmt(ours, "pct"), SPY_NAME, fmt(bench, "pct"))]


def _width(text):
    """终端里的显示宽度：中文占两格。"""
    return len(text) + sum(unicodedata.east_asian_width(c) in "WF" for c in text)


def _pad(text, width):
    return text + " " * (width - _width(text))


def compare_text(folds=None, whole=None, pick="sharpe"):
    lines = []
    for title, table in _sections(folds, whole, pick):
        lines += ["", title]
        if table[0][0] == "年份":  # 规则多时列太宽：表头换成编号
            names = table[0][1:]
            lines.append("  " + "　".join("[%d]%s" % (i, n) for i, n in enumerate(names, 1)))
            table = [["年份"] + ["[%d]" % i for i in range(1, len(names) + 1)]] + table[1:]
        lines += text_table(table)
    return lines + [""] + _summary(folds)


def compare_report(folds=None, whole=None, pick="sharpe", notes=()):
    body = "".join("<h2>%s</h2>%s" % (html.escape(t), html_table(r))
                   for t, r in _sections(folds, whole, pick))
    items = "".join("<li>%s</li>" % html.escape(x) for x in _summary(folds) + list(notes))
    return """<!doctype html><meta charset="utf-8"><title>规则对比</title>
<style>body{font:14px system-ui;max-width:1100px;margin:24px auto;padding:0 12px}
table{border-collapse:collapse}td,th{padding:3px 8px;border-bottom:1px solid #eee;text-align:right}</style>
<h1>规则对比</h1>%s<h2>注意</h2><ul>%s</ul>""" % (body, items)


def _curve(curves):
    values = [v for c in curves for _, v in c]
    if not values:
        return "<p>还没有净值记录。</p>"
    lo, hi = min(values), max(values)
    span = (hi - lo) or 1.0
    lines = []
    for curve, color in zip(curves, ("#2563eb", "#9ca3af")):
        n = max(len(curve) - 1, 1)
        pts = " ".join("%.1f,%.1f" % (i * 800.0 / n, 300 - (v - lo) / span * 290)
                       for i, (_, v) in enumerate(curve))
        lines.append('<polyline fill="none" stroke="%s" stroke-width="1.5" points="%s"/>' % (color, pts))
    return ('<svg viewBox="0 0 800 310" width="100%%">%s</svg><p>蓝：策略　灰：基准　'
            '区间 %s ~ %s</p>') % ("".join(lines), curves[0][0][0], curves[0][-1][0])


def _yearly_html(stats, bench_stats=None):
    if not stats.get("yearly"):
        return ""
    columns = [("策略", stats)] + ([("基准", bench_stats)] if bench_stats else [])
    return "<h2>分年收益</h2><table>%s</table>" % "".join(
        "<tr>%s</tr>" % "".join("<td>%s</td>" % v for v in row) for row in yearly_table(columns))


def html_report(title, stats, trades, curve, bench=None, bench_stats=None, notes=()):
    rows = "".join(
        "<tr><td>%s</td><td>%s</td><td>%s</td><td>%.2f</td><td>%.2f</td><td>%.0f</td>"
        "<td>%.2f</td><td>%s</td><td>%s</td></tr>"
        % (html.escape(t["symbol"]), t["entry_date"], t["exit_date"], t["entry"], t["exit"],
           t["pnl"], t["r"], REASONS.get(t["reason"], t["reason"]), html.escape(t.get("note", ""))) for t in trades)

    def items(xs):
        return "".join("<li>%s</li>" % html.escape(x) for x in xs)

    return """<!doctype html><meta charset="utf-8"><title>%s</title>
<style>body{font:14px system-ui;max-width:860px;margin:24px auto;padding:0 12px}
td,th{padding:3px 8px;border-bottom:1px solid #eee;text-align:right}</style>
<h1>%s</h1><ul>%s</ul>%s%s%s<h2>成交</h2>
<table><tr><th>代码</th><th>买入日</th><th>卖出日</th><th>买价</th><th>卖价</th><th>盈亏</th>
<th>R</th><th>原因</th><th>笔记</th></tr>%s</table><h2>注意</h2><ul>%s</ul>""" % (
        title, title, items(stats_lines(stats, bench_stats)),
        _curve([curve] + ([bench] if bench else [])), _yearly_html(stats, bench_stats),
        "<h2>按卖出原因</h2>" + html_table(reason_table(stats)) if reason_table(stats) else "",
        rows, items(notes))


def weekly_html(view):
    """每周一页的只读周报。view 见 cli._weekly_view。"""
    def section(title, body, empty="没有。"):
        return "<h2>%s</h2>%s" % (title, body or "<p>%s</p>" % empty)

    alerts = "".join('<p class="alert">%s</p>' % html.escape(x) for x in view["alerts"])
    holdings = [["代码", "股数", "成本", "现价", "浮盈亏", "止损", "离止损"]] + [
        [p["symbol"], "%g" % round(p["qty"], 2), "%.2f" % p["entry"], "%.2f" % p["price"],
         fmt(p["price"] / p["entry"] - 1, "pct"), "%.2f" % p["stop"],
         fmt(1 - p["stop"] / p["price"], "pct")] for p in view["positions"]]
    actions = "".join("<li>%s</li>" % html.escape(a) for a in view["actions"])
    stats = "".join("<li>%s</li>" % html.escape(x) for x in stats_lines(view["stats"]))
    core = "".join("<div>%s</div>" % html.escape(x) for x in view.get("core") or [])
    return """<!doctype html><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>周报 %s</title>
<style>body{font:15px system-ui;max-width:720px;margin:16px auto;padding:0 8px}
table{border-collapse:collapse;display:block;overflow-x:auto;font-size:12px}td,th{padding:4px 3px;
border-bottom:1px solid #8884;text-align:right;white-space:nowrap}
.alert{border:2px solid #d97706;padding:8px}@media(prefers-color-scheme:dark){
body{background:#111;color:#eee}}</style>
<h1>周报 · %s 收盘</h1>%s%s%s%s%s%s
<p>这一页只读。下单在命令行里确认。</p>""" % (
        view["asof"], view["asof"], alerts,
        section("本周计划", "<ul>%s</ul>" % actions if actions else "", "今天什么都不做。"),
        section("持仓", html_table(holdings) if view["positions"] else "", "空仓。"),
        section("成绩", "<ul>%s</ul>" % stats if stats else "", "还没有记录。"),
        section("按卖出原因", html_table(reason_table(view["stats"]))),
        section("核心仓（只看不下单）", core) if core else "")
