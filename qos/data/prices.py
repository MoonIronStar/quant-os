"""行情来源：Yahoo 图表接口（非官方，免费）或 CSV。换数据源只需返回同样的 (bars, splits)。"""
import csv
import json
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

from ..store import Bar
from . import http

URL = "https://query1.finance.yahoo.com/v8/finance/chart/%s?%s"
GAP = 0.4  # 两次请求之间至少隔这么久


def fetch_yahoo(symbol, years=12, now=None, meta=None):
    now = now or datetime.now(timezone.utc)
    query = urllib.parse.urlencode({
        "period1": int((now - timedelta(days=365 * years)).timestamp()),
        "period2": int(now.timestamp()), "interval": "1d", "events": "split,div"})
    req = urllib.request.Request(URL % (urllib.parse.quote(symbol), query),
                                 headers={"User-Agent": "quant-os"})
    body, _ = http.fetch(req, gap=GAP)
    return parse_yahoo(json.loads(body), now, meta)


def parse_yahoo(payload, now, meta=None):
    """meta 给一个 dict 就填上证券名称和类型，用来核对代码有没有换主人。"""
    results = payload.get("chart", {}).get("result")
    if not results:
        raise ValueError("Yahoo 没给出行情：%s" % payload.get("chart", {}).get("error"))
    result = results[0]
    if meta is not None:
        meta.update(result["meta"])
    if not result.get("timestamp"):
        return [], []  # 退市代码：有记录但没有行情
    offset = result["meta"].get("gmtoffset", -5 * 3600)
    quote = result["indicators"]["quote"][0]
    adjclose = result["indicators"]["adjclose"][0]["adjclose"]
    # 美股当天的日线要到收盘后（UTC 21:15 以后）才算数，盘中半根不能用。
    final = (now - timedelta(hours=21, minutes=15)).date().isoformat()
    bars = []
    for i, ts in enumerate(result["timestamp"]):
        day = datetime.fromtimestamp(ts + offset, timezone.utc).date().isoformat()
        row = [quote[k][i] for k in ("open", "high", "low", "close", "volume")]
        # 价格为 0 或负的是数据源的垃圾记录（退市代码上见过），成交量可以是 0。
        if day > final or adjclose[i] is None or any(v is None for v in row) \
                or min(row[:4] + [adjclose[i]]) <= 0:
            continue
        bars.append(Bar(day, *row, adjclose[i]))
    splits = []
    for s in result.get("events", {}).get("splits", {}).values():
        day = datetime.fromtimestamp(s["date"] + offset, timezone.utc).date().isoformat()
        splits.append((day, s["numerator"] / s["denominator"]))
    return bars, sorted(splits)


def fetch_rate(symbol="^IRX"):
    """利率指数（百分数）[(日期, 值)]。利率可以是 0 或负的，不能走价格解析。"""
    url = URL % (urllib.parse.quote(symbol), "period1=473385600&period2=4102444800&interval=1d")
    body, _ = http.fetch(urllib.request.Request(url, headers={"User-Agent": "quant-os"}), gap=GAP)
    data = json.loads(body)["chart"]["result"][0]
    return [(datetime.fromtimestamp(t, timezone.utc).date().isoformat(), c)
            for t, c in zip(data["timestamp"], data["indicators"]["quote"][0]["close"])
            if c is not None]


def load_csv(path):
    """列：date,open,high,low,close,volume[,adj]。日期 YYYY-MM-DD，价格要大于 0。"""
    bars = []
    with open(path, newline="", encoding="utf-8-sig") as fh:
        for line, raw in enumerate(csv.DictReader(fh), 2):
            r = {(k or "").strip().lower(): v for k, v in raw.items()}
            try:
                day = date.fromisoformat(r["date"].strip()).isoformat()
                o, h, l, c, v = (float(r[k]) for k in ("open", "high", "low", "close", "volume"))
                adj = float(r.get("adj") or c)
                if not min(o, h, l, c, adj) > 0:
                    raise ValueError("价格要大于 0")
            except (KeyError, TypeError, ValueError, AttributeError) as exc:
                raise ValueError("CSV 第 %d 行读不了（%s）：%s" % (line, type(exc).__name__, exc))
            bars.append(Bar(day, o, h, l, c, v, adj))
    return sorted(bars), []
