# miniQMT 系统架构文档

本文档详细说明 miniQMT 量化交易系统的架构设计、模块关系和数据流。

---

## 目录

- [整体架构](#整体架构)
- [模块设计](#模块设计)
- [线程架构](#线程架构)
- [数据流设计](#数据流设计)
- [信号处理机制](#信号处理机制)
- [网格交易架构](#网格交易架构)
- [数据库设计](#数据库设计)
- [性能优化](#性能优化)

---

## 整体架构

### 架构图

```mermaid
graph TD
    A[main.py 系统入口] --> B[data_manager.py 数据管理]
    A --> C[position_manager.py 持仓管理]
    A --> D[strategy.py 交易策略]
    A --> E[web_server.py Web服务]
    A --> TM[thread_monitor.py 线程监控]
    A --> CM[config_manager.py 配置管理]
    A --> PS[premarket_sync.py 盘前同步]
    A --> XQM[xtquant_manager/ HTTP网关 可选]
    AB[autobuy.app 独立服务] --> RW[worker 只读行情子进程]
    AB -->|自动来源协议| E
    SUP[Windows 恢复任务] -.身份核验.-> AB

    B --> B1[xtquant.xtdata 行情接口]
    B --> B2[SQLite 数据库]

    C --> C1[内存数据库 + memory_conn_lock]
    C --> C2[SQLite 持久化]
    C --> C3[easy_qmt_trader QMT交易]
    C --> SM[sell_monitor.py 卖出监控]

    B --> XQM_A[XtDataAdapter 行情适配]
    C3 --> XQM_B[XtQuantClient 交易适配]
    XQM_A --> XQM[xtquant_manager/ HTTP网关]
    XQM_B --> XQM

    D --> C
    D --> F[trading_executor.py 交易执行]
    D --> G[indicator_calculator.py 指标计算]
    D --> GTM[grid_trading_manager.py 网格交易]

    GTM --> GDB[grid_database.py 网格数据库]

    E --> C
    E --> F
    E --> H[web1.0/ 前端界面]
    E --> CM

    F --> C3

    TM -.监控.-> B
    TM -.监控.-> C
    TM -.监控.-> D
    TM -.监控.-> E
    TM -.监控.-> GTM

    style A fill:#f9f,stroke:#333,stroke-width:4px
    style C fill:#bbf,stroke:#333,stroke-width:2px
    style D fill:#bfb,stroke:#333,stroke-width:2px
    style TM fill:#faa,stroke:#333,stroke-width:2px
    style GTM fill:#ffc,stroke:#333,stroke-width:2px
```

## 网关文件 IPC 后端（v3.9.9）

```mermaid
flowchart LR
    C[miniQMT / HTTP 调用方] --> G[XtQuantManager]
    G --> N[原生 xttrader 账号]
    G --> I[XtQuantIpcAccount]
    I --> R[本地请求台账]
    I --> F[账号独立 IPC 文件]
    F --> Q[大 QMT 模型交易执行器]
    Q --> B[柜台回报]
    B --> F
```

主程序选择 HTTP 通道，网关按账号 backend 选择原生或文件 IPC。互斥开关只负责主程序路由，不能同时开启 HTTP 与本机 IPC。
IPC 根目录按实例传入；请求台账保留稳定 request_id 和未知结果，终态依赖柜台回报。HTTP 客户端轮询投递真实分笔，主程序继续按真实成交身份记账。
内嵌网关不另启自动策略，由主程序负责；独立网关按配置启用自己的监控。
控制台服务管理页 [x]/[y]/[z] 提供停机配置、只读诊断与回执核对，通道总控 [7] 选择 HTTP。部署见 [网关 IPC 指南](docs/site/xqm/guides/file-ipc.md)。

### 核心设计原则

#### 1. 信号检测与执行分离

```mermaid
sequenceDiagram
    participant PM as 持仓监控线程
    participant SQ as latest_signals队列
    participant ST as 策略执行线程
    participant TE as 交易执行器
    participant QMT as QMT API

    loop 每3秒
        PM->>PM: 检测止盈止损信号
        PM->>SQ: 写入信号
    end

    loop 每5秒
        ST->>SQ: 读取待处理信号
        ST->>ST: validate_trading_signal()
        alt ENABLE_AUTO_OPERATION=True 且 ENABLE_AUTO_TRADING=True
            ST->>TE: 执行交易
            TE->>QMT: 下单
        else 总开关或非网格策略开关关闭
            ST->>ST: 仅记录,不执行
        end
    end
```

**关键点**:
- 监控线程**始终运行**,持续检测信号
- `ENABLE_AUTO_OPERATION` 是全局自动操作总开关，关闭时所有自动策略不产生新交易动作
- `ENABLE_AUTO_TRADING` 只控制动态止盈止损等非网格自动策略
- 网格交易还受 `ENABLE_GRID_TRADING` 和单会话 `grid_trading_sessions.enabled` 控制
- 信号验证防止重复执行

#### IPC 启动与数据边界（2026-11-27）

持仓管理器先完成内存库与全部共享状态 / 锁初始化，再连接和注册交易回调，最后启动同步线程。管理器和执行器的全局实例通过可重入锁串行构造、完整发布；后台回报可在构造返回前到达，但不能访问半初始化对象或递归创建另一实例。

文件 IPC 同时承载账户、行情、委托与成交。未注册消费者时不提前确认回执；委托回调失败保留重试，回调列表锁内复制、锁外执行。大 QMT 原生接口与报价导出由模型交易主线程执行，独立心跳不能代替主循环或导出成功证据。

账户新鲜度、单股报价时效、历史数据和财务校验分别记录。当 `quotes.json` 文件本身新鲜、仅单股源时间超过 15 秒（冷门股静默）时，仍跳过信号检测但不计入 `QMT_IPC` 通道失败评分，并将单股停顿统计独立输出至心跳「单股停顿」行与 `/api/market/health` 的 `stale_quotes`。资产恒等式计入冻结资金，差额只告警；历史补账按实际成交日、账号、证券、方向和委托隔离，清理占位记录同样使用实际成交日。详细协议见 [IPC 指南](docs/site/miniqmt/qmt-ipc-fallback.md) 及 [Web API](docs/site/miniqmt/web-api.md)。

#### 自动买入常驻进程

`autobuy.app` 独立于主交易线程，持有应用级文件锁，按冻结的目标账号、模式和业务配置调度候选池或尾盘共振。行情由可回收的 `autobuy.worker` 子进程只读采集，主进程发布心跳、审计结果并通过 Flask 自动来源协议提交；主程序继续处理持仓同步、成交回报和止盈止损。

候选池部署默认 OptA2，在限定扫描数内评分排序，随机惰性模式保留。尾盘默认仍为 `ma20_pullback`；缠论独立趋势门禁、最低评分和持仓上限由根 `config.py` 管理。联合模式默认独立剔除被门禁阻断的策略候选，行情失败或日期不一致仍使整轮失败；缠论默认 `miniqmt_ma5` 且拒绝 `off` 配置，板块共振仍保留自己的 `off` 选项；总门禁开关默认开启，数据与交易校验继续生效。

自动买入的目标单笔金额由目标账号 Flask 在提交前解析 `.env` / 环境变量 `AUTOBUY_POSITION_UNIT`，未设置或空白时读取主程序当前 `POSITION_UNIT`，从而沿用 Web 调整后的配额。无效独立额度在请求占位前拒绝；正常请求继续经过信号验证、既有资金预占和持仓约束，旧请求回执不会因额度变动而重发。

`autobuy_jobs` 保存任务和有限重试，`sector_runs` / `sector_attempts` 保存时段占位与防重；服务端在账号交易库的 `autobuy_requests` 中先占位再调用已有执行器。未知提交只读对账，不能因时间到期或空委托而重发。

缓存按交易日定时补齐，校验版本、口径、日期及 SHA256，保存增量检查点和上一份完整快照。空闲维护使用跨进程锁、日期标记和一致性备份；日志和可重建行情库分别有预算。

`autobuy.supervisor` 由当前 Windows 用户登录后的任务调用，检查心跳和阶段截止时间，匹配 PID 与进程出生标识才回收自有进程。持久化人工停止意图优先于恢复；恢复不改变绑定账号或模式。详见[自动买入](docs/site/miniqmt/autobuy.md#unattended-runtime)及[请求协议](docs/site/miniqmt/web-api.md#autobuy-protocol)。

#### 2. 双层存储架构

```mermaid
graph LR
    subgraph 实盘模式
        QMT[QMT实盘账户] -->|每10秒同步| MEM1[内存数据库]
        MEM1 -->|每15秒同步| DB1[SQLite数据库]
    end

    subgraph 模拟模式
        WEB[Web界面] -->|交易指令| TE[交易执行器]
        TE -->|直接修改| MEM2[内存数据库]
        MEM2 -.不同步.-> DB2[SQLite数据库]
    end

    style MEM1 fill:#bbf
    style MEM2 fill:#bbf
    style DB1 fill:#bfb
    style DB2 fill:#bfb
```

**数据分类**:
- **高频更新数据** (存储在内存): `current_price`, `market_value`, `profit_ratio`
- **持久化数据** (同步到SQLite): `open_date`, `profit_triggered`, `highest_price`, `stop_loss_price`

---

## 自动选股行情恢复（2027-01-01）

本层只供 autobuy 使用：候选池通过 `autobuy/market_data.py` 适配，尾盘共振与缠论继续使用 `sector/provider.py`。Provider 在请求失败后丢弃坏连接、有限切换节点；`market_recovery.py` 保存按能力的冷却，runtime 在预算内安排跨任务恢复。

个股完整历史失效时，`history_client.py` 通过独立读取密钥访问本机 `history_gateway.py`。历史服务统一调用 Tushare，使用 SQLite 缓存、限流和并发去重；`history_bulk.py` 按交易日分页准备全市场日线及因子，以完整日为检查点续传。

当日必要报价、全 A 指数或通达信板块仍按既有完整性要求核验，历史服务存活不构成交易就绪。主程序 DataManager、持仓监控与下单通道不接入该层；单 Token 的其它旧程序直连也不受本服务自动约束。部署及能力边界见[自动选股行情容错](docs/site/miniqmt/autobuy-data-resilience.md)。

## 模块设计

### 模块依赖关系

```mermaid
graph LR
    config[config.py] -->|配置参数| all[所有模块]
    logger[logger.py] -->|日志记录| all

    main[main.py] -->|初始化| dm[data_manager]
    main -->|初始化| pm[position_manager]
    main -->|初始化| st[strategy]
    main -->|初始化| ws[web_server]
    main -->|初始化| tm[thread_monitor]
    main -->|初始化| gtm[grid_trading_manager]
    main -->|初始化| sm[sell_monitor]
    main -->|初始化| cfm[config_manager]

    dm -->|数据| ic[indicator_calculator]
    ic -->|指标| st

    pm -->|持仓信息| st
    pm -->|持仓信息| ws
    pm -->|持仓信息| gtm
    pm -->|持仓信息| sm
    pm -->|交易API| eqt[easy_qmt_trader]

    st -->|交易指令| te[trading_executor]
    te -->|执行交易| eqt

    gtm -->|网格数据| gdb[grid_database]
    gtm -->|交易执行| te
    gtm -->|持仓查询| pm

    sm -->|委托单查询| pm
    sm -->|撤单操作| te

    ws -->|API调用| st
    ws -->|API调用| te
    ws -->|API调用| pm
    ws -->|API调用| cfm
    ws -->|API调用| gtm

    cfm -->|配置读写| db[(SQLite)]

    tm -.监控.-> dm
    tm -.监控.-> pm
    tm -.监控.-> st
    tm -.监控.-> gtm
    tm -.监控.-> sm

    style config fill:#ffd,stroke:#333
    style logger fill:#ffd,stroke:#333
    style main fill:#f9f,stroke:#333,stroke-width:2px
    style tm fill:#faa,stroke:#333,stroke-width:2px
    style gtm fill:#ffc,stroke:#333,stroke-width:2px
```

### 模块职责详解

| 模块 | 职责 | 关键函数 | 依赖 |
|------|------|---------|------|
| **config.py** | 集中配置管理 | `get_account_config()` | 无 |
| **logger.py** | 统一日志管理 | `get_logger()`, `clean_old_logs()` | 无 |
| **main.py** | 系统启动入口 | `main()`, `cleanup()` | 所有模块 |
| **thread_monitor.py** | 线程健康监控 | `register_thread()`, `start()` | logger, config |
| **data_manager.py** | 历史/实时行情获取与行情源健康评分 | `get_market_data()`, `get_market_health_snapshot()`, `is_quote_tradable()` | xtquant.xtdata, Mootdx |
| **indicator_calculator.py** | 技术指标计算 | `calculate_macd()`, `calculate_ma()` | data_manager |
| **position_manager.py** | 持仓管理核心 | `get_all_positions()`, `validate_trading_signal()` | easy_qmt_trader, SQLite |
| **trading_executor.py** | 交易执行器 | `buy_stock()`, `sell_stock()` | easy_qmt_trader |
| **strategy.py** | 交易策略逻辑 | `execute_trading_signal_direct()` | position_manager, trading_executor |
| **web_server.py** | RESTful API服务 | Flask路由 | position_manager, strategy |
| **easy_qmt_trader.py** | QMT API封装 | `order_stock()`, `query_stock_positions()` | xtquant.xttrader |
| **premarket_sync.py** | 盘前同步与初始化 | `start_premarket_sync_scheduler()` | xtquant, position_manager |
| **config_manager.py** | 配置持久化管理 | `save_config()`, `load_config()`, `update_config()` | SQLite |
| **sell_monitor.py** | 卖出委托单监控 | `check_pending_sell_orders()`, `cancel_expired_orders()` | position_manager, trading_executor |
| **grid_trading_manager.py** | 网格交易管理 | `check_grid_buy_signals()`, `check_grid_exit_condition()` | grid_database, position_manager |
| **grid_database.py** | 网格数据持久化 | `create_grid_session()`, `add_grid_trade()` | SQLite |
| **grid_validation.py** | 网格参数校验 | `validate_grid_params()` | config |
| **xtquant_manager/** | HTTP网关（多账户，可选） | `XtQuantServer`, `XtQuantClient`, `XtDataAdapter` | xtquant, fastapi |

> v3.8.9 起，股票代码在行情、交易、Web 与 IPC/RPC 路径统一支持 `.SH` / `.SZ` / `.BJ` 后缀和 `SH.` / `SZ.` / `BJ.` 前缀格式，裸 `920xxx` 会归一为北交所 `.BJ`。web1.0 Flask 统一在 `before_request` 层保护所有 `/api/*`，配置 `QMT_API_TOKEN` 后 GET、写操作和 SSE 都需要 `X-API-Token`。

---

## 线程架构

### 线程关系图

```mermaid
graph TD
    TM[线程监控器<br/>60秒检查一次] -.监控.-> DT
    TM -.监控.-> PT
    TM -.监控.-> ST
    TM -.监控.-> GT

    DT[数据更新线程<br/>60秒/次]
    PT[持仓监控线程<br/>3秒/次]
    ST[策略执行线程<br/>5秒/次]
    GT[网格交易线程<br/>5秒/次]
    SYT[定时同步线程<br/>15秒/次]
    SMT[卖出监控线程<br/>2秒/次]
    WT[Web服务线程<br/>持续运行]

    DT -->|更新行情| MEM[(内存数据库<br/>memory_conn_lock)]
    PT -->|同步持仓| MEM
    PT -->|检测信号| SQ[信号队列]
    ST -->|读取信号| SQ
    ST -->|执行交易| MEM
    GT -->|网格信号检测| GDB[(网格数据库)]
    GT -->|网格交易执行| MEM
    SMT -->|监控委托单| MEM
    SMT -->|超时撤单| QMT[QMT API]
    SYT -->|持久化| DB[(SQLite)]
    WT -->|读取数据| MEM
    WT -->|读取配置| CFG[(配置数据库)]

    style TM fill:#faa,stroke:#333,stroke-width:2px
    style MEM fill:#bbf
    style DB fill:#bfb
    style GDB fill:#ffc
    style CFG fill:#cfc
```

### 线程详细说明

#### 1. 线程监控器 (thread_monitor.py)

**职责**: 检测线程崩溃并自动重启

**工作流程**:
```python
while not stop_flag:
    time.sleep(60)  # 每60秒检查一次

    for thread_name, thread_info in monitored_threads.items():
        thread = thread_info['thread_getter']()  # 使用lambda获取最新对象

        if not thread or not thread.is_alive():
            logger.error(f"检测到 {thread_name} 线程已停止")

            # 检查冷却时间(防止重启风暴)
            if time.time() - last_restart_time > 60:
                restart_func()  # 重启线程
                last_restart_time = time.time()
```

**关键配置**:
- `ENABLE_THREAD_MONITOR`: 启用/禁用线程监控
- `THREAD_CHECK_INTERVAL`: 检查间隔(默认60秒)
- `THREAD_RESTART_COOLDOWN`: 重启冷却时间(默认60秒)

#### 2. 持仓监控线程 (position_manager.py)

**职责**: 同步实盘持仓、更新价格、检测止盈止损信号

**工作流程**:
```python
while not stop_flag:
    # 非交易时段立即跳过
    if not is_trade_time():
        time.sleep(60)
        continue

    # 同步QMT持仓(每10秒一次)
    if time.time() - last_sync_time > 10:
        sync_real_positions_to_memory()

    # 更新当前价格
    update_all_positions_price()

    # 检测止盈止损信号
    for position in get_all_positions():
        signal = check_stop_loss_take_profit(position)
        if signal:
            latest_signals[stock_code] = signal

    time.sleep(3)  # 每3秒循环一次
```

**超时保护**:
```python
try:
    future = executor.submit(update_all_positions_highest_price)
    future.result(timeout=3.0)  # 3秒超时
except TimeoutError:
    logger.warning("API调用超时,跳过本次更新")
```

#### 3. 策略执行线程 (strategy.py)

**职责**: 获取待处理信号、执行交易决策

**工作流程**:
```python
while not stop_flag:
    if not ENABLE_AUTO_OPERATION or not ENABLE_AUTO_TRADING:
        time.sleep(5)
        continue

    # 获取待处理信号
    pending_signals = get_pending_signals()

    for stock_code, signal in pending_signals.items():
        # 验证信号
        if validate_trading_signal(stock_code, signal):
            # 执行交易
            execute_trading_signal_direct(stock_code, signal)
            # 标记已处理
            mark_signal_processed(stock_code)

    time.sleep(5)
```

#### 4. 网格交易线程 (grid_trading_manager.py)

**职责**: 检测网格买入/退出信号、执行网格交易

**工作流程**:
```python
while not stop_flag:
    if not ENABLE_AUTO_OPERATION or not ENABLE_GRID_TRADING or not session.enabled:
        time.sleep(5)
        continue

    # 检查网格买入信号
    for stock_code in stock_pool:
        signal = check_grid_buy_signals(stock_code)
        if signal:
            execute_grid_buy(stock_code, signal)

    # 检查网格退出条件
    active_sessions = get_active_grid_sessions()
    for session in active_sessions:
        if check_grid_exit_condition(session):
            stop_grid_session(session)

    time.sleep(5)
```

**关键配置**:
- `ENABLE_AUTO_OPERATION`: 全局自动操作总开关
- `ENABLE_GRID_TRADING`: 启用/禁用网格交易
- `grid_trading_sessions.enabled`: 单个网格会话自动/暂停开关
- `ENABLE_PAUSE_GRID_AFTER_TAKE_PROFIT_FULL`: 全仓止盈成交确认后暂停同股网格会话
- `GRID_CALLBACK_RATIO`: 回调触发比例(0.5%)
- `GRID_BUY_COOLDOWN` / `GRID_SELL_COOLDOWN`: 买入/卖出冷却时间(秒)

#### 5. 卖出监控线程 (sell_monitor.py)

**职责**: 监控待成交的卖出委托单、超时撤单

**工作流程**:
```python
while not stop_flag:
    if not is_trade_time():
        time.sleep(60)
        continue

    # 检查待成交委托单
    pending_orders = get_pending_sell_orders()

    for order_id, order_info in pending_orders.items():
        # 检查是否超时(默认30秒)
        if time.time() - order_info['create_time'] > SELL_ORDER_TIMEOUT:
            # 撤销委托单
            cancel_order(order_id)
            logger.warning(f"卖出委托单超时撤销: {order_id}")

    time.sleep(2)  # 每2秒检查一次
```

**关键配置**:
- `SELL_ORDER_TIMEOUT`: 委托单超时时间(默认30秒)
- `ENABLE_SELL_MONITOR`: 启用/禁用卖出监控

#### 6. 定时同步线程 (position_manager.py)

**职责**: 将内存数据库的关键字段同步到SQLite

**工作流程**:
```python
while not stop_flag:
    time.sleep(15)  # 每15秒同步一次

    # 同步持久化字段
    for position in get_all_positions():
        cursor.execute("""
            UPDATE positions
            SET open_date=?, profit_triggered=?,
                highest_price=?, stop_loss_price=?
            WHERE stock_code=?
        """, (open_date, profit_triggered, highest_price,
              stop_loss_price, stock_code))

    conn.commit()
```

---

## XtQuantManager 架构（可选模块）

XtQuantManager 是 miniQMT 的可选 HTTP 网关层，通过 RESTful API 封装 xtquant 接口，解决多账户管理和统一超时保护问题。

### 启用开关

```python
# config.py
ENABLE_XTQUANT_MANAGER = False      # False=直连xtquant(默认), True=HTTP路由
XTQUANT_MANAGER_URL = "http://127.0.0.1:8888"
XTQUANT_MANAGER_TOKEN = ""          # 空=本机免认证
```

独立网关服务端 Token 优先级为 `XQM_API_TOKEN > QMT_API_TOKEN > xtquant_manager_config.json/api_token`。生产建议使用环境变量或 `.env`，不要把真实 Token 写入 JSON 明文配置。

### 系统层级

```
miniQMT 主体代码 (position_manager / data_manager)
        ↓ ENABLE_XTQUANT_MANAGER=True 时
XtQuantClient (兼容 easy_qmt_trader 方法签名)
XtDataAdapter  (兼容 xtquant.xtdata 接口)
        ↓ HTTP REST API
XtQuantServer (FastAPI + uvicorn, 127.0.0.1:8888)
        ↓
XtQuantManager (多账号注册表 + 请求分发)
        ↓
XtQuantAccount × N (每账号独立连接 + 健康监控)
        ↓
xtquant API (xttrader + xtdata, 本机QMT客户端)
```

### 三级健康监控

```
Level 0  每30s  is_healthy()    ← 内存状态检查(无I/O)
              │ 不健康
Level 1        ping()           ← 真实探测(get_full_tick, 3s超时)
              │ 失败
Level 2        reconnect()      ← 指数退避重连(60s→3600s)
```

### 何时启用

| 场景 | 建议 |
|------|------|
| 单账户单机运行 | 保持 `False`（默认，零依赖） |
| 多账户并发管理 | 设为 `True` |
| 需要统一可观测指标 | 设为 `True` |
| 网络隔离部署 | 设为 `True`（通过局域网访问） |

**v3.x 网关增强**: 内嵌托管 `web2.0/dist/`（`:8888` 即开即用 + SPA fallback）、提供 Flask 兼容端点（`/api/positions` `/api/status` 等）使 web2.0 网关模式零改造、网关模式动态止盈止损后台线程（`xtquant_manager/stop_profit.py`，复用 position_manager 算法）。详见[在线文档站 · XtQuantManager](https://weihong-su.github.io/miniQMT/xqm/)。

---

## 数据流设计

### 实盘模式数据流

```mermaid
sequenceDiagram
    participant QMT as QMT实盘账户
    participant PM as position_manager
    participant MEM as 内存数据库
    participant DM as data_manager
    participant DB as SQLite数据库

    loop 每10秒
        QMT->>PM: query_stock_positions()
        PM->>MEM: _sync_real_positions_to_memory()
        Note over MEM: volume, available, cost_price
    end

    loop 每60秒
        DM->>DM: get_market_data()
        DM->>MEM: update_all_positions_price()
        Note over MEM: current_price
    end

    loop 每次价格更新
        MEM->>MEM: 计算 market_value, profit_ratio
    end

    loop 每15秒
        MEM->>DB: _sync_memory_to_db()
        Note over DB: 持久化: open_date, profit_triggered, etc.
    end
```

### 模拟模式数据流

```mermaid
sequenceDiagram
    participant UI as Web界面
    participant TE as trading_executor
    participant PM as position_manager
    participant MEM as 内存数据库

    UI->>TE: 模拟买入/卖出指令
    TE->>PM: simulate_buy/sell_position()
    PM->>MEM: 直接修改持仓数据
    Note over MEM: 跳过QMT接口<br/>资金从SIMULATION_BALANCE扣除/增加
    PM->>MEM: 生成模拟订单ID: SIM{timestamp}{counter}
    PM->>PM: _increment_data_version()
    Note over PM: 触发前端数据更新
```

### 数据版本控制机制

```python
class PositionManager:
    def __init__(self):
        self.data_version = 0
        self.version_lock = threading.Lock()

    def _increment_data_version(self):
        """增加数据版本号,触发前端更新"""
        with self.version_lock:
            self.data_version += 1

    def get_all_positions(self):
        """返回持仓数据和版本号"""
        return {
            'positions': self._get_positions_from_memory(),
            'version': self.data_version
        }
```

**前端轮询机制**:
```javascript
let lastVersion = 0;

setInterval(() => {
    fetch('/api/positions')
        .then(res => res.json())
        .then(data => {
            if (data.version > lastVersion) {
                updateUI(data.positions);
                lastVersion = data.version;
            }
        });
}, 1000);  // 每秒检查一次
```

---

## 信号处理机制

### 信号生命周期

```mermaid
stateDiagram-v2
    [*] --> 检测: 持仓监控线程
    检测 --> 写入队列: 发现止盈止损条件
    写入队列 --> 等待处理: latest_signals
    等待处理 --> 验证: 策略执行线程读取
    验证 --> 执行: validate_trading_signal() 通过
    验证 --> 拒绝: 验证失败
    执行 --> 标记已处理: mark_signal_processed()
    标记已处理 --> [*]
    拒绝 --> [*]
```

### 信号验证逻辑

```python
def validate_trading_signal(self, stock_code, signal_type, signal_info):
    """验证交易信号是否仍然有效

    验证项:
    1. 持仓数据一致性
    2. 信号是否过期
    3. 是否已处理(防重复)
    4. 持仓数量是否充足
    """
    # 1. 获取最新持仓
    position = self.get_position(stock_code)
    if not position or position['volume'] <= 0:
        logger.warning(f"持仓已清空,拒绝执行信号: {stock_code}")
        return False

    # 2. 检查信号时间戳
    signal_time = signal_info.get('timestamp', 0)
    if time.time() - signal_time > 60:  # 信号超过60秒视为过期
        logger.warning(f"信号已过期,拒绝执行: {stock_code}")
        return False

    # 3. 检查是否已处理
    if stock_code in self.processed_signals:
        last_process_time = self.processed_signals[stock_code]
        if time.time() - last_process_time < 300:  # 5分钟内不重复执行
            logger.warning(f"信号已处理,拒绝重复执行: {stock_code}")
            return False

    # 4. 验证持仓数量
    required_volume = signal_info.get('volume', 0)
    if position['available'] < required_volume:
        logger.warning(f"可用数量不足,拒绝执行: {stock_code}")
        return False

    return True
```

### 信号类型

| 信号类型 | 触发条件 | 执行动作 | 优先级 | 数据来源 |
|---------|---------|---------|--------|---------|
| **止损** | `profit_ratio <= STOP_LOSS_RATIO` | 全仓卖出 | 最高 | 持仓监控线程 |
| **首次止盈** | `profit_ratio >= INITIAL_TAKE_PROFIT_RATIO` | 卖出60% | 高 | 持仓监控线程 |
| **动态止盈** | `current_price <= 动态止盈位` | 全仓卖出 | 中 | 持仓监控线程 |
| **网格买入** | `price <= 网格触发价` | 按配额买入 | 低 | 网格交易线程 |
| **网格退出** | 满足止盈/止损/超时条件 | 停止网格会话 | 中 | 网格交易线程 |

### 信号冲突处理

**优先级规则**（三级体系）:

| 优先级 | 信号类型 | 说明 |
|--------|---------|------|
| 最高 | `stop_loss` | 可覆盖任何已有信号，并触发强制退出网格会话 |
| 中 | `grid_buy` / `grid_sell` | 不被普通止盈信号覆盖 |
| 低 | `take_profit_initial` / `take_profit_dynamic` | 不能覆盖网格信号 |

**硬优先级机制**（position_manager.py）:
- 检测到 `stop_loss` 时，立即设置 `force_grid_stop = True`
- 在 `signal_lock` **外部**调用 `grid_manager.stop_grid_session()`，避免 `signal_lock → grid_manager.lock` 潜在死锁
- 网格会话在止损信号进入策略线程前已被强制停止
- `take_profit_full` 不强制停止网格；v3.8.9 起仅在成交确认后按 `ENABLE_PAUSE_GRID_AFTER_TAKE_PROFIT_FULL` 暂停同股网格会话，保留会话与账本，避免清仓后继续发新网格单
- v3.9.0 起 `stop_loss`（含 `stop_loss_0` / `stop_loss_1`）成交确认后同样触发该暂停——止损与全仓止盈都卖出 `available` 全量，属同一清仓语义

```python
# position_manager.py - 监控循环信号检测
with self.signal_lock:
    if signal_type == 'stop_loss':
        force_grid_stop = True  # 标记需要强制停止网格
        self.latest_signals[stock_code] = {...}
    elif existing_signal and existing_signal['type'] in ['grid_buy', 'grid_sell']:
        pass  # 不覆盖网格信号
    else:
        self.latest_signals[stock_code] = {...}

# signal_lock 外部执行强制退出（防止锁顺序死锁）
if force_grid_stop and self.grid_manager:
    session = self.grid_manager.sessions.get(normalized_code)
    if session and session.status == 'active':
        self.grid_manager.stop_grid_session(session.id, 'stop_loss')
```

---

## 网格交易架构

### 核心数据模型

网格交易系统基于会话(Session)管理,每个会话代表一只股票的完整网格交易周期。

#### 网格会话生命周期

```mermaid
stateDiagram-v2
    [*] --> active: 创建会话(status=active)
    active --> active: 持续网格买卖
    active --> stopped: 触发退出条件(stop_reason记录原因)
    stopped --> [*]
```

**数据库状态值**（`grid_trading_sessions.status`）:
- `'active'`: 活跃交易中（创建时默认）
- `'stopped'`: 已停止（所有退出路径均写入此状态，具体原因存储在 `stop_reason` 字段）

**常见 stop_reason 值**: `'deviation'`、`'target_profit'`、`'stop_loss'`、`'expired'`、`'position_cleared'`、`'stop_loss_hard'`、`'manual'`、`'init_error'`

### 网格交易工作流程

```mermaid
sequenceDiagram
    participant GT as 网格交易线程
    participant GDB as grid_database
    participant PM as position_manager
    participant TE as trading_executor
    participant QMT as QMT API

    Note over GT: 检查网格买入信号

    GT->>GDB: 获取活跃会话
    GDB-->>GT: active_sessions

    loop 每个股票
        GT->>GT: check_grid_buy_signals()
        alt 满足买入条件
            GT->>GDB: create_grid_session()
            GDB-->>GT: session_id
            GT->>TE: buy_stock()
            TE->>QMT: 下单
            QMT-->>TE: order_id
            TE-->>GT: 买入成功
            GT->>GDB: add_grid_trade(BUY)
            GT->>GDB: update_session_status(ACTIVE)
        end
    end

    Note over GT: 检查网格退出条件

    loop 每个活跃会话
        GT->>GDB: get_session_summary()
        GDB-->>GT: 总买入/总卖出/交易统计
        GT->>GT: check_grid_exit_condition()
        alt 满足退出条件
            GT->>GT: stop_grid_session(reason)
            GT->>GDB: update_session_status(STOPPED)
        end
    end
```

### 网格退出条件

网格会话在以下任一条件满足时退出（按检测顺序）:

| 优先级 | 条件 | 触发阶段 | 公式 | 默认值 | 说明 |
|--------|------|---------|------|--------|------|
| 1 | **偏离度** | 任意阶段 | `max(drift_dev, market_dev) > max_deviation` | 15% | 双重偏离：网格漂移偏离 + 市价偏离，取最大值 |
| 2 | **止盈** | 买卖配对后 | `profit_ratio >= target_profit` (True P&L，需 `sell_count > 0`) | 10% | 必须至少完成1笔买入+1笔卖出后才检测 |
| 2 | **止损** | 仅买入后即可 | `profit_ratio <= stop_loss` (True P&L，需 `buy_count > 0`) | -10% | 允许"仅买未卖"阶段触发，防止单边下跌风险扩大 |
| 3 | **超时** | 任意阶段 | `now > end_time` | 7天 | 会话运行时长超限 |
| 4 | **持仓清空** | 任意阶段 | `volume == 0` | - | 持仓被外部清空（止盈止损策略卖出） |

**说明**: 网格退出仅停止会话与信号，不强制清仓；持仓由其它策略或人工处理。

**独立会话清扫（v3.9.4）**：`sweep_stale_sessions()` 每 `GRID_SESSION_SWEEP_INTERVAL`（默认 60 秒）遍历活跃会话，不依赖当前持仓列表。到期会话无论“自动/暂停”都会退出；自动会话连续两轮确认持仓清空后退出，查询异常或下一轮持仓恢复会重置确认。暂停会话不会因清仓被销毁，以保留全仓止盈/止损后的现场供人工复核。

**止盈与止损的非对称设计**（DESIGN-4）:
- **止盈要求买卖配对**：避免在首次买入后立即因单档亏损触发错误止盈
- **止损允许仅买阶段触发**：防止单边下跌行情中持续分批买入导致风险无限扩大
- **偏离度作为保底**：仅买未卖阶段的极端下跌由偏离度检测（第1步）保护

**双重偏离度检测**:
```python
drift_deviation = session.get_deviation_ratio()           # 网格中心漂移偏离
market_deviation = abs(current_price - current_center) / current_center  # 市价偏离
deviation = max(drift_deviation, market_deviation)         # 取最大值
```

**强制退出（硬优先级）**: 当普通持仓触发止损信号时，在 `signal_lock` 外立即调用 `stop_grid_session()`，避免锁顺序死锁，确保网格会话在止损执行前完全停止。全仓止盈则采用更温和的联动：`take_profit_full` 成交确认后默认只暂停同股网格会话（`grid_trading_sessions.enabled=False`），不停止或删除会话。

### 网格盈亏计算

#### 单笔交易盈亏

```python
# 买入成本
buy_cost = buy_price * volume + commission

# 卖出收益
sell_revenue = sell_price * volume - commission

# 单笔盈亏
single_profit = sell_revenue - buy_cost
```

#### 会话总盈亏

```python
# True P&L = Realized + Unrealized
open_grid_volume = total_buy_volume - total_sell_volume
realized = total_sell_amount - total_buy_amount
unrealized = open_grid_volume * current_price
true_pnl = realized + unrealized

# 盈亏比例（退出判断口径，基于最大投入）
profit_ratio = true_pnl / max_investment
```

**降级路径（旧会话无 volume 数据）**:
```python
if no_volume_data:
    if position_volume > 0 and current_price > 0:
        # 以持仓市值为分母，避免单次买入即触发止损
        profit_ratio = (total_sell_amount - total_buy_amount) / (position_volume * current_price)
    else:
        # 无持仓快照时回退到 max_investment 口径
        profit_ratio = (total_sell_amount - total_buy_amount) / max_investment
```

### 网格买卖信号触发逻辑

**三级网格价格**:
```
lower = current_center_price × (1 - price_interval)
center = current_center_price
upper = current_center_price × (1 + price_interval)
```

**买入触发**:
1. 价格穿越 `lower` 向下 → 等待回调（`waiting_callback=True`）
2. 价格从谷值反弹 ≥ `callback_ratio`（默认0.5%）→ 触发买入

**卖出触发**:
1. 价格穿越 `upper` 向上 → 等待回调（`waiting_callback=True`）
2. 价格从峰值下跌 ≥ `callback_ratio`（默认0.5%）→ 触发卖出

**每次交易后重建网格**:
```python
current_center_price = trigger_price  # 以成交价为新中心
tracker.reset(trigger_price)          # 重置价格追踪器
```

**关键配置**:
```python
GRID_DEFAULT_PRICE_INTERVAL = 0.05   # 价格间隔5%
GRID_DEFAULT_POSITION_RATIO = 0.25   # 每档交易持仓25%
GRID_CALLBACK_RATIO = 0.005          # 回调触发比例0.5%
GRID_BUY_COOLDOWN = 300              # 买入冷却时间(秒)
GRID_SELL_COOLDOWN = 300             # 卖出冷却时间(秒)
GRID_LEVEL_COOLDOWN = 60             # 同档位冷却时间(秒)
GRID_MAX_DEVIATION_RATIO = 0.15      # 最大偏离度15%
GRID_TARGET_PROFIT_RATIO = 0.10      # 目标盈利10%
GRID_STOP_LOSS_RATIO = -0.10         # 止损-10%
GRID_DEFAULT_DURATION_DAYS = 7       # 默认运行7天
```

### 网格实盘交易机制

模拟模式在内存中即时撮合；**实盘模式**（`ENABLE_SIMULATION_MODE = False`）则以「**成交回报为准**」重构订单闭环，应对委托被拒、部分成交、撤单、滑点、涨跌停封板等真实场景。

```mermaid
sequenceDiagram
    participant GT as 网格线程
    participant EX as trading_executor
    participant QMT as QMT xttrader
    participant CB as 成交/委托回调
    participant GDB as grid_database

    GT->>GT: _validate_grid_signal_before_execute()
    Note over GT: 信号有效期60s + 价格漂移1% 复核
    GT->>GT: _check_tradable()
    Note over GT: 涨跌停/停牌防护
    GT->>EX: 对手价下单(买卖三价)
    EX->>QMT: order_stock()
    QMT-->>GT: order_id
    GT->>GDB: _register_pending_grid_order() 登记 grid_orders
    QMT-->>CB: 成交回报
    CB->>GDB: handle_deal_callback() 事务落账
    Note over GDB: grid_trades + sessions统计<br/>+ grid_orders状态 + grid_lots/matches账本
```

| 机制 | 配置项 | 说明 |
|------|--------|------|
| **委托成交确认** | `GRID_CONFIRM_LIVE_ORDER_BY_DEAL` | 下单先登记 `grid_orders`，成交回报到达再落账；`trade_id` 幂等去重，部分成交累计 |
| **对手价下单** | `GRID_USE_COUNTERPARTY_PRICE` `..._BUFFER_RATIO` | 买取卖三价/卖取买三价提高成交率；按风险价 `reserved_price` 预占资金防超 `max_investment` |
| **涨跌停/停牌防护** | `GRID_ENABLE_PRICE_LIMIT_GUARD` `GRID_PRICE_LIMIT_EPS` | `_check_tradable` 封板/停牌跳过；涨跌停价获取失败 fail-open |
| **信号执行前复核** | `GRID_SIGNAL_MAX_AGE_SECONDS` `..._PRICE_DRIFT_RATIO` | 超龄(60s)/价格漂移(1%)信号丢弃 |
| **启动对账** | — | 重启从 `grid_orders` 恢复未完成委托，查券商当日成交/委托补记差异 |
| **对手方预留** | — | 下单计划扣除待成交委托占用的资金(买)/持仓(卖)，防锁外窗口期重复下单 |

**真实盈亏账本与统一视图**：`grid_lots`（买入批次）+ `grid_lot_matches`（LIFO 最近优先配对）记录每笔买卖配对，`get_pnl_snapshot` 按数据可用性分级输出盈亏：

| 方法 | 触发条件 |
|------|---------|
| `ledger_true_pnl` | 账本可用（最准确，LIFO 已实现 + 未实现） |
| `memory_true_pnl` | 有会话买卖量 + 行情价（现金流 + 浮动市值估算） |
| `cash_flow_legacy` / `fallback_market_value_ratio` | 仅现金流 / 仅持仓市值（降级，标记 `is_degraded`） |

### 线程安全保护

网格数据库操作使用独立锁保护:

```python
class GridDatabase:
    def __init__(self):
        self.db_lock = threading.Lock()

    def create_grid_session(self, ...):
        with self.db_lock:
            cursor.execute("INSERT INTO grid_trading_sessions ...")
            conn.commit()
```

内存数据库操作使用 `memory_conn_lock`:

```python
# position_manager.py
with self.memory_conn_lock:
    cursor.execute("UPDATE positions SET ...")
    memory_conn.commit()
```

---

## 数据库设计

### 表结构

#### positions (持仓表)

```sql
CREATE TABLE positions (
    stock_code TEXT PRIMARY KEY,       -- 股票代码
    stock_name TEXT,                   -- 股票名称
    volume REAL,                       -- 持仓数量(来自QMT)
    available REAL,                    -- 可用数量(来自QMT)
    cost_price REAL,                   -- 成本价(来自QMT)
    base_cost_price REAL,              -- 基础成本价
    current_price REAL,                -- 当前价(来自行情接口)
    market_value REAL,                 -- 市值(计算得出)
    profit_ratio REAL,                 -- 盈亏比例(计算得出)
    last_update TIMESTAMP,             -- 最后更新时间
    open_date TIMESTAMP,               -- 开仓日期(持久化)
    profit_triggered BOOLEAN,          -- 是否触发首次止盈(持久化)
    highest_price REAL,                -- 历史最高价(持久化)
    stop_loss_price REAL,              -- 止损价(持久化)
    profit_breakout_triggered BOOLEAN, -- 是否触发突破止盈(持久化)
    breakout_highest_price REAL        -- 突破后最高价(持久化)
)
```

**字段说明**:
- **来自QMT实盘**: `stock_code`, `volume`, `available`, `cost_price` (每10秒同步)
- **来自行情接口**: `current_price` (实时更新)
- **计算得出**: `market_value`, `profit_ratio` (价格更新时重新计算)
- **持久化字段**: `open_date`, `profit_triggered`, `highest_price`, `stop_loss_price`, `profit_breakout_triggered`, `breakout_highest_price` (策略触发时更新并立即同步到SQLite)

#### trade_records (交易记录表)

```sql
CREATE TABLE trade_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    stock_code TEXT NOT NULL,              -- 股票代码
    trade_type TEXT NOT NULL,              -- BUY, SELL
    price REAL NOT NULL,                   -- 交易价格
    volume INTEGER NOT NULL,               -- 交易数量
    amount REAL NOT NULL,                  -- 交易金额
    trade_id TEXT,                         -- 订单ID
    strategy TEXT,                         -- 策略标识
    trade_time TIMESTAMP DEFAULT CURRENT_TIMESTAMP,  -- 交易时间
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
)
```

**trade_id格式**:
- 实盘: QMT API返回的真实订单号
- 模拟: `SIM{timestamp}{counter}` (例: `SIM170123456789001`)

#### stock_daily_data (历史K线数据表)

```sql
CREATE TABLE stock_daily_data (
    stock_code TEXT,
    stock_name TEXT,
    date TEXT,
    open REAL,
    high REAL,
    low REAL,
    close REAL,
    volume REAL,
    amount REAL,
    PRIMARY KEY (stock_code, date)
)
```

#### grid_trading_sessions (网格会话表)

```sql
CREATE TABLE grid_trading_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    stock_code TEXT NOT NULL,              -- 股票代码
    status TEXT NOT NULL DEFAULT 'active', -- 会话状态: active | stopped

    -- 价格配置
    center_price REAL NOT NULL,            -- 初始中心价格
    current_center_price REAL,             -- 当前中心价格(每次交易后重建)
    price_interval REAL NOT NULL DEFAULT 0.05,  -- 价格间隔(5%)

    -- 交易配置
    position_ratio REAL NOT NULL DEFAULT 0.25,  -- 每档交易比例(25%)
    callback_ratio REAL NOT NULL DEFAULT 0.005, -- 回调触发比例(0.5%)

    -- 资金配置
    max_investment REAL NOT NULL,          -- 最大投入金额
    current_investment REAL DEFAULT 0,     -- 当前已投入金额

    -- 退出配置
    max_deviation REAL DEFAULT 0.15,       -- 最大偏离度(15%)
    target_profit REAL DEFAULT 0.10,       -- 目标盈利(10%, 需sell_count>0)
    stop_loss REAL DEFAULT -0.10,          -- 止损比例(-10%)

    -- 统计数据
    trade_count INTEGER DEFAULT 0,         -- 总交易次数
    buy_count INTEGER DEFAULT 0,           -- 买入次数
    sell_count INTEGER DEFAULT 0,          -- 卖出次数
    total_buy_amount REAL DEFAULT 0,       -- 累计买入金额
    total_sell_amount REAL DEFAULT 0,      -- 累计卖出金额
    total_buy_volume INTEGER DEFAULT 0,    -- 累计买入股数(真实盈亏计算用)
    total_sell_volume INTEGER DEFAULT 0,   -- 累计卖出股数

    -- 时间戳
    start_time TEXT NOT NULL,              -- 会话开始时间
    end_time TEXT NOT NULL,                -- 会话预定结束时间
    stop_time TEXT,                        -- 实际停止时间
    stop_reason TEXT,                      -- 停止原因

    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP,

    -- 分类信息
    risk_level TEXT DEFAULT 'moderate',    -- 风险等级
    template_name TEXT                     -- 使用的模板名称
)
```

**状态转换**:

| 当前状态 | 触发事件 | 下一状态 | stop_reason |
|---------|---------|---------|-------------|
| `active` | 达到目标盈利(需买卖配对) | `stopped` | `'target_profit'` |
| `active` | 触发止损 | `stopped` | `'stop_loss'` |
| `active` | 偏离度超限 | `stopped` | `'deviation'` |
| `active` | 持仓被清空 | `stopped` | `'position_cleared'` |
| `active` | 会话超时 | `stopped` | `'expired'` |
| `active` | 持仓止损硬优先级强制停止 | `stopped` | `'stop_loss_hard'` |
| `active` | Web API手动停止 | `stopped` | `'manual'` |

#### grid_trades (网格交易记录表)

```sql
CREATE TABLE grid_trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL,           -- 所属会话ID
    stock_code TEXT NOT NULL,              -- 股票代码
    trade_type TEXT NOT NULL,              -- BUY / SELL
    grid_level REAL NOT NULL,              -- 网格触发价位
    trigger_price REAL NOT NULL,           -- 实际触发价格
    volume INTEGER NOT NULL,               -- 成交数量
    amount REAL NOT NULL,                  -- 成交金额
    peak_price REAL,                       -- 价格追踪峰值
    valley_price REAL,                     -- 价格追踪谷值
    callback_ratio REAL,                   -- 实际回调比例
    trade_id TEXT,                         -- QMT订单ID
    trade_time TEXT NOT NULL,              -- 成交时间
    grid_center_before REAL,               -- 交易前网格中心价
    grid_center_after REAL,                -- 交易后网格中心价
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (session_id) REFERENCES grid_trading_sessions(id) ON DELETE CASCADE
)
```

**trade_type 说明**:
- `BUY`: 网格买入(低吸)
- `SELL`: 网格卖出(高抛)

#### grid_orders (网格委托表，实盘订单闭环)

```sql
CREATE TABLE grid_orders (
    order_id TEXT PRIMARY KEY,             -- 委托ID(券商返回)
    session_id INTEGER NOT NULL,           -- 所属会话ID
    stock_code TEXT NOT NULL,
    side TEXT NOT NULL,                    -- BUY / SELL
    status TEXT NOT NULL DEFAULT 'submitted',
        -- submitted | partial_filled | filled | canceled
        -- | rejected | cancel_requested | cancel_failed ...
    requested_volume INTEGER NOT NULL,     -- 委托数量
    expected_price REAL NOT NULL,          -- 期望价格
    reserved_price REAL,                   -- 对手价资金预占风险价
    filled_volume INTEGER DEFAULT 0,       -- 已成交数量
    filled_amount REAL DEFAULT 0,          -- 已成交金额
    last_error TEXT,                       -- 最近错误信息
    submitted_at TEXT NOT NULL,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
    raw_signal TEXT,                       -- 触发信号(JSON)
    FOREIGN KEY (session_id) REFERENCES grid_trading_sessions(id) ON DELETE CASCADE
)
```

**用途**: 实盘下单后登记待确认委托，成交回报 `handle_deal_callback` 到达后再落账并重建网格；系统重启时据此对账恢复未完成委托。

#### grid_lots (网格买入批次表，LIFO 库存)

```sql
CREATE TABLE grid_lots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL,
    stock_code TEXT NOT NULL,
    buy_trade_id TEXT NOT NULL,            -- 买入成交ID
    buy_order_id TEXT,                     -- 买入委托ID
    buy_price REAL NOT NULL,
    original_volume INTEGER NOT NULL,      -- 买入数量
    remaining_volume INTEGER NOT NULL,     -- 剩余未卖数量
    realized_volume INTEGER DEFAULT 0,     -- 已卖出数量
    buy_amount REAL NOT NULL,
    opened_at TEXT NOT NULL,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
    status TEXT NOT NULL DEFAULT 'open',   -- open | closed
    FOREIGN KEY (session_id) REFERENCES grid_trading_sessions(id) ON DELETE CASCADE
)
```

#### grid_lot_matches (LIFO 配对表，真实盈亏)

```sql
CREATE TABLE grid_lot_matches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL,
    stock_code TEXT NOT NULL,
    buy_lot_id INTEGER,                    -- 对应买入批次(NULL=底仓卖出)
    sell_trade_id TEXT NOT NULL,
    sell_order_id TEXT,
    match_type TEXT NOT NULL DEFAULT 'matched',  -- matched | unmatched
    volume INTEGER NOT NULL,
    buy_price REAL,
    sell_price REAL NOT NULL,
    buy_amount REAL DEFAULT 0,
    sell_amount REAL NOT NULL,
    realized_pnl REAL DEFAULT 0,           -- (sell_price - buy_price) × volume
    matched_at TEXT NOT NULL,
    FOREIGN KEY (session_id) REFERENCES grid_trading_sessions(id) ON DELETE CASCADE,
    FOREIGN KEY (buy_lot_id) REFERENCES grid_lots(id) ON DELETE SET NULL
)
```

**账本用途**: `grid_lots` + `grid_lot_matches` 按 LIFO 最近优先逐笔配对卖出与买入，计算真实已实现/未实现盈亏，供 `get_pnl_snapshot` 统一盈亏视图使用。普通卖出优先匹配最近买入批次；先卖后买的底仓回补优先匹配最近未回补卖出，贴近网格策略闭环（详见[网格实盘交易机制](#网格实盘交易机制)）。

> 此外 `grid_config_templates` 表持久化用户保存的网格参数模板；`init_risk_level_templates()` 预置「激进型网格 / 稳健型网格 / 保守型网格」三档风险模板。

#### system_config (系统配置表)

```sql
CREATE TABLE system_config (
    config_key TEXT PRIMARY KEY,          -- 配置键名
    config_value TEXT,                    -- 配置值(JSON序列化)
    config_type TEXT,                     -- 数据类型: string/int/float/bool/json
    description TEXT,                     -- 配置说明
    update_time TIMESTAMP DEFAULT CURRENT_TIMESTAMP,  -- 最后更新时间
    updated_by TEXT DEFAULT 'system'      -- 更新来源
)
```

**用途**: 支持通过 Web API 动态更新配置,无需重启系统。

**常用配置键**:
```
ENABLE_AUTO_OPERATION            -- 全局自动操作总开关
ENABLE_AUTO_TRADING              -- 非网格自动策略开关
ENABLE_GRID_TRADING              -- 网格交易分开关
STOP_LOSS_RATIO                  -- 止损比例
INITIAL_TAKE_PROFIT_RATIO        -- 首次止盈比例
GRID_DEFAULT_PRICE_INTERVAL      -- 网格价格间隔
```

#### config_history (配置历史表)

```sql
CREATE TABLE config_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    config_key TEXT NOT NULL,             -- 配置键名
    old_value TEXT,                       -- 修改前的值
    new_value TEXT,                       -- 修改后的值
    change_time TIMESTAMP DEFAULT CURRENT_TIMESTAMP,  -- 修改时间
    changed_by TEXT,                      -- 修改来源(web_api/system)
    change_reason TEXT                    -- 修改原因
)
```

**用途**: 记录所有配置变更历史,支持审计和回滚。

---

## 性能优化

### 1. 查询频率优化

**优化前**:
```python
# QMT持仓查询: 每3秒一次
# SQLite同步: 每5秒一次
# CPU占用: 非交易时段 ~30%
```

**优化后**:
```python
# QMT持仓查询: 每10秒一次 (↓70% API调用)
QMT_POSITION_QUERY_INTERVAL = 10.0

# SQLite同步: 每15秒一次 (↓67% I/O操作)
POSITION_SYNC_INTERVAL = 15.0

# 非交易时段立即跳过
if not is_trade_time():
    time.sleep(60)
    continue

# CPU占用: 非交易时段 <2% (↓93%)
```

### 2. 超时保护

```python
from concurrent.futures import ThreadPoolExecutor, TimeoutError

executor = ThreadPoolExecutor(max_workers=1)

try:
    future = executor.submit(expensive_api_call)
    result = future.result(timeout=3.0)  # 3秒超时
except TimeoutError:
    logger.warning("API调用超时,跳过本次更新")
    # 继续执行,不阻塞循环
```

### 3. 缓存机制

```python
CACHE_CONFIG = {
    'positions_ttl': 5.0,      # 持仓数据缓存5秒
    'quotes_ttl': 3.0,         # 行情数据缓存3秒
    'max_cache_size': 100
}

class DataCache:
    def __init__(self):
        self.cache = {}
        self.cache_time = {}

    def get(self, key, ttl):
        if key in self.cache:
            if time.time() - self.cache_time[key] < ttl:
                return self.cache[key]
        return None

    def set(self, key, value):
        self.cache[key] = value
        self.cache_time[key] = time.time()
```

### 4. HTTP版本号机制

**前端只在版本号变化时更新UI**:
```javascript
// 减少无效数据传输
if (data.version > lastVersion) {
    updateUI(data.positions);  // 仅在数据变化时更新
    lastVersion = data.version;
}
```

### 5. 数据库索引

```sql
-- 为高频查询字段添加索引
CREATE INDEX idx_positions_code ON positions(stock_code);
CREATE INDEX idx_trade_records_time ON trade_records(trade_time);
CREATE INDEX idx_trade_records_code ON trade_records(stock_code);
CREATE INDEX idx_grid_sessions_stock ON grid_trading_sessions(stock_code);
CREATE INDEX idx_grid_sessions_status ON grid_trading_sessions(status);
CREATE INDEX idx_grid_trades_session ON grid_trades(session_id);
CREATE INDEX idx_grid_orders_status ON grid_orders(status);
CREATE INDEX idx_grid_lots_session_status ON grid_lots(session_id, status);
CREATE INDEX idx_config_history_key ON config_history(config_key);
```

### 6. 内存数据库并发优化

**问题**: 多线程并发访问内存数据库导致 `sqlite3.OperationalError: database is locked`

**解决方案**: 为所有内存数据库操作添加 `memory_conn_lock` 保护

```python
class PositionManager:
    def __init__(self):
        self.memory_conn_lock = threading.Lock()  # 内存数据库锁

    def update_position_price(self, stock_code, current_price):
        """更新持仓价格(加锁保护)"""
        with self.memory_conn_lock:
            cursor = self.memory_conn.cursor()
            cursor.execute("""
                UPDATE positions
                SET current_price=?, market_value=?, profit_ratio=?
                WHERE stock_code=?
            """, (current_price, market_value, profit_ratio, stock_code))
            self.memory_conn.commit()
```

**修复范围**: 在 `position_manager.py` 中16处内存数据库操作均已加锁保护。

### 7. data_manager 数据插入优化

**问题**: `REPLACE INTO` 使用 numpy 类型参数导致 SQLite 绑定错误

```python
# ❌ 错误: numpy.float64 无法正确绑定
cursor.execute("REPLACE INTO stock_daily_data VALUES (?,?,?,?,?,?,?,?,?)",
               (stock_code, stock_name, date,
                df['open'][i],    # numpy.float64
                df['high'][i],    # numpy.float64
                ...))
```

**解决方案**: 转换为 Python 原生类型

```python
# ✅ 正确: 转换为 float
cursor.execute("REPLACE INTO stock_daily_data VALUES (?,?,?,?,?,?,?,?,?)",
               (stock_code, stock_name, date,
                float(df['open'].iloc[i]),
                float(df['high'].iloc[i]),
                float(df['low'].iloc[i]),
                float(df['close'].iloc[i]),
                float(df['volume'].iloc[i]),
                float(df['amount'].iloc[i])))
```

**效果**: 消除数据插入时的类型错误,提升数据同步稳定性。

### 8. 日志优化配置

**问题**: 大量DEBUG日志影响性能和可读性

**优化策略**:

```python
# config.py - 生产环境配置
LOG_LEVEL = "INFO"  # 仅记录INFO及以上级别
DEBUG = False       # 关闭调试模式

# 关键路径使用DEBUG,正常路径使用INFO
logger.debug(f"循环 #{loop_count}: 当前价格 {current_price}")  # 高频日志
logger.info(f"检测到止盈信号: {stock_code}")  # 关键事件
```

**日志与运行数据管理**:
- 主日志按 10 MiB 大小轮转，保留 5 份备份；按账号启动时写入 `logs/account_<账号>.log`
- 顶层旧日志按文件修改时间清理，默认 30 天；持续写入的文件由大小轮转限制体积
- `maintenance.py` 每日非交易时段清理历史数据，并调用 `runtime_retention.py` 管理回归备份和已结束测试产物
- `run_events` 过期后先按月归档、校验内容再删除；成功实盘买入历史保留以保护永久防重
- 手动清理默认预览：`python scripts/cleanup_runtime_artifacts.py --report logs/cleanup_preview.json`，完整规则见[无人值守运行](https://weihong-su.github.io/miniQMT/miniqmt/unattended/#runtime-retention)

---

## 附录

### A. 关键配置参数

#### 系统开关

| 配置项 | 默认值 | 说明 |
|-------|--------|------|
| `ENABLE_SIMULATION_MODE` | `True` | 模拟/实盘切换 |
| `ENABLE_AUTO_OPERATION` | `False` | 全局自动操作总开关 |
| `ENABLE_AUTO_TRADING` | `False` | 非网格自动策略执行开关 |
| `ENABLE_THREAD_MONITOR` | `True` | 线程健康监控 |
| `ENABLE_GRID_TRADING` | `True` | 网格交易功能开关 |
| `ENABLE_PAUSE_GRID_AFTER_TAKE_PROFIT_FULL` | `True` | 全仓止盈 `take_profit_full` 成交确认后暂停同股网格会话 |
| `ENABLE_SELL_MONITOR` | `True` | 卖出监控功能开关 |
| `ENABLE_XTQUANT_MANAGER` | `False` | XtQuantManager HTTP网关（多账户） |
| `WEB_PUBLIC_MODE` | `False` | 公网映射/反向代理 fail-closed 模式，Token 为空时也拒绝 `/api/*` |
| `ENABLE_HEARTBEAT_LOG` | `True` | 心跳日志（每30分钟输出系统状态） |
| `ENABLE_PREMARKET_XTQUANT_REINIT` | `True` | 盘前9:25自动重新初始化xtquant |
| `DEBUG` | `False` | 调试模式 |

#### 线程相关

| 配置项 | 默认值 | 说明 |
|-------|--------|------|
| `MONITOR_LOOP_INTERVAL` | `3` | 持仓监控循环间隔(秒) |
| `MONITOR_CALL_TIMEOUT` | `8.0` | API调用超时(秒) |
| `QMT_POSITION_QUERY_INTERVAL` | `10.0` | QMT持仓查询间隔(秒) |
| `POSITION_SYNC_INTERVAL` | `15.0` | SQLite同步间隔(秒) |
| `THREAD_CHECK_INTERVAL` | `60` | 线程监控检查间隔(秒) |
| `THREAD_RESTART_COOLDOWN` | `60` | 线程重启冷却时间(秒) |

#### 止盈止损

| 配置项 | 默认值 | 说明 |
|-------|--------|------|
| `STOP_LOSS_RATIO` | `-0.075` | 止损比例(-7.5%) |
| `INITIAL_TAKE_PROFIT_RATIO` | `0.06` | 首次止盈比例(6%) |
| `INITIAL_TAKE_PROFIT_RATIO_PERCENTAGE` | `0.6` | 首次止盈卖出比例(60%) |
| `DYNAMIC_TAKE_PROFIT` | `[(0.05, 0.96), ...]` | 动态止盈阶梯 |

#### 网格交易

| 配置项 | 默认值 | 说明 |
|-------|--------|------|
| `GRID_DEFAULT_PRICE_INTERVAL` | `0.05` | 默认价格间隔(5%) |
| `GRID_DEFAULT_POSITION_RATIO` | `0.25` | 默认每档交易比例(25%) |
| `GRID_REQUIRE_PROFIT_TRIGGERED` | `False` | 是否要求持仓已首次止盈后才能启动网格；默认不要求 |
| `GRID_CALLBACK_RATIO` | `0.005` | 回调触发比例(0.5%) |
| `GRID_BUY_COOLDOWN` | `300` | 买入冷却时间(秒) |
| `GRID_SELL_COOLDOWN` | `300` | 卖出冷却时间(秒) |
| `GRID_LEVEL_COOLDOWN` | `60` | 同档位冷却时间(秒) |
| `GRID_MAX_DEVIATION_RATIO` | `0.15` | 最大偏离度(15%) |
| `GRID_TARGET_PROFIT_RATIO` | `0.10` | 目标盈利比例(10%) |
| `GRID_STOP_LOSS_RATIO` | `-0.10` | 止损比例(-10%) |
| `GRID_DEFAULT_DURATION_DAYS` | `7` | 默认运行天数 |
| `GRID_DEFAULT_MAX_INVESTMENT_RATIO` | `0.5` | 默认最大投入为持仓市值50% |
| `GRID_CONFIRM_LIVE_ORDER_BY_DEAL` | `True` | 实盘以成交回报为准更新统计 |
| `GRID_SIGNAL_MAX_AGE_SECONDS` | `60` | 网格信号最长有效期(秒) |
| `GRID_SIGNAL_MAX_PRICE_DRIFT_RATIO` | `0.01` | 执行前最大容忍价格偏离(1%) |
| `GRID_USE_COUNTERPARTY_PRICE` | `True` | 对手价下单(买卖三价) |
| `GRID_COUNTERPARTY_BUY_PRICE_BUFFER_RATIO` | `0.02` | 对手价买入资金预占缓冲(2%) |
| `GRID_ENABLE_PRICE_LIMIT_GUARD` | `True` | 涨跌停/停牌防护 |
| `GRID_PRICE_LIMIT_EPS` | `0.001` | 涨跌停判定容差(元) |
| `ENABLE_PAUSE_GRID_AFTER_TAKE_PROFIT_FULL` | `True` | 全仓止盈成交确认后暂停同股活跃网格会话，保留会话与账本 |

#### 行情源健康评分

| 配置项 | 默认值 | 说明 |
|-------|--------|------|
| `MARKET_HEALTH_ENABLED` | `True` | 启用行情源健康评分 |
| `MARKET_HEALTH_OBSERVE_ONLY` | `False` | 默认严格门禁：按评分和数据源策略拦截不可信行情；设为 `True` 时仅观察不拦截 |
| `MARKET_HEALTH_WINDOW_SECONDS` | `300` | 统计窗口(秒) |
| `MARKET_HEALTH_MAX_EVENTS` | `100` | 单组合最大事件数 |
| `MARKET_HEALTH_MIN_EVENTS` | `3` | 最少样本数，低于该值显示 unknown |
| `MARKET_HEALTH_HEALTHY_SCORE` | `80` | healthy 阈值 |
| `MARKET_HEALTH_DEGRADED_SCORE` | `60` | degraded 阈值 |
| `MARKET_HEALTH_UNSTABLE_SCORE` | `40` | unstable 阈值 |
| `MARKET_HEALTH_TRADING_MIN_SCORE` | `70` | 严格模式下可交易最低分 |
| `MARKET_HEALTH_ALLOW_MOOTDX_FOR_TRADING` | `False` | 严格模式下是否允许 Mootdx 兜底行情参与交易 |

#### 委托单管理

| 配置项 | 默认值 | 说明 |
|-------|--------|------|
| `SELL_ORDER_TIMEOUT` | `30` | 卖出委托单超时时间(秒) |
| `ORDER_CHECK_INTERVAL` | `2` | 委托单检查间隔(秒) |
| `MAX_CANCEL_RETRIES` | `3` | 撤单最大重试次数 |

### B. 线程启动顺序

1. **main.py** 启动
2. **data_manager** 初始化并启动数据更新线程
3. **position_manager** 初始化并启动持仓监控线程、定时同步线程
4. **strategy** 初始化并启动策略执行线程
5. **grid_trading_manager** 初始化并启动网格交易线程(如果 `ENABLE_GRID_TRADING=True`)
6. **sell_monitor** 初始化并启动卖出监控线程(如果 `ENABLE_SELL_MONITOR=True`)
7. **web_server** 启动Web服务
8. **thread_monitor** 启动线程监控器(最后启动,监控其他线程)

### C. 优雅关闭顺序

1. **Web服务器** → 停止接收新请求
2. **线程监控器** → 停止监控循环,避免误触发重启
3. **业务线程** → 停止数据更新、持仓监控、策略执行、网格交易、卖出监控
4. **核心模块** → 按依赖顺序关闭(策略→执行器→数据管理器/数据库)
5. **数据库连接** → 关闭内存数据库和SQLite连接

**关键要点**:
- 每个关闭步骤都有独立的异常处理
- 单个步骤失败不影响其他资源清理
- 线程监控器必须先于业务线程关闭
- 详见[在线文档站 · 无人值守运行](https://weihong-su.github.io/miniQMT/miniqmt/unattended/)

---

**文档版本**: v2.7
**最后更新**: 2026-12-11
**维护者**: miniQMT Team

### 变更记录

| 版本 | 日期 | 变更说明 |
|------|------|---------|
| v2.7 | 2026-12-11 | 自动买入常驻与只读子进程、持久化任务/请求防重、尾盘缓存预热、维护预算及恢复任务边界 |
| v2.6 | 2026-12-03 | 同步 v3.9.8：网格卖出以 LIFO `open_cost` 同步 `current_investment`、大 QMT 连续快照失败退避与 VBA 形态缓存、IPC 线性退避重试、单股停顿健康隔离与心跳独立行、盘前集合竞价快照等待、滑点取整、活动主日志保护及 Agent 技能集 |
| v2.5 | 2026-11-27 | 同步 v3.9.7：IPC 原生账户与行情、启动回报时序、单例发布、跨日聚合防重、内部自动买入预占与 Web 状态区分 |
| v2.4 | 2026-10-31 | 同步 v3.9.6：部分成交持续跟踪与撤单余量重挂；限价委托及可卖量校验；网格回调与异步重挂解耦；Web 受限提示和本地样式；运行事件归档、模拟记录清理及回归备份/测试产物有限保留 |
| v2.3 | 2026-10-15 | 同步 v3.9.5：交易日判定收敛到唯一日历 `trade_calendar.py`（长假不再被当成交易日）；修复**推送通道失效下的成交流水缺失** —— 分笔成交逐笔落库（原首笔命中即返回，实盘 3600 股只记 800 股）、新增当日成交对账补流水 `reconcile_missing_trades()`（同时兜住外部成交：实盘 002961 买入 5700 股原无流水）、`parse_deal_time` 接住 `pandas.Timestamp` 不再让补记时刻冒充成交时间；首次止盈卖出量改按执行时刻可用持仓重算（实盘曾按过期快照卖成 84%）；网格卖出冷却的价格豁免时间门 150 秒 → 30 秒；委托超时检查前置到空仓 `continue` 之前（清仓后流水丢失） |
| v2.2 | 2026-09-30 | 同步 v3.9.4：新增独立网格会话清扫，修复到期/清仓会话因脱离持仓遍历而无法退出；净值快照拒绝半残资产读数；手续费估算收口到单一入口并按实盘证据校准；自动买入增加安全过滤、fail-safe 防重和模拟运行；Tushare 休市空区间按健康事件处理；MACD 技术指标卖出提示按股票/日期降噪且不污染执行去重状态 |
| v2.1 | 2026-09-19 | 同步 v3.9.3：修复三个同源的**持仓状态失真**缺陷 —— 动态止盈止损价被 `positions_cache` 10 秒陈旧快照回传覆盖导致止盈位回退（实盘 301085 由 72.34 退回 72.13）、持仓快照在非交易时段写出陈旧数据（`write_position_snapshot` 取数前强制回源，刷不到实盘时如实标 `memory_db_stale`）、裸写 `positions_cache = None` 造成 10 秒「假空」窗口致监控静默停摆（统一走 `_invalidate_positions_cache()`）；交易日志 ID 术语按 `xtquant/xttype.py` 收敛为委托号/柜台编号/成交编号/流水号四者互斥；统一仓库行尾为 LF 并新增 `.gitattributes` 锁定 |
| v2.0 | 2026-09-14 | 同步 v3.9.2：修复 v3.9.1 引入的**成交流水漏提交共享连接**缺陷（`record_trade(conn=...)` 契约为 `owns_conn` 才提交，调用方未接手，写事务永久悬在 `data_manager` 共享连接上持有 RESERVED 锁，全库写入 `database is locked`）；修复四处 SQLite 连接泄漏（`close()` 在 `try` 主体内，traceback 留存时击穿引用计数回收）、网格落账嵌套事务被内层 `commit` 截断、持仓同步重试上限失效导致刷屏与线程泄漏；日志模块别名统一为三字母并补齐 `stl`/`mig`/`gvd` |
| v1.9 | 2026-09-12 | 同步 v3.9.1：新增**交割单数据管道**（`trade_records` 扩展 17 列 + 新增 position_snapshot / account_equity_daily / run_events / trade_records_sim / broker_deals / broker_orders 六张表；成交写入收敛为 `settlement_db.record_trade()` 单一入口；`time_source` 四态语义；券商对账单三级匹配导入；历史回填；导出脚本重写）；总控制台改**分页菜单**；修复 deal 唯一键丢单、全零净值落库、非交易日写收盘快照、模拟单误标实盘四项缺陷 |
| v1.8 | 2026-08-29 | 同步 v3.9.0：修复网格超时委托撤单死代码路径（`TradingExecutor.cancel_order` 统一委托 `PositionManager._cancel_order`）、止损清仓后联动暂停同股网格会话、Web 手动买卖策略标签统一 |
| v1.7 | 2026-08-17 | 同步 v3.8.9：Web `/api/*` 统一鉴权、`WEB_PUBLIC_MODE`、北交所 `.BJ` 代码归一、网关 Token 环境变量优先级和全仓止盈暂停同股网格会话 |
| v1.6 | 2026-06-27 | 同步行情源健康评分（内存观察版、不落库、`/api/market/health`）与网格启动条件默认值：`GRID_REQUIRE_PROFIT_TRIGGERED=False` |
| v1.5 | 2026-06-13 | 新增「网格实盘交易机制」章节（成交确认/对手价/涨跌停防护/信号复核/启动对账/真实盈亏账本）；新增 grid_orders/grid_lots/grid_lot_matches 表及 grid_config_templates；grid_trading_sessions 补 total_buy_volume/total_sell_volume；修正错误表名 grid_sessions→grid_trading_sessions、目标盈利 8%→10%；修正失效文档死链 |
| v1.4 | 2026-03-28 | 修正数据库表结构（grid_trading_sessions/grid_trades真实字段）；修正会话状态值（active/stopped）；更新网格交易配置参数（GRID_DEFAULT_PRICE_INTERVAL等）；修正ENABLE_GRID_TRADING/ENABLE_SELL_MONITOR默认值 |
| v1.3 | 2026-03-25 | 更新网格退出条件（止盈/止损非对称设计、双重偏离度）；新增信号三级优先级体系；记录 stop_loss 硬优先级防死锁机制 |
| v1.2 | 2026-03-13 | 新增 QMT Fail-Safe 重连架构；XtQuantManager 三级健康监控 |
| v1.1 | 2026-02-01 | 新增无人值守运行架构；线程自愈机制 |
| v1.0 | 2026-01-24 | 初始版本 |






