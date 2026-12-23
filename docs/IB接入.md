# 接入 Interactive Brokers

状态：**实验性，未联调**（下面的行为只用假券商对象测过）。代码在 `qos/broker/ib.py`。

1. 开 IB 账户，在账户管理里启用 Paper Trading（模拟账户号以 `DU` 开头）。
2. 安装 IB Gateway，用模拟账户登录；API 设置里开启 socket，端口 4002，只允许本机，取消 Read-Only API。
3. 安装 Python 3.10+，然后 `pip install -e ".[ib]"`。
4. `python3 -m qos plan --broker ib`，看清楚后 `python3 -m qos approve <编号>`。

保护措施：默认拒绝非 `DU` 账户；买单和止损单一起发到券商；下单要手动输入 `yes`；一个计划只能提交一次。提交中途出错时计划停在 `submitting`，到 IB 里核对后重新 `plan`。

- 卖出和补止损前先查实际持仓：止损已成交就跳过，不会卖成空头。
- 止损单股数和持仓对不上（部分成交、手动交易）时，`plan` 会给出重挂动作；重挂会先撤掉没成交完的买单。
- `halt --broker ib` 只撤买单。撤部分成交的父单可能连带撤掉止损，命令会列出缺止损的持仓，要马上 `plan --broker ib`。
- `review --broker ib` 用每次连接时攒下的成交复盘；券商只保留最近几天，至少每周连一次。
- 只能改、撤同一个 `client_id` 下的订单。

联调时至少走一遍：下单、止损单触发、部分成交、Gateway 重启后重连、急停撤单。

实盘（`ib.allow_live: true`）之前：路线图“实盘前”全部做完，并且模拟盘至少跑满 3 个月。
