"""行情来源：Yahoo 图表接口（非官方，免费）或 CSV。换数据源只需返回同样的 (bars, splits)。"""
import csv
import json
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

from ..store import Bar

URL = "https://query1.finance.yahoo.com/v8/finance/chart/%s?%s"
TRIES = 4


def fetch_yahoo(symbol, years=12, now=None, meta=None):
    now = now or datetime.now(timezone.utc)
    query = urllib.parse.urlencode({
        "period1": int((now - timedelta(days=365 * years)).timestamp()),
        "period2": int(now.timestamp()), "interval": "1d", "events": "split,div"})
    req = urllib.request.Request(URL % (urllib.parse.quote(symbol), query),
                                 headers={"User-Agent": "quant-os"})
    for attempt in range(TRIES):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return parse_yahoo(json.load(resp), now, meta)
        except OSError as exc:
            code = getattr(exc, "code", None)
            if attempt == TRIES - 1 or code == 404:
                raise
            # 被限流时几秒内重试只会继续被拒。
            time.sleep((30 if code == 429 else 2) * (attempt + 1))


def parse_yahoo(payload, now, meta=None):
    """meta 给一个 dict 就填上证券名称和类型，用来核对代码有没有换主人。"""
    result = payload["chart"]["result"][0]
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
        if day > final or adjclose[i] is None or any(v is None for v in row):
            continue
        bars.append(Bar(day, *row, adjclose[i]))
    splits = []
    for s in result.get("events", {}).get("splits", {}).values():
        day = datetime.fromtimestamp(s["date"] + offset, timezone.utc).date().isoformat()
        splits.append((day, s["numerator"] / s["denominator"]))
    return bars, sorted(splits)


def load_csv(path):
    """列：date,open,high,low,close,volume[,adj]。"""
    with open(path, newline="", encoding="utf-8") as fh:
        rows = [{k.strip().lower(): v for k, v in r.items()} for r in csv.DictReader(fh)]
    bars = [Bar(r["date"], float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"]),
                float(r["volume"]), float(r.get("adj") or r["close"])) for r in rows]
    return sorted(bars), []
