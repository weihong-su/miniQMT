# 自动买入模块

`miniqmt_autobuy` 是独立进程模块，负责从外部候选池中筛选标的并复用 miniQMT 的 Web 买入 API 下单。它不直接改主程序持仓状态；买入完成后，后续持仓同步、止盈止损和网格接管仍由主程序负责。

---

## 工作流程

```text
候选池 SQLite
  -> 最近 N 个交易日多表并集
  -> 大盘指数门禁
  -> 已持仓/历史买入防重
  -> 洗牌后惰性条件检查
  -> POST /api/actions/execute_buy
  -> data/autobuy.db 记录复盘
```

### 关键设计

- **独立进程**：通过 `python -m autobuy.app` 运行，由 `miniqmt.bat` 菜单管理。
- **下单复用 Web API**：最终下单走目标账号 `web_server.py` 的 `/api/actions/execute_buy`，因此需要目标账号 Web 服务已启动。
- **大候选池惰性求值**：候选可能上百只，模块先洗牌，再逐只检查，达到 `max_buys_per_run` 后停止，避免无意义拉取全量行情。
- **防重安全优先**：如果 `/api/positions` 持仓查询失败，本轮不下单，避免重复买入。

---

## 启动与管理

```bash
miniqmt.bat
```

菜单入口：

| 菜单 | 功能 |
|------|------|
| `[j]` | 启动自动买入服务（实盘，会调用 Web API 下单） |
| `[v]` | 启动自动买入服务（模拟，只筛选和记录，不下单） |
| `[k]` | 停止自动买入服务 |
| `[l]` | 查看状态（`data/.autobuy_status.json`） |
| `[m]` | 查看日志（`logs/miniqmt_autobuy.log`） |

手动单次触发：

```bash
python -m autobuy.app --once --simulate
```

!!! warning "启动前检查"
    先启动目标账号主程序或 web1.0 Flask 服务。通过菜单 `[j]` / `[v]` 启动时，控制台会自动探测运行中账号的实际 Flask 端口并注入 `MINIQMT_AUTOBUY_BASE_URL`；直接运行模块时才需要确认 `[web].base_url`。`api_token` 留空时会回退到 `QMT_API_TOKEN` 环境变量或项目 `.env`。

---

## 尾盘选股与买入控制

通过 `miniqmt.bat` → **[2] 服务管理 → [w] 尾盘选股与买入控制**，
可以配置参数、预热缓存、模拟或实盘启动、停止、查看状态和日志。

配置页支持时点和窗口、Top-N、行业及账户持仓上限、严格／平衡公式、
共振范围、指数门禁、创业板／科创板权限、防重天数、线程数和超时。
默认值与校验规则集中在根 `config.py`，菜单保存到项目 `.env`，
环境变量优先；修改后需重启相关服务。

尾盘策略与原候选池复用自动买入进程，默认仍为原候选池策略。
首次启用前先预热；模拟启动和预热不提交买单。选择实盘启动后，
服务端仍会核对目标账号、实盘模式、自动操作和买入开关、信号有效期、
持仓与在途单，并复用已有执行器的资金预占。

```bat
miniqmt.bat sector-autobuy
miniqmt.bat sector-autobuy-start --simulate
miniqmt.bat sector-autobuy-prewarm
miniqmt.bat autobuy-stop
```

## 配置文件

配置文件位于 `autobuy/miniqmt_autobuy.cfg`，INI 格式，修改后需重启 autobuy 进程。

### Web 下单通道

| 参数 | 说明 |
|------|------|
| `base_url` | 目标账号 Web 服务地址，如 `http://127.0.0.1:5000` |
| `api_token` | 对应主程序环境变量 `QMT_API_TOKEN`，未启用鉴权时留空 |
| `timeout` | HTTP 请求超时秒数 |

### 候选池

| 参数 | 说明 |
|------|------|
| `db_path` | 外部候选池 SQLite 文件路径 |
| `tables` | 候选表名，多表并集，逗号分隔 |
| `code_column` / `date_column` | 股票代码列和日期列 |
| `latest_n_dates` | 每张表各自取运行日前最近 N 个交易日 |

候选代码支持 `sh.600025` / `sz.000626` 这类前缀格式，模块会转换为系统标准 `600025.SH` / `000626.SZ`。

### 筛选条件

| 条件 | 配置 |
|------|------|
| 大盘指数门禁 | 固定检查 `999999` / `399001` / `399005`，至少一个指数 MA5 向上才继续 |
| 换手率 | `enable_turnover_rate` / `min_turnover_rate` / `volume_unit_multiplier` |
| 近 N 日收盘量比 | `enable_recent_volume_ratio` / `recent_volume_ratio_days` / `min_recent_volume_ratio`，默认开启且要求每天都达标 |
| 盘中累计量比 | `enable_volume_ratio` / `min_volume_ratio`，因盘中分子与全天分母口径不对等，默认关闭 |
| 当日涨幅 | `enable_pct_change` / `min_pct_change`，默认关闭 |
| MA8 方向 | `enable_ma8_uptrend` |
| 现价相对 MA8 | `enable_price_below_ma8_ratio` / `max_price_to_ma8_ratio` |
| MA20 偏离区间 | `enable_price_to_ma20_range` / `min_price_to_ma20_deviation` / `max_price_to_ma20_deviation`，默认 `[-3%, +5%]` |
| 涨停/停牌 | `skip_limit_up` |
| 风险股 | `skip_st`，按证券名称前缀过滤 ST、*ST 和退市整理股 |

### 风控与调度

| 参数 | 说明 |
|------|------|
| `dedup_by_position` | 已持仓则跳过 |
| `dedup_window_days` | 最近 N 天买过则跳过；`0` = 当天，`-1` = 永久 |
| `max_buys_per_run` | 每次触发最多买入数量 |
| `simulation_mode` | 模拟运行；保留筛选、门禁、决策与状态记录，不发送真实买入请求 |
| `mode` | `daily` / `interval` / `both` |
| `daily_times` | 每日定点时间，逗号分隔（默认 `14:40`） |
| `interval_minutes` | 固定间隔分钟数 |
| `only_trade_time` | 仅真实交易时段触发，叠加 `config.is_market_hours()` 时段判定与交易日历节假日判定 |

### 交易日历

A 股法定节假日（春节、国庆等连休 5~9 天）不能按“周一至周五”判断，否则整个长假会被当成交易日全天误触发。

交易日判定由项目根目录的 `trade_calendar.py` 统一提供，主程序与 autobuy 共用同一份日历和同一套判定函数（`is_trading_day` / `is_trading_day_confident` / `recent_trading_dates` / `next_trading_day` / `previous_trading_day` / `trading_days_between`），各模块不再自行判断。

- 主程序启动时刷新共享日历；自动买入常驻服务通过只读行情子进程定期刷新 Tushare `trade_cal` 并写入 `data/trade_calendar.db`，判定时使用本地缓存。
- 候选池的“最近 N 个交易日”、`only_trade_time` 的节假日判定、`config.is_trade_time()` 的下单窗口、盘前同步的下次触发时间、日线补齐的结束日期、收盘快照的触发判定全部走这份日历。
- 取数失败或日期在缓存覆盖范围外时退化为“周一至周五”并打 WARNING；取数失败不写缓存，不会用近似值覆盖已有的权威日历。
- 缓存路径可用环境变量 `MINIQMT_TRADE_CALENDAR_DB` 覆盖。

---

## 复盘数据

运行数据写入项目根目录：

| 文件 | 说明 |
|------|------|
| `logs/miniqmt_autobuy.log` | 自动买入运行日志（含启动配置摘要与交易日历来源） |
| `data/.autobuy_status.json` | 最近一轮状态摘要，供菜单 `[l]` 读取 |
| `data/autobuy.db` | 买入历史与决策日志 |
| `data/trade_calendar.db` | 主程序与 autobuy 共用的交易日历缓存 |

`data/autobuy.db` 主要包含：

- `buy_history`：每次买入尝试、触发源、HTTP 状态、订单结果、金额。
- `decision_log`：实际检查过的标的及条件明细。由于采用惰性求值，未检查的候选不会写入该表。

---

## 端到端验证

1. 确认外部候选池 `chan.db` 路径、表名、列名正确。
2. 启动目标账号主程序，确认 `GET /api/positions` 可访问。
3. 运行 `python -m autobuy.app --once --simulate` 做单次安全验证。
4. 查看 `logs/miniqmt_autobuy.log`，确认大盘门禁、候选数量、通过数量和下单结果。
5. 查看 `data/autobuy.db`，复核 `buy_history` 与 `decision_log`。

---

## 常见注意事项

- 候选池数据量较大时，将 `latest_n_dates` 调小到 `1` 可以明显降低检查量。
- `volume_unit_multiplier` 默认按“手”转“股”处理；如果数据源成交量已是股，应改为 `1`。
- 科创板/创业板标的需要账户权限；无权限或最小交易单位不满足时由 QMT 拒单，模块只记录结果。
- 自动买入只负责“买入入口”，风险控制仍依赖主程序配置，如 `POSITION_UNIT`、止盈止损和最大持仓限制。

<a id="unattended-runtime"></a>

## 常驻运行与故障恢复

尾盘策略和原候选池共用一个常驻进程。应用自身持有跨进程锁，直接运行模块、控制台启动和手动预热也不能同时采集或交易。

- 尾盘缓存自动在交易日 08:50、13:40、15:40 检查并补齐；盘中预热在 14:20 前结束。
- 缓存带版本、参数签名、日期和 SHA256 校验；每完成 100 只股票保存检查点，当前快照损坏时尝试上一份完整快照。
- 日历定期刷新；失败保留已有权威缓存，状态显示降级。
- 行情采集在可终止的子进程执行；超时或停止时回收进程。子进程不接收交易 Token，也不负责下单。
- 服务每 30 秒发布心跳，每 30 分钟记录摘要；状态同时展示阶段、进度、下次任务、缓存日期、维护时间及最近错误。
- 提交前的临时故障最多重试 3 次，间隔 15、30、60 秒，仍须处于交易窗口且数据有效。
- 已提交或结果不明的请求不重发；结果不明时只读查询目标账号请求台账，有可靠委托关联才解除未知状态。

在 **[2] 服务管理 → [w] 尾盘选股与买入控制** 中新增：

| 选项 | 功能 |
| --- | --- |
| [5] | 保存人工停止意图，优雅退出；超时仅强制结束身份匹配的自有进程 |
| [6] | 查看心跳、阶段、模拟选中、委托提交、成交确认与待核对数量 |
| [8] | 启用恢复；优先计划任务，权限不足时使用当前用户登录启动项 |
| [9] | 停用恢复并移除对应任务或本项目启动项；服务当前启停状态不变 |
| [a] | 手动执行一次恢复核验 |

恢复在当前 Windows 用户登录后每分钟检查一次。任务计划权限不足时，安装当前用户的启动快捷方式并使用后台单实例恢复观察器；观察器日志独立写入 `logs/miniqmt_autobuy_recovery.log`，同样按 3 MiB、3 个备份轮转。心跳过期或活动阶段超过截止时间时，核对进程出生标识并按保存的目标地址、账号、模式和业务配置恢复；10 分钟内最多恢复 3 次。达到上限后需排查并手动启动。人工停止后不会自动拉起。

任务使用当前用户的交互式登录身份，不保存密码或交易 Token。重启后需要该用户登录，QMT 交易终端也需具备正常登录条件；本入口不代管 Windows 自动登录或券商终端登录。

```bat
miniqmt.bat autobuy-task --enable
miniqmt.bat autobuy-recover
miniqmt.bat autobuy-task
miniqmt.bat autobuy-stop
```

恢复使用的配置快照不包含 Token，凭据仍从当前配置文件或环境变量读取。修改业务参数后需停止并重新启动；恢复不会默默更换账号或模拟/实盘模式。自动请求需要同版 Flask 后端提供 autobuy 协议能力；旧后端不兼容时显示原因并停止该轮。

### 日志和数据库维护

业务日志与依赖日志分别为 `miniqmt_autobuy.log` 和 `miniqmt_autobuy_core.log`，每个文件 3 MiB，保留 3 个备份；合计预算约 24 MiB。控制台最多读取日志末尾 64 KiB。

每天 00:10 后非交易时段维护 `autobuy.db`，主程序与独立进程使用同一维护锁及日期标记。维护先备份，保留最近 7 份；决策、失败/模拟尝试保留 90 天，已完成执行摘要保留 180 天。真实成功和未知提交防重记录保留，不因日期到期自动清除。独立候选池行情库超过 256 MiB 时在空闲维护中回收，下次按需重建。

运行状态保存在 `data/.autobuy_status.json`；人工启停意图、冻结配置分别保存为 `.autobuy_control.json`、`.autobuy_profile.json`。停止后保留状态便于排查。根 `config.py` 的 `AUTOBUY_*` 参数集中定义资源预算、超时与保留策略；`AUTOBUY_ENABLE_AUTOMATIC_PREWARM=false` 可关闭自动预热。

“模拟选中”表示本地筛选结果；“委托提交”表示获得提交回执；“成交确认”仅依据可关联委托的完整成交数量展示。查询不到成交证据时不推断已成交。

### 独立窗口、状态与在线预热（2026-12-11）

从控制台启动候选池、尾盘服务或手动预热，均打开独立窗口，实时输出阶段变化、每 5 秒左右的采集进度及 30 秒心跳。手动启动的任务退出后保留结果；自动恢复实例退出后关闭窗口，错误保留在状态和日志中。等待期间已释放日志句柄，不影响下一实例轮转。正常停止使用 Ctrl+C 或尾盘页 [5]；启用恢复时直接强制关闭窗口会按异常退出处理。

服务运行中按 [2] 将请求送交当前尾盘进程，复用同一把应用锁和同一行情工作进程；重复请求合并。预热避开选股窗口，14:20 后的盘中请求延至交易结束后执行。单独预热超时后保留检查点并有限退避续跑；预热结束不等于服务开始选股。

状态页分别展示最近选股和最近后台任务。未到选股时点显示“尚未触发”，维护完成只表示维护任务完成。启动时即检查接口与已有缓存；旧后端明确提示重启账号主程序加载协议，缓存未齐显示检查点原因。预热不需要 Web 服务或交易账号。

若出现“目标 Flask 未加载新版自动买入协议”，先通过总控制台重启对应账号主程序，再启动尾盘服务。该提示保留交易阻断，不能通过关闭校验绕过。
