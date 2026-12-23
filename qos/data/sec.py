"""财报数据：SEC EDGAR 官方 XBRL 接口。带申报日期，回测时不会偷看未来。"""
import gzip
import json
import os
import time
import urllib.request

CONCEPTS = {
    "revenue": ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues",
                "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueNet"],
    "net_income": ["NetIncomeLoss", "NetIncomeLossAvailableToCommonStockholdersBasic", "ProfitLoss"],
    "eps": ["EarningsPerShareDiluted", "EarningsPerShareBasic"],
    "equity": ["StockholdersEquity"],
    "debt": ["LongTermDebt", "LongTermDebtNoncurrent"],
}


def _get(url):
    contact = os.environ.get("QOS_SEC_CONTACT")
    if not contact:
        raise RuntimeError("SEC 要求自动访问留联系邮箱：先 export QOS_SEC_CONTACT=你的邮箱（只发给 SEC）")
    req = urllib.request.Request(url, headers={"User-Agent": "quant-os " + contact,
                                               "Accept-Encoding": "gzip"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = resp.read()
        if resp.headers.get("Content-Encoding") == "gzip":
            data = gzip.decompress(data)
    time.sleep(0.15)  # SEC 限速每秒 10 次
    return json.loads(data)


def ticker_map():
    data = _get("https://www.sec.gov/files/company_tickers.json")
    return {v["ticker"].upper(): v["cik_str"] for v in data.values()}


def parse_facts(payload):
    out = []
    gaap = payload.get("facts", {}).get("us-gaap", {})
    for metric, names in CONCEPTS.items():
        for rank, name in enumerate(names):
            for unit, items in gaap.get(name, {}).get("units", {}).items():
                if unit not in ("USD", "USD/shares"):
                    continue
                for it in items:
                    if it.get("form") in ("10-K", "10-Q", "10-K/A", "10-Q/A"):
                        out.append(dict(metric=metric, start=it.get("start", ""), end=it["end"],
                                        filed=it["filed"], val=it["val"], rank=rank))
    # 同一期间、同一申报日有多个标签时，保留优先级最高的那个。
    best = {}
    for f in sorted(out, key=lambda f: -f["rank"]):
        best[(f["metric"], f["start"], f["end"], f["filed"])] = f
    return list(best.values())


def parse_industry(payload):
    """SIC 代码前两位作行业大类。注意是公司今天的分类，不是当年的。"""
    return str(payload.get("sic") or "")[:2]


def fetch_industry(cik):
    return parse_industry(_get("https://data.sec.gov/submissions/CIK%010d.json" % cik))


def fetch_facts(cik):
    return parse_facts(_get("https://data.sec.gov/api/xbrl/companyfacts/CIK%010d.json" % cik))
