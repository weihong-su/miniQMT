# miniqmt_autobuy — 自动买入模块

基于外部候选池的自动选股买入服务。独立进程运行,定期从 SQLite 候选池筛选"运行日前最近 N 个交易日入池"的股票,做技术面买入条件检查,从通过者中随机选一只,**复用 web1.0 的买入 API 路径**下单,后续止盈止损交由主程序 `position_manager` 自动接管。

> 本目录(`autobuy/`)集中存放本模块的代码、配置与说明文档。运行数据仍写入项目根目录下的 `data/` 与 `logs/`。

## 架构(方案 B:独立进程)

```
python -m autobuy.app  (独立进程, 由 miniqmt.bat [j] 启动)
  ├ 常驻调度(每5s检查任务，30s心跳，daily / interval / both)
  ├ 候选池筛选(多表并集)          ── 读 ──► C:\github-repo\stockquant\chan.db
  ├ 大盘指数门禁                  ── 读 ──► 999999 / 399001 / 399005 日线 MA5
  ├ 防重过滤(前置)                ── 读 ──► 运行中 web /api/positions
  ├ 洗牌 + 惰性条件检查(命中即停)  ── 子进程 ──► data_manager / xtdata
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

## 大候选池的惰性求值

候选池可能数百只,而每轮只买 `max_buys_per_run`(默认 1)只。为避免对全部候选做昂贵的逐只行情/指标检查:
**先做大盘指数门禁 → 防重过滤 → 洗牌 → 顺序惰性检查,收集到所需数量即停**。对均匀洗牌列表取"前 k 个通过项",
数学上等价于在全部通过标的中均匀随机选 k 只,但通常只需检查少量标的即命中。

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

自动买入前会检查 `999999`、`399001`、`399005` 三个指数。只要任一指数最近一根 MA5 大于前一根 MA5,本轮才继续执行个股防重、条件检查与下单;若三个指数 MA5 都未向上,本轮直接结束且不下单。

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
| `app.py` | 进程入口 + 调度 |
| `__init__.py` | Python 包入口 |

## 配置说明(autobuy/miniqmt_autobuy.cfg)

### [pool] 候选池
- `db_path` — 默认 `C:\github-repo\stockquant\chan.db`
- `tables` — 多表并集,逗号分隔,默认 `stg_chan, zs_pool`
- `code_column` / `date_column` — 默认 `code` / `date`
- `latest_n_dates` — 每表取运行日前最近 N 个交易日(默认 2)

### [filter] 买入条件(均可独立开关 + 阈值可配)
- 大盘门禁: `999999` / `399001` / `399005` 至少一个指数 MA5 向上才允许自动买入
- 换手率 `>= min_turnover_rate`(默认 5%);`volume_unit_multiplier` 控制成交量单位换算(手→股填 100,已是股填 1)
- **近 N 日收盘量比**(默认开):近 `recent_volume_ratio_days`(默认 2)个**已收盘**交易日的量比
  **全部** `>= min_recent_volume_ratio`(默认 1.2)。第 i 日量比 = 第 i 日量 / 该日**之前**
  `volume_ratio_baseline_days`(默认 5)个交易日均量,每日独立回看。数据不足时判定**不通过**
- 盘中累计量比 `>= min_volume_ratio`(默认**关闭**):口径为当日**累计**量 / 前 5 日**全天**均量,
  分子分母时间跨度不对等 —— 盘中早段必然偏低,会把买入窗口隐式挤压到尾盘。已由上一条取代
- 涨幅 `>= min_pct_change`(默认关闭)
- MA8 方向向上;现价 `<= MA8 * max_price_to_ma8_ratio`(默认 1.07)
- MA20 区间:偏离度 `现价/MA20 - 1` 须落在 `[min_price_to_ma20_deviation, max_price_to_ma20_deviation]`
  内(默认 `[-3%, +5%]`,闭区间)。下界拦"跌离均线太远"(趋势走坏),上界拦"追高偏离太多"(回踩风险),
  与 MA8 的单边上限互补。历史不足 20 根时判定**不通过**(不静默放行)
- 涨停/停牌跳过
- **ST/\*ST/退市整理股跳过**(默认开):按**证券名称前缀**判定
  (`InstrumentStatus` 不可靠 —— 实测多数 ST 股该字段同样为 0)。
  理由:退市风险 + 跌停幅度受限(创业板 ST 为 20%),跌停板上止损常常无法成交,
  实际亏损会远超 `STOP_LOSS_RATIO`

### [risk] 风控(防重复买入同一只股票)
- `dedup_by_position` — 已持仓该股则跳过(查 web `/api/positions`)
- `dedup_window_days` — 历史 N 天内买过则跳过(0=当天,-1=永久)
- `max_buys_per_run` — 每次触发最多买入只数(默认随机选 1 只)
- 持仓查询失败时**本轮不下单**(安全优先,避免重复)。"查询失败"包含:网络异常、
  非 200 响应(401 Token 失败 / 500 服务端异常)、响应非 JSON、以及 200 但 `status=error`
  的业务错误 —— 这些都**不会**被误判为"空仓"
- `simulation_mode` — 模拟运行,见下

## 模拟运行模式

`simulation_mode = true`(或命令行 `--simulate`)时,**除不发送真实买入请求外,其余逻辑
完全照常**:候选池筛选、大盘门禁、防重过滤、条件检查、决策日志、买入历史落库、状态文件
全部正常执行,fail-safe 与各项门禁一个不少。

```bash
python -m autobuy.app --once --simulate     # 单次试跑,不动真实账户
python -m autobuy.app --simulate            # 持续调度试跑
```

- 模拟买入记入 `buy_history` 并标记 `is_simulation=1`,日志打 `[模拟] 应买入 ...`
- **模拟记录不参与实盘历史防重**：试跑不会挡住当天该股的真实买入；同一交易日、同一时段的执行占位仍防止重复运行。
- 状态文件 `data/.autobuy_status.json` 含 `simulation_mode` 字段,`[l]` 查看状态时可辨识

### [web] 下单通道
- `base_url` — 目标账号 web_server(多账号改端口);`api_token` — 对应 `QMT_API_TOKEN`
- 单笔金额沿用 web 端 `config.POSITION_UNIT`

### [schedule] 触发
- `mode` — `daily` / `interval` / `both`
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

手动单次触发(测试):`python -m autobuy.app --once --simulate`
或用试跑脚本(自动取 Token、可覆盖端口):`python scripts/autobuy_dryrun.py --port 50000`

## 复盘(data/autobuy.db)

- `buy_history` — 每次买入尝试(代码/时间/触发源/成功标志/HTTP状态/订单结果/金额/是否模拟),
  用于防重 + 资金复盘。`stock_code` 按 `600000.SH` 格式存储,防重查询
  `recently_bought_codes()` 统一归一成 6 位数字后返回,与 `app._dedup_filter` 的比较口径一致
- `decision_log` — 每轮**已检查**标的的条件明细(`reason_json` 记录各项实际值与通过判定)。
  注:惰性求值下只记录实际检查过的标的(命中即停),非全候选池

## 运行数据保留（v3.9.6）

主程序的定时维护默认保留 `decision_log` 90 天，失败或模拟买入尝试同样保留 90 天。成功实盘买入历史继续保留，确保 `dedup_window_days=-1` 的永久防重语义不变。

这些参数位于根目录 `config.py`。常驻自动买入服务独立调度数据库维护，与主程序通过维护锁和日期标记协调；先备份，再按保留策略清理，保护真实成功与未知提交的防重记录。

## 端到端验证

1. 编辑 `autobuy/miniqmt_autobuy.cfg`:确认 `chan.db` 路径与 `stg_chan/zs_pool` 表存在
2. 确保目标账号 web_server 已运行(默认 :5000)
3. `miniqmt.bat` → `[j]` 启动 → `[l]` 看状态 → `[m]` 看日志
4. 首次跑 `--once`,查日志:目标交易日与命中数、大盘指数门禁结果、洗牌后检查了几只即命中、下单结果;
   核对 `turnover_rate` 实际值确认 `volume_unit_multiplier` 单位是否正确

## 注意事项

- **依赖 web_server 在线**:autobuy 仅"下单"走 HTTP,需对应账号 web 服务运行
- **换手率单位**:`volume_unit_multiplier` 默认 100(假设 volume 单位为手),若数据源 volume 已是股需改为 1
- **科创板/创业板**:候选含 688/300/301,需账户对应交易权限;688 最小 200 股。无权限/不足时由 QMT 拒单并记日志,不影响流程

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
手动运行 `autobuy.app` 仍默认模拟，不因控制台选择而改写其安全默认值。

手动 CLI 启动时可通过
`MINIQMT_AUTOBUY_BASE_URL` 指定目标账号的 Flask 端口，Token 复用
`QMT_API_TOKEN`。一个进程只执行一种选股运行方式；联合模式在同一尾盘任务中合并两种算法。

手动 CLI 的实盘启用条件：设置 `SECTOR_AUTOBUY_SIMULATION_MODE=false` 后重启自动买入，
目标主程序处于实盘模式，并开启 `ENABLE_AUTO_OPERATION` 与
`ENABLE_ALLOW_BUY`。单笔金额仍使用目标主程序的 `POSITION_UNIT`；
尾盘请求经过 `validate_trading_signal()` 后进入自动买入资金预占路径。
`ENABLE_AUTO_TRADING` 继续控制原动态止盈止损等策略。

持仓、委托或账号状态异常时不下单；每次提交前重新核对账号和开关。
`data/autobuy.db` 中新增 `sector_runs`、`sector_attempts`，按账号、
交易日、触发时段和模拟模式隔离；原 `decision_log` 保存评分与跳过原因。
同一时段重启不会补买，模拟记录不影响实盘去重。HTTP 超时或响应不完整
记为 `unknown`，停止后续提交，并持续拦截该股；常驻服务只读核对准确关联的委托，无可靠证据时仍须人工核对。
`submitted` 表示请求提交成功，成交与止盈止损由主程序继续管理。

回归测试：`python test/run_integration_regression_tests.py --group autobuy`。

## 无人值守运行

尾盘缓存默认在 08:50、13:40、15:40 检查补齐，使用根 `config.py` 的独立预热预算 `AUTOBUY_PREWARM_TIMEOUT_SECONDS`（默认 600 秒）；盘中实际预算不超过距离 14:20 的剩余秒数。交易扫描继续受扫描配置、120 秒信号有效期与 20 秒提交预留限制。联合预热的两路采集器均使用父任务传入的预热预算。

历史缓存包含校验和、数据口径、参数签名和已收盘日期，每 100 只股票保存检查点，并保留上一份完整快照。采集超时后回收子进程并有限续跑；等待期间阶段为“等待有限重试”，`next_retry_at` 与“下次任务”显示当前有效重试时间（精确到秒）。提交结果不明时只读对账。

更新调度代码或预热预算后，须按原账号、选股方式和模拟/实盘模式停止并重新启动 autobuy 父进程。刷新网页或仅新建行情子进程不能使父进程加载新逻辑。

尾盘控制页提供 [8] 启用恢复、[9] 停用恢复、[a] 执行恢复核验。优先注册当前用户的 Windows 计划任务；系统拒绝任务计划权限时，自动改用当前用户登录启动项与单实例恢复观察器，不要求管理员权限。任务在当前 Windows 用户登录后每分钟检查，恢复沿用已保存账号、地址、模拟/实盘模式与配置；10 分钟最多恢复 3 次。人工停止保存持久化意图，不会被任务重新拉起。未登录 Windows 时不执行该交互式任务。

状态区分模拟选中、委托提交与成交确认，停止后保留最后状态。业务和依赖日志各 3 MiB，分别保留 3 个备份；00:10 后非交易时段独立维护数据库并保留最近 7 份备份。未知提交不会仅因时间到期而删除。

操作命令、配置和长期验收边界见[常驻运行说明](../docs/site/miniqmt/autobuy.md#unattended-runtime)。完整回归报告见[无人值守优化报告](../docs/plans/autobuy_unattended_report_20261210.md)。

控制台手动启动现在打开独立实时窗口，任务结束保留结果；自动恢复实例退出后关闭窗口，错误保留在状态和日志中。服务运行中 [2] 提交在线预热，重复请求合并并避开尾盘决策窗口；单独预热超时后从检查点有限续跑。状态页明确展示未触发选股、最近维护、接口不兼容和缓存原因。详见[窗口与在线预热](../docs/site/miniqmt/autobuy.md#unattended-runtime)。

运行日志已将状态心跳和显示频率分开：状态每 30 秒更新，状态不变时的等待摘要每 30 分钟一行，状态变化时及时提示；持续采集进度通常每分钟一行。任务开始、各策略/行情阶段首次进度、完成、异常和恢复仍及时显示；子进程警告合并计数后传回主窗口，选股结果显示门禁及无候选原因。诊断与验收见[日志审查报告](../docs/plans/autobuy_log_audit_report_20261211.md)。

## 缠论与联合尾盘选股

尾盘无人值守任务新增三种选股方式。默认仍为“尾盘板块共振”，候选池默认策略也保持原设置：

| 配置值 | 窗口、状态与日志名称 | 行为 |
| --- | --- | --- |
| ma20_pullback | 尾盘板块共振 | 原有尾盘公式 |
| chan_f6b | 缠论 | 缠论新确认买点选股 |
| both | 尾盘板块共振＋缠论（联合） | 两种算法合并候选，同股仅保留一条 |

控制台进入 **[2] 服务管理 → [w] 尾盘选股与买入控制 → [1] 功能配置**：
[h] 选择选股方式，[i] 设置缠论强底分型反弹比例，[j] 设置历史根数。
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
选择“缠论”不会自动关闭大盘门禁，也不会自动启用实盘。

联合模式同股合并一次，保留缠论买点证据及原公式标签，综合分按两者较高分加默认 10 分、最高 100 分。
同账号、日期和时点共用执行记录；切换模式不补买已执行时点，也不绕过未知提交保护。
未知结果继续使用原请求标识只读核对，不能因重启或更换选股方式重发。

`completed` 表示该轮调度结束。查看 `data/.autobuy_status.json` 或控制台时，按下表核对交易结果。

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
