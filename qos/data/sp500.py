"""标普 500 历史成分（fja05680/sp500，MIT）：某天只能用那天已经生效的成分，消除幸存者偏差。

免费行情查不到多数退市股票，有些旧代码还被别的证券占用；两种情况都记为缺失并统计，不静默丢掉。
"""
import csv
import io
import re
import urllib.request

BASE = "https://raw.githubusercontent.com/fja05680/sp500/master/"
INTERVALS = BASE + "S%26P%20500%20Ticker%20Intervals.csv"  # [start_date, end_date)
CHANGES = BASE + "inputs/sp500_changes.csv"
MIN_CURRENT = 480  # 在册成分少于这个数，说明下载的文件不对

# 公司名里太常见、不能单独用来认公司的词。
SUFFIXES = {"the", "inc", "incorporated", "corp", "corporation", "co", "company", "companies",
            "holdings", "holding", "group", "plc", "ltd", "limited", "class", "lp", "nv", "sa"}
GENERIC = {"american", "general", "first", "united", "national", "international", "new"}
# 同一家公司但两边名字对不上的，逐个人工核对后列在这里（行情名 -> 成分表里的名字）。
ALIASES = {"PG&E Corporation": "Pacific Gas & Electric Company",
           "NOV Inc.": "National Oilwell Varco", "TechnipFMC plc": "FMC Technologies"}


def download():
    def get(url):
        req = urllib.request.Request(url, headers={"User-Agent": "quant-os"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.read().decode("utf-8")
    return get(INTERVALS), get(CHANGES)


def _rows(text):
    return list(csv.DictReader(io.StringIO(text)))


def parse(intervals, changes):
    """[{symbol, names, spans}]，一项是一家公司。改代码的接成一段，行情代码用最新的那个。"""
    changes = _rows(changes)
    added = {(c["date"], c["ticker"]): c for c in changes if c["action"] == "add"}
    renames = {}  # (日期, 旧代码) -> 新代码
    for c in changes:
        if c["action"] != "remove" or not c["related"]:
            continue
        new = added.get((c["date"], c["related"]))
        if c["reason"] == "rename" or (new and new["company"] == c["company"]):
            renames[(c["date"], c["ticker"])] = c["related"]

    left = {(r["ticker"], r["start_date"]): r for r in _rows(intervals)}
    out = []
    for key in sorted(left, key=lambda k: (k[1], k[0])):
        row = left.pop(key, None)
        if not row:
            continue  # 已经接到更早的代码后面了
        ticker, names, start, end = row["ticker"], [row["company"]], row["start_date"], row["end_date"]
        seen = {(ticker, start)}
        while (end, ticker) in renames:
            ticker = renames[(end, ticker)]
            nxt = left.pop((ticker, end), None)
            if not nxt or (ticker, end) in seen:
                break  # 离开指数后才改代码：成分区间不变，只换行情代码
            seen.add((ticker, end))
            names.append(nxt["company"])
            end = nxt["end_date"]
        out.append({"symbol": ticker.replace(".", "-"), "names": names, "spans": [[start, end]]})
    return out


def check_current(chains):
    current = sum(1 for c in chains if c["spans"][-1][1] == "")
    if current < MIN_CURRENT:
        raise ValueError("成分数据只有 %d 家在册公司，像是下载错了，保留原数据" % current)


def _words(name):
    name = re.sub(r"(?<=\b\w)\.", "", name.lower().replace("'", ""))  # V.F. -> vf
    return [w for w in re.findall(r"[a-z0-9]+", name) if w not in SUFFIXES]


def names_match(a, b):
    a, b = _words(a), _words(b)
    if not a or not b:
        return False
    n = 2 if a[0] in GENERIC else 1
    return a[:n] == b[:n] or "".join(a) == "".join(b)


def same_company(chain, data_name, kind):
    """这个代码现在查到的行情，是不是当年那家公司的。"""
    if chain["spans"][-1][1] == "":
        return True  # 在册成分，代码就是它的
    if kind not in (None, "EQUITY") or not data_name:
        return False
    data_name = ALIASES.get(data_name, data_name)
    return any(names_match(n, data_name) for n in chain["names"])


def spans_by_symbol(chains):
    out = {}
    for c in chains:
        if c["ok"]:
            out.setdefault(c["symbol"], []).extend(c["spans"])
    return out


def is_member(spans, day):
    return any(start <= day and (not end or day < end) for start, end in spans)


def coverage(members, stocks, days):
    """区间内：多少家公司当过成分、哪些没行情（成员日数）、哪些有行情但没财报。"""
    total = lacking = companies = 0
    missing, no_facts = [], set()
    for c in members["chains"]:
        inside = [d for d in days if is_member(c["spans"], d)]
        if not inside:
            continue
        companies += 1
        total += len(inside)
        stock = stocks.get(c["symbol"]) if c["ok"] else None
        gap = sum(1 for d in inside if not stock or stock.bar(d) is None)
        if gap:
            lacking += gap
            missing.append((c["symbol"], c["names"][-1], gap))
        if stock and not stock.facts:
            no_facts.add(c["symbol"])
    missing.sort(key=lambda m: (-m[2], m[0]))
    return {"companies": companies, "missing": missing,
            "missing_share": lacking / total if total else 0.0, "no_facts": sorted(no_facts)}


def notes(cov, full=False):
    """写进回测报告的说明。full 时列出全部缺失公司。"""
    out = ["股票池按标普 500 历史成分：区间内 %d 家公司当过成分，缺行情的成员日占 %.1f%%。" % (
        cov["companies"], cov["missing_share"] * 100)]
    if cov["missing"]:
        shown = cov["missing"] if full else cov["missing"][:10]
        out.append("%d 家公司没有行情或行情不全（多为被收购、退市或破产），仍有偏差：%s%s" % (
            len(cov["missing"]), "、".join("%s（%s）" % (s, n) for s, n, _ in shown),
            "" if len(shown) == len(cov["missing"]) else " 等，完整名单见 HTML 报告"))
    if cov["no_facts"]:
        shown = cov["no_facts"] if full else cov["no_facts"][:10]
        out.append("%d 只股票有行情但没有财报，会被财报条件排除：%s%s" % (
            len(cov["no_facts"]), "、".join(shown),
            "" if len(shown) == len(cov["no_facts"]) else " 等"))
    return out
