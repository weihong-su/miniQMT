# XtQuantManager 大 QMT 文件 IPC 实现与验收报告

日期：2026-12-12（北京时间）。开发基线为 `369b1002c428151a1d9a6e7498f6690ddc3f09d3`；本次变更保留在工作区，未提交或切换分支。

**结论：文件 IPC 后端已实现，功能、真实 HTTP 进程集成和配置全量回归的软件验收通过。** 实际券商的大 QMT 联调与长期运行不计为本次已完成的实机验收。

## 1. 实现结果

客户端经 HTTP 访问 XtQuantManager，网关按账号选择文件 IPC，生产端在大 QMT 模型交易主线程调用原生接口。
同一网关支持直连与 IPC 账号；已有账号省略 backend 时继续使用 xttrader，IPC 账号可省略 qmt_path。

| 范围 | 已实现行为 |
| --- | --- |
| 账号与启动 | backend/ipc_root 配置、独立与内嵌启动透传、冷启动先发布账号配置、心跳与账户独立核验 |
| 账户与行情 | 持仓/可卖/冻结数量、资产、来源时间、实时报价、拒绝原因、证券名称与涨跌停价 |
| 交易 | 买入、卖出、同步返回稳定委托号、异步模式自映射、撤单指令发布与柜台终态区分 |
| 回报与记账 | HTTP 委托/成交/断连轮询、真实分笔编号与价量、主程序真实成交流水、账号隔离 |
| 防重与恢复 | 本地 SQLite 请求台账、同 request_id 返回原委托、异参冲突、未知结果只读核对、归档回执查询 |
| 文件协议 | 进程间安全整数委托号、原子占位、processing/done/归档请求防重、坏回执逐条隔离 |
| 生命周期 | 轮询停止与回报代次隔离、重注册回调绑定新实例、服务与客户端退出 |
| 能力边界 | IPC 原生历史查询/下载明确不支持，客户端按能力跳过；主程序使用既有历史源 |

主要代码：[IPC 账号适配器](../../xtquant_manager/ipc_account.py)、[请求台账](../../xtquant_manager/request_store.py)、[HTTP 客户端](../../xtquant_manager/client.py)、[网关路由](../../xtquant_manager/server.py)、[IPC 客户端](../../qmt-trader/qmt_ipc_trader.py)、[QMT 执行器](../../qmt-trader/QMT_trade_executor.py)。

## 2. 关键交易语义

- HTTP 201/正委托号代表已提交，不能作为成交依据；真实成交由分笔回报确认。
- 撤单返回 0 代表指令已发布；撤单失败或尚未确认时保留在途状态。
- 相同账号、相同 request_id、相同参数返回同一委托；不同参数返回 409。
- 发布后异常、HTTP 响应丢失或核对通道不可用时保留未知状态；买卖均不因冷却到期盲目重发。
- 确认失败返回 -1，并建立 -1 映射，避免默认异步模式把拒单重新反查成其他委托。
- 不可用账户快照不能被解释为空仓；真实新鲜空仓仍可正常返回。
- IPC 自动止盈止损必须取得可交易的新鲜报价，不使用账户快照或盘后参考价触发交易。
- 内嵌网关由主程序负责策略，关闭网关自身的自动止盈止损；独立网关按配置启用，参数实际透传。
- 生产端原生查询、行情和交易继续在 QMT 主线程执行，执行器源码保持纯 ASCII。

## 3. 测试结果与统计口径

| 范围 | 模块 / 分组 | 用例执行数 | 通过 | 失败 / 错误 / 跳过 |
| --- | --- | ---: | ---: | --- |
| 最终有效全量回归 | 40 分组、139 唯一模块 | **3052** | **3052** | **0 / 0 / 0** |
| 最终网关专项 | 27 模块 | 755 | 755 | 0 / 0 / 0 |
| 后端追加验证后复测 | 1 模块 | 38 | 38 | 0 / 0 / 0 |

专项属于全量覆盖范围，上表不能相加。全量原始遍历耗时 2042.327 秒；最终网关专项耗时 376.506 秒。
后端模块在最终专项的 37 项基础上追加混合后端隔离用例，最终 38 项全部通过，已替换计入全量统计。

全量以 `test/integration_test_config.json` 的 40 个分组为范围，合并网关专项后按唯一模块执行。
同一模块复测使用最终有效结果，不把重复执行次数累加成覆盖数量；过程失败和原始日志保留。
这些统计是用例执行数，不等于源代码分支或业务场景组合穷举数。

### 功能与接口测试

覆盖账号配置、IPC 无 qmt_path、原生 SDK 无法导入、混合后端、不同 IPC 根目录、冷启动、未登录状态、有效空仓、失效数据保护、证券详情、请求并发防重、参数冲突、重启复用台账、发布后异常、HTTP 响应丢失和未知买卖核对。
补充检查原生/IPC 账号的页面行情隔离、持仓字段契约、标的价格精度、坏回执聚合查询隔离，以及不完整成交不能推进终态。

### 进程与主程序集成

实际启动独立 HTTP 网关进程和模拟大 QMT 生产进程，客户端通过 TCP/HTTP 与网关通信，生产端运行原版执行器，仅替换原生柜台 API。
验证两账号买卖与回报隔离、部分成交到全部成交、部分成交后撤单、未知提交后的柜台核对、HTTP 响应丢失不生成第二个委托。
主程序使用真实 PositionManager / TradingExecutor / SQLite 记账路径，取得稳定委托号并写入两笔真实分笔格式流水。

### 全量回归中的失败与修正

| 初次现象 | 归因与处理 | 最终验证 |
| --- | --- | --- |
| 自动买入 2 项失败 | 隔离副本漏复制仓库随附 .cfg；修正资源复制，不改产品或放宽断言 | 111 项通过 |
| 信号流模块超过 300 秒 | 纯信号用例构造了随后立即停止的无关后台同步线程；按原测试意图禁止启动 | 50 项通过 |
| 回调模块超过 300 秒 | 同类同步线程影响，回调用例仍实际驱动回调、锁和记账状态 | 115 项通过 |
| 恢复探针 1 项回归失败 | 网关模式只能对真实 HTTP 客户端进行恢复探测，不应探测本地交易器 | 17 项通过，并增加真实 HTTP 探针对照 |
| 新增混合账号用例初版失败 | 用例对 Flask 兼容响应的嵌套结构解析有误；保留账号隔离断言并修正解析 | 纳入最终后端测试通过 |

开发前报告的 10 项接入失败及 11 项 IPC 契约失败均已有对应通过证据；原始基线报告保留。
未使用 skip、expectedFailure 或删除业务断言消除上述失败。

## 4. 覆盖记录

| 文件 | 覆盖 / 可执行行 | 比例 |
| --- | ---: | ---: |
| qmt-trader/qmt_ipc_trader.py | 727 / 827 | 87.91% |
| qmt-trader/qmt_ipc_data.py | 200 / 207 | 96.62% |
| qmt-trader/QMT_trade_executor.py | 860 / 1282 | 67.08% |
| xtquant_manager/ipc_account.py | 198 / 243 | 81.48% |
| xtquant_manager/request_store.py | 67 / 68 | 98.53% |
| xtquant_manager/client.py | 515 / 588 | 87.59% |
| xtquant_manager/manager.py | 133 / 138 | 96.38% |
| xtquant_manager/server.py | 926 / 1087 | 85.19% |

使用标准库字节码识别可执行行，再通过 Python 行事件统计。
只合并源码 SHA-256 一致的运行记录；不同版本不按行号直接混合。
这是行执行覆盖，未包含编译扩展和独立生产进程内部行事件，也不代表分支覆盖。

## 5. 部署与兼容性

- 两端同时更新，重新部署大 QMT `QMT_trade_executor.py`，诊断版本为 `2026.12.12.1`。
- 网关账号配置 backend=ipc 与 ipc_root；主程序仅开启 ENABLE_XTQUANT_MANAGER，保持本机 IPC/RPC 开关关闭。
- 客户端令牌优先级：XTQUANT_MANAGER_TOKEN → XQM_API_TOKEN → QMT_API_TOKEN。
- 台账默认保存在网关本机 data/xqm_requests；保留请求台账及 IPC claims、processing、done、归档证据。
- 独立网关首次验证设置 enable_stop_profit=false，建议 rate_limit=600；明确策略负责方后再启用监控。
- 原生后端保留默认选择和接口；内嵌启动改为主程序单独负责策略，独立启动的止盈止损配置现在实际生效。

完整步骤见 [部署指南](../site/xqm/guides/file-ipc.md)。

## 6. 实机边界与剩余限制

所有交易验证均为隔离目录、虚拟账号、模拟模式和模拟柜台，未进行真实证券委托。
没有已登录大 QMT 的实际券商 passorder/cancel 时序、跨主机共享盘故障、掉电、磁盘满或长期连续运行证据。
未知请求继续保留保护；发布前后进程中断留下的 reserved/unknown 需按原标识只读核对，不能通过删除防重记录或换标识重发来恢复。
请求防重台账位于单个网关的本地存储，本次未验收跨机器多写入网关的分布式防重。
Pydantic 当前兼容校验器在 v2 环境有弃用提示，功能测试通过；后续升级到不支持该兼容 API 的版本前需迁移。

## 7. 复现与证据

```powershell
.\.venv\Scripts\python.exe test\run_ipc_audit.py --output docs\reports\ipc_verify
.\.venv\Scripts\python.exe test\run_ipc_audit.py --all-regression --output docs\reports\ipc_full_verify
```

- [最终有效结果 JSON](xtquant_manager_ipc_implementation_results_20261212.json)
- [全量原始摘要](../reports/ipc_development_20261212/full_regression/summary.json)
- [最终网关专项摘要](../reports/ipc_development_20261212/final/summary.json)
- [受影响模块复测](../reports/ipc_development_20261212/release_final/summary.json)
- [启动与配置复测](../reports/ipc_development_20261212/startup_recheck/summary.json)
- [最新混合后端验证](../reports/ipc_development_20261212/mixed_verified/summary.json)

原始 JUnit XML、逐模块日志、行事件与源码 SHA-256 均保存在对应运行目录。
docs/reports 受现有 .gitignore 忽略；本报告、精简 JSON、测试源码和部署指南位于可跟踪路径。

## 工具调用简报

2026-12-12，Desktop Commander 负责本地代码检索、读取、修改和文档写入；PowerShell 执行隔离 Python 测试及只读 Git 核验。
未调用外部网页服务，未发送消息到其他应用，未提交 Git 或切换分支；git diff --check 已通过。
