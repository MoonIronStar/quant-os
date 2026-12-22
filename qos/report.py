"""回测与复盘报告：一个自包含的 HTML。"""
import html

LABELS = [("total_return", "总收益", "pct"), ("cagr", "年化", "pct"), ("max_drawdown", "最大回撤", "pct"),
          ("sharpe", "夏普", "num"), ("trades", "交易笔数", "int"), ("win_rate", "胜率", "pct"),
          ("profit_factor", "盈亏比(总盈/总亏)", "num"), ("expectancy_r", "每笔期望(R)", "num"),
          ("worst_r", "最差一笔(R)", "num")]

CAVEATS = [
    "股票池是今天挑的名单，含幸存者偏差，回测收益偏高。",
    "按日线模拟成交和止损，真实滑点、跳空和税费可能更差。",
    "在同一段历史上反复调参会过拟合。调参后要用没看过的时间段验证。",
]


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


def html_report(title, stats, trades, curve, bench=None, bench_stats=None, notes=()):
    rows = "".join(
        "<tr><td>%s</td><td>%s</td><td>%s</td><td>%.2f</td><td>%.2f</td><td>%.0f</td>"
        "<td>%.2f</td><td>%s</td><td>%s</td></tr>"
        % (html.escape(t["symbol"]), t["entry_date"], t["exit_date"], t["entry"], t["exit"],
           t["pnl"], t["r"], t["reason"], html.escape(t.get("note", ""))) for t in trades)

    def items(xs):
        return "".join("<li>%s</li>" % html.escape(x) for x in xs)

    return """<!doctype html><meta charset="utf-8"><title>%s</title>
<style>body{font:14px system-ui;max-width:860px;margin:24px auto;padding:0 12px}
td,th{padding:3px 8px;border-bottom:1px solid #eee;text-align:right}</style>
<h1>%s</h1><ul>%s</ul>%s<h2>成交</h2>
<table><tr><th>代码</th><th>买入日</th><th>卖出日</th><th>买价</th><th>卖价</th><th>盈亏</th>
<th>R</th><th>原因</th><th>笔记</th></tr>%s</table><h2>注意</h2><ul>%s</ul>""" % (
        title, title, items(stats_lines(stats, bench_stats)),
        _curve([curve] + ([bench] if bench else [])), rows, items(notes))
