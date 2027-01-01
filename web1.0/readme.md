# web1.0 说明

当前发布版本：**v2027.1 · 圣诞版（2026-12-25）**，统一读取根目录 `release_version.json`；本版包含自动买入独立额度、联合扫描优化和状态写入恢复，变更见 `CHANGELOG.md`。

web1.0 是 miniQMT 当前的 Flask 直连监控界面，由 `web_server.py` 启动并托管 `web1.0/index.html`、`script.js`、`static/tailwind.min.css` 等静态资源。默认监听 `127.0.0.1:5000`；多账号启动时端口按账号顺序递增为 `5000`、`5001`、……

## 适用场景

- 本机完整操作：配置保存、自动操作总开关、模拟买入、初始化持仓、网格启停与模板管理。
- 单账号或每账号独立 Flask 进程监控。
- 需要 SSE 实时推送的本机监控。

远程访问和多账号统一监控优先使用 web2.0 + XtQuantManager 网关；网关模式只提供部分 Flask 兼容读端点和 `/api/v1/*` 多账号 API，不等同于完整 web1.0。

## 关键 API

当前实际端点以 `web_server.py` 为准，完整说明见 `docs/site/miniqmt/web-api.md`。

| 功能 | 端点 |
|------|------|
| 系统状态 | `GET /api/status` |
| QMT 连接状态 | `GET /api/connection/status` |
| 行情源健康 | `GET /api/market/health` |
| 持仓列表 | `GET /api/positions`、`GET /api/positions-all` |
| 交易记录 | `GET /api/trade-records` |
| 配置读取/保存 | `GET /api/config`、`POST /api/config/save` |
| 自动操作总开关 | `POST /api/monitor/start`、`POST /api/monitor/stop` |
| 买入 | `POST /api/actions/execute_buy` |
| 自动买入请求回执 | `GET /api/autobuy/requests/<request_id>` |
| 持仓参数更新 | `POST /api/holdings/update` |
| 初始化持仓 | `POST /api/initialize_positions`、`POST /api/holdings/init` |
| SSE 推送 | `GET /api/sse` |
| 网格会话 | `POST /api/grid/start`、`POST /api/grid/stop/<session_id>`、`GET /api/grid/sessions` |
| 网格账本 | `GET /api/grid/ledger/<session_id>` |
| 网格模板 | `GET /api/grid/templates`、`POST /api/grid/template/save`、`POST /api/grid/template/use` |

旧草稿中提到的 `/api/account_info`、`/api/holdings`、`/api/holdings/initialize`、`/api/trade/buy`、`/api/logs/orders` 不是当前 Flask 实现端点。

## 认证

配置 `QMT_API_TOKEN` 后，所有 `/api/*`（包括 GET 查询与 SSE）均需认证，推荐使用 `X-API-Token` 请求头；不要在 URL 中传播令牌。未配置 Token 且 `WEB_PUBLIC_MODE=false` 时默认放行，仅适合本机访问；`WEB_PUBLIC_MODE=true` 时缺少 Token 也会拒绝请求。不要把 Token 写进仓库文件。

## 前端开关语义

- “开始/停止自动操作”对应 `ENABLE_AUTO_OPERATION`，只在当前进程运行时生效。
- “允许买”对应 `ENABLE_ALLOW_BUY`，自动来源买入须同时通过账号、模式与自动操作校验。
- “允许自动止盈”对应 `ENABLE_AUTO_TRADING`，控制动态止盈止损自动执行。
- “允许自动网格”对应 `ENABLE_GRID_TRADING`，控制网格模块自动执行。
- 单只网格会话的“自动/暂停”对应 `grid_trading_sessions.enabled`，暂停后保留会话但不再发新网格单。


## v3.9.6 持仓与委托说明

- “可用”显示当前可卖股数，悬浮数字可查看不可卖数量、受限原因与核对时间；缺乏证据时显示原因待确认，不能把所有受限股份当作 T+1。
- 部分成交后委托继续跟踪；撤单后只重挂未成交余量，首次止盈标记等待目标成交量确认完成。
- 对手价用于选择限价委托的报价；在途数量、撤废状态应与委托队列和后台日志一起核对。
- 网页清空日志不会清理旧备份或测试目录。运行数据维护使用默认预览的 `scripts/cleanup_runtime_artifacts.py`，详见[无人值守说明](../docs/site/miniqmt/unattended.md#runtime-retention)。

## 账户、行情与财务状态（v3.9.7）

界面刷新成功只表示请求成功。账户金额旁的来源时间与后台状态应分别核对：

| 显示 / 字段 | 含义 |
| --- | --- |
| `dataStatus=fresh` | 账户来源时间在有效期内 |
| `stale` | 保留最后有效金额和原来源时间，等待刷新；不能视为实时资产 |
| `unavailable` | 尚无有效账户证据，来源时间可能为空；金额显示 `--` |
| `quoteMode=reference` | 非连续交易时段的参考行情，不代表可以自动交易 |
| `openValidation.status=pending_review` | 当日开盘财务差额待复核，可与账户 `fresh` 同时出现 |
| `valuation` | 分别保留行情估值、柜台市值、估值时点与差额 |

总资产核对使用“可用资金 + 冻结资金 + 持仓市值”。资产及估值差额只告警，不触发断连或全局停机，也不反推可用资金。账户总资产有效但可用资金为 0 时仍显示 `0.00`。

### IPC 连接与参考行情

`GET /api/connection/status` 的 `ipc` 含心跳、账户、各股报价与 `producer` 导出诊断。`ready` 和 `trading_ready` 分别表示数据链路及交易时段就绪；午休或收盘允许前者为 `true`、后者为 `false`。来源时间超过限制的报价在连续交易时段仍会被拒绝；其中 `quotes.json` 本身新鲜、仅单股源时间静默（冷门股无成交/盘口不动）不扣减 `QMT_IPC` 通道健康评分，真实拦截次数与最大停顿年龄可通过 `GET /api/market/health` 的 `stale_quotes` 与后台心跳独立「单股停顿」行核对。

### MACD 建议与网格预算

- MACD 建议显示历史日期；指数刷新失败但有足量合法缓存时明确标注缓存，日线不足时显示不可用原因。
- 网格悬停中的“买入预算不足”表示剩余 lot 预算无法覆盖计划数量与风险预留价，不会关闭卖出或自动修改会话开关。
- 固定股数买入按整单数量校验；固定股数卖出可按实际可卖整手裁剪。交易执行器内部自动策略还受单股整体敞口限制，`current_investment=0` 不代表无实际持仓。
- Web 手动买入沿用手动路径；候选池和尾盘自动来源通过 `automatic_source` 进入自动操作/买入开关、账号、信号、持仓及执行器资金预占校验。仅发送 `X-Automatic-Trade` 头不能替代来源协议。

### 自动买入与尾盘服务

成交流水标签新增 `autobuy` →“自动买入”、`sector_pullback` →“尾盘”。独立服务的模拟选中、提交回执与真实成交是不同阶段；网页刷新或没有成交记录均不能证明未知请求未提交。

服务在 `miniqmt.bat` → **[2] → [w]** 配置和管理，页面自动操作开关只控制是否允许自动交易。尾盘页提供预热、模拟/实盘启动、停止、状态/日志及恢复任务注册；恢复需要当前 Windows 用户登录，人工停止后不自动拉起。`GET /api/status` 的 `capabilities.autobuy_protocol=1` 表示后端协议能力，服务自身的心跳和缓存进度在控制台查看。

缓存预热独立使用根 `config.py` 的 `AUTOBUY_PREWARM_TIMEOUT_SECONDS`（默认 600 秒），盘中仍在 14:20 截止；交易扫描保留 120 秒信号有效期和 20 秒提交预留。等待预热重试时，控制台阶段保留“等待有限重试”，下次任务显示实际重试时间（精确到秒）。网页不负责这些任务的调度。

更新预热预算或调度代码后，按原账号、选股方式和模拟/实盘模式重启 autobuy 父进程；刷新网页或仅重建行情子进程不能使父进程加载修改。

### 自动选股行情容错

自动选股的 Mootdx 节点恢复与本机 Tushare 历史灾备属于独立 autobuy 服务。网页交易接口在线不能证明选股行情就绪；从控制台 **[2] → [w] → [f/g/h]** 查看状态、Mootdx 只读验证及历史灾备只读验证，命令为 `miniqmt.bat autobuy-market-status` 和 `miniqmt.bat autobuy-market-check --gateway`。

历史服务读取密钥与网页 `QMT_API_TOKEN` 分开；不在网页填写 Tushare Token。本轮只部署本机，缺失盘中必要行情仍阻断交易。详见[行情容错部署](../docs/site/miniqmt/autobuy-data-resilience.md)。

### 联合扫描超时与状态核对

自动买入的扫描进度和结果在控制台 **[2] → [w] → [6]/[7]** 或 `data/.autobuy_status.json` 查看。核对 `last_buy_result.status` 与 `last_buy_at`，顶层 `completed` 可能仅表示预热或维护完成。扫描超时没有完整报告，不能解释为“没有信号”，页面连接正常或没有成交流水也不能证明任务成功。

默认 300 秒扫描上限仍受 120 秒信号时效、任务已耗时间和 20 秒提交预留限制，实际初始通常约 100 秒。本次仅清洗函数更新由后续新建的行情子进程加载；调度、预算或筛选配置更新仍需重启 autobuy 父进程。网页刷新不负责这些任务的启停或配置加载。

两路扫描完整返回后再核对门禁、持仓名额、模拟选中、委托与成交。详见[扫描预算与排障](../docs/site/miniqmt/autobuy.md#joint-scan-timeout)。

### 自动买入策略与网页开关

自动买入独立单笔额度可在 `.env` 设置 `AUTOBUY_POSITION_UNIT=10000`（元）；未设置或留空时，按下单时目标账号 miniQMT 当前 `POSITION_UNIT` 执行。独立额度覆盖候选池、尾盘共振、缠论及联合选股，手动买入仍使用主程序配额。修改 `.env` 后重启目标主程序 / Flask 服务，网页刷新或仅重启 autobuy 不能更新服务端已加载的值。

| 功能 | 当前入口与默认值 |
| --- | --- |
| 候选池 OptA2 | `autobuy/miniqmt_autobuy.cfg`；14:40、评分选股、最多扫描 50 只、每轮最多 1 只 |
| 尾盘板块共振 | `ma20_pullback` 保持默认；14:30、全 A MA34 门禁、最低评分 50、持仓及在途上限 5，默认不扫描科创板 |
| 缠论 | 独立趋势门禁默认 `miniqmt_ma5`，拒绝 `off`；门禁未通过时不提交该策略候选，继续核对日历、行情和交易保护 |
| 联合 | 默认 `independent` 仅剔除未通过策略的候选；行情采集失败或日期不一致仍使整轮失败 |

独立服务在控制台 **[2] → [w]** 管理，参数页 **[1]** 的 [k]/[l]/[m] 分别设置缠论门禁、最低评分和联合门禁策略。网页“开始/停止自动操作”与“允许买”负责目标账号交易门控，不能启停自动买入进程；“允许自动止盈”控制动态止盈止损。

升级后，旧缠论 `off` 配置会被拒绝；在参数页 [k] 选支持模式，再正常启动保存新恢复快照。网页刷新不能修复旧快照，详见[门禁迁移](../docs/site/miniqmt/autobuy.md#chan-gate-upgrade)。

候选池评分与尾盘门禁参数通过配置文件或控制台修改，保存后停止并重新启动自动买入父进程。仅刷新网页不会加载它们。试跑使用模拟入口；`--once --simulate` 仍检查真实交易时段和日历，休市显示跳过。

web2.0 在 Flask 直连和网关模式均为只读监控，Vercel 不运行选股任务；网页成交流水也不能替代独立服务的扫描、评分、模拟选中和未知提交状态。配置及预设见[自动买入说明](../docs/site/miniqmt/autobuy.md#sector-gates)。

完整参数与回执语义见[自动来源协议](../docs/site/miniqmt/web-api.md#autobuy-protocol)及[常驻运行](../docs/site/miniqmt/autobuy.md#unattended-runtime)。

### 更新与重启

更新 Python 后端后需重启 miniQMT 加载，核对启动日志的 `code_id`；页面重新加载不能替代后端重启。重启后总开关需要手动确认，分开关与会话“自动/暂停”按各自规则恢复。仅本轮 miniQMT 启动修正无需改大 QMT 脚本；部署完整 IPC 通道时两端须使用兼容版本。

完整字段和操作边界见 [Web API](../docs/site/miniqmt/web-api.md)，部署见 [IPC 指南](../docs/site/miniqmt/qmt-ipc-fallback.md)。

## 本地样式构建

页面使用随项目提供的 `static/tailwind.min.css`，无需访问 Tailwind CDN，也无需在运行机器上安装 Node.js。

修改 `index.html` 或 `script.js` 中的 Tailwind 类名后，在开发机器重新构建：

```bash
cd web1.0
npm ci
npm run build:css
```

构建扫描 HTML 和 JS，包含动态切换和弹窗使用的完整类名。新增样式请使用完整类名，避免拼接类名片段导致扫描遗漏。
发布时一并提供更新后的 `static/tailwind.min.css`。Flask 会按文件修改时间添加 CSS 版本参数，使浏览器在文件更新后重新加载。
