"""指标与周期合成。全部是因果指标：第 k 根的值只依赖前 k 根。"""
from datetime import date, timedelta


def ema(values, period):
    alpha, out, prev = 2.0 / (period + 1), [], None
    for v in values:
        prev = v if prev is None else prev + alpha * (v - prev)
        out.append(prev)
    return out


def sma(values, period):
    out, total = [], 0.0
    for i, v in enumerate(values):
        total += v
        if i >= period:
            total -= values[i - period]
        out.append(total / period if i >= period - 1 else None)
    return out


def period_key(day, timeframe):
    d = date.fromisoformat(day)
    if timeframe == "D":
        return day
    if timeframe == "W":
        return tuple(d.isocalendar())[:2]
    if timeframe == "M":
        return (d.year, d.month)
    raise ValueError("未知周期 %r（支持 D/W/M）" % timeframe)


def period_closed(asof, timeframe):
    """asof 所在周期在 asof 收盘后是否已走完。节假日提前收周，会到下一个交易日才认。"""
    d = date.fromisoformat(asof)
    if timeframe == "D":
        return True
    if timeframe == "W":
        return d.weekday() >= 4
    nxt = d + timedelta(days=1)
    while nxt.weekday() >= 5:
        nxt += timedelta(days=1)
    return nxt.month != d.month


def resample(dates, closes, timeframe):
    """返回 (每根的最后交易日, 每根的收盘价)。"""
    ends, out, last = [], [], None
    for day, close in zip(dates, closes):
        key = period_key(day, timeframe)
        if key == last:
            ends[-1], out[-1] = day, close
        else:
            ends.append(day)
            out.append(close)
            last = key
    return ends, out
