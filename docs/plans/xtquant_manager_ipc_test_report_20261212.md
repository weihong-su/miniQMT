# XtQuantManager 接入大 QMT 文件 IPC 测试报告

> 本文是开发前的基线报告，保留原始失败证据。后续代码实现及最终验收见[实现与验收报告](xtquant_manager_ipc_implementation_report_20261212.md)。

- 测试日期：2026-12-12（北京时间）。
- 测试对象：提交 `369b1002c428151a1d9a6e7498f6690ddc3f09d3` 的工作区源码；生产代码未修改。
- 验收目标：客户端通过 XtQuantManager HTTP 网关，使用大 QMT 文件 IPC 完成账号连接、持仓/资产/行情/委托/成交查询、买入、卖出和撤单。
- 结论：**当前版本不具备该接入能力，验收不通过。** 两个模块分别可运行，但网关尚无 IPC 后端选择与适配路径。

## 1. 核心结论与依据

网关注册账号时固定创建 `XtQuantAccount`，账号连接固定调用 xtdata / xttrader。启用 `ENABLE_QMT_IPC_FALLBACK` 没有使网关读取 IPC 文件。

主程序 `PositionManager` 的交易工厂支持 HTTP 网关、文件 IPC、RPC 和默认直连四选一；网关开关与 IPC 开关同时开启会直接报互斥配置错误。该开关机制不能把两个通道串成“HTTP 网关 → 文件 IPC”。

| 代码位置 | 已确认行为 | 对接入目标的影响 |
| --- | --- | --- |
| [manager.py](../../xtquant_manager/manager.py)，`register_account()` | 固定实例化 `XtQuantAccount` | 没有 IPC 后端工厂 |
| [account.py](../../xtquant_manager/account.py)，`_do_connect()` / `_connect_xttrader()` | 直接创建和连接 `XtQuantTrader` | IPC 心跳、账户快照就绪也无法替代 native 连接 |
| [standalone_config.py](../../xtquant_manager/standalone_config.py)，`AccountEntry` | 无 IPC 后端与目录配置字段 | 独立网关没有对应配置入口 |
| [models.py](../../xtquant_manager/models.py)，`RegisterAccountRequest` | 仅接受原有账号、QMT 路径等配置 | HTTP 注册接口没有 IPC 后端选择 |
| [position_manager.py](../../position_manager.py)，`_create_qmt_trader()` | 三个可选后端开关互斥 | 主程序现有配置也不能组合出该接入链路 |

测试设置同一份新鲜心跳、账户、报价和真实分笔格式成交文件。直接 IPC 客户端能读取这些数据，网关返回未连接及空数据，排除了文件缺失导致失败的解释。

## 2. 环境与执行方式

- Windows，Python 3.9.23，使用项目 `.venv/Scripts/python.exe`。
- 每次运行复制源码和必要的 xtquant 二进制依赖到临时目录；使用虚拟账号和 QMT 路径，不复制项目 `.env`、真实账号配置和生产数据库。
- 显式设置 `ENABLE_SIMULATION_MODE=true`，禁用默认 dotenv 加载，IPC 根目录指向临时目录。
- 每个测试模块独立 Python 子进程运行，隔离模块级 mock、单例和环境修改；普通套件禁止 Python socket 访问非本机地址。
- 连接 native 服务不可用的网关验收，使用 mock 阻断 xtdata/xttrader 的实际连接，保留网关账号、路由、请求校验与文件 IPC 实现。
- HTTP 验收使用 FastAPI TestClient，执行真实 ASGI 路由，不启动用户正在运行的网关。
- 文件闭环另用两个独立 Python 进程，通过真实目录、原子文件发布和轮询通信；生产进程运行原版 `QMT_trade_executor`，仅将 QMT 原生 API 替换为内存柜台。

首轮隔离脚本漏复制 xtquant 的 `.pyd` 等依赖，产生导入失败；修正后已完整重跑。首轮结果保留在 `baseline/`，不计入下列最终统计。独立进程夹具初版在注入模拟柜台前触发了执行器导入主循环，导致快照等待超时；修正导入期账号过滤后，4 项独立进程用例全部通过。

## 3. 最终测试结果

| 测试层次 | 用例执行数 | 通过 | 失败 | 错误 / 跳过 |
| --- | ---: | ---: | ---: | ---: |
| 底层 IPC 与相关集成既有回归 | 348 | 348 | 0 | 0 / 0 |
| 网关与相关集成既有回归 | 322 | 322 | 0 | 0 / 0 |
| IPC 补充契约 | 28 | 17 | 11 | 0 / 0 |
| 独立进程文件闭环 | 4 | 4 | 0 | 0 / 0 |
| 网关 IPC 接入验收 | 13 | 3 | 10 | 0 / 0 |
| **合计（25 个模块）** | **715** | **694** | **21** | **0 / 0** |

有效模块执行耗时合计 276.204 秒。全量运行耗时 316.518 秒，独立进程夹具修正后的专项复测耗时 12.846 秒。统计使用后者替换初版 4 项夹具失败，不重复累加用例。

### 3.1 网关接入验收

以下测试均在“IPC 文件可用、native xttrader 不可用”的相同前提下执行。10 个失败对应同一项接入能力缺失，不能算作 10 个独立根因。

| 验收项 | 期望结果 | 当前实际结果 | 判定 |
| --- | --- | --- | --- |
| 直接 IPC 持仓与资产对照 | 500 股、总资产 10000 | 数据正确 | 通过 |
| 直接 IPC 报价与成交对照 | 最新价 10、指定真实成交编号 | 数据正确 | 通过 |
| 主程序开关互斥对照 | 同开网关和 IPC 时拒绝误配 | 抛出互斥错误 | 通过 |
| 网关账号注册 | 使用 IPC 连接成功 | HTTP 201，`connected=false` | 失败 |
| 网关持仓查询 | 返回 IPC 持仓 500 股 | HTTP 200，`success=true`，持仓为空 | 失败 |
| 网关资产查询 | 返回 IPC 总资产 10000 | HTTP 200，`success=true`，资产为空对象 | 失败 |
| 网关行情查询 | 返回 IPC 最新价 10 | HTTP 200，`success=true`，行情为空对象 | 失败 |
| 网关委托查询 | 返回 IPC 委托 | HTTP 200，`success=true`，委托为空 | 失败 |
| 网关成交查询 | 返回真实成交记录 | HTTP 200，`success=true`，成交为空 | 失败 |
| HTTP 买入 | 生成 IPC pending 指令 | HTTP 201，`success=false`，未生成指令 | 失败 |
| HTTP 卖出 | 生成 IPC sell 指令 | HTTP 201，`success=false`，未生成指令 | 失败 |
| HTTP 撤单 | 生成 cancel 指令，结果为 0 | HTTP 200，`success=true`，`result=-1`，未生成指令 | 失败 |
| 网关账号状态 | 反映 IPC 可用连接 | `connected=false` | 失败 |

需特别关注查询接口的解释方式：HTTP 成功或 `success=true` 不能证明 IPC 接入成功。当前断开状态下的默认空列表/空对象，会掩盖“数据不可用”和“实际空仓”的区别。

### 3.2 底层 IPC 与网关既有能力

既有测试覆盖：

- IPC 连接、心跳过期和未来偏差、离线快速失败、重连与退避、生产端诊断。
- 同步/异步下单、整数委托号映射、原子发布、撤单、部分成交、部分撤单、拒单和超时追撤。
- 原生 passorder/cancel 主线程限制、真实成交编号、分笔数量与成交额、柜台委托精确匹配。
- 账户/报价来源时间、错账号、空仓、失效快照保护、T+1/冻结/在途预占。
- 启动回报时序、消费者晚注册、回调失败重试、跨日补账、网格账本和持仓同步。
- 开盘快照等待、午休参考行情、单股静默、健康评分与日志节流。
- 网关原有 HTTP 路由、客户端、账号生命周期、健康检查、鉴权、限流、独立配置和看门狗。

通过的独立进程闭环包括：

1. 买入后先成交 200 股，再成交 800 股；保留分笔价格 10 / 10.5、真实成交编号，最终委托状态为已成。
2. 部分成交 200 股后撤单，最终为部撤，已成交数量不丢失。
3. passorder 已接收后抛异常，后续柜台回报能完成核对。
4. 两账号同时买入/卖出，目录、成交回调账号与买卖方向保持隔离。

这些结果证明底层文件通道具备相应基础能力；网关接入验收仍须独立通过。

## 4. 补充测试发现的问题与限制

28 项补充契约测试有 11 项失败，归并为以下 8 类。测试保留原始失败，不修改生产实现或放宽断言。P1 表示建议接入前优先处理的交易/可用性问题；P2 表示条件性限制或异常数据防御缺口。

| 编号 | 优先级 | 复现条件与观察 | 影响与范围 |
| --- | --- | --- | --- |
| IPC-01 | P1 | 已完成委托的原始 pending 请求重新出现，再次调用 `process_one_order()`，passorder 调用次数从 1 变 2 | 同一委托号重放缺少执行器幂等校验；与原生 processing 状态恢复保护不同 |
| IPC-02 | P1 | 回执 `account_id` 属于其他账号；查询过滤了该回执，轮询回调和同步等待却仍接受 | 回调把异账号成交包装成本账号；同步请求误认委托确认；需异账号文件混入本账号目录才触发 |
| IPC-03 | P1 | 非法方向 999 被转换为 sell；数量 100.5 被截为 100，True 被转为 1 | 发布前缺少严格方向/数量校验；3 个失败断言 |
| IPC-04 | P1 | 大 QMT 执行器的 xttrader 兼容路径，下单调用超时 | 被写为 `rejected`，但调用超时不能证明柜台拒绝，存在上层误重试风险；原生 passorder 未知结果保护测试通过 |
| IPC-05 | P1 | xttrader 兼容路径，撤单失败且查询委托仍为已报 | 仍写终态 `cancelled_timeout` 并移除 processing，可能过早释放在途保护；原生撤单失败保留 pending 的测试通过 |
| IPC-06 | P1 | 扫描顺序靠前的成交回执缺少 `trade_id`，其后还有有效回执 | 异常处理包住整轮扫描，有效回执未获投递；损坏文件可反复阻塞后续投递 |
| IPC-07 | P2 | 同一个回执 deals 列表中重复出现相同 `trade_id` | 客户端同轮投递两次；原生生产端对重复 DEAL 行的去重测试通过，触发条件主要是非正常回执 |
| IPC-08 | P2 | 两个独立进程在同一秒生成首个委托号 | 同为 `970400000001`，委托号只保证进程内唯一；同账号多实例或同秒重启需额外防护，不同账号有目录隔离 |

主要定位：

- [qmt_ipc_trader.py](../../qmt-trader/qmt_ipc_trader.py)：`_next_order_id()`、`_deal_poll_loop()`、`_dispatch_deals()`、`_send_ipc_order()`、`order_stock()`、`_find_done_record()`。
- [QMT_trade_executor.py](../../qmt-trader/QMT_trade_executor.py)：`process_one_order()` 的重复请求处理、xttrader 下单超时与撤单确认分支。
- 完整断言和失败堆栈见原始日志；这些发现不代表已发生实际重复交易或资金损失。

## 5. 覆盖统计与验证边界

| 核心文件 | 已覆盖 / 可执行行 | 行覆盖比例 |
| --- | ---: | ---: |
| qmt_ipc_trader.py | 666 / 756 | 88.1% |
| qmt_ipc_data.py | 200 / 207 | 96.62% |
| QMT_trade_executor.py | 832 / 1200 | 69.33% |

本次覆盖口径是标准库字节码识别可执行行，再通过 Python 行事件记录实际执行；不是分支覆盖、条件组合穷举，也不统计编译扩展。独立生产进程内部的行事件未汇入该统计。行覆盖率不能代替前述网关能力验收。执行器未覆盖部分主要包括真实 xttrader 连接与资产快照、长期后台循环及部分平台异常分支。

本次没有完成的实机验收：

- 已登录大 QMT 的真实 passorder/cancel、券商状态字段差异与柜台成交/撤单时序。
- 真实 XtQuantManager HTTP 服务跨进程接入大 QMT 文件 IPC；当前版本缺少该接入实现，无法形成目标闭环。
- 网络共享目录的断网/重连、磁盘满、系统掉电、跨主机时钟差、真实杀进程后的持久化恢复。
- 长期运行、极端吞吐、日志/归档长期增长和真实硬件上的延迟分位数。

交易时段相关条件通过测试控制时间与状态验证；结果不等同于盘中实机验收。

## 6. 建议处理顺序与后续验收标准

1. 明确网关的每账号 IPC 后端配置，增加后端创建与生命周期管理，使账号注册确实走文件 IPC。
2. 适配持仓/资产对象格式、行情读取、委托与成交查询、下单/撤单签名、回报及健康状态；不能只把 QmtIpcTrader 赋给 `_xt_trader`，两者参数和返回结构不同。
3. 优先修复重复请求、异账号回执和未知结果终态误判，再处理非法输入、异常文件隔离和重复分笔。
4. 重新运行接入验收，要求 13 项全部通过，且底层契约缺口得到修复或明确约束。
5. 在大 QMT 模拟账户完成真实 HTTP → 网关 → IPC → 执行器 → 柜台 → 回执闭环，再开展盘中/跨日与长期验收。

本次交付测试与报告，未实施网关接入开发及生产缺陷修复。

## 7. 复现命令与证据

```powershell
.\.venv\Scripts\python.exe test\run_ipc_audit.py --output docs\reports\ipc_audit_20261212\rerun

# 仅复现用户目标对应的网关接入验收
.\.venv\Scripts\python.exe test\run_ipc_audit.py --output docs\reports\ipc_audit_20261212\acceptance_rerun --modules test_xqm_ipc_acceptance_20261212
```

运行器因未通过断言返回非零退出码，这是当前验收结果；不会将已知缺口标为跳过或预期失败。

- [隔离运行器](../../test/run_ipc_audit.py)
- [网关 IPC 接入验收](../../test/test_xqm_ipc_acceptance_20261212.py)
- [IPC 补充契约测试](../../test/test_ipc_audit_20261212.py)
- [独立进程文件闭环](../../test/test_ipc_process_e2e.py)
- [最终结果摘要](xtquant_manager_ipc_results_20261212.json)
- [全量运行原始摘要（其中 4 项夹具失败已由复测替换）](../reports/ipc_audit_20261212/final/summary.json)
- [独立进程修正后复测摘要](../reports/ipc_audit_20261212/process_verified/summary.json)
- [网关验收日志](../reports/ipc_audit_20261212/final/test_xqm_ipc_acceptance_20261212.log)
- [补充契约日志](../reports/ipc_audit_20261212/final/test_ipc_audit_20261212.log)
- [独立进程闭环日志](../reports/ipc_audit_20261212/process_verified/test_ipc_process_e2e.log)

原始 XML、逐模块日志、行事件和源码 SHA-256 保留在 `docs/reports/ipc_audit_20261212/final/` 与 `process_verified/`。该目录受现有 .gitignore 规则忽略；报告、精简 JSON 和测试源码位于可跟踪路径。首轮与预检产物不混入最终结果。

## 工具调用简报

- Desktop Commander：读取项目规范、定位并审阅 IPC/网关代码、编写专项测试和本报告；范围限制于本地项目及本次生成的测试证据。
- PowerShell 执行工具：运行 Python 隔离测试和只读 Git 状态/版本核验；未提交、切换分支或修改生产代码。
- 执行时间：2026-12-12（北京时间），详细起始时间与耗时见 JSON 摘要。
- 来源：当前工作区源码与本地生成的 JUnit XML/日志；未调用外部网页服务。修正一次隔离依赖复制后重新执行。
