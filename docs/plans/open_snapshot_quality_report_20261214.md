**开盘差额修复落地与功能验证报告（2026-12-14）**

代码已落入工作区，最终隔离回归覆盖 **14 个模块、385 次用例执行、385 个唯一 JUnit 用例 ID，全部通过**，失败、错误、跳过均为 0。其中新增开盘质量专项 **34 项**已包含在 385 中，不重复相加。另完成六组历史金额回放及真实历史记录只读比对。

当前实盘进程仍为 PID 28608，出生时间 2026-12-13 12:25:13；本轮没有重启服务，不能将磁盘更新视为运行进程已经加载。下次启动预期根目录源码指纹为 **53daae3f8c59**，发布版本仍为 v3.9.9。大 QMT 生产端本轮无需更新。

**修复的具体行为**

原逻辑只等待账户文件时间戳超过 09:25，随后把“持仓/净值写入成功”当作开盘完成。QMT 总资产和持仓市值更新存在先后，导致六个交易日都提前保存了待复核读数。

新文件 IPC 实盘路径在原 09:25—09:30 窗口内执行以下流程：

1. 保留初步等待新账户源时间的步骤，默认上限 35 秒；这一步不代表财务已通过。
2. 固定一次账户文件读取，直接只读 IPC 报价文件取得当日定盘参考行情，不依赖后台缓存刷新顺序。报价文件仍须满足账号、格式和导出时效校验。
3. 同时核对“总资产 = 可用 + 冻结 + 持仓市值”及定盘行情估值，均使用现有 1 元容差。默认要求 PREMARKET_OPEN_STABLE_SAMPLES=2 份不同源时间的连续合格观测。
4. 相同来源时间的重复读取不累计确认；现金、冻结资金、持仓数量或当日成交流水变化时，不接受后续状态作为开盘基准。成交水位在等待首份有效账户前建立，并在最终事务内再次核对。
5. 原始账户快照、原始分股市值、采用的行情与派生估值分别写入 open_snapshot_observation 事件；最终以首份合格观测作为基准，保留真实观察和源时间。
6. 持仓、净值和最终财务审计一次事务提交；任一写入或最终审计失败全部回滚。等待阶段不持有数据库写事务或持仓锁。
7. 到窗口结束仍未确认稳定时，首份有效原始账户观测保留为 pending_review；没有可靠原始观测则不生成伪开盘快照。已有开盘基准直接沿用，不因重启或手动同步覆盖。

定盘参考价允许在该盘前窗口内复用，解决“财务字段收敛时，09:25 报价已超过 60 秒”的冲突。连续交易的 15 秒行情门槛、未来时钟容差和健康门槛没有修改。通用净值有限复查也已与 ENABLE_ASSET_IDENTITY_ALERT 解耦；该开关仍保持 False，仅控制差额告警。

新稳定性门控针对当前使用的实盘文件 IPC 通道；其他交易通道保留原采集接口。盘前汇总新增明确的财务状态，已写入与财务通过可分别辨认。本轮没有变更收益计算公式或追改历史收益。

**变更文件**

| 文件 | 作用 |
| --- | --- |
| [asset_valuation.py](../../asset_valuation.py) | 新增开盘定盘参考价与双路财务校验，保持原盘中估值规则 |
| [premarket_sync.py](../../premarket_sync.py) | 新源快照稳定性确认、窗口截止、状态变动保护和质量日志 |
| [settlement_db.py](../../settlement_db.py) | 固定候选采集、原始观测、流水水位及成对事务写入 |
| [config.py](../../config.py) | 新增连续合格份数配置，说明告警与复查的独立关系 |
| [test_open_snapshot_quality.py](../../test/test_open_snapshot_quality.py) | 34 项专项、虚拟时钟、临时 SQLite 和实际 IPC 文件读取 |
| test_settlement_db.py / test_runtime_ops_20261202.py | 同步复查语义和旧来源时间等待测试；旧等待本身不再代表财务通过 |
| test/integration_test_config.json | 专项加入 settlement_export 回归组 |
| docs/site/miniqmt/unattended.md / qmt-ipc-fallback.md | 同步新门控和配置说明 |

没有新增生产数据库表、修改真实账号配置、切换策略开关、提交 Git 或发布新版本。

**复现与最终验证**

基线复现使用旧业务源码和最初 23 项场景，结果 **21 失败、2 通过、0 错误、0 跳过**，确认旧逻辑会过早完成、重复覆盖以及未保证成对写入。开发中的中间失败已处理，不拿它们或之前的通过轮次代替最终结果。

最终命令：

`C:\Users\PC\Anaconda3\envs\python39\python.exe test/run_ipc_audit.py --output logs/open_snapshot_quality_20261214/final_acceptance --modules test_open_snapshot_quality test_settlement_db test_snapshot_freshness test_runtime_ops_20261126 test_runtime_ops_20261202 test_priority_optimization test_premarket_xttrader_reinit test_asset_consistency_monitor test_export_settlement test_data_pipeline_e2e test_trade_time_windows test_runtime_logging test_ipc_startup_race test_qmt_ipc_position_manager_integration`

运行器复制源码到独立临时目录，不复制真实账号、凭据、数据库、.env 和运行日志；默认模拟模式，禁用真实交易后端，逐模块子进程运行。需要验证实盘分支的测试仅对虚拟账号、Mock 和临时 IPC 切换局部配置。非回环网络由运行器阻断。

| 最终模块 | 用例执行 | 失败 / 错误 / 跳过 |
| --- | ---: | --- |
| test_open_snapshot_quality | 34 | 0 / 0 / 0 |
| test_settlement_db | 100 | 0 / 0 / 0 |
| test_snapshot_freshness | 23 | 0 / 0 / 0 |
| test_runtime_ops_20261126 | 40 | 0 / 0 / 0 |
| test_runtime_ops_20261202 | 19 | 0 / 0 / 0 |
| test_priority_optimization | 33 | 0 / 0 / 0 |
| test_premarket_xttrader_reinit | 10 | 0 / 0 / 0 |
| test_asset_consistency_monitor | 22 | 0 / 0 / 0 |
| test_export_settlement | 40 | 0 / 0 / 0 |
| test_data_pipeline_e2e | 15 | 0 / 0 / 0 |
| test_trade_time_windows | 7 | 0 / 0 / 0 |
| test_runtime_logging | 20 | 0 / 0 / 0 |
| test_ipc_startup_race | 15 | 0 / 0 / 0 |
| test_qmt_ipc_position_manager_integration | 7 | 0 / 0 / 0 |
| 合计 | **385** | **0 / 0 / 0** |

本轮最终模块各运行一次，没有 fast 分组重复累计；7 个改动的 Python 文件与最终测试副本 SHA-256 核对一致。开发中的重跑不计入上述 385。该结果属于相关功能回归，未执行全部 40 个分组，也不等同于源代码行覆盖率或真实盘前验收。

34 项专项覆盖：原始 -730/-1110 差额、新鲜时间但旧估值、两份新源确认、同快照重复读取、定盘价跨 60 秒、报价缺失/过期/未来时间、非有限金额、空仓现金账户、资金/数量/成交变动、首份有效快照前的成交、最终提交前的成交、账号隔离、既有基准保护、成对回滚、审计失败、完整原始观测留存、告警静音下仍复核，以及后台缓存为空时的实际账户/报价 JSON 文件读取。

**历史金额回放与真实数据保护**

| 日期 | 原落库账户差额（元） | 生产日志对应的收敛时刻 | 构造收敛候选的判定 |
| --- | ---: | --- | --- |
| 2026-12-07 | 913 | 09:25:34.134 | consistent |
| 2026-12-08 | -1,831 | 09:26:05.203 | consistent |
| 2026-12-09 | 509 | 09:25:41.972 | consistent |
| 2026-12-10 | -364 | 09:26:05.790 | consistent |
| 2026-12-11 | 1,890 | 09:25:57.947 | consistent |
| 2026-12-14 | -730 | 09:26:02.690 | consistent |

六组回放使用真实原始资产、现金、市值及当时行情估值；收敛候选按已确认的定盘组件构造，用生产日志对照时刻。生产日志总资产只有元精度，回放不冒充六份完整原生历史快照。该六组属于独立金额诊断验证，不额外加入 385 项单元测试统计。

今日案例在测试中先拒绝 511,103.68 元的早期读数，随后待 09:26:02、09:26:33 两份合格源观测确认，保存首份合格基准 512,213.68 元，并保留早期异常事件。这里是受控回放结果，未写入真实账户。

真实数据库使用 mode=ro / query_only 只读比对：12-07、08、09、10、11、14 的六条历史开盘记录逐字段保持一致，今日 -730 元仍是原始 pending_review，没有被测试或修复程序改成 0。

**运行生效与下一次验收**

本轮只完成代码、隔离功能测试和相关回归，当前 PID 未被重启。下次重启后确认 code_id=53daae3f8c59，并复核用户原有自动操作设置。

在下一个交易日 2026-12-15 的盘前窗口，预期可见“开始开盘财务复核，需要 2 份不同源时间快照”、原始观测事件及最终财务状态。只有质量确实通过才保存 valid；来源长期不一致、缺行情或等待期间发生交易时，继续如实保留待复核或不可用。历史样本通常约一分钟后收敛，但不承诺固定时刻必定通过。

**交付证据**

- [最终 14 模块结果及隔离源码清单](../../logs/open_snapshot_quality_20261214/final_acceptance/summary.json)
- [最终专项原始日志](../../logs/open_snapshot_quality_20261214/final_acceptance/test_open_snapshot_quality.log)
- [基线复现结果](../../logs/open_snapshot_quality_20261214/baseline_verified/summary.json)
- [源码一致性、六组回放及历史原值保护](../../logs/open_snapshot_quality_20261214/verification.json)

工具调用简报：2026-12-14（北京时间），Desktop Commander 检索、读取和精确编辑代码/测试/文档并生成报告；本地 Anaconda Python 3.9 执行隔离模拟回归。真实账户库仅经只读连接核对历史记录，生产端日志仅用于只读对照；未启动真实委托、撤单、生产服务重启或 Git 写操作。
