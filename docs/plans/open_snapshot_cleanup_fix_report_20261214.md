**测试隔离问题诊断、修复及完整集成回归报告（2026-12-14）**

结论：问题已修正，最终完整集成回归 **100% 通过**。本轮实际执行原回归器的全部 **40 个组（含 fast）**、**199 次模块执行、4,603 次用例执行**；通过 4,603，失败、错误、跳过及模块加载失败均为 0。去重覆盖为 **138 个模块、3,038 个用例 ID**。

原有 3,036 个用例 ID 全部保留，新增两项跨线程隔离回归。没有删测试、跳过分组、忽略清理错误或以单模块通过代替完整通过。100% 指最终完整一轮的用例通过率，不是源代码行覆盖率。

**一、根因及复现**

开盘质量夹具原来修改共享 config.DB_PATH，将整个进程的默认路径切到自己的 open_test.db，并临时改变共享交易模式。在完整同进程回归中，前面测试创建的后台任务仍可能运行，因而能够观察到这个私有路径；清理目录时外部线程的 SQLite 调用尚未结束，Windows 拒绝删除文件。

夹具还通过 patch(premarket_sync.time.sleep) 和 patch(qmt_ipc_data.time.time) 替换共享 time 模块。其他线程的普通休眠也被送入测试的虚拟休眠函数，该函数会查询私有数据库并调用临时 IPC 文件发布回调，造成额外的跨线程占用和清理后回调。

原完整日志有直接佐证：定时同步线程打印“定时同步循环出错”，引用 open_quality_vzi2iua4/ipc/OPEN_QUALITY_TEST/status/account.json。该路径属于过期报价用例；文件发布是该用例的虚拟休眠回调，说明定时同步线程进入了别的用例的回调。错误阶段是资源使用与清理重叠，不能靠隐藏删除异常解决。

新增的 [跨线程隔离测试](../../test/test_open_snapshot_isolation.py)在修复前稳定得到 **2 项失败**：

- 外部线程通过共享配置打开并持有私有 SQLite 文件，真实复现 WinError 32 / WinError 267。
- 外部线程的 sleep 进入虚拟时钟，出现非所属线程的推进记录。

这些测试在修复后均通过，并已登记到完整回归。原有开盘质量 34 项的业务断言及清理检查保持有效。

**二、具体修复**

| 文件 | 变更 |
| --- | --- |
| [test_open_snapshot_quality.py](../../test/test_open_snapshot_quality.py) | 为被测模块提供独立配置副本，不向共享配置发布临时 DB_PATH；默认数据库连接与账号仅按所属线程定向 |
| 同上 | sleep、time.time、datetime.now 的虚拟行为仅用于所属线程，其他线程调用原始实现 |
| 同上 | 临时 IPC 构造使用实例 ipc_root 参数，取消全局 QMT_IPC_ROOT 替换 |
| [test_open_snapshot_isolation.py](../../test/test_open_snapshot_isolation.py) | 新增两项隔离回归；外部线程存活时实际检查私有目录可以正常清理 |
| [integration_test_config.json](../../test/integration_test_config.json) | 新隔离模块加入 settlement_export，完整分组执行次数增加 2 |
| [test_launcher_deployment.py](../../test/test_launcher_deployment.py) | 用系统动态分配且持续持有的非监听端口替代固定 59999，保持原正反向断言 |

本轮未修改生产交易代码、资金/行情参数、真实数据库或运行服务，修复仍在工作区，未执行 Git 提交或推送。

**三、完整重跑中额外发现的端口前提问题**

清理修复后的第一轮完整重跑，交割单组 **314/314** 全部通过，原 6 项运行错误归零；但启动器旧测试 test_free_port_reports_not_in_use 仍假定固定端口 59999 必定空闲，探测为占用时断言失败。

该轮没有保留监听者身份，不能指定原占用进程。受控验证确认：给 59999 建立监听后，业务探测函数正确返回 True，旧“必定空闲”前提会失败；动态分配的非监听端点返回 False。

修复只改变测试取得端点的方式：绑定 127.0.0.1:0，持有到断言结束且不监听，避免固定端口碰撞和释放后重用竞争。业务端口探测函数没有修改，监听为真和关闭后为假的原检查也保留。

**四、各轮结果分别保留**

| 阶段 | 组数 | 用例执行 | 通过 | 失败 | 错误 | 跳过 | 结论 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| 原完整回归 | 40 | 4,601 | 4,595 | 0 | 6 | 0 | 未通过，临时库清理错误 |
| 修复清理后的完整重跑 | 40 | 4,603 | 4,602 | 1 | 0 | 0 | 原错误消除，暴露固定端口前提 |
| 修复端口后的最终完整重跑 | **40** | **4,603** | **4,603** | **0** | **0** | **0** | **100% 通过** |

另有针对性验证：隔离回归 2 项、开盘质量 34 项、启动器 71 项，共 **107 项全部通过**。专项和各轮重跑不累加到最终 4,603 次执行中；原失败报告也没有被覆盖。

**五、最终执行与完整分组结果**

基线提交：4a81eeb20df77ff203f8b509aafcf3f515647478，加本轮测试侧工作区修复。Python 为 Anaconda python39 / Python 3.9.23，测试默认模拟模式；源码复制到独立临时目录，真实账号、凭据、数据库和 .env 不复制，网络限制为回环地址。

最终执行命令：

`C:\Users\PC\Anaconda3\envs\python39\python.exe test/run_ipc_audit.py --grouped-regression --output logs/integration_regression_20261214_verified_full`

外层实际调用原回归器 `test/run_integration_regression_tests.py --all-with-fast --skip-env-prep`。skip-env-prep 作用于隔离副本，跳过不必要的生产库备份/恢复准备，不跳过组或测试。

- 外层开始：**2026-12-14 18:15:50+0800**。
- 原回归报告生成：**2026-12-14T18:31:48.106054**，北京时间。
- 整体耗时：**959.226 秒**；原回归器累计用例耗时 **943.013 秒**。
- 40/40 组执行，199/199 模块加载，运行器正常退出 0。
- 459 个 Python 文件与送测副本的 SHA-256 全部匹配。
- 配置组、模块列表、逐组 test_ids 与执行数、各级汇总计数全部核对一致。
- 原用例 ID 无缺失，仅新增隔离模块的两个 ID。完整分组模式的执行次数与去重数分别报告。

| 分组 | 模块执行 | 用例执行 | 通过 | 失败 / 错误 / 跳过 |
| --- | ---: | ---: | ---: | ---: |
| priority_optimization | 3 | 105 | 105 | 0 / 0 / 0 |
| autobuy | 10 | 291 | 291 | 0 / 0 / 0 |
| stop_profit | 9 | 103 | 103 | 0 / 0 / 0 |
| grid_signal | 4 | 34 | 34 | 0 / 0 / 0 |
| grid_session | 3 | 27 | 27 | 0 / 0 / 0 |
| grid_trade | 10 | 135 | 135 | 0 / 0 / 0 |
| grid_mece_regression | 1 | 19 | 19 | 0 / 0 / 0 |
| grid_exit | 6 | 56 | 56 | 0 / 0 / 0 |
| grid_validation | 3 | 38 | 38 | 0 / 0 / 0 |
| grid_comprehensive | 2 | 5 | 5 | 0 / 0 / 0 |
| grid_bugfix_c1 | 1 | 12 | 12 | 0 / 0 / 0 |
| grid_bug_regression | 1 | 12 | 12 | 0 / 0 / 0 |
| order_rejection | 3 | 49 | 49 | 0 / 0 / 0 |
| executor_cancel_order | 1 | 11 | 11 | 0 / 0 / 0 |
| grid_pause_after_full_exit | 1 | 11 | 11 | 0 / 0 / 0 |
| grid_qa_fixes | 1 | 21 | 21 | 0 / 0 / 0 |
| grid_max_investment_safety | 1 | 15 | 15 | 0 / 0 / 0 |
| core_metrics | 2 | 35 | 35 | 0 / 0 / 0 |
| trader_callback | 1 | 123 | 123 | 0 / 0 / 0 |
| web_api | 6 | 193 | 193 | 0 / 0 / 0 |
| system_integration | 11 | 149 | 149 | 0 / 0 / 0 |
| multi_account_isolation | 1 | 23 | 23 | 0 / 0 / 0 |
| launcher_deployment | 4 | 122 | 122 | 0 / 0 / 0 |
| db_thread_safety | 4 | 70 | 70 | 0 / 0 / 0 |
| dual_layer_storage | 2 | 31 | 31 | 0 / 0 / 0 |
| xtdata_data_source | 7 | 105 | 105 | 0 / 0 / 0 |
| indicator_calculator | 3 | 67 | 67 | 0 / 0 / 0 |
| grid_qa_gap_supplement | 1 | 30 | 30 | 0 / 0 / 0 |
| grid_full_range_coverage | 1 | 114 | 114 | 0 / 0 / 0 |
| grid_true_pnl | 1 | 20 | 20 | 0 / 0 / 0 |
| grid_simulation | 1 | 30 | 30 | 0 / 0 / 0 |
| xqm_ipc | 5 | 86 | 86 | 0 / 0 / 0 |
| qmt_ipc_fallback | 6 | 218 | 218 | 0 / 0 / 0 |
| qmt_rpc | 1 | 69 | 69 | 0 / 0 / 0 |
| simulation_trading_e2e | 4 | 65 | 65 | 0 / 0 / 0 |
| sellability | 5 | 174 | 174 | 0 / 0 / 0 |
| fast | 61 | 1590 | 1590 | 0 / 0 / 0 |
| positions_cache | 1 | 14 | 14 | 0 / 0 / 0 |
| p1_fixes | 1 | 17 | 17 | 0 / 0 / 0 |
| settlement_export | 10 | 314 | 314 | 0 / 0 / 0 |
| 合计 | **199** | **4,603** | **4,603** | **0 / 0 / 0** |

本结果包含全量同进程组合，已经覆盖上轮逐模块隔离验证未能暴露的串扰。它仍属于模拟与隔离环境的软件验收，不替代真实交易日运行验收。

**六、证据**

- [最终完整 Markdown](../../logs/integration_regression_20261214_verified_full/grouped_report.md)
- [最终完整 JSON，含所有用例 ID](../../logs/integration_regression_20261214_verified_full/grouped_report.json)
- [最终环境、退出状态及源码清单](../../logs/integration_regression_20261214_verified_full/summary.json)
- [组范围、原用例保留及源码一致性核验](../../logs/integration_regression_20261214_verified_full/verification.json)
- [受控复现：原夹具两项失败](../../logs/open_snapshot_cleanup_fix_20261214/reproduction/summary.json)
- [针对性验证：107 项通过](../../logs/open_snapshot_cleanup_fix_20261214/focused_verified/summary.json)
- [根因记录](../../logs/open_snapshot_cleanup_fix_20261214/root_cause.json)与[端口验证](../../logs/open_snapshot_cleanup_fix_20261214/port_collision_proof.json)
- [原完整回归失败报告](../../logs/integration_regression_20261214_full/grouped_report.json)
- [中间完整重跑的端口失败报告](../../logs/integration_regression_20261214_fixed_full/grouped_report.json)

工具调用简报：2026-12-14（北京时间），Desktop Commander 审阅源码和原始报告、精确修改测试及配置并生成报告；本地 Python 3.9 执行受控复现、专项与完整隔离回归。活动临时目录的进度通过本机只读命令检查，最终以保存的原始结果、退出码及源码指纹验收。未修改生产数据、重启实盘服务、发送真实委托或执行 Git 写操作。
