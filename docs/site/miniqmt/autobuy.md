# 自动买入模块

`miniqmt_autobuy` 是独立进程模块，提供候选池、尾盘板块共振和缠论选股，复用目标账号 Flask 的 Web 买入 API。后续持仓同步、止盈止损和网格仍由主程序负责。

本文按 2026-12-31 主分支说明：候选池默认采用 OptA2，交易日 14:40 评分选股；尾盘默认仍为 `ma20_pullback`，在 14:30 触发。缠论和联合模式按需选择，配置修改后需重启自动买入父进程。

---

## 自动选股行情容错（2027-01-01）

自动选股的 Mootdx 采集支持请求后换节点、能力熔断、持续恢复和单采集机 Tushare 历史灾备。该机制只影响 autobuy，不改变主程序行情和交易通道。单个 Token 由指定主采集机使用，其它选股实例读取缓存；部署、限制和验收见[行情容错与单 Token 部署](autobuy-data-resilience.md)。

诊断入口：**[2] → [w] → [f/g/h]**，对应 `autobuy-market-status`、Mootdx 只读验证和历史灾备只读验证。可通过 `miniqmt.bat autobuy-market-check --gateway --output logs/history_probe.json` 生成带日期及实际来源的报告。网页交易接口正常不等于行情已就绪；本轮仅部署本机，其它公网实例尚未迁移。

## 工作流程

```text
候选池 SQLite
  -> 最近 N 个交易日多表并集
  -> 大盘指数门禁
  -> 已持仓/历史买入防重
  -> 条件检查与评分选股（默认）/随机惰性检查
  -> POST /api/actions/execute_buy
  -> data/autobuy.db 记录复盘
```

### 关键设计

- **独立进程**：通过 `python -m autobuy.app` 运行，由 `miniqmt.bat` 菜单管理。
- **下单复用 Web API**：最终下单走目标账号 `web_server.py` 的 `/api/actions/execute_buy`，因此需要目标账号 Web 服务已启动。
- **限定扫描数的评分选股**：默认 `selection_mode=score`，洗牌后最多检查 `score_scan_limit=50` 只，在本轮通过者中按评分降序选取最多 `max_buys_per_run=1` 只，同分按代码排序。设为 `random` 可恢复命中即停的惰性模式。
- **防重安全优先**：如果 `/api/positions` 持仓查询失败，本轮不下单，避免重复买入。

---

## 提交前阻断诊断（2026-12-31）

`orders[]` 会返回 `state`、`stage`、`reason`、信号年龄及 `quote` 行情诊断，同步记入服务端日志，调用方保留在买入尝试结果中。HTTP 200 表示请求已处理；`success_count=0`、`state=blocked` 表示本地校验未通过，不能当作券商拒单或成交。`stage=executor` 的 rejected 仅表示执行器未接受本次请求，资金/持仓风控也可能在此拒绝；券商终态仍以委托回执为准。

常见环节：`identity`（账号/请求身份）、`preflight`（开关、模式、时效和交易窗口）、`quote`（执行端即时行情）、`validation`（在途委托等信号校验）、`position`（持仓防重）。`quote_missing`、`quote_expired` 和 `snapshot_unavailable` 分别表示缺少该股报价、来源过期、快照不可用；行情诊断保留来源时间和年龄，避免仅有笼统的 blocked。

首次 IPC 订阅尚无单股报价时，服务端按根配置 `AUTOBUY_QUOTE_WAIT_SECONDS=4.0`、`AUTOBUY_QUOTE_POLL_SECONDS=0.2` 有界等待下一次导出。过期报价、账号错误和参考价不会因此放行；等待后再次检查交易窗口、信号时效及开关。120秒信号有效期和原防重规则保持有效。该补丁不重放历史失败时点，也不重发未知提交。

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
python -m autobuy.app --strategy candidate_pool --once --simulate
```

`--once --simulate` 仍检查交易时段和交易日历，休市时会显示 `skipped_off_hours`，也仍需目标 Flask 接口可用并通过账号、自动操作和允许买入等预检。

!!! warning "启动前检查"
    先启动目标账号主程序或 web1.0 Flask 服务。通过菜单 `[j]` / `[v]` 启动时，控制台会自动探测运行中账号的实际 Flask 端口并注入 `MINIQMT_AUTOBUY_BASE_URL`；直接运行模块时才需要确认 `[web].base_url`。`api_token` 留空时会回退到 `QMT_API_TOKEN` 环境变量或项目 `.env`。

---

<a id="autobuy-position-unit"></a>

### 自动买入独立额度

在项目根目录 `.env` 设置每只股票、每次买入的目标金额（元）：

```dotenv
AUTOBUY_POSITION_UNIT=10000
```

候选池、尾盘共振、缠论和联合选股共用此额度。未设置、留空或仅含空格时，服务端在每次下单时读取 miniQMT 当前的 `POSITION_UNIT`，包括通过 Web 调整后的值；非空值必须是大于 0 的有限数字，无效值会拒绝自动买入。

修改后重启目标账号的 miniQMT 主程序 / web1.0 Flask 服务；仅重启 autobuy 或刷新网页不能更新服务端已加载的 `.env`。用户/系统环境变量优先于 `.env`。手动买入继续使用主程序配额；自动买入仍受原有整手换算、可用资金、最大持仓和防重约束。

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

<a id="sector-gates"></a>

## 尾盘独立门禁与最低评分

参数位于根 `config.py` 的 `SECTOR_AUTOBUY_CONFIG`；控制台将支持的键保存到 `.env`。环境变量优先于 `.env`，再使用代码默认值。

| 配置 | 环境变量 | 默认值 |
| --- | --- | --- |
| `scan.strategy_mode` | `SECTOR_AUTOBUY_STRATEGY_MODE` | `ma20_pullback` |
| `selection.market_gate_mode` | `SECTOR_AUTOBUY_MARKET_GATE` | `allA_ma34` |
| `chan_f6b.market_gate_mode` | `SECTOR_AUTOBUY_CHAN_MARKET_GATE` | `miniqmt_ma5`，不支持 `off` |
| `selection.joint_gate_policy` | `SECTOR_AUTOBUY_JOINT_GATE_POLICY` | `independent` |
| `selection.min_total_score` | `SECTOR_AUTOBUY_MIN_SCORE` | `50`；0～100，0 关闭评分下限 |
| `autobuy.max_total_positions` | `SECTOR_AUTOBUY_MAX_POSITIONS` | `5`；计入持仓与在途买入，0 不另设该上限 |
| `scan.allow_star` | `SECTOR_AUTOBUY_ALLOW_STAR` | `false`，默认不扫描科创板 |

板块共振门禁支持 `off`、`miniqmt_ma5`、`allA_ma34`、`both`；缠论仅支持后三种，默认 `miniqmt_ma5`，校验会拒绝 `off`。`miniqmt_ma5` 要求 `000001` / `399001` / `399005` 至少一个指数 MA5 向上；`allA_ma34` 要求全 A MA34 向上且价格不低于 MA34 的 98%（比例见 `SECTOR_AUTOBUY_ALLA_MA34_MIN_RATIO`）；门禁 `both` 要求两者同时成立。它与“选股方式为 `both`”是不同配置项。

联合选股默认按 `independent` 处理：剔除未通过策略的候选，保留通过策略的候选；两路均未通过则本轮不买。设为 `all` 时，任一路趋势门禁未通过都会阻断整轮。任一路行情采集失败或两路数据日期不一致，均停止本轮联合结果。

`selection.enable_market_gate` 总开关保留，默认 `true`，开启时按各自模式过滤。板块共振的 `off` 仅关闭该策略趋势判定，不能用作缠论门禁值；交易日历、时段、当日基准与个股行情、缓存及信号时效、账号/开关、持仓和未知委托保护继续生效。缠论一级共振要求行业触发回踩或同时出现线段与类一买点，单纯行业多头不再自动升级为一级。

配置页路径为 **[2] → [w] → [1]**：[a] 板块共振门禁、[k] 缠论门禁、[l] 最低评分、[m] 联合门禁策略。保存后先停止，再正常启动自动买入父进程；恢复命令沿用已保存配置。

<a id="chan-gate-upgrade"></a>

### 升级已有的 off 配置

1. 先通过控制台停止自动买入，保留任务和未知委托防重记录。
2. 若已有 `SECTOR_AUTOBUY_CHAN_MARKET_GATE=off`，在 **[2] → [w] → [1] → [k]** 改为 `miniqmt_ma5`、`allA_ma34` 或 `both`。也可修改已有 `.env`；若同名用户/系统环境变量存在，需同步改为合法值，因为环境变量优先。
3. 按原账号与选股方式正常启动，先模拟验证。旧恢复配置若保存 `off` 会被拒绝；只改 `.env` 后直接执行 `--resume-profile` 仍使用旧快照，需正常启动以重新保存配置。无需删除执行记录或防重库。

补丁不会自动改写你的 `.env`，也不会自动切换实盘。网页刷新和行情子进程重建都不能替代自动买入父进程重启。

### 尾盘环境预设

| 文件 | 选股方式 |
| --- | --- |
| [env.sector_both_allweather.example](https://github.com/weihong-su/miniQMT/blob/main/presets/env.sector_both_allweather.example) | 联合模式，独立门禁 |
| [env.sector_chan_conservative.example](https://github.com/weihong-su/miniQMT/blob/main/presets/env.sector_chan_conservative.example) | 缠论模式 |
| [env.sector_pullback_strict.example](https://github.com/weihong-su/miniQMT/blob/main/presets/env.sector_pullback_strict.example) | 严格板块共振，仅主板 |

只合并选定预设的键值到已有 `.env`，保留账号、Token 与其他配置，再预热、模拟验证并重启服务。预设不自动启用，也不会修改主程序止盈止损比例；附带回测收益未在本项目软件回归中复算。

<a id="joint-scan-timeout"></a>

## 联合扫描预算与超时排查

默认 `scan.timeout_seconds=300` 是扫描配置上限；交易扫描还需在 120 秒信号有效期内完成，并为提交预留 20 秒。实际扫描时间不超过 `min(扫描上限, 120－任务已耗时间－20)`，初始通常约 100 秒，预检等已耗时间继续扣除。日志中的 `预算=99.8s` 与配置 300 秒可以同时成立；仅增大扫描上限不会放宽信号时效。预热另用独立 600 秒预算。

2026-12-21 优化标准日线的重复清洗：核验日期、类型和量价后使用数组过滤与高低价修正，保留脏数据处理及原公式；输出与缓存输入隔离。仅此行情子进程函数更新由后续新建的 worker 加载，常驻父进程无需为该函数重启。修改调度、预算或筛选配置仍需停止并重启父进程，刷新网页不能加载父进程修改。

排查超时时按以下顺序核对：

1. 看选股结束日志中的策略、阶段、进度与实际预算；在 `analysis` 阶段超时表示公式分析未完成，不能解读为没有信号。两路都须完整返回，任一路异常不会降级为只提交另一策略的部分结果。
2. 看 `last_buy_result.status`、`last_buy_result.error` 与 `last_buy_at`。顶层 `status=completed` 须结合 `last_task_kind` 判断；后续预热或维护完成不能证明最近买入任务成功。失败结果中的扫描数、候选数为 0 也可能是尚未形成报告的初始值。
3. 区分扫描完成与交易结果：已有持仓与在途达到上限时可以正常零入选；`submitted` 仍需等待成交证据。未知提交继续只读核对，不删防重记录、不盲目重发。
4. 修改配置后按原账号、选股方式和模拟/实盘模式正常重启；仅清洗函数修复无需重写历史任务或重新执行已结束的交易时点。

2026-12-21 的离线性能基准包含 594 个板块、3507 只回踩股票与真实缠论引擎的 142 只正例。计入 80 秒模拟前置耗时后，两路在 95.31 秒完成；实际计算为 15.32 秒。该基准不代表未来网络耗时上限，实机验收应核对两路完整结果与信号时效。完整回归为 40 组、4822 次执行通过，去重 3213 用例，详见[联合扫描验收](https://github.com/weihong-su/miniQMT/blob/main/docs/plans/autobuy_joint_timeout_report_20261221.md)。

2026-12-28 补丁进一步减少标准日线的重复复制、数组分配及缠论未使用指标计算，保留全部日期和量价核验、独立双快照及原公式。相同规模的最终基准三轮为 **13.21、13.79、11.82 秒**，计入 80 秒模拟采集后分别为 93.20、93.78、91.81 秒，两路均完整返回。最终完整回归 **40 组、212 次模块执行、4881 次用例执行全部通过；去重覆盖 150 个模块、3271 个用例，失败、错误、跳过和加载失败均为 0**。固定样本不代表未来网络时延或实盘收益，见[本轮验收报告](https://github.com/weihong-su/miniQMT/blob/main/docs/plans/ipc_joint_regression_report_20261228.md)。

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

以下默认值来自 `autobuy/miniqmt_autobuy.cfg`（OptA2）。

| 条件 | 默认部署配置 |
| --- | --- |
| 大盘门禁 | `min_index_ma5_up_count=2`，三个指数至少两个 MA5 向上 |
| 换手率 | `min_turnover_rate=0.03`、`max_turnover_rate=0.15`；`volume_unit_multiplier=100` 按“手”转“股” |
| 已收盘量比 | 最近 `recent_volume_ratio_days=1` 日量比至少 `1.2`，基准为之前 `5` 个完整交易日 |
| 当日量比上限 | `max_today_volume_ratio=1.50`；旧的盘中量比下限 `enable_volume_ratio=false` |
| 当日涨幅 | `enable_pct_change=true`，`min_pct_change=0.00`、`max_pct_change=0.055` |
| 上影线占比 | `max_upper_shadow_ratio=0.40` |
| 均线趋势 | MA8 向上，`require_ma8_gt_ma20=true` |
| 现价相对 MA8 | `max_price_to_ma8_ratio=1.05` |
| 现价相对 MA20 | `enable_ma20_range=true`，偏离度闭区间 `[+1%, +5%]` |
| 前 20 日涨幅 | `max_20d_return=0.25` |
| 盘中均线 | `use_intraday_ma=true`，实时价参与当日 MA8/MA20；已收盘量比仍使用历史完整日线 |
| 涨停与风险股 | `skip_limit_up=true`、`skip_st=true` |

历史行情按日期升序计算。Tushare 个股日线按最新复权因子进行前复权；因子不可用时保留原价，具体异常以日志为准。

### 风控与调度

| 参数 | 说明 |
|------|------|
| `dedup_by_position` | 已持仓则跳过 |
| `dedup_window_days` | 最近 N 天买过则跳过；`0` = 当天，`-1` = 永久 |
| `max_buys_per_run` | 每次触发最多买入数量，默认 1 |
| `selection_mode` / `score_scan_limit` | 默认 `score` / `50`；`random` 使用随机惰性检查 |
| `simulation_mode` | 模拟运行；保留筛选、门禁、决策与状态记录，不发送真实买入请求 |
| `mode` | `daily` / `interval` / `both`，部署默认 `daily` |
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

<a id="candidate-presets"></a>

## 候选池配置模板与启用

| 文件 | 用途 |
| --- | --- |
| [miniqmt_autobuy.cfg](https://github.com/weihong-su/miniQMT/blob/main/autobuy/miniqmt_autobuy.cfg) | 控制台默认读取，已合入 OptA2 |
| [miniqmt_autobuy.opta2.cfg](https://github.com/weihong-su/miniQMT/blob/main/autobuy/miniqmt_autobuy.opta2.cfg) | 保留的 OptA2 示例 |
| [miniqmt_autobuy.chan_aligned.cfg](https://github.com/weihong-su/miniQMT/blob/main/autobuy/miniqmt_autobuy.chan_aligned.cfg) | 外部缠论候选池适配，仍为 `candidate_pool`，日期窗口为 5 |

先核对 `[web]` 的地址与凭据、`[pool]` 的数据库和表名，在交易时段模拟试跑：

```powershell
python -m autobuy.app --strategy candidate_pool --config autobuy/miniqmt_autobuy.opta2.cfg --once --simulate
```

省略 `--once` 可常驻模拟运行。`--config` 只选择本次启动的配置，控制台 [j]/[v] 仍读取默认 `miniqmt_autobuy.cfg`。要更换菜单默认值，应合并模板参数并保留真实连接信息后重启；缠论适配模板另需采用其 `[pool].latest_n_dates=5`。内置缠论扫描则选择 `--strategy chan_f6b`。

候选池部署文件 `simulation_mode=false` 保留原值，试跑显式使用 `--simulate`。尾盘/缠论任务另由 `SECTOR_AUTOBUY_SIMULATION_MODE` 控制，默认 `true`。实际提交仍须通过目标 Flask 的账号、模式、自动操作及允许买入等校验。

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
- `decision_log`：实际检查标的的条件、评分及通过判定；评分模式受扫描上限限制，随机模式可能命中即停，均不代表完整候选池。

---

## 端到端验证

1. 确认外部候选池 `chan.db` 路径、表名、列名正确。
2. 启动目标账号主程序，确认 `GET /api/positions` 可访问。
3. 运行 `python -m autobuy.app --strategy candidate_pool --once --simulate` 做单次安全验证。
4. 查看 `logs/miniqmt_autobuy.log`，确认大盘门禁、候选数量、通过数量和下单结果。
5. 查看 `data/autobuy.db`，复核 `buy_history` 与 `decision_log`。

---

## 常见注意事项

- 候选池数据量较大时，将 `latest_n_dates` 调小到 `1` 可以明显降低检查量。
- `volume_unit_multiplier` 默认按“手”转“股”处理；如果数据源成交量已是股，应改为 `1`。
- 科创板/创业板标的需要账户权限；无权限或最小交易单位不满足时由 QMT 拒单，模块只记录结果。
- 自动买入只负责“买入入口”，单笔金额优先使用 `AUTOBUY_POSITION_UNIT`，未配置时读取当前 `POSITION_UNIT`；止盈止损和最大持仓等保护仍由主程序执行。

<a id="unattended-runtime"></a>

## 常驻运行与故障恢复

尾盘策略和原候选池共用一个常驻进程。应用自身持有跨进程锁，直接运行模块、控制台启动和手动预热也不能同时采集或交易。

- 尾盘缓存自动在交易日 08:50、13:40、15:40 检查并补齐；预热独立使用 `AUTOBUY_PREWARM_TIMEOUT_SECONDS`（默认 600 秒），盘中仍在 14:20 前结束。交易扫描继续受扫描配置、120 秒信号有效期与 20 秒提交预留约束。
- 缓存带版本、参数签名、日期和 SHA256 校验；每完成 100 只股票保存检查点，当前快照损坏时尝试上一份完整快照。
- 日历定期刷新；失败保留已有权威缓存，状态显示降级。
- 行情采集在可终止的子进程执行；超时或停止时回收进程。子进程不接收交易 Token，也不负责下单。
- 服务每 30 秒更新状态心跳，状态不变时的等待摘要每 30 分钟一行，状态变化时及时提示；状态同时展示阶段、进度、下次任务、缓存日期、维护时间及最近错误。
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

圣诞版补齐状态写入恢复：已运行服务遇到状态文件替换失败时暂停新增任务，按既有周期重试，写回成功后继续；人工停止及提交前状态校验仍有效。持续外部读锁须释放，首次状态不能落盘时仍拒绝启动。异常收尾会释放数据库和实例锁，重启按同一账号、地址、策略和模式保留最近买入结果，已执行时点不重放。交易日收盘后恢复可补跑未执行的15:40缓存任务，完成时间以实际运行时间为准。

运行状态保存在 `data/.autobuy_status.json`；人工启停意图、冻结配置分别保存为 `.autobuy_control.json`、`.autobuy_profile.json`。停止后保留状态便于排查。根 `config.py` 的 `AUTOBUY_*` 参数集中定义资源预算、超时与保留策略；`AUTOBUY_ENABLE_AUTOMATIC_PREWARM=false` 可关闭自动预热。

`AUTOBUY_PREWARM_TIMEOUT_SECONDS` 直接在根 `config.py` 设置，默认 600 秒；它不属于控制台“扫描超时”或 `.env` 覆盖项。调度代码和预热预算更新后，按原账号、选股方式和模拟/实盘模式停止并重启 autobuy 父进程。仅刷新网页或新建行情子进程不会更新常驻父进程。

“模拟选中”表示本地筛选结果；“委托提交”表示获得提交回执；“成交确认”仅依据可关联委托的完整成交数量展示。查询不到成交证据时不推断已成交。

### 独立窗口、状态与在线预热（2026-12-11）

从控制台启动候选池、尾盘服务或手动预热，均打开独立窗口，即时输出阶段和异常，持续采集进度通常每分钟一行，各策略、行情阶段的首次进度与完成及时显示；状态心跳每 30 秒更新，状态不变时的等待摘要每 30 分钟一行，状态变化时及时提示。手动启动的任务退出后保留结果；自动恢复实例退出后关闭窗口，错误保留在状态和日志中。等待期间已释放日志句柄，不影响下一实例轮转。正常停止使用 Ctrl+C 或尾盘页 [5]；启用恢复时直接强制关闭窗口会按异常退出处理。

服务运行中按 [2] 将请求送交当前尾盘进程，复用同一把应用锁和同一行情工作进程；重复请求合并。预热避开选股窗口，14:20 后的盘中请求延至交易结束后执行。单独预热超时后保留检查点并有限退避续跑；预热结束不等于服务开始选股。

状态页分别展示最近选股和最近后台任务。未到选股时点显示“尚未触发”，维护完成只表示维护任务完成。启动时即检查接口与已有缓存；旧后端明确提示重启账号主程序加载协议，缓存未齐显示检查点原因。预热不需要 Web 服务或交易账号。

若出现“目标 Flask 未加载新版自动买入协议”，先通过总控制台重启对应账号主程序，再启动尾盘服务。该提示保留交易阻断，不能通过关闭校验绕过。

### 结果与问题提示

等待日志只打印简短摘要，不再反复输出完整账号和接口说明。接口异常首次以 WARNING 报告，恢复时单独提示；任务结束显示原因和下一步（重试时间或本轮不重试）。等待预热重试时，阶段保留“等待有限重试”，下次任务显示持久化重试时间（精确到秒）；已完成、耗尽次数或受交易窗口限制的重试不再展示。未知提交使用 ERROR，继续保护防重记录。

行情子进程的警告在临时目录清理前传回主窗口，重复记录合并计数；持续没有新进度会告警，进度恢复会提示。部分数据缺失不会伪装成完整成功：预热显示缺失、历史不足和覆盖率，扫描保留数据异常提示与两路策略分项。重复的筛选汇总和结束后的等待阶段降为 DEBUG；完整筛选、门禁和过滤明细仍保留在状态及任务结果中。打印间隔由根目录 config.py 的 `AUTOBUY_IDLE_LOG_SECONDS`（默认 1800 秒）和 `AUTOBUY_PROGRESS_LOG_SECONDS`（默认 60 秒）集中管理，不影响 30 秒状态心跳。

选股结束会报告扫描数量、公式候选、最终入选、大盘门禁、模拟选中/委托提交以及空结果原因。指数门禁只使用与本轮同日的数据，昨日指数不能替今日门禁放行。完整诊断保留在任务结果中，正常心跳降噪不影响状态文件的新鲜度。

## 缠论与联合尾盘选股 {#chan-autobuy}

尾盘默认选股仍为“尾盘板块共振” `ma20_pullback`；候选池默认配置已采用 OptA2。尾盘可选择：

| 配置值 | 窗口、状态与日志名称 | 行为 |
| --- | --- | --- |
| ma20_pullback | 尾盘板块共振 | 原有尾盘公式 |
| chan_f6b | 缠论 | 缠论新确认买点选股 |
| both | 尾盘板块共振＋缠论（联合） | 两种算法合并候选，同股仅保留一条 |

控制台进入 **[2] 服务管理 → [w] 尾盘选股与买入控制 → [1] 功能配置**：
[h] 选择选股方式，[i] 设置缠论强底分型反弹比例，[j] 设置历史根数；[k]、[l]、[m] 分别设置缠论门禁、最低评分、联合门禁策略。
选择后先预热，再模拟启动。已有服务使用保存的运行配置，修改后需要停止并重新启动；无人值守恢复会保留原选股方式，不会随环境变动静默切换。

```dotenv
SECTOR_AUTOBUY_STRATEGY_MODE=chan_f6b
SECTOR_AUTOBUY_CHAN_STRENGTH=0.06
SECTOR_AUTOBUY_CHAN_BARS=800
```

也可单次指定模式：

```powershell
python -m autobuy.app --strategy sector_pullback --selection chan_f6b --prewarm --simulate
python -m autobuy.app --strategy sector_pullback --selection chan_f6b --once --simulate
```

常驻运行省略 --once 和 --prewarm；联合模式使用 --selection both。
--resume-profile 恢复保存的配置，不能用新的选股参数覆盖旧执行状态。

### 缠论规则与数据边界

缠论规则来自用户提供的 miniqmt_autobuy_v1_1_chan_f6b.zip。
计算核心为包内 chan.py，保留 MIT 许可证，并适配项目的 Python 3.9 和独立模块命名空间。
采用截至昨日与当前两份独立快照，只接受当日新确认的类一买或线段买点；默认要求底分型反弹至少 6%、阳线确认。
默认八个行业为银行、商贸代理、交通设施、水务、保险、食品饮料、运输服务、船舶；行业映射失败不扩大选股范围。
包中附带的收益/胜率描述及其 D 盘历史数据不作为本项目已验证结论。

原策略和缠论使用独立的历史缓存。缠论默认采集 800 根前复权日线，历史不足 120 根不参与。
缓存继续校验版本、口径、日期、参数签名和校验和；联合模式要求两份缓存均就绪。
盘中报价不足时重新获取当日日线，不能把昨日缓存当作当前行情。最新 K 线无效或日期不符时不产生候选。
新缓存会沿用预热时点、检查点和上一份完整快照保护，超时后回收只读子进程并有限续跑。

### 调度与买入防重

缠论复用现有尾盘时点、选股数量、行业分散、持仓/委托与资金限制、大盘门禁及自动操作总开关。
行情子进程不携带交易令牌；真实交易仍由自动买入主进程调用现有服务端校验入口。
缠论趋势门禁由 `SECTOR_AUTOBUY_CHAN_MARKET_GATE` 独立控制，默认 `miniqmt_ma5`，不接受 `off`；门禁未通过时不提交缠论候选。是否提交委托仍由模拟模式与服务端交易开关共同决定。

联合模式的两套扫描及两份缓存预热并行执行，共用原任务截止时间；任何一路采集失败或数据日期不一致都会使本轮失败。趋势门禁按 `joint_gate_policy` 处理：默认 `independent` 只剔除未通过策略的候选，`all` 要求两路均通过。120 秒信号有效期和 20 秒提交预留继续生效，子进程扫描时限不超过父任务预算。进度标明所属策略，联合预热汇总两路命中、补采、缺失及历史不足数量；已就绪时只记录缓存检查，不伪报重新预热。状态中的 `last_buy_result` / `last_buy_at` 单独保留最近选股结果和时间，后续预热完成不会覆盖它们。

联合扫描统计按两路实际检查份数合计，包含同股在不同策略中的重复检查；最终候选仍按股票合并。结果日志分别列出两路扫描、未命中、无效/过期、计算失败及耗时，缠论另保留未命中原因。任何一路完全没有取得有效个股数据都会失败，不能把行情缺失表述为“没有信号”。

实时行情缺失、无效个股及缓存质量诊断保留少量代码示例，上限由根配置 `AUTOBUY_DIAGNOSTIC_SAMPLE_LIMIT` 控制。缓存分别记录无历史、历史不足和日期滞后；取回日线数量不等于满足缓存就绪条件的数量。缺失数据仍排除，缓存校验、覆盖率门槛和预热有限续跑规则保持不变。

实时报价批次遇到 SDK 校验异常、部分缺失或无效行时，逐步拆分未取得的证券补采，有效证券不受单只异常牵连。先完成所有首次批次，再补采未取得的证券。补采沿用原任务截止时间，并受 `AUTOBUY_QUOTE_REPAIR_MAX_REQUESTS` 全线程共享请求上限约束（默认 64）；补采另设 `AUTOBUY_QUOTE_REPAIR_MAX_SECONDS` 时段（默认 10 秒），为后续计算预留 `AUTOBUY_QUOTE_ANALYSIS_RESERVE_SECONDS`（默认 20 秒）。剩余补采时间不足已配置网络超时时，不再发起请求，`quote_fetch.repair_time_exhausted` 明确标记这一情况，继续使用已取得的有效数据。父进程硬截止和过期信号拒用仍然生效；仍无法取得的证券继续排除。分项 `quote_fetch` 记录初次/补采请求、批次异常、恢复数量和剩余缺失，错误示例仅保留类型与代码，不写原始异常敏感信息。

全 A 门禁诊断中，`above_ma34` 表示实际价格不低于 MA34，`within_ma34_tolerance` 表示价格满足原有 98% 容差；`min_price_ratio` 给出该口径。交易门禁仍同时要求原有价格容差和均线上行条件，默认比例统一在根配置 `SECTOR_AUTOBUY_ALLA_MA34_MIN_RATIO` 中维护。

联合模式同股合并一次，保留缠论买点证据及原公式标签，综合分按两者较高分加默认 10 分、最高 100 分。
同账号、日期和时点共用执行记录；切换模式不补买已执行时点，也不绕过未知提交保护。
未知结果继续使用原请求标识只读核对，不能因重启或更换选股方式重发。
## 缠论无人值守任务直接选项

自动买入任务现在直接提供“候选池 / 尾盘共振 / 缠论”，不再只通过尾盘的嵌套算法选项选择缠论。
控制台 [2] → [w] → [1] 的 [1]“无人值守默认任务”输入 3 或 chan_f6b，即保存“缠论”任务。
尾盘控制页也可直接选择 [c] 缠论模拟启动、[d] 缠论实盘启动、[e] 缠论缓存预热。

```powershell
.\miniqmt.bat chan-autobuy-prewarm
.\miniqmt.bat chan-autobuy-start --simulate
python -m autobuy.app --strategy chan_f6b --simulate
```

常驻任务保存 strategy=chan_f6b，恢复会保留任务、账号和模拟/实盘模式；在线预热也支持缠论任务。
它仍与原尾盘任务共用单实例、来源协议、时点执行记录及未知提交保护，切换任务不能绕过已有委托核对。
已有 sector_pullback + selection=chan_f6b 配置继续可用；联合模式继续作为尾盘任务中的选股方式。
