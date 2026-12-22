"""筛选器：硬条件过滤，再按加权百分位排名。"""

OPS = {
    ">": lambda a, b: a > b,
    ">=": lambda a, b: a >= b,
    "<": lambda a, b: a < b,
    "<=": lambda a, b: a <= b,
    "between": lambda a, b: b[0] < a <= b[1],
}


def passes(metrics, filters):
    for f in filters:
        value = metrics.get(f["field"])
        if value is None or not OPS[f["op"]](value, f["value"]):
            return False
    return True


def screen(stocks, asof, cfg):
    """返回 [(symbol, score, metrics)]，分数 0~100，从高到低。"""
    rows = []
    for symbol, stock in stocks.items():
        if not stock.member(asof):
            continue  # 那天还不是（或已经不是）指数成分
        metrics = stock.metrics(asof)
        if metrics and passes(metrics, cfg["filters"]):
            rows.append((symbol, metrics))
    scores = {symbol: 0.0 for symbol, _ in rows}
    total = sum(r["weight"] for r in cfg["rank"]) or 1.0
    for rule in cfg["rank"]:
        values = [m[rule["field"]] for _, m in rows if m.get(rule["field"]) is not None]
        for symbol, m in rows:
            v = m.get(rule["field"])
            if v is None:
                continue  # 缺数据不得分
            worse = sum(1 for x in values if (x < v if rule["higher"] else x > v))
            pct = worse / (len(values) - 1) if len(values) > 1 else 1.0
            scores[symbol] += 100.0 * pct * rule["weight"] / total
    ranked = sorted(rows, key=lambda r: (-scores[r[0]], r[0]))
    return [(s, round(scores[s], 1), m) for s, m in ranked]
