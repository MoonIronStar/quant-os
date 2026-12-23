"""跑完提醒一下。只发一行字；默认不带股票代码，免得持仓进第三方服务。"""
import subprocess
import urllib.request


def message(actions, halted=False, problem="", detail=False):
    if problem:
        return "quant-os 出错，没出计划：%s" % (problem if detail else "到电脑上看")
    buys = [a["symbol"] for a in actions if a["side"] == "BUY"]
    sells = [a["symbol"] for a in actions if a["side"] == "SELL"]
    stops = [a["symbol"] for a in actions if a["side"] == "STOP"]
    parts = []
    for label, symbols in (("买", buys), ("卖", sells), ("调止损", stops)):
        if symbols:
            parts.append("%s %d（%s）" % (label, len(symbols), " ".join(symbols)) if detail
                         else "%s %d" % (label, len(symbols)))
    text = "quant-os 周计划：" + ("，".join(parts) if parts else "什么都不做")
    return text + ("（急停中）" if halted else "")


def send(cfg, text):
    """返回失败原因的列表；提醒失败不该让例行任务本身失败。"""
    errors = []
    if cfg.get("url"):
        try:
            req = urllib.request.Request(cfg["url"], data=text.encode("utf-8"),
                                         headers={"User-Agent": "quant-os"})
            urllib.request.urlopen(req, timeout=20).close()
        except (OSError, ValueError) as exc:
            errors.append("url：%s" % exc)
    if cfg.get("command"):
        try:
            subprocess.run(list(cfg["command"]) + [text], check=True, timeout=30)
        except (OSError, subprocess.SubprocessError) as exc:
            errors.append("command：%s" % exc)
    return errors
