# miniQMT - 无人值守量化交易系统

<div align="center">

[![Python Version](https://img.shields.io/badge/python-3.8%2B-blue)](https://www.python.org/downloads/)
[![License](https://img.shields.io/badge/license-BSL%201.1-blue)](LICENSE)
[![QMT API](https://img.shields.io/badge/QMT-API-orange)](https://dict.thinktrader.net)

**基于迅投QMT API的智能量化交易系统**

[功能特性](#功能特性) • [快速开始](#快速开始) • [系统架构](#系统架构) • [文档](#文档) • [常见问题](#常见问题)

</div>

---

## 📖 项目简介

**当前版本：v2027.1 · 圣诞版（2026-12-25）**。本版发布此前主分支的自动买入独立额度、OptA2默认配置、缠论独立门禁、联合扫描清洗优化及状态文件故障恢复。完整含fast回归40组、210次模块、4836次用例执行全部通过；唯一覆盖148模块、3226用例。详见[变更日志](CHANGELOG.md#20271---2026-12-25)和[发布验收](docs/plans/release_v2027.1_report_20261225.md)。

**版本与升级**：从v2027.1起使用年度发布编号；版本代号为“圣诞版”，发布日期为2026-12-25。原有120秒信号时效、20秒提交预留及未知委托防重保持不变。父进程修复需按原账号和交易模式重启后生效；旧缠论`off`门禁应先迁移。操作说明见[自动买入](docs/site/miniqmt/autobuy.md#joint-scan-timeout)。

**主分支补丁（2026-12-28）**：大 QMT 执行器升级至 `2026.12.28.1`，补齐订单查询兼容、柜台关联诊断和查询健康状态；联合扫描减少重复复制、数组分配及未使用指标计算。完整回归 4881 次全部通过。大 QMT 脚本须在模型编辑器中替换、保存编译并重启；保留原机当前数据库与在途委托证据，详见[IPC 更新说明](docs/site/miniqmt/qmt-ipc-fallback.md)。

**自动选股行情容错补丁（2027-01-01）**：autobuy 支持 Mootdx 请求后换节点、能力熔断和受限持续恢复，并经本机独立历史服务使用 Tushare 灾备。单 Token 的上游请求在服务内统一限流和缓存；本轮只部署本机，历史恢复不替代盘中板块行情。原交易时效、防重和主程序数据源保持不变。含控制台同步的最终完整回归 40 组、5039 次执行全部通过，去重 3354 个测试 ID。参见[部署与诊断](docs/site/miniqmt/autobuy-data-resilience.md)及[落地验收](docs/plans/autobuy_market_resilience_report_20270101.md)。

miniQMT 是一个专为A股市场设计的**无人值守量化交易系统**,集成了自动化交易策略执行、智能持仓管理、动态止盈止损等功能。系统采用双层存储架构和线程自愈机制,可7x24小时稳定运行。

### 🎯 核心优势

- **🛡️ 无人值守**: 主程序线程健康监控与自愈，自动买入提供持久化启停和可选进程恢复任务
- **🔄 双层存储**: 内存数据库 + SQLite持久化,高性能与数据安全兼顾
- **🎯 信号分离**: 信号检测与执行分离,策略逻辑清晰可控
- **📈 智能止盈止损**: 动态止盈策略,最大化收益同时控制风险
- **🌐 网格交易**: 智能网格策略,自动低吸高抛
- **🤖 自动买入**: 独立进程支持候选池筛选与尾盘板块共振，提供定时预热、持久化防重、有限重试、心跳及恢复控制，复用 Flask 自动买入校验与执行器
- **📡 行情源健康评分**: 内存版行情质量评分,默认启用交易门禁,观测 xtdata/Mootdx 成功率、延迟和新鲜度
- **🧹 数据库维护**: 非交易时段按期限归档与清理历史数据，限制回归备份和已完成测试产物数量；提供默认预览的手动清理入口
- **⚙️ 配置管理**: Web界面动态配置,无需重启系统
- **🔍 卖出监控**: 委托单超时监控与自动撤单
- **🧪 模拟交易**: 完整的模拟交易功能,策略验证零风险
- **🔗 交易通道四选一**: 默认 xttrader 直连，可选 XtQuantManager、文件 IPC 或 RPC；三个可选后端互斥，RPC 默认只读
- **🧾 交割单数据管道**: 归因所需的一切（交易所成交时间、手续费来源、成交编号语义、持仓快照、每日净值）在**成交当下落库**，导出退化为纯 SELECT；支持券商对账单导入回填历史成交时间

---

## ✨ 功能特性

### 交易功能
- ✅ **自动交易执行**: 支持模拟交易和实盘交易
- ✅ **动态止盈止损**: 首次止盈 + 动态止盈双重保护
- ✅ **网格交易**: 智能网格会话管理,自动低吸高抛
- ✅ **网格实盘闭环**: 以成交回报为准的委托确认、对手价下单、涨跌停/停牌防护、启动对账、LIFO 真实盈亏账本
- ✅ **网格账本详情**: Web 前端和 `/api/grid/ledger/<session_id>` 展示买入批次、LIFO 最近优先配对、已实现/未实现盈亏
- ✅ **网格状态口径统一**: Web1.0 悬停卡片使用统一 `pnl_snapshot` 真实盈亏，小数比例统一显示；“中心价偏离”按当前网格中心价相对初始中心价漂移计算
- ✅ **全仓止盈后暂停网格**: `take_profit_full` 成交确认后默认暂停同股网格会话，保留会话与账本，避免清仓后继续发新网格单
- ✅ **北交所股票代码**: 支持 `.BJ` / `BJ.` / 裸 `920xxx` 自动归一，股票池、Web API、交易执行和网关兼容端点一致识别
- ✅ **成交确认后写流水**: 实盘动态止盈止损、补仓和网格委托均以成交确认为准写入 `trade_records`，避免未成交委托伪装成成交
- ✅ **自动买入模块**: 候选池默认 OptA2 评分选股，尾盘支持板块共振、缠论和联合模式；提供独立门禁、最低评分、防重与复盘日志
- ✅ **网格会话清扫**: 独立检测到期与清仓会话，不依赖持仓列表，避免会话清理死角
- ✅ **信号验证机制**: 防止重复执行,确保交易安全
- ✅ **委托单管理**: 卖出委托单超时监控与自动撤单

### 系统功能
- ✅ **线程健康监控**: 自动检测线程崩溃并重启
- ✅ **优雅关闭**: 有序关闭各模块,避免数据丢失
- ✅ **超时保护**: API调用超时保护,防止线程阻塞
- ✅ **非交易时段优化**: 自动降低CPU占用(30% → <2%)
- ✅ **内存数据库并发优化**: 16处加锁保护,确保线程安全
- ✅ **配置动态更新**: Web界面修改配置,无需重启系统
- ✅ **行情源健康评分**: 默认启用交易门禁,通过 `/api/market/health` 查看 xtdata/Tushare/Mootdx 健康状态
- ✅ **Tushare 休市区间兼容**: 历史查询成功但无交易数据时记录为 `no_data`,不累计失败或触发冷却
- ✅ **手续费统一估算**: QMT 回报缺少手续费时按实证费率估算，实盘、模拟和历史回填共用同一实现
- ✅ **数据库维护与日志轮转**: 每日非交易时段清理过期历史表,必要时执行 `VACUUM`,并轮转 `logs/xqm_manager.log`
- ✅ **盘前自动同步**: 每日9:25自动重新初始化xtquant连接
- ✅ **心跳日志**: 每30分钟输出系统健康状态摘要
- ✅ **XtQuantManager**: 可选HTTP网关,支持多账户管理与可观测指标

### 监控功能
- ✅ **Web实时监控**: 账户信息、持仓列表、网格会话实时更新
- ✅ **双版本前端**: web1.0 (Flask 模板) + web2.0 (Vue3 + Vite + TS + PWA)
- ✅ **网关双模式**: web2.0 支持 Flask 直连和 XtQuantManager 网关，两种连接均只读；配置保存、交易和网格启停使用 web1.0
- ✅ **API 统一鉴权**: web1.0 配置 `QMT_API_TOKEN` 后所有 `/api/*`（含 GET/SSE）均需 Token；`WEB_PUBLIC_MODE=true` 可在公网映射时 fail-closed
- ✅ **SSE推送**: Server-Sent Events实时数据推送
- ✅ **配置管理**: Web界面动态修改系统配置
- ✅ **系统诊断**: 内置多个诊断工具,快速定位问题

---

## 🚀 快速开始

### 环境要求

- **Python**: 3.8+ (推荐 3.9)
- **操作系统**: Windows (QMT仅支持Windows)
- **QMT客户端**: 实盘交易需要安装并登录QMT

### 安装步骤

1. **克隆项目**
```bash
git clone https://github.com/your-repo/miniQMT.git
cd miniQMT
```

2. **安装依赖**
```bash
pip install -r utils/requirements.txt

# 验证安装
python utils/check_dependencies.py
```

3. **配置账户** (创建 `account_config.json`)
```json
{
  "account_id": "您的交易账号",
  "account_type": "STOCK",
  "qmt_path": "C:/光大证券金阳光QMT实盘/userdata_mini"
}
```

4. **配置股票池** (可选,创建 `stock_pool.json`)
```json
[
  "000001.SZ",
  "600036.SH",
  "920118.BJ"
]
```

5. **启动系统**
```bash
python main.py
```

6. **访问Web界面**
```
http://localhost:5000          # web1.0 (Flask)，随系统自动启动
```
> web2.0 (Vue3) 需先构建：`cd web2.0 && npm install && npm run build`，可由 Flask / xtquant_manager 托管，或独立部署到 Vercel。

### 一键启动（推荐）

项目提供交互式总控台 `miniqmt.bat`，覆盖环境检查、依赖安装、配置校验、启动/停止、XtQuantManager 网关和自动买入服务管理等：

```bash
miniqmt.bat                       # 打开交互式菜单
python scripts/_launcher.py menu  # 等效命令
```

常用菜单入口：

| 分区 | 选项 | 功能 |
|------|------|------|
| 部署/环境 | `[1]`-`[4]` | 检查环境、安装依赖、校验配置、拉取代码 |
| 交易进程 | `[7]`-`[9]` | 启动所有/指定账号，支持实盘/模拟和 web1.0/web2.0 选择 |
| 停止 | `[a]`-`[c]` | 优雅停止/强制停止账号进程 |
| XtQuantManager | `[d]`-`[i]`、`[x]`-`[z]` | 启停/状态/UI/日志；账号后端配置、IPC 只读诊断、原请求回执 |
| 自动买入 | `[j]`-`[m]`、`[v]`、`[w]` | 实盘/模拟启停；`[w]` 配置尾盘策略、预热、状态、日志及无人值守恢复 |
| 数据源/通道 | `[n]`-`[p]` | Tushare、文件 IPC、XtTrader 通道总控（直连/HTTP 网关/IPC/RPC） |


尾盘共振、缠论与联合任务的缓存预热使用独立 600 秒预算，盘中仍在 14:20 截止；交易扫描保留 120 秒信号有效期与 20 秒提交预留，默认扫描上限 300 秒不代表实际可运行 300 秒。等待预热重试时，控制台保留“等待有限重试”，下次任务显示实际重试时间。修改调度、预算或筛选配置后需重启 autobuy 父进程；仅扫描计算代码更新由后续新建的行情子进程加载。详见[扫描预算与生效方式](docs/site/miniqmt/autobuy.md#joint-scan-timeout)。

自动选股行情诊断在 **[2] → [w] → [f/g/h]**：分别查看行情源状态、只读验证 Mootdx、只读验证历史灾备。也可直接运行：

```powershell
.\miniqmt.bat autobuy-market-status
.\miniqmt.bat autobuy-market-check --fail-first-node --output logs/mootdx_probe.json
.\miniqmt.bat autobuy-market-check --gateway --output logs/history_probe.json
```

`autobuy-history-serve` 前台运行已有本机历史服务；已有 Windows 恢复任务时不要重复启动。历史服务使用独立读取密钥，不使用交易 API Token；完整配置见[单 Token 部署](docs/site/miniqmt/autobuy-data-resilience.md)。

网关 IPC 控制命令（命令行默认预览，停机后才应用配置）：

```powershell
.\miniqmt.bat --version
.\miniqmt.bat xqm-backend --account SIM_ACCOUNT --backend ipc --ipc-root C:\QuantIPC
.\miniqmt.bat xqm-backend --account SIM_ACCOUNT --backend ipc --ipc-root C:\QuantIPC --apply
.\miniqmt.bat xqm-ipc-status --account SIM_ACCOUNT
.\miniqmt.bat xqm-request --account SIM_ACCOUNT --request-id ORIGINAL_REQUEST_ID
```

服务管理页的 [x]/[y]/[z] 分别提供上述三个入口。[p] → [7] 选择 HTTP 网关；账号 backend=ipc 是服务端选择，不同时开启主程序的两个交易通道。
应用配置前停止网关和账号主程序，并在原配置下查询、核对在途/未知请求。诊断和回执命令只读，不发单、不重发。详见 [网关 IPC 部署指南](docs/site/xqm/guides/file-ipc.md)。

也保留旧的 `launcher.bat`（配合 `launcher.ini`）用于直接拉起 `main.py`：

```ini
[Environment]
ENV_TYPE=conda           # conda 或 uv
CONDA_ENV=python39       # conda环境名
WORK_DIR=c:\github-repo\miniQMT
PYTHON_SCRIPT=main.py
```

### ⚠️ 首次运行建议

**强烈建议先使用模拟模式测试**:

1. 确认 `config.py` 中 `ENABLE_SIMULATION_MODE = True`
2. 运行无人值守功能测试: `python test/test_unattended_operation.py`
3. 观察系统运行稳定后,再切换到实盘模式

---

## 🏗️ 系统架构

### 核心设计

```
┌─────────────────────────────────────────────────────────┐
│                    线程监控器 (60秒)                      │
│              检测线程崩溃 → 自动重启                       │
└─────────────────────────────────────────────────────────┘
                            ↓
┌──────────┬──────────┬──────────┬──────────┬──────────┬────────┐
│数据更新  │持仓监控  │策略执行  │网格交易  │卖出监控  │Web服务 │
│ (60秒)  │ (3秒)   │ (5秒)   │ (5秒)   │ (2秒)   │(持续)  │
└──────────┴──────────┴──────────┴──────────┴──────────┴────────┘
     ↓        ↓        ↓        ↓        ↓        ↓
┌─────────────────────────────────────────────────────────┐
│                    核心架构                              │
├─────────────────────────────────────────────────────────┤
│  配置管理 (config_manager) → 配置持久化数据库             │
│  双层存储 (position_manager) → 内存DB + SQLite          │
│  网格交易 (grid_trading_manager) → 网格会话管理          │
│  卖出监控 (sell_monitor) → 委托单超时撤单                │
└─────────────────────────────────────────────────────────┘
```

### 数据流

**实盘模式**:
```
QMT实盘账户 → 持仓同步(10秒) → 内存数据库 → 定时同步(15秒) → SQLite
```

**模拟模式**:
```
Web界面 → 交易执行器 → 内存数据库 (跳过QMT接口)
```

详细架构说明请查看 [ARCHITECTURE.md](ARCHITECTURE.md)

---

## 📊 核心配置

### 功能开关 (config.py)

```python
# 交易模式
ENABLE_SIMULATION_MODE = True   # True=模拟, False=实盘 ⚠️
ENABLE_AUTO_OPERATION = False   # 全局自动操作总开关：关闭时所有自动策略不产生新单 ⚠️
ENABLE_AUTO_TRADING = False     # 允许自动止盈：动态止盈止损自动执行开关（持久化）

# 策略功能
ENABLE_DYNAMIC_STOP_PROFIT = True  # 止盈止损功能
ENABLE_GRID_TRADING = True         # 允许自动网格：网格模块自动执行开关（持久化）
ENABLE_PAUSE_GRID_AFTER_TAKE_PROFIT_FULL = True  # 全仓止盈成交确认后暂停同股网格会话
ENABLE_MACD_SELL = False           # MACD技术指标卖出：False=满足条件仅记录信号不实盘卖出

# 系统功能
ENABLE_THREAD_MONITOR = True    # 线程健康监控（无人值守必需）⭐
ENABLE_SELL_MONITOR = True      # 卖出监控开关
ENABLE_XTQUANT_MANAGER = False  # XtQuantManager HTTP网关（多账户时开启）
DEBUG = False                   # 调试模式
```

交易接口由 `position_manager._create_qmt_trader()` 四选一：默认 `easy_qmt_trader` 直连；也可开启 `ENABLE_XTQUANT_MANAGER`、`ENABLE_QMT_IPC_FALLBACK` 或 `ENABLE_QMT_RPC_FALLBACK`。后三个开关互斥，同时开启会直接抛错；`QMT_RPC_ALLOW_ORDER=False` 时 RPC 通道只读，拒绝真实下单。

### 止盈止损配置

```python
# 止损
STOP_LOSS_RATIO = -0.075  # 成本价下跌7.5%触发止损

# 首次止盈
INITIAL_TAKE_PROFIT_RATIO = 0.06  # 盈利6%触发
INITIAL_TAKE_PROFIT_RATIO_PERCENTAGE = 0.6  # 卖出60%

# 动态止盈
DYNAMIC_TAKE_PROFIT = [
    (0.05, 0.96),  # 最高浮盈5%时,止盈位=最高价*96%
    (0.10, 0.93),  # 最高浮盈10%时,止盈位=最高价*93%
    (0.15, 0.90),
    (0.20, 0.87),
    (0.30, 0.85),
]
```

### 网格交易配置

```python
ENABLE_GRID_TRADING = True                   # 网格交易功能开关（默认已启用）
grid_trading_sessions.enabled = 1            # 个股网格会话自动执行开关（Web“自动/暂停”）
GRID_DEFAULT_PRICE_INTERVAL = 0.05           # 价格间隔5%（下跌触发买入/上涨触发卖出）
GRID_DEFAULT_POSITION_RATIO = 0.25           # 每档交易持仓比例25%
GRID_CALLBACK_RATIO = 0.005                  # 回调触发比例0.5%
GRID_BUY_COOLDOWN = 300                      # 买入冷却时间(秒)
GRID_SELL_COOLDOWN = 300                     # 卖出冷却时间(秒)
GRID_MAX_DEVIATION_RATIO = 0.15              # 最大偏离度15%（触发退出）
GRID_TARGET_PROFIT_RATIO = 0.10              # 目标盈利10%（需买卖配对后触发）
GRID_STOP_LOSS_RATIO = -0.10                 # 止损-10%
GRID_DEFAULT_DURATION_DAYS = 7               # 默认运行7天
GRID_REQUIRE_PROFIT_TRIGGERED = False        # 默认不要求先触发首次止盈即可启动网格
ENABLE_PAUSE_GRID_AFTER_TAKE_PROFIT_FULL = True  # 全仓止盈成交确认后暂停同股网格会话

# 网格实盘交易（仅 ENABLE_SIMULATION_MODE = False 生效）
GRID_CONFIRM_LIVE_ORDER_BY_DEAL = True       # 实盘以成交回报为准更新统计
GRID_SIGNAL_MAX_AGE_SECONDS = 60             # 信号最长有效期(秒)
GRID_SIGNAL_MAX_PRICE_DRIFT_RATIO = 0.01     # 执行前最大容忍价格偏离(1%)
GRID_USE_COUNTERPARTY_PRICE = True           # 对手价下单(买取卖三价/卖取买三价)
GRID_COUNTERPARTY_BUY_PRICE_BUFFER_RATIO = 0.02  # 对手价买入资金预占缓冲(2%)
GRID_ENABLE_PRICE_LIMIT_GUARD = True         # 涨跌停/停牌防护
GRID_PRICE_LIMIT_EPS = 0.001                 # 涨跌停判定容差(元)
```

> `GRID_REQUIRE_PROFIT_TRIGGERED` 是保留的安全阀：默认 `False` 时，持仓个股可直接创建网格会话；显式设为 `True` 时，仍要求该持仓已触发首次止盈（`profit_triggered=True`）后才能启动网格。

**网格盈亏口径说明（退出条件使用）**
```text
True P&L = (total_sell_amount - total_buy_amount) + open_grid_volume * current_price
open_grid_volume = total_buy_volume - total_sell_volume
profit_ratio = True P&L / max_investment
```
降级路径（旧会话无 volume 数据）：
```text
若有持仓快照: profit_ratio = (total_sell_amount - total_buy_amount) / (position_volume * current_price)
否则回退:     profit_ratio = (total_sell_amount - total_buy_amount) / max_investment
```

### 委托单管理配置

```python
ENABLE_SELL_MONITOR = True      # 卖出监控开关（默认已启用）
```

### 行情源健康评分配置

第一阶段为轻量内存版，不落库、重启即清空；默认启用严格门禁，按评分与数据源策略判断行情是否可参与交易信号检测。

```python
MARKET_HEALTH_ENABLED = True
MARKET_HEALTH_OBSERVE_ONLY = False            # False=按评分门禁交易信号检测
MARKET_HEALTH_WINDOW_SECONDS = 300            # 统计最近5分钟事件
MARKET_HEALTH_MIN_EVENTS = 3                  # 少于3个样本显示 unknown
MARKET_HEALTH_TRADING_MIN_SCORE = 70          # 严格模式下可交易最低分
MARKET_HEALTH_ALLOW_MOOTDX_FOR_TRADING = False
```

健康快照可通过 `GET /api/market/health` 查看，返回 `overall`、`sources`、`stocks` 和交易阈值配置。

### 自动买入模块

在项目根目录 `.env` 设置 `AUTOBUY_POSITION_UNIT=10000` 可为所有 autobuy 选股方式指定独立单笔金额（元）；不设置或留空时，按下单时目标账号 miniQMT 当前配额执行，包括 Web 调整后的值。修改后重启目标主程序 / Flask 服务，详见[独立额度说明](docs/site/miniqmt/autobuy.md#autobuy-position-unit)。

`autobuy/` 独立于主交易线程。候选池部署默认已采用 OptA2：交易日 14:40 触发，三个指数至少两个 MA5 向上，最多扫描 50 只，通过者按评分选取最多 1 只；保留持仓和历史买入防重，复用目标 Flask 的 `/api/actions/execute_buy`。

尾盘默认仍为 `ma20_pullback`，14:30 触发；默认全 A MA34 门禁、最低评分 50、持仓及在途买入上限 5、关闭科创板扫描。缠论门禁默认 `miniqmt_ma5`，配置不再接受 `off`，联合模式默认 `independent`，行情日期、交易时段、信号有效期与未知委托防重继续校验。三份 `presets/env.sector_*.example` 仅供选择合并，不自动启用。旧配置中的 `SECTOR_AUTOBUY_CHAN_MARKET_GATE=off` 需迁移后正常重启，详见[门禁升级步骤](docs/site/miniqmt/autobuy.md#chan-gate-upgrade)。

```bash
# 启动前先确保目标账号 web_server 已运行
miniqmt.bat                              # [j] 实盘启动、[v] 模拟启动
python -m autobuy.app --strategy candidate_pool --once --simulate # 在交易时段模拟试跑
```

`--once --simulate` 仍检查交易日历、时段及目标 Flask 的账号和开关，休市会跳过。候选池默认文件的 `simulation_mode=false` 保留原值，试跑请显式加 `--simulate`。

候选池参数保存在 `autobuy/miniqmt_autobuy.cfg`；尾盘策略与无人值守预算集中在根 `config.py`，尾盘控制台将支持的参数保存至 `.env`。打开 **[2] 服务管理 → [w] 尾盘选股与买入控制**：配置、预热、模拟/实盘启动及状态查看均在此处；[8]/[9] 注册/移除恢复任务，[a] 执行恢复核验。

尾盘默认 14:30 触发，08:50、13:40、15:40 自动检查缓存，盘中预热截止 14:20。行情子进程可超时回收；未知提交保留防重记录，只读核对后才更新结果。恢复沿用保存的账号与模式，人工停止后不会自动拉起；恢复任务需要当前 Windows 用户登录。日志有大小上限，自动买入库在非交易时段独立维护并先备份。

详细操作见 [模块说明](autobuy/README.md) 和 [常驻运行说明](docs/site/miniqmt/autobuy.md#unattended-runtime)。[开发与验收报告](docs/plans/autobuy_unattended_report_20261210.md) 记录完整回归及真实行情预热；7 天实机连续验收尚未完成。

---

### 缠论尾盘无人值守选股

尾盘任务新增可选“缠论”和“联合”模式，保留现有默认。进入 [2] → [w] → [1]，在 [1] 无人值守默认任务中选 3=缠论；也可在尾盘控制页直接用 [c] 模拟启动、[e] 预热。原 [h] 算法选项保留；预热后先模拟验证。运行日志、窗口与状态以“缠论”标识，模式会随无人值守配置恢复。算法和防重边界见[自动买入说明](autobuy/README.md#缠论与联合尾盘选股)。

### IPC 运行与 Web 状态（v3.9.7）

大 QMT 原生账户、行情、下单与撤单通过文件 IPC 提供；miniQMT 启动时先完成共享状态与锁初始化，再连接和注册回调，未成功投递的历史回执保留重试。部署和时效判定见 [IPC 指南](docs/site/miniqmt/qmt-ipc-fallback.md)。

Web1.0 分别展示账户数据新鲜度、实时/参考行情、开盘财务校验和 MACD 历史来源。账户新鲜与财务待复核可同时出现；资产核对包含冻结资金，差额只告警。详见 [Web 说明](web1.0/readme.md) 与 [Web API](docs/site/miniqmt/web-api.md)。

网格固定股数买入按整单预算校验；交易执行器内部实盘自动买入叠加单股全持仓及在途预占上限。边界见 [网格交易](docs/site/miniqmt/grid-trading.md)。代码更新后需重启相应进程加载，运行中的源码标识以启动日志的 `code_id` 为准。

## 📚 文档

- **[在线文档站](https://weihong-su.github.io/miniQMT/)** - 完整文档（mkdocs，源码在 `docs/site/`）
- **[CLAUDE.md](CLAUDE.md)** - 开发指南(面向AI助手和开发者)
- **[ARCHITECTURE.md](ARCHITECTURE.md)** - 详细架构说明
- **[QUICK_START.md](QUICK_START.md)** - 快速入门指南
- **[CHANGELOG.md](CHANGELOG.md)** - 版本变更日志
- **[XtQuantManager 网关文档](https://weihong-su.github.io/miniQMT/xqm/)** - 多账户网关说明（源码在 `docs/site/xqm/`）
- **[autobuy/README.md](autobuy/README.md)** - 自动买入模块说明

> 无人值守运行、网格交易、自动买入、止盈止损、Web 双模式、数据库表结构等详细文档已迁移至[在线文档站](https://weihong-su.github.io/miniQMT/)，本地源码位于 `docs/site/`。

---

## 🧪 测试

### 回归测试框架（推荐）

当前回归配置包含 40 个测试组（含 `fast`）。2026-12-28 原生 IPC 对账兼容与联合扫描性能修复后，在隔离模拟源码副本重新执行 `--all-with-fast`：**40 组、212 次模块执行、4881 次用例执行全部通过；去重覆盖 150 个模块、3271 个用例，失败、错误、跳过和加载失败均为 0**。执行次数含跨组与 fast 重复，与唯一数量分开统计。详见[本轮验收报告](docs/plans/ipc_joint_regression_report_20261228.md)。

完整分组回归优先使用隔离入口：

```powershell
.\.venv\Scripts\python.exe test\run_ipc_audit.py --grouped-regression --output data\regression_verify
```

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
python test/run_integration_regression_tests.py --group grid_trade          # 网格交易执行
python test/run_integration_regression_tests.py --group grid_true_pnl       # 真实盈亏账本
python test/run_integration_regression_tests.py --group grid_comprehensive  # 网格综合
python test/run_integration_regression_tests.py --group grid_full_range_coverage  # 全区间覆盖（114用例）
python test/run_integration_regression_tests.py --group qmt_ipc_fallback    # 大QMT 文件IPC
python test/run_integration_regression_tests.py --group qmt_rpc             # 大QMT RPC

# 其他选项
python test/run_integration_regression_tests.py --all --retry-failed   # 失败重试
python test/run_integration_regression_tests.py --all --verbose        # 详细输出
```

测试报告自动输出到 `test/integration_test_report.json` 和 `test/integration_test_report.md`。

### 推荐单测顺序

```bash
# 1. 无人值守功能测试（验证线程自愈机制）
python test/test_unattended_operation.py

# 2. 系统集成测试
python -m unittest test.test_system_integration -v

# 3. 止盈止损测试
python test/test_stop_profit.py

# 4. Web数据刷新测试
python test/test_web_data_refresh.py
```

### 系统诊断工具

```bash
# 检查依赖安装
python utils/check_dependencies.py

# 实时查看运行日志
Get-Content logs/qmt_trading.log -Wait   # Windows PowerShell
tail -f logs/qmt_trading.log             # Git Bash
```

> 系统运行状态可直接通过 Web 界面 (`http://localhost:5000`) 或 `miniqmt.bat` 菜单 [6] 查看。

---

## ❓ 常见问题

### Q1: 如何切换到实盘交易?

**A**: 修改 `config.py`:
```python
ENABLE_SIMULATION_MODE = False  # 切换到实盘
ENABLE_AUTO_OPERATION = True    # 启动全局自动操作总闸（Web“开始自动操作”按钮，运行时生效）
ENABLE_AUTO_TRADING = True      # 允许自动止盈（动态止盈止损自动执行）
```
**⚠️ 注意**: 确保QMT客户端已启动并登录!

### Q2: 系统崩溃后会自动恢复吗?

**A**: 主程序每 60 秒检查业务线程并按规则恢复；自动买入进程在注册恢复任务、当前 Windows 用户已登录的条件下恢复，人工停止后不会自动拉起。详见[无人值守运行](docs/site/miniqmt/unattended.md)。

### Q3: 如何查看系统运行日志?

**A**: 日志文件位于 `logs/qmt_trading.log`,可以使用:
```bash
# 实时查看日志
tail -f logs/qmt_trading.log

# 查看最近100行
tail -n 100 logs/qmt_trading.log
```

### Q4: 模拟交易和实盘交易有什么区别?

**A**:
- **模拟交易**: 不调用QMT API,使用虚拟资金,无交易时间限制
- **实盘交易**: 通过QMT API执行真实订单,使用实际账户资金

### Q5: 如何添加新的股票到股票池?

**A**: 编辑 `stock_pool.json` 文件,添加股票代码(格式: `股票代码.交易所`):
```json
[
  "000001.SZ",  // 深圳交易所
  "600036.SH",  // 上海交易所
  "920118.BJ"   // 北京证券交易所
]
```

也可填写裸代码（如 `000001`、`600036`、`920118`），系统会自动补全 `.SZ` / `.SH` / `.BJ`；发布配置建议显式写后缀，便于人工审阅。

### Q6: 如何启用网格交易?

**A**: 网格交易默认已启用（`ENABLE_GRID_TRADING = True`），但仍受全局自动操作总开关 `ENABLE_AUTO_OPERATION` 控制。通过 Web 界面创建网格会话即可；每个个股网格会话还可以在 Web 里用“自动/暂停”开关控制 `grid_trading_sessions.enabled`，暂停后保留会话但不再发新网格单。默认情况下，动态全仓止盈 `take_profit_full` 成交确认后也会自动暂停同股网格会话（`ENABLE_PAUSE_GRID_AFTER_TAKE_PROFIT_FULL = True`）。如需全局禁用网格，修改 `config.py`：
```python
ENABLE_GRID_TRADING = False
```

### Q7: 如何通过Web界面修改配置?

**A**: 打开 web1.0 首页的“参数设置”，修改支持的参数后保存，相关运行参数即时生效。候选池、尾盘门禁和评分等独立服务配置通过配置文件或控制台管理，修改后重启自动买入服务。Web 支持的配置包括:
- 止盈止损比例
- 网格交易参数
- 开始/停止自动操作、允许自动止盈、允许自动网格、个股网格自动/暂停开关
- 线程监控开关

后端配置接口还支持 `pauseGridAfterTakeProfitFull` 字段，用于持久化“全仓止盈成交后暂停同股网格会话”开关。

所有配置变更会记录到 `system_config` 和 `config_history` 表中，支持审计和回滚。

更多问题请查看 [CLAUDE.md - 常见问题](CLAUDE.md#常见问题与解决方案)

---

## 🛡️ 风险提示

**⚠️ 重要提醒**:

1. **量化交易有风险,投资需谨慎**
2. **本系统仅供学习研究使用,不构成投资建议**
3. **实盘交易前请充分测试策略,确保理解系统运行逻辑**
4. **建议设置合理的止损比例,控制单日最大亏损**
5. **定期检查系统运行状态,关注异常日志**

---

## 📄 许可证

**Business Source License 1.1 (BSL 1.1)**

- **个人/非商业用途**：免费使用、修改、学习
- **商业用途**（含收费项目、商业产品集成）：需获得作者授权
- **2030-04-13 后**：自动转为 MIT 开源协议

v1.x 及之前的版本仍以 MIT 协议发布，不受影响。详见 [LICENSE](LICENSE) 文件。

如需商业授权，请通过 [GitHub Issue](https://github.com/weihong-su/miniQMT/issues) 联系。

---

## 🤝 贡献

欢迎提交 Issue 和 Pull Request!

---

## 📧 联系方式

如有问题或建议,请通过以下方式联系:

- 提交 [GitHub Issue](https://github.com/weihong-su/miniQMT/issues)
- 邮箱: weihong-su (via GitHub)

---

<div align="center">

**⭐ 如果这个项目对你有帮助,请给个Star支持一下! ⭐**

I would be delighted if you could consider **buying me a coffee** ☕️ to support my work.

<a href="https://buymeacoffee.com/suweihongc">
  <img src="https://www.buymeacoffee.com/assets/img/guidelines/download-assets-sm-2.svg" alt="Buy Me A Coffee" style="height: 41px !important;width: 174px !important;" >
</a>

You can also support via WeChat or Alipay:

<img src="https://get.spdt.work/FreeAI_pay.jpg" alt="Donation QR Code" width="200">

Made with ❤️ by miniQMT Team

</div>
