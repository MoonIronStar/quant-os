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


# ---- 核心仓：指数层面的防守配置。规则和参数照公开原版写死，不做寻优。----
TREND_MONTHS = 10     # Faber（2007）的 10 月均线
MOMENTUM_MONTHS = 12  # Antonacci 双动量


def _momentum(stock, asof, months):
    i = stock.last_closed("M", asof)
    if i < months:
        return None
    closes = stock.frame("M")[1]
    return closes[i] / closes[i - months] - 1


def core_sleeves(assets, asof):
    """三份各占三分之一。assets：{"us","intl","bond","cash"} → Stock；只看走完的月线。

    返回 [(份名, 资产键)]；任一份数据不够返回 None。
    """
    trend = price_above_sma(assets["us"], asof, "M", TREND_MONTHS)
    us, intl, cash = (_momentum(assets[k], asof, MOMENTUM_MONTHS) for k in ("us", "intl", "cash"))
    if trend is None or us is None or intl is None or cash is None:
        return None
    dual = "bond" if us <= cash else ("us" if us >= intl else "intl")
    return [("长期持有", "us"), ("趋势", "us" if trend else "bond"), ("双动量", dual)]


def core_weights(assets, asof):
    """{资产键: 目标比例}；数据不够返回 None。"""
    sleeves = core_sleeves(assets, asof)
    if sleeves is None:
        return None
    return {k: sum(1 for _, x in sleeves if x == k) / len(sleeves) for _, k in sleeves}
