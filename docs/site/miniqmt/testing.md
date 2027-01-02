# 测试框架

## 概述

项目测试代码位于 [test/](https://github.com/weihong-su/miniQMT/tree/main/test) 目录，使用标准 `unittest`。当前回归配置见 `test/integration_test_config.json`，包含 40 个测试组（含 `fast` 快速子集）。

2026-12-12 v3.9.9 正式发布前，在隔离源码副本实际执行原回归器 `--all-with-fast`：**40 个分组、197 次模块执行、4513 次用例执行全部通过**，失败/错误/跳过/加载失败均为 0，成功率 100%。与 v3.9.8 的 4188 次是相同口径，增加 325 次。
本次另外报告 136 个唯一配置模块、2971 个唯一配置用例；额外网关基础专项 7 模块 140 项通过，合并后全部唯一覆盖为 143 模块、3111 用例。执行次数与唯一数量分开，不混用。

v2027.1 圣诞版发布验收（2026-12-25）：**40组、210次模块执行、4836次用例执行全部通过**，唯一覆盖**148个模块、3226个用例**；失败、错误、跳过和加载失败均为0。本次在隔离模拟环境重新执行完整分组回归，控制台版本、Web标题、文档严格构建及旧缓存升级单独验收。详见[发布报告](https://github.com/weihong-su/miniQMT/blob/v2027.1/docs/plans/release_v2027.1_report_20261225.md)。

2026-12-28 主分支补丁最终验收：**40 组、212 次模块执行、4881 次用例执行全部通过；去重覆盖 150 个模块、3271 个用例，失败、错误、跳过和加载失败均为 0，成功率 100%**。首轮完整回归曾有 1 项联合扫描超时，修复计算开销后重新执行全部分组；专项和历史失败不与最终执行次数相加。见[本轮验收报告](https://github.com/weihong-su/miniQMT/blob/main/docs/plans/ipc_joint_regression_report_20261228.md)。

自动选股行情容错与控制台同步最终验收：**40 组、218 次模块执行、5039 次用例执行全部通过；唯一覆盖 153 模块、3354 个测试 ID，失败、错误、跳过和加载失败均为 0**。行情恢复 34 项和控制台 8 项按 TDD 开发，专项不与完整回归相加；482 个 Python 文件与最终受测副本一致，实际 bat 的鉴权与两路只读取数、文档严格构建另行通过。详见[同步验收](https://github.com/weihong-su/miniQMT/blob/main/docs/plans/autobuy_market_console_publish_report_20270101.md)。

Mootdx 0.11.7 本地复权兼容补丁（2027-01-02）：完整隔离回归 **40 组、218 次模块执行、5053 次用例执行全部通过；去重 153 模块、3361 个测试 ID**，失败、错误、跳过及加载失败均为 0；482 个 Python 源码指纹一致。完整回归使用生产依赖 0.10.0；0.11.7 日志所列组合的专项及真实读取另行验证通过。见[修复验收](https://github.com/weihong-su/miniQMT/blob/main/docs/plans/autobuy_mootdx_compat_report_20270102.md)。

## 测试统计速查

| 版本 | 日期 | 回归规模（含 fast） | 通过用例 | 通过率 |
|------|------|----------|--------|--------|
| 主分支 Mootdx 0.11.7 复权兼容 | 2027-01-02 | 40组, 218次模块执行, 5053次用例执行；唯一153模块、3361测试ID | 5053 | 100% |
| 主分支自动选股行情容错及控制台同步 | 任务日期 2027-01-01 | 40组, 218次模块执行, 5039次用例执行；唯一153模块、3354测试ID | 5039 | 100% |
| 主分支 IPC 与联合扫描补丁 | 2026-12-28 | 40组, 212次模块执行, 4881次用例执行；唯一150模块、3271用例 | 4881 | 100% |
| v2027.1 圣诞版 | 2026-12-25 | 40组, 210次模块执行, 4836次用例执行；唯一148模块、3226用例 | 4836 | 100% |
| 联合扫描清洗阶段验收（已纳入v2027.1） | 2026-12-21 | 40 组, 209 次模块执行, 4822 次用例执行；去重 147 模块、3213 用例 | 4822 | 100% |
| 主分支自动买入独立额度（已纳入v2027.1） | 2026-12-21 | 40 组, 208 次模块执行, 4809 次用例执行；去重 146 模块、3200 用例 | 4809 | 100% |
| 主分支缠论门禁约束（已纳入v2027.1） | 2026-12-21 | 40 组, 208 次模块执行, 4797 次用例执行；去重 146 模块、3190 用例 | 4797 | 100% |
| 主分支自动买入与尾盘优化（已纳入v2027.1） | 2026-12-20 | 40 组, 208 次模块执行, 4794 次用例执行；去重 146 模块、3187 用例 | 4794 | 100% |
| 主分支尾盘预热与重试修正（已纳入v2027.1） | 2026-12-17 | 40 组, 204 次模块执行, 4695 次用例执行；去重 143 模块、3130 用例 | 4695 | 100% |
| v3.9.9 正式发布 | 2026-12-12 | 40 组, 197 次模块执行, 4513 次用例执行 | 4513 | 100% |
| 主分支自动买入优化 | 2026-12-10 | 39 组, 185 次模块执行, 4310 次用例执行 | 4310 | 100% |
| v3.9.8 | 2026-12-03 | 39 组, 180 次模块执行, 4188 次用例执行 | 4188 | 100% |
| v3.9.7 | 2026-11-27 | 39 组, 178 次模块执行, 4121 次用例执行 | 4121 | 100% |
| v3.9.6 | 2026-10-31 | 38 组, 172 次模块执行, 3867 次用例执行 | 3867 | 100% |
| v3.9.5 | 2026-10-15 | 37 组, 160 模块, 3496 用例 | 3496 | 100% |
| v3.9.4 | 2026-09-30 | 37 组, 159 模块, 3450 用例 | 3450 | 100% |
| v3.9.3 | 2026-09-19 | 37 组, 154 模块, 3248 用例 | 3248 | 100% |
| v3.9.2 | 2026-09-14 | 36 组, 148 模块, 3166 用例 | 3166 | 100% |
| v3.9.1 | 2026-09-12 | 36 组, 146 模块, 3126 用例 | 3126 | 100% |
| v3.9.0 | 2026-08-29 | 35 组, 130 模块, 2622 用例 | 2622 | 100% |
| v3.8.9 | 2026-08-19 | 33 组, 123 模块, 2548 用例 | 2548 | 100% |
| v3.8.8 | 2026-08-13 | 33 组, 123 模块, 2479 用例 | 2479 | 100% |
| v3.8.7 | 2026-08-10 | 33 组, 123 模块, 2453 用例 | 2453 | 100% |
| v3.8.6 | 2026-08-07 | 33 组, 123 模块, 2361 用例 | 2361 | 100% |
| v3.8.5 | 2026-08-01 | 31 组, 108 模块, 2014 用例 | 2014 | 100% |
| v3.8.4 | 2026-07-28 | 31 组, 108 模块, 2004 用例 | 2004 | 100% |
| v3.8.1 | 2026-07-17 | 31 组, 107 模块, 1933 用例 | 1933 | 100% |
| v3.8.0 | 2026-07-13 | 31 组, 1912 用例 | 1912 | 100% |
| v3.6.0 | 2026-07-10 | 28 组, 70 模块, 1039 用例 | - | 100% |

---

## 测试基础设施

| 文件 | 说明 |
|------|------|
| `test/test_base.py` | `TestBase` 基类：测试 DB 创建、持仓 fixture、线程断言、条件等待 |
| `test/test_mocks.py` | `MockQmtTrader`：完整模拟 QMT API（连接、持仓、下单），无需真实 QMT |
| `test/test_utils.py` | 通用测试辅助函数 |

---

## 运行测试

### 回归测试框架（推荐）

激活项目 Python 3.9 环境后，完整验收优先使用隔离入口；它创建源码副本、虚拟账号及独立数据目录：

```powershell
python test/run_ipc_audit.py --grouped-regression --output logs/integration_verify
```

以下原执行器命令用于已经隔离的源码副本：

```bash
# 快速验证（关键模块子集）
python test/run_integration_regression_tests.py --fast

# 运行全部回归测试
python test/run_integration_regression_tests.py --all

# 运行全部回归测试，并包含 fast 组
python test/run_integration_regression_tests.py --all-with-fast

# 按组运行
python test/run_integration_regression_tests.py --group autobuy
python test/run_integration_regression_tests.py --group system_integration
python test/run_integration_regression_tests.py --group stop_profit
python test/run_integration_regression_tests.py --group grid_signal
python test/run_integration_regression_tests.py --group grid_session
python test/run_integration_regression_tests.py --group grid_trade
python test/run_integration_regression_tests.py --group grid_exit
python test/run_integration_regression_tests.py --group grid_validation
python test/run_integration_regression_tests.py --group grid_comprehensive
python test/run_integration_regression_tests.py --group grid_bug_regression
python test/run_integration_regression_tests.py --group grid_true_pnl
python test/run_integration_regression_tests.py --group qmt_ipc_fallback
python test/run_integration_regression_tests.py --group qmt_rpc
python test/run_integration_regression_tests.py --group simulation_trading_e2e
python test/run_integration_regression_tests.py --group multi_account_isolation
python test/run_integration_regression_tests.py --group launcher_deployment
```

### 数据与备份隔离

完整回归会生成、清理和恢复测试数据库，应在不含生产配置和运行数据的独立源码副本中运行，并设置 `ENABLE_SIMULATION_MODE=true`、`MINIQMT_DISABLE_DOTENV=1`。`--skip-env-prep` 只跳过运行器环境准备，不能保证各测试类不再操作数据库，也不等于生产数据隔离。

运行器默认对实际存在的默认库和账号库创建 SQLite 一致性备份，每个源库保留最新 10 份；备份失败会中止后续清理及测试。Windows 下重复导入运行器保留标准输出流的归属，完整组汇总不会因重复包装句柄而关闭输出流。运行产物的预览清理见[无人值守运行](unattended.md#runtime-retention)。

### 其他选项

```bash
# 失败重试
python test/run_integration_regression_tests.py --all --retry-failed

# 详细输出
python test/run_integration_regression_tests.py --all --verbose

# 跳过环境准备（不备份生产 DB）
python test/run_integration_regression_tests.py --all --skip-env-prep
```

### 单个测试文件

```bash
python test/run_single_test.py test.test_unattended_operation
python -m unittest test.test_system_integration -v
python test/run_all_grid_tests.py
```

### IPC 运行与启动回归

- `test/test_runtime_ops_20261126.py`：固定股数执行、预算、账户缓存、IPC 就绪及盘前补偿。
- `test/test_runtime_ops_20261127.py`：实际日期与账号隔离、历史补录占位保护、指数历史、单股敞口、预占和重复流水修正。
- `test/test_runtime_ops_20261202.py`：网格资金占用与 LIFO 账本零漂移、大 QMT 连续快照失败退避与 VBA 大小写记忆、IPC 线性退避读取、单股停顿健康隔离与开盘过渡降噪、盘前快照等待、日志清理保护、滑点取整与心跳独立「单股停顿」行。
- `test/test_ipc_startup_race.py`：15 项即时成交 / 委托回报、晚注册、失败重投、并发单例及构造阶段的后台回报获取全局执行器验证。

11 月 27 日最后一次启动修正的专项 15 项、扩大回归 807 项全部通过。4 笔委托、6 笔原生成交在真实数据库副本中连续重放 3 轮，391 条原记录一致、新增流水为 0；该验证不发真实下单或撤单。

心跳与重连防阻塞测试使用事件验证“旧工作尚未释放时新处理已返回”，避免把日志 / 文件 I/O 耗时误当成线程互等；生产时效参数保持原值。

### 自动买入常驻验收

`autobuy` 组包含候选池、尾盘公式/流水线、缠论与联合扫描、报价隔离、控制台、无人值守及价格类型回归；本轮配置共 20 个模块、512 项用例。常驻专项覆盖单实例、有限重试、账号/模式隔离、未知提交、持久化恢复、人工停止竞态、Windows 文件占用、缓存回退、维护与日志预算。

`test/test_autobuy_scan_budget_20261221.py` 新增 13 项：标准与脏日线数值等价、量价边界、混合类型、缓存隔离、48 组固定种子样本、全规模预算、真实缠论联合计算，以及超时和单路失败不返回部分结果。性能测量在独立无跟踪子进程执行，计入 80 秒模拟采集后仍按 100 秒预算校验；合成行情基准不代表未来网络时延上限。见[扫描预算与排障](autobuy.md#joint-scan-timeout)。

2026-12-28 上述预算模块补充 2 项，现共 15 项：新增 32 组固定信号结果逐字段核对，以及输出元数据和数组所有权检查；缠论模块另增 2 项，验证省去未使用指标且 10 组双快照结果一致。原预算断言、扫描规模和超时阻断均保留。原生 IPC 新模块 18 项已纳入 `qmt_ipc_fallback`，覆盖大小写回退、字段空值、关联歧义、主线程限制、查询健康和网格 pending 终态闭环。

候选池优化专项覆盖排序、复权、盘中均线、评分选股与参数校验；`test/test_sector_opt_v1_3.py` 当前 15 项验证独立门禁、评分边界、共振分层与控制台配置；新增有候选但门禁失败时零提交、旧 off 快照拒绝和无效输入保持配置不变，保留基准缺失及个股过期保护。

独立额度新增 10 项测试：配置空白及缺省回退、当前配额变化、合法和非法金额、`.env` 与环境变量优先级、两种自动来源、无效额度不占请求、额度变化后重复请求不重发，以及真实 Flask 模拟建仓和手动买入额度隔离。相关六模块专项 337 项通过，与本轮完整分组回归有重叠，不相加。

2026-12-17 的 `test/test_autobuy_prewarm_budget_20261217.py` 新增 20 项回归：父进程独立预热预算、联合两路子预算、14:20 截止、交易信号与提交预留、有效重试时间、退避期间阶段、已失效请求过滤，以及真实工作子进程执行双路缓存落盘。初版 19 项在修复前有 8 项失败；修复后 20 项及完整 40 组全部通过，失败、错误、跳过和加载失败均为 0。完整执行次数 4695 与去重用例 3130 分别统计；隔离回归不代表下一次正式收盘任务已验收。

诊断、日志依据与生产只读核验见[尾盘审查报告](https://github.com/weihong-su/miniQMT/blob/main/docs/plans/autobuy_close_review_report_20261217.md)。

90 天虚拟时钟覆盖休市场景和多次重建；100 次行情采集及真实子进程回收检查资源边界。真实 Mootdx 预热覆盖 5033 只股票，缓存就绪覆盖率约 99.94%，检查点实际复用 1007 只，热缓存检查约 2.27 秒。虚拟时钟不等于 7 天实机连续验收；计划任务注册仅通过替身验证。

验收明细见[仓库报告](https://github.com/weihong-su/miniQMT/blob/main/docs/plans/autobuy_unattended_report_20261210.md)。功能代码与完整回归副本的 23 个文件哈希核对一致；文档站构建另行校验。

### QMT order_id 回归

`order_stock_async()` 的 `seq -> order_id` 行为已经固化为单元/集成回归，不再保留可触发实盘下单的 Web 调试窄接口。相关实盘行为结论和匹配原则见 [QMT order_id 匹配](qmt-order-id-matching.md)。

---

## 测试报告

自动输出到：

- `test/integration_test_report.json` — JSON 格式
- `test/integration_test_report.md` — Markdown 格式

---

## 测试分组

| 组名 | 优先级 | 内容 |
|------|--------|------|
| `priority_optimization` | critical | 跨日订单身份、成交终态、资产估值及运行修正 |
| `autobuy` | high | 候选池/尾盘筛选、来源协议、防重、控制台与常驻恢复 |
| `system_integration` | critical | 系统集成、无人值守、线程监控 |
| `stop_profit` | high | 动态止盈止损策略（9 个模块） |
| `grid_signal` | high | 网格信号检测与价格追踪 |
| `grid_session` | high | 网格会话生命周期管理 |
| `grid_trade` | high | 网格买卖执行与资金管理 |
| `grid_mece_regression` | critical | 网格状态机、并发预占、委托回调、真实账本、重启恢复等边界 |
| `grid_exit` | high | 网格退出条件检测 |
| `grid_comprehensive` | high | 网格综合端到端场景 |
| `grid_validation` | medium | 参数校验与边界情况 |
| `grid_bugfix_c1` | critical | BUG-C1 修复和 DESIGN-4 约束验证 |
| `grid_bug_regression` | high | 已修复 Bug 的回归验证 |
| `order_rejection` | critical | QMT 拒单保护和自适应卖出冷却 |
| `grid_qa_fixes` | high | MECE 审查修复验证 |
| `grid_max_investment_safety` | critical | max_investment 三重防护验证 |
| `core_metrics` | high | 网格利润计算与风险分级 |
| `trader_callback` | critical | 卖出委托 Callback 兜底机制 |
| `web_api` | critical | RESTful API 功能测试 |
| `multi_account_isolation` | critical | 多账号配置、数据目录、日志和端口隔离 |
| `launcher_deployment` | high | 总控制台环境检查与配置校验 |
| `db_thread_safety` | critical | 数据库线程安全、历史保留、事件归档与回归备份安全验证 |
| `dual_layer_storage` | critical | 内存 + SQLite 双层存储一致性 |
| `xtdata_data_source` | high | xtdata 动态订阅、Mootdx fallback、Tushare 休市空区间、股票名称解析、行情源健康评分 |
| `indicator_calculator` | high | 技术指标计算器全方法验证 |
| `grid_qa_gap_supplement` | critical | 网格 QA 缺口补充 |
| `grid_full_range_coverage` | critical | 全网格价格区间覆盖（114 个用例，A-K 11 个套件） |
| `grid_true_pnl` | critical | True P&L / LIFO 真实盈亏验证 |
| `grid_simulation` | high | 价格模拟测试 |
| `qmt_ipc_fallback` | high | IPC 原生链路、生产端诊断、启动回调时序、晚注册投递与运行优化 |
| `qmt_rpc` | high | 大QMT RPC 交易后端契约、只读门禁、回调和委托映射 |
| `simulation_trading_e2e` | critical | 模拟交易模式端到端（核心链路 / Web 下单 / 策略四分支 / 模式切换） |
| `p1_fixes` | high | 重连缓存刷新 / QMT 自恢复探测 / 信号保活与时效兜底 / 超时泄漏可观测 |
| `sellability` | critical | 可卖数量、持仓受限原因、自动补仓门控与网关兼容 |
| `executor_cancel_order` | critical | TradingExecutor 撤单通道与委托持仓管理集成 |
| `grid_pause_after_full_exit` | critical | 全仓止盈或止损成交后的同股网格暂停 |
| `positions_cache` | critical | 持仓缓存失效、版本触发与假空窗口防护 |
| `settlement_export` | critical | 交割单、快照、净值、手续费及券商导入导出 |
| `fast` | critical | 关键功能子集（当前 64 次模块执行、1678 次用例执行） |

---

## 编写新测试

```python
from test.test_base import TestBase
from test.test_mocks import MockQmtTrader

class TestMyFeature(TestBase):
    def setUp(self):
        super().setUp()
        self.mock_trader = MockQmtTrader()
        self.mock_trader.add_mock_position("000001.SZ", volume=1000, cost_price=10.0)

    def test_something(self):
        # 测试代码...
        self.wait_for_condition(lambda: condition_met, timeout=5)
```

测试运行时自动备份生产 DB，测试完成后恢复。


### v3.9.9 发布验证

控制台新增后端编辑、只读诊断和原请求查询，纳入 launcher_deployment 与 fast 分组。可用隔离入口执行全部配置分组：

```powershell
.\.venv\Scripts\python.exe test\run_ipc_audit.py --grouped-regression --output docs\reports\release_verify
```

该入口复制源码、使用虚拟账号和模拟柜台，按原分组顺序执行并保留跨组与 fast 重复；输出完整分组日志、JSON/Markdown 报告及源码指纹。`--modules` 或 `--all-regression` 的逐模块模式另行生成模块日志与 JUnit XML，不与完整分组执行次数混用。发布时要求失败、错误、跳过和模块加载失败均为 0。

此前 3072 / 3098 是开发阶段按模块去重执行的另一口径，不能直接与旧版 4188 次比较。正式发布以本文开头的 --all-with-fast 完整执行次数为准；Web 文档严格构建通过。
