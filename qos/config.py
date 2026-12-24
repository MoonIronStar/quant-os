"""配置：默认值 + 用户的 ~/.quant-os/config.json。个人策略不进公开仓库。"""
import copy
import inspect
import json
import os
from pathlib import Path

from . import strategy
from .screener import FIELDS, OPS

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
        "regime_exit": None,              # true：大盘转弱时清仓（默认只停止开新仓）
        "drawdown_scaling": None,         # true：净值回撤每满 10%，新仓缩小 20%
        "loss_streak": None,              # 如 3：连亏这么多笔后新仓减半，盈利一笔恢复
    },
    "costs": {"per_share": 0.005, "min_commission": 1.0, "slippage_bps": 5},
    "initial_cash": 100000,
    # 核心仓（指数配置）：周报里带上本月建议；value 是这部分打算放多少钱，只用来换算金额。
    "core": {"weekly": True, "value": None},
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


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _whole(value, least):
    return isinstance(value, int) and not isinstance(value, bool) and value >= least


def _check(ok, message):
    if not ok:
        raise ValueError(message)


def _check_rule(rule, where):
    _check(isinstance(rule, dict) and rule.get("type") in strategy.SIGNALS,
           "%s 里有未知条件 %r，可用：%s" % (where, rule, ", ".join(sorted(strategy.SIGNALS))))
    params = {k: v for k, v in rule.items() if k != "type" and not k.startswith("_")}
    try:
        inspect.signature(strategy.SIGNALS[rule["type"]]).bind(None, None, **params)
    except TypeError as exc:
        raise ValueError("%s 的 %s 参数不对：%s" % (where, rule["type"], exc))
    for key, value in params.items():
        if key == "timeframe":
            _check(value in ("D", "W", "M"), "%s 的 timeframe 只能是 D/W/M" % where)
        else:
            _check(_whole(value, 1), "%s 的 %s 必须是正整数" % (where, key))


def _check_screen(screen):
    _check(_whole(screen["top_n"], 1), "screen.top_n 必须是正整数")
    for f in screen["filters"]:
        _check(f.get("field") in FIELDS, "screen.filters 里有不认识的字段 %r" % f.get("field"))
        _check(f.get("op") in OPS, "screen.filters 里有不认识的比较符 %r" % f.get("op"))
        value = f.get("value")
        if f["op"] == "between":
            ok = isinstance(value, list) and len(value) == 2 and all(map(_number, value))
        else:
            ok = _number(value)
        _check(ok, "screen.filters 的 %s 取值不对：%r" % (f["field"], value))
    for r in screen["rank"]:
        _check(r.get("field") in FIELDS, "screen.rank 里有不认识的字段 %r" % r.get("field"))
        _check(_number(r.get("weight")) and r["weight"] >= 0 and isinstance(r.get("higher"), bool),
               "screen.rank 的 %s 要有非负的 weight 和 true/false 的 higher" % r["field"])


def validate(cfg: dict) -> dict:
    unknown = set(cfg) - set(DEFAULT)
    if unknown:
        raise ValueError("配置里有不认识的项：%s" % ", ".join(sorted(unknown)))
    for key, default in DEFAULT.items():
        if not isinstance(default, dict) or key == "regime":
            continue
        _check(isinstance(cfg[key], dict), "%s 要写成 {…}" % key)
        unknown = {k for k in cfg[key] if not k.startswith("_")} - set(default)
        _check(not unknown, "%s 里有不认识的项：%s" % (key, ", ".join(sorted(unknown))))
    universe = cfg["universe"]
    if isinstance(universe, str):
        _check(universe == "sp500", 'universe 要么是代码列表，要么是 "sp500"（历史成分）')
    else:
        _check(isinstance(universe, list) and universe and all(isinstance(s, str) for s in universe),
               "universe 不能为空，每项是一个代码")
    _check(isinstance(cfg["ib"]["allow_live"], bool), "ib.allow_live 只能写 true 或 false（不带引号）")
    notify = cfg["notify"]
    _check(isinstance(notify["detail"], bool), "notify.detail 只能写 true 或 false")
    _check(isinstance(notify["url"], str), "notify.url 要是字符串")
    command = notify["command"]
    _check(isinstance(command, list) and all(isinstance(c, str) for c in command),
           'notify.command 要写成列表，如 ["notify-send", "quant-os"]')
    core = cfg["core"]
    _check(isinstance(core["weekly"], bool), "core.weekly 只能写 true 或 false")
    _check(core["value"] is None or _number(core["value"]) and core["value"] > 0,
           "core.value 要是正数或 null")
    _check(_number(cfg["initial_cash"]) and cfg["initial_cash"] > 0, "initial_cash 必须大于 0")
    for key, value in cfg["costs"].items():
        _check(key.startswith("_") or _number(value) and value >= 0, "costs.%s 不能为负" % key)
    for key, value in cfg["risk"].items():
        if key in ("regime_exit", "drawdown_scaling"):
            _check(value is None or isinstance(value, bool), "risk.%s 只能写 true / false / null" % key)
        else:
            _check(key.startswith("_") or value is None or _number(value), "risk.%s 要是数字" % key)
    for key in ("risk_per_trade", "stop_pct", "max_position", "max_chase", "max_drawdown"):
        _check(_number(cfg["risk"][key]), "risk.%s 要是数字" % key)
    for key in ("halt_days", "reentry_days"):
        _check(_whole(cfg["risk"][key], 0), "risk.%s 必须是非负整数" % key)
    _check_screen(cfg["screen"])
    risk = cfg["risk"]
    if not 0 < risk["stop_pct"] < 0.5:
        raise ValueError("risk.stop_pct 必须在 0 和 0.5 之间：不允许没有止损")
    if not 0 < risk["risk_per_trade"] <= 0.05:
        raise ValueError("risk.risk_per_trade 必须在 0 和 0.05 之间")
    if not 0 < risk["max_position"] <= 1:
        raise ValueError("risk.max_position 必须在 0 和 1 之间")
    trailing = risk["trailing_pct"]
    if trailing is not None and not 0 < trailing < 1:
        raise ValueError("risk.trailing_pct 必须在 0 和 1 之间，或设为 null 关闭")
    if not _whole(risk["max_positions"], 1):
        raise ValueError("risk.max_positions 必须是正整数")
    if not 0 <= risk["max_chase"] < 0.5:
        raise ValueError("risk.max_chase 必须在 0 和 0.5 之间")
    if not 0 < risk["max_drawdown"] < 1:
        raise ValueError("risk.max_drawdown 必须在 0 和 1 之间：不允许关掉回撤熔断")
    for key in ("atr_multiple", "max_per_industry", "earnings_blackout_days"):
        if risk[key] is not None and not risk[key] > 0:
            raise ValueError("risk.%s 要么是正数，要么是 null（关闭）" % key)
    if risk["loss_streak"] is not None:
        _check(_whole(risk["loss_streak"], 1), "risk.loss_streak 要是正整数或 null")
    _check(not risk["regime_exit"] or cfg["regime"] is not None, "risk.regime_exit 需要配置 regime")
    if not isinstance(risk["atr_period"], int) or risk["atr_period"] < 2:
        raise ValueError("risk.atr_period 必须是不小于 2 的整数")
    for side in ("entry", "exit"):
        rules = cfg["strategy"][side]
        _check(isinstance(rules, list) and rules, "strategy.entry 和 strategy.exit 都不能为空")
        for rule in rules:
            _check_rule(rule, "strategy.%s" % side)
    if cfg["regime"] is not None:
        _check_rule(cfg["regime"], "regime")
    return cfg


def load(path=None) -> dict:
    if path and not Path(path).exists():
        raise ValueError("配置文件不存在：%s" % path)
    path = Path(path) if path else home() / "config.json"
    override = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    cfg = merge(DEFAULT, override)
    regime = override.get("regime")
    if isinstance(regime, dict) and "type" in regime:
        cfg["regime"] = regime  # 换了条件就整个替换，不和默认参数混在一起
    return validate(cfg)
