"""买卖条件。新增一种条件：写一个函数并用 @signal 注册，配置里就能用。"""

SIGNALS = {}


def signal(name):
    def register(fn):
        SIGNALS[name] = fn
        return fn
    return register


@signal("ema_cross")
def ema_cross(stock, asof, timeframe, fast, slow):
    i = stock.last_closed(timeframe, asof)
    if i + 1 < slow:
        return None
    return stock.series("ema", fast, timeframe)[i] > stock.series("ema", slow, timeframe)[i]


@signal("price_above_sma")
def price_above_sma(stock, asof, timeframe, period):
    i = stock.last_closed(timeframe, asof)
    if i + 1 < period:
        return None
    return stock.frame(timeframe)[1][i] > stock.series("sma", period, timeframe)[i]


@signal("breakout")
def breakout(stock, asof, timeframe, period):
    """收盘价创此前 period 根的新高。"""
    i = stock.last_closed(timeframe, asof)
    if i < period:
        return None
    closes = stock.frame(timeframe)[1]
    return closes[i] > max(closes[i - period:i])


def evaluate(rule, stock, asof):
    """True / False；数据不够返回 None。"""
    params = {k: v for k, v in rule.items() if k != "type"}
    if rule["type"] not in SIGNALS:
        raise ValueError("未知条件 %r，可用：%s" % (rule["type"], ", ".join(sorted(SIGNALS))))
    return SIGNALS[rule["type"]](stock, asof, **params)


def should_enter(rules, stock, asof):
    return all(evaluate(r, stock, asof) is True for r in rules["entry"])


def should_exit(rules, stock, asof):
    return any(evaluate(r, stock, asof) is False for r in rules["exit"])
