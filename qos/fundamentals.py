"""按时点还原基本面：任一日期只用在那之前已经申报的数字。"""
from datetime import date, timedelta


def _d(text):
    return date.fromisoformat(text)


def _known(facts, metric, asof):
    """asof 之前已申报的事实（申报当天不算，盘后发布很常见）；同一期间取最新申报。"""
    seen = {}
    for f in facts:  # facts 按 filed 升序
        if f["metric"] == metric and f["filed"] < asof:
            seen[(f["start"], f["end"])] = f
    return list(seen.values())


def split_factor(splits, after):
    factor = 1.0
    for day, ratio in splits:
        if day > after:
            factor *= ratio
    return factor


def ttm(facts, metric, asof, splits=(), end_limit=None, per_share=False):
    """过去十二个月 = 最新年报 + 本年累计 − 上年同期累计。每股数按今天的股本口径返回。"""
    items = [f for f in _known(facts, metric, asof) if f["start"]]
    if end_limit:
        items = [f for f in items if f["end"] <= end_limit]
    days = {id(f): (_d(f["end"]) - _d(f["start"])).days for f in items}

    def val(f):
        return f["val"] / split_factor(splits, f["filed"]) if per_share else f["val"]

    annual = [f for f in items if 350 <= days[id(f)] <= 380]
    if not annual:
        return None
    base = max(annual, key=lambda f: f["end"])
    # 年报结束超过 15 个月视为缺数据（公司换了报表标签时，旧标签会停在很多年前）。
    if (_d(end_limit or asof) - _d(base["end"])).days > 460:
        return None
    ytd = [f for f in items if f["start"] > base["end"] and
           (_d(f["start"]) - _d(base["end"])).days <= 10 and days[id(f)] < 350]
    if not ytd:
        return val(base)
    cur = max(ytd, key=lambda f: f["end"])
    for f in items:
        if abs((_d(cur["end"]) - _d(f["end"])).days - 365) <= 12 \
                and abs(days[id(f)] - days[id(cur)]) <= 12:
            return val(base) + val(cur) - val(f)
    return None


def latest(facts, metric, asof):
    """最新一期的时点数（资产负债表）。超过 15 个月没更新视为缺数据。"""
    items = _known(facts, metric, asof)
    if not items:
        return None
    newest = max(items, key=lambda f: f["end"])
    return newest["val"] if (_d(asof) - _d(newest["end"])).days <= 460 else None


def change_dates(facts):
    """snapshot 的结果可能发生变化的日期（升序），两个相邻日期之间恒定，可据此缓存。

    改动 _known、ttm、snapshot 里任何依赖 asof 的条件时，这里要一起改。
    """
    days = {_d(f["filed"]) + timedelta(days=1) for f in facts}  # 申报次日起可见
    for end in {_d(f["end"]) for f in facts}:
        days.update(end + timedelta(days=n) for n in (
            365,        # 进入“一年前”的窗口
            461,        # 年报过期
            365 + 461,  # 在“一年前”口径下过期
        ))
    return sorted(d.isoformat() for d in days)


def snapshot(facts, splits, asof):
    year_ago = (_d(asof) - timedelta(days=365)).isoformat()
    rev = ttm(facts, "revenue", asof)
    ni = ttm(facts, "net_income", asof)
    equity = latest(facts, "equity", asof)
    debt = latest(facts, "debt", asof)

    def growth(metric, now):
        prev = ttm(facts, metric, asof, end_limit=year_ago)
        return (now / prev - 1) if now is not None and prev and prev > 0 else None

    return {
        "revenue_ttm": rev,
        "net_income_ttm": ni,
        "eps_ttm": ttm(facts, "eps", asof, splits=splits, per_share=True),
        "revenue_growth": growth("revenue", rev),
        "earnings_growth": growth("net_income", ni),
        "net_margin": ni / rev if ni is not None and rev else None,
        "roe": ni / equity if ni is not None and equity and equity > 0 else None,
        "debt_to_equity": debt / equity if debt is not None and equity and equity > 0 else None,
    }
