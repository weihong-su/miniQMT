# 与 miniQMT 集成

## 切换方式

在 `.env` 中启用 HTTP 代理，修改后重启 miniQMT，无需改动业务代码：

```dotenv
ENABLE_XTQUANT_MANAGER=true
XTQUANT_MANAGER_URL=http://127.0.0.1:8888
```

系统环境变量优先于 `.env`，未设置时使用 `config.py` 中的默认值 `False`。此开关与 IPC/RPC 交易后端互斥；仅使用 web2.0 页面不需要开启。客户端令牌依次读取 `XTQUANT_MANAGER_TOKEN`、`XQM_API_TOKEN`、`QMT_API_TOKEN` 环境变量。

## 行为对比

| 功能 | `= False`（直连） | `= True`（HTTP 代理） |
|------|------|------|
| 交易接口 | 直接调用 `easy_qmt_trader` | 通过 `XtQuantClient` HTTP |
| 行情接口 | 直接调用 `xtquant.xtdata` | 通过 `XtDataAdapter` HTTP |
| 服务启动 | 无额外进程 | 自动启动 HTTP 服务 |
| `register_trade_callback` | 实时触发 | IPC 账号通过 HTTP 轮询投递真实分笔；原生账号保留既有行为 |
| `pending_orders` 同步 | 实时 | 约 3 秒后持仓轮询更新 |

`ENABLE_XTQUANT_MANAGER=True` 时，miniQMT 主程序会在模块初始化前尝试启动本机 `:8888` HTTP 网关，并让 `position_manager` 使用 `XtQuantClient`、`data_manager` 使用 `XtDataAdapter`。通过启动器选择 web2.0 模式时，由 xtquant_manager 托管 web2.0 静态文件和兼容 API；主进程仍启动仅绑定 `127.0.0.1` 的 Flask，供网关反向读取运行时开关。只有该账号的 Flask 端口已被占用时，启动器才为子进程设置 `QMT_NO_FLASK=1` 跳过 Flask，避免端口冲突。端口占用不保证已有服务可用；网关无法读取 Flask 时将相关开关显示为“未知”。

!!! note "网关模式不是完整 Flask 替代"
    xtquant_manager 提供 `/api/status`、`/api/positions`、`/api/trade-records`、`/api/grid/sessions` 等 Flask 兼容读端点，便于 web2.0 多账号监控；配置保存、自动操作总开关、模拟买入、初始化持仓、网格启停等仍需 Flask 直连模式。

## 适用场景

| 场景 | 推荐设置 |
|------|---------|
| 单机开发/测试，一个账号 | `False`（直连，最简单） |
| 需要 HTTP 接口供外部调用 | `True` |
| 多账号，策略需要同时访问多个账号 | `True` |
| 分析机/监控机分离 | `True` |

## 透明兼容性

`XtQuantClient` 的方法签名与 `easy_qmt_trader` 完全一致，`XtDataAdapter` 的方法签名与 `xtquant.xtdata` 完全一致，因此 `strategy.py`、`position_manager.py` 等业务代码无需任何改动，切换透明。
