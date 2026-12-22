# quant-os · 个人量化操作系统

只在合适的时机买排名最靠前的股票，卖出和止损按规则执行。面向个人、中低频（周线/月线）、美股、只做多。

> 这是工具，不是投资建议。回测收益不代表将来收益。下单风险自负。

## 能做什么

| 模块 | 内容 |
|---|---|
| 筛选器 | 营收、利润、PE、增长、净利率、ROE、动量、成交额等硬条件 + 加权排名 |
| 策略 | 周线/月线的 EMA 交叉、均线、突破；大盘过滤；新条件几行代码即可加入 |
| 风控纪律 | 按风险算仓位、止损、移动止损、不追高、回撤熔断、止损后冷却 |
| 回测 | 与实盘计划走同一套代码；财报按申报日取数，不偷看未来 |
| 复盘 | 胜率、盈亏比、R 倍数、没执行的计划及原因、逐笔笔记 |
| 交易 | 内置模拟盘；IB 适配器（实验性）。系统出单，你确认后才下 |

## 三分钟上手

只需要 Python 3.9+，没有第三方依赖。

```bash
git clone https://github.com/MoonIronStar/quant-os.git && cd quant-os
```

```bash
python3 -m qos demo      # 离线演示（合成数据）
```

用真实数据：

```bash
python3 -m qos init                          # 生成 ~/.quant-os/config.json，在里面改你的股票池和规则
export QOS_SEC_CONTACT="你的邮箱"             # SEC 要求自动访问留联系方式，只发给 SEC
python3 -m qos update                        # 行情（Yahoo）+ 财报（SEC）
python3 -m qos screen                        # 现在哪些最值得看
python3 -m qos backtest --start 2018-01-01   # 这套规则过去表现如何
```

## 每周例行（建议周末做）

```bash
python3 -m qos update
python3 -m qos plan               # 出买卖清单（默认模拟盘）
python3 -m qos approve 1          # 看清楚后输入 yes；不做就用 skip 并写原因
python3 -m qos review             # 复盘
```

止损是日线级别的事：模拟盘在下次 `plan` 时按每天的最低价补算；实盘的止损单挂在券商端。

## 隐私

仓库是公开的。你的策略参数、持仓、成交记录都在 `~/.quant-os/`，不在仓库里。不要提交账户号、密钥、邮箱。

## 文档

- [交易纪律](docs/纪律.md) · [架构与字段](docs/架构.md) · [路线图](docs/路线图.md) · [接入 IB](docs/IB接入.md)

## 已知局限

- 默认的 EMA3/EMA5 周线规则只是示例。写这个版本时用默认 20 只股票跑近 10 年，年化明显落后于 SPY，而且股票池还带幸存者偏差。**先验证，再相信。**
- 部分公司（如 V）按股份类别申报每股收益，算不出 PE，会被 PE 条件排除。
- 模拟盘不计分红。复盘只覆盖模拟盘。
- IB 适配器还没有对真实 Gateway 联调过。
