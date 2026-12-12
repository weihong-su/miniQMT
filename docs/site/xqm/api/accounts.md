# 账号管理

## 注册账号

```http
POST /api/v1/accounts
Content-Type: application/json
X-API-Token: <token>
```

**请求体：**

| 字段 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `account_id` | string | 是 | QMT 交易账号 |
| `backend` | string | 否 | `xttrader`（默认）或 `ipc` |
| `ipc_root` | string | 否 | 文件 IPC 根目录，省略时使用服务端配置 |
| `qmt_path` | string | 原生后端必填 | IPC 后端可省略 |
| `account_type` | string | 否 | `STOCK`（默认）/ `FUTURE` |
| `call_timeout` | float | 否 | 单次调用超时，默认 `3.0`s |
| `reconnect_interval` | float | 否 | 重连等待起点，默认 `60.0`s |
| `max_reconnect_attempts` | int | 否 | 最大退避次数，默认 `5` |

```json
{
  "account_id": "55009640",
  "qmt_path": "C:/QMT/userdata_mini",
  "account_type": "STOCK",
  "call_timeout": 3.0,
  "reconnect_interval": 60.0,
  "max_reconnect_attempts": 5
}
```

**响应（HTTP 201）：**

```json
{
  "success": true,
  "data": {
    "account_id": "55009640",
    "connected": true,
    "message": "注册成功"
  }
}
```

!!! note "幂等行为"
    同后端重新注册返回 `201`，`connected` 反映当前账号连接状态。存在在途/未知请求时，切换后端或 IPC 目录返回 `409`；注册成功不代表柜台已就绪。

---

## 注销账号

```http
DELETE /api/v1/accounts/{account_id}
X-API-Token: <token>
```

**响应（HTTP 200）：**

```json
{"success": true, "data": {"account_id": "55009640"}}
```

账号不存在时返回 `404`。

---

## 列出所有账号

```http
GET /api/v1/accounts
X-API-Token: <token>
```

**响应：**

```json
{
  "success": true,
  "data": {
    "accounts": ["55009640", "55009641"]
  }
}
```

---

## 账号状态

```http
GET /api/v1/accounts/{account_id}/status
X-API-Token: <token>
```

**响应：**

```json
{
  "success": true,
  "data": {
    "account_id": "55009640",
    "connected": true,
    "reconnecting": false,
    "reconnect_attempts": 0,
    "last_ping_ok_time": 1775550307.58,
    "connected_at": 1775550307.58,
    "xtdata_available": true,
    "xttrader_available": true
  }
}
```

| 字段 | 说明 |
|------|------|
| `backend` | 账号后端：xttrader 或 ipc |
| `connected` | 账号是否就绪；IPC 检查心跳与有效账户快照 |
| `readiness` | IPC 心跳、账户、行情与生产端诊断 |
| `ready` / `trading_ready` | 文件就绪与所观察报价的可交易状态；自动策略仍核验单股时间 |
| `capabilities` | 历史、证券详情、请求台账等能力 |
| `reconnecting` | 是否正在重连中 |
| `reconnect_attempts` | 当前累计重连次数 |
| `last_ping_ok_time` | 上次 ping 成功的 Unix 时间戳 |
| `xtdata_available` | xtdata 行情接口是否可用 |
| `xttrader_available` | xttrader 交易接口是否可用 |
