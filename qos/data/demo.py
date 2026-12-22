"""确定性的合成数据：离线体验和测试用，不代表任何真实股票。"""
import math
import random
from datetime import date, timedelta

from ..store import Bar

SYMBOLS = ["DEMO%d" % i for i in range(1, 9)]


def series(seed, start="2018-01-01", days=1500, drift=0.0004, vol=0.018):
    rng = random.Random(seed)
    d, price, out = date.fromisoformat(start), 100.0, []
    while len(out) < days:
        if d.weekday() < 5:
            phase = math.sin(len(out) / 90.0 + seed)
            open_ = price * (1 + rng.gauss(0, vol / 3))
            price = price * math.exp(drift + 0.0012 * phase + rng.gauss(0, vol))
            out.append(Bar(d.isoformat(), open_, max(open_, price) * (1 + abs(rng.gauss(0, vol / 3))),
                           min(open_, price) * (1 - abs(rng.gauss(0, vol / 3))), price,
                           2e6 + rng.random() * 1e6, price))
        d += timedelta(days=1)
    return out


def facts(seed, first_year=2016, years=10):
    rng = random.Random(seed * 7)
    revenue, out = 3e9 + rng.random() * 5e9, []
    for year in range(first_year, first_year + years):
        revenue *= 1 + rng.uniform(0.02, 0.3)
        net = revenue * rng.uniform(0.08, 0.25)
        for metric, val in (("revenue", revenue), ("net_income", net), ("eps", net / 1e9)):
            out.append(dict(metric=metric, start="%d-01-01" % year, end="%d-12-31" % year,
                            filed="%d-02-15" % (year + 1), val=val))
    return out


def load(store):
    store.save_prices("SPY", series(1, vol=0.009, drift=0.0003))
    for i, symbol in enumerate(SYMBOLS):
        store.save_prices(symbol, series(i + 2))
        store.save_facts(symbol, facts(i + 2))
