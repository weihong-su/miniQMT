# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## 项目概述

miniQMT 是一个基于迅投QMT API的**无人值守量化交易系统**,实现自动化交易策略执行、持仓管理、止盈止损和网格交易。

**核心特性**:
- 🔄 双层存储架构(内存数据库 + SQLite持久化)
- 🎯 信号检测与执行分离设计
- 🧵 多线程协同工作 + 线程自愈机制
- 📈 动态止盈止损策略（含 xtquant_manager 独立运行模式）
- 🤖 自动买入模块（独立进程，复用 Web 买入 API 下单）
- 🌐 Web前端实时监控界面（Flask web1.0 + Vue3 web2.0 双版本）
- 🚪 XtQuantManager HTTP 网关（多账号统一管理、远程 API、PWA 支持）
- 🛡️ 无人值守运行(线程监控、超时保护、优雅关闭)
- 🔀 **交易通道四选一**：默认 miniQMT xttrader 直连，可选 XtQuantManager / 大QMT 文件 IPC / 大QMT RPC(Redis/ZMQ)，控制台可一键切换直连/IPC/RPC
- 📊 **Tushare Pro 数据源**（历史K线优先 + 股票名称补充查询，标准模式 Tushare → Mootdx 降级链）
- 🔧 **.env fallback 配置**（Windows 用户级环境变量 > `.env`，零依赖自解析，测试隔离保护）

**v3.7.0 新增配置开关**:
- `ENABLE_QMT_RPC_FALLBACK` — 大QMT RPC 交易通道开关（Redis/ZMQ RPC，默认 false）
- `QMT_RPC_TRANSPORT` — RPC 传输方式：redis(默认) / zmq(低延迟) / mysql(兜底)
- `QMT_RPC_REDIS_HOST` / `PORT` / `DB` / `PASSWORD` — Redis 连接参数
- `QMT_RPC_ALLOW_ORDER` — RPC 下单二次确认开关（默认 false，只读安全）
- `ENABLE_QMT_IPC_FALLBACK` — 大QMT文件IPC交易通道开关（已有，默认 false）
- `QMT_IPC_ROOT` — IPC 文件目录（已有，默认 `C:\QuantIPC`）
- `.env` 文件现由 `config.py` 自动加载（`_load_dotenv_fallback`），优先级：Windows 环境变量 > .env
- 控制台 `miniqmt.bat` 菜单 `[n]` Tushare / `[o]` IPC / `[p]` XtTrader 通道总控 可直接切换
- **三个可选后端互斥**：`ENABLE_XTQUANT_MANAGER` / `ENABLE_QMT_IPC_FALLBACK` / `ENABLE_QMT_RPC_FALLBACK` 同时最多开一个；都不开时使用默认 xttrader 直连
- 详细配置参考 [docs/site/miniqmt/configuration.md](docs/site/miniqmt/configuration.md) 配置全景图

**隐私安全提醒**:
- ⚠️ **绝不硬编码任何 Token/密码/账号ID** — 一律使用环境变量或配置文件
- `account_config.json` 已在 `.gitignore` 中排除
- Pushplus Token 使用 `PUSHPLUS_TOKEN` 环境变量
- Redis 密码使用 `QMT_RPC_REDIS_PASSWORD` 环境变量（`.env.example` 为占位值）

**环境要求**:
- Python 3.8+ (推荐 3.9)，例如用户目录下的Anaconda3/envs/python39
- 操作系统: Windows (QMT仅支持Windows)
- QMT客户端: 实盘交易需要安装并登录QMT

**依赖安装**:
```bash
pip install -r utils/requirements.txt
```

## ⚠️ 关键约束 - 违反将导致系统故障

**执行任何代码修改前必须遵守**:

1. **配置集中管理**: 所有可配置参数在 [config.py](config.py) 中,严禁硬编码魔法数字
2. **模拟交易优先**: 测试新功能前必须设置 `ENABLE_SIMULATION_MODE = True`
3. **线程安全**: 修改共享数据必须使用 `threading.Lock()` 保护
4. **信号验证**: 交易信号必须经过 `validate_trading_signal()` 验证,防止重复执行
5. **双层存储同步**: 修改内存数据库后必须调用 `_increment_data_version()`
6. **线程注册规范**: 注册线程监控时必须使用 `lambda` 获取线程对象(见下文)
7. **Git操作**: 除非用户明确要求,不要主动执行git提交和分支操作
8. **行尾规范**: 仓库统一 LF，`.bat`/`.cmd`/`.ps1` 为 CRLF，由 [.gitattributes](.gitattributes) 锁定。批量改文件时用 `open(p, newline='')` 读写以保留行尾，**不要让编辑器整体规范化**——否则 `git diff` 会显示全文件重写、淹没真实改动

## 发布验收记忆（2026-12-12，后续发布必读）

- 发布前必须阅读并执行[发布流程与验收](docs/site/miniqmt/releasing.md)，包括旧缓存场景与线上回读；全部核验前不能宣布发布完成。
- 回归执行次数与唯一用例数必须分别报告；4188 与 4513 是包含 fast 的分组执行次数，不能与约 3000 的去重数直接比较，不能漏跑后仍称 100% 通过。
- 版本文件、Git 标签、GitHub Release、Latest 和文档版本分别核验；创建 Release 后回读中文标题和正文逐字比较，避免 PowerShell 管道有损编码，`-X utf8` 不能恢复已损坏的输入。
- Material 的仓库版本保存在 sessionStorage；必须验证旧缓存升级且星标/分叉数保留，不能仅要求用户清缓存，也不能把工作流成功当成线上界面已验收。
- 文档版本统一由 `release_version.json` 经构建钩子注入；保持模板同步逻辑、工作流监听与 Git 跟踪规则完整。仅修正文档时如实说明验证范围，不移动已发布标签。

## 工具接入核验记忆（2026-10-18）

- 文件与代码操作优先遵循用户要求使用 Desktop Commander；工具清单中未出现其接口时，先检查工具发现入口，并点名核验对应 MCP 服务，不能直接断言服务不可用。
- 严格区分“本机已配置”“当前会话已暴露工具接口”“当前会话连接成功”。只能依据实际证据说明状态；启动握手超时应表述为“本会话接入失败”，不能推断本机未安装、未配置或其他会话不可用。
- 确认本会话无法接入后，再说明具体错误与降级方式。某次连接超时仅是当次观察，后续会话应重新核验，不能固化为永久不可用结论。
- 工具可用性应通过 `initialize → notifications/initialized → tools/list → tools/call` 验证；`resources/list` 只能枚举资源，不能代替工具调用核验。
- 2026-10-19 已用现有 `cmd /c desktop-commander` 配置实测：Desktop Commander 0.2.52 握手约 4.4 秒，发现 26 个工具，目录列举、文件读取和写入均成功。若本会话原生入口仍立即返回启动超时，应说明原生入口与独立连接的不同结果，并优先通过已验证的标准 stdio 调用工具，不修改正常的全局配置。

## 快速开始

### 环境准备(推荐)
```bash
# 创建虚拟环境
python -m venv venv

# 激活虚拟环境
# Windows:
venv\Scripts\activate
# Linux/Mac:
source venv/bin/activate

# 安装依赖
pip install -r utils/requirements.txt

# 验证安装
python utils/check_dependencies.py
```

### 配置文件
创建 `account_config.json` 和 `stock_pool.json` (参见文档末尾)。
配置项可通过 `.env` 文件或 Windows 环境变量覆写，优先级：**环境变量 > .env**。复制 `.env.example` 为 `.env` 并修改即可。
Web 远程/局域网/公网映射访问前必须设置强随机 `QMT_API_TOKEN`；配置后所有 web1.0 `/api/*`（含 GET/SSE）都需要 `X-API-Token`。公网映射建议同时设置 `WEB_PUBLIC_MODE=true`。

### 启动系统
```bash
python main.py
```
**首次运行**: 系统会自动创建 `data/positions.db` 数据库文件

### 运行测试

#### 回归测试框架 (推荐)

项目集成了完整的回归测试框架 ([test/run_integration_regression_tests.py](test/run_integration_regression_tests.py))，支持按模块运行、快速验证和失败重试。测试组配置在 [test/integration_test_config.json](test/integration_test_config.json)。

```bash
# 快速验证（5分钟内完成，检查关键功能）
python test/run_integration_regression_tests.py --fast

# 运行所有回归测试
python test/run_integration_regression_tests.py --all

# 运行所有回归测试，并包含 fast 组
python test/run_integration_regression_tests.py --all-with-fast

# 按组运行
python test/run_integration_regression_tests.py --group autobuy             # 自动买入
python test/run_integration_regression_tests.py --group system_integration  # 系统集成
python test/run_integration_regression_tests.py --group stop_profit         # 止盈止损
python test/run_integration_regression_tests.py --group grid_signal         # 网格信号
python test/run_integration_regression_tests.py --group grid_session        # 网格会话
python test/run_integration_regression_tests.py --group grid_trade          # 网格交易
python test/run_integration_regression_tests.py --group grid_exit           # 网格退出
python test/run_integration_regression_tests.py --group grid_validation     # 网格参数
python test/run_integration_regression_tests.py --group grid_comprehensive  # 网格综合
python test/run_integration_regression_tests.py --group grid_bug_regression # Bug回归验证
python test/run_integration_regression_tests.py --group grid_full_range_coverage  # 全区间覆盖
python test/run_integration_regression_tests.py --group grid_true_pnl       # 真实盈亏账本
python test/run_integration_regression_tests.py --group simulation_trading_e2e  # 模拟交易端到端

# 其他选项
python test/run_integration_regression_tests.py --all --retry-failed   # 失败重试
python test/run_integration_regression_tests.py --all --verbose        # 详细输出
python test/run_integration_regression_tests.py --all --skip-env-prep  # 跳过环境准备
python test/run_integration_regression_tests.py --all --no-backup      # 不备份生产DB
```

测试报告自动输出到 `test/integration_test_report.json` 和 `test/integration_test_report.md`。

#### 单个测试文件

```bash
# 运行单个测试模块
python test/run_single_test.py test.test_unattended_operation

# 直接使用 unittest
python -m unittest test.test_system_integration -v

# 运行全部网格测试
python test/run_all_grid_tests.py
```

### Web前端
浏览器访问: `http://localhost:5000`
- **web1.0**: Flask 模板渲染 (`web1.0/`), 自动运行
- **web2.0**: Vue3 + Vite + TypeScript + PWA (`web2.0/`), 需构建后使用

#### web2.0 开发与构建
```bash
cd web2.0
npm install                          # 安装依赖（仅首次）
npm run dev                          # 开发模式 (http://localhost:5173, 热更新)
npm run build                        # 生产构建 → dist/
```
构建产物 `dist/` 可直接部署到 Vercel 或由 Flask web_server / xtquant_manager 托管。
详见 [web2.0/VERCEL_DEPLOY.md](web2.0/VERCEL_DEPLOY.md)。

#### Web 双模式架构

web2.0 支持两种后端连接模式，通过前端「连接设置」切换：

| 模式 | 后端 | 端口 | 适用场景 |
|------|------|------|---------|
| **Flask 直连** | 每账号独立 Flask (web_server.py) | :5000, :5001... | web2.0 只读监控；写操作使用 web1.0 |
| **网关模式** | xtquant_manager 统一入口 | :8888 | web2.0 多账号只读监控；写操作使用 web1.0 |

**网关模式能力边界**（截至 2026-08-09）:
- ✅ 多账号持仓查看（字段完整、账号隔离、现价反推）
- ✅ 账户资产/状态、连接状态、交易记录
- ✅ 参数展示（只读）、动态止盈状态、网格会话只读列表
- ✅ 账号自动发现（从 xtquant_manager 同步真实 ID）
- 🔑 **所有数据端点（含只读）均需 `X-API-Token`** — 只读端点会返回持仓成本/盈亏/成交明细，属财务隐私数据；唯一例外是 `/api/v1/health`（存活探针，无 Token 时只返回计数、不返回 `accounts` 明细）
- 🔒 配置保存/自动操作总开关/模拟买入/初始化持仓 — **使用 web1.0 Flask 操作台；web2.0 两种连接均只读**
- 🔒 SSE 实时推送不可用 — 依赖 3s/10s 轮询更新

技术要点:
- 网关兼容端点 (`/api/positions`, `/api/status` 等) 在 [server.py](xtquant_manager/server.py) 中实现
- 网格会话兼容端点 `/api/grid/sessions` 在网关模式下从账号 SQLite 只读返回，盈亏口径为兼容降级快照
- QMT 实时数据 (量/价/市值) + SQLite 持久化元数据 (名称/建仓/止损/止盈) 合并返回
- 前端通过 `X-Account-Id` 请求头切换目标账号，`isGatewayMode()` 检测当前模式
- 网关默认 `trust_proxy=false`，不信任 `X-Forwarded-For`：该头可伪造成 `127.0.0.1` 冒充本机，一次绕过 Token 免验证 / IP 白名单 / 速率限制三处判定。仅在受信任反向代理之后才可在 `xtquant_manager_config.json` 置 `"trust_proxy": true`
- `_launcher.py` 菜单选项 [7]/[9] 启动时记忆 web 模式偏好 (`data/.web_mode`)
- 网关重启 (菜单 [h]) 自动等待端口释放防止旧进程残留

### miniqmt.bat 总控制台
```bash
miniqmt.bat                         # 打开交互式菜单
python scripts/_launcher.py menu    # 等效命令
```

**菜单功能一览**（分页：首页放日常运行 + 三个二级页，一屏装得下）:

| 页 | 选项 | 功能 |
|----|------|------|
| **首页** | [5]-[6] | 查看账号配置、运行状态 |
| | [7]-[9] | 启动所有(实盘)/所有(模拟)/指定账号 |
| | [a]-[c] | 优雅停止全部/指定、强制停止全部 |
| | [1] | → **环境与部署**页 |
| | [2] | → **服务管理**页 |
| | [3] | → **数据与配置**页 |
| 环境与部署 | [0]-[4] | 首次向导、检查环境、装依赖、校验配置、git pull |
| 服务管理 | [d]-[i] | XtQuantManager 网关 启动/停止/状态/UI/重启/日志 |
| | [x]-[z] | 网关账号后端配置 / IPC 只读诊断 / 原请求只读核对 |
| | [j]-[m],[v],[w] | 自动买入 启动(实盘)/停止/状态/日志，[v]=模拟启动(不下单)，[w]=尾盘筛选配置、预热与启停 |
| 数据与配置 | [n]-[p] | Tushare / 大QMT IPC / XtTrader 通道总控 |
| | [r]-[u] | 交割单：迁移 / 历史回填 / 导入对账单 / 导出 |

> 二级页内 **`[b]` 或直接回车返回主菜单**；`[q]` 在任何页都退出。
> 各页按键不重叠（env 用 0-4 / 首页用 5-9,a-c / services 用 d-m,v,w / data 用 n-p,r-u），
> 因此底层分派链是共用的，只在入口按页校验按键。
> 首页底部显示账号运行摘要，执行过可能改变运行状态的操作后会重新采集（有缓存）。
>
> `[r][s][t]` 会改写 `trade_records`，内置**停机守卫**：仍有账号运行时直接拒绝执行，
> 且强制先跑 dry-run 预演、需输入 `yes` 才正式执行。`[u]` 导出是只读，随时可跑。
> 对应 CLI：`python scripts/_launcher.py settlement-{migrate,backfill,import,export}`

### 系统诊断工具
```bash
# 检查系统状态
python -m unittest test.test_system_integration -v

# 诊断QMT连接
python -m unittest test.test_qmt_connection -v

# 查看实时日志
tail -f logs/qmt_trading.log  # Linux/Mac
Get-Content logs/qmt_trading.log -Wait  # Windows PowerShell
```

## 核心架构

### 自动买入常驻边界（2026-12-11）

- `autobuy.app` 持有单实例锁；`runtime.py` 调度并持久化任务，`worker.py` 只读采集行情且不接收交易 Token，交易由服务主进程请求目标 Flask。
- `candidate_pool` / `sector_pullback` 必须保留自动来源协议校验、稳定请求标识和服务端先占位后提交。未知结果只读核对，禁止删除未知防重记录或盲目重发。
- `supervisor.py` 核对进程出生标识，持久化人工停止意图优先于恢复；恢复保留账号和模式。当前恢复任务需要 Windows 用户登录。
- 尾盘预热使用带校验和、口径和参数签名的缓存，检查点不能覆盖上一份完整快照；Windows 原子替换短暂占用使用有限退避。
- 预热独立使用 `AUTOBUY_PREWARM_TIMEOUT_SECONDS`（默认 600 秒），盘中仍受 14:20 截止约束；两路采集器须收到完整父预算，不得再被扫描配置压回 300 秒。交易扫描保留 120 秒信号有效期和 20 秒提交预留。
- 等待预热重试时按持久任务展示阶段与精确到秒的下次时间，过滤失效或不可调度的重试。调度代码与预算更新须重启 autobuy 父进程生效。回归见 `test/test_autobuy_prewarm_budget_20261217.py`。
- 自有库维护与主程序通过锁和日期标记协调，先备份再分批清理；业务和依赖日志各只有一个写入入口。参数集中在根 `config.py`。
- 验收见 [无人值守报告](docs/plans/autobuy_unattended_report_20261210.md)：4310 次回归通过，7 天实机连续验收尚未完成。

### 自动选股行情容错边界（2027-01-01）

- 本轮 Mootdx 节点切换、熔断、自恢复及 Tushare 灾备**仅用于 autobuy 自动选股行情**；不要据此修改主程序 DataManager、持仓监控、止盈止损或交易通道。
- autobuy 本地复权兼容已验证的 Mootdx 0.10.0 / 0.11.7：使用 _reversion 处理归一日期后的除权表；0.11.7 公开 reversion 增加 symbol 参数且转向新浪因子，不能继续三参数调用或只补代码后引入新来源。SDK 升级先做非空除权回归与只读验证，禁止通过跳过复权返回原价修复。
- autobuy 冷启动以无凭证 SSE 日历快照补齐缺失或非权威缓存，保留已有 Tushare 日期记录；当前快照覆盖 2026-09-03 至 2027-12-31。独立机器无需 Token 或 Tushare；只读校验还要求日期区间的日历置信度，覆盖外不能按工作日猜测宣告通过。不要修改统一日历模块的全局降级政策来修此问题。
- 单个 Tushare Token 只由指定主采集机使用；其它选股 worker 经 history_client 读取历史服务，不传递上游 Token 或交易凭证。未迁移的仓库外程序和旧版多机直连仍需单独处理。
- 保留完整日线缓存、当日必要行情、联合策略完整性、14:20 截止、120 秒信号有效期、20 秒提交预留及未知委托防重。历史灾备不代表具备盘中板块灾备。
- 实现见 autobuy/market_recovery.py、history_gateway.py、history_bulk.py；部署与限制见[行情容错文档](docs/site/miniqmt/autobuy-data-resilience.md)。
- 控制台 [2] → [w] → [f/g/h] 及 autobuy-market-status / autobuy-market-check 只读诊断；autobuy-history-serve 只运行前台历史服务，不注册恢复任务，已有服务时不可重复启动。网页交易 Token 与历史读取密钥分开，不能据 /health 存活宣称交易就绪。

### 联合扫描清洗性能（2026-12-21）

- 2026-12-28 补丁：内部只读分析仅在标准日线全部校验通过且无需修正时复用输入；公开清洗接口默认仍返回独立副本。保留全量累加与原公式计算顺序，减少数组复制和调用分派；F6b 省去不参与买点/评分的布林带计算，保留独立双快照。32 组固定信号及 10 组缠论字段对照通过，交易预算与提交预留不变。

- 标准日线先核验列、日期顺序、原生数值类型和量价，再使用数组过滤及高低价修正；乱序、缺列、字符串及扩展类型保留原清洗流程。输出不能修改共享历史输入，禁止直接跳过验证。
- 交易扫描预算仍为剩余 120 秒信号时效扣除 20 秒提交预留，并受扫描上限限制；默认约 100 秒，预检等已耗时间继续扣除。预热独立 600 秒不变。
- 仅本次行情子进程清洗代码更新由下一次新建 worker 加载；修改父进程调度、预算或配置仍须重启父进程。后台任务完成不能覆盖或替代 `last_buy_result` / `last_buy_at`。
- 新增 `test/test_autobuy_scan_budget_20261221.py` 13 项，含 48 组数值样本与真实缠论联合预算；完整回归 40 组、209 次模块执行、4822 次用例执行通过，去重 147 模块、3213 用例。模拟采集基准不等于实机网络验收，见[联合扫描报告](docs/plans/autobuy_joint_timeout_report_20261221.md)。

### 自动买入默认值与独立门禁（2026-12-21）

- 自动买入单笔额度由目标 Flask 的 `config.get_autobuy_position_unit()` 在提交前解析：`.env` / 环境变量 `AUTOBUY_POSITION_UNIT` 为有限正数时独立生效，未配置或空白时读取当前 `POSITION_UNIT`；无效值在请求占位前拒绝，手动买入仍沿用主程序配额。修改 `.env` 需重启目标主程序 / Flask 服务。
- 候选池部署文件 `autobuy/miniqmt_autobuy.cfg` 默认 OptA2：`score`、扫描上限 50、14:40、至少两个指数 MA5 向上；`AutoBuyConfig()` 保留兼容代码默认值，以加载的部署文件为准。
- 尾盘默认仍为 `ma20_pullback`；根 `config.py` 默认 MA34 门禁、最低评分 50、持仓及在途上限 5、不扫描科创板。缠论趋势门禁独立，默认 `miniqmt_ma5`，只接受 `miniqmt_ma5` / `allA_ma34` / `both`。
- 联合默认 `independent` 仅剔除被阻断策略的候选，`all` 要求两路通过；任一路行情失败或日期不一致仍停止本轮，保留日历、信号及未知委托防重。
- 三份 `presets/env.sector_*.example` 不自动写入 `.env`。控制台 [2] → [w] → [1] 的 [k]/[l]/[m] 配置缠论门禁、最低评分和联合门禁策略，修改后正常重启父进程。
- 缠论配置与控制台均拒绝 `off`，保留总门禁开关默认开启；旧 `.env` / 环境变量与恢复快照需迁移后正常启动保存新配置，禁止为此清空防重库。
- 软件验收：40 组、208 次模块执行、4809 次用例执行全部通过；去重 146 模块、3200 用例，失败/错误/跳过/加载失败均为 0。见[独立额度验收](docs/plans/autobuy_position_unit_report_20261221.md)。

### 缠论尾盘接入（2026-12-12）

- 保留原默认；无人值守任务直接支持 candidate_pool / sector_pullback / chan_f6b（缠论）。缠论使用原尾盘来源协议及防重身份；scan.strategy_mode 的联合选项仍保留。
- 缠论与原公式独立缓存，联合模式两份都须通过日期/签名/校验和核验。模式随运行配置保存和恢复；同账号日期时点防重记录跨模式共用。
- 算法通过包内 MIT 核心计算，内部导入隔离到 autobuy.sector.vendor.chan_py，不修改全局 sys.path 注入上游顶级包；保留许可证。
- 不复制上游独立交易客户端或去重账本，继续复用自动买入协议与未知提交只读核对。回归见 test/test_chan_autobuy.py；最终有效覆盖 40 组、141 模块、3098 项全部通过，统计口径见[缠论报告](docs/plans/chan_autobuy_report_20261212.md)。

### XtQuantManager 文件 IPC 后端（2026-12-12）

- 网关账号支持 `backend=ipc` 和可选 `ipc_root`，默认仍为 `xttrader`。IPC 不要求 `qmt_path`；主程序仅开启 HTTP 通道，服务端账号后端选择与主程序互斥开关分层。
- IPC 根目录通过实例传入，不在并发请求中修改全局配置。心跳、账户和报价分别核验，失败不得解释为空仓。
- HTTP 交易使用稳定 `request_id` 与本地 SQLite 台账；重放返回原委托号，未知结果只读核对，不因冷却到期重发。保留台账、claims、processing 和回执/归档证据。
- HTTP 客户端提供真实成交/委托/断连回报与委托号映射，远端报价保留 `_tradable`。自动策略必须使用新鲜报价。
- 内嵌网关由主程序负责策略，网关自动止盈止损关闭；独立网关完整透传配置中的止盈止损开关和参数。
- 配套大 QMT 执行器版本为 `2026.12.31.1`，需同步部署。新增回归组 `xqm_ipc`；优先使用隔离运行器 `test/run_ipc_audit.py`，部署见 [IPC 网关指南](docs/site/xqm/guides/file-ipc.md)。

### IPC 启动与投递约束（2026-11-27）

- `PositionManager` 必须先建立内存、缓存、版本、信号、委托、刷新、网格及重连状态，再连接交易通道、注册回调，最后启动同步线程。
- `get_position_manager()` 与 `get_trading_executor()` 的实例构造由可重入锁串行发布；后台回调可在构造返回前到达，不能因此重复构造对象。
- IPC 无成交消费者时不推进成交去重缓存；委托回报只有在实际回调投递成功后才进入去重集合。回调列表在锁内复制、锁外调用。
- 跨日补账按实际成交日期、账号、委托、证券及方向隔离；清理 `ORDER_*` 占位流水也必须使用实际成交日。网格聚合行与真实分笔通过 `fill_ids` 核对，不能把已记账网格重复补成 external。
- 资产公式为可用资金 + 冻结资金 + 持仓市值；资产与估值偏差只告警，不断连、不反推可用现金。
- 实盘内部自动买入独立核对单股全持仓及在途预占；未知提交不重发，已成但持仓未同步时保留数量核对基准。
- 新增回归：`test/test_ipc_startup_race.py`、`test/test_runtime_ops_20261126.py`、`test/test_runtime_ops_20261127.py`、`test/test_runtime_ops_20261202.py`。说明见 [IPC 指南](docs/site/miniqmt/qmt-ipc-fallback.md)。
- 运行时加固（2026-12-02~03）：网格卖出匹配到买入批次时以 LIFO `open_cost` 同步 `current_investment`（消除与盘前重建漂移）；大 QMT 执行器连续快照失败自动退避并记忆 VBA 大小写；IPC 读取瞬态冲突 5 次线性退避；单股源时间静默（文件新鲜）不扣通道分、日志降 DEBUG 且心跳独立「单股停顿」行展示；盘前开盘快照等待 `>=09:25` 账户快照；日志清理保护活动主日志；三端 `select_slippage()` 按标的精度取整。

### 关键设计原则

**1. 信号检测与执行分离** (最重要!)
```
持仓监控线程(始终运行) → 检测信号 → latest_signals队列
                                        ↓
策略执行线程 → 检查ENABLE_AUTO_OPERATION + ENABLE_AUTO_TRADING → 执行/忽略信号
网格交易线程 → 检查ENABLE_AUTO_OPERATION + ENABLE_GRID_TRADING + grid_trading_sessions.enabled → 执行/暂停新网格单
```

**关键点**:
- 监控线程**始终运行**,持续检测信号
- `ENABLE_AUTO_OPERATION` 是全局自动操作总开关，关闭时所有自动策略不产生新交易动作
- `ENABLE_AUTO_TRADING` 只控制动态止盈止损等非网格自动策略
- **动态止盈止损信号入队门控**：监控线程仅在 `ENABLE_DYNAMIC_STOP_PROFIT` 且 `ENABLE_AUTO_TRADING` 同时开启、**且该股 `positions.stop_profit_enabled` 为真**时才检测并写入 `latest_signals`（`_detect_and_enqueue_dynamic_signal`）。任一关闭时不检测/不入队，避免"检测→策略因自动交易关闭而清除→再检测"的每 3 秒日志刷屏。网格检测走独立分支（`ENABLE_GRID_TRADING`），不受此门控影响
- **个股级动态止盈止损开关**：`positions.stop_profit_enabled`（默认 1=开）与全局开关是 AND 关系，可在 web1.0 持仓列表末列拨动开关单独暂停某只股票；写入走 `PositionManager.set_stop_profit_enabled()`（仿 `set_session_enabled`，只更新单列 + `_increment_data_version()`，不动 `update_position`）。网关模式 `xtquant_manager/stop_profit.py` 同样遵守该开关
- `ENABLE_GRID_TRADING` 控制网格模块，`grid_trading_sessions.enabled` 控制单只股票网格会话“自动/暂停”
- `ENABLE_PAUSE_GRID_AFTER_TAKE_PROFIT_FULL`（默认 True）控制**清仓成交确认后**的网格联动：`take_profit_full` 与 `stop_loss`（两者都卖出 `available` 全量）成交后只暂停同股活跃网格会话（`enabled=False`），不停止/删除会话，也不修改任何网格配置（中心价/档位/投入上限/有效期），便于人工复核后原样恢复
- 每个信号都要经过 `validate_trading_signal()` 验证,防止重复执行

**2. 双层存储架构**
```
实盘模式:
QMT实盘账户 → position_manager.qmt_trader.position() → 内存数据库
内存数据库 → 定时同步(15秒) → SQLite数据库

模拟模式:
Web界面 → trading_executor → position_manager.simulate_buy/sell() → 内存数据库
(跳过QMT接口,资金从SIMULATION_BALANCE扣除/增加)
```

**关键点**:
- 内存数据库存储高频更新数据(价格、市值、盈亏比例)
- SQLite持久化关键状态(开仓日期、止盈触发标记、最高价)
- 修改内存数据后必须调用 `_increment_data_version()` 触发前端更新

### 模块职责

```
config.py              # 集中配置管理(所有魔法数字都在这里)
logger.py              # 统一日志管理
db_migrate.py          # 数据库 schema 迁移(幂等补列/迁移前备份/测试库守卫/账号发现) ⭐
settlement_db.py       # 交割单数据落库(持仓快照/每日净值/运行事件/成交统一写入口) ⭐
main.py                # 系统启动入口和线程管理
thread_monitor.py      # 线程健康监控与自愈（无人值守核心）⭐
data_manager.py        # 历史数据获取(xtdata接口)
indicator_calculator.py # 技术指标计算
position_manager.py    # 持仓管理核心(内存+SQLite双层)⭐
trading_executor.py    # 交易执行器(模拟/实盘下单入口，实盘通道由 position_manager 工厂选择)
strategy.py            # 交易策略逻辑⭐
web_server.py          # RESTful API服务(Flask)
easy_qmt_trader.py     # QMT交易API封装 (xttrader 直连)
qmt-trader/            # 大QMT 降级交易通道
  _qmt_trader_base.py  #   IPC/RPC 共享件 (列名/Fake对象/纯逻辑)
  qmt_rpc_trader.py    #   大QMT RPC 适配器 (Redis/ZMQ RPC 驱动大QMT)  [v3.7.0]
  qmt_ipc_trader.py    #   大QMT 文件IPC 适配器 (JSON文件驱动大QMT)
  qmt_trade_executor.py #   大QMT executor 脚本 (模型交易策略入口)
  qmt_trade_client.py  #   策略端客户端库
premarket_sync.py      # 盘前同步与初始化(每天9:25重新初始化xtquant)
config_manager.py      # 配置持久化管理
sell_monitor.py        # 卖出委托单超时监控与撤单⭐
grid_trading_manager.py # 网格交易会话管理(独立线程)
grid_database.py       # 网格交易数据持久化(SQLite)
grid_validation.py     # 网格交易参数校验
autobuy/               # 自动买入模块(独立进程，候选池筛选→Web买入API)
xtquant_manager/       # XtQuantManager HTTP网关(多账户管理，可选)
xtquant_manager/stop_profit.py  # 网关模式动态止盈止损(后台线程，复用 position_manager 算法)
web2.0/                # Vue3+Vite+TS+PWA 新版Web界面
test/test_xqm_flask_compat.py  # 网关Flask兼容端点测试(21用例,字段映射/账号隔离/SQLite注入)
```

### 线程架构

| 线程 | 启动位置 | 职责 | 频率 | 关键配置 |
|------|---------|------|------|---------|
| 线程监控 | `thread_monitor.start()` | 检测线程崩溃并自动重启 | 60秒 | `ENABLE_THREAD_MONITOR` |
| 数据更新 | `data_manager.start_data_update_thread()` | 更新股票池行情 | 60秒 | - |
| 持仓监控 | `position_manager.start_position_monitor_thread()` | 同步实盘持仓、更新价格、检测止盈止损 | 3秒 | `MONITOR_LOOP_INTERVAL` |
| 策略执行 | `strategy.start_strategy_thread()` | 获取非网格信号、执行交易 | 5秒 | `ENABLE_AUTO_OPERATION` + `ENABLE_AUTO_TRADING` |
| 网格交易 | `grid_trading_manager` 内部线程 | 网格信号检测与买卖执行 | 5秒 | `ENABLE_AUTO_OPERATION` + `ENABLE_GRID_TRADING` + `grid_trading_sessions.enabled` |
| 卖出监控 | `sell_monitor` 单例线程 | 委托单超时撤单 | 2秒 | `ENABLE_SELL_MONITOR` |
| 定时同步 | `position_manager.start_sync_thread()` | 内存→SQLite同步 | 15秒 | `POSITION_SYNC_INTERVAL` |
| Web服务 | `web_server.start_web_server()` | RESTful API | 持续 | - |
| 心跳日志 | `start_heartbeat_logger()` | 定期输出系统运行状态 | 1800秒 | `ENABLE_HEARTBEAT_LOG` |
| 盘前同步 | `premarket_sync.start_premarket_sync_scheduler()` | 每天9:25重新初始化xtquant | 每日9:25 | `ENABLE_PREMARKET_XTQUANT_REINIT` |

## 关键配置

### 功能开关 (config.py)

```python
# 核心开关
ENABLE_SIMULATION_MODE = True   # True=模拟, False=实盘 ⚠️
ENABLE_AUTO_OPERATION = False   # 全局自动操作总开关 ⚠️
ENABLE_AUTO_TRADING = False     # 非网格自动策略执行开关
ENABLE_DYNAMIC_STOP_PROFIT = True  # 止盈止损功能
ENABLE_GRID_TRADING = True      # 网格交易功能
ENABLE_PAUSE_GRID_AFTER_TAKE_PROFIT_FULL = True  # 全仓止盈/止损成交后暂停同股网格会话
ENABLE_MACD_SELL = False     # MACD技术指标卖出开关（False=仅记录信号不实盘卖出，2026-08-19修复price_type后新增）
ENABLE_THREAD_MONITOR = True    # 线程健康监控（无人值守必需）⭐
ENABLE_SELL_MONITOR = True      # 卖出委托单超时监控
ENABLE_XTQUANT_MANAGER = False  # XtQuantManager HTTP网关（多账户时开启）
DEBUG = False                   # 调试模式
```

### MACD 技术指标信号的时效语义 ⏱️

`check_buy_signal()` / `check_sell_signal()`（[indicator_calculator.py](indicator_calculator.py)）基于
**最近两根已收盘日线**判定「MACD 金叉/死叉 + 均线多头/空头排列」，存在**固有 T+1 延迟**：

- 当日日线要到 `HISTORY_TODAY_DAILY_AVAILABLE_AFTER`（默认 15:30）之后才入库
  （`data_manager._get_completed_history_end_date()` 保证不用盘中未定型数据）
- 但数据更新线程与策略线程都只在 `is_trade_time()` 内运行（A股 15:00 收盘）
- **结论**：T 日收盘产生的死叉，实际在 **T+1 开盘后**才被检测并执行。这是日线策略的
  正常行为，不是缺陷；但开启 `ENABLE_MACD_SELL=True` 前必须知悉此延迟

**信号去重与开关语义**（2026-08-20 修复）:
- `processed_signals` **仅作用于 MACD 技术指标信号**（`check_buy_signal`/`check_sell_signal`），
  按 `buy_/sell_{code}_{YYYYMMDD}` 去重，每股每日各最多执行一次；由
  `_rollover_signal_cache_if_new_day()` 在**跨交易日时自动清空**（无人值守长跑防内存增长）
- ⚠️ **止盈/止损/补仓/网格不受 `processed_signals` 约束**，它们走
  `position_manager.latest_signals` 队列 + `mark_signal_processed()`（仅出队、不写日级标记），
  基于**实时现价**每 3 秒重新检测。因此同一只股票**同一天内可以先止盈、后止损**——
  [position_manager.py](position_manager.py) 中 `stop_loss_1`（首次止盈后回落触发止损）
  正是为该场景设计的分支
- MACD 之所以按日去重：其信号源是**已收盘日线**柱的符号翻转，盘中不变；不去重会导致
  同一个死叉被每 10 秒重复执行
- `ENABLE_MACD_SELL=False` 或 `ENABLE_AUTO_TRADING=False` 期间，信号只写入独立的
  `macd_sell_notified` 降噪集合，**不写 `processed_signals`** —— 因此盘中把开关改为 True
  后，当日信号**无需重启进程**即可立即生效
- MACD 卖出使用 `position['available']`（可用持仓）下单，与止盈止损口径一致，
  避免 T+1 冻结股份触发 QMT 拒单

**⚠️ 实盘交易前必须检查**:
1. `ENABLE_SIMULATION_MODE = False` (切换到实盘)
2. `ENABLE_AUTO_OPERATION = True` (打开全局自动操作总开关)
3. 按需打开分开关：`ENABLE_AUTO_TRADING=True` 和/或 `ENABLE_GRID_TRADING=True`
4. QMT客户端已启动并登录
5. `account_config.json` 配置正确

### 无人值守运行配置 ⭐

```python
# 线程监控
ENABLE_THREAD_MONITOR = True      # 启用线程自愈
THREAD_CHECK_INTERVAL = 60        # 检查间隔(秒)
THREAD_RESTART_COOLDOWN = 60      # 重启冷却时间(秒)

# 持仓监控优化
MONITOR_LOOP_INTERVAL = 3         # 监控循环间隔(秒)
MONITOR_CALL_TIMEOUT = 8.0        # API调用超时(秒)
MONITOR_NON_TRADE_SLEEP = 60      # 非交易时段休眠(秒)

# 性能优化
QMT_POSITION_QUERY_INTERVAL = 10.0  # QMT持仓查询间隔(秒)
POSITION_SYNC_INTERVAL = 15.0       # SQLite同步间隔(秒)
```

### 止盈止损配置

```python
STOP_LOSS_RATIO = -0.075  # 止损比例: 成本价下跌7.5%
INITIAL_TAKE_PROFIT_RATIO = 0.06  # 首次止盈: 盈利6%
INITIAL_TAKE_PROFIT_RATIO_PERCENTAGE = 0.6  # 首次止盈卖出60%

# 动态止盈 (最高盈利比例, 止盈位系数)
DYNAMIC_TAKE_PROFIT = [
    (0.05, 0.96),  # 最高浮盈5%时,止盈位=最高价*96%
    (0.10, 0.93),
    (0.15, 0.90),
    (0.20, 0.87),
    (0.30, 0.85),
]

# 动态信号保活 (防止瞬时止盈信号在被策略线程消费前丢失)
# 监控线程 3 秒检测一次，策略线程单只股票消费周期约 10+持仓数+股票池数 秒；
# 首次止盈是"跨过即触发"的瞬时信号，价格回踩会让下一轮检测返回 None。
# 开启后已入队未消费的信号在窗口内不被删除；执行前再按 MAX_AGE 做时效兜底，
# 避免以过旧的价格快照下单。
ENABLE_DYNAMIC_SIGNAL_KEEPALIVE = True   # 信号保活开关
DYNAMIC_SIGNAL_KEEPALIVE_SECONDS = 90    # 保活窗口(秒)
DYNAMIC_SIGNAL_MAX_AGE_SECONDS = 120     # 执行前信号最大年龄(秒)，超过判定过期
```

## 数据库表结构

### positions (持仓表)

**数据来源分类**:

| 字段 | 数据来源 | 更新时机 |
|------|---------|---------|
| `stock_code`, `volume`, `available`, `cost_price` | QMT实盘 `qmt_trader.position()` | 每10秒同步一次 |
| `current_price` | `data_manager.get_latest_data()` | 实时更新 |
| `market_value`, `profit_ratio` | 计算得出 | 价格更新时重新计算 |
| `open_date`, `profit_triggered`, `highest_price`, `stop_loss_price`, `stop_profit_enabled` | 持久化字段 | 策略状态变化或成交回报确认后同步到SQLite；`stop_profit_enabled` 由 Web 开关即时写入 |

**关键字段说明**:
- `profit_triggered`: 是否已完成首次止盈(卖出60%)成交确认,影响后续动态止盈逻辑
- `highest_price`: 持仓期间最高价,用于计算动态止盈位
- `stop_loss_price`: 止损价格,低于此价格触发止损

### trade_records (交易记录表)

记录所有买卖交易,包含:
- `stock_code`, `trade_type` (BUY/SELL), `price`, `volume`
- `trade_id`: 订单ID (实盘为QMT返回的order_id, 模拟为 `SIM{timestamp}{counter}`)
- `strategy`: 策略标识 (`simu`/`auto_partial`/`auto_full`/`stop_loss`/`grid`/`manual`/`M_real`/`M_simu`/`manual_real`/`manual_simu`/`external`/`default`/`add_position`/`reorder_take_profit_half`/`reorder_take_profit_full`/`reorder_stop_loss`)
  - Web 显示标签映射需**三处同步**：[web_server.py](web_server.py) `strategy_labels`（服务端下发 `strategy_label`，web2.0 Flask 直连模式优先取此值）、[web1.0/script.js](web1.0/script.js) `LOG_STRATEGY_LABELS`（只认原始 `strategy`）、[web2.0/src/components/OrderLog.vue](web2.0/src/components/OrderLog.vue) `strategyLabels`（网关模式兜底，因网关不下发 `strategy_label`）
  - 手动买卖：`M_real`=手买 / `M_simu`=模买 / `manual_real`=手卖 / `manual_simu`=模卖
  - `reorder_*` 由 `position_manager._reorder_after_cancel()` 以 `f"reorder_{signal_type}"` **动态拼接**产生（委托超时撤单后自动重挂）。新增卖出信号类型时，这三处标签表也要同步补 `reorder_` 前缀的键，否则前端会回退显示英文原始值

## 交割单数据管道 ⭐

归因所需的一切必须在**成交当下**落库，导出退化为纯 SELECT。相关模块见
[db_migrate.py](db_migrate.py) 与 [settlement_db.py](settlement_db.py)。

**新增表**（均为幂等 `CREATE TABLE IF NOT EXISTS`）:
`position_snapshot`（每交易日 09:25 open / 15:05 close 全量持仓）、
`account_equity_daily`（每日净值 + 恒等式校验 + 跳变告警）、
`run_events`（结构化事件）、`trade_records_sim`（模拟成交独立表）。

**trade_records 扩展列**: `account` / `deal_time` / `deal_time_str` / `time_source` /
`order_id` / `fills` / `strategy_label` / `is_simulation` / `commission_source` /
`row_status` 等 17 列。

**核心约定**:
- 成交写入统一走 `settlement_db.record_trade()`，用 `INSERT OR IGNORE` + 唯一索引
  `ux_trade_records_deal` 做**原子**幂等。历史上一笔成交被写两遍，正是因为判重是
  「先 SELECT 再 INSERT」且当时没有唯一索引
- `time_source` 取值：`exchange` / `local_fallback` / `reconcile_backfill` / `broker`。
  **取不到交易所成交时间时如实标 `local_fallback`，禁止用 `now()` 冒充**
- 唯一索引必须写成 `(COALESCE(account,''), trade_id, stock_code, trade_time)`：
  SQLite 唯一索引中 NULL 互不相等，历史行 `account` 全为 NULL 时索引会形同虚设
- 网格路径写入的 `trade_id` 是 `str(order_id)` 而非成交号，`order_id` 跨股跨日复用，
  所以索引**必须带 `stock_code`**
- 模拟成交落 `trade_records_sim`，绝不与实盘同表
- **成交流水对账兜底**：`trading_executor.reconcile_missing_trades()` 以当日成交查询为准补写
  缺失流水，挂在持仓同步之后（首次、任何持仓数量变化及定期核对；周期集中在 `TRADE_RECONCILE_INTERVAL_SECONDS`）。IPC 模型交易端独立采集全账户成交，不依赖本机在途订单；必须同步部署新版执行器。它兜住两类
  长期缺口：外部成交（QMT 客户端策略单/手工单，回调不达时无人记账）与推送失效期间的分笔
  成交。判重按委托逐层收敛（已入库成交量合计 ≥ 成交合计 → 整单跳过；否则按「价+量」多重集
  抵扣），幂等。**成交时间解析不出来时必须标 `reconcile_backfill`**，不能让补记时刻冒充
  交易所成交时间

**上线顺序（不可颠倒）**:
```bash
# 1. 停止 miniQMT，确认无残留 python 进程
tasklist | findstr python
# 2. 预演（只读，不会写库）
python scripts/migrate_settlement.py --accounts all --dry-run
# 3. 正式迁移（自动备份到 data/backup/migrations/）
python scripts/migrate_settlement.py --accounts all
# 4. 重启，确认日志出现「启动收盘快照线程」
```
⚠️ **迁移未跑就部署新代码**：`record_trade()` 会自动降级为旧列写入（成交不丢，
但归因字段缺失）并在日志告警。反之，**占位流水未清理就建唯一索引会直接 IntegrityError**。

**导出**:
```bash
python scripts/export_settlement.py --start 2026-09-14 --end 2026-10-10 --accounts all --out export/
```
只读、不依赖 `logs/*.log`；禁止在导出时剔除任何股票；`positions_begin` 无快照时
**报错退出，不许用 0 填充**。合并规则 `merge_deals()` 是全项目单点实现（10 秒窗口、不跨日界）。

**历史回填**（把改造前的存量行补齐归因字段）:
```bash
python scripts/backfill_trade_records.py --accounts all --dry-run   # 先看
python scripts/backfill_trade_records.py --accounts all
```
`time_source` 一律标 `local_fallback` —— **绝不伪装 `exchange`**；手续费来源按证据判定
（`amount×0.0003` 可证实是旧版写死的估算会被重算；能被 `commission_rate` 列还原出来的
同样是本系统写的估算，费率校准后会按新费率重算；来源不明的标 `unknown` 且不动）。

**手续费估算** —— QMT 的 `XtTrade` 没有手续费字段，成交回报拿到的恒为 0。
`settlement_db.estimate_trade_cost()` 是**全项目唯一实现**（实盘落库兜底 / 模拟成交 /
历史回填三条路径共用），在 `record_trade()` 内对 `commission` 为 0/None 的行自动兜底
并标 `commission_source='estimated'`。费率见 [config.py](config.py)：

| 配置项 | 值 | 说明 |
|--------|----|------|
| `SETTLEMENT_COMMISSION_RATE` | 0.0001 | 佣金万分之一，双边 |
| `SETTLEMENT_STAMP_DUTY_RATE` | 0.0005 | 印花税，仅卖出 |
| `SETTLEMENT_COMMISSION_MIN_FEE` | 0.0 | 最低佣金，**实测未生效**故置 0 |
| `SETTLEMENT_TRANSFER_FEE_RATE` | 0.0 | 过户费，**实测未收**故置 0 |

⚠️ 这四个值由 2026-09 实盘资金流反推校准（五个交易日残差 ≤ 0.04 元），**不是通用 A 股费率**。
改动前必须跑 `test/test_commission_estimate.py` 的 `TestRealWorldFeeRegression` 重新校准 ——
它用真实扣费数据把费率钉死，改错会立刻失败。

**券商对账单导入**（历史成交时间的**唯一**来源 —— xttrader 没有历史成交查询接口）:
```bash
python scripts/import_broker_statement.py --dir "<对账单目录>" --dry-run
python scripts/import_broker_statement.py --dir "<对账单目录>"
```
对账单为 **GBK** 编码。匹配按三级优先级：① 成交编号 == `trade_id`
② 订单编号 == `trade_id` **且代码相同**（order_id 会跨股跨日复用，必须消歧）
③ 代码+方向+价量相同且时间邻近（默认 60 秒）。
回填 `time_source='broker'`；**对账单手续费为 0 时不覆盖本地估算**（0.00 通常表示该字段未导出）。
`broker_deals` / `broker_orders` 留存原始对账数据供审计。

## 无人值守运行 ⭐

系统支持长期持续运行,通过线程健康监控实现自动恢复。详见 [在线文档 · 无人值守运行](docs/site/miniqmt/unattended.md)

### 线程自愈机制

**关键实现** ([thread_monitor.py](thread_monitor.py)):

```python
from thread_monitor import get_thread_monitor

# 在main.py中启动线程监控
if config.ENABLE_THREAD_MONITOR:
    thread_monitor = get_thread_monitor()

    # ⚠️ 必须使用lambda获取最新对象引用
    thread_monitor.register_thread(
        "持仓监控",
        lambda: position_manager.monitor_thread,  # ✅ 正确: lambda
        position_manager.start_position_monitor_thread
    )

    thread_monitor.start()
```

**❌ 常见错误**:
```python
# 错误: 直接传递线程对象,重启后对象引用会变化
monitor.register_thread(
    "持仓监控",
    position_manager.monitor_thread,  # ❌ 错误: 直接传递对象
    restart_func
)
```

**工作原理**:
- 每60秒检查一次线程存活状态
- 检测到崩溃立即重启,60秒冷却时间防止重启风暴
- 完整的重启历史记录

### 优雅关闭流程

系统退出时的正确关闭顺序(在 [main.py](main.py) 的 `cleanup()` 函数中实现):

```
1. Web服务器 → 停止接收新请求
2. 线程监控器 → 停止监控循环,避免误触发重启
3. 业务线程 → 停止数据更新、持仓监控、策略执行
4. 核心模块 → 按依赖顺序关闭(策略→执行器→数据管理器/数据库)
```

**重要**: 每个关闭步骤都有独立的异常处理,确保单个步骤失败不影响其他资源清理。

### 超时保护

持仓监控线程中的API调用有超时保护（当前默认 8 秒）:

```python
try:
    future.result(timeout=config.MONITOR_CALL_TIMEOUT)  # 默认8秒
except TimeoutError:
    logger.warning("API调用超时,跳过本次更新")
    # 继续执行,不阻塞循环
```

### 非交易时段优化

```python
# 非交易时段立即跳过,避免无效API调用
if not config.is_trade_time():
    logger.debug(f"非交易时间(第{loop_count}次循环), 休眠60秒")
    time.sleep(60)
    continue
```

**效果**: 非交易时段CPU占用从~30%降至<2%

## 开发规范

### 1. 配置参数 - 严禁硬编码

```python
# ❌ 错误: 硬编码魔法数字
if profit_ratio > 0.06:
    ...

# ✅ 正确: 使用配置
if profit_ratio > config.INITIAL_TAKE_PROFIT_RATIO:
    ...
```

### 运行数据维护（v3.9.6）

- `runtime_retention.py` 负责 SQLite 一致性备份和回归/测试产物的有限保留；源库备份成功校验后才淘汰旧备份。
- `maintenance.py` 对过期运行事件先归档校验再删除，清理模拟成交及失败/模拟买入尝试；成功实盘买入历史继续保留以保护永久防重。
- `scripts/cleanup_runtime_artifacts.py` 默认预览；执行前核对清单，需要数据库维护时先用 `--snapshots` 创建一致性备份。
- 全部参数集中在 `config.py`；完整规则、归档位置及操作命令见[无人值守运行](docs/site/miniqmt/unattended.md#runtime-retention)。

### 2. 日志级别与交易日志术语

- `logger.debug()` - 详细调试信息(变量值、执行路径)
- `logger.info()` - 关键流程节点(系统启动、交易执行)
- `logger.warning()` - 异常但可恢复(数据缺失、连接超时)
- `logger.error()` - 严重错误(模块初始化失败、数据库错误)

#### 交易日志 ID 术语表 ⭐ 严禁混用

对齐 QMT 官方 [xtquant/xttype.py](xtquant/xttype.py) 的字段定义。统一前 `order_id` 曾有
**5 种叫法**（订单号/委托号/订单编号/`order_id=`/`trade_id=`），且 `order_sysid` 被叫成
「系统订单号」与「订单号」撞车 —— 两者在同一行日志里并排出现过。

| 变量 | 日志写法 | 说明 |
|------|---------|------|
| `seq` | `请求序号=` | 异步下单的本地临时凭据，回调前使用 |
| `order_id` | **`委托号=`** | 全链路主键，贯穿下单→回调→成交→落库 ⭐ |
| `order_sysid` | `柜台编号=` | 交易所/柜台侧编号 |
| `traded_id` | `成交编号=` | 真实成交号(20位) |
| `trade_records.trade_id` | `流水号=` | 落库主键，值可能是占位/委托号/成交编号 |

> ⚠️ **网格路径下「流水号」== 「委托号」是设计而非 Bug**：
> `grid_trading_manager.handle_deal_callback` 写库时用的是 `trade_id=str(order_id)`。

**写新日志时必须遵守**:
- 字段一律用 `key=value`（不用 `key: value`）
- 方向用 `config.TRADE_SIDE_LABELS`（BUY→买入），状态用 `config.ORDER_STATUS_LABELS`
  并带原码，如 `委托状态=已报(50)`
- **价格必须标语义**：`委托价=`(滑点后报价) / `成交价=` / `触发价=` / `档位价=` / `均价=`
  —— 同一笔交易这几个数字并不相同(如 68.96 / 68.97 / 69.09)，只写「价格」会误导
- `[网格]` / `[网格库]` / `[网格-策略]` 是模块标记；**info/warning/error 的正文不得带内部
  函数名前缀**（`[GRID] execute_grid_trade:` 这类曾有 155 条，且出现过前缀与所在函数不符）；
  `debug` 级可保留函数名以便排障
- **不要动** `df['订单编号']` 等 DataFrame 列名、`['order_id','m_strOrderID','订单编号']`
  这类字段名探测列表 —— 它们是数据结构不是文案
- 正文中**不要出现 ` - `**（空格-连字符-空格），会污染下游日志解析的字段边界

### 3. 异常处理 - 所有外部API调用必须包裹

```python
try:
    result = qmt_trader.order_stock(...)
    logger.info(f"下单成功: {result}")
except Exception as e:
    logger.error(f"下单失败: {str(e)}")
    return None
```

### 4. 线程安全 - 使用锁保护共享数据

```python
with self.signal_lock:
    self.latest_signals[stock_code] = signal_info
```

### 5. 数据库操作 - 使用参数化查询

```python
# ✅ 正确: 参数化查询
cursor.execute("SELECT * FROM positions WHERE stock_code=?", (stock_code,))

# ❌ 错误: 字符串拼接(SQL注入风险)
cursor.execute(f"SELECT * FROM positions WHERE stock_code='{stock_code}'")
```

### 6. 数据版本更新 - 修改内存数据后必须调用

```python
def simulate_buy_position(self, ...):
    # ... 执行模拟买入逻辑 ...
    self._increment_data_version()  # ⚠️ 必须调用,否则前端不更新
```

## 常见问题与解决方案

### 1. 止盈止损信号重复执行

**原因**: 信号验证失败或未正确标记为已处理

**解决**:
- 检查 `validate_trading_signal()` 和 `mark_signal_processed()` 调用链
- 查看日志中的信号验证详情
- 确认信号有效期过滤正常工作：信号入队时写入 `latest_signals[stock_code]['timestamp']`，`get_pending_signals()` 会过滤超过 300 秒的过期信号

### 2. 模拟交易持仓不更新

**原因**: 未触发数据版本号更新

**解决**:
```python
def simulate_buy_position(self, ...):
    # ... 执行模拟买入逻辑 ...
    self._increment_data_version()  # 必须调用
```

### 3. QMT连接断开

**检查**:
```python
# 检查连接状态
position_manager.qmt_trader.xt_trader.is_connected()

# 重新连接
position_manager.qmt_trader.connect()

# 检查路径配置
# config.py中的QMT_PATH是否正确
```

### 4. 持仓监控线程未运行

**排查**:
```python
# 1. 检查配置
config.ENABLE_POSITION_MONITOR  # 应为True

# 2. 检查线程状态
import threading
print(threading.enumerate())

# 3. 查看日志
# 搜索 "启动持仓监控线程" 或 "持仓监控线程异常"
```

### 5. 线程监控器未自动重启线程

**原因**: 使用了错误的线程注册方式

**正确做法**:
```python
# ❌ 错误: 直接传递线程对象
monitor.register_thread(
    "持仓监控",
    position_manager.monitor_thread,  # 重启后对象引用会变化
    restart_func
)

# ✅ 正确: 使用lambda获取最新对象
monitor.register_thread(
    "持仓监控",
    lambda: position_manager.monitor_thread,  # 每次获取最新引用
    restart_func
)
```

### 6. 系统退出时出现数据库错误

**原因**: 关闭顺序不正确,Web服务器在数据库关闭后仍在处理请求

**解决**: 确保 [main.py](main.py) 中的 `cleanup()` 函数按正确顺序关闭

**验证**: 退出系统时查看日志,应该看到有序的关闭步骤,无ERROR日志

### 7. 外部成交后系统卡死 / 重连线程僵住

**原因**: 在 QMT 回调线程内反向调用 QMT 同步接口(如 `qmt_trader.position()`),与回调线程互等死锁

**约束**（修改成交回调链路时必须遵守）:
- 外部成交（QMT 客户端手工下单等本机未发的委托）走 `_record_external_trade_after_callback()`，**只置零 `last_position_update_time`** 让下轮监控自己同步，绝不在回调里请求持仓快刷
- `_confirm_filled_order()` 仅在 `matched_key or order_info` 为真（确实匹配到本机委托）时才调 `_request_immediate_position_refresh()`
- 回调链路上写流水时用 `data_manager.get_stock_name(stock_code, allow_qmt_lookup=False)` 关闭 QMT 持仓回查

**相关保护**: `easy_qmt_trader._stop_trader_with_timeout()` 把 `xt_trader.stop()` 放进 daemon 线程并按 `config.QMT_STOP_TIMEOUT`(默认5秒)超时放弃，避免底层 stop 卡死拖垮重连


## Web API端点

### 核心端点

**系统状态**:
- `GET /api/status` - 获取系统运行状态
- `GET /api/connection/status` - 检查QMT连接状态

**持仓管理**:
- `GET /api/positions` - 获取所有持仓
- `GET /api/positions-all` - 获取全部持仓详情
- `GET /api/sse` - SSE实时推送数据

**交易操作**:
- `POST /api/actions/execute_buy` - 手动买入或带 `automatic_source` 的统一自动买入校验
- `GET /api/autobuy/requests/<request_id>` - 当前账号请求回执与只读核对；`GET /api/status` 发布 `capabilities.autobuy_protocol`
- `POST /api/holdings/update` - 更新持仓参数（止盈标记/最高价/止损价）
- `POST /api/holdings/stop_profit` - 设置个股「动态止盈止损」开关（参数: stock_code, enabled）

**网格交易**:
- `POST /api/grid/start` - 启动网格会话
- `POST /api/grid/stop/<session_id>` - 停止指定网格会话
- `GET /api/grid/sessions` - 获取所有网格会话（网关模式只读兼容）
- `GET /api/grid/trades/<session_id>` - 获取网格成交记录
- `GET /api/grid/ledger/<session_id>` - 获取网格真实账本详情（批次、LIFO配对、盈亏汇总）
- `GET /api/grid/status/<stock_code>` - 获取指定股票网格状态

**配置管理**:
- `GET /api/config` - 获取系统配置
- `POST /api/config/save` - 保存配置参数

## QMT API集成

### xtdata (行情接口)

```python
import xtquant.xtdata as xt

# 连接行情服务
xt.connect()

# 获取历史数据
xt.get_market_data(
    field_list=['open', 'high', 'low', 'close', 'volume'],
    stock_list=['000001.SZ'],
    period='1d',
    start_time='20230101',
    end_time='20231231'
)

# 获取实时Tick
xt.get_full_tick(['000001.SZ'])
```

### xttrader (交易接口)

```python
from xtquant.xttrader import XtQuantTrader
from xtquant.xttype import StockAccount

# 创建交易对象
xt_trader = XtQuantTrader(path, session_id)
xt_trader.start()

# 连接账户
acc = StockAccount(account_id, account_type)
xt_trader.connect()

# 下单
xt_trader.order_stock(
    acc,
    stock_code,
    order_type,  # 23=限价买入, 24=限价卖出
    order_volume,
    order_price
)

# 查询持仓
xt_trader.query_stock_positions(acc)

# 查询资产
xt_trader.query_stock_asset(acc)
```

## 调试技巧

### 启用详细日志
```python
# config.py
DEBUG = True
LOG_LEVEL = "DEBUG"
```

### 测试模拟交易
```python
# config.py
ENABLE_SIMULATION_MODE = True
DEBUG_SIMU_STOCK_DATA = True  # 绕过交易时间限制
```

### 监控关键数据
```python
# 查看内存持仓
position_manager.get_all_positions()

# 查看待执行信号
position_manager.get_pending_signals()

# 检查账户信息
position_manager.get_account_info()

# 查看信号队列
position_manager.latest_signals

# 查看线程监控状态
thread_monitor.get_status()
```

## 测试框架架构

测试代码位于 [test/](test/) 目录，使用标准 `unittest`。当前回归配置见 [test/integration_test_config.json](test/integration_test_config.json)，包含 40 个测试组（含 `fast` 快速子集和 `xqm_ipc` 网关接入组）。

### 测试基础设施

- **[test/test_base.py](test/test_base.py)**: `TestBase` 基类，提供测试DB创建、持仓 fixture、线程断言、条件等待等工具方法
- **[test/test_mocks.py](test/test_mocks.py)**: `MockQmtTrader` 完整模拟 QMT API（连接、持仓查询、下单），无需真实 QMT 环境即可运行测试
- **[test/test_utils.py](test/test_utils.py)**: 通用测试辅助函数

### 测试分组

| 组名 | 优先级 | 内容 |
|------|--------|------|
| `autobuy` | high | 候选池/尾盘筛选、来源协议、防重、控制台和常驻恢复 |
| `system_integration` | critical | 系统集成、无人值守、线程监控 |
| `stop_profit` | high | 动态止盈止损策略（9个模块） |
| `grid_signal` | high | 网格信号检测与价格追踪 |
| `grid_session` | high | 网格会话生命周期管理 |
| `grid_trade` | high | 网格买卖执行与资金管理 |
| `grid_mece_regression` | critical | 网格状态机、并发预占、委托回调、真实账本、重启恢复边界 |
| `grid_exit` | high | 网格退出条件检测 |
| `grid_comprehensive` | high | 网格综合端到端场景 |
| `grid_validation` | medium | 参数校验与边界情况 |
| `grid_bugfix_c1` | critical | BUG-C1修复验证（冷却防重单、DESIGN-4设计约束） |
| `grid_bug_regression` | high | 4个已修复Bug的回归验证 |
| `order_rejection` | critical | QMT拒单保护与卖出冷却缩短 |
| `grid_qa_fixes` | high | MECE审查6个修复的验证 |
| `grid_max_investment_safety` | critical | max_investment三重防护验证 |
| `core_metrics` | high | 网格利润计算与风险分级 |
| `trader_callback` | critical | 卖出委托Callback兜底机制 |
| `web_api` | critical | RESTful API功能测试（含Bug修复回归） |
| `multi_account_isolation` | critical | 多账号配置/数据目录/端口隔离 |
| `launcher_deployment` | high | 总控制台环境检查/配置校验 |
| `db_thread_safety` | critical | 数据库线程安全、Web缓存及运行数据保留验证 |
| `sellability` | critical | 可卖数量、持仓受限状态与各交易通道安全门控 |
| `dual_layer_storage` | critical | 内存+SQLite双层存储一致性 |
| `xtdata_data_source` | high | xtdata动态订阅与fallback路径 |
| `indicator_calculator` | high | 技术指标计算器全方法验证 |
| `grid_qa_gap_supplement` | critical | QA缺口补充（信号优先级/最小卖出/position_snapshot降级） |
| `grid_full_range_coverage` | critical | 全网格区间覆盖（114个用例，A-K 11个套件） |
| `grid_true_pnl` | critical | 网格 True P&L / LIFO 真实盈亏验证 |
| `grid_simulation` | high | 价格模拟测试（30个用例） |
| `xqm_ipc` | critical | 网关文件 IPC、持久防重、真实 HTTP 与主程序记账闭环 |
| `qmt_ipc_fallback` | high | 大QMT文件IPC降级通道（客户端/执行器/集成） |
| `qmt_rpc` | high | 大QMT RPC 交易后端（契约兼容、只读门禁、回调/委托映射） |
| `simulation_trading_e2e` | critical | 模拟交易模式端到端（核心链路/Web下单/策略四分支/模式切换） |
| `p1_fixes` | high | 重连缓存刷新/QMT自恢复探测/信号保活与时效兜底/超时泄漏可观测 |
| `priority_optimization` | critical | 跨日订单身份、成交终态、迁移审计与资产估值 |
| `executor_cancel_order` | critical | TradingExecutor 撤单通道与委托持仓管理集成 |
| `grid_pause_after_full_exit` | critical | 全仓止盈或止损成交后的同股网格暂停 |
| `positions_cache` | critical | 持仓缓存失效、版本触发与假空窗口防护 |
| `settlement_export` | critical | 交割单、快照、净值、手续费及券商导入导出 |
| `fast` | critical | 快速验证子集（当前配置 64 个模块、1678 次用例执行） |

**测试统计（v2027.1 圣诞版）**：2026-12-25，在隔离模拟副本重新执行原回归器 `--all-with-fast`：**40组、210次模块执行、4836次用例执行全部通过**；唯一覆盖148模块、3226用例，失败/错误/跳过/加载失败均为0。与v3.9.9正式发布的4513次同口径，增加323次；执行次数与唯一数不能相加。详见[圣诞版发布报告](docs/plans/release_v2027.1_report_20261225.md)。

**主分支补丁验收（2026-12-28）**：原生 IPC 查询兼容、关联诊断及联合扫描性能修复后，隔离模拟环境重新执行完整分组及 fast：**40 组、212 次模块执行、4881 次用例执行全部通过；去重覆盖 150 个模块、3271 个用例，失败、错误、跳过和加载失败均为 0**。472 个 Python 源码摘要与受测副本一致；固定样本和分组配置另行比对。见[本轮验收报告](docs/plans/ipc_joint_regression_report_20261228.md)。

**主分支补丁验收（2026-12-31）**：补齐自动买入提交前原因、首次 IPC 报价等待、外部成交采集和清仓库存退出凭据。隔离完整分组及 fast **40组、216次模块执行、4963次用例执行全部通过；唯一覆盖152个模块、3312个测试ID**，失败、错误、跳过及加载失败均为0。最终专项41项、前端92项通过，构建及文档严格构建通过。历史卖出缺原始凭证时仅核销已证实的网格库存并标记盈亏待对账。详情见[修复报告](docs/plans/runtime_repair_report_20261231.md)。

**自动选股行情容错与控制台同步验收（任务日期 2027-01-01）**：仅调整 autobuy 行情链路，新增节点恢复、单采集机历史灾备及只读诊断；完整隔离回归 **40 组、218 次模块执行、5039 次用例执行全部通过；去重 153 模块、3354 测试 ID**，失败、错误、跳过及加载失败为 0。482 个 Python 文件指纹一致，实际 bat 两路只读验证和文档严格构建通过；本机恢复任务需要用户登录，远端及真实交易日连续运行未验收。见[同步验收](docs/plans/autobuy_market_console_publish_report_20270101.md)。

**独立电脑日历冷启动修复验收（2027-01-02）**：无 Token / 无 Tushare 的 Mootdx 0.11.7 组合真实只读验证通过；最终完整隔离回归 **40 组、218 次模块执行、5081 次用例执行全部通过，唯一覆盖 153 模块、3375 个测试 ID**，失败、错误、跳过及加载失败均为 0。483 个 Python 文件指纹一致，保留首轮测试隔离失败记录，见[日历冷启动报告](docs/plans/autobuy_calendar_report_20270102.md)。

### 编写新测试的规范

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

测试运行时自动备份生产DB，测试完成后恢复。使用 `--skip-env-prep` 跳过备份（仅限开发调试）。

## 相关文档

### 在线文档
- [无人值守运行](docs/site/miniqmt/unattended.md) - 线程监控、超时保护、非交易时段优化
- [Web 前端](docs/site/miniqmt/web-frontend.md) - web1.0 / web2.0 双模式
- [自动买入](docs/site/miniqmt/autobuy.md) - 候选池筛选、指数门禁、防重买入
- [网格交易](docs/site/miniqmt/grid-trading.md) - 网格实盘闭环与真实盈亏账本（含固定金额/固定股数交易份额模式，按 MACD DEA 趋势推荐默认）
- [QMT order_id 匹配](docs/site/miniqmt/qmt-order-id-matching.md) - 异步下单 `seq -> order_id` 的实盘行为结论、匹配优先级与 unknown 委托防重复下单

### 配置文件

#### account_config.json (必需)
```json
{
  "account_id": "您的交易账号",
  "account_type": "STOCK",
  "qmt_path": "C:/光大证券金阳光QMT实盘/userdata_mini"
}
```

#### stock_pool.json (可选)
```json
[
  "000001.SZ",
  "600036.SH",
  "920118.BJ"
]
```

股票池支持 `.SH` / `.SZ` / `.BJ` 后缀，也支持裸代码自动补全；发布配置建议显式写后缀。

---

**ALWAYS RESPOND IN SIMPLIFIED CHINESE!!!**
