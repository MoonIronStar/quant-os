"""财报数据：SEC EDGAR 官方 XBRL 接口。带申报日期，回测时不会偷看未来。"""
import gzip
import json
import os
import urllib.request

from . import http

GAP = 0.15  # SEC 限速每秒 10 次

# 营收的各个标签谁是总额因公司而异（银行、保险的合同收入只是一部分；也有公司把小计标成
# Revenues），同一期间同一申报日取最大的那个。其余指标按列表顺序取第一个。
CONCEPTS = {
    "revenue": ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax",
                "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueNet",
                "RevenuesNetOfInterestExpense", "RegulatedAndUnregulatedOperatingRevenue"],
    "net_income": ["NetIncomeLoss", "NetIncomeLossAvailableToCommonStockholdersBasic", "ProfitLoss"],
    "eps": ["EarningsPerShareDiluted", "EarningsPerShareBasic"],
    "equity": ["StockholdersEquity",
               "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"],
    "debt": ["LongTermDebt", "LongTermDebtNoncurrent"],
}
# 2018 年以前分开报商品和服务收入的公司：两项相加，当作又一个营收标签。
REVENUE_PARTS = ["SalesRevenueGoodsNet", "SalesRevenueServicesNet"]


def _get(url):
    contact = os.environ.get("QOS_SEC_CONTACT")
    if not contact:
        raise RuntimeError("SEC 要求自动访问留联系邮箱：先 export QOS_SEC_CONTACT=你的邮箱（只发给 SEC）")
    req = urllib.request.Request(url, headers={"User-Agent": "quant-os " + contact,
                                               "Accept-Encoding": "gzip"})
    data, encoding = http.fetch(req, gap=GAP, timeout=60)
    if encoding == "gzip":
        data = gzip.decompress(data)
    return json.loads(data)


def ticker_map():
    data = _get("https://www.sec.gov/files/company_tickers.json")
    return {v["ticker"].upper(): v["cik_str"] for v in data.values()}


def _items(gaap, name):
    """(start, end, filed) -> 数值；只要定期报告里的美元金额。"""
    out = {}
    for unit, items in gaap.get(name, {}).get("units", {}).items():
        if unit not in ("USD", "USD/shares"):
            continue
        for it in items:
            if it.get("form") in ("10-K", "10-Q", "10-K/A", "10-Q/A"):
                out[(it.get("start", ""), it["end"], it["filed"])] = it["val"]
    return out


def parse_facts(payload):
    gaap = payload.get("facts", {}).get("us-gaap", {})
    out = []
    for metric, names in CONCEPTS.items():
        found = [_items(gaap, name) for name in names]
        if metric == "revenue":
            parts = {}
            for name in REVENUE_PARTS:
                for key, val in _items(gaap, name).items():
                    parts[key] = parts.get(key, 0) + val
            found.append(parts)
        best = {}
        for items in found:
            for key, val in items.items():
                if key not in best or (metric == "revenue" and val > best[key]):
                    best[key] = val
        out += [dict(metric=metric, start=start, end=end, filed=filed, val=val)
                for (start, end, filed), val in best.items()]
    return out


def parse_industry(payload):
    """SIC 代码前两位作行业大类。注意是公司今天的分类，不是当年的。"""
    return str(payload.get("sic") or "")[:2]


def fetch_industry(cik):
    return parse_industry(_get("https://data.sec.gov/submissions/CIK%010d.json" % cik))


def fetch_facts(cik):
    return parse_facts(_get("https://data.sec.gov/api/xbrl/companyfacts/CIK%010d.json" % cik))
