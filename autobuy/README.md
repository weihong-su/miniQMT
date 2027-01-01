# miniqmt_autobuy — 自动买入模块

独立进程提供候选池、尾盘板块共振和缠论选股，**复用目标账号 Flask 的买入 API**；后续持仓同步和止盈止损由主程序负责。主分支于 2026-12-20 将候选池默认配置切换为 OptA2：交易日 14:40 扫描，检查通过者按评分选取，默认每轮最多 1 只。尾盘策略默认仍为 `ma20_pullback`，在 14:30 触发；缠论和联合模式按需选择。

> 本目录(`autobuy/`)集中存放本模块的代码、配置与说明文档。运行数据仍写入项目根目录下的 `data/` 与 `logs/`。

## 自动选股行情容错（2027-01-01）

Mootdx 取数失败后支持换节点、能力熔断和持续恢复；Tushare 历史灾备采用单采集机，客户端只拿独立读取密钥。该机制不修改主程序行情或下单通道，盘中必要行情缺失仍停止本轮。部署见[行情容错与单 Token 部署](../docs/site/miniqmt/autobuy-data-resilience.md)。

控制台 **[2] → [w] → [f/g/h]** 提供行情状态和两路只读验证，也可运行 `miniqmt.bat autobuy-market-status`、`miniqmt.bat autobuy-market-check --gateway`。前台服务使用 `autobuy-history-serve`，已有恢复任务时不重复启动；实际来源和截止日以 JSON 验证报告为准。

## 架构(方案 B:独立进程)

```
python -m autobuy.app  (独立进程, 由 miniqmt.bat [j] 启动)
  ├ 常驻调度(每5s检查任务，30s心跳，daily / interval / both)
  ├ 候选池筛选(多表并集)          ── 读 ──► C:\github-repo\stockquant\chan.db
  ├ 大盘指数门禁                  ── 读 ──► 999999 / 399001 / 399005 日线 MA5
  ├ 防重过滤(前置)                ── 读 ──► 运行中 web /api/positions
  ├ 条件检查 + 评分(默认)/随机惰性 ── 子进程 ──► market_data / Provider / xtdata
  └ HTTP 下单 + 记录              ── POST ──► 运行中 web /api/actions/execute_buy
                                  ── 读写 ──► data/autobuy.db (买入历史/决策日志)
```

**下单严格复用 web API**；行情和指标由可回收的只读子进程采集，服务主进程负责审计与提交。

## 候选池口径(重要)

- **多表并集**:`tables = stg_chan, zs_pool`,**每张表各自**取运行日前最近 N 个交易日对应 `date` 的记录,
  再合并去重。比如运行日是周日 `2026-06-14`,`latest_n_dates=2` 会筛选 `2026-06-12` 和 `2026-06-11`。
- **交易日口径**:由 Tushare `trade_cal` 权威日历判定(见下节),覆盖范围外退化为周一至周五。
- **代码格式自动转换**:候选池为 `sh.600025`/`sz.000626`(市场前缀在前),自动转成系统标准 `600025.SH`
  (见 `to_xt_code`)。防重比较统一按 6 位数字(`normalize_code`)。
- **批量提示**:`stg_chan` 单个交易日可达数百只。`latest_n_dates=2` 可能产生两百余只候选;
  若只想要前一交易日,设 `latest_n_dates=1`。

## 候选池评分与随机选股

先做指数门禁和持仓/历史防重，再洗牌候选：

- 默认 `selection_mode=score`，最多检查 `score_scan_limit=50` 只；在本轮通过者中按评分降序选取 `max_buys_per_run=1` 只，同分按代码排序。评分结合均线偏离、日内价量形态和换手率；扫描上限意味着它只对本轮样本排序。
- 设为 `selection_mode=random` 时，恢复洗牌后惰性检查，收集到所需通过数量即停。

## 交易日历

A 股法定节假日(春节/国庆等连休 5~9 天)不能按"周一至周五"判断,否则整个长假会被当成交易日,
每 30 分钟空跑一轮完整筛选(2026-10-01 实测如此)。

- **唯一来源**:根目录 `trade_calendar.py`,全仓库(主程序 + autobuy)共用同一份日历与同一套
  判定函数,autobuy 不再自带实现
- **数据源**:Tushare `trade_cal`(SSE),复用项目已有的 `TUSHARE_TOKEN`,不引入新依赖
- **常驻刷新**：行情子进程定期更新共享的 `data/trade_calendar.db`，失败保留旧权威缓存并显示降级。
- **交易判定**：读取本地缓存；交易窗口不追赶日历与预热任务。
- **降级**:取数失败或日期在缓存覆盖范围外时退化为"周一至周五",日志打 WARNING。
  取数失败**不写缓存**,已有的权威日历不会被近似值覆盖;降级时宁可多跑一轮,
  也不因为日历缺失而漏买
- 缓存路径可用环境变量 `MINIQMT_TRADE_CALENDAR_DB` 覆盖

## 大盘指数门禁

候选池策略检查 `999999`、`399001`、`399005`，默认 `min_index_ma5_up_count=2`，至少两个指数 MA5 向上才继续。设为 `1` 可恢复任一指数通过的旧规则。该参数只用于候选池策略；尾盘板块共振和缠论使用下文独立的门禁配置。

## 文件清单

| 文件 | 职责 |
|------|------|
| `miniqmt_autobuy.cfg` | INI 配置 |
| `config.py` | 配置解析 + 校验 + autobuy 独立 logger |
| `pool.py` | 候选池筛选(多表/最近N个交易日/代码格式转换) |
| `../trade_calendar.py` | 交易日历(项目根目录,主程序与 autobuy 共用的唯一口径) |
| `filter.py` | 买入条件检查 |
| `client.py` | HTTP 下单 + 查持仓 |
| `store.py` | 自有库 `data/autobuy.db`(防重 + 复盘) |
| `app.py` | 进程入口与策略分派 |
| `runtime.py` / `worker.py` | 持久化调度与只读行情子进程 |
| `supervisor.py` | 人工停止及同账号/模式恢复 |
| `__init__.py` | Python 包入口 |

## 配置说明(autobuy/miniqmt_autobuy.cfg)

### [pool] 候选池
- `db_path` — 默认 `C:\github-repo\stockquant\chan.db`
- `tables` — 多表并集,逗号分隔,默认 `stg_chan, zs_pool`
- `code_column` / `date_column` — 默认 `code` / `date`
- `latest_n_dates` — 每表取运行日前最近 N 个交易日(默认 2)

### [filter] 买入条件

以下默认值以仓库部署文件 `miniqmt_autobuy.cfg` 为准；`AutoBuyConfig()` 为兼容原调用保留历史代码默认值。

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

### [risk] 风控(防重复买入同一只股票)
- `dedup_by_position` — 已持仓该股则跳过(查 web `/api/positions`)
- `dedup_window_days` — 历史 N 天内买过则跳过(0=当天,-1=永久)
- `max_buys_per_run` — 每次触发最多买入只数，默认 1
- `selection_mode` / `score_scan_limit` — 默认 `score` / `50`，在本轮通过者中按评分选股
- 持仓查询失败时**本轮不下单**(安全优先,避免重复)。"查询失败"包含:网络异常、
  非 200 响应(401 Token 失败 / 500 服务端异常)、响应非 JSON、以及 200 但 `status=error`
  的业务错误 —— 这些都**不会**被误判为"空仓"
- `simulation_mode` — 模拟运行,见下

## 模拟运行模式

`simulation_mode = true`(或命令行 `--simulate`)时,**除不发送真实买入请求外,其余逻辑
完全照常**:候选池筛选、大盘门禁、防重过滤、条件检查、决策日志、买入历史落库、状态文件
全部正常执行,fail-safe 与各项门禁一个不少。

```bash
python -m autobuy.app --strategy candidate_pool --once --simulate     # 单次试跑,不动真实账户
python -m autobuy.app --strategy candidate_pool --simulate  # 持续调度试跑
```

- `--once --simulate` 仍检查交易时段、交易日历及目标 Flask 的账号和开关；休市时显示 `skipped_off_hours`。
- 模拟买入记入 `buy_history` 并标记 `is_simulation=1`,日志打 `[模拟] 应买入 ...`
- **模拟记录不参与实盘历史防重**：试跑不会挡住当天该股的真实买入；同一交易日、同一时段的执行占位仍防止重复运行。
- 状态文件 `data/.autobuy_status.json` 含 `simulation_mode` 字段,`[l]` 查看状态时可辨识

### [web] 下单通道
- `base_url` — 目标账号 web_server(多账号改端口);`api_token` — 对应 `QMT_API_TOKEN`
- 单笔金额优先使用 `.env` 的 `AUTOBUY_POSITION_UNIT`，未配置时沿用目标 Web 服务当前 `config.POSITION_UNIT`

<a id="autobuy-position-unit"></a>

### 自动买入独立额度

在项目根目录 `.env` 设置每只股票、每次买入的目标金额（元）：

```dotenv
AUTOBUY_POSITION_UNIT=10000
```

候选池、尾盘共振、缠论和联合选股共用此额度。未设置、留空或仅含空格时，服务端在每次下单时读取 miniQMT 当前的 `POSITION_UNIT`，包括通过 Web 调整后的值；非空值必须是大于 0 的有限数字，无效值会拒绝自动买入。

修改后重启目标账号的 miniQMT 主程序 / web1.0 Flask 服务；仅重启 autobuy 或刷新网页不能更新服务端已加载的 `.env`。用户/系统环境变量优先于 `.env`。手动买入继续使用主程序配额；自动买入仍受原有整手换算、可用资金、最大持仓和防重约束。


### [schedule] 触发
- `mode` — `daily` / `interval` / `both`，部署默认 `daily`，交易日 14:40 执行一次
- `daily_times` — 每日定点(逗号分隔多个,如 `09:35,14:40`)
- `interval_minutes` — 固定间隔(仅交易时段);`only_trade_time` 兜底(时段 + 交易日历节假日)

## 启动与管理(miniqmt.bat 菜单)

| 菜单 | 功能 |
|------|------|
| `[j]` | 启动自动买入服务(**实盘**,会真实下单) |
| `[v]` | 启动自动买入服务(**模拟**,不下单) |
| `[k]` | 停止自动买入服务 |
| `[l]` | 查看状态(读 `data/.autobuy_status.json`) |
| `[m]` | 查看日志(`logs/miniqmt_autobuy.log`) |

> `[j]`/`[v]` 启动时会**自动探测当前在跑的主程序 Flask 端口**并注入
> `MINIQMT_AUTOBUY_BASE_URL`,无需手改 cfg 的 `base_url`。
> 实际端口由 `WEB_SERVER_PORT`(.env/环境变量) + 账号索引决定,与 cfg 的静态值常不一致。
> 同理,cfg 的 `api_token` 留空时会自动回退到 `QMT_API_TOKEN`,避免 401。

对应 CLI:`python scripts/_launcher.py autobuy-start` / `autobuy-simulate`

手动单次触发(测试):`python -m autobuy.app --strategy candidate_pool --once --simulate`
或用试跑脚本(自动取 Token、可覆盖端口):`python scripts/autobuy_dryrun.py --port 50000`

## 复盘(data/autobuy.db)

- `buy_history` — 每次买入尝试(代码/时间/触发源/成功标志/HTTP状态/订单结果/金额/是否模拟),
  用于防重 + 资金复盘。`stock_code` 按 `600000.SH` 格式存储,防重查询
  `recently_bought_codes()` 统一归一成 6 位数字后返回,与 `app._dedup_filter` 的比较口径一致
- `decision_log` — 本轮实际检查标的的条件、评分及通过判定。评分模式最多扫描配置上限，随机模式可能命中即停，因此不代表完整候选池。

## 运行数据保留（v3.9.6）

主程序的定时维护默认保留 `decision_log` 90 天，失败或模拟买入尝试同样保留 90 天。成功实盘买入历史继续保留，确保 `dedup_window_days=-1` 的永久防重语义不变。

这些参数位于根目录 `config.py`。常驻自动买入服务独立调度数据库维护，与主程序通过维护锁和日期标记协调；先备份，再按保留策略清理，保护真实成功与未知提交的防重记录。

## 端到端验证

1. 编辑 `autobuy/miniqmt_autobuy.cfg`:确认 `chan.db` 路径与 `stg_chan/zs_pool` 表存在
2. 确保目标账号 web_server 已运行(默认 :5000)
3. `miniqmt.bat` → `[2]` 服务管理 → `[v]` 模拟启动 → `[l]` 看状态 → `[m]` 看日志
4. 在交易时段试跑，查日志:目标交易日、指数门禁、扫描数、通过数量、评分选中及模拟结果;
   核对 `turnover_rate` 实际值确认 `volume_unit_multiplier` 单位是否正确

## 注意事项

- **依赖目标 Flask 在线**：账号、持仓、委托核对与下单均走 HTTP；行情采集在只读子进程中完成，尾盘预热可单独运行
- **换手率单位**:`volume_unit_multiplier` 默认 100(假设 volume 单位为手),若数据源 volume 已是股需改为 1
- **科创板/创业板**:候选含 688/300/301,需账户对应交易权限;688 最小 200 股。无权限/不足时由 QMT 拒单并记日志,不影响流程

<a id="candidate-presets"></a>

## 候选池配置模板与启用

| 文件 | 用途 |
| --- | --- |
| [miniqmt_autobuy.cfg](miniqmt_autobuy.cfg) | 控制台默认读取，已合入 OptA2 |
| [miniqmt_autobuy.opta2.cfg](miniqmt_autobuy.opta2.cfg) | 保留的 OptA2 示例 |
| [miniqmt_autobuy.chan_aligned.cfg](miniqmt_autobuy.chan_aligned.cfg) | 外部缠论候选池适配，仍为 `candidate_pool`，日期窗口为 5 |

先核对 `[web]` 的地址与凭据、`[pool]` 的数据库和表名，在交易时段模拟试跑：

```powershell
python -m autobuy.app --strategy candidate_pool --config autobuy/miniqmt_autobuy.opta2.cfg --once --simulate
```

省略 `--once` 可常驻模拟运行。`--config` 只选择本次启动的配置，控制台 [j]/[v] 仍读取默认 `miniqmt_autobuy.cfg`。要更换菜单默认值，应合并模板参数并保留真实连接信息后重启；缠论适配模板另需采用其 `[pool].latest_n_dates=5`。内置缠论扫描则选择 `--strategy chan_f6b`。

候选池部署文件 `simulation_mode=false` 保留原值，试跑显式使用 `--simulate`。尾盘/缠论任务另由 `SECTOR_AUTOBUY_SIMULATION_MODE` 控制，默认 `true`。实际提交仍须通过目标 Flask 的账号、模式、自动操作及允许买入等校验。

## 尾盘板块共振策略

新增策略 `sector_pullback` 在同一个自动买入进程内运行，复用启停菜单、
Web 鉴权和交易执行器。默认仍使用原候选池策略，尾盘策略默认模拟运行。

```powershell
# 首次启用前预热历史缓存；只取行情，不需要 Web 服务
python -m autobuy.app --strategy sector_pullback --prewarm

# 常驻等待交易日 14:30 触发，模拟模式不发送买入 POST
python -m autobuy.app --strategy sector_pullback --simulate

# 仅在配置的尾盘窗口内立即执行一轮
python -m autobuy.app --strategy sector_pullback --once --simulate
```

参数统一在根目录 `config.py` 的 `SECTOR_AUTOBUY_CONFIG` 中设置：
默认 14:30 触发、15 分钟窗口、Top-3、每轮同行业最多 1 只；
保留严格版／平衡版 MA20 回踩、板块共振和盘中成交量投影。
沪深市场使用已有 Mootdx 依赖，自动下载并缓存通达信行业映射，
不依赖 StockDataMaster；北交所扫描暂不支持。

缓存位于 `<DATA_DIR>/sector_autobuy/`。首次预热较慢，可根据输出的
`timed_out` 和 `valid_stocks` 检查完成情况；超时结果不参与自动买入。
日线缓存与实时快照均按“股”计量，盘中未完成日线不写为完整历史。

打开 `miniqmt.bat` → **[2] 服务管理 → [w] 尾盘选股与买入控制**：
[1] 配置参数、[2] 预热缓存、[3] 模拟启动、[4] 实盘启动、
[5] 停止、[6] 状态、[7] 日志。预热与自动买入共用进程锁，
已有自动买入运行时不会再启动第二个任务。

配置页可修改默认策略、尾盘时点与窗口、Top-N、行业与账户持仓上限、
个股／板块公式、共振范围、大盘门禁、创业板／科创板权限、防重天数、
线程数及超时。输入先按根 `config.py` 的规则校验，再保存至项目 `.env`；
其他配置与 Token 保留。默认策略仍为原候选池。

`miniqmt.bat` 也支持直接转发命令：

```bat
miniqmt.bat sector-autobuy
miniqmt.bat autobuy-config
miniqmt.bat sector-autobuy-prewarm
miniqmt.bat sector-autobuy-start --simulate
miniqmt.bat autobuy-stop
```

选择尾盘“实盘启动”会显式设置子进程的实盘意图；选择“模拟启动”
或“缓存预热”则强制模拟，避免启动文案与配置模式不一致。
目标主程序的实盘模式、自动操作总开关和买入开关仍须满足执行条件。
直接运行尾盘/缠论任务时，`SECTOR_AUTOBUY_SIMULATION_MODE` 默认保持模拟；候选池使用其自身配置文件的模拟开关。

手动 CLI 启动时可通过
`MINIQMT_AUTOBUY_BASE_URL` 指定目标账号的 Flask 端口，Token 复用
`QMT_API_TOKEN`。一个进程只执行一种选股运行方式；联合模式在同一尾盘任务中合并两种算法。

手动 CLI 的实盘启用条件：设置 `SECTOR_AUTOBUY_SIMULATION_MODE=false` 后重启自动买入，
目标主程序处于实盘模式，并开启 `ENABLE_AUTO_OPERATION` 与
`ENABLE_ALLOW_BUY`。单笔金额优先使用 `AUTOBUY_POSITION_UNIT`，未配置时读取目标主程序当前 `POSITION_UNIT`；
尾盘请求经过 `validate_trading_signal()` 后进入自动买入资金预占路径。
`ENABLE_AUTO_TRADING` 继续控制原动态止盈止损等策略。

持仓、委托或账号状态异常时不下单；每次提交前重新核对账号和开关。
`data/autobuy.db` 中新增 `sector_runs`、`sector_attempts`，按账号、
交易日、触发时段和模拟模式隔离；原 `decision_log` 保存评分与跳过原因。
同一时段重启不会补买，模拟记录不影响实盘去重。HTTP 超时或响应不完整
记为 `unknown`，停止后续提交，并持续拦截该股；常驻服务只读核对准确关联的委托，无可靠证据时仍须人工核对。
`submitted` 表示请求提交成功，成交与止盈止损由主程序继续管理。

回归测试：`python test/run_integration_regression_tests.py --group autobuy`。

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
| [env.sector_both_allweather.example](../presets/env.sector_both_allweather.example) | 联合模式，独立门禁 |
| [env.sector_chan_conservative.example](../presets/env.sector_chan_conservative.example) | 缠论模式 |
| [env.sector_pullback_strict.example](../presets/env.sector_pullback_strict.example) | 严格板块共振，仅主板 |

只合并选定预设的键值到已有 `.env`，保留账号、Token 与其他配置，再预热、模拟验证并重启服务。预设不自动启用，也不会修改主程序止盈止损比例；附带回测收益未在本项目软件回归中复算。

## 无人值守运行

尾盘缓存默认在 08:50、13:40、15:40 检查补齐，使用根 `config.py` 的独立预热预算 `AUTOBUY_PREWARM_TIMEOUT_SECONDS`（默认 600 秒）；盘中实际预算不超过距离 14:20 的剩余秒数。交易扫描继续受扫描配置、120 秒信号有效期与 20 秒提交预留限制。联合预热的两路采集器均使用父任务传入的预热预算。

历史缓存包含校验和、数据口径、参数签名和已收盘日期，每 100 只股票保存检查点，并保留上一份完整快照。采集超时后回收子进程并有限续跑；等待期间阶段为“等待有限重试”，`next_retry_at` 与“下次任务”显示当前有效重试时间（精确到秒）。提交结果不明时只读对账。

更新调度代码或预热预算后，须按原账号、选股方式和模拟/实盘模式停止并重新启动 autobuy 父进程。刷新网页或仅新建行情子进程不能使父进程加载新逻辑。

尾盘控制页提供 [8] 启用恢复、[9] 停用恢复、[a] 执行恢复核验。优先注册当前用户的 Windows 计划任务；系统拒绝任务计划权限时，自动改用当前用户登录启动项与单实例恢复观察器，不要求管理员权限。任务在当前 Windows 用户登录后每分钟检查，恢复沿用已保存账号、地址、模拟/实盘模式与配置；10 分钟最多恢复 3 次。人工停止保存持久化意图，不会被任务重新拉起。未登录 Windows 时不执行该交互式任务。

状态区分模拟选中、委托提交与成交确认，停止后保留最后状态。业务和依赖日志各 3 MiB，分别保留 3 个备份；00:10 后非交易时段独立维护数据库并保留最近 7 份备份。未知提交不会仅因时间到期而删除。

状态文件原子替换在有限重试后仍失败时，常驻服务暂停新增任务，按现有调度和心跳周期重试；写入恢复后继续调度，人工停止仍有效。提交前的状态发布也必须成功，写入故障不会绕过防重或触发新委托。持续故障期间应结合日志和心跳年龄判断健康，不能仅凭 PID 或旧状态判为正常；退出收尾仍释放数据库和实例锁，状态写入错误不覆盖原始异常。

同一账号、服务地址、策略和模拟/实盘模式重启后，保留 `last_buy_result` / `last_buy_at`；已执行交易时点继续由数据库防重。交易日收盘后恢复时，尚未执行的 15:40 缓存任务可在实际恢复时间补跑，日志时间与任务完成时间以实际执行为准。

操作命令、配置和长期验收边界见[常驻运行说明](../docs/site/miniqmt/autobuy.md#unattended-runtime)。完整回归报告见[无人值守优化报告](../docs/plans/autobuy_unattended_report_20261210.md)。

控制台手动启动现在打开独立实时窗口，任务结束保留结果；自动恢复实例退出后关闭窗口，错误保留在状态和日志中。服务运行中 [2] 提交在线预热，重复请求合并并避开尾盘决策窗口；单独预热超时后从检查点有限续跑。状态页明确展示未触发选股、最近维护、接口不兼容和缓存原因。详见[窗口与在线预热](../docs/site/miniqmt/autobuy.md#unattended-runtime)。

运行日志已将状态心跳和显示频率分开：状态每 30 秒更新，状态不变时的等待摘要每 30 分钟一行，状态变化时及时提示；持续采集进度通常每分钟一行。任务开始、各策略/行情阶段首次进度、完成、异常和恢复仍及时显示；子进程警告合并计数后传回主窗口，选股结果显示门禁及无候选原因。诊断与验收见[日志审查报告](../docs/plans/autobuy_log_audit_report_20261211.md)。

<a id="joint-scan-timeout"></a>

## 联合扫描预算与生效方式

默认扫描配置上限 300 秒不等于交易扫描可运行 300 秒。实际预算还受“120 秒信号有效期－任务已耗时间－20 秒提交预留”限制，初始通常约 100 秒；预热另用 600 秒预算。日志 `预算=99.8s` 是该轮的实际约束。

2026-12-21 对标准日线增加数组清洗快速路径，保留日期、量价、高低价修正和全部指标规则，并保证输出不修改共享缓存。仅此清洗函数更新由后续新建的行情子进程加载；修改父进程调度、预算或筛选配置仍需重启父进程。

2026-12-28 进一步减少只读分析中的深复制、数组重复分配及缠论未使用指标计算，保留量价核验、默认清洗副本、全部信号字段与独立双快照。32 组固定样本与缠论结果对照通过；最终联合基准三轮为 13.21、13.79、11.82 秒，计入 80 秒模拟采集后均低于 100 秒总预算。完整含 fast 回归 4881 次通过，见[本轮验收](../docs/plans/ipc_joint_regression_report_20261228.md)。后续新建的行情子进程加载本次计算修复，修改父进程配置仍需正常重启。

最近选股以 `last_buy_result` / `last_buy_at` 判断；顶层 `completed` 可能对应预热或维护。扫描超时表示没有完整报告，不能解释为“无信号”，也不能用失败结果中的初始零值作为完整扫描统计。两路结果须完整返回，未知提交仍只读核对。

排查步骤、离线基准及验收边界见[联合扫描说明](../docs/site/miniqmt/autobuy.md#joint-scan-timeout)和[验收报告](../docs/plans/autobuy_joint_timeout_report_20261221.md)。

## 缠论与联合尾盘选股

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
缠论股票池按行业白名单生成。通达信行业前缀与板块指数的映射已纳入缠论缓存签名。
行业映射升级后，首次运行缠论或联合模式前请重新预热缠论缓存。原有 MA20 缓存可继续使用。
缓存继续校验版本、口径、日期、参数签名和校验和；联合模式要求两份缓存均就绪。
盘中报价不足时重新获取当日日线，不能把昨日缓存当作当前行情。最新 K 线无效或日期不符时不产生候选。
新缓存会沿用预热时点、检查点和上一份完整快照保护，超时后回收只读子进程并有限续跑。

### 调度与买入防重

缠论复用现有尾盘时点、选股数量、行业分散、持仓/委托与资金限制、大盘门禁及自动操作总开关。
行情子进程不携带交易令牌；真实交易仍由自动买入主进程调用现有服务端校验入口。
缠论趋势门禁由 `SECTOR_AUTOBUY_CHAN_MARKET_GATE` 独立控制，默认 `miniqmt_ma5`，不接受 `off`；门禁未通过时不提交缠论候选。是否提交委托仍由模拟模式与服务端交易开关共同决定。

联合模式同股合并一次，保留缠论买点证据及原公式标签，综合分按两者较高分加默认 10 分、最高 100 分。
同账号、日期和时点共用执行记录；切换模式不补买已执行时点，也不绕过未知提交保护。
未知结果继续使用原请求标识只读核对，不能因重启或更换选股方式重发。

`completed` 表示最近任务完成，须结合 `last_task_kind` 判断任务类型；最近选股结果与时间单独保存在 `last_buy_result` / `last_buy_at`。查看 `data/.autobuy_status.json` 或控制台时，按下表核对交易结果。

| 字段 | 含义 |
| --- | --- |
| `simulated` | 模拟选中，自动买入任务跳过下单请求 |
| `submitted` | 接口已确认提交委托，仍需核对成交回报 |
| `rejected` | 委托被拒绝。全部拒绝时，已完成任务的 `empty_reason` 为 `submission_rejected` |
| `confirmed` | 对账读取到 `fill_state=filled` 的股票 |
| `unknown_count` | 仍需核对的请求数，不能据此补单 |

模拟选股与 Web 内置模拟交易是两个独立开关。后者会执行模拟成交并保存流水。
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
