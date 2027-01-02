# Changelog

本文件记录 miniQMT 项目所有重要变更，格式遵循 [Keep a Changelog 1.1.0](https://keepachangelog.com/zh-CN/1.1.0/)。从 v2027.1 起采用年度发布编号；历史 3.x 版本沿用 [SemVer 2.0.0](https://semver.org/lang/zh-CN/)。

> 本文件是 **唯一的变更记录源**。文档站 `/changelog/` 页面通过 `include-markdown` 引用本文件，请在此处直接编辑。

## [Unreleased]

### Added

- autobuy 自动选股增加 Mootdx 请求后换节点、按能力持久冷却和受限持续恢复；个股完整历史可经本机单采集服务降级到 Tushare，统一限流、持久缓存、并发去重及按交易日分页续传。仅改变 autobuy 行情链路，主程序数据源与交易通道保持原样。
- 控制台新增 `autobuy-market-status`、`autobuy-market-check`、`autobuy-history-serve`；尾盘页 [f/g/h] 提供行情状态及两路只读验证。历史服务使用独立读取凭证，单 Token 不复制到其它公网机器，缺失盘中必要行情仍阻断交易。

### Fixed

- autobuy 独立电脑无 Token 冷启动时，以随代码携带的权威 SSE 日历快照补齐缓存，修正 2027-01-02 将元旦误当完成交易日的问题；保留已有权威记录，过期行情及日历不可信仍拒绝通过。无 Token 的日历 worker 不导入或访问 Tushare，不增加多机 Token 使用。
- autobuy 本地前复权兼容 Mootdx 0.11.7 的公开接口变化：固定复用本地除权算法，归一事件日期，避免 DataFrame 参数错位及隐式新浪因子请求；无效除权日期拒用，保留旧版计算口径和输入隔离。新增 7 项 TDD 回归，并用新旧依赖组合验证。
- 大 QMT 原生订单/成交查询沿用成功的大小写参数，并兼容标记及柜台编号的空值回退；没有唯一柜台关联时持久化节流诊断，`producer.json.exports.orders` 提供查询健康记录。执行器升级至 `2026.12.28.1`，仍须在模型交易编辑器中重新加载，未知委托不重发、不伪造终态。
- 联合 autobuy 在完成全部校验后减少只读分析的深复制、数组分配与调用开销；F6b 省去不参与买点/评分的布林带，保留独立双快照。扫描规模、100 秒基准预算、120 秒信号时效及 20 秒提交预留不变。

### Tests

- 独立电脑日历冷启动修复最终完整隔离回归：40 组、218 次模块执行、5081 次用例执行全部通过；唯一覆盖 153 模块、3375 个测试 ID，失败、错误、跳过和加载失败为 0。新增 14 项，485 天快照校验、无 Tushare 的 0.11.7 真实只读验证通过；483 个 Python 文件与受测副本一致。首轮测试隔离失败与修正后的同进程 179 项复验分别保留，见[修复验收](https://github.com/weihong-su/miniQMT/blob/main/docs/plans/autobuy_calendar_report_20270102.md)。
- Mootdx 0.11.7 兼容修复最终完整隔离回归：40 组、218 次模块执行、5053 次用例执行全部通过；唯一覆盖 153 模块、3361 个测试 ID，失败、错误、跳过和加载失败为 0。新增 7 项先红后绿，新旧 SDK 专项各 41 项通过，0.11.7 日志所列依赖组合真实只读验证通过。见[修复验收](https://github.com/weihong-su/miniQMT/blob/main/docs/plans/autobuy_mootdx_compat_report_20270102.md)。
- 自动选股行情容错与控制台同步最终完整隔离回归：40 组、218 次模块执行、5039 次用例执行全部通过；去重 153 模块、3354 个测试 ID，失败、错误、跳过和加载失败均为 0。新增行情恢复 34 项、控制台 8 项均先红后绿，专项与完整回归不相加；482 个 Python 文件与最终受测副本一致。见[本轮同步验收](https://github.com/weihong-su/miniQMT/blob/main/docs/plans/autobuy_market_console_publish_report_20270101.md)。
- 2026-12-28 最终完整隔离回归：40 组、212 次模块执行、4881 次用例执行全部通过；去重覆盖 150 个模块、3271 个用例，失败、错误、跳过和加载失败均为 0，成功率 100%。首轮 4879 次中 1 项超时，修复后新增数值与所有权回归并重新执行整轮；专项及历史失败不混入最终统计。
- 新增 18 项原生 IPC 回归及 4 项计算回归，包含 32 组固定信号和 10 组缠论字段对照；最终三轮真实引擎联合基准为 13.21、13.79、11.82 秒。见[验收报告](https://github.com/weihong-su/miniQMT/blob/main/docs/plans/ipc_joint_regression_report_20261228.md)。

### Documentation

- 补充自动选股行情容错、单 Token 本机部署、凭证与 Web 状态边界、控制台诊断和回滚说明；同步 README、快速入门、架构、配置示例、网站导航及 Web1.0 文档。其它公网实例、盘中 Tushare 板块灾备和真实交易日连续运行未计为已验收。
- 同步项目总览、快速入门、开发指引、自动买入、IPC、Web 和测试说明；历史正式发布统计保持原日期与口径。

## [2027.1] - 2026-12-25

**版本代号：圣诞版**。本版汇总 v3.9.9 后的自动买入、缓存、状态恢复及交易诊断修正；版本文件、控制台和文档统一升级，交易模式与保护参数不变。

### Added

- 候选池增加评分选股、盘中现价均线、换手率/量比/涨幅上限、上影线、均线排列及 20 日涨幅过滤；提供 OptA2 与外部缠论候选池适配模板。
- 尾盘增加缠论独立门禁、最低评分和联合门禁策略；控制台配置页新增 [k]/[l]/[m]，提供三份可选环境预设。
- 自动买入增加 `.env` 独立单笔额度 `AUTOBUY_POSITION_UNIT`；未配置或留空时实时沿用目标主程序当前 `POSITION_UNIT`，非空无效值拒绝下单，手动买入额度保持独立。

### Changed

- 候选池默认配置合入 OptA2：交易日 14:40、评分模式、最多扫描 50 只、每轮最多 1 只，三个指数至少两个 MA5 向上。
- 尾盘默认仍保留 `ma20_pullback`；默认全 A MA34 门禁、最低评分 50、持仓及在途上限 5、不扫描科创板。缠论门禁默认 `miniqmt_ma5`，配置不再接受 `off`，联合默认 `independent`；任一路行情失败或日期不一致仍阻断本轮，原请求防重和时效校验保留。
- 缠论一级共振要求行业触发回踩或双买点共振，单纯行业多头不自动升级为一级。

### Fixed

- 状态文件原子替换持续失败时，暂停新增任务、按既有周期重试，写回成功后恢复调度；异常报告及退出收尾不再因状态写入失败掩盖原始故障。同账号、地址、策略和模式重启后保留最近买入结果，继续使用数据库防重。
- 盘前等待测试将时间模拟限定在模块本地，加入无关后台线程干扰验证，保留原睡眠次数及不写快照断言。
- 优化联合 autobuy 标准日线的重复清洗开销，保留量价过滤、高低价修正、数值类型与缓存隔离；默认约 100 秒扫描预算、120 秒信号时效和 20 秒提交预留不变，后续新建行情子进程加载修复。
- 缠论门禁默认与缺省回退改为 `miniqmt_ma5`，配置及控制台拒绝 `off`，同步联合/缠论预设。旧配置需迁移后正常重启，恢复快照不静默覆盖。
- Tushare 个股历史及候选池指标按日期升序计算；个股复权因子可用时调整开高低收，不可用时保留原价。
- 尾盘共振、缠论及联合预热使用独立 `AUTOBUY_PREWARM_TIMEOUT_SECONDS` 预算（默认 600 秒），父进程和两路采集器不再被扫描配置限制为 300 秒；盘中仍在 14:20 截止，交易扫描保留信号有效期和提交预留。
- 预热退避期间保留“等待有限重试”，下次任务显示持久化重试时间（精确到秒），过滤已完成、跨日、其他实例、次数耗尽和不可调度的请求，避免错误显示次日任务。

### Documentation

- 补充联合扫描预算、超时排障、最近买入与后台任务状态的区别，以及父进程配置更新和行情子进程代码更新的生效边界；同步项目、Web1.0、Web2.0 部署和在线说明。
- 更新 OptA2 默认值、模板启用、尾盘独立门禁、Web 开关与配置边界及当前主分支测试统计；上述补丁统一纳入 v2027.1 圣诞版，历史验收日期和统计仍分别保留。
- 同步项目总览、快速入门、开发指引、模块说明，以及 Web1.0、在线自动买入、Web 前端、配置、无人值守和测试文档；明确预热与扫描预算、模拟选中与成交的区别及父进程重启要求。

### Tests

- 2026-12-25 圣诞版发布验收：隔离模拟环境重新执行全部分组及 fast，40 组、210 次模块执行、4836 次用例执行全部通过；唯一覆盖 148 模块、3226 用例，失败/错误/跳过/加载失败均为 0，比 v3.9.9 的 4513 次增加 323 次。控制台中文代号、Web 页面版本、严格文档构建和旧会话缓存升级另行核验。见[发布报告](https://github.com/weihong-su/miniQMT/blob/v2027.1/docs/plans/release_v2027.1_report_20261225.md)。
- 2026-12-22 状态恢复新增 12 项回归，覆盖真实 Windows 读锁、持续占用、恢复、异常退出、人工停止与交易防重；盘前测试隔离修正另有并发干扰验证。
- 2026-12-21 联合扫描清洗及文档同步完整回归：40 组、209 次模块执行、4822 次用例执行全部通过，去重 147 模块、3213 用例，失败/错误/跳过/加载失败均为 0。新增 13 项验证数值等价、缓存隔离、完整两路结果与原扫描预算；真实缠论离线基准在计入 80 秒模拟前置耗时后为 95.31 秒，不代表未来网络耗时上限。见[本轮验收](https://github.com/weihong-su/miniQMT/blob/main/docs/plans/autobuy_joint_timeout_report_20261221.md)。
- 2026-12-21 自动买入独立额度完整回归：40 组、208 次模块执行、4809 次用例执行全部通过，去重 146 模块、3200 用例，失败/错误/跳过/加载失败均为 0；相关六模块专项 337 项通过，与完整回归不累加。新增 10 项验证独立额度、当前配额回退、无效值拒绝和防重/手动买入边界。见[本轮验收](https://github.com/weihong-su/miniQMT/blob/main/docs/plans/autobuy_position_unit_report_20261221.md)。
- 2026-12-21 缠论门禁补丁完整回归：40 组、208 次模块执行、4797 次用例执行全部通过，去重 146 模块、3190 用例，失败/错误/跳过/加载失败均为 0。门禁专项 15 项，包含有候选时阻断提交、旧快照拒绝和无效输入不写配置。见[本轮验收](https://github.com/weihong-su/miniQMT/blob/main/docs/plans/chan_market_gate_patch_report_20261221.md)。
- v1.3 首轮（2026-12-20）完整隔离模拟回归：40 组、208 次模块执行、4794 次用例执行全部通过，去重 146 模块、3187 用例；失败、错误、跳过、加载失败均为 0。新增尾盘补丁专项 12 项，包含评分边界与关闭趋势门禁后的行情保护。见[补丁验收记录](https://github.com/weihong-su/miniQMT/blob/main/docs/plans/sector_autobuy_opt_patch_report_20261220.md)。
- 2026-12-17 新增预热预算与重试状态专项 20 项，包含真实行情工作子进程执行双路缓存落盘；完整含 fast 回归 40 组、204 次模块执行、4695 次用例执行全部通过，去重覆盖 143 模块、3130 项，失败/错误/跳过/加载失败均为 0。详见[尾盘审查与修复报告](https://github.com/weihong-su/miniQMT/blob/main/docs/plans/autobuy_close_review_report_20261217.md)。

## [3.9.9] - 2026-12-12

本版接入 XtQuantManager 文件 IPC 后端，补齐控制台四通道选择、账号后端配置、只读诊断及原请求核对，并发布此前主分支的自动买入常驻与尾盘改进。

### Added

- 缠论作为无人值守 autobuy 的直接任务选项，支持控制台默认任务选择、缠论模拟/实盘启动及独立预热命令，运行信息统一显示“缠论”。保留原默认，联合模式仍可选。
- 缠论独立 800 根前复权缓存、包内 MIT 计算核心、双快照新确认买点和同股合并；恢复保留任务，切换任务共用未知委托防重。
- 完整回归同时报告原分组执行次数与唯一用例数，零用例、跳过或加载失败不再显示全部通过。
- XtQuantManager 新增按账号选择的文件 IPC 后端、持久请求台账、真实分笔回报与主程序记账闭环；保持旧账号默认直连。
- miniqmt.bat 新增 xqm-backend（默认预览、停机应用）、xqm-ipc-status（只读诊断）、xqm-request（原请求只读查询），服务页对应 [x]/[y]/[z]；通道总控 [7] 选择 HTTP 网关。
- 新增尾盘板块共振选股及控制台 [2] → [w] 配置、预热与启停入口，复用现有 Mootdx 行情和 Flask 买入执行器。
- 自动买入增加应用级单实例锁、持久化任务与账号/模式快照、心跳、优雅停止和当前 Windows 用户登录后的恢复任务。
- 尾盘缓存定时预热、校验和/参数签名、增量检查点与完整快照回退；行情采集使用可回收的只读子进程。
- 增加自动买入请求台账、协议能力声明和按账号查询回执接口；未知提交不盲目重发。

### Changed

- 通道总控改为直连/HTTP 网关/文件 IPC/RPC 四选一，统一保存互斥开关并显示环境变量冲突；内嵌网关由主程序负责策略，独立网关实际透传策略配置。
- CLI 帮助和版本查询不再因账号配置缺失而暂停；控制台版本来自统一 release_version.json。
- 候选池与尾盘来源统一经过自动操作/买入开关、信号时效、账号、模式、持仓及资金预占校验；手动交易继续使用原入口。
- 自动买入独立执行数据库维护，先备份、分批清理并保护真实成功及未知防重记录；业务与依赖日志分别轮转，状态区分模拟选中、委托提交与成交确认。

### Fixed

- 尾盘等待日志与状态心跳分开限频，集中报告任务结果、门禁及空结果原因；行情子进程警告脱敏传回主窗口并去重计数，补齐部分行情缺失、卡顿和异常退出详情。
- 大盘门禁只使用与本轮同日的指数，过期指数不能放行；新增日志与日期保护回归，2026-12-11 完整执行 39 组、187 次模块、4347 次用例全部通过。
- 尾盘服务、手动预热和自动恢复使用独立实时窗口；明确显示旧协议阻断、缓存检查点及后台任务结果，运行中可提交串行在线预热，单次任务超时后有限续跑。
- 恢复任务限定当前域账号，任务计划权限不足时使用当前用户登录启动项与单实例观察器；退出结果窗口释放日志句柄，自动恢复实例退出不累积窗口。
- 修正同步互斥回归的全局 SQLite mock 隔离，保留原并发与总次数断言并加入无关连接验证；2026-12-11 完整回归 4333 次全部通过，首轮干扰失败与修正过程保留在报告中。
- 防止恢复启动覆盖人工停止意图，以及心跳读取进度与工作进程回收之间的竞态。
- Windows 原子文件替换遇到短暂占用时有限退避，持续失败保留旧完整文件并清理临时文件。

### Documentation

- 同步项目总览、快速入门、架构/开发指引和在线 Web、API、配置、数据维护及测试说明。

### Tests

- v3.9.9 正式发布前按原回归器 --all-with-fast 实际执行：40 组、197 次模块、4513 次用例全部通过，比 v3.9.8 的 4188 次增加 325 次，失败/错误/跳过/加载失败均为 0。另保留唯一口径与 140 项网关补充验证；此前约 3000 是开发阶段去重统计，不能直接与完整执行次数比较。报告见 [正式发布验证](https://github.com/weihong-su/miniQMT/blob/main/docs/plans/release_v3.9.9_republish_report_20261212.md)。
- 2026-12-10 在隔离模拟环境运行完整回归（含 fast）：39 组、185 次模块执行、4310 次用例全部通过，失败/错误/跳过/加载失败均为 0，耗时 1333.09 秒。
- 90 天虚拟时钟、100 次采集与进程回收、Windows 资源检查及真实行情预热通过；缓存覆盖率 99.94%，检查点续跑补采 4026 只，热缓存检查约 2.27 秒。7 天实机连续验收尚未完成，未安装真实计划任务。


## [3.9.8] - 2026-12-03

本版完善网格 LIFO 资金占用一致性、大 QMT 执行器退避、IPC 单股停顿健康隔离与心跳独立展示、盘前快照等待、部署环境校验及 Agent 技能集。

### Added

- 新增 `skills/` 技能集与 `skills/miniqmt-toolkit/scripts/mqt.py` 运维工具（涵盖环境搭建、券商对接、运行控制、交易通道、变更升级、无人值守与 Web 网关），配套沙盒桩与单元测试。

### Fixed

- 网格卖出匹配到 LIFO 买入批次时，在同一事务内以未平仓买入成本 `open_cost`（受 `max_investment` 上限保护）同步更新 `current_investment` 并回读至内存会话，消除运行时按卖出成交额扣减与盘前/重启账本重建之间的每日漂移；无买入批次的底仓卖出保持原降级口径。
- 大 QMT 执行器 `QMT_trade_executor.py`（`2026.12.02.1`）对单账号连续快照失败（默认 3 次）增加退避冷却（默认 300 秒）并缓存首次成功的 VBA 大小写查询形态，防止未登录或废弃账号在 QMT 主线程反复阻塞；保持纯 ASCII 兼容 QMT GBK 编辑器。
- IPC 快照读取瞬态 `PermissionError` / `WinError 32/33` 升级为 5 次线性退避重试（基数 20ms，总窗口约 300ms），与生产端原子替换退避对称；持续冲突或来源过期仍严格拒绝。
- 盘前步骤 `[9/10] 开盘快照` 在 IPC 实盘模式下检测到 `account.json` 早于 `09:25:00` 时，短暂轮询等待集合竞价后新快照（上限 35 秒且不越过盘前补偿窗口），减少跨定盘边界采样造成的开盘净值差额。
- 零点日志清理自动跳过活动主日志文件（`LOG_CLEANUP_PROTECTED_NAMES` 与 `account_*.log`），仅清理历史轮转副本；Windows 文件占用降级为 `WARNING` 且保留完整路径与错误信息。
- 统一 `easy_qmt_trader`、`_qmt_trader_base` 与 `QmtIpcTrader` 的 `select_slippage()` 精度取整（股票 2 位、基金/可转债 3 位），消除实盘委托浮点尾数；合并 `PositionManager.update_position()` 同次最高价变更的重复 INFO 日志。
- 修复部署安装与环境检查问题，精简日志模块名并明确历史成交去重提示。

### Changed

- IPC 模式下 `quotes.json` 文件本身新鲜、仅单股源时间超过 15 秒（冷门股无成交/盘口不动）时，仍严格跳过信号检测，但不计入 `QMT_IPC` 通道健康失败评分；监控日志降为 `DEBUG`（含开盘/午盘 10 秒过渡期降噪），真实拦截次数与最大停顿年龄独立记录到 `/api/market/health` 的 `stale_quotes`。
- 心跳报文将「单股停顿」拆分为独立行（紧随「行情健康」行之后，无停顿时不打印），避免「行情健康」一行过长。

### Documentation

- 同步更新 IPC 指南、配置参考、无人值守运行、Web API、web1.0 说明、web2.0 部署说明、网格交易、部署手册、FAQ、架构说明、快速入门、开发指引与测试文档。

### Tests

- 2026-12-03 使用 Anaconda `python39`，在虚拟账户、模拟模式的独立源码副本执行 `--all-with-fast`：**39 组、180 次模块执行、4188 次用例执行，全部通过、0 失败、0 错误、0 跳过，成功率 100%**，耗时 1224.16 秒。统计含 fast 重复覆盖。
- 新增 `test/test_runtime_ops_20261202.py`（网格账本零漂移、大 QMT 退避、IPC 线性退避、单股停顿隔离、盘前快照等待、日志清理保护、滑点取整与心跳单股停顿独立行）并纳入 `priority_optimization` 与 `fast` 组。

## [3.9.7] - 2026-11-27

本版完善大 QMT 文件 IPC、启动回报处理、跨日账本、自动买入预占与 Web 状态说明。

### Added

- IPC 导出账户、报价、生产端诊断与订阅状态，Web 可分别查看连接、快照、单股报价及交易就绪状态。
- 交易执行器内部实盘自动买入（含网格）增加单股全持仓及在途预占约束，未知提交保留预占，成交数量未同步时继续核对。
- 新增精确重复流水修正工具：默认预览，应用前一致性备份；仅在身份、日期和价量证据完整时排除重复行，同事务记录审计。

### Fixed

- 持仓管理器先完成内存与共享状态初始化，再连接和注册回调，最后启动同步线程；管理器与执行器单例串行发布，避免启动回报访问未创建的锁或重复构造对象。
- IPC 未注册消费者时不确认已投递；委托回调失败保留重试，历史回执不会在注册空窗被提前消耗。
- 大 QMT 具备原生接口时通过主线程读取账户、行情、委托与成交，执行原生下单和撤单；心跳与实际导出成功时间分别诊断。
- 对账按实际成交日、账号、委托、证券和方向隔离；聚合网格与分笔通过成交编号核对，历史补录不会删除今日同号占位。
- 资产恒等式计入冻结资金，资产与估值差额只告警；盘前快照仅在补偿窗口重试，盘后重启保留已有收盘快照。
- 指数历史遵循统一源路由，使用 Tushare `index_daily` 和 Mootdx 指数接口；历史不足时不生成 MACD 建议，有缓存时标明原始日期。
- 固定股数网格买入按整单预算拒绝，卖出按实际可卖整手裁剪；预算不足的重复信号及关闭自动交易后的重复提示降噪。
- IPC 瞬态读取冲突额外重试 2 次、间隔 20 毫秒，成功后仍校验账号和来源时间；账户刷新失败保留原金额及源时间并标记陈旧。
- Web1.0 分开显示账户新鲜度、参考行情、财务待复核与历史缓存；交易列表排除 `superseded` 行。

### Documentation

- 同步项目总览、快速入门、架构和开发指引，以及 Web1.0、在线前端/API、IPC 部署、配置、网格预算、交割单与测试说明。
- 明确内部自动策略与 Web 手动买入路径的边界，说明单股持仓上限与网格 lot 成本预算的差异。
- 源码文件更新后需重启相应进程加载，使用启动日志的 `code_id` 核对；回归通过与实盘进程已加载分别记录。

### Tests

- 2026-11-27 使用 Anaconda `python39`，在虚拟账户、模拟模式的独立源码副本执行 `--all-with-fast`：**39 组、178 次模块执行、4121 次用例执行，全部通过、0 失败、0 错误、0 跳过，成功率 100%**，耗时 1265.92 秒。统计含 fast 重复覆盖。
- 新增启动时序专项 15 项、扩大回归 807 项全部通过；真实数据库副本中的 4 委托、6 分笔连续重放 3 轮，391 条原记录一致、新增流水为 0，没有真实试单或撤单。

## [3.9.6] - 2026-10-31

本版本完善部分成交与撤单重挂闭环，统一实盘限价委托和可卖数量校验，补齐 Web 持仓提示与长期运行数据的保留机制。

### Added

- 新增运行产物清理入口 `scripts/cleanup_runtime_artifacts.py`：默认预览完整路径、规则与容量，支持先做一致性备份、再执行清理并输出前后业务表摘要。
- 新增运行事件按月归档、模拟成交和失败/模拟买入尝试的保留策略；成功实盘买入历史继续用于永久防重。
- 新增可卖数量与受限原因回归、限价委托回归、运行产物保留与归档安全回归，并纳入完整集成测试。

### Fixed

- 部分成交不再提前结束委托跟踪；按成交编号去重，撤单后仅对剩余数量重挂，首次止盈状态等待完整成交确认。
- 网格按委托聚合落账时保留真实分笔的成交时间、成交编号和分笔数；重复回报不重复记账。
- 撤单回调与网格重挂不再在持锁路径等待异步下单回报，避免互相阻塞。
- 实盘下单使用限价委托，显式报价按当日涨跌停范围校验；废单重挂遵守次数上限，网格撤单重挂计数不再随新委托丢失。
- 各交易通道统一按真实可卖数量校验；可卖量缺失、失效或查询失败时暂停自动卖出，不使用总持仓替代。受限持仓处于止损区间时暂停自动补仓。
- 持续受限、重复信号与非交易时段状态日志降噪；净值快照增加复查与质量标记，避免估值时点偏斜被直接当作已核实结果。
- 回归备份改用 SQLite 一致性备份，包含已提交 WAL 数据；校验成功后才淘汰超限旧备份，备份失败时停止后续测试环境清理。
- Windows 下重复导入回归运行器时调整现有输出流编码，避免重复包装底层句柄导致完整回归在汇总阶段中断。

### Changed

- 回归备份每个源库保留最新 10 份；确认结束的完整测试产物最多保留 5 次且不超过 30 天，报告和必要复现证据保留 180 天。运行中的任务、完成状态不明的目录和原始源码包受到保护。
- 运行事件在线保留 365 天、按事件月份归档保留 1095 天；模拟成交及失败/模拟买入尝试保留 90 天。持仓快照、净值快照及活跃网格账本沿用各自规则。
- web1.0 使用随项目提供的 Tailwind CSS，无需运行时访问 CDN；修改页面类名后在开发机重新构建样式，Flask 自动为样式和脚本添加缓存版本参数。
- web1.0 / web2.0 的“可用”列通过悬浮提示说明不可卖数量及受限原因，不额外占用持仓表列。

### Documentation

- 更新项目总览、快速入门、架构、配置与数据库维护说明，以及 Web 前端、Web API、自动买入和测试文档；补充版本重建、部分成交展示、受限状态和清理入口的使用边界。

### Tests

- 2026-10-31 使用 Anaconda `python39`，在隔离源码副本执行 `--all-with-fast`：**38 组、172 次模块执行、3867 次用例执行，3867 通过、0 失败、0 错误、0 跳过，成功率 100%**，耗时 1177.21 秒。fast 与专项组包含重复覆盖，次数不代表互不重复的测试数。

## [3.9.5] - 2026-10-15

> 本版本把**交易日判定收敛到唯一日历**（消除长假被当成交易日的整段误判），
> 并修复**推送通道失效下的成交流水缺失** —— 后者暴露的不是回调本身，而是
> 「兜底路径也有窟窿」：一笔委托只记首笔分笔、外部成交无人记账。

### Added

- **统一交易日历 `trade_calendar.py`（全仓唯一口径）**：新增根目录模块，启动时从 Tushare `trade_cal` 拉取 A 股交易日历并落本地缓存 `data/trade_calendar.db`（回看 30 天 + 前推 370 天，运行期只读不联网、进程内按日缓存）。对外提供 `is_trading_day` / `is_trading_day_confident` / `recent_trading_dates` / `previous_trading_day` / `next_trading_day` / `trading_days_between` / `refresh`。主程序 (`main.py`) 与自动买入服务启动时各刷新一次。
- **自动买入启动日志**：启动时记录 PID、运行方式（实盘/模拟）、候选池与表、调度参数、风控参数，以及交易日历的来源与覆盖范围；无法取得权威日历时打 WARNING（每日去重）。
- **成交流水对账补流水 `TradingExecutor.reconcile_missing_trades()`**：以当日成交查询为准补齐缺失流水，挂在持仓同步之后（本进程首次成功同步 + 每次发现新增持仓各触发一次）。判重按**委托**逐层收敛——该委托已入库量合计 ≥ 成交合计则整单跳过（网格按委托聚合落一行，逐笔比对会重复入账），否则按「价+量」多重集抵扣；幂等。这条同时兜住**外部成交**（QMT 客户端策略单/手工单原先只在回调里识别）。
- **网格卖出冷却的价格豁免窗口**：新增 `GRID_SELL_COOLDOWN_PRICE_EXEMPT_SECONDS`（默认 30 秒），触发价高于上次成交价 `GRID_SELL_COOLDOWN_PRICE_THRESHOLD` 时按该窗口放行。
- **`test/test_trade_calendar.py`**：日历本体与各调用点的节假日回归（已登记进完整集成测试清单）。

### Changed

- **交易日判定全部收敛到 `trade_calendar`**：原先分散在各模块的“周一至周五”口径逐一替换 —— `config._is_in_trade_schedule` / `get_continuous_trading_seconds`（并删除 `TRADE_TIME`/`CONTINUOUS_TRADE_TIME` 的 `trade_days` 周内日列表，DEBUG 全周模式改用显式 `ignore_trade_calendar` 开关）、`settlement_db`（删除自带的 `stock_daily_data` 反推日历）、`premarket_sync`、`data_manager._get_completed_history_end_date`、`utils.get_trading_days`、`autobuy`（其日历模块迁到根目录，不再自带实现）。
- **自动买入触发时刻 14:45 → 14:40**：原时点距 15:00 收盘仅 15 分钟，容错空间不足。
- **交易日历取数失败不再写降级数据**：避免用“周一至周五”的近似值覆盖已有的权威日历；降级状态改由日志告警暴露，覆盖范围外的日期逐日返回“不可信”标记。
- **`settlement_db.should_run_close_snapshot` 简化**：移除恒为 False 的 `(not confident) and weekday < 5` 死代码分支（`confident=False` 时 `trading` 恒等于 `weekday < 5`，该分支永远不可达）。
- **委托超时检查前置到空仓 `continue` 之前**：委托独立于持仓列表，“没有持仓”不等于“没有在途委托”，而清仓往往正是那笔挂单造成的。
- **首次止盈卖出量改为按执行时刻的可用持仓重算**：信号里的 `volume` 只是检测时刻快照，策略线程单股消费周期可达 10+ 秒，其间网格或其它策略可能已卖出同一只股票（`TradingStrategy._resolve_sell_base_volume`，读不到才退回快照）。
- **网格卖出冷却的价格豁免时间门 150 秒 → 30 秒**：原 `sell_cooldown // 2` 会把网格重建后新档位的合法卖出一并拦下；总冷却期仍为 300 秒。冷却日志同时补上已过秒数、触发价与上次卖出价，不再只留一句“卖出冷却中”。

### Fixed

- **长假被当成交易日**：交易日判定原先按“周一至周五”处理，2026-10-01 国庆长假首日被当成交易日 —— 自动买入服务全天每 30 分钟空跑一轮完整筛选，`config.is_trade_time()` 放行下单窗口，`get_continuous_trading_seconds()` 把长假计入委托超时。现统一由交易日历判定；自动买入 daily 触发被跳过的日志也会区分“今日休市”与“非交易时段”，不再一律记成“非交易时段”。
- **“本轮为什么不买”无法从日志回溯**：无标的通过条件时原先只记 DEBUG（文件日志为 INFO），现补一条带失败原因样本的 INFO 记录。
- **清仓后成交流水丢失**（2026-10-08 实盘 300792 止损卖出 3700 股）：持仓于 13:51:16 清零后监控循环进入 `positions_df.empty` 分支并 `continue`，而 `check_pending_orders_timeout()` 位于循环尾部被整段跳过 —— 该委托此后既无超时检查、也无撤单、也无成交兜底确认，流水从未落库（券商资金流比本地库多出 93,203 元）。
- **分笔成交只落首笔**（2026-10-15 实盘）：`confirm_live_order_filled()` 遍历当日成交时**首笔命中即返回**。止盈单 2014314498 实际 4 笔分笔（800+1500+1100+200=3600 股），只入库 800 股，2800 股 / 38,332 元无流水。
- **外部成交没有流水入口**（2026-10-15 实盘）：002961 于 09:50:05 由 QMT 模型交易买入 5700 股 / 79,492 元，系统 09:50:13 只发现持仓、没写流水——外部成交只在回调里识别，回调失效即无人记账。
- **`parse_deal_time` 不认 `pandas.Timestamp`**：成交查询把 `traded_time` 转成了 naive-UTC Timestamp，解析失败后 `trade_time` 退化成“补记时刻”，等于伪造成交时间。现按 pandas 的 UTC 基准还原；仍解析不出才标 `reconcile_backfill`。
- **首次止盈卖出量按过期快照计算**（2026-10-15 实盘）：信号携带检测时刻快照 6100 股，6 秒后执行时可卖只剩 4600 股（网格抢先卖出 1500 股），按快照算的 3600 股使实际卖出比例变成 84%（设计意图 60%）。
- **网格重建后新档位的合法卖单被冷却时间门否决**（2026-10-15 实盘）：网格已重建（中心 12.93→13.70，新档位 14.25），价格较上次成交价 13.70 涨 4.4% 触发卖出，仍被 `elapsed ≥ 300//2 = 150` 秒的时间门拦下。

### Documentation

- 更新交割单数据管道（对账补流水与 `time_source` 口径）、止盈止损（卖出量基准）、网格交易（价格豁免）、Web 前端与 Web API（重启后补记流水的识别）、快速开始、架构、配置参考与测试统计。

### Tests

- 新增分笔全落、外部成交记 `external`、网格聚合不重复入账、对账触发与幂等（`test_h6`~`test_h9`），以及卖出基准量按执行时刻可用持仓重算 / 读不到时退回快照（`L3_08d` / `L3_08e`）。
- 修正 `test_history_data_source_routing` 两例：标准模式链路是「Tushare 优先 → Mootdx 兜底」，用例未屏蔽 Tushare 分支，配置了 `TUSHARE_TOKEN` 的环境必然假失败（已用 HEAD 干净副本 + 同一份 `.env` 复现）。
- 2026-10-15 使用 Anaconda `python39` 执行 `--all-with-fast`：**37 组、160 模块、3496 用例，3496 通过、0 失败、0 错误、0 跳过，成功率 100%**，耗时 684.42 秒。

## [3.9.4] - 2026-09-30

> 本版本聚焦自动买入安全、网格会话生命周期、交割单准确性和运行日志可观测性；
> 同时把新增的手续费实证回归正式纳入完整集成测试。

### Added

- **自动买入筛选与模拟运行**：新增 MA20 偏离区间、近 N 日已收盘量比、ST/*ST/退市整理股过滤；支持 `simulation_mode` / `--simulate` 全链路试跑，模拟记录不参与实盘防重。
- **自动买入分析工具**：新增只读试跑、历史回测和止盈止损联合回测脚本。
- **网格会话独立清扫**：新增 `sweep_stale_sessions()` 与 `GRID_SESSION_SWEEP_INTERVAL`，不依赖当前持仓列表即可清理到期会话；自动会话连续两轮确认清仓后退出，暂停会话保留现场供人工复核。

### Fixed

- **自动买入防重失效**：统一历史买入代码为六位数字，修复 `600000.SH` 与 `600000` 永不命中的问题；持仓接口非 200、非 JSON 或业务错误时改为 fail-safe，本轮不下单。
- **净值半残读数落库**：拒绝“现金与冻结均为 0、但总资产明显不等于持仓市值”的不完整快照；普通估值时点差导致的资产恒等式偏差仍只告警，不阻断快照。
- **Tushare 休市空区间被误判为接口连续失败**：历史库已更新到前一交易日、待补区间全部为周末或法定休市日时，Tushare `daily` 会成功返回空 `DataFrame`。旧实现把 `None` 与空表合并处理，连续三次后进入 300 秒冷却，后台线程随后每次冷却结束继续累计并输出告警。现拆分语义：`None` 仍计为失败；空表记录健康事件 `reason=no_data` 并清零失败状态；日期过滤后无新增记录同样以 `no_new_data` 成功处理。
- **MACD 卖出信号日志刷屏**：通用技术指标卖出提示纳入 `macd_sell_notified`，同一股票每天只记录一次；不写入 `processed_signals`，盘中打开 `ENABLE_MACD_SELL` 后当日信号仍可立即执行。

### Changed

- **手续费估算统一**：`settlement_db.estimate_trade_cost()` 成为实盘落库、模拟成交和历史回填的唯一入口。按实盘资金流校准为佣金万分之一（双边）+ 印花税万分之五（仅卖出），最低佣金与过户费默认 0；QMT 回报手续费为 0/None 时自动估算并标记 `commission_source=estimated`。
- **自动买入启动器联动**：服务页新增 `[v]` 模拟启动；启动时自动探测运行中账号的 Flask 端口，Token 按配置文件、环境变量、`.env` 顺序回退。
- **委托日志价格语义**：网格待成交登记使用“触发价”，执行器使用“报价基准”，实际委托价以滑点处理后的底层交易日志为准。

### Security

- 移除 `test/smoke_tushare.py` 中硬编码的 Tushare Token。真实 API 冒烟测试现在只从环境变量或项目 `.env` 读取配置，日志仅显示“已配置”，不再输出 Token 片段。历史提交中出现过的 Token 应在 Tushare 后台轮换。

### Documentation

- 更新项目总览、快速开始、架构、配置参考、自动买入、Web 前端/Web API 和测试文档，补充网格会话清扫、手续费口径、模拟自动买入、`no_data` 健康语义及最新回归统计。

### Tests

- 新增自动买入、网格会话清扫、净值半残读数、手续费实证、Tushare 休市空区间和 MACD 日志降噪回归；手续费模块已纳入 `settlement_export` 与 `fast`，避免新增测试游离在发布门禁之外。
- 2026-09-30 使用 Anaconda `python39` 执行 `--all-with-fast`：**37 组、159 模块、3450 用例，3450 通过、0 失败、0 错误、0 跳过，成功率 100%**，耗时 1085.56 秒。

## [3.9.3] - 2026-09-19

> 本版本是一次**日志可读性整备 + 两个持仓状态 P0 修复**的组合发布。三个修复的共同点是：
> **内存里的持仓状态不等于此刻的真实状态** —— 陈旧快照、假空缓存、被旧值覆盖的止损价，
> 都是同一个根因家族的不同表现。

### Fixed

- **动态止盈止损价被陈旧持仓缓存覆盖回退**（2026-09-18 实盘 301085）：

  ```
  10:12:51,721  更新 301085 的最高价为 77.78
  10:12:51,741  更新 301085 持仓: 止损价: 从 72.17 到 72.34   # 77.78 * 0.93
  10:12:52,170  更新 301085 持仓: 止损价: 从 72.34 到 72.13   # 77.56 * 0.93  <-- 回退 0.21 元
  ```

  `update_all_positions_price()` 的持仓行取自 `get_all_positions()` 的 **10 秒缓存
  `positions_cache`**，它把快照里的 `stop_loss_price` 原样回传给 `update_position()`。
  而后者在「最高价无可见变化 + 成本价无变化」时会**保留传入值、不走任何重算分支**，
  于是刚按新高点算出的止损价被上一次缓存刷新时的旧值覆盖，动态止盈位「只升不降」的
  不变量被打破。价格冲高后快速跳水时，止盈位被下调会实打实少赚一档。

  修复：`update_all_positions_price()` 不再回传 `stop_loss_price`，由 `update_position`
  基于内存表的最新最高价重算。同一函数的 `highest_price` 参数本就被 `update_position`
  忽略（用 DB 值取 `max`），不受影响；`_sync_real_positions_to_memory()` 的同名参数
  **直读内存表、不经缓存**，无此问题，未改动。

  新增 [test/test_stop_loss_price_regression.py](https://github.com/weihong-su/miniQMT/blob/main/test/test_stop_loss_price_regression.py)
  （4 用例，已接入 `stop_profit` 与 `fast` 组）。修复前 3 个用例失败，失败值恰为
  `72.34 -> 72.13`。

- **持仓快照写出陈旧数据**：持仓监控线程在非交易时段直接 `sleep` 跳过同步，内存表可能
  停留在上一个交易时段、甚至上一个进程留在 SQLite 里的值。盘后补录时直接取数就会写出
  陈旧快照 —— 2026-09-15 的 close 快照是 09-14 的逐字段拷贝，与同一次写入的净值快照
  市值相差 14100.00（正是缺失的 200 股）。

  - 新增 `PositionManager.refresh_positions_from_broker()`：同步强制回源一次实盘持仓；
    模拟模式 / 未接 QMT 时返回 `False`（此时内存表就是权威数据源）
  - `settlement_db.write_position_snapshot()` 取数前强制回源；刷不到实盘时如实标
    `source='memory_db_stale'`，**绝不冒充实时数据**；模拟模式标 `simulation`
  - 新增 `settlement_db.has_snapshot()`，收盘快照重复补录防护
  - `scripts/fix_stale_snapshots_20260917.py`：修正已落库的陈旧快照

- **持仓缓存假空窗口导致监控静默停摆**：`get_all_positions()` 只在距上次刷新 ≥
  `position_update_interval`(10s) 时才重建缓存，否则 `positions_cache is None` 直接
  返回空 DataFrame。裸写 `self.positions_cache = None` 而不复位
  `last_position_update_time`，会让**所有**股票在 10 秒 TTL 内表现为「无持仓」，
  监控循环走 `positions_df.empty -> sleep(60)` 静默停摆（2026-09-16 实盘停摆 168 秒，
  网格 `_check_exit_conditions` 两只股票同时误报「持仓为空」）。

  新增 `_invalidate_positions_cache(reason)`：置空缓存同时复位
  `last_position_update_time`，四处裸赋值改为调用它。守卫测试禁止再出现裸赋值。

### Changed

- **交易日志 ID 术语统一**（2026-09-17）：同一笔交易里同一个值曾被标成 4 种不同的 key
  （`订单号=` / `委托号:` / `order_id=` / `trade_id=`，实测值均为 `403701761`），
  排查实盘问题时无法确定哪个是哪个。本次按 QMT 官方
  [xtquant/xttype.py](https://github.com/weihong-su/miniQMT/blob/main/xtquant/xttype.py) 的字段定义收敛为五个互斥术语：

  | 变量 | 统一为 | 统一前的叫法 |
  |------|-------|------------|
  | `seq` | `请求序号=` | 请求序号 / `seq=` |
  | `order_id` | **`委托号=`** | 订单号 / 委托号 / 订单编号 / `order_id=` / `trade_id=` |
  | `order_sysid` | `柜台编号=` | **系统订单号**（与「订单号」撞车） |
  | `traded_id` | `成交编号=` | — |
  | `trade_records.trade_id` | `流水号=` | `trade_id=` |

  其中 `order_sysid` 的旧名「系统订单号」与 `order_id` 的「订单号」只差两字却是完全不同的
  东西，两者在同一行日志里并排出现过（`订单号=403701761` 与 `系统订单号=8429`）。

  网格路径下 11 处 `trade_id=` 按语义做了分流：下单路径 6 处实为委托号（根因是
  `grid_trading_manager.handle_deal_callback` 写库时用的就是 `trade_id=str(order_id)`），
  落库路径 3 处标 `流水号=`，成交回调内 2 处是真成交号标 `成交编号=`。

- **交易日志可读性优化**：
  - 去掉 155 条 info/warning/error 日志正文里的内部函数名前缀
    （`[GRID] execute_grid_trade:` 这类），`debug` 级保留以便排障；
    顺带修正了 `grid_trading_manager.py` 中一处前缀与所在函数不符的错误
  - `[GRID]` → `[网格]`、`[GRID-DB]` → `[网格库]`、`[GRID-STRATEGY]` → `[网格-策略]`
  - 交易方向的 4 种写法（`signal_type=SELL` / `side=SELL` / `trade_type=SELL` /
    `confirmed SELL`）统一为 `方向=卖出`
  - 委托状态码中文化：`委托状态=50` → `委托状态=已报(50)`
  - **价格标注语义**：同一笔交易里的三个不同价格（滑点后委托价 68.96 / 记录价 68.97 /
    成交价 69.09）此前都只标注为「价格」，现分别标为
    `委托价=` / `成交价=` / `触发价=` / `档位价=` / `均价=`
  - 每笔网格交易都会打印的 `signal={整个dict}`（单行 300+ 字符，含
    `callback_ratio: 0.003461704889658083` 这类未格式化浮点）瘦身为 5 个关键字段

- **新增共用常量**（[config.py](https://github.com/weihong-su/miniQMT/blob/main/config.py)）：`ORDER_STATUS_LABELS`（委托状态码→中文）与
  `TRADE_SIDE_LABELS`（BUY/SELL→中文）。前者此前在
  [trading_executor.py](https://github.com/weihong-su/miniQMT/blob/main/trading_executor.py) 中重复定义了两份完全相同的字典。

- **局部变量重命名**：`grid_trading_manager.py` 的 `_execute_grid_buy` /
  `_execute_grid_sell` / `execute_grid_trade` / `_reorder_grid_order_after_cancel` /
  `_mark_order_accepted_unlocked` 五个作用域内，名为 `trade_id` 但实际存放委托号的局部变量
  改名为 `order_id`（共 37 处，按 AST 函数边界精确定位）。
  关键字参数名保持不变（`trade_id=trade_id` → `trade_id=order_id`），**行为零变化**；
  `handle_deal_callback` 因同作用域内并存两种语义，本次未改名。

- **统一仓库行尾为 LF，并新增 `.gitattributes` 锁定规则**：此前仓库是 CRLF/LF 混合
  （421 纯 LF / 47 纯 CRLF / 21 个文件内部混合），`core.autocrlf=false`。任何编辑器或
  工具一旦把某个文件整体规范化，`git diff` 就会显示全文件重写、淹没真实改动 ——
  这个坑在日常改动中反复踩到。

  本次把 67 个文件转为 LF、4 个 `.bat` 归一为 CRLF（`cmd.exe` 解析 LF 行尾的批处理在
  `goto`/label 等场景有已知问题，故 `.gitattributes` 显式保留 CRLF）。
  `xtquant/` 等 vendored 目录与二进制文件不动。

  该提交是**纯行尾变更**：`git diff --ignore-all-space` 为空，68 个文件
  43111 增 / 43111 删完全对称，286 个 `.py` 文件语法校验全部通过。

> 以上 **Changed** 部分只改日志文案与语义错误的局部变量名，**未改动任何交易逻辑**；
> 本版本涉及交易逻辑的改动全部在上方 **Fixed** 中。
> 日志术语规范已写入 [CLAUDE.md](https://github.com/weihong-su/miniQMT/blob/main/CLAUDE.md) 开发规范一节。

### 测试

发布前执行 `--all-with-fast` 全量集成回归（Anaconda `python39`）：
**37 组、154 模块、3248 用例，3248 通过、0 失败、0 错误、0 跳过，成功率 100%**，耗时 19.5 分钟。

## [3.9.2] - 2026-09-14

> 本版本是一次**故障驱动**的修复：v3.9.1 上线后实盘出现持续 `database is locked`，
一天内两次发作、单次持续 41 分钟与 63 分钟。根因是 v3.9.1 自己引入的——成交流水改走
`settlement_db.record_trade(conn=self.conn)` 后，**没人履行提交责任**。
第一轮修复只压住了刷屏症状（错误 3176 → 321 条）而没碰到锁本身，
第二轮才定位到真正的根因。这个「修了一轮仍复发」的过程本身值得记录。

### Fixed

- **【本次发布最值得记录】成交流水漏提交共享连接，导致全库写入持续 `database is locked`**
  （2026-09-14 实盘两次发作）：

  **为什么 v3.9.0 之前从未出现、v3.9.1 起频发**——v3.9.0 之前
  `trading_executor._save_trade_record` 用自己的 cursor 写 `trade_records`，
  写完显式 `self.conn.commit()`；v3.9.1 把写入收口到
  `settlement_db.record_trade(record, conn=self.conn)`，而该函数的契约是
  **「`owns_conn`（自建连接）才提交并关闭」**——传入外部 conn 时 commit 与 close
  全部跳过，提交责任转移给调用方，**但调用方没接**。

  而 `self.conn = self.data_manager.conn`，是进程级长生命周期共享连接
  （`check_same_thread=False`）。于是**每笔实盘成交后写事务就永久悬在这条连接上
  持有 RESERVED 锁**，此后全库写入一律 `database is locked`。

  定位过程中的关键证据是 `py-spy dump`：**18 个线程全部 idle**——没有任何线程在等锁，
  说明不是「谁在争抢」而是「谁遗弃了事务」。配合「读正常 / 写被锁 / WAL 涨到 3.4 MB
  且主库 mtime 停滞」这组 RESERVED 锁特征，方向才从争抢扭到悬空事务。
  - 修复：`record_trade(conn=self.conn)` 之后由调用方 `self.conn.commit()`。
    全项目仅此一处传外部 conn。
  - 代价记录：日志当时明明打印「保存交易记录成功」——因为 `record_trade` 确实返回了
    `inserted`，只是事务从未提交、最终随连接回滚。**成功日志不等于数据落库**。

- **四处 SQLite 连接泄漏**（同类模式）：`conn.close()` 写在 `try` 主体末尾，
  中途抛异常时被跳过。平时靠 CPython 引用计数兜底不暴露，但**异常的 traceback 会引用
  frame 进而引用 conn**，遇到 `logger.exception` / `exc_info=True`（这两个模块里共 8 处）
  连接就不被回收，同样带着写事务持锁。全部改为 `finally` 显式关闭：
  - `position_manager.get_position` 止损价修正写入
  - `position_manager._sync_profit_triggered_to_sqlite`
  - `premarket_sync.save_persisted_schedule` / `record_sync_history`

- **网格落账嵌套事务被内层 `commit` 截断**：`record_grid_trade_and_update_session`
  用显式 `BEGIN` 包住多步写入，但它调用的 `stop_grid_session` / `create_grid_order` /
  `create_grid_session` 是**无条件** `self.conn.commit()`，内层提交会提前结束外层事务，
  后续步骤裸奔在自动提交模式，异常时 `rollback` 已无事务可回滚 → 半截数据落库。
  改为与同文件 `update_grid_session` / `record_grid_trade` 一致的
  `should_commit = not self.conn.in_transaction` 条件提交。

- **持仓同步重试上限从未生效，刷屏并泄漏线程**：`_sync_memory_to_db` 自己吞异常不外抛，
  而 `_retry_sync` 靠 `try/except` 判成败 → 「同步重试成功」**恒真**、计数器每轮清零，
  「最多重试 2 次」形同虚设。实盘 41 分钟刷了 **1586 轮**重试，每轮
  `threading.Timer` 派生新线程（线程数 18 → 41，句柄 1035 → 1170）。
  改为经 `_sync_last_error` 标志传递失败状态，抽出 `_schedule_sync_retry()`
  统一受限排程，Timer 置 daemon；定时同步成功时重置计数器，使上限按
  **每次故障**而非进程生命周期累计。

- **补录 2026-09-14 13:29:33 301085.SZ 网格买入的缺失流水**：该笔成交的网格侧数据
  （`grid_trades` / `grid_lots` / `grid_orders` / 会话汇总）**均完整**，唯独
  `trade_records` 缺失——正是上述漏提交缺陷的直接受害者。补录前与 `grid_trades`
  逐字段交叉核对，价量不符即拒绝写入；`time_source` 标 `exchange`（成交回报确有到达，
  日志 13:29:33,690），手续费保持 `0.0 + commission_source='unknown'`
  （券商未回传，**绝不臆造费用**）。同时修正 `session 27` 的
  `current_center_price`（73.40 → 70.34，当时因 locked 写库失败导致内存与 DB 劈叉）。
  脚本见 `scripts/backfill_20260914_grid_buy.py`，支持 `--dry-run` 预演。

### Changed

- **同步连接 `busy_timeout` 由硬编码 30 秒改为可配 8 秒**
  （`POSITION_SYNC_BUSY_TIMEOUT_MS`）：原值远超 15 秒的同步周期，锁竞争时单轮同步
  要卡满 30 秒才失败，监控循环随之被拖慢——实盘曾告警 `MONITOR_SLOW 31.02 秒`。
  新增 `POSITION_SYNC_MAX_RETRY` / `POSITION_SYNC_RETRY_DELAY`。

- **日志模块别名统一为三字母**：原缩写多为两字母，辨识度低且易混淆
  （`st` 策略 vs `sm` 卖出监控、`mt` 维护 vs `tm` 线程监控）。现与既有的
  `gtm` / `gdb` / `main` 对齐：

  | 模块 | 旧 | 新 | 模块 | 旧 | 新 |
  |---|---|---|---|---|---|
  | position_manager | `pm` | `pos` | web_server | `ws` | `web` |
  | data_manager | `dm` | `dat` | thread_monitor | `tm` | `thd` |
  | trading_executor | `te` | `tra` | premarket_sync | `ps` | `syn` |
  | strategy | `st` | `stg` | config_manager | `cm` | `cfg` |
  | indicator_calculator | `ic` | `cal` | sell_monitor | `sm` | `mon` |
  | easy_qmt_trader | `qt` | `qmt` | maintenance | `mt` | `mtn` |

  并补上此前未映射、日志里显示为全名的三个模块：
  `settlement_db → stl`、`db_migrate → mig`、`grid_validation → gvd`。
  映射表现覆盖全部 18 个使用 `get_logger(__name__)` 的模块，无重复、无遗漏。
  同步更新 5 个测试文件中硬编码的 logger 名（`assertLogs` / `getLogger`
  按 logger 名精确匹配，不改会因取不到日志而失败）。

### Added

- `test/test_grid_db_lock_safety.py`（20 用例，注册进 `db_thread_safety` 组与
  `fast` 子集），按根因分五组：
  - **E 组**（锁定本次根因）：外部 conn 提交契约确认、调用方必须 commit、
    提交后写锁立即释放。E2 在回退 `trading_executor.py` 后稳定复现
  - **D 组**：四处连接泄漏护栏，含 D5 直接验证
    「traceback 留存击穿引用计数回收」这一机制
  - **A 组**：嵌套事务原子性（内层不得截断外层、中途失败整体回滚、
    落账后无悬空事务、独立连接可立即写入）
  - **B 组**：重试有界（上限生效、静默失败不误判为成功、Timer 不堆积），
    含真实锁占用下的端到端链路验证
  - **C 组**：悬空写事务阻塞机制的回归护栏

- `scripts/backfill_20260914_grid_buy.py`：单次性补录脚本，内置交叉核对与
  `--dry-run`，与 `grid_trades` 价量不符即拒绝写入。

### 验证

端到端：20 笔成交经 `record_trade` + 并发独立连接持续写入，**零 `database is locked`**，
共享连接无残留事务；30 笔网格落账并发场景同样零复现。
完整集成回归 `--all-with-fast`：**36 组、148 模块、3166 用例、100% 通过**。

## [3.9.1] - 2026-09-12

> 本版本以**交割单数据管道**为主线：把归因所需的一切（交易所成交时间、真实手续费来源、
成交编号语义、持仓快照、每日净值）改为**在成交当下落库**，导出退化为纯 SELECT；
同时收录 v3.9.0 后主干上的终端刷屏三层防御与买入委托超时撤单反向卖出修复。
发布前经用户复核并按 P0/P1/P2 清单逐条整改，其中 **P0-1 的 deal 唯一键**在整改过程中
又暴露出一个**自己引入的丢单缺陷**（见 Fixed 首条）——该条是本次发布最值得记录的部分。

### Fixed
- **【本次发布最值得记录】deal 唯一键整改中引入的静默丢单缺陷**（2026-09-12 自测发现，未进生产）：
  按复核要求重写唯一键时，我用 `COALESCE(deal_time, recorded_at, 0)` 做时间分量兜底——
  **`recorded_at` 是落库时刻，不是成交属性**。后果是同一秒落库的两笔**不同**成交会撞键，
  被 `INSERT OR IGNORE` 静默丢弃。更隐蔽的是：由于反查冲突行时用的是 `trade_time`
  而索引用的是 `recorded_at`，两者对不上导致**连冲突检测本身都失效**，
  直接落进"判为重复"分支。实测复现：写入 `volume=100` 后，写入同键但 `volume=200`
  的另一笔，返回 `duplicate`，第二笔**凭空消失**。
  - 修复分两层：① 时间兜底改用**成交自身的属性** `trade_time`；② `rowcount=0`
    **不再直接判重复**，而是比对冲突行——内容相同才算重复投递，内容不同则落
    `run_events(deal_key_collision)` 并**强制写入**（trade_id 加后缀，原编号保留在 `fill_ids`）。
    实测：重复投递被拒，价量/方向不同的三笔全部保留，4 行不多不少。
  - **该缺陷恰好复刻了复核担心的场景**，也印证了"加唯一索引只是兜底，防丢单必须靠比对"。

- **全零净值被当作有效数据落库**（2026-09-12 上线后实测，P0）：QMT 未连接时 `balance()`
  返回整行 0，被以 `source='qmt_api'` 写入 `account_equity_daily`。**资产恒等式校验拦不住它**
  ——`0 == 0+0+0` 恒成立，校验"通过"且无任何告警。更糟的是它**每 30 分钟复发一次**：
  18:49 收盘快照写一条、19:19 心跳采样又写一条。现 `total_asset <= 0` 或四项全零一律拒写，
  落 `run_events(asset_write_failed, reason=invalid_asset_reading)`。
  已删除库中残留行（先备份到 `data/backup/migrations/`）。

- **非交易日仍写收盘快照**（2026-09-12 上线后实测）：门控写作 `trading or not confident`。
  周六 9/12 判定为 `(False, False)`——非交易日但"不确信"（当天 K 线未入库），
  结果 `not confident` 放行。该降级本意是"当天 K 线没入库时别漏写"，却把周末一并放过。
  现抽成纯函数 `should_run_close_snapshot()` 并**显式排除周末**，8 个用例覆盖各种日期组合。

- **模拟成交被标成实盘、且与实盘同表**（2026-09-12 复核发现）：迁移给 `is_simulation` 加了
  `DEFAULT 0`，而回填脚本**从未回填该列**，历史模拟单因此全部标成实盘。这违反"模拟单不得
  与实盘同表"的硬性要求——下游只要按 `is_simulation` 过滤，模拟成交就会混进实盘归因。
  现补 `backfill_is_simulation()`，并新增 `relocate_simulated_rows()` **物理迁移**到
  `trade_records_sim`（只改标志不够，行留在实盘表里任何不过滤的查询照样会算进去）。
  实测 25106531 库 15 行 → 12 行 + 3 行入独立表。

- **导出脚本在未迁移库上崩溃**（`Incorrect number of bindings supplied`）：`load_trades()`
  在 `account` 列不存在时不加 WHERE 条件，却照样往 `params` 塞参数。**该缺陷只在未迁移的
  库上触发**——此前全部测试都跑在已迁移库上，恰好避开。已补 `TestUnmigratedDatabase`
  三个回归用例覆盖原始 schema。同类问题还有 `commission_source` 段落：区间内无成交时打印
  "尚未扩展（列不存在）"，把"没有数据"误报成"没迁移"，**把阅读报告的人（包括我）
  误导过一次**，现分开表述。

- **`--dry-run` 实际写了库**：`CREATE TABLE` / `ALTER TABLE` 在 SQLite 里是**隐式提交的
  DDL**，靠末尾 `rollback()` 撤不回来。当时 `--dry-run` 把 3 张表建到了 3 个生产库上。
  现改为在 `tempfile` 副本上真跑，并加回归测试锁死该行为。

- **`_rebuild_table` 会裸 DROP 生产表**（既有缺陷，本次加守卫）：`data_manager.py` 每次启动
  `PRAGMA quick_check` 失败即对 `trade_records` / `positions` 执行"内存 fetchall → DROP →
  重建"，无备份、无人工确认；`grid_database.py` 另有一处会丢全部历史网格成交。
  加了 `assert_test_db()` 守卫，生产库改为告警引导 `.recover`。
- **终端刷屏可反噬进程致死，加三层防御**（2026-09-10，针对 Windows Terminal 自身缺陷的鲁棒性设计）：2026-09-09 的进程静默死亡已确认**根因不在本项目**——`WindowsTerminal.exe` 占用 **27.8GB** 打爆 24.8GB 系统提交上限（Windows 事件 ID 2004 连报三次），miniQMT 连 1MB 线程栈都提交不到，抛 `can't start new thread`。[microsoft/terminal#8283](https://github.com/microsoft/terminal/issues/8283) 记录了同型模式（每 10ms 回移光标打印 → 内存以 0.1MB/10s 增长，根因是 VT parser 的 ETW tracing vector 无限膨胀），[#768](https://github.com/microsoft/terminal/issues/768) 指出持续刷屏的应用触发最激进增长。**我们无法修复终端，只能控制喂给它的量**。
  - **量化先于设计**：统计实际日志密度发现稳态仅 **0.01~0.08 行/秒**、启动瞬间峰值约 140 行/秒——**日志从来不是主因**。真正的大头是 [main.py](https://github.com/weihong-su/miniQMT/blob/main/main.py) 的 spinner：每 0.25 秒写一次 stdout，138 小时累计约 **199 万次**，是同期日志行数的 **58 倍**。泄漏与写入**次数**相关而非字节数，这决定了优化必须打在 spinner 上。
  - **L1 源头减量**：`SPINNER_INTERVAL = 1.0`（原硬编码 0.25 秒），写入次数直降 75%（199 万 → 50 万）。
  - **L2 按 key 节流**：`log_throttled()` 压制**已知**的持续性状态刷屏（见上一条）。
  - **L3 控制台令牌桶限速**：`SafeStreamHandler` 内置令牌桶，**无差别兜住任何未预见的突发刷屏源**——L2 只能覆盖预判到的点位，L3 不需要预判。参数按实测流量选定：`CONSOLE_LOG_BURST = 300` 容得下 140 行/秒的启动峰值不误伤，`CONSOLE_LOG_RATE = 20` 仅在异常刷屏时截断；设 `CONSOLE_LOG_RATE = 0` 可关闭。
  - 🔑 **L3 只作用于控制台，`file_handler` 完全不受影响**——日志文件始终完整，诊断能力零损失。这是整个方案的核心约束：宁可让控制台变哑，也不能让排查失去依据。
  - **限速必须自曝**：被抑制后恢复输出时打印 `[控制台限速] 已抑制 N 条控制台输出，完整日志见 <path>`，否则用户会误判程序卡死。该行直接写 stream 而非走 logging，避免在 `emit` 内部递归触发 `emit`。
  - 运维层面的补充手段（换用 `conhost` 绕开 WT、限制 `historySize`、每日盘后重启）记入 [unattended.md](docs/site/miniqmt/unattended.md) 新增的「终端刷屏导致的进程级故障」一节，含资源指标判读表。

- **持续性状态的日志刷屏，会喂大终端缓冲并反噬进程**（2026-09-10 定位，根因层修复）：2026-09-09 13:43 起 300879 因摊薄成本导致止损价失真（23.53 vs 现价 17.19），而剩余 800 股是当日买入的 T+1 冻结股（`available=0`），形成一个**持续 77 分钟、每轮轮询都命中的稳定状态**。三层代码各自无条件输出：监控线程每 3 秒打 1 行「触发固定止损」（1513 行），`validate_trading_signal` 每次阻断打 6 行 WARN+ERROR（283 组 ≈ 1700 行），`strategy` 再补 2 行（566 行）——**同一件事被打了约 3800 行**。
  - **这不只是噪音**：控制台输出持续灌进终端回滚缓冲，当日 15:24/15:54/16:24 Windows 连报三次 Event ID 2004「虚拟内存不足」，元凶 `WindowsTerminal.exe` 占用 **27.8GB** 打爆 24.8GB 系统提交上限；16:24:39 事件后 27 秒，miniQMT 自己成了受害者，抛 `can't start new thread` 并静默死亡 3 小时。刷屏是这条因果链的燃料。
  - 新增 `logger.log_throttled()` / `logger.reset_log_throttle()`：按 key（含股票代码与事件名）节流，首次立即输出，窗口内累计并在下次输出时附「期间重复 N 次未打印」。窗口由 `config.LOG_THROTTLE_INTERVAL`（默认 300 秒）控制。
  - **只改日志层，不动重试节奏**：信号仍每轮重新检测与尝试，`available` 一恢复即刻执行——交易行为零变化。曾考虑改为退避重试，但那会推迟状态恢复后的成交时机，收益不抵风险。
  - **节流必须能被状态翻转打断**，否则会掩盖真实变化。三处 reset：价格回到止损位上方时清 `stop_loss_detect`（[position_manager.py](https://github.com/weihong-su/miniQMT/blob/main/position_manager.py) 止损分支前），`validate_trading_signal` 通过时清 `pending_order_block`/`available_zero_block`，`execute_trading_signal_direct` 验证通过时清 `signal_blocked`。缺了这些，「阻断→恢复→再阻断」的第二次阻断会被上一轮窗口吞掉。
  - 顺带把 6 行 WARN+ERROR 合并为 1 行且级别降为 WARNING——`available=0` 是 T+1 冻结的**预期状态**，不是 ERROR；原文案「拒绝新信号执行 / 建议人工确认」四行连打，实盘一天能刷出上千条假错误，淹没真正的 ERROR。
  - 同口径覆盖 `_has_tracked_pending_order` / `_has_pending_orders` 两处「待委托拦截」——它们先于 `available=0` 分支执行，委托在途时刷屏的其实是这两处。
  - 按同一场景估算：约 3800 行 → 约 20 行（77 分钟 / 5 分钟窗口 × 3 类事件 + 首次），且信息量不减（首次完整、周期汇总带抑制计数）。

- **买入委托超时撤单后被反手卖出**（2026-09-02 日志审查发现，潜伏 P0，实盘未触发）：`PositionManager._reorder_after_cancel()` 全程**无委托方向判断**，无条件取买三价并调用 `sell_stock()`。而 `add_position` 补仓**买单**同样经 `track_order()` 纳入超时跟踪（`trading_executor.py` 买入分支，`signal_info` 已带 `order_side='BUY'`），一旦挂满 `PENDING_ORDER_TIMEOUT_MINUTES`(5 分钟) 未成交，撤单后即以买三价**反手卖出**同等数量。`signal_info` 中的 `order_side` 字段一直存在却从未被读取——设计上本打算区分方向，实现漏了。
  - 现在 `_reorder_after_cancel()` 入口加方向门控，且**置于取行情之前**（买入委托不再产生无谓的行情查询）。判定分三档：`order_side='SELL'` 放行；缺 `order_side` 但 `signal_type` 属 `stop_loss`/`take_profit_half`/`take_profit_full` 放行（**兼容历史 `signal_info`**——既有用例 `d5b`/`d5c` 传入的正是无该字段的字典，只按“非 SELL 即拒”会连正常止盈重挂一起拦掉）；其余一律放弃重挂并 `WARNING` 提示人工确认是否补单。
  - **保守策略而非按方向分派**：补仓买单挂不上本身就是需要人工判断的信号（补仓阈值触发时多为急跌行情），自动改价追买风险高于收益。
  - **已核实历史从未触发**：全部日志中 `reorder_add_position` 命中 0 次，数据库 `trade_records` 里 `reorder_*` 流水仅 09-02 的 4 笔 SELL。未爆发的原因是补仓买单以卖三价挂出几乎必然秒成，撑不到 5 分钟——但这恰恰意味着**它会在急跌行情里首次爆发**。
- **Web 下单日志显示英文原始策略名**：撤单重挂的 `strategy` 由 `f"reorder_{signal_type}"` **动态拼接**产生（`reorder_take_profit_half` / `reorder_take_profit_full` / `reorder_stop_loss`），三处标签映射表均无对应键，而三处兜底逻辑都是“查不到就原样返回”，于是 24 字符英文串直接漏到界面；又因 `.log-col-tag` 固定 `34px`（按两个中文字设计）且**没有** `overflow`/`text-overflow`（相邻的 `.log-col-name` 有），内容溢出后被行边界裁断，实盘表现为显示成半截词 `reorder_take_profit_hal`。
  - 三处映射表（`web_server.py` `strategy_labels`、`web1.0/script.js` `LOG_STRATEGY_LABELS`、`web2.0/src/components/OrderLog.vue` `strategyLabels`）各补 3 键，**脚本校验三处完全一致（各 15 条目）**；标签复用原信号文案（浮盈/止盈/止损），顺带让 web1.0 的 `getLogStrategyClass()` 自动获得正确红绿着色（该函数按中文标签而非原始值判断）。
  - `.log-col-tag` 补 `overflow: hidden` + `text-overflow: ellipsis`，兜住未来任何超长策略名。
  - **仅改显示层，存储值不变**，历史记录立即正确显示。
- **web1.0 下单日志跨日不刷新日期标签**（目视发现，2026-09-03 定位）：`updateLogs()` 以 `JSON.stringify(logEntries)` 作为重绘缓存键，数据一致即跳过重绘；但日期分组标题经 `formatLogDayLabel()` 渲染为「今天 / 昨天 / MM-DD」，**取决于当前日期而非数据本身**。页面跨过午夜且当日尚无新成交时，后端返回的数据一字未变、缓存命中、不重绘，昨天的成交记录便一直挂着「今天」的标签。
  - **不在刷新链路上**——排查确认后端 `start_date` 每次请求实时计算（`web_server.py` 无日期固化）、轮询为纯 `setInterval` 无交易时段判断、隔日照常发请求，问题纯粹是前端拿到数据后判定“没变化”而不重画。
  - 修法是把当前日期并入缓存键（`new Date().toDateString() + '|' + JSON.stringify(...)`），跨日自动失效一次；相比“跨日主动清缓存”不依赖额外定时器或事件，更不易漏。同日仍走缓存，不产生无谓重绘。
  - **自愈点**：当天一旦产生第一笔新成交，数据变化即触发重绘、标签立即修正——故现象只在隔日开盘前可见，这也是它长期未被发现的原因。
  - **web2.0 不受影响**：同样的日期标签逻辑（`utils/trades.ts` `groupTradesByDay(trades, today = new Date())`），但 store 每轮 `trades.value = await flaskApi.getTradeRecords()` 赋的是新数组，引用变化触发 Vue 响应式重算。同一个逻辑陷阱，web2.0 因按引用失效而免疫，web1.0 因手写 JSON **值比较**而中招。
  - 持仓面板的同款缓存 `_lastHoldingsStr` 已核对，其渲染不含任何日期计算，不受影响。
- **网格启动与成交补账两处误导性日志**（2026-09-03 日志审查发现，纯可观测性缺陷，不影响交易执行与流水记账）：
  - `grid_trading_manager.start_grid_session()` 的「启动成功」摘要把中心价打印成 `highest_price`，但该变量只是中心价的**候选之一**——用户自定义中心价优先，缺失时才回退到持仓最高价。001288 会话实测打印「中心价=29.50」而实际生效 28.73，与紧邻下一行的 `center=28.73` 自相矛盾。改为打印真正写入 session 的 `center_price`（该变量在同函数 1281/1322/1323 行本就是建仓依据，if/elif 两分支均赋值、else 分支 raise，读取前必已绑定）。
  - `PositionManager._record_external_trade_after_callback()` 的补账日志硬编码 `strategy=external`，而该值只是 `order_info` 的**兜底**：`_build_trade_record_from_deal()` 的策略优先级为 `order_cache > fallback_order_info > ...`，本机委托一律命中下单缓存。又因买入委托不进 `pending_orders`（那里只跟踪卖出超时），**手动买入必然走此分支**——001288 实测日志报 `strategy=external`，落库却是正确的 `M_real` 且无重复流水，日志与事实相反，易被误判为记账错误。改为说明「落库策略以下单缓存为准，缺失时才记为 external」，docstring 同步修正（原文「非本机发单」不准确）。前缀 `[外部成交]` 与方法名保持不变，避免牵连另外两处调用点。

### Changed
- **`snapshot_type` 收敛为 `open`(09:25) / `close`(15:05) 两种**，删除 `intraday`：
  它既把"QMT 未连接时的全零读数"引入了库里，又与 open/close 语义重叠，徒增噪声。
  心跳采样入口同步移除。
- **账号标识脱敏且跨交付稳定**：导出报告与 CSV 使用 `账户A(***5132)` 形式
  （按账号 ID 排序编号，同一账号在任何一次导出里都得到同一标签），报告附映射表。
- **交割单 CSV 追加 3 个诊断列**：`time_source` / `order_id` / `row_status`。前 14 列契约
  不变、顺序不变，诊断列追加在后（按列名读取，多列不影响既有分析），便于逐月自查
  哪些时间是真实成交时间。
- **`positions_end` 优先取区间内快照**，不再用会被覆盖的 `positions` 表当前值；必须限定
  `snapshot_date >= start`——否则区间开始之前的快照会被当成期末，期初与期末是同一份数据，
  闭合判定必然失败。
- 导出报告新增：实际首末成交（文件名同步改用实际区间）、`trade_id` 唯一性检查
  （分长度统计 + 重复组 + 跨标的重复组）、`commission_source` 实打实分布、
  券商对账单未匹配清单与按可操作性分类的原因、已处置重复行清单，以及
  `changelog_since_last_export.txt`（逐行列新增/修改/删除 + 字段 + 旧值→新值）。
- **止盈委托超时阈值由 5 分钟收紧至 30 秒**，与止损对齐：新增 `TAKE_PROFIT_PENDING_ORDER_TIMEOUT_MINUTES = 0.5`，覆盖 `take_profit_half` / `take_profit_full`；`stop_loss`(0.5) 与其他信号(`add_position` 等，仍走 5 分钟兜底) 阈值不变。
  - **动机是 2026-09-02 实盘实测滑点约 455 元**：09:58 603757 触发回撤止盈，以对手价算出 72.56 后按限价提交——`price_type=5` 的语义是“下单前算出买三价、再按**限价**挂”，并非交易所市价单，因此价格一走开即成空转挂单；5.2 分钟后超时撤单，重挂时买三价已跌至 71.48，成交于 71.65，单价差 0.91 元 × 500 股。
  - 止盈与止损同属“信号已触发、要求确定性离场”，此前却用了 **10 倍于止损**的容忍窗口（网格为 90 秒）。
  - ⚠️ **实际生效粒度为 30~60 秒**：超时检查由 `PositionManager.order_check_interval`（硬编码 30 秒）轮询驱动，止损的 0.5 分钟一直同样受此限制，两者行为一致。相比原先的 300~330 秒仍改善约 6 倍。

### Added
- **交割单数据管道**（归因/对账基础设施，本次发布主体）：此前导出交割单只能"抢救式重建"，
  暴露出三个硬伤——`trade_time` 全是本地 `datetime.now()`（280 条无一条来自 QMT）、
  `commission` 无真实值、51 只股票中 38 只"卖出多于买入"无法配对。根因是归因字段
  **从未在成交当下写入**，事后无从恢复。
  - **`trade_records` 扩展 17 列**：`account` / `deal_time` / `deal_time_str` / `recorded_at` /
    `time_source` / `order_id` / `fill_ids` / `fills` / `strategy_code` / `strategy_label` /
    `is_simulation` / `commission_source` / `commission_rate` / `side_source` /
    `row_status` / `duplicate_of` / `trade_id_source`。迁移只用 `ALTER TABLE ADD COLUMN`
    逐列探测（`commission` 建表时已存在，规格里那条 ALTER 会直接报 duplicate column）。
  - **新增 6 张表**：`position_snapshot`（每交易日 09:25/15:05 全量持仓）、
    `account_equity_daily`（每日净值 + 恒等式校验）、`run_events`（结构化事件）、
    `trade_records_sim`（模拟成交独立表）、`broker_deals` / `broker_orders`（对账单原始数据）。
    `positions` 是"当前持仓"会被覆盖写、**不能当历史用**，这是对账基准必须独立成表的根本原因。
  - **成交写入收敛为单一 helper `settlement_db.record_trade()`**：原先 8 处各自 INSERT，
    现统一走这一入口，用 `INSERT OR IGNORE` + 唯一索引做**原子**幂等。
  - **`time_source` 四态语义**：`exchange`（QMT 成交回报自带 `traded_time`）/
    `local_fallback`（取不到，如实标注）/ `reconcile_backfill` / `broker`（对账单回填）。
    取不到交易所时间时**绝不用 `now()` 冒充**——那正是上一轮交割单最致命的问题。
    `XtTrade.traded_time` 实测有三种编码（epoch 秒/毫秒、`yyyymmddHHMMSS`、`HHMMSS`），
    解析不出即标 `local_fallback` 并告警。
  - **券商对账单导入**（`broker_import.py` + `scripts/import_broker_statement.py`）：
    QMT 的 xttrader **没有任何历史成交查询接口**（`query_stock_trades` 只返回当日），
    对账单是历史成交时间的**唯一**来源。三级匹配：成交编号 → 订单编号+代码 → 价量+时间邻近。
    实测 2026-09-11 的对账单 **13/13 全部命中**（11 笔成交编号精确、2 笔订单号带代码消歧），
    并修正了 id=797 本地记录的 2 秒误差（`13:00:02` → 真实成交 `13:00:00`）。
  - **历史回填**（`scripts/backfill_trade_records.py`）：`time_source` 一律标 `local_fallback`
    （**绝不伪装 `exchange`**）；手续费按证据判定——可证实等于旧代码 `amount×0.0003` 的
    用现行税费重算并标 `estimated`，来源不明的保留原值标 `unknown`；映射不到的
    `strategy_label` 写 `UNKNOWN` 而非留空。幂等，可重复执行。
  - **导出脚本重写**（`scripts/export_settlement.py`）：只读、不依赖 `logs/*.log`
    （日志会滚动，不是数据源）；`merge_deals()` 合并规则**单点实现**（10 秒窗口、不跨日界）；
    **禁止剔除任何股票**，不平的逐只列明原因。`positions_begin` 无快照时**写 `BLOCKER`
    行并以退出码 2 报错**，绝不用 0 填充——否则会把"缺数据"伪装成"期初空仓"，
    正是上一轮 162 笔买入缺口被掩盖的原因。
  - **交易日历用 `stock_daily_data` 反推**：仓库原本只按周一至周五判断
    （`utils.get_trading_days` 注释直认"忽略了节假日"），长假会产生 5~9 个连续误报。

- **总控制台分页菜单**（`miniqmt.bat` → `scripts/_launcher.py menu`）：原先 8 个分区共 27 项
  一屏装不下。现首页只保留**日常运行**（查看/启动/停止，按键 5-9/a-c **一个没动**），
  其余折叠为 `[1] 环境与部署` / `[2] 服务管理` / `[3] 数据与配置` 三个二级页。
  二级页内 `[b]` 或**回车**返回，`[q]` 任何页都可退出，标题栏显示当前页名。
  首页底部新增账号运行摘要（有缓存，仅在可能改变状态的操作后重新采集）。
  - 实现上有个关键点：各页按键**天然不重叠**（env 用 0-4 / 首页用 5-9,a-c /
    services 用 d-m / data 用 n-p,r-u），因此**原有分派链一行未改**，只在入口加
    「首页 1/2/3 改判导航」+「按页校验按键」两道守卫，改动面最小。
  - 顺带修正：以前在任何页面输入非法键只会静默重绘，现在会提示。
  - 交割单四项操作落在 `[3] 数据与配置` 页，其中 `[r][s][t]` 会改写 `trade_records`，
    菜单内置**停机守卫**（有账号运行则拒绝执行），且强制先跑 dry-run 预演、
    需输入 `yes` 才正式执行。
- **系统心跳新增线程数与内存指标**（2026-09-09 日志审查后补，纯可观测性）：当日 16:25 主进程在连续运行 **138 小时**后抛 `RuntimeError: can't start new thread`（`data_manager.get_latest_xtdata` 提交线程池任务时），随后 3 小时**无任何日志、心跳全停**，直到 19:20 手工重启——属进程级静默死亡，`thread_monitor` 对此无能为力（它只能重启线程，不能重启进程）。事后排查发现**没有任何指标可用于归因**：`timeout_utils` 的泄漏计数本运行周期仅告警 5 次，[data_manager.py](https://github.com/weihong-su/miniQMT/blob/main/data_manager.py) 的 9 处 `ThreadPoolExecutor` 均已 `shutdown(wait=False)`，无法区分线程泄漏与内存耗尽。现在心跳每 30 分钟输出一行 `线程数:N | 内存:RSS xxxMB / VMS xxxMB`，两条曲线足以分辨故障类型（线程数单调上升=线程泄漏；线程数平稳而 RSS/VMS 增长=内存泄漏）。
  - 新增独立函数 `main._format_resource_line()`，**未改动 `_format_heartbeat_status_lines()` 的二元组返回签名**——既有用例按 `status_line, grid_line = ...` 解包，加行会直接解包失败。
  - `utils.memory_usage()` 补 Win32 回退：**psutil 既未安装也不在 [utils/requirements.txt](https://github.com/weihong-su/miniQMT/blob/main/utils/requirements.txt) 中**，原实现在缺失时只打一句 warning 返回 `None`，不补回退则该指标永远是「获取失败」。回退走 `kernel32.K32GetProcessMemoryInfo`，零新依赖，口径与 psutil 对齐（`WorkingSetSize`→rss、`PagefileUsage`→vms，实测两者差异 <0.5%）。**必须显式声明 `GetCurrentProcess.restype = wintypes.HANDLE`**——默认 `c_int` 会在 64 位下截断伪句柄 `-1`，第一版因此实测返回 `None`。psutil 若日后装上则优先使用。
  - ⚠️ **主判据是线程数而非 VMS**：Windows 的 `PagefileUsage` 是私有提交量，线程栈是保留而非提交，每条只贡献约 8KB，对 `can't start new thread` 的指示远不如线程数直接。
  - **次日补充 OS 口径（关键修正）**：指标上线首日即暴露自身缺陷——心跳报 `线程数:18`，而同一进程 OS 实际有 **104** 条线程，差的 86 条是 xtquant / QMT SDK 创建的原生线程，`threading.active_count()` 完全看不见。**最可能泄漏的部分恰恰在 Python 视野之外**，原指标等于监控了错误的东西。新增 `utils.process_resource_stats()`（`CreateToolhelp32Snapshot` 遍历线程快照按 `th32OwnerProcessID` 过滤 + `GetProcessHandleCount`），心跳行改为 `线程数:18(OS 104) | 句柄:1037 | 内存:...`。句柄数一并纳入，因为耗尽时同样表现为打开文件失败——2026-09-09 故障现场那条 `[Errno 22] 打开 .mootdx/config.json 失败` 正是此类症状，缺这个数就无法与线程耗尽区分。单次采集实测 48ms（扫描约 3600 条系统线程），30 分钟一次可忽略。
  - **首日结论：miniQMT 自身无泄漏，昨日崩溃是被系统级内存耗尽波及**。7 小时心跳显示 Python 线程 17→18（波动非趋势）、VMS 179→182MB（+0.4MB/h）；RSS 180→195MB 的上升是工作集假象——收盘后实测同一进程 RSS 从 195MB 跌至 31MB 而私有提交仍为 182MB，属 Windows 工作集 trim。对运行中进程在 16:47/16:52/16:55 三次采样，`OS线程=104、句柄=1037、私有=182MB` **三次完全相同**。真凶由 Windows 事件日志 Event ID 2004（Resource-Exhaustion-Detector）锁定：09-09 15:24/15:54/16:24 三次「虚拟内存不足」，元凶 `WindowsTerminal.exe(23852)` 占用 **29,827,301,376 字节（27.8GB）**，打爆 24.8GB 系统提交上限，**python 进程从未出现在元凶名单中**（仅 182MB）；16:24:39 该事件后 **27 秒**，miniQMT 即抛 `can't start new thread`。
- `scripts/restore_line_endings.py`：还原被编辑器规范化的行尾分布。本仓库 HEAD 中多数文件为 **CRLF/LF 混合**行尾且 `core.autocrlf=false`，编辑器保存会把整个文件统一为纯 CRLF，导致 `git diff` 显示全文件重写（本次 `position_manager.py` 一度显示 2728 行改动、`web1.0/script.js` 489 行）。脚本以“去掉行尾后的内容”为基准做 `difflib` 比对，`equal` 块取 HEAD 原始行、改动块沿用上下文行尾，并带正文一致性断言防止误改代码。

### Tests
- 新增 7 个测试模块（均注册进 `fast` 快速子集与对应测试组）：
  `test_settlement_db`（快照/净值/run_events/交易日历/成交统一入口/模拟隔离/deal 键防丢单）、
  `test_grid_deal_time_source`（网格 `time_source` 透传）、
  `test_export_settlement`（合并规则/14 列契约/缺快照报错/幂等 sha256/changelog diff）、
  `test_broker_import`（GBK 解析/三级匹配/回填决策）、
  `test_backfill_trade_records`（手续费来源判定/幂等/不伪装 exchange/模拟单迁移）、
  `test_data_pipeline_e2e`（**Mock 全链路**：成交→落库→快照→对账单导入→导出，逐只股数闭合=0）、
  `test_launcher_menu_pages`（**管道喂输入跑真实子进程**验证分页菜单渲染与导航路由）。
- 发布验证：2026-09-12 使用 `python39` 执行 `test/run_integration_regression_tests.py
  --all-with-fast` 完整回归，**36 组、146 模块、3126 用例，3126 通过，0 失败，0 错误，
  0 跳过，成功率 100%**。
- 明确边界：`test_data_pipeline_e2e` 用 Mock 数据，**不能作为实盘验收证据**——它能证明
  解析/落库/回填/导出/合并各环节正确，证明不了 QMT 真的提供了 `traded_time`。
- `test/test_runtime_logging.py` 新增 `TestConsoleRateLimit` 4 例 + `TestSpinnerInterval` 1 例：**控制台被限速时文件 handler 仍收到全部 200 条**（方案核心承诺，单独立例）、默认 `burst` 容得下 140 行/秒的启动峰值且不出现限速提示、抑制计数在恢复输出时如实汇总、`rate=0` 关闭限速；spinner 按 `config.SPINNER_INTERVAL` 取间隔且 patch 后正确还原。
  - **变异验证**：将 `_take_token()` 改为永远放行后重跑，`test_file_output_is_never_throttled` 与 `test_suppressed_total_is_reported_after_refill` 双双失败，确认两例确实在检验限速而非陪跑；变异已还原。
  - ⚠️ **修掉一个自己写出的 flaky**：抑制计数用例初版靠 `time.sleep(0.05)` 等令牌按真实速率补充，首次运行即随机失败（循环自身耗时会让补充量浮动）。改为手动回填 `_tokens`，去掉时序依赖后连跑 5 次全绿。
- `test/test_runtime_logging.py` 新增 `TestLogThrottle` 5 例：1500 次同键调用只输出 1 行；窗口到期后输出带「期间重复 9 次未打印」；不同 key 互不影响；**`reset_log_throttle()` 后立即恢复输出且不带抑制计数**（对应状态翻转场景，是节流不掩盖真实变化的关键保证）；日志级别如实透传。
- `test/test_runtime_logging.py` 新增 4 例覆盖心跳资源行：含实时 `threading.active_count()` 与 `RSS \d+MB / VMS \d+MB`；**OS 口径格式 `线程数:N(OS M) | 句柄:K` 且断言 `os_threads >= active_count()`**（每个 Python Thread 背后必有一条原生线程）；`process_resource_stats()` 返回 `None` 时降级为纯 Python 口径、不出现「OS」「句柄」字样；`memory_usage()` 返回 `None` 时降级为「内存:获取失败」而非抛异常——心跳线程绝不能因取指标失败而中断。
- `test/test_trader_callback.py` 新增 5 例（`d5e`~`d5i`）：买入委托被拦截且不触发行情查询、显式 `order_side='SELL'` 正常重挂并校验 `strategy` 拼接、**历史 `signal_info` 缺 `order_side` 时按三种卖出信号类型兜底放行**、方向无法判定时保守放弃、以及从超时撤单到 `54=已撤` 回调的**端到端链路**断言全程无卖出委托。
- 既有用例 `test_d2_stop_loss_uses_shorter_timeout_than_take_profit` 的前提被本次阈值调整推翻（它以 `take_profit_half` 作为“走 5 分钟全局阈值”的对照组），改名为 `test_d2_stop_loss_and_take_profit_use_shorter_timeout` 并扩展为四方对照：`stop_loss`/`take_profit_half`/`take_profit_full` 均 0.5 分钟触发，`add_position` 5 分钟不触发。
- **变异验证**：将方向门控临时改为 `if False:` 后重跑，`d5e`/`d5h`/`d5i` 全部失败且报错均为 `Expected 'sell_stock' to not have been called. Called 1 times.`——既证明测试确实能捕获缺陷（而非陪跑），也**实证了原缺陷会真实下出反向卖单**；变异已还原并经 grep 确认无残留。
- 行尾还原后重跑全部回归，`git diff` 由 2728 行收敛至 24 行，正文未受影响。
- `test/test_web1_grid_dialog_static.py` 新增 2 例（归入既有 `web_api` critical 组）：断言 `updateLogs` 缓存键含当前日期且**不得退回**纯数据比较、缓存键须先于比较构造；并固化 `formatLogDayLabel` 对 `new Date()` 的依赖——后者是前者的前提，若日期标签改为纯数据映射，缓存键要求即可放宽。两例均用 `assertTrue/assertFalse` 而非 `assertIn`，避免失败时 dump 整个 160KB+ 的 `script.js` 淹没失败信息。
  - 该缺陷另经 node 行为验证（非测试套件依赖，一次性）：从真实 `script.js` 抽取 `formatLogDayLabel` 与缓存键构造行、mock 系统日期跨日调用。修复前 `9-03 隔日再拉 -> SKIP`（复现缺陷），修复后 `-> REDRAW` 且标签翻转为「昨天」，同日仍为 `SKIP`（确认未把节流缓存废掉）。
- 完整回归：2026-09-03 使用 `python39` 环境执行 `test/run_integration_regression_tests.py --all-with-fast`，**35 组、2638 用例，2638 通过，0 失败，0 错误，0 跳过，成功率 100%**。

### Docs
- **新增 `docs/site/miniqmt/settlement-export.md`**：交割单数据管道完整说明
  （设计动机、表结构、`time_source` 语义、对账单导入、历史回填、导出与自检、上线顺序、已知边界）。
- `docs/site/miniqmt/database.md`：新增 6 张表的结构与用途，`trade_records` 补 17 个扩展列。
- `docs/site/miniqmt/testing.md`：更新回归统计至 36 组 / 146 模块 / 3126 用例。
- `docs/site/miniqmt/configuration.md`：新增 `SETTLEMENT_*` 配置组，说明快照类型已收敛为两种。
- `docs/site/miniqmt/web-frontend.md`：新增总控制台分页菜单说明。
- `README.md` / `QUICK_START.md` / `CLAUDE.md` / `ARCHITECTURE.md`：同步版本号、测试统计与新增模块。
- 新增 `ACCEPTANCE.md`：逐条记录验收项状态、复核问题处置（P0/P1/P2），以及两次
  "上线后实测发现自身缺陷"的完整经过与修复依据。
- `CLAUDE.md`：`trade_records.strategy` 取值清单补全（原清单漏 `add_position` 与三个 `reorder_*`），并写明 `reorder_*` 由 `_reorder_after_cancel()` 动态拼接产生——新增卖出信号类型时，三处标签表需同步补 `reorder_` 前缀的键，否则前端会回退显示英文原始值。
- `docs/site/miniqmt/configuration.md`：补 `TAKE_PROFIT_PENDING_ORDER_TIMEOUT_MINUTES`；修正 `PENDING_ORDER_TIMEOUT_MINUTES` 的描述——它不再是“普通止盈委托超时阈值”，而是 `add_position` 等未单列阈值信号的兜底值。

## [3.9.0] - 2026-08-29

> 本版本以**实盘日志驱动的缺陷修复**为主线：从 2026-08-27~28 的运行日志中定位并修复了两个影响实盘风控闭环的问题——网格超时委托**完全无法撤单**（探测的 xtquant 接口早已不存在，属 100% 死代码路径）、止损清仓后同股网格会话**不联动暂停**（与全仓止盈行为不一致）；同时收录 v3.8.9 后主干上的 MACD 信号去重与卖出口径修复，并统一了 Web 界面手动买卖的策略标签显示。

### Fixed
- **网格超时委托撤单能力全程失效**（2026-08-28 实盘日志暴露，P0）：`TradingExecutor.cancel_order()` 只探测 `self.trader.cancel_order()` 与 `xtt.cancel_order()` 两条路径，但 `xtquant.xttrader` 模块**仅导出 `XtQuantTrader` 类**，既无 `create_trader()` 也无任何函数式 API——因此 `self.trader` 恒为 `None`、`hasattr(xtt,'cancel_order')` 恒为 `False`，撤单**必然**落入 `else` 分支打印“没有找到可用的撤单方法”并返回 `False`。实盘表现为网格卖单挂 91 秒未成交、对账判定超时后撤单失败，pending 单滞留并阻塞该档位后续信号，只能人工介入（本次侥幸在撤单失败 32 秒后自行成交）。现统一委托给 `PositionManager._cancel_order()`——该实现对接真实交易通道（easy_qmt_trader / IPC / RPC）、自带 `MAX_CANCEL_RETRIES` 重试，且已在卖出监控路径长期验证；顺带用 `str(order_id)` 归一，修掉 int 型 `order_id` 触发 `AttributeError` 的隐患。
  - **该缺陷能进生产的根因**：所有网格撤单测试都把 `self.executor` 整体替换为 `Mock()` 并写死 `cancel_order.return_value = True`，真实 `TradingExecutor.cancel_order` **零覆盖**，测试长期全绿。
- **止损清仓后网格会话不联动暂停**：`_confirm_filled_order()` 的联动触发条件是单一字符串比较 `signal_type == 'take_profit_full'`，`stop_loss` 完全不触发。但止损与全仓止盈同样卖出 `position['available']` 全量，都是清仓语义。实盘表现为 000620 于 08-27 止损清仓 27300 股、持仓记录已删除，次日重启时网格会话仍以 `enabled=1` 恢复为活跃（“恢复6个, 自动停止0个”），心跳显示“活跃网格会话数:7”而实际持仓仅 4 只。现 `take_profit_full` 与 `stop_loss`（含 `stop_loss_0` 固定止损与 `stop_loss_1` 首次止盈后回落止损）成交确认后均触发暂停；私有方法 `_pause_grid_after_take_profit_full` 泛化为 `_pause_grid_after_full_exit(stock_code, reason)`，`reason` 透传至日志以区分触发来源。
  - **仍只暂停、不修改任何网格配置**：走 `set_session_enabled(id, False)` 仅翻转 `grid_trading_sessions.enabled` 单列，中心价/档位/投入上限/回调比例/有效期一律保留，会话 `status` 仍为 `active`，人工复核后可原样恢复。
  - 复用既有开关 `ENABLE_PAUSE_GRID_AFTER_TAKE_PROFIT_FULL`（默认 `True`），不新增配置项。
- **MACD 信号去重集合跨日不清理 + 开关关闭毒化当日信号 + 卖出口径不一致**（收录自 v3.8.9 后主干提交）：新增 `_rollover_signal_cache_if_new_day()`，策略循环每轮检查并在跨交易日清空 `processed_signals` / `macd_sell_notified` / `retry_counts`，修复无人值守长跑的内存单调增长；原先 6 处 `processed_signals` 裸读写统一收口到 `_is_signal_processed()` / `_mark_signal_processed()` 并纳入 `signal_lock` 保护；`ENABLE_MACD_SELL` / `ENABLE_AUTO_TRADING` 关闭期间改写入独立的 `macd_sell_notified` 降噪集合，不再污染 `processed_signals`——盘中把开关改为 `True` 后当日信号**无需重启进程**即可生效；MACD 卖出改用 `position['available']`，与止盈止损口径一致，避免 T+1 冻结股份触发 QMT 拒单，可用量为 0 时跳过下单且不标记已处理。

### Changed
- **Web 界面手动买卖策略标签统一**：`trade_records.strategy` 中的 `M_real` / `M_simu` / `manual_real` / `manual_simu` 此前均未被标签映射覆盖，会以原始英文值直接漏到下单日志界面。现统一显示为**手买 / 模买 / 手卖 / 模卖**。
  - **仅改显示层，存储值不变**：`strategy.py` 写入的原始值保持不变，历史记录立即正确显示，也不影响任何按原始值匹配的逻辑。
  - **三处映射表需同步**（缺一不可）：`web_server.py` 的 `strategy_labels` 是服务端 `strategy_label` 字段的源头，**web2.0 在 Flask 直连模式下优先取该值**，只改前端无效；`web1.0/script.js` 的 `LOG_STRATEGY_LABELS` 只认原始 `strategy` 字段；`web2.0/src/components/OrderLog.vue` 的 `strategyLabels` 用于网关模式兜底（XtQuantManager 不下发 `strategy_label`）。三份表现已完全一致（12 个条目）。

### Tests
- `test/test_executor_cancel_order.py`（11 例，新增 `executor_cancel_order` critical 组）：实盘撤单委托透传、`stock_code` 日志标识降级、撤单失败如实返回、`SIM` 前缀短路不触碰实盘通道、撤单接口缺失安全返回、int 型 `order_id` 兼容、底层异常捕获、**缺陷复现用例**（固化“`xtquant.xttrader` 无 `create_trader`/`cancel_order`”这一前提，并断言 `self.trader=None` 时撤单仍须成功）、网格 `_cancel_grid_order` 接真实 `TradingExecutor` 的端到端链路两例。
- `test/test_grid_pause_after_full_exit.py`（11 例，新增 `grid_pause_after_full_exit` critical 组）：止损成交暂停（修复点）、全仓止盈成交暂停（防回归）、`take_profit_half` 不暂停、网格自身买卖不暂停、**网格配置字段快照断言未被改写**、会话 `status` 仍为 `active`、开关关闭时双信号均不动、`grid_manager` 缺失/异常不中断成交确认主流程。
- 两个新测试均已注册进 `fast` 快速子集，并经**证伪验证**：`git stash` 回退实现后重跑，撤单组 6/11 失败、网格联动组 8/11 失败，确认测试确实能捕获对应缺陷（而非陪跑）。
- 发布验证：2026-08-29 使用 `python39` 环境执行 `test/run_integration_regression_tests.py --all-with-fast` 完整回归，**35 组、130 模块、2622 用例，2622 通过，0 失败，0 错误，0 跳过，成功率 100%**。

### Docs
- `CLAUDE.md`：`ENABLE_PAUSE_GRID_AFTER_TAKE_PROFIT_FULL` 语义更新为“清仓成交（`take_profit_full` + `stop_loss`）后联动”；`trade_records.strategy` 补全 12 个策略标识全集，并记录 Web 标签映射需三处同步的约束。
- `docs/site/miniqmt/database.md`：`strategy` 字段补全全部取值及对应界面显示标签。
- `docs/site/miniqmt/web-api.md`：明确 `M_simu` / `M_real` 为存储值，界面分别显示为「模买」「手买」。
- `docs/site/miniqmt/grid-trading.md` / `stop-profit-loss.md` / `configuration.md` / `architecture.md` / `web-frontend.md`：同步止损清仓联动暂停与撤单通道修复。
- `docs/site/miniqmt/testing.md`：更新 v3.9.0 回归统计。
- `ARCHITECTURE.md`：变更记录追加 v1.8。

## [3.8.9] - 2026-08-19

> 本版本汇总 **v3.8.8 发布后的全部主干变更**：重点收紧 web1.0 / XtQuantManager 的 API 鉴权，补齐北交所股票代码支持，修复 Web 状态同步、IPC/RPC 委托状态与 Windows 启动器控制台鲁棒性，新增"全仓止盈后暂停同股网格会话"的风险联动；发布前接连修复两个实盘 bug——持仓清零后止盈状态残留（清仓再买入继承脏状态）与 MACD 技术指标卖出 `price_type` 非法值（实盘连续废单循环），并新增 `ENABLE_MACD_SELL` 保守开关。

### Security
- **web1.0 Flask 统一保护 `/api/*`**：`QMT_API_TOKEN` 配置后，所有 `/api/*` 请求均需 `X-API-Token`，包括 GET 查询和 `/api/sse` 实时流；Token 比对改用 `hmac.compare_digest`，避免时序侧信道。
- **新增 `WEB_PUBLIC_MODE` fail-closed 模式**：公网映射、反向代理或内网穿透场景可设置 `WEB_PUBLIC_MODE=true`。此时即使 `QMT_API_TOKEN` 为空，Flask 也会拒绝 `/api/*`，避免误把无鉴权服务暴露出去。
- **web1.0 前端 Token 通路补齐**：统一通过 `apiFetch` 携带 `X-API-Token`，网格悬停卡、配置预览等只读请求也不再绕过鉴权；SSE 改为 fetch stream，以便携带请求头；API Token 在输入/变更时即时持久化到 `localStorage`。
- **XtQuantManager Token 优先使用环境变量**：独立网关启动时按 `XQM_API_TOKEN > QMT_API_TOKEN > xtquant_manager_config.json/api_token` 解析 Token，减少在 JSON 配置里保存明文凭证的需求。

### Added
- **全仓止盈后暂停同股网格会话**：新增 `ENABLE_PAUSE_GRID_AFTER_TAKE_PROFIT_FULL`，默认 `True`，支持环境变量与配置数据库持久化；Web 配置字段为 `pauseGridAfterTakeProfitFull`。
- **成交确认后触发网格暂停**：仅在 `_confirm_filled_order()` 确认本地跟踪的 `take_profit_full` 委托已成交后执行暂停；不是检测到止盈信号时触发，也不是委托提交成功时触发。
- **只暂停，不停止/删除会话**：通过 `grid_trading_sessions.enabled=False` 暂停该股票活跃网格会话，保留会话、账本、历史统计和当前参数；后续可通过 Web/API 手动恢复“自动”。
- **北交所股票代码支持**：统一支持 `.BJ` / `BJ.` / 裸 `920xxx`，`Methods.add_xt_suffix()` 可自动把 `920118` 归一为 `920118.BJ`；Web、交易执行、行情、IPC/RPC 与 XtQuantManager 兼容端点同步支持。
- **IPC 可选共享密钥**：新增 `QMT_IPC_SECRET`，策略端写入订单 JSON，大 QMT executor 读取 `config.json` 后校验；为空时保持原本地信任模型。
- **MACD 技术指标卖出保守开关 `ENABLE_MACD_SELL`**：默认 `False`——满足"MACD 死叉 + 均线空头排列"条件时仅记录一条信号日志，不实盘下单；置 `True` 后按信号执行真实卖出（`price_type=5` 最新价）。支持 `.env`/环境变量。开关关闭期间信号按"当日已处理"记录，盘中改值需重启进程才会对当日信号重新生效。注意该开关只管 MACD 技术指标卖出，不影响动态止盈止损、止损补仓与网格卖出。

### Changed
- **股票代码后缀规则更精细**：深市/沪市股票、ETF、基金、债券与北交所 `920` 段按本地交易所规则补全后缀，兼容 `SH.600036` / `SZ.000001` / `BJ.920118` 前缀格式。
- **北交所行情兜底边界明确**：`.BJ` 代码在当前实现中不走 Mootdx 实时/历史兜底，避免外部源不支持时返回误导性数据。
- **web1.0 全局自动操作状态持续同步**：顶部总闸 `isMonitoring` 从 `/api/status` 与 SSE 定期同步，用户点击后的短时意图优先，但不再只在初始化时读取一次，避免长期漂移。
- **大 QMT IPC executor 心跳更稳**：新增 `QMT_IPC_HEARTBEAT_INTERVAL_SEC` 环境变量（默认 2 秒），独立心跳线程与阻塞等待期间刷新心跳，减少慢委托被误判为 executor 离线。
- **Windows 启动器控制台鲁棒性增强**：`miniqmt.bat` 设置 `PYTHONIOENCODING=utf-8:replace`，`scripts/_launcher.py` 对旧控制台的输出/输入做安全包装，旧 Windows 控制台遇到 Unicode 文本不再因 `UnicodeError` 崩溃；依赖检查同步补 `python-dotenv`。

### Fixed
- **网关反向探测 Flask 状态时携带 Token**：XtQuantManager 反向请求账号 Flask `/api/status` 时优先使用 `config.WEB_API_TOKEN`，其次 `QMT_API_TOKEN`，再回退网关 `api_token`，避免 Flask 开启 Token 后网关状态探测持续 401 告警。
- **IPC/RPC 委托状态归一修复**：查询委托/成交时补齐 `status_msg`、`order_remark`、`strategy_name` 等字段，RPC 下单 wire remark 使用 `int_id|order_remark`，既能关联合成订单 ID，又能保留策略备注。
- **RPC 部分成交增量回调**：部分成交后再全成时，第二次只推新增成交量，避免成交回调重复累计；`rejected` / `cancelled` 不再触发 trade callback。
- **IPC/RPC 订单终态处理增强**：大 QMT 文件 IPC 端强化 `pending` / `processing` / `done` 状态流转、终态查询与废单/撤单映射，减少“拒单被当成交”或“撤单触发成交回调”的误判。
- **MACD 技术指标卖出 `price_type=0` 非法值导致实盘连续废单**（2026-08-19 实盘 bug）：`strategy.execute_sell_strategy` 是全仓库唯一显式传 `price_type` 的卖出调用点，旧值 `0` 不属于 xtquant 任何合法报价类型（实测 `FIX_PRICE=11`、`LATEST_PRICE=5`），QMT 客户端在本地参数校验层直接拒绝——`order_stock_async` 回报 `order_id=-1`，**不生成委托、不产生废单记录、不触发 `on_order_error`**，与"柜台拒单"表象完全不同，极难排障。该路径历史 126 次卖出全部被拒；叠加"卖出失败不标记 `processed_signals`、无失败冷却"，形成每 ~16 秒一轮的死循环（当日 78+ 轮）。现改为 `price_type=5`（与止盈/止损/网格全部成功路径一致），并默认由 `ENABLE_MACD_SELL=False` 保守关闭（见 Added）。
- **持仓清零时清理持久化止盈状态**（2026-08-18 实盘 bug）：QMT 清仓后仍会返回 `volume=0` 的持仓残留行，实盘同步 `_sync_real_positions_to_memory` 走更新分支使 `profit_triggered / highest_price / open_date` 等旧仓状态残留并持久化；清仓后再买入时继承旧仓状态，导致新仓永不首次止盈、动态止盈位按旧高点误算（可能触发全仓误卖）。现检测到持仓数量从有到无的转变时直接删除内存+SQLite 记录（新私有方法 `_delete_position_direct`，不经 `get_position`，防同步循环内无限递归），再买入时走新增分支全新初始化；本地无记录的 `volume=0`（含 NaN/None）残留行跳过插入，不再重建脏记录。`remove_position` 改为复用该方法，行为不变。
- **P6 兜底删除在持仓全部清空时失效**：`_sync_memory_to_db` 的 `commit()` 原位于"内存持仓非空"分支内，当持仓全部清空（内存为空）时 DELETE 不提交、连接关闭时回滚——恰好是"最后一笔持仓清零"这一最需要兜底清理的场景。现 P6 删除后立即提交。
- **SQLite 即时删除连接句柄泄漏**：`remove_position` / `_delete_position_direct` 的 SQLite 即时删除原来用 `with sqlite3.connect(...)`（只管理事务不关闭连接），现显式 `close()`，避免 Windows 下 `-shm/-wal` 文件锁残留。

### Tests
- `test/test_stock_code_suffix.py`：新增北交所 `.BJ` / `BJ.` / 裸 `920xxx` 代码归一回归。
- `test/test_web_api_complete.py`、`test/test_web1_grid_dialog_static.py`、`test/test_xqm_monitor_endpoints.py`、`test/test_xtquant_manager/test_server.py`：覆盖 web1.0 全 `/api/*` 鉴权、前端 Token 请求链路、SSE/fetch stream 与网关反向探测 Token。
- `test/test_qmt_ipc_executor.py`、`test/test_qmt_ipc_trader.py`、`test/test_qmt_rpc_trader.py`：覆盖 IPC secret、心跳、订单状态映射、`order_remark` 保留、部分成交增量与拒单/撤单语义。
- `test/test_launcher_deployment.py`：覆盖 Windows 启动器输出/依赖检查与控制台相关回归。
- `test/test_trader_callback.py`：新增全仓止盈成交确认后的网格暂停回归；覆盖开关启用时暂停该股活跃网格会话、开关关闭时保持会话自动执行两种路径。
- `test/test_position_clear_reset.py`：新增 9 用例——清仓删除（内存+SQLite 双删）、清仓再买入新仓语义（2026-08-18 场景复现）、残留行不重建、部分卖出不触发、卖出在途不误删、删除后重启恢复无残留、删除路径不经 `get_position`（防递归回归）、SQLite 即时删除失败由 P6 兜底、NaN/None 余额行安全处理；已注册至 `dual_layer_storage` 组（critical）。
- 发布验证：2026-08-19 使用 `C:\Users\PC\Anaconda3\envs\python39\python.exe test/run_integration_regression_tests.py --all-with-fast` 完整回归，**33 组、123 模块、2548 用例，2548 通过，0 失败，0 错误，0 跳过，成功率 100%**（含 `ENABLE_MACD_SELL` 开关与 `price_type` 修复后的全部指标/止盈/端到端用例）。

### Docs
- `docs/site/miniqmt/configuration.md`：补充 `WEB_PUBLIC_MODE`、`ENABLE_PAUSE_GRID_AFTER_TAKE_PROFIT_FULL`、`ENABLE_MACD_SELL`、`QMT_IPC_SECRET`、北交所代码规则、IPC/RPC 订单状态说明和 v3.8.9 测试统计。
- `docs/site/miniqmt/web-api.md` / `docs/site/miniqmt/web-frontend.md`：同步全 `/api/*` 鉴权、SSE Token、状态同步、网关反向探测与配置字段说明。
- `docs/site/xqm/*`：补充网关 Token 优先级与安全建议。
- `README.md` / `QUICK_START.md` / `CLAUDE.md` / `.env.example` / `docs/site/miniqmt/index.md` / `docs/site/miniqmt/testing.md`：同步 v3.8.9 发布能力、北交所示例、`ENABLE_MACD_SELL` 开关说明和回归统计。

## [3.8.8] - 2026-08-13

> 本版本聚焦 **实盘委托号可靠性与基础数据完整性**：加固异步下单 `seq -> order_id` 的匹配链路（防止止盈止损卖出后拿不到委托号而重复发单），修复基准成本被 QMT 持仓刷新抹掉、无卖盘时买入拿到 0 价，以及总控制台停止菜单停不掉进程的问题。同时完成一轮文档库清理。

### Fixed — QMT 异步委托 order_id 匹配加固
> 2026-08-11 09:30 前后，自动止盈止损开启后暴露的核心风险：卖出委托已提交到 QMT，但主程序未能可靠把 `seq` 匹配为真实 `order_id`。若把「已提交但未确认」当作失败继续重试，就会造成同股同方向重复卖出委托——这是可直接造成资金损失的缺陷。完整实盘验证结论与匹配口径见 [`docs/site/miniqmt/qmt-order-id-matching.md`](docs/site/miniqmt/qmt-order-id-matching.md)。

- **`_get_real_order_id()` 建立明确的解析优先级**：先等 `on_order_stock_async_response()` 回调给出的 `seq -> order_id` 映射（最快最准），callback 超时后再按股票 / 方向 / 数量 / 策略 / 时间窗口反查当日委托与成交；唯一命中才回填映射，多候选或查询失败一律保守返回 `None`。
- **unknown 委托不再重试**：拿到正 `seq` 但未确认 `order_id` 时，该委托视为「券商侧可能已接收」，按同股同方向进入 `ASYNC_ORDER_UNKNOWN_COOLDOWN_SECONDS`（默认 300 秒）冷却而非重新下单。迟到的 callback 补上映射后自动解除 unknown，并补齐最小 `order_cache`；若有策略信号上下文一并补入 `pending_orders`，让成交/撤单回调继续闭环。
- **字段匹配口径按实盘行为收紧**：股票代码统一按 6 位裸代码匹配（兼容带/不带市场后缀）；方向兼容 `23/24`、`23.0/24.0` 与中文买卖方向；数量优先匹配委托数量，仅在成交列表缺委托数量时才用成交数量做部分成交兜底；报单时间兼容 Unix 秒、`HHMMSS`、`YYYYMMDDHHMMSS` 与字符串时间。
- **两个字段明确排除出硬过滤**：QMT 可能截断或改写 `order_remark`，因此它只记录不一致原因、不参与过滤；`price_type=5` 等非固定价委托在 QMT 委托列表中的价格会落成实际委托价，故只有 `price_type=11` 固定价委托才用价格辅助过滤。`strategy_name` 精确匹配优先，QMT 截断长策略名时允许长前缀匹配，多候选仍保守失败。
- **`order_id_map` 增加 TTL 与容量上限**：新增 `QMT_ORDER_ID_MAP_TTL_SECONDS`（默认 86400）与 `QMT_ORDER_ID_MAP_MAX_ENTRIES`（默认 4096，`int`/`str` 双键分别计入）。此前该映射只增不减，长时间运行后既有内存增长风险，也可能让隔日旧 `seq` 污染匹配。

### Fixed — 基准成本与买入价格
- **`base_cost_price` 被 QMT 持仓刷新抹掉**：定时同步与 `update_position()` 此前都用内存快照的 `base_cost_price` 无条件覆写 SQLite。而内存快照来自 QMT 持仓（只有摊薄后的 `cost_price`），于是「初次建仓成本」在下一次同步后就变成了平均成本，补仓摊薄前的基准永久丢失。现改为：SQLite 中已有有效值（`> 0`）时一律保留，只有缺失或无效才写入，写入源依次为内存 `base_cost_price`、`cost_price`。同步时的字段比较也相应改用「是否需要初始化」而非直接比较，避免每轮都判定为有差异而空转 UPDATE。
- **旧库缺列且无回填**：`base_cost_price` 此前不在 `data_manager` 的迁移列表中，旧库升级后该列一直为 `NULL`，前端「基准」列长期显示成本价。现补入迁移列表，并在建列后用 `cost_price` 一次性回填历史持仓（仅回填 `NULL` 且 `cost_price > 0` 的行）。
- **无卖盘时买入拿到 0 价**：`buy_stock()` 未传价格时只要 `askPrice[2]` 存在就直接采用，涨停封板、盘前集合竞价等无卖盘场景下该值为 `0`，会带着 0 价一路走到下单校验才失败。现统一按「卖三价 → 卖一价 → 最新价 `lastPrice` → 收盘价 `close`」逐级取第一个大于 0 的值（新增 `close` 兜底）；显式传入的 `0` / 负数 / 非数值价格也不再直接送出，而是记一条 warning 后走同一条降级链。
- **web1.0 基准成本列显示**：无有效 `base_cost_price` 时显示 `--`，不再回退到 `cost_price` 冒充基准成本（否则用户无法区分「就是建仓价」和「根本没记录」）。同时把 `base_cost_price` 加入 `shouldUpdateRow()` 的比较字段——持仓行走增量更新，该字段不在比较列表里时，基准成本从无效变为有效（首次建仓、旧库迁移回填后）整行会因「无变化」被跳过，页面一直停在 `--`。

### Fixed — 总控制台停止菜单
- **Ctrl+C 送不到目标，反而中断总控制台自己**：`[a]`/`[b]` 优雅停止此前在写信号文件之外还会尝试 `GenerateConsoleCtrlEvent`。账号进程由 `CREATE_NEW_CONSOLE` 启动、拥有独立控制台，该调用送不达目标，却可能误打到当前 `miniqmt.bat` 控制台并弹出 "Terminate batch job (Y/N)?"。现只保留文件信号：写 `data_<id>/stop_signal` → `main.py` 主循环 1 秒内检测并优雅退出，超时才 `taskkill`。
- **账号数据目录不存在时信号写入失败**：写 `stop_signal` 前未建父目录，首次启动尚未落盘的账号会因 `FileNotFoundError` 被判定「停止信号发送失败」而直接走强杀。现自动补建目录。
- **`pid.txt` 失效后完全找不到进程**：`pid.txt` 缺失或指向已死进程时，此前只能报「跳过（可能未启动）」，而进程其实还在跑。新增端口兜底：按账号 Flask 端口 `netstat` 反查 LISTENING 进程，并用命令行校验确属本项目的 `main.py`，唯一命中才采用（多个命中保守放弃，避免误杀）。`[6] 查看运行状态` 同步支持，端口兜底命中显示「运行中(端口)」。
- **启动时显式传入 `--account-id`**：进程命令行自带账号标识，端口兜底与状态查看得以准确归属到账号。
- 停止流程改为「先给所有目标写完信号，再统一等待退出」，避免前一个账号等待超时期间后面的账号完全没被通知。

### Removed
- **移除实盘下单调试探针 API 与脚本**：早期实盘验证 order_id 匹配时临时加的 Web 窄接口（含 guarded live sell smoke 端点）与 `scripts/probe_order_id_matching.py` 全部删除。它们固定绑定真实账号、股票和数量，且具备实盘下单能力——即使有 Token 和确认串，也不适合作为长期 Web API 保留。后续实盘诊断应使用主程序日志、QMT 委托/成交查询与最小化本地脚本，且不得把真实账号或可下单调试入口提交到仓库。

### Tests
- `test/test_trader_callback.py`：新增 QMT order_id 匹配加固回归——callback 映射优先级、callback 超时后的委托/成交反查、多候选保守失败、`order_remark` 被截断/改写时不影响匹配、非固定价委托不用价格过滤、迟到 callback 解除 unknown 冷却并补齐 `order_cache`、`order_id_map` 的 TTL 与容量上限。
- `test/test_dual_layer_storage.py`：新增基准成本保留回归——SQLite 已有有效 `base_cost_price` 时不被内存快照（QMT 摊薄成本）覆盖，缺失时按 `base_cost_price` → `cost_price` 顺序初始化。`test_simulation_position_core.py` / `test_simulation_web_execute_buy.py` 同步补充模拟链路上的基准成本断言。
- `test/test_launcher_deployment.py`：新增停止流程回归——`stop_signal` 目录自动补建、端口兜底解析（唯一命中才采用、多命中保守放弃、命令行校验非本项目进程不采用）、`pid.txt` 失效与缺失两种路径的状态判定。
- `test/test_web_api_complete.py`：移除已删除调试探针端点的相关用例。
- 发布验证：使用 `C:\Users\PC\Anaconda3\envs\python39\python.exe test/run_integration_regression_tests.py --all-with-fast` 完整回归，**33 组、123 模块、2479 用例，2479 通过，0 失败，0 错误，0 跳过，成功率 100%**，耗时 1076.3 秒。

### Docs
> 文档库清理：消除双份维护与无人引用的历史产物，收敛到单一信息源。

- **删除从未纳入版本控制的孤儿文档**：`.gitignore` 的 `docs/*` 规则一直把 `docs/` 下除 `plans/` / `site/` 外的内容挡在版本控制外，这些文件（`git log --all` 均为 0 commit）在仓库中已无任何有效引用，结论也已被 CHANGELOG 与 `docs/site/` 吸收。本次删除 `docs/archive/`（19 份 2026-02~03 的一次性 bug fix / code review / optimization 报告）、`docs/superpowers/plans/`（3 份 xtquant_manager 阶段性方案，功能已落地）、以及 `docs/` 根下 5 份报告/设计稿（`LOGGER_COLORS_README.md`、`multi_account_auth_design.md`、`qmt_connection_issue_diagnosis_20260324.md`、`release_report_20260325.md`、`requirements_lock_guide.md`、`盘前同步网格交易初始化实现总结.md`）与 `test/grid_detail_delivery_report.md`。
- **`AGENTS.md` 由全文副本改为指针文件**：此前与 `CLAUDE.md` 内容 95% 重复却已明显漂移——缺 v3.7.0 交易通道四选一章节、网关 `trust_proxy` 安全条款与个股级止盈开关说明，网关能力边界日期还停在 2026-06-18。两份全文并存必然继续分叉，现改为指向 `CLAUDE.md` 的入口页，仅保留 7 条关键约束速览（供只读 `AGENTS.md` 的 agent 工具兜底）。
- **删除 `docs/xtquant_manager.md`，统一到文档站**：该 1204 行单文档与 `docs/site/xqm/`（22 文件）章节一一对应，后者是 MkDocs 正式发布内容并有 CI 部署，前者靠 `.gitignore` 白名单例外存续。`README.md` / `QUICK_START.md`（2 处）/ `ARCHITECTURE.md` 的 4 处引用改指 <https://weihong-su.github.io/miniQMT/xqm/>，并移除 `.gitignore` 中的 `!docs/xtquant_manager.md` 例外。
- 清理 `test/` 下约 9.5MB 的陈旧运行产物（`integration_regression_full_run.log` 等 8 个日志、7 个 `*_report.json`）；`integration_test_report.md` / `.json` / `integration_test_config.json` 予以保留。
- **删除两份已被正式文档取代的历史文稿**：`test/RELEASE_TEST_REPORT.md`（2026-02-15 的一次性发布报告，数据已过时——263 用例 vs 当前 2453，且全仓无引用、与 `.gitignore` 的 `/*_TEST_REPORT.md` 规则语义冲突）与 `docs/plans/2026-01-24-grid-trading-design.md`（1022 行设计稿，已由 `docs/site/miniqmt/grid-trading.md` 正式化）。

本版本新增/修订的文档：

- 新增 `docs/site/miniqmt/qmt-order-id-matching.md`：记录 QMT 异步下单的实盘验证结论、主程序匹配优先级、字段匹配口径与 unknown 保护，并明确「不得把真实账号或可下单调试入口提交到仓库」的安全要求。已挂入 `docs/site/miniqmt/index.md` 导航。
- `docs/site/miniqmt/configuration.md`：新增「异步委托 order_id 匹配参数」一节（9 个 `ASYNC_ORDER_*` / `QMT_ORDER_ID_MAP_*` 配置此前完全未被这份「配置全景图」覆盖）；交易参数补充买入价格降级链说明。
- `docs/site/miniqmt/web-frontend.md`：持仓「基准」列补充 `--` 显示口径与增量刷新比较字段；新增「停止流程」一节说明文件信号、端口兜底与状态显示。
- `docs/site/miniqmt/database.md`：`base_cost_price` 补充「已有有效值优先、旧库自动回填」的写入规则。
- `docs/site/miniqmt/web-api.md`：移除调试探针端点的说明条目。

## [3.8.7] - 2026-08-10

> 本版本聚焦 **Web 暴露面安全收紧与持仓监控口径修正**：网关与 Flask 端点补齐 Token 鉴权，web1.0 前端堵住已确认的 `innerHTML` 注入点，并修复 web2.0 网关模式下 ETF/基金持仓“涨跌幅”不随行情变化的问题。

### Security
> 对 web1.0 / web2.0 / Flask 后端 / xtquant_manager 网关做了一轮完整网络安全审查。本批合并网关侧三项 P0 与 Flask 后端三处 Token 鉴权遗漏；前端 XSS 链另行提交。

### Security — xtquant_manager 网关
- **网关只读端点完全无鉴权，等同于把财务数据公开**：11 个 Flask 兼容端点（`/api/status`、`/api/positions`、`/api/positions-all`、`/api/accounts`、`/api/connection/status`、`/api/config`、`/api/macd/advice`、`/api/trade-records`、`/api/grid/sessions`、`/api/orders`、`/api/grid/ledger/{id}`）此前均无 `Depends(verify_token)`，任何能连上 `:8888` 的人无需任何凭证即可读取持仓成本、盈亏、历史成交与策略参数。这是刻意设计（源码注释写明"互联网只读用户没有 token 也要能拿账号列表"），但该前提在网关默认绑定 `0.0.0.0` 时不成立。现全部要求 `X-API-Token`。
- **止盈止损端点无鉴权，可被未授权关闭**：`/api/v1/stop-profit/status`（GET）、`/api/v1/stop-profit/config`（POST）、`/api/v1/stop-profit/toggle`（POST）同样缺少保护。`POST /api/v1/stop-profit/toggle?enabled=false` 可在无凭证下关闭全部账号的止损监控，`/config` 可把 `stop_loss_ratio` 改到极端值——这不是信息泄露，是可直接造成资金损失的未授权写操作。三者均已补 Token 保护。
- **伪造 `X-Forwarded-For` 可绕过全部认证**：`_get_client_ip()` 无条件信任该请求头，而 `verify_api_key()` 对 `local_ips` 免 Token 放行，且同一个可伪造的 `client_ip` 同时驱动 Token 放行、IP 白名单、速率限制三处判定。攻击者只需发送 `X-Forwarded-For: 127.0.0.1` 即可冒充本机，一次绕过三道防线并通过轮换该值绕过限流。新增 `trust_proxy` 配置项（默认 `false`，即不再读取该头），仅在网关确实位于受信任反向代理之后才应开启。
- `/api/v1/health/{account_id}` 改为需要 Token；`/api/v1/health`（全局）保留免 Token 可达以支持存活探测与前端"测试连接"（用户此时尚未配置 Token），但未携带有效 Token 时只返回 `total` / `healthy` 计数，`accounts` 明细置空——账号 ID 是遍历其他账号数据的入口，与刚收紧的 `/api/accounts` 是同一份数据，全公开会架空该保护。
- 消除 `_get_client_ip` 的重复实现：`server.py` 的副本改为委托给 `security.py`，避免两份逻辑各自演进（本次漏洞正是两处重复实现之一）。

### Security — Flask 后端（`web_server.py`）
> 在 `QMT_API_TOKEN` 已配置的前提下，补齐 Token 防线上的三处遗漏——这三处是 Flask 后端仅有的绕过 Token 直接可达的写/敏感端点。

- **两个网格模板端点漏挂鉴权**：`DELETE /api/grid/template/<name>` 与 `PUT /api/grid/template/<name>/default` 缺少 `@require_token`，是 Flask 后端仅有的两个无鉴权写端点（同文件其余 19 个 POST/PUT/DELETE 均已挂装饰器）。攻击者无需 Token 即可删除任意网格模板或篡改默认模板。现已补齐装饰器——至此 Flask 所有写端点 100% 受 Token 保护。
- **`/api/debug/status` 泄露真实券商账号 ID**：该端点无鉴权，返回 `config_account_id`、`qmt_acc_account_id`、`env_QMT_ACCOUNT_ID` 的明文真实账号 ID，以及本机文件路径。账号 ID 是可复用的身份标识，配合其他泄露面可用于针对性攻击。现已加 `@require_token` 保护，并对账号 ID 字段做脱敏（仅保留后 4 位）。本机文件路径予以保留（对本地多账号诊断有用，且非可复用凭证）。

### Fixed
- `trust_proxy` 配置在 `StandaloneConfig` → `XtQuantServerConfig` 链路上补齐透传，否则该字段在生产启动路径（`standalone.py`）下会是死配置，用户写进 `xtquant_manager_config.json` 也不生效。
- **网关手测 UI 对 `/api/v1/health/{id}` 永不发送 Token**：`test_ui_a.html` / `test_ui_b.html` 的 `doHealth()` / `doHealthAccount()` 均以 `noToken=true` 调用 `req()`（基于"健康检查无需认证"的旧假设）。该端点现已要求 Token，若不同步修改，用户在手测 UI 中会稳定收到 401 且无从排查；`/health` 总览也会因不带 Token 而拿不到 `accounts` 明细、健康卡片渲染为空。两处均已改为正常发送 Token，并同步修正端点说明与标签样式。
- **web2.0 网关模式 ETF/基金持仓涨跌幅不变化**：xtquant_manager 的 Flask 兼容持仓接口从 QMT 拿到的常是 6 位裸代码，此前 ETF/基金代码未按交易所规则补全后缀，`get_full_tick` 取不到 `lastPrice` / `lastClose` 时 `change_percentage` 会降级为 0。现统一在请求 tick 前补全后缀：`5/6/9` → `.SH`，`0/2/3/15/16/18` → `.SZ`，覆盖股票、ETF 与基金持仓。
### Tests
- 网关：`test/live_http_xtquant_manager.py` 原用 `X-Forwarded-For` 模拟远程客户端——正是本次禁用的机制。若不处理，其 401 断言会在实际返回 200 时依然"通过"，即**测试会假装安全**。已为该用例显式传入 `trust_proxy=True` 保留模拟意图，并新增两条断言锁住新行为：远程无 Token 时 `/health` 不返回账号明细、伪造 XFF 无法绕过 Token（`trust_proxy=False` 下应 401）。回归验证：`test/test_xtquant_manager/` 222 用例、`test_xqm_flask_compat` + `test_xqm_monitor_endpoints` + `test_multi_account_isolation`、`live_http_xtquant_manager.py` 32/32，全部通过。
- Flask：web_api 组 170/170、system_integration 39/39、grid_validation 38/38 通过；实测三个端点无 Token 返回 401、带 Token 返回 200，真实账号 ID 已脱敏。
- 持仓涨跌幅：`test/test_xqm_flask_compat.py` 新增 ETF/基金裸代码回归用例，模拟 `515050` → `515050.SH`、`159915` → `159915.SZ` 后分别计算 `+5.0%` 与 `-5.0%`，锁住网关模式 `change_percentage` 数据来源。
- 发布验证：使用 `C:\Users\PC\Anaconda3\envs\python39\python.exe test/run_integration_regression_tests.py --all-with-fast` 完整回归，**33 组、123 模块、2453 用例，2453 通过，0 失败，0 错误，0 跳过，成功率 100%**，耗时 840.2 秒。
### Docs
- `docs/site/xqm/guides/security.md`：删除"`/api/v1/health` 和 `/api/v1/health/{id}` 始终无需 Token"的过时描述，新增「端点鉴权一览」与「反向代理与 X-Forwarded-For」两节，安全级别对比表补 `trust_proxy` 列。
- `docs/site/xqm/api/observability.md`：改写"健康检查接口**无需认证**"，补充带 Token / 不带 Token 两种响应示例。
- `docs/site/xqm/configuration/reference.md`：补 `trust_proxy` 字段说明，修正 `api_token` 为空时的行为描述（并非"不验证"，而是仅本机可访问）。
- `docs/site/miniqmt/web-api.md`：认证段拆分 Flask / 网关两种模式的不同口径；`/api/accounts` 行去掉"无 Token"标注。
- `docs/site/miniqmt/web-frontend.md`：连接设置面板 Token 字段由"留空=不验证"改为"远程访问必填"，说明测试连接能通不代表数据端点可用，并补充持仓涨跌幅的 tick 口径与 ETF/基金后缀映射。
- `CLAUDE.md`：网关能力边界补充鉴权要求与 `trust_proxy` 约束。

### Security — web1.0 前端 XSS（`web1.0/script.js`）
> 路线 A：用转义堵死 innerHTML 注入点，不上 CSP / 不动 Tailwind / 不改 Token 存储。审查发现的 5 处拼接后端或用户可控数据的 innerHTML 全部修复。

- **`escapeHtml` 提升 + 复用**：原先完备的转义函数 `escapeLogHtml`（覆盖 `& < > " '`）被困在日志块作用域内，其余 4 处拼接点够不到。提升一份 `escapeHtml` 到 `DOMContentLoaded` 回调顶部，原 `escapeLogHtml` 改为委托，避免两份实现各自演进。
- **5 处注入点**：
    - 备选池 `<textarea>`（`stocks.join('\n')`）—— `</textarea><script>` 逃逸，已套 `escapeHtml`。
    - 网格交易明细 `trade_id` / `trade_time` / `trade_type` —— 后端字段未转义直插，已套 `escapeHtml`。
    - MACD 操盘建议 tooltip 的 `trend` / `base_position` / `grid` / `cross` / `updated` / `code` / `dif` / `dea` —— 逐字段转义。
    - 预览股票名称列表的 `name`（后端）/ `code`（用户输入）—— 转义；原仅转义单引号的 `safeCode` 改为 `^\d{6}$` 白名单。
    - 持仓行 `createStockRow` 的 `stock_name` / `open_date` —— 转义；`stock_code` 经 `^\d{6}$` 白名单降级为 `safeCode`（畸形输入 → `------`），用于所有内联事件 / `data-*` 属性 / 显示列。
- **设计取舍**：`createStockRow` 与预览列表的内联事件（`onmouseenter="showAdviceTooltip(event, '${code}')"`）采用**白名单**而非「改 `addEventListener`」——code 永远只能是纯数字，从根本上规避 HTML 属性 + JS 字符串双重上下文转义的坑，改动最小、零交互行为风险。日志块 [script.js:1564](https://github.com/weihong-su/miniQMT/blob/main/web1.0/script.js#L1564) 同模式的 code 已走 `escapeLogHtml`，非 XSS（`&#39;` 突破不了属性），保持原样。
- **未做（有意）**：CSP（Tailwind CDN 会削弱其意义）、Tailwind 本地化、web2.0 `v-html`（审查确认无字符串注入通路）、Token 改 httpOnly cookie（架构变更，单独立项）。

### Tests — web1.0 前端
- `node --check` 语法通过。
- XSS 负向对照（注入 `<img src=x onerror=alert(1)>` 与 `');alert(2);//`）：修复后转义名称无裸 `<`、白名单 code 无可突破字符；对照（未转义）确含可执行 payload——证明测试有效而非空跑。
- 回归：见本次 `--all-with-fast` 结果。

## [3.8.6] - 2026-08-07

> 本版本聚焦**重连状态一致性与信号可靠性**：修复重连瞬间旧 callback 污染新连接、瞬时止盈信号在被消费前丢失两类隐蔽缺陷，补齐重连后的持仓刷新与 QMT 自恢复探测，并让无法回收的超时线程变得可观测。同时包含此前未发布的模拟模式补仓修复。

### Fixed
- **重连后旧 callback 污染新连接状态**：`easy_qmt_trader.connect()` 每次重连都创建全新 `MyXtQuantTraderCallback`，但 `register_callback()` 只设置新 trader 自己的 `.callback`，旧 `XtQuantTrader.callback` 仍持有旧 callback 及其 `disconnect_callbacks`（内含 `PositionManager._on_qmt_disconnect` 绑定方法）。当 `_stop_trader_with_timeout()` 超时放弃等待时（daemon 线程无法被强制终止），旧 trader 连同回调继续存活，其延迟触发的 `on_disconnected` 会把新连接刚设好的 `qmt_connected` 错误置回 `False`，并把重连冷却清零，引发一次本可避免的 stop/connect 周期——而每次 `stop()` 都有再次卡死的风险，可级联放大。新增 `MyXtQuantTraderCallback.detach()` 与 `detached` 失效标记，`connect()` 在停止旧 trader **之前**先 detach（尽早关闭窗口）。刻意只切「连接状态类」推送（`on_disconnected` / `on_stock_order`），**保留 `on_stock_trade` 转发**：成交回报是真实资金变动，迟到仍有价值，且落库层按 `trade_id` 幂等去重，一并拦截反而可能永久丢失一笔成交流水。
- **瞬时止盈信号在被消费前丢失**：持仓监控每 `MONITOR_LOOP_INTERVAL`（3 秒）检测一次并覆盖式写入 `latest_signals`，而策略线程单只股票的实际消费周期约 `10 + 持仓数 + 股票池数` 秒（`_strategy_loop` 轮内每股 `sleep(1)`）。首次止盈是「跨过即触发」的瞬时信号：价格冲到 +6% 入队后回踩到 +5.9%，下一轮 `check_trading_signals()` 返回 `None`，原实现直接 `pop` 删除，策略线程取时队列已空——**该卖 60% 的单子整个消失且不会补触发**，直到价格再次上穿。新增信号保活：已入队未消费的动态信号在保活窗口内不因「本轮无信号」被删除（`grid_` 前缀信号走独立链路，不受影响）。
- **重连成功后持仓缓存未刷新**：`_start_qmt_connect_worker()` 成功分支只置 `qmt_connected` 并重注册回调，未置零 `last_position_update_time`，导致最长 `QMT_POSITION_QUERY_INTERVAL`（10 秒）内继续使用断连前的持仓快照；若断连期间发生外部成交，止盈止损会基于错误持仓判断。
- **QMT 自行恢复后仍触发冗余重连**：QMT 进程崩溃后自动重启时 `position()` 已能返回真实数据，但 `qmt_connected` 仍为 `False`，需累计 3 次错误才触发一次完整 stop/connect——而 `stop()` 每次都有卡死风险（正是上述旧 callback 缺陷的触发前提）。新增 `PositionManager._probe_qmt_recovered()`，用 `ping_xttrader()`（真实 `query_stock_asset` 探针）确认 QMT 确已应答后自恢复。**刻意不以「持仓查询返回空」作为依据**——`position()` 在断连时同样返回空 DataFrame，与「真的没有持仓」无法区分，据此自恢复会造成假健康。重连进行中 / 模拟模式 / 网关模式一律不探测。
- **模拟模式补仓完全失效**：`strategy.execute_add_position_strategy()` 的模拟分支以 `volume=` / `price=` 调用 `position_manager.simulate_buy_position()`，而该方法签名为 `(stock_code, buy_volume, buy_price, strategy)`。关键字参数名不匹配导致每次模拟补仓都抛 `TypeError`，异常被外层 `except` 吞掉、只留一行 error 日志，因此长期未被发现。已改为 `buy_volume=` / `buy_price=`。
- **模拟分支补仓不受冷却期约束**：2 分钟冷却时间戳 `last_trade_time[cool_key]` 原先只在实盘分支写入，模拟分支 `if success: return True` 直接返回，导致模拟模式可无限次连续补仓，与实盘行为不一致。已在模拟分支补齐冷却期写入，与实盘分支对齐。

### Added
- **动态信号执行前时效兜底**：信号执行使用的是生成时的 `current_price` 快照，而 `validate_trading_signal()` 此前对止盈类信号没有价格漂移防护。若只做上述信号保活，会把「丢单」换成「以过旧价格下单」。故同时在 `validate_trading_signal()` 入口加入信号年龄检查，超龄一律拒绝并返回 `signal_expired`（网格信号有自己的 `_validate_grid_signal_before_execute`，不重复拦截）。设计参照网格侧已验证的复核范式。
- 新增配置：`ENABLE_DYNAMIC_SIGNAL_KEEPALIVE`（默认 `True`）、`DYNAMIC_SIGNAL_KEEPALIVE_SECONDS`（默认 90 秒）、`DYNAMIC_SIGNAL_MAX_AGE_SECONDS`（默认 120 秒）。三者关闭/调整即可回退到原行为。
- **超时泄漏线程可观测**：`run_with_timeout()` 的 `future.cancel()` 无法取消已开始执行的任务，`cancel_futures` 也不中断运行中线程；QMT 卡死时每次超时都会泄漏一个线程，无人值守长跑持续累积。Python 无法强制终止线程，故不作「已修复」的假象处理，改为新增 `get_leaked_call_count()` / `reset_leaked_call_count()` 并按间隔（每 10 次）告警，使问题可观测、可诊断。

### Tests
- 新增 `test/test_p1_fixes.py`（16 用例）与 `p1_fixes` 测试组：覆盖重连缓存刷新（成功置零 / 失败不置零）、QMT 自恢复探测（ping 成功 / 失败 / 异常 / 重连中 / 模拟 / 网关六种路径）、信号保活（窗口内保留 / 超窗清除 / 开关关闭回退 / 网格信号不受影响）、执行前时效兜底（过期拒绝 / 新鲜放行）、超时泄漏计数（正常不计 / 超时计入 / 多次累加）。
- `test/test_trader_callback.py` 新增 `test_i2`~`test_i6`（5 用例）：旧 callback 延迟断连不污染新连接、`detach()` 语义、detached 后仍转发真实成交、detach 必须早于 stop。
- **负向对照验证**：逐项还原为修复前行为后，P0/P1 相关用例共 9 个失败（含核心的 `test_i2_stale_callback_disconnect_does_not_clobber_new_connection` 与 `test_p1_4_fresh_signal_survives_price_retrace`），确认新增用例确实能捕获对应缺陷，而非只会变绿的空测试。
- 修复既有测试隔离缺陷：`test_i1` 在全量回归中失败（`git stash` 验证：不带本次改动同样失败）。根因是 `test_qmt_ipc_position_manager_integration` 永久替换 `sys.modules["easy_qmt_trader"]` 为 stub，导致 `patch("easy_qmt_trader.XtQuantTrader")` 打在 stub 上、真实模块仍用真 `XtQuantTrader` 而去连真实 QMT。改用 `connect.__globals__` 定位真实模块 globals，绕过 `sys.modules` 污染。
- 新增 `simulation_trading_e2e` 测试组（4 个模块、53 个用例），补齐模拟交易模式此前的测试盲区 —— `simulate_buy_position` / `simulate_sell_position` 此前无任何专项测试，`test_system_integration.py` 中名为"模拟买卖流程"的用例实际只验证 `MockQmtTrader` 自身账本，未触及 `position_manager` 模拟链路：
    - `test_simulation_position_core.py`（19 例）— 加权平均成本、买入 0.0003 / 卖出 0.0013 手续费精度、首次部分卖出的获利分摊与 `profit_triggered` 置位、双层存储隔离（模拟持仓只落内存、流水落 SQLite）、超卖 / 零量 / 负量 / `available` 不足 / 未持仓等边界拒绝（每例三重断言：返回 False、余额未变、流水未增）。
    - `test_simulation_web_execute_buy.py`（10 例）— `POST /api/actions/execute_buy` 端到端串联 `Methods.add_xt_suffix` → `manual_buy` → `buy_stock` → `simulate_buy_position`（不 mock 中间层），覆盖代码后缀格式化、`M_simu` 策略标识、`ENABLE_ALLOW_BUY` 门控、模拟模式无视交易时间、`random_pool` / `custom_stock` 选股策略。
    - `test_simulation_strategy_execution.py`（14 例）— 策略层四条模拟分支（补仓 / 止损 / 半仓止盈 / 全仓止盈），含上述两个缺陷的回归锚点，以及 `sell_ratio` 取自 `INITIAL_TAKE_PROFIT_RATIO_PERCENTAGE`（小数 0.6）的公式锚定。
    - `test_simulation_mode_switch.py`（10 例）— `simulationMode` 运行时切换（重建内存库、清理 `qmt_trader`、不持久化）、`SIMULATION_BALANCE` 逐用例隔离的夹具自检、模拟模式账户口径（`available` / `total_asset` / 返回真实 `account_id` 而非 `'SIMULATION'`）。
- 修复新增测试引入的跨模块串扰：`run_integration_regression_tests.py` 会先 `__import__` 全部测试模块、之后才开始跑用例。L2/L4 原先在模块顶层把 `sys.modules['easy_qmt_trader']` 替换为 `MagicMock` 并留待 `tearDownModule` 还原，导致 `test_trader_callback` 的 `patch("easy_qmt_trader.XtQuantTrader")` 打在 Mock 上而非真实模块。已将 mock 作用域收紧到 `try/finally`，import 完成即刻还原。
- 使用 `C:\Users\PC\Anaconda3\envs\python39\python.exe test/run_integration_regression_tests.py --all-with-fast` 完整回归：**33 组、123 模块、2361 用例，2361 通过，0 失败，0 错误，0 跳过，成功率 100%**，耗时 1013.0 秒。

### Docs
- 修正实现与文档不一致的三处口径：
    - 删除 `PositionManager.signal_timestamps` 死字段（初始化后从未被读写），并把 `CLAUDE.md` / `AGENTS.md` / `faq.md` 中「确认 `signal_timestamps` 机制正常工作」更正为真实机制（`latest_signals[...]['timestamp']` + `get_pending_signals()` 的 300 秒过期过滤）。
    - 8 处 **FIFO → LIFO** 补漏：网格账本配对实现为 `ORDER BY opened_at DESC`（最近优先），v3.8.x 曾做过一轮文档更正但有遗漏，本次补齐 `CLAUDE.md` / `AGENTS.md` / `index.md` / `testing.md` / `web-api.md` / `web-frontend.md`。展示类查询的 `ASC` 属正常时序，未改动。
    - 更正「感知断连三条路径」表述：路径 C（thread_monitor 心跳探测）实际未启用——`check_qmt_connection_health()` 已实现但 `main.py` 刻意不注册 `heartbeat_check`（QMT 断连 ≠ 线程崩溃，ping 失败会触发无意义的线程重启噪音）。
- `configuration.md` 新增动态信号保活三个开关说明；`unattended.md` 补充重连自恢复探测与超时泄漏可观测；`stop-profit-loss.md` 说明信号保活与时效兜底机制；`CLAUDE.md` 止盈配置段同步新增开关。
- `testing.md` / `CLAUDE.md` / `AGENTS.md` / `README.md` / `QUICK_START.md` 同步测试统计到本次实测结果（33 组、123 模块、2361 用例；`fast` 子集 40 模块、911 用例）。

## [3.8.5] - 2026-08-01

> 本版本聚焦**实盘稳定性修复**：消除外部成交回报引发的 xttrader 死锁、修正 Tushare 日期入参导致的静默降级、兼容交易记录混合时间格式，并修正 web1.0 两处按钮行为与文案。

### Fixed
- **外部成交导致 xttrader 死锁**：在 QMT 客户端手工下单（或其他程序用同一账号交易）时，本机收到成交回报但匹配不到本机委托，此前会在回调线程内反向调用 QMT 同步接口，与回调线程互等而永久阻塞。三处收口：
    - `_record_external_trade_after_callback()` 改为只把 `last_position_update_time` 置零，让下一轮持仓监控自行同步，不在回调里请求持仓快刷。
    - `_confirm_filled_order()` 仅在 `matched_key or order_info` 为真（确实匹配到本机委托）时才调用 `_request_immediate_position_refresh()`。
    - 回调链路写流水时通过新增的 `get_stock_name(..., allow_qmt_lookup=False)` 关闭 QMT 持仓回查，名称改由缓存/xtdata/Tushare 等非阻塞源提供；`_save_trade_record()` 新增 `allow_qmt_name_lookup` 参数并对旧签名做 `TypeError` 兼容。
- **`xt_trader.stop()` 卡死拖垮重连线程**：新增 `easy_qmt_trader._stop_trader_with_timeout()`，把 `stop()` 放进 daemon 线程并按 `QMT_STOP_TIMEOUT`（默认 5 秒）超时放弃等待继续重连。`connect()` 的四条清理路径（清理旧实例 / 连接超时 / 连接异常 / 连接失败）统一走该入口，替换原先四段裸 `try: stop()`。
- **Tushare 日期入参未归一化**：`daily` 接口要求 `YYYYMMDD`，而项目内部（含盘中补齐历史数据的调用方）传的是 `YYYY-MM-DD`，此前直接透传导致 Tushare 返回空集并静默降级到 Mootdx。新增 `DataManager._format_tushare_date()` 统一转换，无法识别时回落到默认区间（近 365 天 / 今天）。
- **交易记录混合时间格式导致接口 500**：`trade_records.trade_time` 在库中可能混合 QMT 回报的微秒精度（`2026-07-31 09:31:50.610000`）、系统写入的秒级（`09:30:44`）和历史 ISO 格式，原先整列走 `pd.to_datetime` 会抛错。新增 `_format_trade_time_for_response()`：依次尝试带/不带微秒的严格解析，回退 `pd.to_datetime`，全部失败才原样返回并记 WARNING。
- **web1.0「初始化持股」按钮不显示成功**：`POST /api/holdings/init` 返回体缺 `status` 字段，前端据此判定失败。后端补齐 `status`（由 `success` 推导），并同步收紧测试断言。
- **web1.0「清空买卖日志」文案与实现不符**：二次确认提示原写作"删除所有交易记录**和持仓信息**"，而后端只执行 `DELETE FROM trade_records`。文案改为"清空全部买入/卖出日志……不会清空持仓数据"。

### Added
- 新增配置 `QMT_STOP_TIMEOUT = 5.0`（QMT 交易接口停止超时，秒）。

### Tests
- 新增/扩展用例：`test_trader_callback.py`（外部成交不触发回调内持仓回查、`stop()` 超时不阻塞重连）、`test_tushare_adapter.py`（日期格式归一化）、`test_web_api_complete.py`（混合时间格式、`holdings/init` 返回 `status`）。
- 使用 `C:\Users\PC\Anaconda3\envs\python39\python.exe test/run_integration_regression_tests.py --all-with-fast` 完整回归：**31 组、108 模块、2014 用例，2014 通过，0 失败，0 错误，0 跳过，成功率 100%**，耗时 871.99 秒。

### Docs
- `architecture.md` 新增「外部成交补账」小节，明确回调线程内不得回查 QMT 的约束及三处收口点。
- `unattended.md` 超时保护章节新增「xttrader 连接与清理超时」，说明 `_stop_trader_with_timeout()` 机制与死锁背景。
- `configuration.md` 新增「xttrader 直连参数」表（`USE_SYNC_ORDER_API` / `QMT_CONNECT_TIMEOUT` / `QMT_STOP_TIMEOUT`），Tushare 章节补充日期入参自动归一化说明。
- `web-api.md` 补充交易时间格式兼容说明、`clear_buysell` 只删交易记录的语义、`holdings/init` 返回 `status`。
- `web-frontend.md` 新增「数据管理按钮语义」表与文案对齐提示。
- `CLAUDE.md` 常见问题新增第 7 条「外部成交后系统卡死 / 重连线程僵住」。
- 同步更新 `testing.md` / `CLAUDE.md` / `README.md` 的测试统计到 v3.8.5 实测结果。

## [3.8.4] - 2026-07-28

> 本版本将**动态止盈止损开关下沉到个股层面**：全局开关之下新增每只股票的独立闸门，可在 web1.0 持仓列表用拨动开关随时暂停/恢复单只股票；同时优化 web1.0 持仓列表与下单日志的排版可读性。

### Added
- **个股级动态止盈止损开关**：`positions` 表新增 `stop_profit_enabled` 字段（默认 `1`=开启，向后兼容）。与全局 `ENABLE_DYNAMIC_STOP_PROFIT` / `ENABLE_AUTO_TRADING` 为 **AND** 关系——全局关则全关，全局开时可单独暂停某只股票；被关闭的个股跳过信号检测并清理其残留动态信号，不影响网格信号与其他股票。
- **写入入口** `PositionManager.set_stop_profit_enabled()`：仿 `GridTradingManager.set_session_enabled` 的开关范式，只更新单列 + `_increment_data_version()`，不触碰 `update_position` 核心路径。
- **新增端点** `POST /api/holdings/stop_profit`（参数 `stock_code`、`enabled`，需 Token）。
- **web1.0 持仓列表末列「自动止盈」拨动开关**：纯 CSS iOS 风格滑动开关（不引入任何库），切换即持久化，失败自动回滚并提示。
- **网关模式同步支持**：`xtquant_manager/stop_profit.py` 每轮检测前读取账号 `data_<账号>/trading.db` 的开关表并跳过被关闭的个股；库/列/行缺失一律按"开启"处理，保证向后兼容。

### Changed
- **web1.0 持仓列表**：首列表头由全选 checkbox 改为「网格」文本并居中（随之移除已失效的全选逻辑）；表头文字精简为涨幅/成本/盈亏/可用/浮盈/冲高/止损/建仓/基准/自动止盈并统一居中。
- **web1.0 下单日志**：移除恒空的 `log-col-side` 列；B/S 改为买红卖绿加粗（原先挂 `strategyClass`，网格/外部策略返回空串导致方向不着色）；列宽收紧、金额列弹性右对齐并补齐表头时间列占位，表头与记录严格对齐。
- **web1.0 布局比例**：持仓列表与下单日志由 2:1 调整为 3:1，持仓列表获得更多宽度。
- **消息提示改为 fixed 浮层**：`#messageArea` 脱离文档流，消息出现/消失不再挤压页面造成布局抖动（原先插入 DOM 会把下方内容整体推下再弹回）。

### Tests
- 新增 16 个用例：门控 7（个股开关关闭不入队/重开恢复/清理残留/不误删网格信号/默认开启/持久化+版本自增/不存在持仓）、Web API 4、网关 5。
- 使用 `C:\Users\PC\Anaconda3\envs\python39\python.exe test/run_integration_regression_tests.py --all-with-fast` 完整回归：31 组、108 模块、2004 用例，2004 通过，0 失败，0 错误，成功率 100%，耗时 672.75 秒。

### Docs
- 更新 `CLAUDE.md`（门控规则、持久化字段表、API 列表）。
- 更新止盈止损文档：门控表新增个股开关行，新增「个股级开关」小节（AND 语义、Web 操作、网关行为），字段表补充 `stop_profit_enabled` 及旧库自动迁移说明。
- 更新 Web 前端文档：系统性与代码实现对齐——补全完整 16 列表头释义与字段对照表、修正顶部控制条描述（`ENABLE_DYNAMIC_STOP_PROFIT` 为后端配置开关无前端 UI、网格自动/暂停位于对话框内、补充 Token localStorage 来源、web2.0 从"3 个开关"更正为 7 个控件）、网关能力边界修正（下单 UI 仅在直连下显示、SSE 直连可用）、网格悬停卡片新增"运行时长"字段、启动菜单补全 21 个完整选项。
- 更新 Web API 文档：系统状态表新增 `GET /api/macd/advice`（MACD 操盘建议），修正 `POST /api/v1/stop-profit/config`（原误标为 GET），v1 摘要表补充 Token 标注。

## [3.8.3] - 2026-07-25

> 本版本新增 **MACD 操盘建议悬浮窗**：web1.0 / web2.0 悬停账号(深证成指)或持仓个股名称，弹出"底仓 / 网格"参考建议及迷你全景图。

### Added
- **MACD 操盘建议后端**：新增 `macd_advisor.py`(决策矩阵纯函数 `classify` + 逐日序列构建 `_build_series` + 5 分钟缓存)与只读端点 `GET /api/macd/advice`。决策方向看 DEA、0 轴位置看 DIF；复用 `data_manager.update_stock_data` / `indicator_calculator` / `get_indicators_history`。
- **悬浮迷你全景图**：悬浮窗下半部渲染日 K 线 + MA8/MA34 均线 + MACD(DIF/DEA/柱/0轴) + 底部"底仓/网格"区间色带(左侧图例、段内简化文字)。web1.0 原生 SVG(`renderMacdChartSVG`)、web2.0 共享 TS 渲染器 `web2.0/src/utils/macdChart.ts`，两端输出逐字节一致。
- 悬浮窗右上角新增"操作建议"胶囊标签(仿网格卡片风格)。

### Tests
- 新增 `test/test_macd_advisor.py`(25 用例，覆盖决策四象限、DIF 轴、序列构建、MA8/MA34)。
- 使用 `C:\Users\PC\Anaconda3\envs\python39\python.exe test\run_integration_regression_tests.py --all-with-fast` 完整回归：31 组、1963 用例，1963 通过，0 失败，0 错误，成功率 100%。

## [3.8.2] - 2026-07-24

### Changed
- **网格真实盈亏账本改为 LIFO 最近优先配对**：`grid_lots` 普通卖出优先匹配最近买入批次；`grid_lot_matches` 中先卖后买的底仓回补优先匹配最近未回补卖出，使策略绩效口径贴近“上涨卖出、回落买回”的网格闭环。

### Tests
- 使用 `C:\Users\PC\Anaconda3\envs\python39\python.exe test\run_integration_regression_tests.py --all-with-fast` 完整回归：31 组、107 模块、1963 用例，1963 通过，0 失败，0 错误，成功率 100%。

### Docs
- 更新 README、架构文档和在线网格/数据库文档中的真实账本口径说明，从 FIFO 调整为 LIFO 最近优先。

## [3.8.1] - 2026-07-15

> 本版本聚焦**实盘成交确认闭环与 Web 网格状态口径修正**：动态止盈止损、补仓和网格交易均以成交确认为准写入普通成交流水；web1.0 网格悬停卡片统一真实盈亏和中心价偏离展示口径。

### Changed
- **成交确认后写 `trade_records`**：实盘动态止盈止损、补仓和网格委托不再在委托提交阶段写普通成交流水，统一等成交回报或对账兜底确认后落库，避免 Web 交易记录出现未成交委托。
- **网格悬停卡片口径统一**：web1.0 已启动网格个股的悬停卡片统一读取后端 `pnl_snapshot` 真实盈亏，小数比例由前端统一格式化为百分比，避免重复乘以 100。
- **中心价偏离口径明确化**：`/api/grid/session/<stock_code>` 返回中心漂移偏离、市价偏离和有效偏离三类字段；悬停卡片“中心价偏离”仅展示当前网格中心价相对初始中心价的漂移，并标注上移/下移。

### Fixed
- 修复网格悬停卡片中“盈亏率”可能把后端百分比和小数比例混用导致显示错误的问题。
- 修复“中心价偏离”展示混入当前市价偏离的问题；自动退出仍使用 `max(drift_deviation, market_deviation)` 作为有效偏离。

### Tests
- 新增/扩展 `test/test_web_api_complete.py`，覆盖 `/api/grid/session/<stock_code>` tooltip 字段的小数比例、真实盈亏快照和偏离度字段。
- 新增 `test/test_web1_grid_dialog_static.py`，静态验证 web1.0 悬停卡片不再重复缩放后端比例，且中心价偏离按后端中心漂移字段展示。
- 完整集成回归：`C:\Users\PC\Anaconda3\envs\python39\python.exe test/run_integration_regression_tests.py --all-with-fast`，31 组、107 模块、1933 用例，1933 通过、0 失败、0 错误、0 跳过，成功率 100%，耗时 633.95 秒。

### Docs
- 更新 README、Web 前端文档和 Web API 文档，说明网格悬停卡片的数据来源、比例格式、中心价偏离和成交确认后写流水语义。
- 更新网格交易文档，补充偏离度双口径、有效偏离退出规则，以及三种 xttrader 通道下成交兜底确认后写 `trade_records` 的约束。
- 更新测试框架文档到 v3.8.1 完整回归结果。

## [3.8.0] - 2026-07-13

> 本版本聚焦**大QMT RPC 交易通道 P5 下单联调闭环与配置体验优化**：price_type 调用方可控透传、.env fallback 生产可用、控制台 XtTrader 通道总控菜单（三通道一键切换）。

### Added
- **miniqmt.bat XtTrader 通道总控菜单 `[p]`**：三通道（miniQMT 直连 / 大QMT 文件IPC / 大QMT RPC）可视状态显示与一键切换，支持 RPC Redis 连接配置（host/port/db/password）、下单安全开关切换，同时自动处理通道互斥。
- **.env fallback 机制**：`config.py` 顶部新增 `_load_dotenv_fallback()`，import 时把项目根 `.env` 补进未设置的环境变量。优先级：Windows 用户级/系统环境变量 > .env。零新依赖，自写解析器（KEY=value / # 注释 / 剥引号 / utf-8-sig）。
- **`.env.example` 全面改写**：对齐完整 `.env` 结构（QMT路径/Web API Token/Tushare/IPC/RPC/数据源），所有敏感值替换为占位符，添加分组注释与配置优先级说明。
- **测试隔离开关 `MINIQMT_DISABLE_DOTENV`**：`test/conftest.py` + `test/run_integration_regression_tests.py` 顶部设开关，防止本地 `.env`（含真实 token）污染回归测试基线。
- **大QMT RPC Redis 部署文档** `docs/site/miniqmt/qmt-rpc-redis-setup.md`：Memurai 安装、密码配置、L1/L2 连通性验证、跨机补充，已挂 mkdocs 导航。

### Changed
- **`QmtRpcTrader._send()` price_type 透传**：`_send()` / `buy()` / `sell()` / `order_stock()` 接受调用方显式指定 `price_type` 并透传到 vendored → passorder；不指定时按价格自动推断（price=0 → LATEST_PRICE，否则 → FIX_PRICE）。
- **`_launcher.py` 菜单重构**：原 `[o]` IPC 配置保持不变，新增 `[p]` XtTrader 通道总控（含 `cmd_xttrader_config` + 状态辅助函数），主菜单底部实时打印当前通道简述与 RPC 详情。选择范围从 `a-o` 扩展到 `a-p`。
- **联调 checklist 更新**：`qmt-trader/大QMT-RPC联调checklist.md` 下单闭环全部勾选，新增 strategy_name 匹配和 price_type 透传排障条目。

### Fixed
- 首次启用 .env fallback 后全量回归 54 个 failure（本地 `.env` 含真实 token 导致 web_api 401 + 数据源路由漂移）→ `MINIQMT_DISABLE_DOTENV` 修复，1912/1912 全绿。
- `QmtRpcTrader._send()` 原忽略 `price_type` 参数自行推断 → 改为透传（调用方指定时生效）。

### Tests
- `test/test_qmt_rpc_trader.py`：13 → 67 用例。新增连接生命周期、断连回调、Redis 推送事件模拟、卖单路径、资金校验（check_stock_is_av_buy/sell）、健康诊断、order_id_map 截断、市价 vs 限价 price_type、空持仓、空 available 字段降级。
- `test/test_config_env_overrides.py`：新增 `TestDotenvFallback` 5 用例（补缺/优先级/引用剥离/注释跳过/缺失文件 no-op）。
- 全量集成回归 `--all-with-fast`：31 组、1912 用例、1912 通过、0 失败、0 错误，成功率 100%。
- P5 真实联调验证（Redis Memurai + 大QMT BIGQMT_REDIS_DRYRUN，账号已脱敏）：L0 redis 库 → L1 Redis 直连 → L2 RPC ping/rpc_alive → 资产/持仓查询返回真实数据 → 下单闭环（strategy_name 匹配后查到委托、sysid 回填、撤单成功）。非交易时段废单 status=57（预期），完整链路 passorder→sysid→查询→撤单已验证。联调脚本：`test/live_qmt_rpc_readonly_check.py` / `test/live_qmt_rpc_strategy_check.py`。

### Docs
- 更新 CLAUDE.md：v3.7.0+ 配置开关、三通道概述、.env fallback 机制、QmtRpcTrader 模块职责、qmt-trader/ 子模块说明。
- 更新 `docs/site/miniqmt/configuration.md`：mermaid 图新增 RPC 通道、四通道表格、RPC 参数完整列表（12 项）。
- 更新 `docs/site/miniqmt/index.md`：核心特性新增 xttrader 降级通道和 .env fallback，下一步链接新增 RPC Redis 部署文档。
- 更新 `docs/site/miniqmt/architecture.md`：模块职责新增 qmt-trader/ 子模块说明。
- 更新 `release_version.json` → v3.8.0。

## [3.7.0] - 2026-07-13

> 本版本聚焦**大QMT RPC 交易后端（QmtRpcTrader）P5 只读联调与 price_type 透传修复**。

### Added
- **大QMT RPC 交易后端 `QmtRpcTrader`**：第四种交易通道，基于 vendored xtquant_big_convert，通过 Redis/ZMQ RPC 驱动大QMT策略进程执行交易。`_create_qmt_trader()` 四选一工厂，`ENABLE_QMT_RPC_FALLBACK` / `QMT_RPC_TRANSPORT` / `QMT_RPC_REDIS_*` / `QMT_RPC_ALLOW_ORDER` 等配置项。（v3.6.0 引入代码，v3.7.0 完成 P5 只读联调验证）
- **RPC 只读联调验证**：L0(redis库)/L1(Redis直连)/L2(RPC链路) 三阶自检，ping → query_stock_asset/position/orders/trades 返回真实数据，联调脚本留存 `test/live_qmt_rpc_readonly_check.py`。

### Fixed
- **`_send()` price_type 参数忽略**：`buy/sell/order_stock` 接口接受 `price_type` 参数但 `_send()` 不转发 → 修复为调用方指定时透传，不指定时按价格自动推断（price=0→LATEST_PRICE，否则→FIX_PRICE）。

### Docs
- `qmt-trader/大QMT-RPC联调checklist.md`：新增 strategy_name 匹配排障、price_type 透传说明。

## [3.6.0] - 2026-07-10

> 本版本聚焦**实盘委托生命周期与无人值守生产安全**：首次止盈状态改为成交回报确认后落地，动态止盈止损信号在已有在途委托时阻断，撤单重挂价格增加多级兜底；同时发布大QMT文件IPC交易通道、xtdata tick 推送缓存和行情健康严格门禁。

### Added
- **大QMT文件IPC交易通道**：新增 `qmt-trader/qmt_ipc_trader.py`、`qmt_trade_client.py`、`QMT_trade_executor.py` 和部署手册，支持在 miniQMT xttrader 直连受限时，通过大QMT内置 Python 脚本执行下单/撤单/成交回报轮询；多账号自动隔离到 `{QMT_IPC_ROOT}/{account_id}/`。
- **控制台配置入口**：`miniqmt.bat` / `scripts/_launcher.py` 增加 Tushare Pro 与大QMT IPC Trader 快捷配置、连通性检查和心跳检查。

### Changed
- **首次止盈实盘确认语义**：`take_profit_half` 实盘委托提交成功后不再立即标记 `profit_triggered=True`，改为成交回报确认后更新内存与 SQLite，避免委托未成交时误进入动态止盈阶段。
- **在途委托防重保护**：动态止盈止损入队和最终信号校验都会检查本地 `pending_orders` 与 QMT 活跃委托；同一股票已有在途卖单时阻断新止盈/止损信号，防止重复卖出。
- **撤单重挂价格兜底**：`PENDING_ORDER_REORDER_PRICE_MODE="best"` 下买三价为 `0` 或缺失时，按买一价、最新价、收盘价、原信号价逐级降级；`sell_stock(price=0)` 也会自动改为获取有效买盘/最新价。
- **行情源健康门禁默认启用**：`MARKET_HEALTH_OBSERVE_ONLY` 默认改为 `False`，持仓监控会按健康评分和数据源策略判断行情是否可参与交易信号检测。
- **xtdata tick 推送缓存**：优化实时行情读取路径，减少重复 tick 请求并提升持仓监控循环稳定性。
- **动态止盈止损信号门控**：监控线程仅在 `ENABLE_DYNAMIC_STOP_PROFIT` 与 `ENABLE_AUTO_TRADING` 同时开启时才检测并写入动态止盈止损信号，关闭自动止盈时清理残留动态信号，避免日志刷屏。

### Fixed
- **撤单后重挂跟踪丢失**：修复旧委托撤销成功后先重挂再清理，导致新委托跟踪记录被误删的问题。
- **自动止盈关闭后的日志刷屏**：修复持仓持续满足止盈条件时，监控线程每 3 秒反复入队、策略线程反复清理的循环。

### Security
- **账号信息脱敏**：将 IPC、XtQuantManager 示例文档、测试样例和 Web 占位提示中的真实资金账号统一替换为 `TEST_ACC_1` / `TEST_ACC_2`，避免发布包泄露生产证券账号。

### Tests
- 使用 `C:\Users\PC\Anaconda3\envs\python39\python.exe test/run_integration_regression_tests.py --all` 完成全量集成回归：28 组、70 模块、1039 用例，1039 通过，0 失败，0 错误，成功率 100%。
- 新增/扩展 `test_trader_callback` 与 `test_order_rejection`，覆盖成交后标记首次止盈、在途委托阻断、撤单重挂跟踪保留、买三价为 0 时价格降级、卖出价为 0 时自动兜底。

### Docs
- 更新配置参考、止盈止损策略、Web 前端/Web API、测试框架、README 与开发指南，说明 v3.6.0 的委托确认语义、行情健康默认门禁和最新回归统计。

## [3.5.0] - 2026-07-09

> 本版本聚焦**网格交易实盘落账准确性**：部分成交聚合落账避免QMT拆单导致重复记录，买卖量基数统一确保网格对称运行。同时新增 Tushare 数据源适配。

### Added
- **Tushare 数据源适配**：新增 tushare 股票行情数据接口适配，作为 xtdata/Mootdx/baostock 之外的数据来源扩展（`test/test_tushare_adapter.py` + `test/smoke_tushare.py`）。

### Changed
- **网格部分成交聚合落账**：`handle_deal_callback` 改为部分成交阶段只累积填充量不落账（不写 `grid_trades`/`trade_records`，不重建网格），全部成交后一次性聚合写入（1条 `grid_trades` 加权均价 + 1条 `trade_records` + 1次 `_rebuild_grid`），避免 QMT 拆单（如 1300 股拆成 12 笔）导致重复落账和统计失真。DB失败时回滚 pending 累积量，保留 pending 等待补偿确认重试。
- **网格买卖量基数统一**：有持仓时买入量与卖出量使用同一基数 `current_volume × position_ratio`，确保每档买卖操作量对称；无持仓时回退为基于金额计算；买入量始终受 `max_investment` 硬上限约束。`execute_grid_trade` 中 BUY 信号也预取持仓快照（原仅 SELL）。
- 聚合落账用 `order_id` 作为 `trade_id`，避免多笔部分成交使用无意义的券商 `trade_id`。

### Tests
- `test_grid_live_order_confirmation` — 部分成交聚合语义已同步更新
- `test_grid_bugfix_c1` — DB失败+回滚逻辑更新
- `test_grid_mece_regression` — 部分成交统计预期更新
- `test_grid_trade_buy` / `test_grid_trade_sell` — 聚合 trade_id 更新
- `test_max_investment_strict` — 买入量基于持仓的预期值更新
- 新增 `test_tushare_adapter` / `smoke_tushare` — tushare 适配器单元测试与冒烟
- 集成回归测试新增 tushare 适配器模块到 fast 组

### Docs
- 更新 `docs/site/miniqmt/grid-trading.md` 部分成交聚合与买卖量统一文档

## [3.4.0] - 2026-07-04

> 本版本聚焦**无人值守长稳运行与自动操作开关解耦**：新增数据库维护与日志轮转，将自动交易拆为「总开关 → 策略分开关 → 单只会话开关」三层结构，并把发布版本号收敛到单一来源统一管理。

### Added
- **自动操作三层开关**：新增全局总开关 `ENABLE_AUTO_OPERATION`（默认 `False`，运行时开关、不持久化），与 `ENABLE_AUTO_TRADING`（动态止盈止损分开关）、`ENABLE_GRID_TRADING`（网格分开关）解耦，形成「总开关 → 策略分开关 → 单只网格会话 `grid_trading_sessions.enabled`」结构；关闭总开关时所有自动策略停止产生新单，监控线程仍持续检测信号。web1.0 / web2.0 自动操作控制同步调整。
- **数据库维护任务**（[maintenance.py](https://github.com/weihong-su/miniQMT/blob/main/maintenance.py)，`ENABLE_DB_MAINTENANCE=True`）：独立线程每日非交易时段（`DB_MAINTENANCE_TIME="00:10:00"`）清理过期追加型历史数据，删除行数达阈值（`DB_MAINTENANCE_VACUUM_MIN_DELETED_ROWS=1000`）后执行 `VACUUM` 回收空间；`DB_MAINTENANCE_REQUIRE_NON_TRADE_TIME=True` 确保不影响盘中交易。
- **日志轮转**：XtQuantManager 批处理重定向日志按大小轮转（`XQM_LOG_MAX_SIZE=10MB` × `XQM_LOG_BACKUP_COUNT=5`），随维护任务触发；主日志沿用 `RotatingFileHandler`。
- **发布版本号单一来源**：新增 `release_version.json` 作为唯一版本号出处，web1.0 / web2.0 页面标题、[web_server.py](https://github.com/weihong-su/miniQMT/blob/main/web_server.py)、`web2.0/vite.config.ts` 均通过 `%MINIQMT_RELEASE_VERSION%` 占位符注入，避免版本号分散硬编码。
- **baostock API Key 支持**：新版 baostock(0.9.x) 收紧访问后，登录前经 `set_API_key` 传入 `BAOSTOCK_API_KEY`（环境变量，默认空则匿名访问）。

### Changed
- **baostock 接入规范化**：依赖约束由 `==0.9.1` 放宽为 `>=0.9.1`；新增登录超时 `BAOSTOCK_LOGIN_TIMEOUT=5s`、连续失败冷却 `BAOSTOCK_RETRY_COOLDOWN=300s`、失败阈值 `BAOSTOCK_MAX_CONSECUTIVE_FAILURES=3`；`ENABLE_BAOSTOCK_STOCK_NAME_LOOKUP` / `ENABLE_BAOSTOCK_HISTORY_DATA` 默认关闭，历史行情默认改走 Mootdx，避免无人值守时外部接口反复报错。
- **web1.0 下单日志**：改为定时刷新并优化视觉样式与可读性。
- **Web 页面标题**：统一附带发布版本号（如「交易监控面板 - miniQMT v3.4.0」）。

### Fixed
- 完善行情源健康检测验证逻辑，减少误判。
- 优化止损委托阻断处理，避免异常委托状态阻塞后续止损。
- 网格实盘成交记录延迟到成交回报到达后再登记，避免委托未成交即入账。
- 修复 MkDocs strict 模式构建告警。

### Docs
- 无人值守文档新增「数据库维护与日志轮转」章节；配置参考补充自动操作三层开关、baostock 接入、数据库维护与保留天数、日志轮转参数。

### Database
- 数据库维护任务按保留策略清理追加型历史表：`trade_records`（`TRADE_RECORD_RETENTION_DAYS=1095`，3 年）、`grid_trading_sessions`（`GRID_SESSION_RETENTION_DAYS=365`，仅非 active）、`premarket_sync_history`（365）、`config_history`（365）、autobuy `decision_log`（`AUTOBUY_DECISION_LOG_RETENTION_DAYS=90`）。

## [3.3.0] - 2026-06-27

### Added
- 新增自动买入模块文档：说明 `miniqmt_autobuy` 独立进程、候选池筛选、大盘指数门禁、防重风控、调度与复盘库。
- 新增行情源健康评分文档：说明轻量内存版评分、不落库、观察模式、配置项和 `/api/market/health` 快照接口。

### Changed
- 同步 README、AGENTS、CLAUDE 和在线文档到当前代码：补充 `miniqmt.bat` 自动买入菜单 `[j]`-`[m]`、`--all-with-fast` 回归测试参数、当前测试分组规模、网格真实账本详情接口 `/api/grid/ledger/<session_id>`。
- 更新 Web/API 文档的网关能力边界：`/api/grid/sessions` 在 xtquant_manager 网关模式下支持只读兼容返回，网格写操作和账本详情仍需 Flask 直连。
- 更新配置与架构文档：补充历史数据同步节流/超时参数、自动买入独立配置文件和独立进程定位。
- 同步网格启动条件：`GRID_REQUIRE_PROFIT_TRIGGERED` 当前默认值为 `False`，持仓个股默认不再要求先触发首次止盈即可启动网格；设为 `True` 时仍作为保守安全阀。
- 更新测试统计口径：当前配置 29 个测试组（含 `fast`）、89 个模块引用、64 个唯一测试模块；最近 `--all` 回归为 28 组、65 个模块引用、961 个用例 100% 通过。

## [3.2.0] - 2026-06-13

> 本版本聚焦**网格交易实盘化**：以「成交回报为准」重构订单闭环，新增对手价下单、涨跌停/停牌防护、启动对账与真实盈亏账本，使网格策略可安全用于实盘。

### Added
- **实盘委托成交确认**（`GRID_CONFIRM_LIVE_ORDER_BY_DEAL`，默认 `True`）：实盘下单后先登记待确认委托（`grid_orders` 表），等成交回报 `handle_deal_callback` 到达再落账并重建网格；支持部分成交累计、`trade_id` 幂等去重、单事务落账
- **对手价下单**（`GRID_USE_COUNTERPARTY_PRICE`，默认 `True`）：买取卖三价 / 卖取买三价提高成交概率；`GRID_COUNTERPARTY_BUY_PRICE_BUFFER_RATIO`（2%）按风险价预占资金防止突破 `max_investment`
- **涨跌停 / 停牌防护**（`GRID_ENABLE_PRICE_LIMIT_GUARD`，默认 `True`）：下单前 `_check_tradable` 检查盘口，封板/停牌跳过本次交易，涨跌停价获取失败 fail-open；容差 `GRID_PRICE_LIMIT_EPS`
- **信号执行前复核**：信号有效期（`GRID_SIGNAL_MAX_AGE_SECONDS`，60s）+ 价格漂移（`GRID_SIGNAL_MAX_PRICE_DRIFT_RATIO`，1%）双重校验，丢弃陈旧/失真信号
- **启动对账（startup reconcile）**：系统重启从 `grid_orders` 恢复未完成委托，查询券商当日成交/委托补记差异、关闭终态委托
- **对手方资金/持仓预留**：下单计划扣除待成交委托占用，防止锁外窗口期重复下单超额
- **真实盈亏账本**：新增 `grid_lots`（买入批次）+ `grid_lot_matches`（初版 FIFO 卖出配对，当前已在 Unreleased 改为 LIFO 最近优先）表；`get_pnl_snapshot` 统一盈亏视图按数据可用性分级（`ledger_true_pnl` / `memory_true_pnl` / `cash_flow_legacy` / `fallback_market_value_ratio`），含已实现/未实现盈亏与降级标记
- **网格盈亏前端面板**：web1.0 / web2.0 新增 `GridStatusPanel`，展示利润来源、降级提示，Web API 网格端点返回 `pnl_snapshot`
- **清仓残留持仓告警限频**（`CLEARED_POSITION_WARNING_INTERVAL`，默认 1800s）：券商盘后仍返回已清仓行时降噪，超频降为 DEBUG

### Changed
- `miniqmt.bat` 调整 Python 虚拟环境优先顺序
- 精简部分报错信息（`easy_qmt_trader`）
- 加固股票名称解析（`data_manager` / `position_manager` / `xtquant_manager.client`），提升名称缺失/异常时的健壮性

### Fixed
- 防止陈旧的首次止盈半仓回撤误触发（`guard stale half take-profit pullbacks`）
- 避免盘后已清仓持仓的成本价告警刷屏

### Database
- 新增表：`grid_orders`、`grid_lots`、`grid_lot_matches`
- `grid_trading_sessions` 新增字段：`risk_level`、`template_name`、`total_buy_volume`、`total_sell_volume`（均带自动迁移）
- `grid_orders` 新增字段：`reserved_price`（带自动迁移）

### Docs
- 网格交易文档新增「实盘交易机制」章节；配置参考补充网格实盘参数；数据库文档更正表名 `grid_sessions` → `grid_trading_sessions` 并补全订单/账本表

## [3.1.0] - 2026-05-30

### Added
- **web2.0 启动模式选择**: `miniqmt.bat` 菜单 [7]/[8]/[9] 启动前可选 `web1.0` (Flask :5000 起) 或 `web2.0` (xtquant_manager :8888)，偏好持久化到 `data/.web_mode`
- **xtquant_manager 内嵌 web2.0**: 网关启动后 `http://localhost:8888/` 直接托管 `web2.0/dist/`（静态文件 + SPA fallback），菜单 [g] 打开浏览器
- **Flask 兼容 API 端点**（`xtquant_manager/server.py`）使 web2.0 前端无需改造即可在网关模式下运行：
  - `GET /api/status` `/api/positions` `/api/positions-all` `/api/connection/status` `/api/config` `/api/trade-records`
  - `GET /api/accounts` — 无 Token 公开列出账号 ID，互联网只读用户也能正确发现多账号（无 token 时不再退化为只显示第一个账号）
  - 字段映射对齐 Flask 顶层格式，QMT 实时数据 + SQLite 持久化元数据合并，账号隔离基于 `X-Account-Id` 请求头
- **网关模式动态止盈状态查询**: `/api/v1/stop-profit/status` `/config` `/toggle`，复用 `position_manager` 算法
- **网关模式只读防护**: web2.0 在 `isGatewayMode()` 时禁用自动操作总开关/动态止盈控制/参数保存/模拟买入/初始化按钮，显示「🔒 网关模式 · 只读监控+下单」徽章
- **连接设置面板**: 顶部齿轮 ⚙ 进入，支持「网关模式 / 直连模式」切换、网关地址 + API Token 配置、测试连接（8s 超时 + 非 JSON 检测 + 详细错误）、HTTPS Mixed Content 警告、保存后自动 `discoverAccounts()` 刷新账号下拉
- **iPhone / 移动端适配**: 持仓表格 `overflow-x-auto` 横向滚动 + `min-w-[800px]` 保表头不挤压；HeaderBar 按 `sm:` 断点响应式堆叠；竖向单列布局 + 止盈列改图标
- **Vercel 一键远程部署**: 根目录新增 `vercel.json` 指定 web2.0 构建命令与输出目录，配合 Cloudflare Tunnel 实现「Vercel 前端 + Windows QMT 后端」远程部署
- **绑定地址与客户端地址分离**：`XQM_DEFAULT_HOST=0.0.0.0` (绑定) + `XQM_CLIENT_HOST=127.0.0.1` (客户端目标)；启动菜单同时显示「本机 URL」+「局域网 URL」方便从其他设备访问

### Changed
- **web2.0 交易日志**: 网关模式从「QMT 当日成交/委托」改为优先读 SQLite `trade_records` 表（与 web1.0 同源，含名称/时间/策略/历史买卖），SQLite 无记录时回退 QMT
- **web2.0 持仓字段补齐**: 改用 SQLite 持久化数据替代 xtdata/公式估算，网关模式下持仓名称、建仓日期、止损价能正确显示
- **web2.0 盈亏颜色按 A 股习惯**: 红涨绿跌（与原默认的绿涨红跌相反）
- **web2.0 监控/止盈按钮文案**: 「开始监控/停止监控」「开启动态止盈/禁用动态止盈」（替代 ON/OFF）
- **web2.0 配置面板布局**: 4 列网格 + 标签右对齐 + 紧凑输入框；买入操作整合到 HeaderBar 第 3 行（移除独立 BuyPanel 卡片）
- **web1.0 默认只绑本机**: `WEB_SERVER_HOST=127.0.0.1`，web2.0/xtquant_manager 负责对外（避免 web1.0 误暴露完整写操作 API 到公网）
- **`xtquant_manager` 健康检查日志降噪**: 减少非异常情况下的常规健康检查输出

### Fixed
- **web2.0 网关模式涨跌幅恒为 0**: 持仓裸代码缺少市场后缀（`.SZ`/`.SH`），网关请求 tick 失败，补齐后缀
- **web1.0 持仓不刷新**: SSE `onmessage` 因 `wasSimulationMode` 未定义崩溃，导致后续推送被中断
- **web2.0 连接设置变更后账号下拉未刷新**: 切换网关 URL/Token 后自动调用 `discoverAccounts()` 同步真实账号列表
- **web2.0 互联网用户只能看到第一个账号**: 无 Token 时无法访问 `/api/v1/accounts`，新增公开 `/api/accounts` Flask 兼容端点
- **web2.0 盈亏比例显示错误**: `fmtPercent` 多乘 100（小数→百分比转换），与 web1.0 对齐
- **web2.0 持仓价格精度**: 统一 2 位小数（原 3 位），与 A 股报价精度一致
- **launcher 0.0.0.0 不能作客户端目标**: 健康检查、菜单 UI 打开统一改用 `127.0.0.1`

### Docs
- 新增「Web 前端（web1.0 / web2.0）」章节：双模式架构、网关能力边界、连接设置、启动菜单、Vercel 远程部署 — 见文档站
- `web-api.md` 标注哪些端点在 xtquant_manager 网关模式下可用
- `CLAUDE.md` 同步 Web 双模式架构说明（commit 7035354d）

## [3.0.0] - 2026-05-24

### Added
- **XtQuantManager 动态止盈止损**: 网关模式下独立运行的止盈止损后台监控 (`xtquant_manager/stop_profit.py`)
  - 直接复用 `position_manager.py` 中已验证的止损/首次止盈/动态止盈算法
  - 信号去重（60s 窗口）+ 自动下单（实盘 xttrader 接口）
  - API 端点：`/api/v1/stop-profit/status`、`/config`、`/toggle`
- **web2.0 Vue3 前端**: 全新的持仓管理 Web 界面 (`web2.0/`)
  - Vue3 + Vite + TypeScript + Tailwind CSS + Pinia 状态管理
  - PWA 支持 (vite-plugin-pwa)，可安装到桌面离线使用
  - 双后端兼容：Flask (web1.0 API) + xtquant_manager (v1 API)
  - 多账户切换、连接设置面板、SSE 实时推送 + 智能轮询
  - 止盈止损开关（与 web1.0 `firstProfitSellEnabled` 对齐）
  - Vercel 一键部署支持 (见 `web2.0/VERCEL_DEPLOY.md`)
- **miniqmt.bat 新增 XtQuantManager 菜单**: [d] 启动 [e] 停止 [f] 状态 [g] UI [h] 重启 [i] 日志
- 统一文档体系：MkDocs + mkdocstrings（docstring 自动抽取）+ include-markdown（CHANGELOG 引用）+ 本地热重载 `start_docs.bat`
- 文档构建依赖独立到 `utils/requirements-docs.txt`，不污染运行环境
- GitHub Actions 部署工作流加 `if: false` 守门，未来开启只需删除一行

### Changed
- `docs/site/` 作为唯一 markdown 源，根目录 `CHANGELOG.md` 作为变更日志唯一真源
- web2.0 配置百分比字段统一精度到 2 位小数，金额字段整数显示
- 界面全面视觉升级：渐变背景、毛玻璃顶栏、分层阴影卡片、动画模态框、盈亏色条

### Security
- **隐私安全加固**: `Methods.py` 硬编码 Pushplus Token 改为 `PUSHPLUS_TOKEN` 环境变量
- `web2.0/src/api/accounts.ts` 默认账户去真实 ID，改为空占位符
- `.gitignore` 新增 `web2.0/dist/` 和 `web2.0/node_modules/`
- 文档示例中的真实账号 ID 替换为 `55009640` 等虚构 ID

---

## [2.0.0-Beta] - 2026-03-28

### Added
- 完整回归测试框架：23 组 × 67 模块 × 1170 个测试用例，全部通过（100%）
- 网格交易全区间覆盖测试（114 个用例，A–K 11 个套件）
- XtQuantManager HTTP 网关：多账号注册 + 健康检查 + Fail-Safe 重连
- 非 XtQuantManager 场景的 QMT 重连机制（事件 / 循环 / 主动探测三条路径）
- 盘前 9:25 自动重新初始化 xtquant 接口

### Fixed
- baostock 登录无超时保护导致监控线程阻塞约 168 秒
- 止盈触发标志写入后 positions_cache 未失效导致 10 秒窗口内重复信号
- `qmt_connected` 初始化后永不更新（永久假健康）
- `easy_qmt_trader` 缺少 `reconnect_xttrader()` 方法
- 线程监控未注册 `heartbeat_check`，无法感知 API 断连

### Changed
- 线程注册统一使用 `lambda` 获取最新对象引用，避免重启后引用失效

---

## [1.0.0] - 2026-02-03

### Added
- 首个稳定版本
- 双层存储架构（内存数据库 + SQLite 持久化）
- 信号检测与执行分离设计
- 动态止盈止损策略（最高浮盈 5%/10%/15%/20%/30% 五档）
- 网格交易完整实现
- Web 前端实时监控界面（Flask + SSE）
- 多线程协同 + 线程自愈机制
- 模拟交易模式（无需 QMT 即可验证策略）
- 回归测试框架基础设施

[Unreleased]: https://github.com/weihong-su/miniQMT/compare/v2027.1...HEAD
[2027.1]: https://github.com/weihong-su/miniQMT/compare/v3.9.9...v2027.1
[3.9.9]: https://github.com/weihong-su/miniQMT/compare/v3.9.8...v3.9.9
[3.9.8]: https://github.com/weihong-su/miniQMT/compare/v3.9.7...v3.9.8
[3.9.7]: https://github.com/weihong-su/miniQMT/compare/v3.9.6...v3.9.7
[3.9.6]: https://github.com/weihong-su/miniQMT/compare/v3.9.5...v3.9.6
[3.9.5]: https://github.com/weihong-su/miniQMT/compare/v3.9.4...v3.9.5
[3.9.4]: https://github.com/weihong-su/miniQMT/compare/v3.9.3...v3.9.4
[3.9.3]: https://github.com/weihong-su/miniQMT/compare/v3.9.2...v3.9.3
[3.9.2]: https://github.com/weihong-su/miniQMT/compare/v3.9.1...v3.9.2
[3.9.1]: https://github.com/weihong-su/miniQMT/compare/v3.9.0...v3.9.1
[3.9.0]: https://github.com/weihong-su/miniQMT/compare/v3.8.9...v3.9.0
[3.8.9]: https://github.com/weihong-su/miniQMT/compare/v3.8.8...v3.8.9
[3.8.8]: https://github.com/weihong-su/miniQMT/compare/v3.8.7...v3.8.8
[3.8.7]: https://github.com/weihong-su/miniQMT/compare/v3.8.6...v3.8.7
[3.8.6]: https://github.com/weihong-su/miniQMT/compare/v3.8.5...v3.8.6
[3.8.5]: https://github.com/weihong-su/miniQMT/compare/v3.8.4...v3.8.5
[3.8.4]: https://github.com/weihong-su/miniQMT/compare/v3.8.2...v3.8.4
[3.8.2]: https://github.com/weihong-su/miniQMT/compare/v3.8.1...v3.8.2
[3.8.1]: https://github.com/weihong-su/miniQMT/compare/v3.8.0...v3.8.1
[3.8.0]: https://github.com/weihong-su/miniQMT/compare/v3.7.0...v3.8.0
[3.7.0]: https://github.com/weihong-su/miniQMT/compare/v3.6.0...v3.7.0
[3.6.0]: https://github.com/weihong-su/miniQMT/compare/v3.5.0...v3.6.0
[3.5.0]: https://github.com/weihong-su/miniQMT/compare/v3.4.0...v3.5.0
[3.4.0]: https://github.com/weihong-su/miniQMT/compare/v3.3.0...v3.4.0
[3.3.0]: https://github.com/weihong-su/miniQMT/compare/v3.2.0...v3.3.0
[3.2.0]: https://github.com/weihong-su/miniQMT/compare/v3.1.0...v3.2.0
[3.1.0]: https://github.com/weihong-su/miniQMT/compare/v3.0.0...v3.1.0
[3.0.0]: https://github.com/weihong-su/miniQMT/compare/V2.0.0-Beta...v3.0.0
[2.0.0-Beta]: https://github.com/weihong-su/miniQMT/compare/V1.0.0...V2.0.0-Beta
[1.0.0]: https://github.com/weihong-su/miniQMT/releases/tag/V1.0.0
