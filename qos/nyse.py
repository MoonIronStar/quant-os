"""美股休市日。只用来回答“这一周、这个月还有没有交易日”，历史行情仍以实际 K 线为准。

只收固定规则的节日；临时休市（飓风、国丧）算不出来，会像以前一样到下一个交易日才认。
澳股等其他市场不适用。
"""
from datetime import date, timedelta


def _nth(year, month, weekday, n):
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))


def _last(year, month, weekday):
    last = date(year, month + 1, 1) - timedelta(days=1)
    return last - timedelta(days=(last.weekday() - weekday) % 7)


def _easter(year):
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    h = (19 * a + b - d - (b - (b + 8) // 25 + 1) // 3 + 15) % 30
    l = (32 + 2 * e + 2 * (c // 4) - h - c % 4) % 7
    m = (a + 11 * h + 22 * l) // 451
    month, day = divmod(h + l - 7 * m + 114, 31)
    return date(year, month, day + 1)


def _observed(day):
    """固定日期的节日遇周六提前到周五、遇周日推到周一。"""
    return day + timedelta(days={5: -1, 6: 1}.get(day.weekday(), 0))


def holidays(year):
    out = {_nth(year, 2, 0, 3), _easter(year) - timedelta(days=2), _last(year, 5, 0),
           _observed(date(year, 7, 4)), _nth(year, 9, 0, 1), _nth(year, 11, 3, 4),
           _observed(date(year, 12, 25))}
    new_year = date(year, 1, 1)
    if new_year.weekday() != 5:  # 元旦在周六时不补休，12 月 31 日照常交易
        out.add(_observed(new_year))
    if year >= 1998:
        out.add(_nth(year, 1, 0, 3))
    if year >= 2022:
        out.add(_observed(date(year, 6, 19)))
    return out


def next_session(day):
    """day 之后的第一个交易日。"""
    day += timedelta(days=1)
    while day.weekday() >= 5 or day in holidays(day.year):
        day += timedelta(days=1)
    return day
