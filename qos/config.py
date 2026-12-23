"""配置：默认值 + 用户的 ~/.quant-os/config.json。个人策略不进公开仓库。"""
import copy
import json
import os
from pathlib import Path

DEFAULT = {
    "universe": [
        "AAPL", "MSFT", "NVDA", "GOOGL", "AMZN", "META", "AVGO", "COST", "V", "MA",
        "LLY", "UNH", "JPM", "HD", "PG", "ORCL", "CRM", "NFLX", "AMD", "ADBE",
    ],
    "benchmark": "SPY",
    "screen": {
        # 缺数据的股票视为不通过。字段见 docs/架构.md。
        "filters": [
            {"field": "revenue_ttm", "op": ">", "value": 1e9},
            {"field": "net_income_ttm", "op": ">", "value": 0},
            {"field": "revenue_growth", "op": ">", "value": 0.05},
            {"field": "pe", "op": "between", "value": [0, 60]},
            {"field": "avg_dollar_volume", "op": ">", "value": 2e7},
        ],
        "rank": [
            {"field": "revenue_growth", "weight": 0.3, "higher": True},
            {"field": "net_margin", "weight": 0.2, "higher": True},
            {"field": "momentum_12m", "weight": 0.3, "higher": True},
            {"field": "pe", "weight": 0.2, "higher": False},
        ],
        "top_n": 10,
    },
    "strategy": {
        # 买入：entry 全部成立。卖出：exit 任意一条不再成立。只看已走完的周线/月线。
        "entry": [
            {"type": "ema_cross", "fast": 3, "slow": 5, "timeframe": "W"},
            {"type": "price_above_sma", "period": 10, "timeframe": "M"},
        ],
        "exit": [{"type": "ema_cross", "fast": 3, "slow": 5, "timeframe": "W"}],
    },
    # 大盘过滤：基准月线在 10 月均线下方时不开新仓。设为 null 关闭。
    "regime": {"type": "price_above_sma", "period": 10, "timeframe": "M"},
    "risk": {
        "risk_per_trade": 0.01,    # 每笔最多亏掉净值的 1%
        "stop_pct": 0.08,          # 初始止损：买入价下方 8%
        "trailing_pct": 0.20,      # 移动止损：最高收盘价下方 20%，只升不降
        "max_position": 0.15,      # 单只上限 15%
        "max_positions": 8,
        "max_chase": 0.03,         # 开盘比信号价高出 3% 以上就放弃，不追高
        "max_drawdown": 0.15,      # 净值从高点回撤 15%，停止开新仓
        "halt_days": 30,           # 熔断持续天数
        "reentry_days": 20,        # 止损后多少天内不买回同一只
        # 下面几项默认关闭（null），打开后只会比默认更严。
        "atr_period": 14,
        "atr_multiple": None,             # 如 2.5：止损 = min(stop_pct, 2.5×ATR)；波动大的少买
        "max_per_industry": None,         # 同一行业（SEC 大类）最多持几只
        "earnings_blackout_days": None,   # 预计这么多天内发财报就不买
    },
    "costs": {"per_share": 0.005, "min_commission": 1.0, "slippage_bps": 5},
    "initial_cash": 100000,
    # 每周例行跑完的提醒。url：把文字 POST 过去；command：本机命令，文字作为最后一个参数。
    "notify": {"url": "", "command": [], "detail": False},
    "ib": {"host": "127.0.0.1", "port": 4002, "client_id": 17, "allow_live": False},
}


def home() -> Path:
    path = Path(os.environ.get("QOS_HOME", str(Path.home() / ".quant-os")))
    path.mkdir(parents=True, exist_ok=True)
    return path


def merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in override.items():
        if key.startswith("_"):
            continue
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = merge(out[key], value)
        else:
            out[key] = value
    return out


def validate(cfg: dict) -> dict:
    unknown = set(cfg) - set(DEFAULT)
    if unknown:
        raise ValueError("配置里有不认识的项：%s" % ", ".join(sorted(unknown)))
    if isinstance(cfg["universe"], str) and cfg["universe"] != "sp500":
        raise ValueError('universe 要么是代码列表，要么是 "sp500"（历史成分）')
    risk = cfg["risk"]
    unknown = set(risk) - set(DEFAULT["risk"])
    if unknown:
        raise ValueError("risk 里有不认识的项：%s" % ", ".join(sorted(unknown)))
    if not 0 < risk["stop_pct"] < 0.5:
        raise ValueError("risk.stop_pct 必须在 0 和 0.5 之间：不允许没有止损")
    if not 0 < risk["risk_per_trade"] <= 0.05:
        raise ValueError("risk.risk_per_trade 必须在 0 和 0.05 之间")
    if not 0 < risk["max_position"] <= 1:
        raise ValueError("risk.max_position 必须在 0 和 1 之间")
    trailing = risk["trailing_pct"]
    if trailing is not None and not 0 < trailing < 1:
        raise ValueError("risk.trailing_pct 必须在 0 和 1 之间，或设为 null 关闭")
    if not isinstance(risk["max_positions"], int) or risk["max_positions"] < 1:
        raise ValueError("risk.max_positions 必须是正整数")
    if not 0 <= risk["max_chase"] < 0.5:
        raise ValueError("risk.max_chase 必须在 0 和 0.5 之间")
    if not 0 < risk["max_drawdown"] < 1:
        raise ValueError("risk.max_drawdown 必须在 0 和 1 之间：不允许关掉回撤熔断")
    for key in ("atr_multiple", "max_per_industry", "earnings_blackout_days"):
        if risk[key] is not None and not risk[key] > 0:
            raise ValueError("risk.%s 要么是正数，要么是 null（关闭）" % key)
    if not isinstance(risk["atr_period"], int) or risk["atr_period"] < 2:
        raise ValueError("risk.atr_period 必须是不小于 2 的整数")
    if not cfg["strategy"]["entry"] or not cfg["strategy"]["exit"]:
        raise ValueError("strategy.entry 和 strategy.exit 都不能为空")
    return cfg


def load(path=None) -> dict:
    if path and not Path(path).exists():
        raise ValueError("配置文件不存在：%s" % path)
    path = Path(path) if path else home() / "config.json"
    override = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    return validate(merge(DEFAULT, override))
