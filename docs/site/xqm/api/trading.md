# 交易操作

所有交易接口均需 `X-API-Token` 认证（本机无 Token 时可省略）。

## 下单

```http
POST /api/v1/accounts/{account_id}/orders
Content-Type: application/json
X-API-Token: <token>
```

**请求体：**

| 字段 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `stock_code` | string | 是 | 股票代码，如 `000001.SZ` |
| `order_type` | int | 是 | `23` = 限价买入，`24` = 限价卖出 |
| `order_volume` | int | 是 | 正整数股数，交易单位由标的规则和柜台校验；布尔与小数拒绝 |
| `price_type` | int | 否 | `11` = 限价（默认），`5` = 市价 |
| `price` | float | 是 | 限价单必须大于 0；市价单可填 0，不能为非有限数值 |
| `strategy_name` | string | 否 | 策略标识，记录到交易备注 |
| `order_remark` | string | 否 | 订单备注 |
| `request_id` | string | 否 | IPC 稳定请求标识；相同标识同参数返回原委托，异参返回 409 |

```json
{
  "stock_code": "000001.SZ",
  "order_type": 23,
  "order_volume": 100,
  "price_type": 11,
  "price": 10.50,
  "strategy_name": "grid",
  "order_remark": "网格第3层买入"
}
```

**响应（HTTP 201）：**

```json
{"success": true, "data": {"order_id": 2014314497}}
```

正委托号表示请求已提交，不能作为成交确认。确认失败时响应 success=false；已发布但结果未知时保留请求身份，通过下述 GET 只读核对。

## 查询原请求回执

```http
GET /api/v1/accounts/{account_id}/requests/{request_id}
X-API-Token: <token>
```

IPC 返回 request_id、order_id、status 与更新时间。reserved/published/unknown 不代表成交；真实终态来自柜台回报。未登记请求返回 404，原生后端不支持该接口时返回 501。
控制台可用 `miniqmt.bat xqm-request --account SIM_ACCOUNT --request-id ORIGINAL_REQUEST_ID` 核对；不要换标识重发未知委托。

---

## 撤单

```http
DELETE /api/v1/accounts/{account_id}/orders/{order_id}
X-API-Token: <token>
```

**响应：**

```json
{"success": true, "data": {"result": 0, "order_id": 2014314497}}
```

`result = 0` 表示撤单请求已提交（不代表已成功撤销，需查询委托确认状态）。

---

## 查询持仓

```http
GET /api/v1/accounts/{account_id}/positions
X-API-Token: <token>
```

**响应：**

```json
{
  "success": true,
  "data": {
    "positions": [
      {
        "资金账号": "55009640",
        "证券代码": "300057",
        "股票余额": 7400,
        "可用余额": 0,
        "成本价": 6.661,
        "市值": 49358.0,
        "冻结数量": 7400
      }
    ]
  }
}
```

真实新鲜空仓时 positions 为空数组；IPC 账户快照缺失、过期、账号不符或无法解析时返回 503/DATA_UNAVAILABLE，不能解释为空仓。

---

## 查询资产

```http
GET /api/v1/accounts/{account_id}/asset
X-API-Token: <token>
```

**响应：**

```json
{
  "success": true,
  "data": {
    "资金账户": "55009640",
    "可用金额": 0.0,
    "冻结金额": 0.0,
    "持仓市值": 49358.0,
    "总资产": 544607.71
  }
}
```

---

## 查询当日委托

```http
GET /api/v1/accounts/{account_id}/orders
X-API-Token: <token>
```

返回当日所有委托列表（包含已成交、已撤销、未成交）。

---

## 查询当日成交

```http
GET /api/v1/accounts/{account_id}/trades
X-API-Token: <token>
```

返回当日所有成交记录。
