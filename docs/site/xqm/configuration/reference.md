# 全量参数参考

## xtquant_manager_config.json 完整字段

`api_token` 可留空；服务启动时会先读取环境变量，优先级为 `XQM_API_TOKEN > QMT_API_TOKEN > xtquant_manager_config.json/api_token`。生产建议不要把真实 Token 写进 JSON 明文配置。

```json
{
  "host": "127.0.0.1",
  "port": 8888,
  "api_token": "",
  "allowed_ips": [],
  "rate_limit": 60,
  "enable_hmac": false,
  "hmac_secret": "",
  "trust_proxy": false,
  "ssl_certfile": "",
  "ssl_keyfile": "",
  "health_check_interval": 30.0,
  "reconnect_cooldown": 60.0,
  "watchdog_interval": 10.0,
  "watchdog_restart_cooldown": 30.0,
  "heartbeat_interval": 1800.0,
  "enable_stop_profit": true,
  "stop_loss_ratio": -0.075,
  "initial_take_profit_ratio": 0.06,
  "initial_take_profit_pullback_ratio": 0.005,
  "initial_take_profit_sell_ratio": 0.6,
  "stop_profit_interval": 3.0,
  "stop_profit_dedup_seconds": 60.0
}
```

## account_config.json 账号字段示例

```json
{
  "accounts": [
    {
      "account_id": "必填",
      "qmt_path": "必填",
      "account_type": "STOCK",
      "call_timeout": 3.0,
      "connect_timeout": 30.0,
      "reconnect_base_wait": 60.0,
      "max_reconnect_attempts": 5,
      "ping_stock": "000001.SZ",
      "session_id": null
    }
  ]
}
```

!!! note "策略负责方"
    独立服务会透传下述止盈止损开关和参数。主程序内嵌启动网关时，由主程序负责策略，网关自动止盈止损关闭，避免两个策略引擎同时为同一账号卖出。首次验证 IPC 建议在网关配置中设置 `enable_stop_profit=false`。

## 服务级参数

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `host` | str | `"127.0.0.1"` | 监听地址，局域网访问改为实际 IP |
| `port` | int | `8888` | 监听端口 |
| `api_token` | str | `""` | API Token 的 JSON 兜底值；实际优先级为 `XQM_API_TOKEN > QMT_API_TOKEN > JSON api_token`。空字符串时仅本机可访问（非本机一律拒绝）；对外提供服务必须配置 |
| `allowed_ips` | list | `[]` | IP 白名单（支持 CIDR），空列表不限制 |
| `rate_limit` | int | `60` | 每分钟请求次数上限（按 IP 统计） |
| `enable_hmac` | bool | `false` | 启用 HMAC 请求签名验证 |
| `hmac_secret` | str | `""` | HMAC 密钥（`enable_hmac=true` 时必填） |
| `trust_proxy` | bool | `false` | 是否信任 `X-Forwarded-For` 判定来源 IP。默认 `false`：该头可被伪造以冒充本机绕过 Token/IP 白名单/限流。仅当网关位于受信任反向代理之后、且端口无法被绕过直连时才置 `true` |
| `ssl_certfile` | str | `""` | TLS 证书路径，空字符串使用 HTTP |
| `ssl_keyfile` | str | `""` | TLS 私钥路径 |
| `health_check_interval` | float | `30.0` | HealthMonitor 轮询间隔（秒） |
| `reconnect_cooldown` | float | `60.0` | 重连最小冷却时间（秒） |
| `watchdog_interval` | float | `10.0` | 服务线程存活检查间隔（秒） |
| `watchdog_restart_cooldown` | float | `30.0` | 看门狗重启冷却（秒） |
| `heartbeat_interval` | float | `1800.0` | 心跳日志间隔（秒） |
| `enable_stop_profit` | bool | `true` | 启动时透传，`false` 时不启动网关止盈止损线程 |
| `stop_loss_ratio` | float | `-0.075` | 启动时透传；运行时可通过 `/api/v1/stop-profit/config` 更新 |
| `initial_take_profit_ratio` | float | `0.06` | 启动时透传；运行时可通过 `/api/v1/stop-profit/config` 更新 |
| `initial_take_profit_pullback_ratio` | float | `0.005` | 启动时透传；运行时可通过 `/api/v1/stop-profit/config` 更新 |
| `initial_take_profit_sell_ratio` | float | `0.6` | 启动时透传；运行时可通过 `/api/v1/stop-profit/config` 更新 |
| `stop_profit_interval` | float | `3.0` | 启动时透传；运行时字段名为 `monitor_interval` |
| `stop_profit_dedup_seconds` | float | `60.0` | 启动时透传；当前 `/api/v1/stop-profit/config` 未暴露该字段 |

## account_config.json 账号参数

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `account_id` | str | **必需** | QMT 交易账号 |
| `backend` | str | `"xttrader"` | `"xttrader"` 或 `"ipc"`，同一网关可按账号混用 |
| `ipc_root` | str\|null | `config.QMT_IPC_ROOT` | IPC 共享根目录，实际使用根目录下的账号子目录 |
| `qmt_path` | str | 原生后端必需 | `userdata_mini` 目录路径；IPC 后端可省略 |
| `account_type` | str | `"STOCK"` | `STOCK`（股票）/ `FUTURE`（期货） |
| `call_timeout` | float | `3.0` | 单次 API 调用超时（秒） |
| `connect_timeout` | float | `30.0` | xttrader 连接超时，超时后不挂起进程 |
| `reconnect_base_wait` | float | `60.0` | 指数退避起点（秒），每次翻倍直到 3600s |
| `max_reconnect_attempts` | int | `5` | 超过后停止退避，等待手动干预或 `on_disconnected` 重置 |
| `ping_stock` | str | `"000001.SZ"` | 健康探测用股票代码（ping 时查询此股票 tick） |
| `session_id` | int\|null | `null` | XtQuantTrader session id，null 时自动分配 |
