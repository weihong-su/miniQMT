# miniQMT - 快速入门指南

> 完整系统文档请查看 [README.md](README.md) 和 [ARCHITECTURE.md](ARCHITECTURE.md)

---

## 1. 环境准备

### 1.1 系统要求

- **操作系统**: Windows 10/11（QMT 仅支持 Windows）
- **Python**: 3.8+（推荐 Anaconda3/envs/python39）
- **QMT 客户端**: 实盘交易需安装并登录迅投 QMT

### 1.2 安装依赖

```bash
# 从项目根目录运行
pip install -r utils/requirements.txt

# 验证安装
python utils/check_dependencies.py
```

### 1.3 配置账户（必需）

创建 `account_config.json`（参考以下模板）：

```json
{
  "account_id": "您的交易账号",
  "account_type": "STOCK",
  "qmt_path": "C:/光大证券金阳光QMT实盘/userdata_mini"
}
```

### 1.4 配置股票池（可选）

创建 `stock_pool.json`：

```json
[
  "000001.SZ",
  "600036.SH",
  "920118.BJ"
]
```

支持 `.SH` / `.SZ` / `.BJ` 后缀，也支持裸代码自动补全（如 `920118` → `920118.BJ`）。发布配置建议显式写后缀。

---

## 2. 启动系统

### 方式一：直接启动

```bash
python main.py
```

首次运行会自动创建 `data/positions.db` 数据库文件。

### 方式二：交互式总控台（推荐）

```bash
miniqmt.bat                       # 打开交互式菜单（环境检查/配置校验/启动/停止/网关管理）
python scripts/_launcher.py menu  # 等效命令
```

常用入口：`[7]`-`[9]` 启动账号并选择 web1.0/web2.0，`[d]`-`[i]` 管理 XtQuantManager，`[j]`-`[m]` 管理自动买入，`[v]` 以模拟模式启动自动买入，`[2]` → `[w]` 配置尾盘策略、预热和恢复任务，`[n]` 配置 Tushare，`[o]` 配置大QMT 文件 IPC，`[p]` 统一切换 xttrader 直连 / HTTP 网关 / IPC / RPC；服务页 `[x]` 配置网关账号后端，`[y]` 只读检查 IPC，`[z]` 查询原请求回执。

也可配置 `launcher.ini` 后双击 `launcher.bat` 直接拉起 `main.py`：

```ini
[Environment]
ENV_TYPE=conda           # conda 或 uv
CONDA_ENV=python39       # conda 虚拟环境名称

[Project]
WORK_DIR=c:\github-repo\miniQMT

[Script]
PYTHON_SCRIPT=main.py
```

### 访问 Web 界面

```
http://localhost:5000          # web1.0 (Flask)，随系统自动启动
```

> web2.0 (Vue3 + PWA) 需先构建：`cd web2.0 && npm install && npm run build`，再由 Flask / xtquant_manager 托管，或独立部署到 Vercel。

---

### 候选池默认 OptA2

`autobuy/miniqmt_autobuy.cfg` 已采用 OptA2：交易日 14:40 触发，默认检查最多 50 只，通过者按评分选取最多 1 只。先核对 `[web]` 与 `[pool]`，启动目标账号 Flask，并在交易时段模拟试跑：

```powershell
python -m autobuy.app --strategy candidate_pool --once --simulate
```

休市时即使使用 `--once --simulate` 也会跳过；保留账号、自动操作与允许买入预检。默认配置及两份候选池模板的关系见[模板启用](docs/site/miniqmt/autobuy.md#candidate-presets)。

### 自动买入单笔额度

在项目根目录 `.env` 中按需配置，单位为元：

```dotenv
AUTOBUY_POSITION_UNIT=10000
```

候选池、尾盘共振、缠论和联合选股共用此额度。不设置或留空时，使用目标账号 miniQMT 当前 `POSITION_UNIT`（包括 Web 调整后的值）；非空值必须是有限正数。修改后重启目标 miniQMT 主程序 / Flask 服务。详细边界见[额度说明](docs/site/miniqmt/autobuy.md#autobuy-position-unit)。

### 尾盘自动买入首次启用

先启动目标账号 Flask 服务，在 **[2] 服务管理 → [w]** 中完成参数配置和缓存预热，再选择 [3] 模拟启动。尾盘默认 `ma20_pullback`，14:30 触发；默认全 A MA34 门禁、最低评分 50、持仓及在途买入上限 5，科创板扫描关闭。缠论与联合模式的独立门禁见[配置说明](docs/site/miniqmt/autobuy.md#sector-gates)。状态区分“模拟选中”“委托提交”“成交确认”，模拟选股不会发送买入请求。只读预热可单独运行，不需要 Web 服务。

预热独立预算默认为 600 秒，盘中仍在 14:20 截止；交易扫描继续保留 120 秒信号有效期和 20 秒提交预留。等待预热重试时，状态保留“等待有限重试”并显示实际重试时间。更新服务代码或预热预算后，按原账号、选股方式和模拟/实盘模式重启 autobuy 父进程。

常驻服务会定时补齐缓存、记录心跳，并在非交易时段维护自有库。需要自动恢复时，在尾盘页选择 [8] 注册当前 Windows 用户的恢复任务；[5] 人工停止后不会重新拉起，[9] 仅移除恢复任务。Windows 和 QMT 登录条件仍需满足。详见[自动买入说明](docs/site/miniqmt/autobuy.md#unattended-runtime)。

升级含本次门禁补丁的版本时，缠论默认 `miniqmt_ma5`；旧 `SECTOR_AUTOBUY_CHAN_MARKET_GATE=off` 会被校验拒绝。通过尾盘参数页 [k] 改为支持模式，按原账号正常重启服务，先模拟验证；旧恢复快照也需由正常启动更新。见[门禁升级](docs/site/miniqmt/autobuy.md#chan-gate-upgrade)。

### 自动选股行情灾备与诊断

仅在选定的主采集机配置 `TUSHARE_TOKEN` 及 `AUTOBUY_HISTORY_COLLECTOR_HOST`，本机使用 `AUTOBUY_HISTORY_URL=http://127.0.0.1:18089`；需要批量历史准备时启用 `AUTOBUY_HISTORY_AUTO_PREWARM=true`。首次配置后重启 autobuy 父进程，保留原账号、模式、缓存及防重记录。

```powershell
.\miniqmt.bat autobuy-market-status
.\miniqmt.bat autobuy-market-check --gateway --output logs/history_probe.json
.\miniqmt.bat autobuy-market-check --fail-first-node --output logs/mootdx_probe.json
```

菜单入口为 **[2] → [w] → [f/g/h]**。验证只读，不执行买入；检查 JSON 中的实际 `source` 和日期。已有恢复任务时不重复运行 `autobuy-history-serve`。单 Token 不复制到其它公网机器；本次未部署远端或 Tushare 盘中板块灾备。操作、登录条件与回滚见[行情容错部署](docs/site/miniqmt/autobuy-data-resilience.md)。

### 通过 HTTP 网关接入文件 IPC

在服务管理页使用 [x] 预览账号 backend=ipc 与 ipc_root，停止相关服务并核对未知请求后应用。[p] → [7] 选择 HTTP 网关，主程序不同时开启本机 IPC/RPC。

```powershell
.\miniqmt.bat xqm-ipc-status --account SIM_ACCOUNT
.\miniqmt.bat xqm-request --account SIM_ACCOUNT --request-id ORIGINAL_REQUEST_ID
```

先更新大 QMT 执行器至 2026.12.28.1，再使用模拟账号验证；完整步骤见[网关 IPC 指南](docs/site/xqm/guides/file-ipc.md)。

### IPC 模式首次核对

按 [IPC 部署指南](docs/site/miniqmt/qmt-ipc-fallback.md) 启动大 QMT 内置脚本，再启动 miniQMT。检查 `GET /api/connection/status` 中的 `ipc.ready`、账户快照和各股行情状态；午休、收盘的参考行情允许 `ready=true` 且 `trading_ready=false`。

Web 的账户更新时间必须看来源时间，不能只看页面刷新。重启后总开关需要手动确认，其他分开关与单会话状态按各自规则恢复。更新源码后，以新进程启动日志的 `code_id` 核对加载结果；不要通过手写 IPC 订单验证安装。

## 3. 核心功能开关

所有开关在 `config.py` 中配置：

| 开关 | 默认值 | 说明 |
|------|--------|------|
| `ENABLE_SIMULATION_MODE` | `True` | 模拟交易/实盘切换 ⚠️ |
| `ENABLE_AUTO_OPERATION` | `False` | 全局自动操作总开关，关闭时所有自动策略不产生新单 ⚠️ |
| `ENABLE_AUTO_TRADING` | `False` | 非网格自动策略执行开关（动态止盈止损） |
| `ENABLE_DYNAMIC_STOP_PROFIT` | `True` | 动态止盈止损策略 |
| `ENABLE_GRID_TRADING` | `True` | 网格交易功能 |
| `GRID_REQUIRE_PROFIT_TRIGGERED` | `False` | 是否要求持仓已首次止盈后才能启动网格；默认不要求 |
| `ENABLE_PAUSE_GRID_AFTER_TAKE_PROFIT_FULL` | `True` | 全仓止盈成交确认后暂停同股网格会话 |
| `ENABLE_MACD_SELL` | `False` | MACD 技术指标卖出开关：`False`=满足"MACD死叉+均线空头排列"仅记录信号不实盘下单（默认），`True`=执行真实卖出（最新价）；不影响止盈止损/止损补仓/网格卖出 |
| `MARKET_HEALTH_ENABLED` | `True` | 行情源健康评分（内存版，不落库） |
| `MARKET_HEALTH_OBSERVE_ONLY` | `False` | 默认按评分和数据源策略拦截不可信行情；如只观察可显式改为 `True` |
| `ENABLE_THREAD_MONITOR` | `True` | 线程自愈监控（无人值守必需）⭐ |
| `ENABLE_SELL_MONITOR` | `True` | 卖出委托单超时撤单 |
| `ENABLE_XTQUANT_MANAGER` | `False` | 多账户 HTTP 网关（可选） |

交易通道由 `position_manager._create_qmt_trader()` 四选一：默认 xttrader 直连；也可启用 `ENABLE_XTQUANT_MANAGER`、`ENABLE_QMT_IPC_FALLBACK` 或 `ENABLE_QMT_RPC_FALLBACK`。后三个后端互斥，同时开启会启动失败；RPC 默认 `QMT_RPC_ALLOW_ORDER=False`，只读不下单。

Web 安全建议：局域网、远程或公网映射访问前必须设置强随机 `QMT_API_TOKEN`；配置后所有 web1.0 `/api/*` 请求（含 GET 与 SSE）都需要 `X-API-Token`。通过反向代理/内网穿透暴露时建议同时设置 `WEB_PUBLIC_MODE=true`，避免 Token 漏配后无鉴权运行。

---

## 4. 模式说明

### 模拟模式（默认，安全）

- `ENABLE_SIMULATION_MODE = True`
- 不调用 QMT API，使用虚拟资金
- 无交易时间限制，可随时测试

### 实盘模式（需要 QMT 客户端）

```python
# config.py
ENABLE_SIMULATION_MODE = False  # 切换到实盘
ENABLE_AUTO_OPERATION = True    # 打开全局自动操作总开关
ENABLE_AUTO_TRADING = True      # 启用非网格自动策略
```

**⚠️ 切换实盘前检查清单**：
1. QMT 客户端已启动并登录
2. `account_config.json` 账号信息正确
3. `stock_pool.json` 股票池配置正确
4. 已在模拟模式下充分验证策略
5. 若使用 RPC 通道，确认 `QMT_RPC_ALLOW_ORDER=True` 后才允许真实下单

---

## 5. 运行测试

### 快速验证（推荐，约 5 分钟）

```bash
python test/run_integration_regression_tests.py --fast
```

### 全量回归测试

```bash
# 全部测试
python test/run_integration_regression_tests.py --all

# 按模块运行
python test/run_integration_regression_tests.py --group system_integration  # 系统集成
python test/run_integration_regression_tests.py --group stop_profit         # 止盈止损
python test/run_integration_regression_tests.py --group grid_signal         # 网格信号
python test/run_integration_regression_tests.py --group grid_comprehensive  # 网格综合
python test/run_integration_regression_tests.py --group grid_bug_regression # Bug 回归
python test/run_integration_regression_tests.py --group grid_full_range_coverage  # 全区间覆盖

# 其他选项
python test/run_integration_regression_tests.py --all --retry-failed   # 失败重试
python test/run_integration_regression_tests.py --all --verbose        # 详细输出
```

测试报告：`test/integration_test_report.md`

当前发布版本为 **v2027.1 · 圣诞版（2026-12-25）**。发布前在虚拟账号、模拟模式的隔离源码副本重新执行 `--all-with-fast`：**40组、210次模块执行、4836次用例执行全部通过，失败、错误、跳过和模块加载失败均为0**；唯一覆盖148模块、3226用例。执行次数包含fast与跨组重复，不等同于唯一用例数或源码覆盖率。详见[发布验收](docs/plans/release_v2027.1_report_20261225.md)。

2026-12-28 主分支补丁最终验收：**40 组、212 次模块执行、4881 次用例执行全部通过；去重覆盖 150 个模块、3271 个用例，失败、错误、跳过和加载失败均为 0**。推荐在隔离源码副本运行完整分组，避免测试操作实际账号数据库：

```powershell
python test/run_ipc_audit.py --grouped-regression --output logs/full_regression
```

部署边界、性能及详细结果见[本轮验收报告](docs/plans/ipc_joint_regression_report_20261228.md)。

自动选股行情容错及控制台同步最终完整回归：40 组、218 次模块执行、5039 次用例执行全部通过，去重 153 模块、3354 个测试 ID，失败、错误、跳过及加载失败均为 0。详见[本轮同步验收](docs/plans/autobuy_market_console_publish_report_20270101.md)。

### 单个测试文件

```bash
python -m unittest test.test_system_integration -v
python test/run_single_test.py test.test_unattended_operation
```

---

## 6. 系统诊断

```bash
# 检查依赖安装
python utils/check_dependencies.py

# 查看运行状态（Web 界面或总控台菜单 [6]）
miniqmt.bat

# 查看实时日志
Get-Content logs/qmt_trading.log -Wait   # Windows PowerShell
tail -f logs/qmt_trading.log             # Git Bash / WSL
```

---

### 运行数据维护（v3.9.6）

先预览旧备份和已完成测试产物：

```bash
python scripts/cleanup_runtime_artifacts.py --report logs/cleanup_preview.json
```

默认不删除数据。执行清理前先检查清单，并使用一致性备份保护实际源库；完整规则及执行命令见[无人值守运行](docs/site/miniqmt/unattended.md#runtime-retention)。成功实盘买入历史继续保留以支持永久防重，运行数据库的 WAL/SHM 不作为普通日志手工删除。

## 7. 常见问题

### Q: 如何查看系统运行状态？

访问 `http://localhost:5000`，或查看日志：

```bash
Get-Content logs/qmt_trading.log -Wait   # Windows PowerShell
```

### Q: 线程崩溃后系统会自动恢复吗？

会的。`ENABLE_THREAD_MONITOR = True`（默认启用）时，系统每 60 秒检查线程存活状态，崩溃后自动重启，并有 60 秒冷却时间防止重启风暴。

### Q: 如何启用网格交易？

网格交易默认已启用（`ENABLE_GRID_TRADING = True`），但仍受全局自动操作总开关 `ENABLE_AUTO_OPERATION` 控制。通过 Web 界面 (`http://localhost:5000`) 创建网格会话即可；个股网格配置/详情界面里的“自动/暂停”开关对应 `grid_trading_sessions.enabled`，暂停后保留会话但不再发新网格单。默认情况下，全仓止盈 `take_profit_full` 成交确认后也会自动暂停同股网格会话。如需全局禁用网格，在 `config.py` 中设置：
```python
ENABLE_GRID_TRADING = False
```

默认不再要求持仓先触发首次止盈；如需恢复旧风控，在 `config.py` 中设置 `GRID_REQUIRE_PROFIT_TRIGGERED = True`。

### Q: 如何查看行情源健康评分？

Flask 直连模式下访问：

```bash
curl http://localhost:5000/api/market/health
```

第一阶段为轻量内存版，不落库、重启即清空；默认 `MARKET_HEALTH_OBSERVE_ONLY = False`，会按评分和数据源策略参与交易信号门禁。若只想观察评分不影响交易，可显式改为 `True`。

### Q: 如何通过 Web 界面修改配置？

访问 `http://localhost:5000/config`，修改后点击保存。配置实时生效，无需重启。

### Q: 如何启用多账户支持（XtQuantManager）？

```python
# config.py
ENABLE_XTQUANT_MANAGER = True
XTQUANT_MANAGER_URL = "http://127.0.0.1:8888"
```

详见 [XtQuantManager 网关文档](https://weihong-su.github.io/miniQMT/xqm/)

---

## 8. 重要文件位置

| 文件 | 路径 | 说明 |
|------|------|------|
| 核心配置 | `config.py` | 所有系统参数 |
| 账户配置 | `account_config.json` | QMT 账号信息 |
| 股票池 | `stock_pool.json` | 监控股票列表 |
| 数据库 | `data/positions.db` | SQLite 持久化数据 |
| 系统日志 | `logs/qmt_trading.log` | 运行日志 |
| 测试报告 | `test/integration_test_report.md` | 回归测试结果 |
| 依赖清单 | `utils/requirements.txt` | Python 包依赖 |
| 安装指南 | `utils/INSTALL.md` | 详细安装文档 |

---

## 9. 相关文档

- **[在线文档站](https://weihong-su.github.io/miniQMT/)** - 完整文档（无人值守/网格/止盈止损/Web 双模式/数据库）
- **[README.md](README.md)** - 项目总览、功能特性、常见问题
- **[ARCHITECTURE.md](ARCHITECTURE.md)** - 系统架构、数据流、数据库设计
- **[CLAUDE.md](CLAUDE.md)** - 开发规范（面向 AI 助手和开发者）
- **[XtQuantManager 网关文档](https://weihong-su.github.io/miniQMT/xqm/)** - XtQuantManager 多账户网关
