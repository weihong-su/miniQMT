# IPC 原生对账与联合扫描修复验收（2026-12-28）

最终完整集成回归通过：40 组、212 次模块执行、4881 次用例执行，成功率 100%；去重覆盖 150 个模块、3271 个用例，失败、错误、跳过和加载失败均为 0。

基线提交为 `c34356b26440a242d96a056729ebdf7e857014a0`。miniQMT 发布版本仍为 v2027.1 圣诞版；配套大 QMT 执行器为 `2026.12.28.1`。本次修复与验收不代表原机的未知委托已经撤单或成交。

## 修复内容与依据

原机提供的日志表明：生产端已提交买单，但 processing 长时间停留在 submitted，没有唯一柜台关联与 done 终态；账户和行情导出正常。旧分支在不能唯一匹配时静默跳过，因此不能凭心跳或账户刷新确认订单查询正常。

原机没有提供原始 ORDER 行，无法确定实际触发的是哪一种大小写或字段差异。以下兼容缺口已通过模拟柜台复现并修复：

- 原生 ORDER / DEAL 查询复用账户快照验证的大小写参数，空结果、None 或异常时尝试备用方式，仍限定在 QMT 主线程。
- 独立检查 m_strRemark 和 user_order_id；柜台编号在既有 m_strOrderSysID / order_sys_id 字段间执行空值回退。
- 未唯一关联时，按既有日志周期记录 native.match_diagnostic；producer.json.exports.orders 区分查询异常和查询完成但未匹配。
- 保留账号、证券、方向、数量及唯一柜台号校验；未知提交不重发，没有唯一关联不发柜台撤单，不生成虚假终态。
- 执行器保持纯 ASCII，避免大 QMT 编辑器编码损坏。

联合扫描首轮完整回归仍出现性能超时，随后进一步减少计算开销：

- 标准日线全部核验通过且无需修正时，内部只读分析复用输入；公开 clean_kline_df 默认仍返回独立副本，脏数据继续完整清洗。
- 只读价格数组减少复制，成交量投影保留独立数组；累加及前收盘数组使用独立缓冲，减少临时分配和 NumPy 调用分派。
- F6b 省去不参与买点和评分的布林带计算，其余指标、完整历史和昨日/今日独立快照保留。
- 原扫描规模、信号时效、提交预留、双路完整结果要求、超时阻断与未知委托防重均保留。

## 功能与数值回归

新增原生 IPC 模块 18 项，已加入 qmt_ipc_fallback，覆盖大小写回退、备用字段、双空/查询异常保持未知、主线程限制、关联歧义、节流诊断、查询健康、真实分笔及旧 processing 到网格 pending 释放的模拟完整链路。

新增计算回归 4 项：缠论 2 项、联合预算模块 2 项。32 组固定信号结果覆盖 65、80、309、800 根历史、不同随机种子和成交量投影开关；逐字段核对数值、买点与返回结果。另有 10 组缠论结果对照，以及输出元数据、数组所有权和输入不被修改检查。

原预算模块的工作量、100 秒断言和超时阻断未放宽。性能对照函数仅兼容内部只读参数，仍执行原版复制和清洗。最终相关专项共 4 模块、88 项通过；此前 IPC 相关与兼容专项 13 模块、387 次通过，与完整回归有重叠，不相加。

## 联合性能基准

固定输入为 594 个板块、3507 只回踩股票和真实缠论引擎的 142 只股票；缠论每份 309 根 K 线。虚拟时钟计入 80 秒前置采集，实际公式与引擎计算完整执行；总预算 100 秒，测量子进程无覆盖率跟踪。

| 最终轮次 | 实际计算墙钟 | 含模拟采集耗时 | 扫描 / 最终候选 | 缠论计算错误 |
| --- | ---: | ---: | ---: | ---: |
| 1 | 13.21 秒 | 93.20 秒 | 3649 / 3649 | 0 |
| 2 | 13.79 秒 | 93.78 秒 | 3649 / 3649 | 0 |
| 3 | 11.82 秒 | 91.81 秒 | 3649 / 3649 | 0 |

候选数来自合成样本，不是当天市场选股结果。该记录不代表未来网络时延、任意历史规模或实盘收益上限。

## 完整回归与失败记录

首轮完整回归为 4879 次，4878 通过、1 失败；唯一失败是实际联合计算达到 20.59 秒，回踩分析超过剩余预算。省去缠论未使用指标的初版专项曾通过，但不足以作为整轮验收。保留该失败记录，进一步修复后新增 2 项数值与所有权回归，再重新执行所有分组。

最终隔离入口于 2026-12-28 14:31:15 +0800 启动，总耗时 1201.636 秒；原框架记录的用例累计耗时为 1181.684 秒。

| 指标 | 最终结果 |
| --- | ---: |
| 测试组 | 40 / 40 |
| 模块执行次数 / 唯一模块 | 212 / 150 |
| 用例执行次数 / 唯一用例 | 4881 / 3271 |
| 通过 | 4881 |
| 失败 / 错误 / 跳过 / 加载失败 | 0 / 0 / 0 / 0 |
| 成功率 | 100% |

执行次数包含跨组与 fast 重复，不与去重数相加；100% 表示本轮用例通过率，不是源码覆盖率。逐一核对了配置分组顺序、模块清单、各组非零用例和全部通过状态，18 项新增 IPC 用例均在完整报告中。

| 测试组 | 模块执行 | 用例执行 | 通过 |
| --- | ---: | ---: | ---: |
| priority_optimization | 4 | 134 | 134 |
| autobuy | 19 | 463 | 463 |
| stop_profit | 9 | 112 | 112 |
| grid_signal | 4 | 34 | 34 |
| grid_session | 3 | 27 | 27 |
| grid_trade | 12 | 174 | 174 |
| grid_mece_regression | 1 | 19 | 19 |
| grid_exit | 6 | 56 | 56 |
| grid_validation | 3 | 38 | 38 |
| grid_comprehensive | 2 | 5 | 5 |
| grid_bugfix_c1 | 1 | 12 | 12 |
| grid_bug_regression | 1 | 12 | 12 |
| order_rejection | 3 | 49 | 49 |
| executor_cancel_order | 1 | 11 | 11 |
| grid_pause_after_full_exit | 1 | 11 | 11 |
| grid_qa_fixes | 1 | 21 | 21 |
| grid_max_investment_safety | 1 | 15 | 15 |
| core_metrics | 2 | 35 | 35 |
| trader_callback | 1 | 123 | 123 |
| web_api | 6 | 193 | 193 |
| system_integration | 11 | 149 | 149 |
| multi_account_isolation | 1 | 23 | 23 |
| launcher_deployment | 4 | 122 | 122 |
| db_thread_safety | 4 | 70 | 70 |
| dual_layer_storage | 2 | 31 | 31 |
| xtdata_data_source | 7 | 108 | 108 |
| indicator_calculator | 3 | 67 | 67 |
| grid_qa_gap_supplement | 1 | 30 | 30 |
| grid_full_range_coverage | 1 | 114 | 114 |
| grid_true_pnl | 1 | 20 | 20 |
| grid_simulation | 1 | 30 | 30 |
| xqm_ipc | 5 | 86 | 86 |
| qmt_ipc_fallback | 7 | 236 | 236 |
| qmt_rpc | 1 | 69 | 69 |
| simulation_trading_e2e | 4 | 67 | 67 |
| sellability | 5 | 174 | 174 |
| fast | 61 | 1596 | 1596 |
| positions_cache | 1 | 14 | 14 |
| p1_fixes | 1 | 17 | 17 |
| settlement_export | 10 | 314 | 314 |

## 证据与复现

最终报告位于 `logs/regression_acceptance_20261228/full_regression_v2/`，含 grouped_report.json、grouped_report.md、summary.json 和原始运行输出。首轮失败保留在 full_regression；专项及连续基准另存 targeted_v4、benchmark_v4。日志目录按仓库规则不提交。

```powershell
python test/run_ipc_audit.py --modules test_autobuy_scan_budget_20261221 test_sector_formula_samples test_sector_autobuy test_chan_autobuy --output logs/targeted_verify
python test/run_ipc_audit.py --grouped-regression --output logs/full_verify
```

隔离入口复制源码、使用虚拟账号、临时数据库及 IPC 目录，禁止外部网络连接；模拟柜台覆盖交易路径。生产账号数据和在途委托未因本次测试改写，也未重启生产交易服务。

工作区 472 个 Python 文件的字节 SHA-256 与受测副本全部一致；6 个修改后的 Python 文件编译通过，执行器 ASCII 校验通过。以下为实际受测字节摘要：

| 文件 | SHA-256 |
| --- | --- |
| qmt-trader/QMT_trade_executor.py | `84d125068aa8ac903992a7fea540e27a1c6e796498db62e4e2345eef8939ce23` |
| autobuy/sector/chan.py | `dc0f793c069d4e942211ba76521a587072ab24dab4fa8c7ccb96c73103007bbc` |
| autobuy/sector/indicators.py | `7fb29827d8a8564b21326e3628c57b27ee7ac7beda164e8b1aa30355ce137e95` |
| test/test_autobuy_scan_budget_20261221.py | `61209a816c75e1a5355e5946fe64e736fb99a27f0ec3190a404c5452926a3621` |
| test/test_chan_autobuy.py | `3d2f3a373e19f1a159f6225c534ef5a973daa7e1ffa9410c9e3907368b3551ea` |
| test/test_ipc_native_query_20261228.py | `bbb37b2c4faa61dac2148496f6bf98fe29eefb4393821f38df0f8f66efc89058` |

运行期间另核对了分组配置与固定样本的隔离副本。统一 LF 末尾换行后的文本 SHA-256：

- 分组配置：`4118bb4cd7c536f910c9bb7d2079856f1f0356bc02994981e476f4f252a9e5c6`。
- 32 组固定样本：`c470c0737420d6eb3202bc27f076a2727739bc26ab75bc4b51c9f97d40545af6`。

## 部署与原机验收

1. 拉取本次代码；在大 QMT 模型编辑器替换、保存编译并重启 QMT_trade_executor.py。
2. 以 producer.json.version=2026.12.28.1 及新的 started_at 确认加载，核对 exports.orders、native.match_diagnostic 和 native match pending 日志。
3. 保留原机当前数据库、processing、claims、撤单文件和终态回执；不要重新覆盖旧账号快照或手改订单状态。
4. 只有可信柜台终态及真实分笔回执才能释放或入账；若仍无法关联，提供新版诊断及原始柜台 ORDER 行继续核对，不重发未知委托。
5. 本次扫描计算代码由后续新建行情子进程加载；父进程调度、预算或筛选配置改变仍须按原账号和模式正常重启。不要重放已结束的买入时点。

项目与 Web 文档同步说明了上述边界；12 月 25 日正式发布的 4836 次历史统计保持原样。

## 文档验证

完整回归通过后更新项目和 Web 文档，执行 `mkdocs build --strict` 成功，构建耗时 13.75 秒。回读生成的测试、Web、自动买入、IPC 和变更日志五个页面，核对 4881 / 3271 统计、联合基准和执行器版本均已写入；最终 `git diff --check` 通过后提交。
