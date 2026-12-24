"""完整历史成分复测（纯价格条件）。做法和通过标准见 全量复测.md，先写后跑。

用法（在仓库根目录；先用 universe=sp500 跑过 `update --no-fundamentals --years 31`）：
    QOS_HOME=数据目录 python3 docs/实验/全量复测.py [结果.json]
"""
import json
import sys
from multiprocessing import Pool
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from qos import backtest, cli, config  # noqa: E402
from qos.data import sp500  # noqa: E402
from qos.store import Store  # noqa: E402

BASE = {
    "universe": "sp500",
    "screen": {"filters": [{"field": "avg_dollar_volume", "op": ">", "value": 2e7}],
               "rank": [{"field": "momentum_12m", "weight": 1.0, "higher": True}]},
}
VARIANTS = {
    "12个月动量（基准配置）": {},
    "6个月动量（即相对强度排名）": {"screen": {"rank": [
        {"field": "momentum_6m", "weight": 1.0, "higher": True}]}},
    "regime_exit": {"risk": {"regime_exit": True}},
    "drawdown_scaling": {"risk": {"drawdown_scaling": True}},
    "loss_streak 3": {"risk": {"loss_streak": 3}},
    "三项全开": {"risk": {"regime_exit": True, "drawdown_scaling": True, "loss_streak": 3}},
}
WINDOWS = {
    "1998-2016": ("1998-01-01", "2016-12-31"),
    "1998-2007": ("1998-01-01", "2007-12-31"),
    "2008-2016": ("2008-01-01", "2016-12-31"),
    "2017-2026": ("2017-01-01", None),
}
KEEP = ("cagr", "max_drawdown", "sharpe", "total_return", "exposure", "trades")
MARKET = {}


def settings(name):
    return config.validate(config.merge(config.merge(config.DEFAULT, BASE), VARIANTS[name]))


def one(job):
    name, window = job
    stocks, bench = MARKET["data"]
    start, end = WINDOWS[window]
    result = backtest.run({k: v.fresh() for k, v in stocks.items()}, bench.fresh(), settings(name),
                          start, end)
    pick = lambda s: {k: s.get(k) for k in KEEP}
    return name, window, pick(result["stats"]), pick(result["benchmark_stats"])


def main():
    store = Store(config.home() / "qos.db")
    cfg = settings(next(iter(VARIANTS)))
    MARKET["data"] = cli.load_market(store, cfg)
    stocks, bench = MARKET["data"]
    out = {"asof": bench.dates[-1], "coverage": {}, "rows": {}, "SPY": {}}
    for window, (start, end) in WINDOWS.items():
        days = [d for d in bench.dates if d >= start and (not end or d <= end)]
        cov = sp500.coverage(store.get("sp500"), stocks, days)
        out["coverage"][window] = {"companies": cov["companies"], "missing": len(cov["missing"]),
                                   "missing_share": cov["missing_share"]}
        print(window, out["coverage"][window], flush=True)
    store.close()
    jobs = [(n, w) for n in VARIANTS for w in WINDOWS]
    with Pool() as pool:  # Linux 用 fork，子进程直接继承读好的行情
        for name, window, ours, theirs in pool.imap(one, jobs):
            out["rows"].setdefault(window, {})[name] = ours
            out["SPY"][window] = theirs
            print(window, name, ours, flush=True)
    for window, rows in out["rows"].items():
        print("\n### %s\n\n| 规则 | 年化 | 最大回撤 | 夏普 |\n|---|---|---|---|" % window)
        for name, s in list(rows.items()) + [("只持有 SPY", out["SPY"][window])]:
            print("| %s | %.1f%% | %.1f%% | %.2f |" % (
                name, s["cagr"] * 100, s["max_drawdown"] * 100, s["sharpe"]))
    if len(sys.argv) > 1:
        Path(sys.argv[1]).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
