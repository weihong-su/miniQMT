# 大 QMT 文件 IPC

miniQMT 使用账号独立的 JSON 目录，与大 QMT 内置策略交换账户、行情、委托及成交。具备原生接口时，大 QMT 在模型交易主线程调用 `get_trade_detail_data`、`passorder`、`cancel` 和行情上下文，交易与行情不要求恢复 miniQMT 的 xttrader 直连权限。

也可通过 [XtQuantManager 文件 IPC 接入](../xqm/guides/file-ipc.md) 使用 HTTP 网关统一管理：客户端选择 HTTP，网关账号配置 backend=ipc。

## 能力与适用范围

| 项目 | 当前实现 |
| --- | --- |
| 账户与持仓 | 原生 ACCOUNT / POSITION 快照，保留真实可卖数量 |
| 实时行情 | `ContextInfo` 报价导出到 `quotes.json`，分别校验导出时间与单股来源时间 |
| 下单 / 撤单 | 文件指令驱动原生接口，按委托与真实分笔回执确认 |
| 多账号 | 每账号独立目录及账号校验 |
| 历史日线 | miniQMT 统一历史源策略；IPC 行情适配器不提供原生历史下载 |
| 延迟 | 文件轮询，适合中低频；不作为 tick 级交易通道 |

原生账户接口不存在时仍保留 xttrader 快照兼容路径；有原生接口但查询失败时保留上一份文件，并在生产端诊断中记录失败，不能把失败导出当成空仓。

## 部署与更新

1. 在大 QMT 内置编辑器加载仓库的 [QMT_trade_executor.py](https://github.com/weihong-su/miniQMT/blob/main/qmt-trader/QMT_trade_executor.py)，使用模型交易入口运行。
2. 两端设置相同 IPC 根目录和账号。策略端创建账号 `config.json`；非默认根目录须同时配置生产端的 `QMT_IPC_ROOT`。
3. miniQMT 开启 `ENABLE_QMT_IPC_FALLBACK=true`，关闭另外两个可选交易后端。完整参数见 [配置参考](configuration.md)。
4. 先核对心跳、账户、报价和生产端诊断，再确认 Web 中的总开关、策略分开关和会话状态。需要验证订单行为时使用 [隔离模拟回归](testing.md)。
5. 更新 Python 后端后重启相应进程，核对启动日志的 `code_id`。仅修改 miniQMT 启动时序时，无需重新部署未变动的大 QMT 脚本；完整通道升级需保证两端版本兼容。

模型交易中的原生查询、行情和交易接口必须在大 QMT 主线程执行。脚本通过前台循环保持轮询；独立心跳线程只负责保活，不能代替主线程或伪造导出成功时间。不要选择外部本地 Python 运行，否则可能缺少注入接口。

## 目录与诊断文件

```text
C:\QuantIPC\
  TEST_ACCOUNT\
    config.json
    status\
      heartbeat.json
      account.json
      quotes.json
      producer.json
      subscriptions.json
      activity_YYYY-MM-DD.json
    orders\
      pending\
      processing\
      done\
      done_archive\
      claims\
    cancel\
```

| 文件 | 核对内容 |
| --- | --- |
| `heartbeat.json` | 生产端是否持续保活 |
| `account.json` | 账号、来源时间、资产字段、持仓与可卖量 |
| `quotes.json` | 文件导出时间，以及各股原始 `time` / `timetag`、价格和盘口 |
| `producer.json` | 版本、PID、启动时间、最后主循环时点、各导出任务的尝试 / 成功时间及错误 |
| `subscriptions.json` | miniQMT 请求导出的证券列表 |
| `activity_YYYY-MM-DD.json` | 模型交易主线程采集的全账户当日真实成交；按日保留，可包含客户端手工单 |

`config.json` 至少包含账号与类型；`qmt_path` 用于兼容路径。示例：

```json
{
  "account_id": "TEST_ACCOUNT",
  "account_type": "STOCK",
  "qmt_path": "C:/QMT/userdata_mini",
  "ipc_secret": ""
}
```

`QMT_IPC_SECRET` 非空时由两端校验订单共享密钥；凭据通过本地环境配置，不提交到仓库。

## 快照与资产口径

原生快照的 `source` 为 `vba`，兼容路径为 `xttrader`。`volume<=0` 的残留持仓行会被过滤；原生持仓缺少有效可卖量、账号不符或只返回部分可解析数据时，不发布一份不完整的新持仓组合。行情价缺失而市值存在时，可由市值 / 股数得到持仓参考价，仍需与报价文件的来源时间分开判断。

```json
{
  "timestamp": "2026-11-27 10:00:00",
  "account_id": "TEST_ACCOUNT",
  "source": "vba",
  "total_asset": 100000.0,
  "available": 45000.0,
  "frozen": 5000.0,
  "market_value": 50000.0,
  "positions": [
    {
      "stock": "000001",
      "volume": 5000,
      "available": 4000,
      "cost": 9.5,
      "market_price": 10.0,
      "market_value": 50000.0,
      "name": "示例股票"
    }
  ]
}
```

资产核对公式为 `total_asset - available - frozen - market_value`。普通估值时点差只告警，不断连、不关闭全局自动操作，不用差额反推可用现金。字段无效或整份快照不可用时保留旧证据并标记状态，不能用零金额冒充刷新成功。

生产端原生路径在总资产缺失或非正时保留“可用 + 冻结 + 持仓市值”的兼容合成；旧 xttrader 兼容路径仍有自身兜底。合成读数不等同于财务校验通过，应结合 `source`、资产差额及 `openValidation` 核对。

## 时效与就绪

| miniQMT 配置 | 默认值 | 含义 |
| --- | ---: | --- |
| `QMT_IPC_HEARTBEAT_MAX_AGE` | 10 秒 | 心跳年龄上限 |
| `QMT_IPC_SNAPSHOT_MAX_AGE_SECONDS` | 90 秒 | 账户来源时间上限 |
| `QMT_IPC_QUOTE_MAX_AGE_SECONDS` | 15 秒 | 连续交易时段单股报价来源时间上限 |
| `QMT_IPC_TIMESTAMP_FUTURE_TOLERANCE_SECONDS` | 5 秒 | 允许的未来时钟偏差 |
| `QMT_IPC_READ_RETRIES` | 5 | 瞬态共享 / 访问冲突的额外读取次数（线性退避 `delay × (attempt + 1)`，总窗口约 300ms） |
| `QMT_IPC_READ_RETRY_DELAY_SECONDS` | 0.02 秒 | 额外读取退避基数 |
| `QMT_IPC_SESSION_TRANSITION_GRACE_SECONDS` | 10 秒 | 开盘 / 午盘切换过渡期：仍拒绝旧报价，但不计通道失败、日志降级 |
| `PREMARKET_IPC_OPEN_SNAPSHOT_WAIT_SECONDS` | 35 秒 | 初步等待 `>=09:25` 账户快照的上限；其后财务复核继续使用完整盘前窗口 |
| `PREMARKET_OPEN_STABLE_SAMPLES` | 2 份 | 开盘基准所需不同源时间的连续合格财务观测数 |
| `PREMARKET_IPC_OPEN_SNAPSHOT_POLL_SECONDS` | 2 秒 | 等待集合竞价后账户快照的轮询间隔 |
| `QMT_IPC_RECONNECT_MAX_INTERVAL_SECONDS` | 300 秒 | 完整重连失败的退避上限 |
| `QMT_IPC_HEALTH_PROBE_INTERVAL_SECONDS` | 5 秒 | 独立恢复探测间隔 |

消费端重试成功后仍重新校验账号、格式和来源时间；解析错误与错误账号不会被当成临时冲突放行。单轮就绪诊断复用已读取快照，不用长期缓存制造新鲜时间。

生产端 `QMT_trade_executor.py` 对同一账号连续快照失败（默认 `QMT_IPC_SNAPSHOT_FAIL_BACKOFF_THRESHOLD=3` 次）自动进入退避冷却（默认 `QMT_IPC_SNAPSHOT_FAIL_BACKOFF_SEC=300` 秒），并缓存首次成功的 VBA 大小写查询形态，防止未登录/失效账号在 QMT 主线程反复阻塞；恢复成功后自动清零计数。

`GET /api/connection/status` 的 `ipc` 分别返回 `heartbeat`、`account`、`quotes.stocks`、`producer`、`ready` 与 `trading_ready`。后两者含义不同：

- `ready`：当前时段的数据链路具备就绪证据，仍需查看单股诊断。
- `trading_ready`：连续交易时段内，配置股票池的报价可用于交易判断。
- 午休、收盘允许 `ready=true` 且 `trading_ready=false`，并标注参考行情。
- 新心跳或新文件时间不能替代账户及单股来源时间；来源停留超过 15 秒的报价仍会在交易时段被拒绝。
- 当 `quotes.json` 文件本身新鲜、仅单股源时间静默（冷门股无成交/盘口不动）时，仍严格跳过信号检测，但不计入 `QMT_IPC` 通道健康失败扣分、监控日志降为 `DEBUG`，同时在 `/api/market/health` 的 `stale_quotes` 与心跳独立「单股停顿」行中累计真实拦截次数和最大停顿年龄；`snapshot_unavailable` 等通道/文件故障继续保持 `WARNING` 并计入失败评分。

### 订单查询兼容与关联诊断（2026.12.28.1）

原生订单与成交查询沿用账户快照已经验证的大小写方式，优先复用成功参数；空结果、不可用或异常时尝试另一种写法。两种写法都没有数据时保留未知委托，不据此生成撤单终态，也不重发。

生产端 `producer.json` 的 `exports.orders` 记录订单查询的尝试、成功时间和异常。查询成功但没有唯一柜台关联时，`processing` 中的 `native.match_diagnostic` 按现有日志间隔记录订单数、匹配数及标记、账号、证券、方向、数量的匹配计数，并输出 `native match pending`。这些计数用于定位条件，不代替完整身份核验；没有唯一关联时不发柜台撤单。

更新 `QMT_trade_executor.py` 后，需要在大 QMT 模型交易编辑器中替换、保存编译并重新启动执行器；只重启 miniQMT 或只更新磁盘文件不会更新另一个进程中的脚本。以 `producer.json.version=2026.12.31.1` 和新的启动时间确认加载，保留现有数据库、processing、claims、撤单文件及回执，让新脚本继续对账旧委托；仅在唯一柜台关联后处理已有撤单请求，未知提交不重发。

## 回执、启动与跨日恢复

异步下单原子发布指令后返回本地委托号，成交由后续回执确认。同步等待超时时保留已知委托号并提交追撤，避免上层重复下单；返回撤单已提交不等于撤单已完成，应继续核对终态。

`filled`、`partial`、`partial_cancelled` 按真实成交编号推送分笔；部分成交继续跟踪，撤单后仅处理未成交余量。`rejected` / `cancelled` 不被当作成交。

启动顺序为：完整初始化 PositionManager 状态与锁 → 连接与注册回调 → 启动同步线程。后台回报获取全局管理器或执行器时等待完整实例；没有注册消费者或投递抛出异常时，不提前确认回执已成功处理。

持仓与订单查询合并在途文件和已完成回执。成交对账按实际成交日、账号、委托、证券和方向隔离；网格聚合与分笔核对 `fill_ids`，历史补录不能删除今日同号占位。诊断及账本详见 [交割单数据管道](settlement-export.md)。

买入风控接受同账号、同交易日的可信开盘数量基准：保留原 `memory_db` 口径，`qmt_ipc` 需同时通过开盘财务复核；陈旧、模拟或未知来源不作为实盘基准。完整已验证快照中未持有的股票按开盘零数量核对。今日已成但持仓尚未同步的数量仍计入敞口，单股全持仓及所有未终结委托继续占用额度。

委托查询保留跨日回执，并透传原生“成交明细”。风险核对按分笔真实日期计算今日增量：昨日已终结成交不重复计入，昨日提交但今日成交的部分仍计入；跨日成交缺少日期、分笔数量不一致或同号活跃委托无法消歧时拒绝新增买入。未知提交不随时间自动释放，不通过删除回执恢复交易。同一风控拒绝原因按现有日志节流间隔汇总，原因变化或重新通过检查后恢复即时记录。

`stale_quotes` 保留进程累计 `reject_count`，另报 `stats_date`、`today_reject_count`、`today_max_age_seconds`、`active` 和 `recovered_at`；有效 IPC 实时报价更新最近恢复状态，参考行情或其他来源成功不冒充 IPC 恢复。心跳分别显示累计、今日次数、今日最大源年龄和最近状态。重启后统计重新开始，不把计数解释为漏单数量或连续停顿时长。

## 历史与 Web 展示

IPC 行情适配器不调用本地 xtdata 历史下载。标准历史链为 Tushare → Mootdx；指数分别使用 `index_daily` 与指数接口，股票和基金使用对应接口。日线截至最近已完成交易日。

账户 `fresh/stale/unavailable`、实时/参考报价、开盘财务 `valid/pending_review` 和历史缓存分别显示。指数历史刷新失败但缓存足量时标记原日期；缺少必需日线时不给出新的 MACD 建议。字段见 [Web API](web-api.md)，界面见 [Web 前端](web-frontend.md)。

## 排障顺序

1. 对照两端账号、根目录、主进程 PID、`code_id` 与 `producer.version`，确认运行的是本次代码。
2. 查看心跳，再看生产端 `last_main_tick_at` 和账户 / 报价的 `last_success_at`，定位主循环停顿或导出失败。
3. 查看账户来源时间和数量字段；只凭空持仓、零金额或新文件时间不能判断清仓、断连或恢复。
4. 查看各股报价来源时间及拒绝原因；不通过放宽时效阈值消除来源停顿。冷门股单股静默可在心跳「单股停顿」行与 `/api/market/health` 的 `stale_quotes` 中核对。
5. 若生产端日志持续报 `account query returned another account`，先在大 QMT 中彻底停止模型交易，核对模型绑定的实盘资金账号与 `config.json` 的 `account_id` 一致后再重新编译、保存并启动。
6. 查看 pending / processing / done 和撤单终态；未知提交先核对券商与回执，不手写第二笔相同指令。
7. 如果旧版本出现缺少 `pending_orders_lock` / `callback_refresh_lock` 的启动错误，更新 miniQMT 的启动时序修正后，在维护窗口重启核对。

## 外部成交与清仓库存核对（2026.12.31.1）

模型交易主线程每轮独立查询全账户当日 DEAL 并导出按日成交文件，即使 processing 为空也采集。客户端合并真实分笔与本机回执，保留成交号字符串，并用账号、日期、证券及方向隔离；已归档的本机回执仍用于识别原委托，避免再记为 external。旧执行器没有此文件时仍兼容本机回执查询，但无法仅靠本机回执覆盖客户端外部单。

持仓首次同步、同股数量增加/减少、清仓及每60秒周期均触发幂等成交补记。快照过期、账号错误或明细冲突不会被当作“没有成交”。必须同时部署 miniQMT 后端和大QMT执行器，以新的 producer 版本和启动时间验收；仅重启 miniQMT 不会更新模型交易脚本。

连续空仓确认并且网格委托已终结后，position_cleared 会话的残留网格库存会生成 grid_inventory_exits 退出凭据；停止状态、凭据和库存核销在同一事务提交。重建会按时间重放退出事件，避免旧批次复活。该动作不伪造卖出价、成交号、时间或费用，保留原买入批次，真实盈亏标记为 pending_external_reconciliation，Web显示“待对账”。

历史停止会话可使用 `python scripts/repair_external_grid_inventory.py --help` 查看维护参数。默认只读预演；必须给出目标数据库、账号、会话号、残留数量及证据，校验账号、停止原因、当前空仓及收盘快照。显式加 --apply 才写入，并先生成SQLite一致性备份。真实卖出流水和费用仍须使用券商原始成交或交割单补齐，不能以现金差额推算；已有交割单导入工具不会自动新增完全缺失的成交。
