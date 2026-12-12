# 自动重挂两项 P0 修复验收报告

2026 年 12 月 12 日，在 `f896a3f6` 工作区完成验证。最终 40 个集成分组全部通过，含 `fast` 共执行 4,537 次。合并分组外专项后，3,134 个不同用例全部通过，失败、错误、跳过和模块加载失败均为 0。

## 修复范围

- **自动操作总开关**　普通卖出与网格买卖在重挂开始和提交前检查 `config.is_global_monitor_enabled()`。执行器根据 `signal_info['is_reorder']` 识别重挂，在买卖通道的每次提交尝试前复查。关闭总开关时仍处理旧单终态，并释放重挂占位。撤单确认和废单重试共用防护。
- **行情可交易性**　选价前检查 `_tradable` 和 `is_quote_tradable()`。明确为 `False` 或行情健康策略拒绝时终止重挂，原信号价格和盘口价格都不能绕过。网格同时识别外层及按证券代码嵌套的不可交易标记，复用本次取价结果。未带标记的旧行情继续由既有健康策略判断。
- **适用边界**　改动集中在 `position_manager.py`、`grid_trading_manager.py`、`trading_executor.py`。未修改手动下单规则、其他策略开关和健康评分阈值。总开关在提交前复核，已进入券商通道的请求仍需按原有回报和对账流程确认。测试使用隔离副本、虚拟账号和模拟交易环境，涉及实盘分支的场景使用模拟交易接口，未向真实券商下单。

## 测试驱动过程

| 阶段 | 结果 | 关键证据 |
|---|---:|---|
| 总开关修复前 | 3 项失败 | 总开关已关或取行情途中关停，模拟执行器仍收到卖出或买入请求 |
| 补充执行器验证，修复前 | 6 项失败 | 含前述 3 项、重挂标记传递检查和重试检查。模拟买入首次提交后关停，仍累计调用 3 次 |
| 总开关修复后 | 38/38 | 关停后停止重试，允许重挂时仍保留原有方向、价格、数量和跟踪断言 |
| 行情修复前 | 4 项失败 | 普通卖出、网格撤后买入、网格废单卖出均复现了拒绝行情仍进入执行器的问题 |
| 行情修复后 | 42/42 | 覆盖明确不可交易、健康策略拒绝、嵌套行情和正常重挂 |
| 异步网格生命周期专项 | 23/23 | 含提交前关闭总开关、清理在途占位、旧单终态落库、暂停和停止会话 |

首次完整回归共执行 4,536 次，13 次失败均来自 `TestGridDeferredReorder`。该测试类依赖允许自动重挂的环境，却沿用默认关闭的总开关。12 项未进入预期的异步步骤，1 项未等到预期的第二次提交。在该类显式开启总开关，保留原断言，并补充异步提交前关停用例。对比两轮源码快照，唯一变化是 `test/test_grid_order_lifecycle_and_ledger.py`。随后从头复跑全部分组和分组外专项。

## 最终回归

北京时间 22:09:20 启动，22:25:42 生成分组报告。运行器耗时约 983 秒。本轮新增 9 个不同用例，在完整分组中共执行 16 次。

| 统计口径 | 通过 / 总数 | 通过率 |
|---|---:|---:|
| 全部分组含 fast，197 次模块执行 | 4,537 / 4,537 | 100% |
| 集成用例按身份去重，136 个模块 | 2,984 / 2,984 | 100% |
| 分组外 7 个网关模块 | 140 / 140 | 100% |
| 分组外 Web 数据刷新 | 10 / 10 | 100% |
| 合并去重，144 个模块 | 3,134 / 3,134 | 100% |

逐组比对 `test/integration_test_config.json` 与报告，40 组模块清单全部一致。分组外 XML 共 150 个不同测试身份，与集成用例无交集。最终两套运行器的源码快照一致，本轮 3 个生产文件及 4 个测试文件的 SHA-256 与工作区一致。`git diff --check` 通过。

## 本地证据与复跑

证据根目录为 `docs/reports/reorder_guards_20261212/`。`global_red/`、`global_retry_red/`、`quote_red/` 保留修复前记录，`global_green/`、`quote_green/`、`deferred_green/` 保留专项结果。首轮完整结果在 `integration/`，最终验收以 `integration_final/grouped_report.json`、`integration_final/summary.json` 及 `extra_final/summary.json` 和相应 XML 为准。

```powershell
$env:ENABLE_SIMULATION_MODE = 'true'
$env:MINIQMT_DISABLE_DOTENV = '1'
.\.venv\Scripts\python.exe -B -X utf8 test\run_ipc_audit.py --grouped-regression --output docs\reports\reorder_guards_rerun\integration
.\.venv\Scripts\python.exe -B -X utf8 test\run_ipc_audit.py --modules test_xtquant_manager/test_manager_and_health test_xtquant_manager/test_phase1_foundation test_xtquant_manager/test_security test_xtquant_manager/test_server test_xtquant_manager/test_standalone test_xtquant_manager/test_standalone_config test_xtquant_manager/test_watchdog test_web_data_refresh --output docs\reports\reorder_guards_rerun\extra
```
