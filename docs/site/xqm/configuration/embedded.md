# 嵌入 miniQMT

不单独启动进程，由 miniQMT `main.py` 自动启动并管理 XtQuantManager。

## 修改 config.py

```python
ENABLE_XTQUANT_MANAGER = True        # 开启
XTQUANT_MANAGER_URL = "http://127.0.0.1:8888"
XTQUANT_MANAGER_TOKEN = ""           # 可选
```

## 工作原理

启动 `python main.py` 后，系统自动：

1. 在后台线程启动 HTTP 服务（127.0.0.1:8888）
2. 从 `account_config.json` 注册账号
3. 所有 xtquant 调用透明路由到 HTTP

```
ENABLE_XTQUANT_MANAGER = False   →   直接调用 easy_qmt_trader / xtquant.xtdata
ENABLE_XTQUANT_MANAGER = True    →   通过 XtQuantClient / XtDataAdapter HTTP 代理
```

!!! note "零代码改动"
    切换此开关后，miniQMT 业务代码（strategy.py、position_manager.py 等）无需任何修改，接口行为与直连模式完全一致。

## 已知差异

| 功能 | `= False`（直连） | `= True`（HTTP 代理） |
|------|------|------|
| `register_trade_callback` | 正常触发 | IPC 账号通过 HTTP 轮询触发真实分笔回报 |
| `_on_trade_callback` | 实时触发 | IPC 账号按回报轮询间隔触发 |
| `pending_orders` 同步 | 实时 | 下次持仓轮询（约 3 秒）自动同步 |

核心交易功能不受影响。


## 文件 IPC 账号

内嵌启动会透传 account_config.json 的 backend 和 ipc_root 字段；IPC 账号可省略 qmt_path。
客户端保持 ENABLE_XTQUANT_MANAGER=true；不要同时开启主程序的文件 IPC 开关。
内嵌网关只提供交易与查询，由主程序负责策略；网关自身的自动止盈止损关闭。
配置和恢复说明见 [大 QMT 文件 IPC 接入](../guides/file-ipc.md)。
