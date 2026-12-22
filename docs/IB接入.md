# 接入 Interactive Brokers

状态：**实验性，未联调**。代码在 `qos/broker/ib.py`。

1. 开 IB 账户，在账户管理里启用 Paper Trading（模拟账户号以 `DU` 开头）。
2. 安装 IB Gateway，用模拟账户登录；API 设置里开启 socket，端口 4002，只允许本机，取消 Read-Only API。
3. 安装 Python 3.10+，然后 `pip install -e ".[ib]"`。
4. `python3 -m qos plan --broker ib`，看清楚后 `python3 -m qos approve <编号>`。

保护措施：默认拒绝非 `DU` 账户；买单和止损单一起发到券商；下单要手动输入 `yes`；一个计划只能提交一次。提交中途出错时计划停在 `submitting`，到 IB 里核对后重新 `plan`。

实盘（`ib.allow_live: true`）之前：路线图“实盘前”全部做完，并且模拟盘至少跑满 3 个月。
