"""
持仓管理模块，负责跟踪和管理持仓
优化版本：统一止盈止损判断逻辑，支持模拟交易直接持仓调整
"""
import pandas as pd
import sqlite3
from datetime import datetime
import time
import threading
import logging
import math
import concurrent.futures
import sys
import os
import json
import config
import settlement_db
from logger import get_logger, log_throttled, reset_log_throttle
from order_utils import classify_position_restriction, position_quantities
from data_manager import get_data_manager
from easy_qmt_trader import easy_qmt_trader
from timeout_utils import run_with_timeout


# 获取logger
logger = get_logger("position_manager")


def _price_changed_at_display_precision(old_price, new_price, digits=2):
    """按日志展示精度判断价格是否变化，避免 8.79 -> 8.79 这类噪音。"""
    if old_price is None:
        return True
    try:
        return round(float(old_price), digits) != round(float(new_price), digits)
    except (TypeError, ValueError):
        return old_price != new_price


def _create_qmt_trader():
    """
    工厂函数：根据配置返回交易接口对象。

    Returns:
        XtQuantClient: ENABLE_XTQUANT_MANAGER=True 时，返回 HTTP 客户端
        QmtIpcTrader: ENABLE_QMT_IPC_FALLBACK=True 时，返回文件IPC客户端
        QmtRpcTrader: ENABLE_QMT_RPC_FALLBACK=True 时，返回大QMT RPC客户端
        easy_qmt_trader: 默认返回 xttrader 直连接口

    ⚠️ ENABLE_XTQUANT_MANAGER / ENABLE_QMT_IPC_FALLBACK / ENABLE_QMT_RPC_FALLBACK
       三者互斥，同时开启多个属于误配，直接抛异常提示。
    """
    _exclusive = [
        name for name in ("ENABLE_XTQUANT_MANAGER", "ENABLE_QMT_IPC_FALLBACK", "ENABLE_QMT_RPC_FALLBACK")
        if getattr(config, name, False)
    ]
    if len(_exclusive) > 1:
        raise ValueError(
            f"交易接口开关互斥，同时开启了 {_exclusive}，请只保留一个："
            "ENABLE_XTQUANT_MANAGER / ENABLE_QMT_IPC_FALLBACK / ENABLE_QMT_RPC_FALLBACK"
        )

    if getattr(config, "ENABLE_XTQUANT_MANAGER", False):
        from xtquant_manager.client import XtQuantClient, ClientConfig
        account_config = config.get_account_config()
        return XtQuantClient(
            config=ClientConfig(
                base_url=getattr(config, "XTQUANT_MANAGER_URL", "http://127.0.0.1:8888"),
                account_id=account_config.get("account_id", ""),
                api_token=getattr(config, "XTQUANT_MANAGER_TOKEN", ""),
            )
        )
    elif getattr(config, "ENABLE_QMT_IPC_FALLBACK", False):
        # xttrader 降级替代：通过文件 IPC 把订单交给大QMT执行
        import os as _os
        import sys as _sys
        _ipc_dir = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "qmt-trader")
        if _ipc_dir not in _sys.path:
            _sys.path.insert(0, _ipc_dir)
        from qmt_ipc_trader import QmtIpcTrader
        account_config = config.get_account_config()
        return QmtIpcTrader(
            path=config.QMT_PATH,
            account=account_config.get("account_id"),
            account_type=account_config.get("account_type", "STOCK"),
        )
    elif getattr(config, "ENABLE_QMT_RPC_FALLBACK", False):
        # xttrader 降级替代：通过 Redis/ZMQ/MySQL RPC 把订单交给大QMT执行
        import os as _os
        import sys as _sys
        _rpc_dir = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "qmt-trader")
        if _rpc_dir not in _sys.path:
            _sys.path.insert(0, _rpc_dir)
        from qmt_rpc_trader import QmtRpcTrader
        account_config = config.get_account_config()
        return QmtRpcTrader(
            path=config.QMT_PATH,
            account=account_config.get("account_id"),
            account_type=account_config.get("account_type", "STOCK"),
        )
    else:
        account_config = config.get_account_config()
        return easy_qmt_trader(
            path=config.QMT_PATH,
            account=account_config.get("account_id"),
            account_type=account_config.get("account_type", "STOCK"),
        )

class PositionManager:
    """持仓管理类，负责跟踪和管理持仓"""
    
    def __init__(self):
        """初始化持仓管理器"""
        self.data_manager = get_data_manager()
        self.conn = self.data_manager.conn
        self.stock_positions_file = config.STOCK_POOL_FILE

        # 持仓监控线程
        self.monitor_thread = None
        self.stop_flag = False

        self.qmt_trader = None
        self.qmt_connected = False

        # 创建内存数据库
        self.memory_conn = sqlite3.connect(":memory:", check_same_thread=False)
        # 🔒 C2修复：添加内存数据库连接线程安全锁
        self.memory_conn_lock = threading.Lock()
        self._create_memory_table()
        self._sync_db_to_memory()

        # 添加模拟交易模式的提示日志
        if hasattr(config, 'ENABLE_SIMULATION_MODE') and config.ENABLE_SIMULATION_MODE:
            logger.warning("模拟模式:仅内存持仓")

        # 添加缓存机制
        self.last_position_update_time = 0
        self.position_update_interval = config.QMT_POSITION_QUERY_INTERVAL  # ⭐ 优化: 使用配置10秒
        self.positions_cache = None
        self._position_restrictions = {}
        self._restriction_log_states = {}
        self.empty_real_position_count = 0

        # 新增，持仓数据版本控制
        self.data_version = 0
        self.data_changed = False
        self.version_lock = threading.Lock()

        # 新增：全量刷新控制 - 在这里添加缺失的属性
        self.last_full_refresh_time = 0
        self.full_refresh_interval = 60  # 1分钟全量刷新间隔
        # 最高价低频校准（避免每轮阻塞）
        self.last_update_highest_time = 0
        self.update_highest_interval = 60  # 秒
        # 行情缓存（用于最高价校准，避免频繁调用行情接口）
        self.history_high_cache = {}  # {stock_code: {'high': float, 'open_date': str, 'ts': float}}
        self.history_high_cache_ttl = 3600  # 1小时刷新一次

        # 新增：定期版本升级控制
        self.last_version_increment_time = time.time()
        self.version_increment_interval = config.VERSION_INCREMENT_INTERVAL if hasattr(config, 'VERSION_INCREMENT_INTERVAL') else 15  # 默认15秒

        # 定时同步线程
        self._memory_sync_lock = threading.RLock()
        self._sync_last_success_time = None
        self._sync_duration_seconds = None
        self.sync_thread = None
        self.sync_stop_flag = False

        # 添加信号状态管理
        self.signal_lock = threading.Lock()
        self.latest_signals = {}  # 存储最新检测到的信号（含 timestamp 字段，用于过期过滤）

        # 🔑 新增：委托单跟踪管理
        self.pending_orders_lock = threading.Lock()
        self.pending_orders = {}  # 存储待处理的委托单: {stock_code: {'order_id', 'submit_time', 'signal_type', ...}}
        self.order_check_interval = config.PENDING_ORDER_CHECK_INTERVAL_SECONDS
        self.last_order_check_time = 0
        self.last_order_timeout_delay_seconds = 0.0
        self.callback_refresh_lock = threading.Lock()
        self.last_callback_refresh_time = 0
        self.callback_refresh_min_interval = 2.0

        # ========= 行情异常兜底（风险保护） =========
        self.market_data_failures = {}  # {stock_code: 连续失败次数}
        self.market_data_failure_ts = {}  # {stock_code: 最近一次失败时间戳}
        self.market_data_circuit_until = 0  # 熔断结束时间戳
        self.market_data_circuit_log_ts = 0  # 熔断日志节流

        # 🔴 P0修复：添加同步操作线程锁，防止并发调用导致递归异常
        self.sync_lock = threading.RLock()  # 可重入锁
        self._deleting_stocks = set()  # 正在删除的股票代码集合

        # 成交流水对账兜底：推送通道失效时成交回报不达，只能靠当日成交查询补账。
        # 首次、数量变化及周期核对覆盖同股减仓、清仓和日内净额为零。
        self._trade_reconcile_done = False
        self._reconciled_stock_codes = set()
        self._reconciled_position_quantities = None
        self._last_trade_reconcile_time = 0
        self._trade_reconcile_lock = threading.RLock()

        # 网格交易数据库管理器(用于网格交易会话和记录)
        self._cleared_position_cost_warning_ts = {}

        if config.ENABLE_GRID_TRADING:
            try:
                from grid_database import DatabaseManager
                self.db_manager = DatabaseManager()
                # 自动初始化网格交易表
                self.db_manager.init_grid_tables()
                logger.info("网格交易数据库管理器初始化完成")
            except Exception as e:
                logger.error(f"网格交易数据库管理器初始化失败: {str(e)}")
                self.db_manager = None
        else:
            self.db_manager = None

        # 网格交易管理器(延迟初始化)
        self.grid_manager = None

        # 🔧 Fail-Safe 重连支持
        self._reconnect_lock = threading.Lock()
        self._last_reconnect_time = 0.0  # 上次重连时间戳，用于冷却保护
        self._reconnect_in_progress = False  # 防止并发重连/连接
        self._reconnect_thread = None  # 记录后台重连线程（仅用于诊断）
        self._asset_monitor_last_check = None
        self._asset_monitor_abnormal = False  # 与重连状态共用 _reconnect_lock 保护

        # 对象状态及共享锁就绪后才连接和暴露回调，防止启动回执访问半初始化对象。
        # 模拟模式: 跳过 QMT 连接，避免无 QMT 时测试卡住
        if hasattr(config, 'ENABLE_SIMULATION_MODE') and config.ENABLE_SIMULATION_MODE:
            logger.warning("[SIMULATION] 模拟模式: 跳过 QMT 连接")
            self.qmt_trader = None
            self.qmt_connected = False
        else:
            # 初始化交易接口（根据 ENABLE_XTQUANT_MANAGER 选择本地或 HTTP 客户端）
            self.qmt_trader = _create_qmt_trader()

            # 修复：检查QMT连接结果
            connect_result = self.qmt_trader.connect()

            if connect_result is None:
                logger.error("[ERROR] QMT未连接")
                logger.warning("[WARNING] 离线模式")
                # 设置标志位，标记QMT未连接
                self.qmt_connected = False
            else:
                logger.info("[OK] QMT已连接")
                self.qmt_connected = True
                # P0修复: 注册成交回报回调，成交时立即从pending_orders移除跟踪
                self.qmt_trader.register_trade_callback(self._on_trade_callback)
                if hasattr(self.qmt_trader, 'register_order_callback'):
                    self.qmt_trader.register_order_callback(self._on_order_callback)
                # Fail-Safe: 注册断连回调，QMT崩溃时立即标记 qmt_connected=False
                self.qmt_trader.register_disconnect_callback(self._on_qmt_disconnect)

        self.start_sync_thread()


    def check_qmt_connection_health(self):
        """
        QMT 连接心跳检查 — 供 thread_monitor 的 heartbeat_check 回调使用。

        返回 False 时 thread_monitor 会重启持仓监控线程（重启时 __init__ 会
        重新调用 connect()，但当前设计下重启线程不重建 PositionManager，
        因此这里直接触发主动重连而非依赖线程重启）。

        适用范围：仅在实盘 + 未启用 XtQuantManager 时实际探测。
        模拟模式和 XtQuantManager 模式均返回 True（由各自模块负责健康检查）。
        """
        if config.ENABLE_SIMULATION_MODE:
            return True
        if getattr(config, 'ENABLE_XTQUANT_MANAGER', False):
            return True  # XtQuantManager 有独立的 HealthMonitor

        # 正在重连时，避免触发线程监控重启
        if self._reconnect_in_progress:
            return True

        if not self.qmt_trader:
            return False
        try:
            return self.qmt_trader.ping_xttrader()
        except Exception as e:
            logger.warning(f'[HEALTH] QMT 心跳检查异常: {e}')
            return False

    def _start_qmt_connect_worker(self, mode="reconnect", reason=""):
        """
        后台发起QMT连接/重连，避免阻塞监控线程或API线程。

        mode:
            - "connect": 直接调用 connect()
            - "reconnect": 调用 reconnect_xttrader()
        """
        # 仅实盘且非 XtQuantManager 模式下执行
        if config.ENABLE_SIMULATION_MODE:
            return True
        if getattr(config, 'ENABLE_XTQUANT_MANAGER', False):
            # XtQuantManager 模式：服务端重连由 HealthMonitor 负责。
            # 但客户端 qmt_trader（XtQuantClient）若未初始化（模拟→实盘切换），
            # 仍需在此创建，否则持仓查询等调用全部返回 None。
            if self.qmt_trader is None:
                try:
                    self.qmt_trader = _create_qmt_trader()
                    self.qmt_connected = self.qmt_trader.connect() is not None
                    logger.info("[RECONNECT] XtQuantManager 模式: 已创建 XtQuantClient")
                except Exception as e:
                    logger.error(f"[RECONNECT] 创建 XtQuantClient 失败: {e}")
                    self.qmt_connected = False
            return self.qmt_connected

        if self.qmt_trader is None:
            try:
                self.qmt_trader = _create_qmt_trader()
            except Exception as e:
                logger.error(f"[RECONNECT] 创建 qmt_trader 失败: {e}")
                self.qmt_connected = False
                return False

        with self._reconnect_lock:
            if self._reconnect_in_progress:
                logger.info(f"[RECONNECT] 已有连接任务进行中，跳过本次{mode}请求")
                return False
            self._reconnect_in_progress = True

        def _worker():
            try:
                if mode == "connect":
                    result = self.qmt_trader.connect()
                    success = result is not None
                else:
                    success = bool(self.qmt_trader.reconnect_xttrader())

                if success:
                    with self._reconnect_lock:
                        self.qmt_connected = True
                        self._ipc_reconnect_interval = config.XTQUANT_RECONNECT_INTERVAL
                    # 重新注册成交回报回调
                    try:
                        self.qmt_trader.register_trade_callback(self._on_trade_callback)
                        logger.info('[RECONNECT] 已重新注册 trade_callback')
                    except Exception as e:
                        logger.warning(f'[RECONNECT] 重新注册 trade_callback 失败 (非致命): {e}')
                    # 重新注册断连回调
                    try:
                        if hasattr(self.qmt_trader, 'register_order_callback'):
                            self.qmt_trader.register_order_callback(self._on_order_callback)
                            logger.info('[RECONNECT] 已重新注册 order_callback')
                    except Exception as e:
                        logger.warning(f'[RECONNECT] 重新注册 order_callback 失败 (非致命): {e}')
                    try:
                        self.qmt_trader.register_disconnect_callback(self._on_qmt_disconnect)
                        logger.info('[RECONNECT] 已重新注册 disconnect_callback')
                    except Exception as e:
                        logger.warning(f'[RECONNECT] 重新注册 disconnect_callback 失败 (非致命): {e}')
                    # 强制下一轮监控重新从 QMT 拉取真实持仓：
                    # 断连期间可能发生外部成交，此时 last_position_update_time 仍是断连前的旧值，
                    # 不置零则 get_all_positions() 最长 QMT_POSITION_QUERY_INTERVAL(10秒) 内
                    # 继续返回断连前的缓存快照，止盈止损会基于错误持仓判断。
                    self.last_position_update_time = 0
                    logger.info(f'[RECONNECT] QMT {("连接" if mode=="connect" else "重连")}成功，恢复正常运行')
                else:
                    self.qmt_connected = False
                    if config.ENABLE_QMT_IPC_FALLBACK:
                        with self._reconnect_lock:
                            self._ipc_reconnect_interval = min(config.QMT_IPC_RECONNECT_MAX_INTERVAL_SECONDS,
                                                               self._qmt_reconnect_interval() * 2)
                        logger.debug('[RECONNECT] IPC 仍不可用，继续等待生产端')
                    else:
                        logger.error(f'[RECONNECT] QMT {("连接" if mode=="connect" else "重连")}失败')
            except Exception as e:
                self.qmt_connected = False
                logger.error(f'[RECONNECT] QMT {("连接" if mode=="connect" else "重连")}异常: {e}')
            finally:
                with self._reconnect_lock:
                    self._reconnect_in_progress = False

        self._reconnect_thread = threading.Thread(
            target=_worker,
            daemon=True,
            name=f"qmt_{mode}_worker"
        )
        self._reconnect_thread.start()
        if reason:
            (logger.debug if config.ENABLE_QMT_IPC_FALLBACK else logger.info)(f"[RECONNECT] 已发起{mode}请求: {reason}")
        return False

    def start_qmt_connect_async(self, reason="manual"):
        """对外提供的异步连接入口（用于模式切换或手动连接）。"""
        return self._start_qmt_connect_worker(mode="connect", reason=reason)

    def _qmt_reconnect_interval(self):
        base = config.XTQUANT_RECONNECT_INTERVAL
        return getattr(self, '_ipc_reconnect_interval', base) if config.ENABLE_QMT_IPC_FALLBACK else base

    def _attempt_qmt_reconnect(self):
        """
        尝试重连 QMT 交易接口（含冷却时间保护）。

        冷却时间由 config.XTQUANT_RECONNECT_INTERVAL（默认 300 秒）控制，
        防止因持续失败导致的高频重连风暴。

        重连成功后自动重新注册 trade_callback，恢复成交推送。

        Returns:
            bool: True 表示本次重连成功，False 表示仍在冷却或重连失败
        """
        # 仅实盘且非 XtQuantManager 模式下执行
        if config.ENABLE_SIMULATION_MODE:
            return True
        if getattr(config, 'ENABLE_XTQUANT_MANAGER', False):
            return False  # XtQuantManager 有自己的重连机制

        with self._reconnect_lock:
            if self._reconnect_in_progress:
                logger.info('[RECONNECT] 已有连接任务进行中，跳过本次重连')
                return False
            now = time.time()
            cooldown = self._qmt_reconnect_interval()

            if now - self._last_reconnect_time < cooldown:
                remaining = int(cooldown - (now - self._last_reconnect_time))
                logger.debug(f'[RECONNECT] 冷却中，还需等待 {remaining} 秒，跳过本次重连')
                return False

            self._last_reconnect_time = now

        # 锁外启动后台重连，避免阻塞监控线程
        (logger.debug if config.ENABLE_QMT_IPC_FALLBACK else logger.warning)('[RECONNECT] 开始尝试重连 QMT 交易接口...')
        return self._start_qmt_connect_worker(mode="reconnect", reason="auto_reconnect")

    def _probe_qmt_recovered(self):
        """
        主动探测 QMT 是否已自行恢复（不执行重连）。

        用于 qmt_connected=False 但 QMT 实际已可用的场景（进程崩溃后自动重启等）。
        必须用 ping_xttrader() 这类真实探针：它走 query_stock_asset，QMT 应答才返回 True。
        不能用「持仓查询返回空」当依据——position() 在断连时同样返回空 DataFrame，
        与「真的没有持仓」无法区分，据此自恢复会造成假健康。

        重连进行中返回 False；资产估值告警不参与连接健康判断。
        """
        if config.ENABLE_SIMULATION_MODE:
            return False
        with self._reconnect_lock:
            if self._reconnect_in_progress:
                return False
        trader = self.qmt_trader
        if getattr(config, 'ENABLE_XTQUANT_MANAGER', False):
            from xtquant_manager.client import XtQuantClient
            if not isinstance(trader, XtQuantClient):
                return False
        if trader is None or not hasattr(trader, 'ping_xttrader'):
            return False
        try:
            if not trader.ping_xttrader():
                return False
            if config.ENABLE_QMT_IPC_FALLBACK and hasattr(trader, '_read_account_snapshot'):
                trader._read_account_snapshot()
            ensure_push_ready = getattr(trader, 'ensure_trade_push_ready', None)
            if callable(ensure_push_ready) and not ensure_push_ready():
                logger.warning('[MONITOR] QMT 同步查询已恢复，但交易主推订阅未恢复，保持断连状态')
                return False
            try:
                trader.register_trade_callback(self._on_trade_callback)
                if hasattr(trader, 'register_order_callback'):
                    trader.register_order_callback(self._on_order_callback)
                trader.register_disconnect_callback(self._on_qmt_disconnect)
            except Exception as cb_error:
                logger.warning(f'[MONITOR] QMT 恢复后重新注册回调失败，保持断连状态: {cb_error}')
                return False
            if config.ENABLE_QMT_IPC_FALLBACK:
                with self._reconnect_lock:
                    self._ipc_reconnect_interval = config.XTQUANT_RECONNECT_INTERVAL
            return True
        except Exception as e:
            logger.debug(f'[MONITOR] QMT 恢复探测异常(视为未恢复): {e}')
            return False

    def _on_qmt_disconnect(self):
        """
        QMT 断连即时回调 — 由 MyXtQuantTraderCallback.on_disconnected() 触发。

        在 QMT 进程崩溃或网络中断时，xtquant 会立即推送 on_disconnected 事件，
        比持仓监控循环连续超时 3 次（约 15 秒）提前感知断连。

        同时重置 _last_reconnect_time，使下次断连后首次重连尝试绕过旧冷却，
        避免因上次重连留下的冷却时间延误新一轮恢复。
        """
        if not config.ENABLE_SIMULATION_MODE and not getattr(config, 'ENABLE_XTQUANT_MANAGER', False):
            logger.error('[DISCONNECT] QMT 连接断开通知已接收，标记 qmt_connected=False')
            self.qmt_connected = False
            # 重置冷却时间：新的断连事件意味着需要重新建立连接，
            # 不应因上次重连失败留下的冷却时间而延误本轮恢复
            self._last_reconnect_time = 0.0
            logger.info('[DISCONNECT] 已重置重连冷却计时，下次监控循环可立即触发重连')

    def _request_immediate_position_refresh(self, stock_code, reason):
        """成交/委托终态后异步刷新一次持仓，缩短 QMT 同步窗口。"""
        try:
            if getattr(config, 'ENABLE_SIMULATION_MODE', False) or self.qmt_trader is None:
                return

            now = time.time()
            with self.callback_refresh_lock:
                if now - self.last_callback_refresh_time < self.callback_refresh_min_interval:
                    logger.debug(f"[POSITION_REFRESH] {stock_code} {reason} 距上次刷新过近，跳过")
                    return
                self.last_callback_refresh_time = now

            def _refresh():
                try:
                    self.last_position_update_time = 0
                    timeout = config.MONITOR_CALL_TIMEOUT
                    positions = run_with_timeout(self.get_all_positions, timeout)
                    self._increment_data_version()
                    count = 0 if positions is None else len(positions)
                    logger.info(f"[POSITION_REFRESH] {stock_code} {reason} 后已触发持仓快刷，当前缓存 {count} 条")
                except concurrent.futures.TimeoutError:
                    logger.warning(f"[POSITION_REFRESH] {stock_code} {reason} 持仓快刷超时({timeout}秒)，跳过本次刷新")
                except Exception as refresh_err:
                    logger.warning(f"[POSITION_REFRESH] {stock_code} {reason} 持仓快刷失败: {refresh_err}")

            threading.Thread(
                target=_refresh,
                name=f"PositionRefresh-{stock_code}",
                daemon=True
            ).start()
        except Exception as e:
            logger.warning(f"[POSITION_REFRESH] {stock_code} {reason} 调度失败: {e}")

    def refresh_positions_from_broker(self, reason="", timeout=None):
        """同步强制回源一次实盘持仓，返回是否刷新成功。

        供快照等"必须拿到当下真实持仓"的场景使用：持仓监控线程在非交易时段
        直接 sleep 跳过同步，内存表可能停留在上次交易时段（甚至上次进程）的
        值，直接取数会写出陈旧快照。

        模拟模式/未接 QMT 时返回 False——此时内存表就是权威数据源，调用方
        应据此把数据来源标成非实时。
        """
        if getattr(config, 'ENABLE_SIMULATION_MODE', False) or self.qmt_trader is None:
            return False

        try:
            self._invalidate_positions_cache(f"强制回源: {reason}" if reason else "强制回源")
            timeout = timeout if timeout is not None else config.MONITOR_CALL_TIMEOUT
            run_with_timeout(self.get_all_positions, timeout)
            if (
                    getattr(self.qmt_trader, "position_snapshot_valid", None) is False):
                logger.warning(f"IPC 持仓来源不可用，保留缓存且不标记为实盘刷新成功（{reason}）")
                return False
            logger.info(f"持仓已从实盘强制刷新{f'（{reason}）' if reason else ''}")
            return True
        except concurrent.futures.TimeoutError:
            logger.warning(f"持仓强制刷新超时({timeout}秒){f'（{reason}）' if reason else ''}")
            return False
        except Exception as e:
            logger.warning(f"持仓强制刷新失败{f'（{reason}）' if reason else ''}: {e}")
            return False

    def _increment_data_version(self):
        """递增数据版本号（内部方法）"""
        with self.version_lock:
            self.data_version += 1
            self.data_changed = True
            logger.debug(f"持仓数据版本更新: v{self.data_version}")

    def increment_data_version(self):
        """递增数据版本号（公开方法，供外部模块调用）"""
        self._increment_data_version()

    def _create_memory_table(self):
        """创建内存数据库表结构"""
        with self.memory_conn_lock:
            cursor = self.memory_conn.cursor()
            cursor.execute('''
            CREATE TABLE IF NOT EXISTS positions (
                stock_code TEXT PRIMARY KEY,
                stock_name TEXT,
                volume REAL,
                available REAL,
                cost_price REAL,
                base_cost_price REAL,
                current_price REAL,
                market_value REAL,
                profit_ratio REAL,
                last_update TIMESTAMP,
                open_date TIMESTAMP,
                profit_triggered BOOLEAN DEFAULT FALSE,
                highest_price REAL,
                stop_loss_price REAL,
                profit_breakout_triggered BOOLEAN DEFAULT FALSE,
                breakout_highest_price REAL,
                stop_profit_enabled INTEGER DEFAULT 1
            )
            ''')
            self.memory_conn.commit()
        logger.info("内存表已创建")

    def _sync_real_positions_to_memory(self, real_positions_df):
        """将实盘持仓数据同步到内存数据库"""
        # 🔴 P0修复：添加线程锁保护，防止并发调用
        with self.sync_lock:
            try:
                # 首先检查输入数据
                if real_positions_df is None or not isinstance(real_positions_df, pd.DataFrame) or real_positions_df.empty:
                    logger.warning("实盘数据无效,跳过")
                    return

                # 确保必要的列存在
                required_columns = ['证券代码', '股票余额', '可用余额', '成本价', '市值']
                missing_columns = [col for col in required_columns if col not in real_positions_df.columns]
                if missing_columns:
                    logger.warning(f"缺少列:{missing_columns}")
                    return

                # 获取内存数据库中所有持仓的股票代码（P0修复: 添加锁保护）
                with self.memory_conn_lock:
                    cursor = self.memory_conn.cursor()
                    cursor.execute("SELECT stock_code FROM positions")
                    memory_stock_codes = {row[0] for row in cursor.fetchall() if row[0] is not None}
                current_positions = set()

                # 新增：记录更新过程中的错误
                update_errors = []

                # 遍历实盘持仓数据
                for _, row in real_positions_df.iterrows():
                    try:
                        # 安全提取并转换数据
                        stock_code = str(row['证券代码']) if row['证券代码'] is not None else None
                        if not stock_code:
                            continue  # 跳过无效数据
                        stock_name = row.get('证券名称') if '证券名称' in row.index else None

                        # 安全提取并转换数值
                        try:
                            volume = int(float(row['股票余额'])) if row['股票余额'] is not None else 0
                        except (ValueError, TypeError):
                            volume = 0

                        try:
                            available = int(float(row['可用余额'])) if row['可用余额'] is not None else 0
                        except (ValueError, TypeError):
                            available = 0

                        try:
                            cost_price = float(row['成本价']) if row['成本价'] is not None else 0.0
                        except (ValueError, TypeError):
                            cost_price = 0.0

                        try:
                            market_value = float(row['市值']) if row['市值'] is not None else 0.0
                        except (ValueError, TypeError):
                            market_value = 0.0

                        # 获取当前价格
                        current_price = cost_price  # 默认使用成本价
                        try:
                            if config.ENABLE_QMT_IPC_FALLBACK:
                                current_price = float(row.get('市价') or cost_price)
                            else:
                                latest_quote = self.data_manager.get_latest_data(stock_code)
                                if latest_quote and isinstance(latest_quote, dict) and 'lastPrice' in latest_quote and latest_quote['lastPrice'] is not None:
                                    current_price = float(latest_quote['lastPrice'])
                        except Exception as e:
                            logger.warning(f"{stock_code[:6]} 价格失败→成本价")

                        # 查询内存数据库中是否已存在该股票的持仓记录
                        # 🔧 修复: 同时查询base_cost_price,用于处理QMT成本价异常的情况
                        # 🔧 修复: 同时查询volume,用于检测持仓清零(见下方清仓删除逻辑)
                        cursor.execute("SELECT profit_triggered, open_date, highest_price, stop_loss_price, base_cost_price, volume FROM positions WHERE stock_code=?", (stock_code,))
                        result = cursor.fetchone()

                        # 🔧 持仓清零检测(2026-08-18实盘bug): QMT清仓后仍会返回volume=0的残留行,
                        # 若继续走下方更新分支,profit_triggered/highest_price/open_date等旧状态会
                        # 残留并持久化到SQLite;清仓后再买入时走更新分支继承旧仓状态,导致新仓
                        # 永不首次止盈、动态止盈位按旧高点误算(可能触发全仓误卖)。
                        # 处理: 数量从有到无的转变=清仓事件,直接删除记录(内存+SQLite),
                        # 再买入时自然走新增分支全新初始化。
                        # 注意: 不能调用remove_position——其内部get_position会经get_all_positions
                        # 重入本函数造成无限递归,必须用不查询持仓的_delete_position_direct。
                        if volume <= 0:
                            if result is not None:
                                try:
                                    mem_volume = float(result[5]) if result[5] is not None else 0.0
                                except (ValueError, TypeError):
                                    mem_volume = 0.0

                                if mem_volume > 0:
                                    # 清仓事件: 删除记录清理持久化止盈状态
                                    if self._delete_position_direct(stock_code):
                                        logger.info(f"持仓清零 {stock_code},已删除记录及持久化止盈状态(防清仓再买入继承旧状态)")
                                        # 已删除,不再属于"内存有QMT无"的P1待删集合
                                        memory_stock_codes.discard(stock_code)
                                    # 删除失败时保留在待删集合,由P1路径/15秒同步线程兜底
                                # 内存记录volume也是0(QMT残留行): 跳过本行,防止反复重建脏记录
                            else:
                                # 本地无记录的QMT残留行(volume=0/NaN已被上方清洗为0): 跳过插入
                                logger.debug(f"跳过QMT残留持仓行 {stock_code}(volume<=0且本地无记录)")
                            continue

                        if result:
                            # 如果存在，则更新持仓信息，但不修改open_date
                            profit_triggered = result[0] if result[0] is not None else False
                            open_date = result[1] if result[1] is not None else datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                            highest_price = result[2] if result[2] is not None else 0.0
                            stop_loss_price = result[3] if result[3] is not None else 0.0
                            base_cost_price = result[4] if result[4] is not None else None

                            # 所有参数都确保有有效值
                            self.update_position(
                                stock_code=stock_code,
                                volume=volume,
                                cost_price=cost_price,
                                available=available,
                                market_value=market_value,
                                current_price=current_price,
                                profit_triggered=profit_triggered,
                                highest_price=highest_price,
                                open_date=open_date,
                                stop_loss_price=stop_loss_price,
                                stock_name=stock_name,
                                base_cost_price=base_cost_price  # 🔧 传递base_cost_price
                            )
                        else:
                            # 如果不存在，则新增持仓记录
                            self.update_position(
                                stock_code=stock_code,
                                volume=volume,
                                cost_price=cost_price,
                                available=available,
                                market_value=market_value,
                                current_price=current_price,
                                stock_name=stock_name,
                                open_date=datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                            )

                        # 实盘持仓（无论新旧）都确保已订阅到 xtdata 实时推送。
                        # 否则 get_full_tick 拿不到实时 tick → current_price 停滞
                        # → data_version 不增 → SSE 推 changed=false → 前端不刷新。
                        # ensure_subscribed 对已订阅股票幂等短路，无额外开销。
                        # （原先仅在"新增持仓"分支订阅，启动后已存在的持仓若不在
                        #   STOCK_POOL 中则永不订阅，是实盘 P&L 长期不刷新的根因。）
                        self.data_manager.ensure_subscribed(stock_code)

                        # 添加到当前持仓集合
                        current_positions.add(stock_code)
                        memory_stock_codes.discard(stock_code)

                    except Exception as e:
                        logger.error(f"处理持仓行数据时出错: {str(e)}")
                        update_errors.append(f"处理 {stock_code if 'stock_code' in locals() else '未知'} 时出错: {str(e)}")
                        continue  # 跳过这一行，继续处理其他行

                # 关键修改：只有在没有更新错误且数据完整时才执行删除
                if update_errors:
                    logger.error(f"数据更新过程中出现 {len(update_errors)} 个错误，跳过删除操作以保护数据")
                    for error in update_errors:
                        logger.error(f"  - {error}")
                    return

                # 数据完整性检查
                # 能走到这里说明 QMT 返回了非空 DataFrame，只是所有行都被判为无效
                # (volume<=0)。此时两种情形必须分开：
                #   a) memory_stock_codes 为空 —— 内存持仓已在行循环里随之清空，
                #      即账户真的清仓完毕，是正常结果，不能报"接口异常"；
                #   b) memory_stock_codes 非空 —— QMT 只回了部分股票且全为无效行，
                #      内存里还剩持仓没被任何一行覆盖，才可能是接口异常，保留删除保护。
                if len(current_positions) == 0:
                    if memory_stock_codes:
                        logger.warning("外部持仓数据为空，可能是接口异常，跳过删除操作")
                    else:
                        logger.debug("QMT 返回的持仓行均已清零，本地无待删持仓")
                    return

                # 数据量合理性检查
                if len(memory_stock_codes) > 0 and len(current_positions) < len(memory_stock_codes) * 0.3:
                    logger.warning(f"外部持仓数据过少 ({len(current_positions)}) 相比内存数据 ({len(memory_stock_codes)})，可能是接口异常，跳过删除操作")
                    return

                # 修改：在模拟交易模式下，不删除内存中存在但实盘中不存在的持仓记录
                if not hasattr(config, 'ENABLE_SIMULATION_MODE') or not config.ENABLE_SIMULATION_MODE:
                    # 🔴 P0修复：优化删除逻辑，添加去重和中断机制
                    if memory_stock_codes:  # 有需要删除的记录
                        # 检查是否已在删除中（去重机制）
                        stocks_to_delete = memory_stock_codes - self._deleting_stocks
                        if not stocks_to_delete:
                            logger.debug(f"所有待删除股票 {list(memory_stock_codes)} 正在处理中，跳过重复删除")
                            return

                        # 标记正在删除
                        self._deleting_stocks.update(stocks_to_delete)

                        try:
                            logger.info(f"准备删除 {len(stocks_to_delete)} 个不在外部数据中的持仓: {list(stocks_to_delete)}")

                            # 逐个删除并记录结果
                            successfully_deleted = []
                            failed_deletions = []

                            for stock_code in stocks_to_delete:
                                if stock_code:
                                    try:
                                        if self.remove_position(stock_code):
                                            successfully_deleted.append(stock_code)
                                        else:
                                            failed_deletions.append(stock_code)
                                    except Exception as e:
                                        logger.error(f"删除 {stock_code} 时出错: {str(e)}")
                                        failed_deletions.append(stock_code)

                            if successfully_deleted:
                                logger.info(f"成功删除持仓: {successfully_deleted}")
                            if failed_deletions:
                                logger.error(f"删除失败的持仓: {failed_deletions}")
                        finally:
                            # 删除完成后清除标记
                            self._deleting_stocks -= stocks_to_delete
                else:
                    logger.info(f"模拟交易模式：保留内存中的模拟持仓记录，不与实盘同步删除")

                # 更新 stock_positions.json
                self._update_stock_positions_file(current_positions)

            except Exception as e:
                logger.error(f"同步实盘持仓数据到内存数据库时出错: {str(e)}")
                # P0修复: rollback也需要锁保护
                with self.memory_conn_lock:
                    self.memory_conn.rollback()

    def _has_any_active_orders(self, stock_codes):
        """检查给定股票集合是否存在活跃委托；查询异常时保守认为存在。"""
        try:
            normalized_codes = {
                str(code).split('.')[0]
                for code in stock_codes
                if code is not None and str(code).strip()
            }
            if not normalized_codes:
                return False

            pending_orders = getattr(self, 'pending_orders', {}) or {}
            pending_lock = getattr(self, 'pending_orders_lock', None)
            if pending_lock:
                with pending_lock:
                    pending_items = list(pending_orders.items())
            else:
                pending_items = list(pending_orders.items())

            for key, info in pending_items:
                code = info.get('stock_code') if isinstance(info, dict) else key
                if str(code).split('.')[0] in normalized_codes:
                    logger.warning(f"本地仍跟踪活跃委托: {code}，跳过空持仓清理")
                    return True

            for stock_code in sorted(normalized_codes):
                if self._has_pending_orders(stock_code):
                    return True

            return False
        except Exception as e:
            logger.error(f"检查活跃委托失败，保守跳过空持仓清理: {str(e)}")
            return True

    def _delete_local_positions_direct(self, stock_codes, reason):
        """直接删除本地持仓快照，避免 remove_position() 再次触发 QMT 查询。"""
        stocks_to_delete = {
            str(code)
            for code in stock_codes
            if code is not None and str(code).strip()
        }
        if not stocks_to_delete:
            return False

        if not hasattr(self, '_deleting_stocks'):
            self._deleting_stocks = set()

        stocks_to_delete -= self._deleting_stocks
        if not stocks_to_delete:
            return False

        self._deleting_stocks.update(stocks_to_delete)
        deleted = []
        try:
            with self.memory_conn_lock:
                cursor = self.memory_conn.cursor()
                for stock_code in sorted(stocks_to_delete):
                    cursor.execute("DELETE FROM positions WHERE stock_code=?", (stock_code,))
                    if cursor.rowcount > 0:
                        deleted.append(stock_code)
                self.memory_conn.commit()

            if not deleted:
                return False

            self._increment_data_version()

            if not getattr(config, 'ENABLE_SIMULATION_MODE', True):
                db_conn = None
                try:
                    db_conn = sqlite3.connect(config.DB_PATH, timeout=5.0)
                    for stock_code in deleted:
                        db_conn.execute(
                            "DELETE FROM positions WHERE rowid IN "
                            "(SELECT rowid FROM positions WHERE stock_code=?)",
                            (stock_code,)
                        )
                    db_conn.commit()
                except Exception as e:
                    logger.warning(f"SQLite即时删除清仓持仓失败，将由同步线程兜底: {str(e)}")
                finally:
                    if db_conn is not None:
                        db_conn.close()

            try:
                self._update_stock_positions_file(set())
            except Exception as e:
                logger.warning(f"更新持仓股票池失败: {str(e)}")

            logger.warning(f"{reason}，已清理本地持仓: {deleted}")
            return True
        except Exception as e:
            logger.error(f"直接清理本地持仓失败: {str(e)}")
            with self.memory_conn_lock:
                self.memory_conn.rollback()
            return False
        finally:
            self._deleting_stocks -= stocks_to_delete

    def _handle_empty_real_positions(self):
        """
        处理 QMT 返回空实盘持仓的场景。

        只有交易时段、QMT已连接、连续N次空返回、且无活跃委托时，
        才认为这是“最后一只持仓已清空”，允许删除本地快照。
        """
        try:
            with self.memory_conn_lock:
                cursor = self.memory_conn.cursor()
                cursor.execute("SELECT stock_code FROM positions")
                memory_stock_codes = {row[0] for row in cursor.fetchall() if row[0] is not None}

            if not memory_stock_codes:
                self.empty_real_position_count = 0
                return False

            if not config.is_trade_time():
                self.empty_real_position_count = 0
                logger.warning("非交易时段 QMT 返回空持仓，按接口异常保护处理，不清理本地持仓")
                return False

            if not getattr(self, 'qmt_connected', False) or self.qmt_trader is None:
                self.empty_real_position_count = 0
                logger.warning("QMT未确认连接，空持仓返回不用于清理本地持仓")
                return False

            if self._has_any_active_orders(memory_stock_codes):
                self.empty_real_position_count = 0
                logger.warning("QMT返回空持仓但仍有活跃委托，暂不清理本地持仓")
                return False

            confirm_count = max(1, int(getattr(config, 'REAL_POSITION_EMPTY_CONFIRM_COUNT', 3)))
            self.empty_real_position_count += 1

            if self.empty_real_position_count < confirm_count:
                logger.warning(
                    f"QMT连续空持仓确认 {self.empty_real_position_count}/{confirm_count}，"
                    f"暂不清理本地持仓: {sorted(memory_stock_codes)}"
                )
                return False

            self.empty_real_position_count = 0
            return self._delete_local_positions_direct(
                memory_stock_codes,
                f"交易时段QMT连续{confirm_count}次返回空持仓且无活跃委托"
            )
        except Exception as e:
            self.empty_real_position_count = 0
            logger.error(f"处理空实盘持仓失败: {str(e)}")
            return False

    def _sync_db_to_memory(self):
        """将数据库数据同步到内存数据库"""
        try:
            db_positions = pd.read_sql_query("SELECT * FROM positions", self.conn)
            if not db_positions.empty:
                # 确保stock_name字段存在，如果不存在则添加默认值
                if 'stock_name' not in db_positions.columns:
                    db_positions['stock_name'] = db_positions['stock_code']  # 使用股票代码作为默认名称
                    logger.warning("SQLite数据库中缺少stock_name字段，使用股票代码作为默认值")

                # 确保base_cost_price字段存在，如果不存在则使用cost_price
                if 'base_cost_price' not in db_positions.columns:
                    db_positions['base_cost_price'] = db_positions['cost_price']
                    logger.warning("SQLite数据库中缺少base_cost_price字段，使用cost_price作为默认值")

                with self.memory_conn_lock:
                    db_positions.to_sql("positions", self.memory_conn, if_exists="replace", index=False)
                    self.memory_conn.commit()
                logger.info("DB→内存同步完成")
        except Exception as e:
            logger.error(f"数据库数据同步到内存数据库时出错: {str(e)}")

    def _sync_memory_to_db(self):
        """将内存数据库数据同步到数据库"""
        # Timer 重试和定时同步共用一把锁，避免并发事务与重试状态互相覆盖。
        sync_lock = self.__dict__.setdefault('_memory_sync_lock', threading.RLock())
        sync_lock.acquire()
        started = time.monotonic()
        self._sync_last_error = None
        try:
            # 添加模拟交易模式检查，模拟模式下不同步到SQLite
            if hasattr(config, 'ENABLE_SIMULATION_MODE') and config.ENABLE_SIMULATION_MODE:
                logger.debug("模拟交易模式：跳过内存数据库到SQLite数据库的同步")
                return

            # 添加交易时间检查 - 非交易时间不同步到SQLite
            if not config.is_trade_time():
                logger.debug("非交易时间，跳过内存数据库到SQLite的同步")
                return

            # 使用独立的数据库连接避免事务冲突
            sync_db_conn = sqlite3.connect(config.DB_PATH)
            sync_db_conn.execute(
                f"PRAGMA busy_timeout = {int(config.POSITION_SYNC_BUSY_TIMEOUT_MS)}")

            try:
                # 获取内存数据库中的所有股票代码
                with self.memory_conn_lock:
                    memory_positions = pd.read_sql_query("SELECT * FROM positions", self.memory_conn)
                memory_stock_codes = set(memory_positions['stock_code'].tolist()) if not memory_positions.empty else set()

                # 获取SQLite数据库中的所有股票代码
                cursor = sync_db_conn.cursor()
                cursor.execute("SELECT stock_code FROM positions")
                sqlite_stock_codes = {row[0] for row in cursor.fetchall() if row[0] is not None}

                # 删除SQLite中存在但内存数据库中不存在的记录
                stocks_to_delete = sqlite_stock_codes - memory_stock_codes
                if stocks_to_delete:
                    deleted_count = 0
                    for stock_code in stocks_to_delete:
                        try:
                            # 使用rowid子查询绕过可能损坏的唯一索引，确保删除可靠
                            cursor.execute(
                                "DELETE FROM positions WHERE rowid IN "
                                "(SELECT rowid FROM positions WHERE stock_code=?)",
                                (stock_code,)
                            )
                            if cursor.rowcount > 0:
                                deleted_count += 1
                                logger.info(f"从SQLite删除持仓记录: {stock_code}")
                            else:
                                logger.warning(f"SQLite中未找到 {stock_code} 记录（已由其他路径删除或索引损坏）")
                        except Exception as e:
                            logger.error(f"删除SQLite中的 {stock_code} 记录时出错: {str(e)}")

                    if deleted_count > 0:
                        logger.info(f"SQLite同步：删除了 {deleted_count} 个过期的持仓记录")
                        # 🔧 修复: 删除后立即提交。原实现 commit 位于下方
                        # "if not memory_positions.empty" 块内，当持仓全部清空
                        # （内存为空）时 DELETE 不提交、连接关闭时回滚，
                        # P6 兜底在"最后一笔持仓清零"这一最需要它的场景失效。
                        sync_db_conn.commit()

                if not memory_positions.empty:
                    now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                    update_count = 0
                    insert_count = 0

                    def _valid_base_cost(value):
                        try:
                            if value is None or pd.isna(value):
                                return None
                            value = float(value)
                            return value if value > 0 else None
                        except (ValueError, TypeError):
                            return None

                    for _, row in memory_positions.iterrows():
                        stock_code = row['stock_code']
                        stock_name = row['stock_name']
                        volume = row['volume']
                        available = row['available']
                        cost_price = row['cost_price']
                        open_date = row['open_date']
                        profit_triggered = row['profit_triggered']
                        highest_price = row['highest_price']
                        stop_loss_price = row['stop_loss_price']
                        base_cost_price = row['base_cost_price']
                        memory_base_cost_price = _valid_base_cost(base_cost_price) or _valid_base_cost(cost_price)
                        profit_breakout_triggered = row['profit_breakout_triggered']
                        breakout_highest_price = row['breakout_highest_price']

                        # 查询数据库中的对应记录
                        cursor.execute(
                            "SELECT stock_name, volume, available, cost_price, base_cost_price, "
                            "open_date, profit_triggered, highest_price, stop_loss_price, "
                            "profit_breakout_triggered, breakout_highest_price "
                            "FROM positions WHERE stock_code=?",
                            (stock_code,)
                        )
                        db_row = cursor.fetchone()

                        if db_row:
                            db_stock_name, db_volume, db_available, db_cost_price, db_base_cost_price, db_open_date, db_profit_triggered, db_highest_price, db_stop_loss_price, db_profit_breakout_triggered, db_breakout_highest_price = db_row
                            db_base_cost_price_valid = _valid_base_cost(db_base_cost_price)
                            base_cost_price_to_write = db_base_cost_price_valid if db_base_cost_price_valid is not None else memory_base_cost_price
                            base_cost_price_needs_init = db_base_cost_price_valid is None and memory_base_cost_price is not None
                            # 比较字段是否不同
                            if (db_stock_name != stock_name) or (db_volume != volume) or (db_available != 0) or (db_cost_price != cost_price) or base_cost_price_needs_init or (db_open_date != open_date) or (db_profit_triggered != profit_triggered) or (db_highest_price != highest_price) or (db_stop_loss_price != stop_loss_price) or (db_profit_breakout_triggered != profit_breakout_triggered) or (db_breakout_highest_price != breakout_highest_price):
                                # 如果内存数据库中的 open_date 与 SQLite 数据库中的不一致，则使用 SQLite 数据库中的值
                                if db_open_date != open_date:
                                    open_date = db_open_date
                                    # row['open_date'] = open_date  # 更新内存数据库中的 open_date
                                    with self.memory_conn_lock:
                                        memory_cursor = self.memory_conn.cursor()
                                        memory_cursor.execute("UPDATE positions SET open_date=? WHERE stock_code=?", (open_date, stock_code))
                                        self.memory_conn.commit()

                                if db_profit_triggered != profit_triggered:
                                    logger.info(f"---内存数据库的 {stock_code} 的profit_triggered与sqlite不一致---")
                                # 更新数据库，确保所有字段都得到更新
                                cursor.execute("""
                                    UPDATE positions
                                    SET stock_name=?, volume=?, available=0, cost_price=?, base_cost_price=?,
                                        open_date=?, profit_triggered=?, highest_price=?, stop_loss_price=?,
                                        profit_breakout_triggered=?, breakout_highest_price=?, last_update=?
                                    WHERE stock_code=?
                                """, (stock_name, volume, cost_price, base_cost_price_to_write, open_date, profit_triggered,
                                      highest_price, stop_loss_price, profit_breakout_triggered,
                                      breakout_highest_price, now, stock_code))
                                update_count += 1
                                logger.debug(f"更新SQLite记录: {stock_code}, 最高价:{highest_price:.2f}, 止损价:{stop_loss_price:.2f}")
                        else:
                            # 插入新记录，使用当前日期作为 open_date
                            # available 字段在 SQLite 层不持久化（由实盘数据实时覆盖），
                            # INSERT 时固定写 0，防止过期快照在系统重启时被误读。
                            current_date = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                            cursor.execute("""
                                INSERT INTO positions (stock_code, stock_name, volume, available, cost_price, base_cost_price, open_date, profit_triggered, highest_price, stop_loss_price, profit_breakout_triggered, breakout_highest_price, last_update)
                                VALUES (?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """, (stock_code, stock_name, volume, cost_price, memory_base_cost_price, current_date, profit_triggered, highest_price, stop_loss_price, profit_breakout_triggered, breakout_highest_price, now))

                            insert_count += 1
                            # 插入新记录后，立即从数据库读取 open_date，以确保内存数据库与数据库一致
                            cursor.execute("SELECT open_date FROM positions WHERE stock_code=?", (stock_code,))
                            db_open_date = cursor.fetchone()[0]
                            with self.memory_conn_lock:
                                memory_cursor = self.memory_conn.cursor()
                                memory_cursor.execute("UPDATE positions SET open_date=? WHERE stock_code=?", (db_open_date, stock_code))
                                self.memory_conn.commit()
                            logger.info(f"插入新的SQLite记录: {stock_code}, 使用日期: {current_date}")


                    sync_db_conn.commit()
                    # 只在有实际变化时输出日志
                    if insert_count > 0:
                        logger.info(f"SQLite同步: 更新{update_count}条, 插入{insert_count}条新记录")
                    elif (update_count > 0) and (config.VERBOSE_LOOP_LOGGING or config.DEBUG):
                        logger.debug(f"SQLite同步: 更新{update_count}条持仓数据")

            except Exception as e:
                sync_db_conn.rollback()
                raise
            finally:
                sync_db_conn.close()

            self._sync_last_success_time = time.time()
            self._sync_retry_count = 0

        except Exception as e:
            log_throttled(logger, logging.ERROR, f"position_sync_failed:{config.DB_PATH}",
                          f"内存数据库同步失败: {e}")
            # 记录失败原因，供 _retry_sync 判定成败。
            # 本函数吞掉异常不外抛，调用方无法靠 try/except 感知失败，
            # 必须通过该标志传递，否则重试会把失败误判为成功。
            self._sync_last_error = e
            self._schedule_sync_retry()
        finally:
            self._sync_duration_seconds = time.monotonic() - started
            sync_lock.release()

    def get_sync_status(self):
        """返回持久化最近成功时间和单轮耗时，不触发数据库访问。"""
        sync_lock = self.__dict__.setdefault('_memory_sync_lock', threading.RLock())
        with sync_lock:
            last_success = getattr(self, '_sync_last_success_time', None)
            return {'last_success_time': last_success,
                    'age_seconds': None if last_success is None else max(0, time.time() - last_success),
                    'duration_seconds': getattr(self, '_sync_duration_seconds', None)}

    def _schedule_sync_retry(self):
        """安排一次同步重试，受重试上限约束。

        计数器只在真正成功时归零（见 _retry_sync），失败达上限后停止排程，
        等待下一轮定时同步（POSITION_SYNC_INTERVAL）自然重来。
        """
        if not hasattr(self, '_sync_retry_count'):
            self._sync_retry_count = 0

        if self._sync_retry_count >= config.POSITION_SYNC_MAX_RETRY:
            logger.warning(
                f"同步重试已达上限({config.POSITION_SYNC_MAX_RETRY}次)，"
                f"停止重试，等待下一轮定时同步"
            )
            return

        self._sync_retry_count += 1
        logger.info(
            f"安排第 {self._sync_retry_count} 次同步重试，"
            f"{config.POSITION_SYNC_RETRY_DELAY}秒后执行"
        )
        timer = threading.Timer(config.POSITION_SYNC_RETRY_DELAY, self._retry_sync)
        timer.daemon = True
        timer.start()

    def _retry_sync(self):
        """重试同步"""
        sync_lock = self.__dict__.setdefault('_memory_sync_lock', threading.RLock())
        with sync_lock:
            logger.info("执行同步重试")
            self._sync_last_error = None
            try:
                self._sync_memory_to_db()
            except Exception as e:
                # _sync_memory_to_db 正常情况下自己吞异常，这里兜底未预期的外抛
                self._sync_last_error = e

            if self._sync_last_error is None:
                self._sync_retry_count = 0
                logger.info("同步重试成功")
            else:
                logger.error(f"同步重试失败: {self._sync_last_error}")
                # 失败不清零计数器，由 _sync_memory_to_db 内的排程继续推进直至上限

    def start_sync_thread(self):
        """启动定时同步线程"""
        self.sync_stop_flag = False
        self.sync_thread = threading.Thread(target=self._sync_loop)
        self.sync_thread.daemon = True
        self.sync_thread.start()
        logger.info("同步线程启动")

    def stop_sync_thread(self):
        """停止定时同步线程"""
        if self.sync_thread and self.sync_thread.is_alive():
            self.sync_stop_flag = True
            self.sync_thread.join(timeout=5)
            logger.info("同步线程停止")

    # position_manager.py:_sync_loop() 方法修改
    def _sync_loop(self):
        """定时同步循环 - 增强版（支持定期版本升级）"""
        while not self.sync_stop_flag:
            try:
                # 原有的数据库同步
                self._sync_memory_to_db()

                # 新增：每1分钟执行一次全量刷新
                current_time = time.time()
                if (current_time - self.last_full_refresh_time) >= self.full_refresh_interval:
                    if hasattr(config, 'ENABLE_SIMULATION_MODE') and config.ENABLE_SIMULATION_MODE:
                        logger.info("执行模拟交易全量数据刷新")
                        self._full_refresh_simulation_data()
                        self.last_full_refresh_time = current_time

                # 新增：模拟交易模式下的价格更新
                if hasattr(config, 'ENABLE_SIMULATION_MODE') and config.ENABLE_SIMULATION_MODE:
                    # 在交易时间内更频繁地更新价格
                    if config.is_trade_time():
                        logger.debug("模拟交易模式：更新持仓价格和指标")
                        self.update_all_positions_price()  # 更新价格
                        self._increment_data_version()      # 触发版本更新

                # ⭐ 可选：定期自动升级版本号（默认关闭，避免前端频繁全量刷新）
                # 如需启用，请在 config.py 中设置 ENABLE_VERSION_HEARTBEAT = True
                enable_version_heartbeat = getattr(config, 'ENABLE_VERSION_HEARTBEAT', False)
                if enable_version_heartbeat and (current_time - self.last_version_increment_time) >= self.version_increment_interval:
                    with self.version_lock:
                        self.data_version += 1
                        self.last_version_increment_time = current_time
                        # logger.info(f"⏰ 定期版本升级: v{self.data_version} (间隔: {self.version_increment_interval}秒)")

                # ⭐ 优化: 使用配置文件中的同步间隔(15秒)
                sleep_time = int(config.POSITION_SYNC_INTERVAL)

                for _ in range(sleep_time):
                    if self.sync_stop_flag:
                        break
                    time.sleep(1)

            except Exception as e:
                logger.error(f"定时同步循环出错: {str(e)}")
                time.sleep(60)  # 出错后等待一分钟再继续

    def _invalidate_positions_cache(self, reason=""):
        """失效持仓缓存，强制下一次 get_all_positions() 真正重新加载。

        ⚠️ 必须成对复位 last_position_update_time：get_all_positions() 只有在
        距上次刷新超过 position_update_interval(10秒) 时才重建缓存，否则直接走
        `positions_cache is None -> return pd.DataFrame()` 分支。只置 None 不复位
        TTL 会让**所有**股票在最长 10 秒内都表现为"无持仓"，进而让监控循环走
        `positions_df.empty -> sleep(60)`，止盈止损与网格信号静默停摆
        （2026-09-16 实盘日志中已发生 168 秒停摆）。
        """
        self.positions_cache = None
        self.last_position_update_time = 0
        if reason:
            logger.debug(f"持仓缓存已失效（原因: {reason}）")

    def _maybe_reconcile_missing_trades(self, positions_df):
        """首次、持仓数量变化及定期核对全账户成交，失败后保留重试条件。"""
        if getattr(config, 'ENABLE_SIMULATION_MODE', False) or positions_df is None:
            return
        lock = getattr(self, '_trade_reconcile_lock', None)
        if lock is None:
            self._trade_reconcile_lock = lock = threading.RLock()
        if not lock.acquire(False):
            return
        try:
            quantities = {}
            if not positions_df.empty and 'stock_code' in positions_df.columns:
                for _, row in positions_df.iterrows():
                    quantities[str(row['stock_code']).split('.')[0]] = row.get('volume')
            now = time.monotonic()
            previous = getattr(self, '_reconciled_position_quantities', None)
            periodic = now - getattr(self, '_last_trade_reconcile_time', 0) >= config.TRADE_RECONCILE_INTERVAL_SECONDS
            if self._trade_reconcile_done and quantities == previous and not periodic:
                return
            trigger = ("启动后首次持仓同步" if not self._trade_reconcile_done else
                       "持仓数量变化" if quantities != previous else "定期全账户成交核对")
            from trading_executor import get_trading_executor
            get_trading_executor().reconcile_missing_trades(reason=trigger)
            self._trade_reconcile_done = True
            self._reconciled_stock_codes = set(quantities)
            self._reconciled_position_quantities = quantities
            self._last_trade_reconcile_time = now
        except Exception as e:
            logger.warning(f"[对账] 成交流水对账触发失败: {e}")
        finally:
            lock.release()

    def get_all_positions(self):
        """获取所有持仓"""
        try:
            # 模拟模式：直接从内存数据库返回，不调用实盘API
            if hasattr(config, 'ENABLE_SIMULATION_MODE') and config.ENABLE_SIMULATION_MODE:
                with self.memory_conn_lock:
                    query = "SELECT * FROM positions"
                    positions_df = pd.read_sql_query(query, self.memory_conn)

                # 确保数值列类型正确
                if not positions_df.empty:
                    numeric_columns = ['volume', 'available', 'cost_price', 'current_price',
                                        'market_value', 'profit_ratio', 'highest_price', 'stop_loss_price','breakout_highest_price']
                    for col in numeric_columns:
                        if col in positions_df.columns:
                            positions_df[col] = pd.to_numeric(positions_df[col], errors='coerce').fillna(0)

                    if 'profit_triggered' in positions_df.columns:
                        positions_df['profit_triggered'] = pd.to_numeric(positions_df['profit_triggered'], errors='coerce').fillna(0).astype(bool)
                    if 'profit_breakout_triggered' in positions_df.columns:
                        positions_df['profit_breakout_triggered'] = pd.to_numeric(positions_df['profit_breakout_triggered'], errors='coerce').fillna(0).astype(bool)

                return positions_df.copy() if not positions_df.empty else pd.DataFrame()

            # 实盘模式：调用QMT API
            if self.qmt_trader is None:
                logger.warning("qmt_trader未初始化，返回空DataFrame")
                return pd.DataFrame()

            current_time = time.time()

            # 只在时间间隔到达后更新数据
            if (current_time - self.last_position_update_time) >= self.position_update_interval:
                # 获取实盘持仓数据
                try:
                    position_query_valid = True
                    real_positions_df = self.qmt_trader.position()

                    # 检查实盘数据
                    if real_positions_df is None:
                        logger.warning("实盘持仓数据获取失败，返回None")
                        position_query_valid = False
                        real_positions_df = pd.DataFrame()  # 使用空DataFrame而不是None
                    elif not isinstance(real_positions_df, pd.DataFrame):
                        logger.warning(f"实盘持仓数据类型错误: {type(real_positions_df)}，将转换为DataFrame")
                        try:
                            # 尝试转换为DataFrame
                            real_positions_df = pd.DataFrame(real_positions_df)
                        except:
                            position_query_valid = False
                            real_positions_df = pd.DataFrame()  # 转换失败则使用空DataFrame

                    # 同步实盘持仓数据到内存数据库
                    if not real_positions_df.empty:
                        self.empty_real_position_count = 0
                        self._sync_real_positions_to_memory(real_positions_df)
                    elif position_query_valid:
                        self._handle_empty_real_positions()
                    else:
                        self.empty_real_position_count = 0

                    # 读取数据到局部变量，避免就地修改 self.positions_cache 时与其他
                    # 线程的 .copy() 调用产生竞态（Gaps in blk ref_locs）
                    with self.memory_conn_lock:
                        query = "SELECT * FROM positions"
                        new_cache = pd.read_sql_query(query, self.memory_conn)

                    # 在局部变量上完成所有列类型修正，不触碰 self.positions_cache
                    if not new_cache.empty:
                        numeric_columns = ['volume', 'available', 'cost_price', 'current_price',
                                            'market_value', 'profit_ratio', 'highest_price', 'stop_loss_price','breakout_highest_price']
                        for col in numeric_columns:
                            if col in new_cache.columns:
                                new_cache[col] = pd.to_numeric(new_cache[col], errors='coerce').fillna(0)

                        if 'profit_triggered' in new_cache.columns:
                            new_cache['profit_triggered'] = pd.to_numeric(new_cache['profit_triggered'], errors='coerce').fillna(0).astype(bool)

                        if 'profit_breakout_triggered' in new_cache.columns:
                            new_cache['profit_breakout_triggered'] = pd.to_numeric(new_cache['profit_breakout_triggered'], errors='coerce').fillna(0).astype(bool)

                    # 原子赋值：CPython STORE_ATTR 是单字节码操作，确保其他线程
                    # 读到的 self.positions_cache 始终是完整对象
                    self._update_position_restrictions(new_cache, real_positions_df,
                                                       position_query_valid, current_time)
                    self.positions_cache = new_cache
                    self.last_position_update_time = current_time
                    logger.debug(f"更新持仓缓存，共 {len(self.positions_cache)} 条记录")
                except Exception as e:
                    if (
                            getattr(self.qmt_trader, 'position_snapshot_valid', None) is False):
                        log_throttled(logger, logging.WARNING, 'ipc_position_unavailable',
                                      f'[IPC] 持仓快照不可用，保留最后有效持仓: {e}')
                        if self.positions_cache is None:
                            with self.memory_conn_lock:
                                self.positions_cache = pd.read_sql_query("SELECT * FROM positions", self.memory_conn)
                    else:
                        logger.error(f"获取和处理持仓数据时出错: {str(e)}")
                        if self.positions_cache is None:
                            self.positions_cache = pd.DataFrame()

            # 返回缓存数据的副本
            return self.positions_cache.copy() if self.positions_cache is not None else pd.DataFrame()
        except Exception as e:
            logger.error(f"获取所有持仓信息时出错: {str(e)}")
            return pd.DataFrame()  # 出错时返回空DataFrame
    
    def get_position(self, stock_code):
        """
        获取指定股票的持仓 - 修复版本：基于get_all_positions从QMT接口获取最新持仓
        🔑 关键修复：使用字典映射避免字段索引依赖
        """
        try:
            if not stock_code:
                return None
                
            # 🔑 关键修复：从QMT接口获取所有最新持仓
            all_positions = self.get_all_positions()
            
            if all_positions is None or all_positions.empty:
                logger.debug(f"{stock_code} 未找到任何持仓")
                return None
            
            # 🔑 标准化股票代码进行匹配（处理带后缀的情况）
            stock_code_simple = stock_code.split('.')[0] if '.' in stock_code else stock_code
            
            # 🔑 从QMT持仓数据中筛选指定股票（避免字段索引依赖）
            position_row = None
            
            # 检查可能的股票代码字段名
            possible_code_fields = ['stock_code', '证券代码', 'code']
            code_field = None
            
            for field in possible_code_fields:
                if field in all_positions.columns:
                    code_field = field
                    break
            
            if code_field is None:
                logger.error(f"持仓数据中未找到股票代码字段，可用字段: {list(all_positions.columns)}")
                return None
            
            # 筛选指定股票
            for _, row in all_positions.iterrows():
                row_stock_code = str(row[code_field])
                row_stock_code_simple = row_stock_code.split('.')[0] if '.' in row_stock_code else row_stock_code
                
                if row_stock_code_simple == stock_code_simple:
                    position_row = row
                    break
            
            if position_row is None:
                logger.debug(f"{stock_code} 在持仓中未找到")
                return None
            
            # 🔑 字段映射：将QMT中文字段名映射到标准英文字段名
            field_mapping = {
                # QMT接口字段名 -> 标准字段名
                '证券代码': 'stock_code',
                '证券名称': 'stock_name', 
                '股票余额': 'volume',
                '可用余额': 'available',
                '成本价': 'cost_price',
                '参考成本价': 'cost_price',
                '平均建仓成本': 'cost_price',
                '市值': 'market_value',
                '市价': 'current_price',
                '盈亏': 'profit_loss',
                '盈亏比(%)': 'profit_ratio',
                
                # 如果已经是英文字段名，保持不变
                'stock_code': 'stock_code',
                'stock_name': 'stock_name',
                'volume': 'volume',
                'available': 'available', 
                'cost_price': 'cost_price',
                'current_price': 'current_price',
                'market_value': 'market_value',
                'profit_ratio': 'profit_ratio',
                'highest_price': 'highest_price',
                'stop_loss_price': 'stop_loss_price',
                'profit_triggered': 'profit_triggered',
                'open_date': 'open_date',
                'profit_breakout_triggered': 'profit_breakout_triggered',
                'breakout_highest_price': 'breakout_highest_price',
                'stop_profit_enabled': 'stop_profit_enabled',
                'last_update': 'last_update',
                'unavailable_volume': 'unavailable_volume',
                'restriction_reason': 'restriction_reason',
                'restriction_detail': 'restriction_detail',
                'position_asof': 'position_asof'
            }
            
            # 🔑 构建标准化的持仓字典
            position_dict = {}
            
            # 映射已有字段
            for original_field, standard_field in field_mapping.items():
                if original_field in position_row.index and position_row[original_field] is not None:
                    position_dict[standard_field] = position_row[original_field]
            
            # 🔑 确保基础字段存在，添加默认值
            if 'stock_code' not in position_dict:
                position_dict['stock_code'] = stock_code
                
            if 'stock_name' not in position_dict:
                position_dict['stock_name'] = stock_code
                
            # 🔑 计算缺失的字段
            try:
                volume = float(position_dict.get('volume', 0))
                market_value = float(position_dict.get('market_value', 0))
                cost_price = float(position_dict.get('cost_price', 0))
                
                # 计算当前价格（如果缺失）
                if 'current_price' not in position_dict and volume > 0 and market_value > 0:
                    position_dict['current_price'] = round(market_value / volume, 2)
                
                # 计算盈亏比例（如果缺失）
                if 'profit_ratio' not in position_dict and cost_price > 0:
                    current_price = float(position_dict.get('current_price', cost_price))
                    position_dict['profit_ratio'] = round(100 * (current_price - cost_price) / cost_price, 2)
                    
            except (ValueError, TypeError, ZeroDivisionError):
                pass  # 计算失败时保持原值
            
            # 🔑 为策略字段添加默认值（这些字段通常不在QMT接口中）
            strategy_defaults = {
                'highest_price': position_dict.get('current_price', position_dict.get('cost_price', 0)),
                'stop_loss_price': 0.0,
                'profit_triggered': False,
                'profit_breakout_triggered': False,
                'breakout_highest_price': 0.0,
                'stop_profit_enabled': True,
                'open_date': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                'last_update': datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            }
            
            for field, default_value in strategy_defaults.items():
                if field not in position_dict:
                    position_dict[field] = default_value
            
            # 🔑 数据类型安全转换
            # 数值字段
            numeric_fields = ['volume', 'available', 'cost_price', 'current_price', 'market_value', 
                            'profit_ratio', 'highest_price', 'stop_loss_price', 'breakout_highest_price']
            
            for field in numeric_fields:
                if field in position_dict and position_dict[field] is not None:
                    try:
                        position_dict[field] = float(position_dict[field])
                    except (ValueError, TypeError):
                        logger.warning(f"{stock_code} 字段 {field} 转换失败: {position_dict[field]}")
                        position_dict[field] = 0.0
            
            # 整数字段
            integer_fields = ['volume', 'available']
            for field in integer_fields:
                if field in position_dict:
                    try:
                        position_dict[field] = int(float(position_dict[field]))
                    except (ValueError, TypeError):
                        position_dict[field] = 0
            
            # 布尔字段
            boolean_fields = ['profit_triggered', 'profit_breakout_triggered', 'stop_profit_enabled']
            for field in boolean_fields:
                if field in position_dict:
                    if isinstance(position_dict[field], str):
                        position_dict[field] = position_dict[field].lower() in ['true', '1', 't', 'y', 'yes']
                    else:
                        position_dict[field] = bool(position_dict[field]) if position_dict[field] is not None else False
            
            # 🔑 数据合理性验证
            cost_price = position_dict.get('cost_price', 0)
            if cost_price > 0:
                # 验证最高价
                highest_price = position_dict.get('highest_price', 0)
                current_price = position_dict.get('current_price', cost_price)

                if highest_price <= 0 or highest_price > cost_price * 20 or highest_price < cost_price * 0.1:
                    logger.warning(f"{stock_code} 最高价数据异常: {highest_price:.2f}，修正为当前价格")
                    position_dict['highest_price'] = max(cost_price, current_price)

                # 修复：验证止损价 - 区分固定止损和动态止盈
                stop_loss_price = position_dict.get('stop_loss_price', 0)
                profit_triggered = position_dict.get('profit_triggered', False)

                if profit_triggered:
                    # 动态止盈场景：止损价应该在最高价的0.75-1.0倍之间（允许15%-25%回撤）
                    # 修复：stop_loss_price == highest_price 是 take_profit_coefficient=1.0 旧 bug 留下的脏数据，需重算
                    need_recalc = False
                    if stop_loss_price > highest_price:
                        logger.warning(f"{stock_code} 动态止盈价数据异常: {stop_loss_price:.2f} > 最高价 {highest_price:.2f}，重新计算")
                        need_recalc = True
                    elif stop_loss_price >= highest_price * 0.999:
                        # stop_loss_price ≈ highest_price，说明是旧 bug（系数=1.0）写入的脏数据
                        logger.warning(f"{stock_code} 动态止盈价异常(等于最高价): {stop_loss_price:.2f}，重新计算")
                        need_recalc = True
                    elif stop_loss_price == 0 or stop_loss_price < highest_price * 0.7:
                        # 止损价为0或异常小，重新计算
                        if stop_loss_price > 0:
                            logger.warning(f"{stock_code} 动态止盈价数据异常: {stop_loss_price:.2f} < 最高价*0.7 ({highest_price * 0.7:.2f})，重新计算")
                        need_recalc = True
                    if need_recalc:
                        base_cost_price = position_dict.get('base_cost_price')
                        effective_cost = cost_price if cost_price > 0 else (base_cost_price if base_cost_price and base_cost_price > 0 else 0.01)
                        recalculated_stop_loss = self.calculate_stop_loss_price(effective_cost, highest_price, profit_triggered)
                        position_dict['stop_loss_price'] = recalculated_stop_loss if recalculated_stop_loss else 0.0
                        new_slp = position_dict['stop_loss_price']
                        # 同时更新内存DB和SQLite（不依赖定时同步，模拟模式下也需持久化）
                        with self.memory_conn_lock:
                            cursor = self.memory_conn.cursor()
                            cursor.execute("UPDATE positions SET stop_loss_price=? WHERE stock_code=?",
                                         (new_slp, stock_code))
                            self.memory_conn.commit()
                        sqlite_conn = None
                        try:
                            sqlite_conn = sqlite3.connect(config.DB_PATH)
                            sqlite_conn.execute("PRAGMA busy_timeout = 5000")
                            sqlite_conn.execute("UPDATE positions SET stop_loss_price=? WHERE stock_code=?",
                                               (new_slp, stock_code))
                            sqlite_conn.commit()
                            logger.info(f"{stock_code} 动态止损脏数据已修正并持久化: {stop_loss_price:.2f} -> {new_slp:.2f}")
                        except Exception as e:
                            logger.warning(f"{stock_code} 修正止损价写入SQLite失败(内存已修正): {e}")
                        finally:
                            # 必须显式关闭：异常的 traceback 会引用当前 frame 进而引用
                            # 该连接，靠引用计数回收并不可靠。连接一旦带着未提交的写
                            # 事务泄漏，会持有 RESERVED 锁，全库写入永久 database is locked。
                            if sqlite_conn is not None:
                                try:
                                    sqlite_conn.close()
                                except Exception:
                                    pass
                    # else: 动态止盈价正常，不警告
                else:
                    # 固定止损场景：止损价应该在成本价的0.85-1.0倍之间（0-15%止损）
                    if stop_loss_price > cost_price:
                        logger.warning(f"{stock_code} 固定止损价数据异常: {stop_loss_price:.2f} > 成本价 {cost_price:.2f}，重新计算")
                        recalculated_stop_loss = self.calculate_stop_loss_price(cost_price, highest_price, profit_triggered)
                        position_dict['stop_loss_price'] = recalculated_stop_loss if recalculated_stop_loss else 0.0
                        # 更新内存数据库（P0修复: 添加锁保护）
                        with self.memory_conn_lock:
                            cursor = self.memory_conn.cursor()
                            cursor.execute("UPDATE positions SET stop_loss_price=? WHERE stock_code=?",
                                         (position_dict['stop_loss_price'], stock_code))
                            self.memory_conn.commit()
                    elif stop_loss_price == 0 or stop_loss_price < cost_price * 0.85:
                        if stop_loss_price > 0:
                            logger.warning(f"{stock_code} 固定止损价数据异常: {stop_loss_price:.2f} < 成本价*0.85 ({cost_price * 0.85:.2f})，重新计算")
                        recalculated_stop_loss = self.calculate_stop_loss_price(cost_price, highest_price, profit_triggered)
                        position_dict['stop_loss_price'] = recalculated_stop_loss if recalculated_stop_loss else 0.0
                        # 更新内存数据库（P0修复: 添加锁保护）
                        with self.memory_conn_lock:
                            cursor = self.memory_conn.cursor()
                            cursor.execute("UPDATE positions SET stop_loss_price=? WHERE stock_code=?",
                                         (position_dict['stop_loss_price'], stock_code))
                            self.memory_conn.commit()
            
            logger.debug(f"获取 {stock_code} 持仓成功: 数量={position_dict.get('volume', 0)}, 成本价={position_dict.get('cost_price', 0):.2f}")
            position_dict.update(self.get_position_restriction(stock_code, position_dict))
            return position_dict
            
        except Exception as e:
            logger.error(f"获取 {stock_code} 的持仓信息时出错: {str(e)}")
            return None
        
    def _is_test_environment(self):
        """判断是否为测试环境"""
        # 可以根据需要修改判断逻辑
        return 'unittest' in sys.modules

    def _update_position_restrictions(self, frame, raw_positions, valid, query_time):
        """每次持仓同步批量取得证据，Web 和逐股检测复用结果。"""
        orders = trades = None
        if valid and not raw_positions.empty:
            try:
                orders = self.qmt_trader.query_stock_orders()
            except Exception as e:
                logger.debug(f"受限原因的委托证据不可用: {e}")
            try:
                trades = self.qmt_trader.query_stock_trades()
            except Exception as e:
                logger.debug(f"受限原因的成交证据不可用: {e}")
        raw = {str(r.get('证券代码', ''))[:6]: r for r in raw_positions.to_dict('records')}
        metadata = {}
        asof = datetime.fromtimestamp(query_time).isoformat(timespec='seconds')
        for position in frame.to_dict('records'):
            code = str(position['stock_code'])[:6]
            source = raw.get(code)
            reliable = valid and position_quantities(source) == position_quantities(position)
            reliable = reliable and position_quantities(source) is not None
            proof_position = dict(position, account_id=source.get('资金账号') if source else None)
            source_asof = source.get('快照时间') if source and config.ENABLE_QMT_IPC_FALLBACK else asof
            info = classify_position_restriction(proof_position, trades=trades, orders=orders,
                                                  position_asof=source_asof if reliable else None, fresh=reliable)
            metadata[code] = dict(info, quantities=position_quantities(position))
        with self.memory_conn_lock:
            self._position_restrictions = metadata
        for key in ('unavailable_volume', 'restriction_reason', 'restriction_detail', 'position_asof'):
            frame[key] = [metadata[str(code)[:6]][key] for code in frame.get('stock_code', [])]
        if metadata:
            self._increment_data_version()

    def get_position_restriction(self, stock_code, position):
        """返回持仓受限状态；旧库、旧快照和字段不足一律保留待确认。"""
        if config.ENABLE_SIMULATION_MODE:
            return classify_position_restriction(position)
        with self.memory_conn_lock:
            info = dict(getattr(self, '_position_restrictions', {}).get(str(stock_code)[:6], {}))
        asof = info.get('position_asof')
        fresh = False
        if asof and info.get('quantities') == position_quantities(position):
            timestamp = datetime.fromisoformat(asof)
            age = (datetime.now() - timestamp).total_seconds()
            max_age = (config.QMT_IPC_SNAPSHOT_MAX_AGE_SECONDS if config.ENABLE_QMT_IPC_FALLBACK
                       else config.QMT_POSITION_QUERY_INTERVAL + config.MONITOR_CALL_TIMEOUT)
            fresh = (timestamp.date() == datetime.now().date() and 0 <= age <= max_age)
        if not fresh:
            return classify_position_restriction(position, position_asof=asof, fresh=False)
        return {key: value for key, value in info.items() if key != 'quantities'}

    def _notify_position_restriction(self, stock_code, position, stop_loss=False):
        """仅在受限数量、原因或止损状态改变时通知，正常冻结不刷故障告警。"""
        quantities = position_quantities(position)
        if quantities is None:
            return
        info = self.get_position_restriction(stock_code, position)
        state = (datetime.now().date(), quantities, info['restriction_reason'], stop_loss)
        with self.signal_lock:
            previous = self._restriction_log_states.get(stock_code)
            self._restriction_log_states[stock_code] = state
        if state == previous:
            return
        volume, available = quantities
        if volume > available:
            message = (f"[持仓受限] {stock_code} 可卖={available}，不可卖={volume - available}，"
                       f"原因={info['restriction_detail']}")
            if stop_loss:
                logger.warning(f"{message}；已触发止损，继续监控并仅处理可卖部分")
            elif info['restriction_reason'] == 'unknown':
                logger.warning(message)
            else:
                logger.info(message)
        elif previous and previous[1][0] > previous[1][1]:
            logger.info(f"[持仓受限] {stock_code} 可卖数量已恢复，重新评估当前交易条件")

    def _update_stock_positions_file(self, current_positions):
        """
        更新 stock_positions.json 文件，如果内容有变化则写入。

        参数:
        current_positions (set): 当前持仓的股票代码集合
        """
        try:
            if os.path.exists(self.stock_positions_file):
                with open(self.stock_positions_file, "r") as f:
                    try:
                        existing_positions = set(json.load(f))
                    except json.JSONDecodeError:
                        logger.warning(f"Error decoding JSON from {self.stock_positions_file}. Overwriting with current positions.")
                        existing_positions = set()
            else:
                existing_positions = set()

            if existing_positions != current_positions:
                with open(self.stock_positions_file, "w") as f:
                    json.dump(sorted(list(current_positions)), f, indent=4, ensure_ascii=False)  # Sort for consistency
                logger.info(f"更新 {self.stock_positions_file} with new positions.")

            self._sync_runtime_stock_pool(current_positions)

        except Exception as e:
            logger.error(f"更新出错 {self.stock_positions_file}: {str(e)}")

    def _sync_runtime_stock_pool(self, current_positions):
        """同步运行态股票池，避免文件已更新但进程仍轮询旧股票。"""
        runtime_pool = sorted({
            str(code).strip()
            for code in (current_positions or [])
            if code is not None and str(code).strip()
        })
        if list(getattr(config, 'STOCK_POOL', []) or []) != runtime_pool:
            config.STOCK_POOL = runtime_pool
            logger.info(f"运行态股票池已同步: {runtime_pool}")

        prune_func = getattr(self.data_manager, 'prune_untracked_stocks', None)
        if callable(prune_func):
            prune_func(runtime_pool)

    def _log_cleared_position_cost_warning(self, stock_code, message):
        """对清仓残留持仓的成本价告警限频，避免非交易时段刷屏。"""
        interval = getattr(config, 'CLEARED_POSITION_WARNING_INTERVAL', 1800)
        now = time.time()
        last_ts = self._cleared_position_cost_warning_ts.get(stock_code, 0)

        if interval <= 0 or (now - last_ts) >= interval:
            logger.warning(message)
            self._cleared_position_cost_warning_ts[stock_code] = now
        else:
            logger.debug(message)

    def update_position(self, stock_code, volume, cost_price, current_price=None,
                   profit_ratio=None, market_value=None, available=None, open_date=None,
                   profit_triggered=None, highest_price=None, stop_loss_price=None,
                   stock_name=None,base_cost_price=None):
        """
        更新持仓信息 - 最小修改版本：仅将位置索引改为字典访问
        """
        try:
            # 确保stock_code有效
            if stock_code is None or stock_code == "":
                logger.error("股票代码不能为空")
                return False

            if stock_name is None:
                try:
                    # 使用data_manager获取股票名称
                    from data_manager import get_data_manager
                    data_manager = get_data_manager()
                    stock_name = data_manager.get_stock_name(stock_code)
                except Exception as e:
                    logger.warning(f"获取股票 {stock_code} 名称时出错: {str(e)}")
                    stock_name = stock_code  # 如果无法获取名称，使用代码代替

            # 数据预处理和验证
            p_volume = int(float(volume)) if volume is not None else 0

            if p_volume <= 0:
                # 修复: 当持仓量为0时,优先使用base_cost_price保留历史成本,避免成本价变为0
                if base_cost_price is not None and base_cost_price > 0:
                    # 优先使用base_cost_price(初次建仓成本)
                    final_cost_price = float(base_cost_price)
                    logger.debug(f"{stock_code} 持仓已清空,使用base_cost_price保留历史成本: {final_cost_price:.2f}")
                elif cost_price is not None and cost_price > 0:
                    # 其次使用QMT返回的cost_price
                    final_cost_price = float(cost_price)
                    logger.debug(f"{stock_code} 持仓已清空,使用QMT返回的cost_price: {final_cost_price:.2f}")
                else:
                    # 从数据库获取最后的有效成本价
                    try:
                        with self.memory_conn_lock:
                            db_cursor = self.memory_conn.cursor()
                            db_cursor.execute("SELECT cost_price, base_cost_price FROM positions WHERE stock_code=?", (stock_code,))
                            db_row = db_cursor.fetchone()
                        if db_row:
                            db_cost = db_row[0]
                            db_base_cost = db_row[1]
                            if db_base_cost is not None and db_base_cost > 0:
                                final_cost_price = float(db_base_cost)
                                logger.info(f"{stock_code} 持仓已清空,从数据库保留base_cost: {final_cost_price:.2f}")
                            elif db_cost is not None and db_cost > 0:
                                final_cost_price = float(db_cost)
                                logger.info(f"{stock_code} 持仓已清空,从数据库保留cost_price: {final_cost_price:.2f}")
                            else:
                                final_cost_price = 0.0
                                self._log_cleared_position_cost_warning(
                                    stock_code,
                                    f"{stock_code} 持仓已清空且无有效成本价,设为0(建议删除此持仓记录)"
                                )
                        else:
                            final_cost_price = 0.0
                            self._log_cleared_position_cost_warning(
                                stock_code,
                                f"{stock_code} 持仓已清空且数据库无记录,成本价设为0"
                            )
                    except Exception as e:
                        logger.error(f"{stock_code} 查询数据库历史成本时出错: {e}")
                        final_cost_price = 0.0
            else:
                # 有持仓时，成本价处理逻辑
                # 🔧 修复: 当QMT返回负值或无效成本价时,使用base_cost_price
                if cost_price is not None and cost_price > 0:
                    final_cost_price = float(cost_price)
                elif base_cost_price is not None and base_cost_price > 0:
                    # QMT成本价无效,使用base_cost_price
                    final_cost_price = float(base_cost_price)
                    cost_price_disp = f"{cost_price:.2f}" if cost_price is not None else "None"
                    logger.debug(f"{stock_code} QMT成本价无效({cost_price_disp}),使用base_cost_price: {final_cost_price:.2f}")
                else:
                    # 最后兜底,设最小值0.01
                    final_cost_price = 0.01

            # 统一保留2位小数（QMT返回的成本价可能有多位小数，如57.95875）
            if final_cost_price > 0:
                final_cost_price = round(final_cost_price, 2)

            # 同时确保base_cost_price始终保留
            incoming_base_cost_price = None
            try:
                if base_cost_price is not None and float(base_cost_price) > 0:
                    incoming_base_cost_price = round(float(base_cost_price), 2)
            except (ValueError, TypeError):
                incoming_base_cost_price = None
            p_base_cost_price = incoming_base_cost_price if incoming_base_cost_price is not None else (
                final_cost_price if final_cost_price > 0 else None
            )

            final_current_price = float(current_price) if current_price is not None else final_cost_price
            final_highest_price = float(current_price) if current_price is not None else final_cost_price
            p_market_value = float(market_value) if market_value is not None else (p_volume * final_current_price)
            p_available = int(available) if available is not None else p_volume

            if final_cost_price > 0:
                p_profit_ratio = float(profit_ratio) if profit_ratio is not None else (
                    round(100 * (final_current_price - final_cost_price) / final_cost_price, 2)
                )
            else:
                # 成本价为0时，盈亏率也设为0
                p_profit_ratio = 0.0

            # profit_triggered 布尔值转换
            if isinstance(profit_triggered, str):
                p_profit_triggered = profit_triggered.lower() in ['true', '1', 't', 'y', 'yes']
            else:
                p_profit_triggered = bool(profit_triggered)

            p_profit_triggered = bool(profit_triggered) if profit_triggered is not None else False


            # 获取当前时间
            now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

            def _fmt_optional_price(value):
                return f"{value:.2f}" if value is not None else "None"

            def _is_valid_stock_name(name):
                if name is None:
                    return False
                name = str(name).strip()
                if not name or name in ('--', 'None', 'nan'):
                    return False
                stock_code_simple = str(stock_code).split('.')[0]
                name_simple = name.split('.')[0] if '.' in name else name
                return name_simple != stock_code_simple

            with self.memory_conn_lock:
                cursor = self.memory_conn.cursor()

                # P0修复: 不修改全局row_factory，使用cursor.description手动构建字典
                dict_cursor = self.memory_conn.cursor()
                dict_cursor.execute("SELECT open_date, profit_triggered, highest_price, cost_price, stop_loss_price, stock_name, base_cost_price FROM positions WHERE stock_code=?", (stock_code,))
                row = dict_cursor.fetchone()

                # 手动构建字典以避免修改全局row_factory
                result_row = None
                if row:
                    columns = [desc[0] for desc in dict_cursor.description]
                    result_row = dict(zip(columns, row))

                if result_row:
                    # 更新持仓 - 【关键修改】使用字典访问替代位置索引
                    if open_date is None:
                        open_date = result_row['open_date']  # 替代 result[0]

                    # 保护profit_triggered状态 - 【关键修改】
                    existing_profit_triggered = bool(result_row['profit_triggered']) if result_row['profit_triggered'] is not None else False  # 替代 result[1]
                    final_profit_triggered = p_profit_triggered if p_profit_triggered == True else existing_profit_triggered

                    # 更新最高价 - 【关键修改】增加异常处理
                    try:
                        old_db_highest_price = float(result_row['highest_price']) if result_row['highest_price'] is not None else None  # 替代 result[2]
                    except (ValueError, TypeError):
                        logger.warning(f"{stock_code} 数据库中的最高价数据异常，重置为None")
                        old_db_highest_price = None

                    if old_db_highest_price is not None and old_db_highest_price > 0:
                        final_highest_price = max(old_db_highest_price, final_current_price)
                    else:
                        final_highest_price = max(final_cost_price, final_current_price)

                    # 【修复变量赋值逻辑】先处理传入的stop_loss_price参数
                    if stop_loss_price is not None:
                        final_stop_loss_price = round(float(stop_loss_price), 2)
                    else:
                        final_stop_loss_price = None

                    # 获取数据库中的旧成本价
                    old_db_cost_price = float(result_row['cost_price']) if result_row['cost_price'] is not None else None
                    try:
                        old_db_base_cost_price = float(result_row['base_cost_price']) if result_row.get('base_cost_price') is not None else None
                    except (ValueError, TypeError):
                        old_db_base_cost_price = None

                    if old_db_base_cost_price is not None and old_db_base_cost_price > 0:
                        final_base_cost_price = round(old_db_base_cost_price, 2)
                    else:
                        final_base_cost_price = p_base_cost_price

                    # 如果最高价发生可见变化，强制重新计算止损价格
                    highest_changed_logged = False
                    if _price_changed_at_display_precision(old_db_highest_price, final_highest_price):
                        calculated_slp = self.calculate_stop_loss_price(final_cost_price, final_highest_price, final_profit_triggered)
                        final_stop_loss_price = round(calculated_slp, 2) if calculated_slp is not None else None
                        old_slp = float(result_row['stop_loss_price']) if result_row['stop_loss_price'] is not None else None
                        if final_stop_loss_price != old_slp:
                            logger.info(
                                f"{stock_code} 最高价变化：{_fmt_optional_price(old_db_highest_price)} -> "
                                f"{_fmt_optional_price(final_highest_price)}，止损价更新：{_fmt_optional_price(old_slp)} -> "
                                f"{_fmt_optional_price(final_stop_loss_price)}"
                            )
                        else:
                            logger.info(
                                f"{stock_code} 最高价变化：{_fmt_optional_price(old_db_highest_price)} -> "
                                f"{_fmt_optional_price(final_highest_price)}"
                            )
                        highest_changed_logged = True

                    # 🔑 如果成本价发生变化（补仓摊薄），也强制重新计算止损价格
                    elif old_db_cost_price is not None and abs(old_db_cost_price - final_cost_price) > 0.01:
                        logger.info(f"{stock_code} 成本价变化：{old_db_cost_price:.2f} -> {final_cost_price:.2f}，重新计算止损价格")
                        calculated_slp = self.calculate_stop_loss_price(final_cost_price, final_highest_price, final_profit_triggered)
                        final_stop_loss_price = round(calculated_slp, 2) if calculated_slp is not None else None

                    elif final_stop_loss_price is None:
                        # 如果没有传入止损价且最高价没变化，则重新计算
                        calculated_slp = self.calculate_stop_loss_price(final_cost_price, final_highest_price, final_profit_triggered)
                        final_stop_loss_price = round(calculated_slp, 2) if calculated_slp is not None else None

                    existing_stock_name = result_row.get('stock_name')
                    final_stock_name = stock_name
                    if not _is_valid_stock_name(final_stock_name) and _is_valid_stock_name(existing_stock_name):
                        final_stock_name = existing_stock_name
                    elif not _is_valid_stock_name(final_stock_name):
                        final_stock_name = stock_code


                    # 使用普通cursor执行更新
                    # 修复：同步更新 base_cost_price，确保加仓后"基准成本"字段保持最新
                    cursor.execute("""
                        UPDATE positions
                        SET volume=?, cost_price=?, base_cost_price=?, current_price=?, market_value=?, available=?,
                            profit_ratio=?, last_update=?, highest_price=?, stop_loss_price=?, profit_triggered=?, stock_name=?
                        WHERE stock_code=?
                    """, (int(p_volume), final_cost_price, final_base_cost_price, final_current_price, p_market_value, int(p_available),
                        p_profit_ratio, now, final_highest_price, final_stop_loss_price, final_profit_triggered, final_stock_name, stock_code))

                    # 【关键修改】使用字典访问记录变化
                    if final_profit_triggered != existing_profit_triggered:
                        logger.info(f"更新 {stock_code} 持仓: 首次止盈触发: 从 {existing_profit_triggered} 到 {final_profit_triggered}")
                    elif not highest_changed_logged and abs(final_highest_price - (old_db_highest_price or 0)) > 0.01:
                        logger.info(f"更新 {stock_code} 持仓: 最高价: 从 {_fmt_optional_price(old_db_highest_price)} 到 {_fmt_optional_price(final_highest_price)}")
                    elif not highest_changed_logged and final_stop_loss_price != (float(result_row['stop_loss_price']) if result_row['stop_loss_price'] is not None else None):  # 替代 result[3]
                        logger.info(f"更新 {stock_code} 持仓: 止损价: 从 {_fmt_optional_price(result_row['stop_loss_price'])} 到 {_fmt_optional_price(final_stop_loss_price)}")

                else:
                    # 新增持仓（保持原有逻辑不变）
                    if open_date is None:
                        open_date = now  # 新建仓时记录当前时间为open_date
                    profit_triggered = False
                    if final_highest_price is None:
                        final_highest_price = final_current_price
                    if p_base_cost_price is None:
                        p_base_cost_price = final_cost_price

                    # 计算止损价格
                    calculated_slp = self.calculate_stop_loss_price(final_cost_price, final_highest_price, profit_triggered)
                    final_stop_loss_price = round(calculated_slp, 2) if calculated_slp is not None else None

                    if not _is_valid_stock_name(stock_name):
                        stock_name = stock_code

                    cursor.execute("""
                        INSERT INTO positions
                        (stock_code, stock_name, volume, cost_price, base_cost_price, current_price, market_value, available, profit_ratio, last_update, open_date, profit_triggered, highest_price, stop_loss_price)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (stock_code, stock_name, int(p_volume), final_cost_price, p_base_cost_price, final_current_price, p_market_value,
                        int(p_available), p_profit_ratio, now, open_date, profit_triggered, final_highest_price, final_stop_loss_price))

                    logger.info(f"新增 {stock_code} 持仓: 数量={p_volume}, 成本价={_fmt_optional_price(final_cost_price)}, 最高价={_fmt_optional_price(final_highest_price)}, 止损价={_fmt_optional_price(final_stop_loss_price)}")

                # P0修复: commit操作（移除finally块和row_factory恢复）
                self.memory_conn.commit()

            # 强制触发版本更新（保持原有逻辑）
            self._increment_data_version()

            return True

        except Exception as e:
            logger.error(f"更新 {stock_code} 持仓Error: {str(e)}")
            try:
                with self.memory_conn_lock:
                    self.memory_conn.rollback()
            except:
                pass
            return False

    def _delete_position_direct(self, stock_code):
        """
        直接删除内存+SQLite持仓记录，不查询持仓详情

        与 remove_position 的区别：不调用 get_position（避免在持仓同步循环内
        经 get_all_positions 重入 _sync_real_positions_to_memory 造成无限递归），
        可安全用于同步行处理循环内。

        参数:
        stock_code (str): 股票代码

        返回:
        bool: 是否删除成功
        """
        try:
            with self.memory_conn_lock:
                cursor = self.memory_conn.cursor()
                cursor.execute("DELETE FROM positions WHERE stock_code=?", (stock_code,))
                self.memory_conn.commit()

                if cursor.rowcount > 0:
                    # 触发持仓数据版本更新
                    self._increment_data_version()
                    logger.info(f"已删除 {stock_code} 的持仓记录")

                    # 立即同步删除SQLite，不等待15秒同步线程（防止重启前来不及同步）
                    if not getattr(config, 'ENABLE_SIMULATION_MODE', True):
                        try:
                            import sqlite3 as _sq3
                            # 注意: sqlite3.Connection 的 with 只管理事务不关闭连接，
                            # 必须显式 close，否则 Windows 下文件句柄泄漏
                            _sq3_db = _sq3.connect(config.DB_PATH, timeout=5.0)
                            try:
                                _sq3_db.execute(
                                    "DELETE FROM positions WHERE rowid IN "
                                    "(SELECT rowid FROM positions WHERE stock_code=?)",
                                    (stock_code,)
                                )
                                _sq3_db.commit()
                            finally:
                                _sq3_db.close()
                            logger.debug(f"SQLite已即时删除持仓: {stock_code}")
                        except Exception as e:
                            logger.warning(f"SQLite即时删除 {stock_code} 失败，将由同步线程处理: {str(e)}")

                    return True
                else:
                    logger.warning(f"未找到 {stock_code} 的持仓记录，无需删除")
                    return False

        except Exception as e:
            logger.error(f"删除 {stock_code} 的持仓记录时出错: {str(e)}")
            with self.memory_conn_lock:
                self.memory_conn.rollback()
            return False

    def remove_position(self, stock_code):
        """
        删除持仓记录

        参数:
        stock_code (str): 股票代码

        返回:
        bool: 是否删除成功
        """
        try:
            position = self.get_position(stock_code)
            if position:
                profit_triggered = position.get('profit_triggered', False)
                profit_ratio = position.get('profit_ratio', 0)

                if profit_triggered:
                    logger.warning(f"⚠️  删除已触发止盈的持仓 {stock_code}，盈亏率: {profit_ratio:.2f}%")
                else:
                    logger.info(f"删除持仓 {stock_code}，盈亏率: {profit_ratio:.2f}%")

            return self._delete_position_direct(stock_code)

        except Exception as e:
            logger.error(f"删除 {stock_code} 的持仓记录时出错: {str(e)}")
            return False


    def get_data_version_info(self):
        """获取持仓数据版本信息"""
        expired = False
        if not config.ENABLE_SIMULATION_MODE:
            with self.memory_conn_lock:
                for info in getattr(self, '_position_restrictions', {}).values():
                    if not info.get('position_asof') or info.get('restriction_detail') == '持仓数据待刷新':
                        continue
                    timestamp = datetime.fromisoformat(info['position_asof'])
                    age = (datetime.now() - timestamp).total_seconds()
                    max_age = (config.QMT_IPC_SNAPSHOT_MAX_AGE_SECONDS if config.ENABLE_QMT_IPC_FALLBACK
                               else config.QMT_POSITION_QUERY_INTERVAL + config.MONITOR_CALL_TIMEOUT)
                    if timestamp.date() != datetime.now().date() or not 0 <= age <= max_age:
                        info.update(restriction_reason='unknown', restriction_detail='持仓数据待刷新')
                        expired = True
            if expired:
                self._increment_data_version()
        with self.version_lock:
            return {
                'version': self.data_version,
                'changed': self.data_changed,
                'timestamp': datetime.now().isoformat()
            }

    def mark_data_consumed(self):
        """标记持仓数据已被消费"""
        with self.version_lock:
            self.data_changed = False

    def update_all_positions_highest_price(self):
        """更新所有持仓的最高价"""
        try:
            positions = self.get_all_positions()
            if positions.empty:
                logger.debug("当前没有持仓，无需更新最高价")
                return

            now_ts = time.time()
            for _, position in positions.iterrows():
                stock_code = position['stock_code']

                # 安全获取最高价，确保不为None
                current_highest_price = 0.0
                if position['highest_price'] is not None:
                    try:
                        current_highest_price = float(position['highest_price'])
                    except (ValueError, TypeError):
                        current_highest_price = 0.0
                
                # 安全获取开仓日期
                open_date_str = position['open_date']
                try:
                    if isinstance(open_date_str, str):
                        open_date = datetime.strptime(open_date_str, '%Y-%m-%d %H:%M:%S')
                    else:
                        open_date = datetime.now()
                    
                    open_date_formatted = open_date.strftime('%Y-%m-%d')
                except (ValueError, TypeError):
                    open_date_formatted = datetime.now().strftime('%Y-%m-%d')

                # open_date_formatted 已在上方处理完成（避免解析失败导致未定义）

                # Get today's date for getStockData
                today_formatted = datetime.now().strftime('%Y-%m-%d')
                history_end_yyyymmdd = today_formatted.replace('-', '')
                history_end_formatted = today_formatted
                get_completed_end = getattr(self.data_manager, '_get_completed_history_end_date', None)
                normalize_date = getattr(self.data_manager, '_normalize_date_arg', None)
                if callable(get_completed_end) and callable(normalize_date):
                    try:
                        candidate = get_completed_end()
                        if isinstance(candidate, (str, int, float)):
                            normalized = normalize_date(candidate)
                            if isinstance(normalized, str) and normalized:
                                history_end_yyyymmdd = str(candidate).replace('-', '')[:8]
                                history_end_formatted = normalized
                    except Exception:
                        history_end_yyyymmdd = today_formatted.replace('-', '')
                        history_end_formatted = today_formatted

                # ===== 使用缓存的历史最高价（避免频繁调用行情接口）=====
                highest_price = 0.0
                cache = self.history_high_cache.get(stock_code)
                cache_valid = (
                    cache
                    and cache.get('open_date') == open_date_formatted
                    and (now_ts - cache.get('ts', 0)) < self.history_high_cache_ttl
                )

                if cache_valid:
                    highest_price = float(cache.get('high', 0.0) or 0.0)
                else:
                    # 优先使用本地数据库缓存
                    history_df = self.data_manager.get_history_data_from_db(
                        stock_code=stock_code,
                        start_date=open_date_formatted
                    )
                    if history_df is not None and not history_df.empty and 'high' in history_df.columns:
                        try:
                            highest_price = history_df['high'].astype(float).max()
                        except Exception:
                            highest_price = 0.0

                    # 如果本地无数据，才尝试从行情接口拉取（日线）
                    if highest_price <= 0:
                        if open_date_formatted > history_end_formatted:
                            logger.debug(
                                f"{stock_code} 开仓日线尚未完成("
                                f"open={open_date_formatted}, end={history_end_formatted})，"
                                "跳过历史最高价日线拉取"
                            )
                        else:
                            try:
                                history_data = self.data_manager.download_history_data(
                                    stock_code,
                                    period='1d',
                                    start_date=open_date_formatted.replace('-', ''),
                                    end_date=history_end_yyyymmdd
                                )
                                if history_data is not None and not history_data.empty:
                                    highest_price = history_data['high'].astype(float).max()
                                else:
                                    highest_price = 0.0
                                    logger.warning(f"未能获取 {stock_code} 从 {open_date_formatted} 到 {history_end_formatted} 的历史数据，跳过更新最高价")
                            except Exception as e:
                                logger.error(f"获取 {stock_code} 从 {open_date_formatted} 到 {history_end_formatted} 的历史数据时出错: {str(e)}")
                                highest_price = 0.0

                    # 更新历史最高价缓存（1小时刷新一次）
                    self.history_high_cache[stock_code] = {
                        'high': highest_price,
                        'open_date': open_date_formatted,
                        'ts': now_ts
                    }

                # 开盘时间，直接从行情接口获取最新tick数据（不使用缓存）
                if config.is_trade_time():
                    latest_data = self.data_manager.get_latest_data(stock_code)
                    if latest_data:
                        current_price = latest_data.get('lastPrice')
                        current_high_price = latest_data.get('high')
                        if current_high_price and current_high_price > highest_price:
                            highest_price = current_high_price
                
                # 比较与存储采用相同精度，避免行情浮点尾差反复写回相同价格。
                highest_price = round(float(highest_price), 2)
                if math.isfinite(highest_price) and highest_price > current_highest_price:
                    # 条件更新保护采集期间其他线程写入的新高，最高价只能上升。
                    with self.memory_conn_lock:
                        cursor = self.memory_conn.cursor()
                        cursor.execute("""
                            UPDATE positions
                            SET highest_price = ?, last_update = ?
                            WHERE stock_code = ? AND (highest_price IS NULL OR highest_price < ?)
                        """, (
                            highest_price,
                            datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                            stock_code,
                            highest_price
                        ))
                        self.memory_conn.commit()
                        updated = cursor.rowcount > 0
                    if updated:
                        self._increment_data_version()
                        logger.info(f"更新 {stock_code} 的最高价为 {highest_price:.2f}")
               
        except Exception as e:
            logger.error(f"更新所有持仓的最高价时出错: {str(e)}")

    def update_all_positions_price(self):
        """更新所有持仓的最新价格"""
        try:
            # 首先检查是否有持仓数据
            positions = self.get_all_positions()
            
            # 检查positions是否为None或空DataFrame
            if positions is None or positions.empty:
                logger.debug("当前没有持仓，无需更新价格")
                return
            
            # 检查positions是否含有必要的列
            required_columns = ['stock_code', 'volume', 'cost_price', 'current_price', 'highest_price']
            missing_columns = [col for col in required_columns if col not in positions.columns]
            if missing_columns:
                logger.warning(f"持仓数据缺少必要列: {missing_columns}，无法更新价格")
                return
            
            for _, position in positions.iterrows():
                try:
                    # 提取数据并安全转换
                    stock_code = position['stock_code']
                    if stock_code is None:
                        continue  # 跳过无效数据
                    
                    # 安全提取和转换所有数值
                    safe_numeric_values = {}
                    for field in ['volume', 'cost_price', 'current_price', 'highest_price', 'profit_triggered', 'available', 'market_value']:
                        if field in position:
                            value = position[field]
                            # 布尔值特殊处理
                            if field == 'profit_triggered':
                                safe_numeric_values[field] = bool(value) if value is not None else False
                            # 数值处理
                            elif field in ['volume', 'available']:
                                safe_numeric_values[field] = int(float(value)) if value is not None else 0
                            else:
                                safe_numeric_values[field] = float(value) if value is not None else 0.0
                        else:
                            # 设置默认值
                            if field == 'profit_triggered':
                                safe_numeric_values[field] = False
                            elif field in ['volume', 'available']:
                                safe_numeric_values[field] = 0
                            else:
                                safe_numeric_values[field] = 0.0
                    
                    # 安全处理open_date
                    open_date = position.get('open_date')
                    if open_date is None:
                        open_date = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                    
                    # 获取最新价格
                    try:
                        latest_quote = self.data_manager.get_latest_data(stock_code)
                        if latest_quote and isinstance(latest_quote, dict) and 'lastPrice' in latest_quote and latest_quote['lastPrice'] is not None:
                            current_price = float(latest_quote['lastPrice'])

                            # 只有价格真实变化时才更新（实盘下原 0.3% 比例阈值过高，
                            # 盘中 A 股单 tick 难以触发，导致 data_version 长时间不增、
                            # SSE 不推送 changed=true，前端持仓刷新被卡在 60 秒兜底轮询。
                            # 改为 1 分钱绝对阈值——A 股最小 tick——盘中能正常驱动版本号。）
                            old_price = safe_numeric_values['current_price']
                            if abs(current_price - old_price) >= 0.01:
                                # 使用安全转换后的值来更新
                                # 注意: 不回传 stop_loss_price。positions 取自 get_all_positions()
                                # 的 10 秒缓存,其中的止损价对应的是缓存快照时的最高价;回传后
                                # update_position 会在"最高价无变化"分支原样写回,把刚按新高点
                                # 算出的止损价覆盖成旧值(实盘曾出现 72.34 -> 72.13 回退)。
                                # 传 None 让 update_position 基于内存表的最新最高价重算。
                                self.update_position(
                                    stock_code=stock_code,
                                    volume=safe_numeric_values['volume'],
                                    cost_price=safe_numeric_values['cost_price'],
                                    available=safe_numeric_values['available'],
                                    market_value=safe_numeric_values['market_value'],
                                    current_price=current_price,  # 使用最新价格
                                    profit_triggered=safe_numeric_values['profit_triggered'],
                                    highest_price=safe_numeric_values['highest_price'],
                                    open_date=open_date
                                )
                                logger.debug(f"更新 {stock_code} 的最新价格为 {current_price:.2f}")

                    except Exception as e:
                        logger.error(f"获取 {stock_code} 最新价格时出错: {str(e)}")
                        continue  # 跳过这只股票，继续处理其他股票
                        
                except Exception as e:
                    logger.error(f"处理 {position.get('stock_code', 'unknown')} 持仓数据时出错: {str(e)}")
                    continue  # 跳过这只股票，继续处理其他股票
            
        except Exception as e:
            logger.error(f"更新所有持仓价格时出错: {str(e)}")

    def get_account_valuation(self, account_info):
        """从内存持仓与缓存行情解释资金差额，不增加柜台或行情请求。"""
        from asset_valuation import build_account_valuation
        try:
            with self.memory_conn_lock:
                records = self.memory_conn.execute(
                    "SELECT stock_code, volume FROM positions ORDER BY stock_code").fetchall()
                positions = []
                metadata = getattr(self, '_position_restrictions', {})
                for row in records:
                    code, volume = row[0], row[1]
                    proof = metadata.get(str(code)[:6], {})
                    positions.append(dict(stock_code=code, volume=volume,
                                          position_asof=proof.get('position_asof') if
                                          proof.get('quantities', (None,))[0] == volume else None))
                signature = [(row[0], row[1]) for row in records]
            quotes = self.data_manager.get_cached_quotes()
            if not isinstance(quotes, dict):
                quotes = {}
            with self.memory_conn_lock:
                current = self.memory_conn.execute(
                    "SELECT stock_code, volume FROM positions ORDER BY stock_code").fetchall()
                changed = signature != [(row[0], row[1]) for row in current]
            result = build_account_valuation(account_info, positions, quotes)
            if changed:
                result.update(status='unavailable', reason='估值期间持仓发生变化',
                              quote_market_value=None, quote_identity_diff=None)
            return result
        except Exception as exc:
            logger.debug(f"账户估值证据暂不可用: {exc}")
            return dict(status='unavailable', reason='账户估值证据暂不可用',
                        quote_market_value=None)

    def _monitor_total_asset_consistency(self):
        """核对可用现金、冻结资金及行情持仓市值，仅告警，不改变连接状态。"""
        if (config.ENABLE_SIMULATION_MODE or config.ENABLE_XTQUANT_MANAGER
                or config.ENABLE_QMT_RPC_FALLBACK
                or not config.is_continuous_trade_time()):
            return

        with self._reconnect_lock:
            now = time.monotonic()
            last_check = getattr(self, '_asset_monitor_last_check', None)
            if (self._reconnect_in_progress or
                    (last_check is not None and now - last_check <
                     config.ASSET_CONSISTENCY_CHECK_INTERVAL_SECONDS)):
                return
            self._asset_monitor_last_check = now

        try:
            account = self.get_account_info() or {}
            valuation = account.get('valuation') or {}
            if valuation.get('status') in ('unavailable', 'static'):
                raise ValueError(valuation.get('reason', '估值证据不可用'))
            total = float(account['total_asset'])
            cash = float(account['available'])
            frozen = float(account['frozen_cash'])
            market_value = float(valuation['quote_market_value'])
            if (not all(math.isfinite(value) for value in (total, cash, frozen, market_value))
                    or total <= 0 or cash < 0 or frozen < 0 or market_value < 0):
                raise ValueError('资产金额无效')
        except (KeyError, TypeError, ValueError) as exc:
            in_grace = (
                getattr(config, 'ENABLE_QMT_IPC_FALLBACK', False)
                and getattr(config, 'is_session_transition_grace_period', lambda: False)()
            )
            log_throttled(
                logger,
                logging.DEBUG if in_grace else logging.WARNING,
                'asset_consistency_unavailable_grace' if in_grace else 'asset_consistency_unavailable',
                f'[ASSET_CONSISTENCY] 暂无法核对总资产: {exc}'
            )
            return

        estimated = cash + frozen + market_value
        deviation = abs(total - estimated) / total
        threshold = config.ASSET_CONSISTENCY_MAX_DEVIATION_RATIO
        abnormal = deviation > threshold
        with self._reconnect_lock:
            was_abnormal = getattr(self, '_asset_monitor_abnormal', False)
            self._asset_monitor_abnormal = abnormal
        reset_log_throttle('asset_consistency_unavailable')
        if abnormal:
            log_throttled(
                logger, logging.WARNING, 'asset_consistency_mismatch',
                f'[ASSET_CONSISTENCY] 总资产核对偏差超限: 柜台总资产={total:.2f}, '
                f'可用金额={cash:.2f}, 冻结金额={frozen:.2f}, 行情持仓市值={market_value:.2f}, '
                f'重算总资产={estimated:.2f}, 差额={total - estimated:.2f}, '
                f'偏差={deviation:.2%}, 阈值={threshold:.2%}, '
                f'行情时间={valuation.get("quote_asof")}, 仅告警')
        else:
            reset_log_throttle('asset_consistency_mismatch')
            if was_abnormal:
                logger.info(f'[ASSET_CONSISTENCY] 总资产核对恢复: 偏差={deviation:.2%}')

    def get_account_info(self):
        """获取账户信息"""
        try:

            # 如果是模拟交易模式，直接返回模拟账户信息（由trading_executor模块管理）
            if hasattr(config, 'ENABLE_SIMULATION_MODE') and config.ENABLE_SIMULATION_MODE:
                logger.debug(f"返回模拟账户信息，余额: {config.SIMULATION_BALANCE:.2f}")
                # 计算持仓市值
                positions = self.get_all_positions()
                market_value = 0
                if not positions.empty:
                    for _, pos in positions.iterrows():
                        pos_market_value = pos.get('market_value')
                        if pos_market_value is not None:
                            try:
                                market_value += float(pos_market_value)
                            except (ValueError, TypeError):
                                # 忽略无效值
                                pass

                # 计算总资产
                available = float(config.SIMULATION_BALANCE)
                total_asset = available + market_value  # 可用资金 + 持仓市值

                # 多账号场景下需要返回真实的 account_id 才能在 Web UI 上区分不同窗口；
                # 模拟身份由 /api/status 的 settings.simulationMode 字段独立表达。
                real_account_id   = config.ACCOUNT_CONFIG.get('account_id') or 'SIMULATION'
                real_account_type = config.ACCOUNT_CONFIG.get('account_type') or 'SIMULATION'

                return {
                    'account_id': real_account_id,
                    'account_type': real_account_type,
                    'available': available,
                    'market_value': float(market_value),
                    'total_asset': total_asset,  # 添加总资产字段
                    'profit_loss': 0.0,
                    'timestamp': datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                }

            # 使用qmt_trader获取账户信息
            if self.qmt_trader is None:
                logger.warning("qmt_trader未初始化，返回None")
                return None
            account_df = self.qmt_trader.balance()

            # ===== 新增：None检查和类型检查 =====
            if account_df is None or not isinstance(account_df, pd.DataFrame) or account_df.empty:
                return None
            
            # 保留 IPC 的源时间，不能用本次读取时刻冒充快照时间。
            account_asof = (str(account_df['快照时间'].iloc[0])
                            if config.ENABLE_QMT_IPC_FALLBACK and '快照时间' in account_df.columns
                            else datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
            # 转换为字典格式
            account_info = {
                'account_id': account_df['资金账户'].iloc[0] if '资金账户' in account_df.columns and not account_df['资金账户'].empty else '--',
                'account_type': account_df['账号类型'].iloc[0] if '账号类型' in account_df.columns and not account_df['账号类型'].empty else '--',
                'available': float(account_df['可用金额'].iloc[0]) if '可用金额' in account_df.columns and not account_df['可用金额'].empty else 0.0,
                'frozen_cash': float(account_df['冻结金额'].iloc[0]) if '冻结金额' in account_df.columns and not account_df['冻结金额'].empty else 0.0,
                'market_value': float(account_df['持仓市值'].iloc[0]) if '持仓市值' in account_df.columns and not account_df['持仓市值'].empty else 0.0,
                'total_asset': float(account_df['总资产'].iloc[0]) if '总资产' in account_df.columns and not account_df['总资产'].empty else 0.0,
                'timestamp': account_asof
            }
            account_info['valuation'] = self.get_account_valuation(account_info)
            if config.ENABLE_QMT_IPC_FALLBACK:
                reset_log_throttle('ipc_account_unavailable')
            return account_info
        except Exception as e:
            if config.ENABLE_QMT_IPC_FALLBACK:
                log_throttled(logger, logging.WARNING, 'ipc_account_unavailable',
                              f"获取账户信息时出错: {e}")
            else:
                logger.error(f"获取账户信息时出错: {str(e)}")
            return None
    
    # ===== 旧的网格交易方法已废弃，请使用GridTradingManager =====
    # get_grid_trades(), add_grid_trade(), update_grid_trade_status(), check_grid_trade_signals()
    # 已被grid_trading_manager.py中的GridTradingManager替代


    def calculate_stop_loss_price(self, cost_price, highest_price, profit_triggered):
        """
        计算止损价格 - 统一的止损价格计算逻辑
        
        注意：当profit_triggered=True时，实际计算的是动态止盈价格，
        这个价格在首次止盈后作为新的"止损位"来保护已获得的收益
        
        参数:
        cost_price (float): 成本价
        highest_price (float): 历史最高价
        profit_triggered (bool): 是否已经触发首次止盈
        
        返回:
        float: 止损价格
        """
        try:
            # 确保输入都是有效的数值
            if cost_price is None or cost_price <= 0:
                logger.warning(f"成本价无效: {cost_price:.2f}, 使用最小止损价")
                return 0.0  # 如果成本价无效，返回0作为止损价
                
            if highest_price is None or highest_price <= 0:
                highest_price = cost_price  # 如果最高价无效，使用成本价
            
            # 确保profit_triggered是布尔值
            if isinstance(profit_triggered, str):
                profit_triggered = profit_triggered.lower() in ['true', '1', 't', 'y', 'yes']
            else:
                profit_triggered = bool(profit_triggered)
            
            if profit_triggered:
                # 检查配置有效性
                if not config.DYNAMIC_TAKE_PROFIT:
                    logger.warning("动态止盈配置为空，使用保守止盈位")
                    return highest_price * 0.95  # 保守的5%回撤止盈

                # 动态止损：基于最高价和分级止损
                if cost_price > 0:  # 防止除零
                    highest_profit_ratio = (highest_price - cost_price) / cost_price
                else:
                    highest_profit_ratio = 0.0
                    
                # 从高到低遍历，找到最高匹配区间
                take_profit_coefficient = None  # None 表示未匹配任何动态档位
                matched_level = None

                for profit_level, coefficient in sorted(config.DYNAMIC_TAKE_PROFIT, reverse=True):
                    if highest_profit_ratio >= profit_level:
                        take_profit_coefficient = coefficient
                        matched_level = profit_level
                        break  # 找到最高匹配级别后停止

                if matched_level is None:
                    # 未达到任何动态止盈档位（首次止盈触发但价格尚未拉开足够距离）
                    # 回退到固定止损，避免将 stop_loss_price 误设为 highest_price
                    stop_loss_ratio = getattr(config, 'STOP_LOSS_RATIO', -0.07)
                    fallback_price = cost_price * (1 + stop_loss_ratio)
                    logger.debug(f"动态止损计算：成本价={cost_price:.2f}, 最高价={highest_price:.2f}, "
                                 f"最高盈利={highest_profit_ratio:.1%}, 未达任何动态档位，"
                                 f"回退固定止损={fallback_price:.2f}")
                    return fallback_price

                # 计算动态止损价
                dynamic_stop_loss_price = highest_price * take_profit_coefficient

                logger.debug(f"动态止损计算：成本价={cost_price:.2f}, 最高价={highest_price:.2f}, "
                             f"最高盈利={highest_profit_ratio:.1%}, 匹配区间={matched_level:.1%}, "
                             f"系数={take_profit_coefficient}, 止损价={dynamic_stop_loss_price:.2f}")

                return dynamic_stop_loss_price
            else:
                # 固定止损：基于成本价
                stop_loss_ratio = getattr(config, 'STOP_LOSS_RATIO', -0.07)  # 默认-7%
                return cost_price * (1 + stop_loss_ratio)
        except Exception as e:
            logger.error(f"计算止损价格时出错: {str(e)}")
            return 0.0  # 出错时返回0作为止损价


    def check_add_position_signal(self, stock_code):
        """
        检查补仓信号 - 使用web页面现有参数
        启用开关：stopLossBuyEnabled
        补仓阈值：stopLossBuy（通过BUY_GRID_LEVELS[1]获取）

        修复说明:
        - 增加止损排除逻辑: 如果亏损达到止损阈值,不执行补仓
        - 确保补仓阈值小于止损阈值,避免冲突

        参数:
        stock_code (str): 股票代码

        返回:
        tuple: (信号类型, 详细信息) - ('add_position', {...}) 或 (None, None)
        """
        try:
            # 检查补仓功能是否启用（使用web页面的stopLossBuyEnabled）
            stop_loss_buy_enabled = getattr(config, 'ENABLE_STOP_LOSS_BUY', True)
            if not stop_loss_buy_enabled:
                logger.debug(f"{stock_code} 补仓功能已关闭")
                return None, None

            # 获取持仓数据
            position = self.get_position(stock_code)
            if not position:
                logger.debug(f"未持有 {stock_code}，无需检查补仓信号")
                return None, None

            # 获取最新行情数据
            latest_quote = self.data_manager.get_latest_data(stock_code)
            if not latest_quote:
                latest_quote = {'lastPrice': position.get('current_price', 0)}

            # 数据验证和转换
            try:
                current_price = float(latest_quote.get('lastPrice', 0)) if latest_quote else 0
                if current_price <= 0:
                    current_price = float(position.get('current_price', 0))

                cost_price = float(position.get('cost_price', 0))
                current_value = float(position.get('market_value', 0))
                profit_triggered = bool(position.get('profit_triggered', False))

                if cost_price <= 0 or current_price <= 0:
                    logger.debug(f"{stock_code} 价格数据无效")
                    return None, None

            except (TypeError, ValueError) as e:
                logger.error(f"补仓信号检查 - 价格数据转换错误 {stock_code}: {e}")
                return None, None

            # 如果已触发过首次止盈，不再补仓（保护已获得的收益）
            if profit_triggered:
                logger.debug(f"{stock_code} 已触发首次止盈，不再执行补仓策略")
                return None, None

            # 计算价格下跌比例
            price_drop_ratio = (cost_price - current_price) / cost_price

            # ========== 🔑 动态优先级判断 - 根据配置参数自动调整执行顺序 ==========
            # 获取动态优先级信息
            priority_info = config.determine_stop_loss_add_position_priority()
            add_position_threshold = priority_info['add_position_threshold']
            stop_loss_threshold = priority_info['stop_loss_threshold']
            priority_mode = priority_info['priority']
            scenario = priority_info['scenario']

            # 场景A: 补仓阈值 < 止损阈值 (例如补仓5% < 止损7%)
            # 执行逻辑: 先补仓,达到仓位上限后再止损
            if priority_mode == 'add_position_first':
                # 补仓条件: 补仓阈值 <= 下跌幅度 < 止损阈值
                if price_drop_ratio >= add_position_threshold and price_drop_ratio < stop_loss_threshold:
                    # 检查是否还有补仓空间
                    remaining_space = config.MAX_POSITION_VALUE - current_value
                    min_add_amount = 1000  # 最小补仓金额

                    if remaining_space >= min_add_amount:
                        # 还有补仓空间，执行补仓
                        # 补仓金额固定使用POSITION_UNIT，不使用BUY_AMOUNT_RATIO比例
                        # 这是补仓策略(止盈止损策略)与网格交易策略的核心区别
                        add_amount = min(config.POSITION_UNIT, remaining_space)

                        logger.info(f"✅ 【场景{scenario}】{stock_code} 触发补仓条件：成本价={cost_price:.2f}, 当前价={current_price:.2f}, "
                                f"下跌={price_drop_ratio:.2%}, 补仓阈值={add_position_threshold:.2%}, "
                                f"止损阈值={stop_loss_threshold:.2%}, 补仓金额={add_amount:.0f}")

                        return 'add_position', {
                            'stock_code': stock_code,
                            'current_price': current_price,
                            'cost_price': cost_price,
                            'add_amount': add_amount,
                            'price_drop_ratio': price_drop_ratio,
                            'threshold': add_position_threshold,
                            'current_value': current_value,
                            'remaining_space': remaining_space,
                            'reason': 'price_drop_add_position',
                            'scenario': scenario
                        }
                    else:
                        # 无补仓空间且已达到补仓条件，让止损逻辑处理
                        logger.warning(f"⚠️  【场景{scenario}】{stock_code} 达到补仓条件但已达仓位上限：下跌={price_drop_ratio:.2%}, "
                                    f"剩余空间={remaining_space:.0f}, 将由止损逻辑处理")

            # 场景B: 止损阈值 <= 补仓阈值 (例如止损5% <= 补仓7%)
            # 执行逻辑: 止损优先,永不补仓
            elif priority_mode == 'stop_loss_first':
                # 任何下跌幅度只要达到止损阈值,立即拒绝补仓
                if price_drop_ratio >= stop_loss_threshold:
                    logger.warning(f"⚠️  【场景{scenario}】{stock_code} 亏损已达止损线: 下跌{price_drop_ratio:.2%} >= 止损阈值{stop_loss_threshold:.2%}, "
                                 f"拒绝补仓，由止损逻辑处理")
                    return None, None

                # 即使下跌未达止损阈值,也要检查是否达到补仓阈值
                # 但由于补仓阈值 >= 止损阈值,一旦达到补仓条件就意味着已达止损条件
                # 因此这个分支永远不会触发补仓
                if price_drop_ratio >= add_position_threshold:
                    logger.warning(f"⚠️  【场景{scenario}】{stock_code} 下跌{price_drop_ratio:.2%}达到补仓阈值{add_position_threshold:.2%}, "
                                 f"但止损优先策略拒绝补仓")
                    return None, None

            # 兜底: 未达到任何条件
            return None, None

        except Exception as e:
            logger.error(f"检查 {stock_code} 补仓信号时出错: {str(e)}")
            return None, None

    # ========== 行情异常兜底（风险保护） ==========
    def _record_market_data_failure(self, stock_code, reason=""):
        """记录行情失败并触发熔断"""
        if not getattr(config, 'ENABLE_MARKET_DATA_CIRCUIT_BREAKER', False):
            return

        now = time.time()
        last_ts = self.market_data_failure_ts.get(stock_code, 0)
        if now - last_ts > config.MARKET_DATA_FAILURE_WINDOW_SECONDS:
            count = 1
        else:
            count = self.market_data_failures.get(stock_code, 0) + 1

        self.market_data_failures[stock_code] = count
        self.market_data_failure_ts[stock_code] = now

        if count >= config.MARKET_DATA_FAILURE_THRESHOLD:
            # 触发熔断
            self.market_data_circuit_until = max(
                self.market_data_circuit_until,
                now + config.MARKET_DATA_CIRCUIT_BREAK_SECONDS
            )
            logger.error(
                f"[RISK] 行情异常触发熔断: {stock_code} 连续失败{count}次，"
                f"熔断{config.MARKET_DATA_CIRCUIT_BREAK_SECONDS}s，原因: {reason}"
            )

    def _record_market_data_success(self, stock_code):
        """记录行情成功，清零失败计数"""
        self.market_data_failures[stock_code] = 0
        self.market_data_failure_ts[stock_code] = 0

    def _is_market_data_circuit_open(self):
        if not getattr(config, 'ENABLE_MARKET_DATA_CIRCUIT_BREAKER', False):
            return False
        return time.time() < self.market_data_circuit_until

    def _log_market_data_circuit(self):
        now = time.time()
        if now - self.market_data_circuit_log_ts >= 30:
            remaining = int(self.market_data_circuit_until - now)
            if remaining > 0:
                logger.warning(f"[RISK] 行情熔断中，剩余 {remaining}s，暂停信号生成")
                self.market_data_circuit_log_ts = now

    # ========== 新增：统一的止盈止损检查逻辑 ==========
    
    def check_trading_signals(self, stock_code, current_price=None):
        """
        检查交易信号 - 修复字段映射错乱版本

        参数:
        stock_code (str): 股票代码
        current_price (float, optional): 当前价格,如果提供则跳过行情查询以避免重复调用

        返回:
        tuple: (信号类型, 详细信息) - ('stop_loss'/'take_profit_half'/'take_profit_full', {...}) 或 (None, None)
        """
        try:
            # 1. 获取持仓数据
            position = self.get_position(stock_code)
            if not position:
                logger.debug(f"未持有 {stock_code}，无需检查信号")
                return None, None

            # ⭐ 优化: 持仓已清空，跳过信号检测
            volume = int(position.get('volume', 0))
            available = int(position.get('available', 0))
            if volume == 0 and available == 0:
                logger.debug(f"{stock_code} 持仓已清空(volume=0, available=0)，跳过信号检测")
                return None, None

            # 2. 行情熔断检查：熔断中直接跳过信号生成
            if self._is_market_data_circuit_open():
                self._log_market_data_circuit()
                return None, None

            # 3. 获取最新行情数据 (优化: 如果已提供current_price则跳过API调用)
            if current_price is None:
                latest_quote = self.data_manager.get_latest_data(stock_code)
                if not latest_quote or latest_quote.get('lastPrice') is None:
                    self._record_market_data_failure(stock_code, "latest_quote_empty")
                    if self._is_market_data_circuit_open():
                        self._log_market_data_circuit()
                    return None, None
            else:
                latest_quote = {'lastPrice': current_price}

            # 4. 🔑 安全的数据类型转换和验证
            try:
                current_price = float(latest_quote.get('lastPrice', 0)) if latest_quote else 0
                if current_price <= 0:
                    self._record_market_data_failure(stock_code, f"invalid_price={current_price}")
                    if self._is_market_data_circuit_open():
                        self._log_market_data_circuit()
                    return None, None

                self._record_market_data_success(stock_code)

                cost_price = float(position.get('cost_price', 0))
                profit_triggered = bool(position.get('profit_triggered', False))
                highest_price = float(position.get('highest_price', 0))
                stop_loss_price = float(position.get('stop_loss_price', 0))

                # 🔑 基础数据验证
                if cost_price <= 0:
                    logger.error(f"{stock_code} 成本价无效: {cost_price:.2f}")
                    return None, None

                if current_price <= 0:
                    logger.warning(f"{stock_code} 当前价格无效: {current_price:.2f}，使用成本价")
                    current_price = cost_price
                    
                # 🔑 关键验证：检查数据是否存在字段错乱
                if highest_price <= 0:
                    logger.warning(f"{stock_code} 最高价无效: {highest_price:.2f}，使用当前价格")
                    highest_price = max(cost_price, current_price)
                elif highest_price > cost_price * 20:  # 最高价超过成本价20倍，明显异常
                    logger.error(f"{stock_code} 最高价数据异常: {highest_price:.2f} > {cost_price:.2f} * 20，可能存在字段错乱")
                    highest_price = max(cost_price, current_price)
                elif highest_price < cost_price * 0.1:  # 最高价低于成本价10%，明显异常
                    logger.error(f"{stock_code} 最高价数据异常: {highest_price:.2f} < {cost_price:.2f} * 0.1，可能存在字段错乱")
                    highest_price = max(cost_price, current_price)
                    
            except (TypeError, ValueError) as e:
                logger.error(f"{stock_code} 价格数据类型转换错误: {e}")
                return None, None

            # 4. 优先检查止损条件（最高优先级）
            # 🔑 无论是否触发过首次止盈，都必须执行止损保护
            try:
                stop_loss_ratio = getattr(config, 'STOP_LOSS_RATIO', -0.07)
                safe_stop_loss_price = cost_price * (1 + stop_loss_ratio)

                # 始终使用实时计算值，忽略DB存储的历史止损价
                # （DB值可能是用旧参数算出的，参数修改后必须用新值）
                if stop_loss_price != safe_stop_loss_price:
                    logger.debug(f"{stock_code} 止损价以最新参数重算: DB={stop_loss_price:.2f} -> 实时={safe_stop_loss_price:.2f}")
                stop_loss_price = safe_stop_loss_price

                if current_price > stop_loss_price:
                    # 价格回到止损位上方：清除节流记录，使再次跌破时立即告警而非被窗口吞掉
                    reset_log_throttle(f"stop_loss_detect:{stock_code}")

                if current_price <= stop_loss_price:
                    # 🔑 最后验证：确保这是合理的止损
                    loss_ratio = (cost_price - current_price) / cost_price
                    expected_loss_ratio = abs(stop_loss_ratio)

                    # 允许一定的误差范围
                    if loss_ratio >= expected_loss_ratio * 0.5:  # 至少达到预期止损的50%
                        # 监控线程每 MONITOR_LOOP_INTERVAL 秒重新检测一次，只要价格仍在
                        # 止损位下方就会反复命中；信号能否执行由策略线程决定，此处只是检测。
                        # 因此按股票节流，避免持仓被冻结时刷屏（2026-09-09 曾刷出 1513 行）。
                        if profit_triggered:
                            log_throttled(
                                logger, logging.WARNING if available > 0 else logging.DEBUG,
                                f"stop_loss_detect:{stock_code}",
                                f"⚠️ {stock_code} 首次止盈后回落触发止损保护，当前价格: {current_price:.2f}, "
                                f"止损价格: {stop_loss_price:.2f}"
                            )
                            reason = 'stop_loss_1'
                        else:
                            log_throttled(
                                logger, logging.WARNING if available > 0 else logging.DEBUG,
                                f"stop_loss_detect:{stock_code}",
                                f"{stock_code} 触发固定止损，当前价格: {current_price:.2f}, "
                                f"止损价格: {stop_loss_price:.2f}"
                            )
                            reason = 'stop_loss_0'

                        return 'stop_loss', {
                            'stock_code': stock_code,
                            'current_price': current_price,
                            'stop_loss_price': stop_loss_price,
                            'cost_price': cost_price,
                            'volume': position['available'],
                            'reason': reason,
                            'profit_triggered': profit_triggered
                        }
                    else:
                        logger.warning(
                            f"🚨 {stock_code} 止损信号异常，亏损比例不符合预期: 实际{loss_ratio:.2%} vs 预期{expected_loss_ratio:.2%}"
                        )
                        return None, None

            except Exception as stop_calc_error:
                logger.error(f"{stock_code} 止损计算出错: {stop_calc_error}")
                return None, None
            
            # 5. 检查止盈逻辑（如果启用动态止盈功能）
            if not config.ENABLE_DYNAMIC_STOP_PROFIT:
                return None, None
            
            # 计算利润率
            profit_ratio = (current_price - cost_price) / cost_price
            
            # 6. 首次止盈检查（增加回撤条件）
            if not profit_triggered:
                # 检查是否已突破初始止盈阈值
                profit_breakout_triggered_raw = position.get('profit_breakout_triggered', False)
                profit_breakout_triggered = bool(profit_breakout_triggered_raw) if profit_breakout_triggered_raw not in [None, '', 'False', '0', 0] else False
                breakout_highest_price = float(position.get('breakout_highest_price', 0) or 0)
                
                if not profit_breakout_triggered:
                    # 首次突破5%盈利阈值
                    if profit_ratio >= config.INITIAL_TAKE_PROFIT_RATIO:
                        logger.info(f"{stock_code} 首次突破止盈阈值 {config.INITIAL_TAKE_PROFIT_RATIO:.2%}，"
                                f"当前盈利: {profit_ratio:.2%}，开始监控回撤")
                        
                        # 标记突破状态并记录当前价格作为突破后最高价
                        self._mark_profit_breakout(stock_code, current_price)
                        return None, None  # 不立即执行交易，继续监控
                else:
                    # 已突破阈值，监控回撤条件
                    # 更新突破后最高价
                    if current_price > breakout_highest_price:
                        breakout_highest_price = current_price
                        self._update_breakout_highest_price(stock_code, current_price)
                        logger.debug(f"{stock_code} 更新突破后最高价: {current_price:.2f}")
                    
                    # 检查回撤条件
                    if breakout_highest_price > 0:
                        pullback_ratio = (breakout_highest_price - current_price) / breakout_highest_price
                        
                        if pullback_ratio >= config.INITIAL_TAKE_PROFIT_PULLBACK_RATIO:
                            min_take_profit_price = self._get_initial_take_profit_min_valid_price(cost_price)
                            if min_take_profit_price > 0 and current_price < min_take_profit_price:
                                logger.warning(
                                    f"{stock_code} 回撤止盈信号已失效: 当前价格 {current_price:.2f} "
                                    f"< 最低有效止盈价 {min_take_profit_price:.2f}，清除突破状态，等待重新突破"
                                )
                                self._reset_profit_breakout(stock_code, "below_initial_take_profit_floor")
                                return None, None

                            if available <= 0:
                                logger.debug(
                                    f"{stock_code} 已满足回撤止盈但当前可卖数量为0，暂不生成半仓止盈信号 "
                                    f"(volume={volume}, available={available})"
                                )
                                return None, None

                            logger.info(f"{stock_code} 触发回撤止盈，突破后最高价: {breakout_highest_price:.2f}, "
                                    f"当前价格: {current_price:.2f}, 回撤: {pullback_ratio:.2%}")

                            signal_info = {
                                'current_price': current_price,
                                'cost_price': cost_price,
                                'profit_ratio': profit_ratio,
                                'volume': position['available'],
                                'sell_ratio': config.INITIAL_TAKE_PROFIT_RATIO_PERCENTAGE,
                                'breakout_highest_price': breakout_highest_price,
                                'pullback_ratio': pullback_ratio
                            }
                            # 🔍 调试日志：确认返回信号
                            logger.info(f"[SIGNAL_RETURN] {stock_code} 准备返回take_profit_half信号, "
                                       f"available={position['available']}, volume={position.get('volume', 0)}")
                            return 'take_profit_half', signal_info
            
            # 7. 动态止盈检查（已触发首次止盈后）
            if profit_triggered and highest_price > 0:
                # 无可卖股份时跳过执行信号，受限原因由统一状态通知说明。
                if available <= 0:
                    logger.debug(f"{stock_code} take_profit_full: available={available}，暂不可卖，继续监控")
                    return None, None

                # 🔑 使用安全计算的动态止盈价格
                try:
                    dynamic_take_profit_price = self.calculate_stop_loss_price(
                        cost_price, highest_price, profit_triggered
                    )

                    # 验证动态止盈价格的合理性
                    if dynamic_take_profit_price <= 0 or dynamic_take_profit_price > highest_price * 1.1:
                        logger.error(f"{stock_code} 动态止盈价格异常: {dynamic_take_profit_price:.2f}，跳过检查")
                        return None, None

                    # 如果当前价格跌破动态止盈位，触发止盈
                    if current_price <= dynamic_take_profit_price:
                        # P0修复: 再次确认available>0，防止并发场景下volume已被消耗
                        if available <= 0:
                            logger.debug(f"{stock_code} take_profit_full: 触发时available={available}，跳过")
                            return None, None

                        # 获取匹配的级别信息（用于日志）
                        matched_level, take_profit_coefficient = self._get_profit_level_info(
                            cost_price, highest_price
                        )

                        logger.info(f"{stock_code} 触发动态全仓止盈，当前价格: {current_price:.2f}, "
                                f"止盈位: {dynamic_take_profit_price:.2f}, 最高价: {highest_price:.2f}, "
                                f"最高达到区间: {matched_level:.1%}（系数{take_profit_coefficient})")

                        return 'take_profit_full', {
                            'current_price': current_price,
                            'dynamic_take_profit_price': dynamic_take_profit_price,
                            'highest_price': highest_price,
                            'matched_level': matched_level,
                            'volume': available,
                            'cost_price': cost_price
                        }
                        
                except Exception as dynamic_calc_error:
                    logger.error(f"{stock_code} 动态止盈计算出错: {dynamic_calc_error}")
                    return None, None
            
            return None, None
            
        except Exception as e:
            logger.error(f"检查 {stock_code} 的交易信号时出错: {str(e)}")
            return None, None


    def validate_trading_signal(self, stock_code, signal_type, signal_info, return_reason=False):
        """
        交易信号最后验证 - 防止异常信号执行

        参数:
        stock_code (str): 股票代码
        signal_type (str): 信号类型
        signal_info (dict): 信号详细信息

        返回:
        bool: 是否通过验证
        return_reason=True 时返回 (是否通过, 状态, 原因)，状态为 passed/blocked/failed
        """
        def _result(ok, status="passed", reason=""):
            if return_reason:
                return ok, status, reason
            return ok

        try:
            # 信号时效兜底：执行时使用的是信号生成时的 current_price 快照，
            # 信号保活（ENABLE_DYNAMIC_SIGNAL_KEEPALIVE）会让瞬时信号多存活一段时间，
            # 若不加年龄上限，过旧的信号可能以明显偏离现价的价格下单。
            # 网格信号有自己的复核（_validate_grid_signal_before_execute），此处只管动态信号。
            if not str(signal_type or '').startswith('grid_'):
                max_age = getattr(config, 'DYNAMIC_SIGNAL_MAX_AGE_SECONDS', 120)
                if max_age and max_age > 0:
                    with self.signal_lock:
                        queued = self.latest_signals.get(stock_code)
                        queued_ts = queued.get('timestamp') if queued else None
                    if isinstance(queued_ts, datetime):
                        age = (datetime.now() - queued_ts).total_seconds()
                        if age > max_age:
                            logger.warning(
                                f"[信号过期] {stock_code} {signal_type} 已入队 {age:.1f}s "
                                f"> {max_age}s，价格快照过旧，拒绝执行"
                            )
                            return _result(False, "failed", "signal_expired")

            # 全仓止盈信号是否允许跳过活跃委托单检查（默认不允许）
            allow_skip_pending_check = (
                signal_type == 'take_profit_full'
                and getattr(config, 'ALLOW_TAKE_PROFIT_FULL_WITH_PENDING', False)
            )

            if not allow_skip_pending_check:
                if self._has_tracked_pending_order(stock_code):
                    log_throttled(
                        logger, logging.WARNING,
                        f"pending_order_block:{stock_code}",
                        f"[待委托拦截] {stock_code} 本地存在跟踪中的委托单，跳过本次信号执行"
                    )
                    return _result(False, "blocked", "pending_order")

                if self._has_pending_orders(stock_code):
                    log_throttled(
                        logger, logging.WARNING,
                        f"pending_order_block:{stock_code}",
                        f"[待委托拦截] {stock_code} QMT存在活跃委托单，跳过本次信号执行"
                    )
                    return _result(False, "blocked", "pending_order")

            else:
                # 全仓止盈信号: 允许跳过活跃委托单检查（受配置控制）
                logger.warning(
                    f"全仓止盈信号 {stock_code}: 允许跳过活跃委托单检查 "
                    f"(ALLOW_TAKE_PROFIT_FULL_WITH_PENDING=True)"
                )

            # 跳过委托检查的配置不能跳过可卖数量上限。
            position = self.get_position(stock_code)
            if position:
                quantities = position_quantities(position)
                if quantities is None:
                    return _result(False, 'blocked', 'position_quantity_unknown')
                if quantities[0] > 0 and quantities[1] == 0:
                    restriction = self.get_position_restriction(stock_code, position)
                    if restriction['restriction_reason'] == 't1':
                        return _result(False, 'blocked', 't1_locked')
                    log_throttled(logger, logging.WARNING, f"available_zero_block:{stock_code}",
                                  f"[信号阻断] {stock_code} 当前无可卖股份，原因={restriction['restriction_detail']}")
                    return _result(False, 'blocked', 'available_zero_sync_delay')

            if signal_type == 'stop_loss':
                current_price = signal_info.get('current_price', 0)
                stop_loss_price = signal_info.get('stop_loss_price', 0)
                cost_price = signal_info.get('cost_price', 0)

                # 🔑 基础数据验证
                if current_price <= 0 or cost_price <= 0 or stop_loss_price <= 0:
                    logger.error(f"🚨 {stock_code} 止损信号数据包含无效值，拒绝执行")
                    logger.error(f"   current_price={current_price:.2f}, cost_price={cost_price:.2f}, stop_loss_price={stop_loss_price:.2f}")
                    return _result(False, "failed", "invalid_stop_loss_data")

                # 🔑 价格比例检查 - 防止字段错乱导致的异常
                stop_ratio = stop_loss_price / cost_price
                if stop_ratio > 1.5 or stop_ratio < 0.5:
                    logger.error(f"🚨 {stock_code} 止损价比例异常 {stop_ratio:.3f}，疑似字段错乱，拒绝执行")
                    return _result(False, "failed", "invalid_stop_loss_ratio")

                # 🔑 亏损比例检查
                loss_ratio = (cost_price - current_price) / cost_price
                if loss_ratio < 0.02:  # 亏损小于2%
                    logger.error(f"🚨 {stock_code} 亏损比例过小 {loss_ratio:.2%}，可能是误触发，拒绝执行")
                    return _result(False, "failed", "loss_ratio_too_small")

                # 🔑 异常值检查
                if current_price > cost_price * 10 or stop_loss_price > cost_price * 10:
                    logger.error(f"🚨 {stock_code} 价格数据异常，疑似单位错误，拒绝执行")
                    logger.error(f"   current_price={current_price:.2f}, stop_loss_price={stop_loss_price:.2f}, cost_price={cost_price:.2f}")
                    return _result(False, "failed", "abnormal_price_data")

                logger.info(f"✅ {stock_code} 止损信号验证通过: 亏损{loss_ratio:.2%}, 止损比例{stop_ratio:.3f}")

            elif signal_type in ['take_profit_half', 'take_profit_full']:
                current_price = signal_info.get('current_price', 0)
                signal_cost_price = signal_info.get('cost_price', 0)

                if current_price <= 0 or signal_cost_price <= 0:
                    logger.error(f"🚨 {stock_code} 止盈信号数据无效，拒绝执行")
                    return _result(False, "failed", "invalid_take_profit_data")

                # ⭐ 修复: 验证时重新获取实时成本价,避免使用历史base_cost
                position = self.get_position(stock_code)
                if position:
                    real_time_cost_price = float(position.get('cost_price', 0))
                    if real_time_cost_price > 0:
                        # 使用实时成本价进行验证
                        cost_price = real_time_cost_price
                        logger.debug(f"{stock_code} 使用实时成本价验证: {cost_price:.2f} (信号中成本价: {signal_cost_price:.2f})")
                    else:
                        # 如果实时成本价无效,使用信号中的成本价
                        cost_price = signal_cost_price
                        logger.warning(f"{stock_code} 实时成本价无效,使用信号成本价: {cost_price:.2f}")
                else:
                    cost_price = signal_cost_price
                    logger.warning(f"{stock_code} 未找到持仓,使用信号成本价: {cost_price:.2f}")

                # 确保是盈利状态
                profit_ratio = (current_price - cost_price) / cost_price if cost_price > 0 else 0
                if current_price <= cost_price:
                    logger.error(f"🚨 {stock_code} 止盈信号但当前亏损 {profit_ratio:.2%}，拒绝执行")
                    logger.error(f"   成本价: {cost_price:.2f}, 当前价: {current_price:.2f}")
                    return _result(False, "failed", "take_profit_not_profitable")

                if signal_type == 'take_profit_half':
                    min_take_profit_price = self._get_initial_take_profit_min_valid_price(cost_price)
                    if min_take_profit_price > 0 and current_price < min_take_profit_price:
                        logger.error(
                            f"🚨 {stock_code} 半仓止盈信号已失效，当前价 {current_price:.2f} "
                            f"< 最低有效止盈价 {min_take_profit_price:.2f}，拒绝执行"
                        )
                        self._reset_profit_breakout(stock_code, "validate_below_initial_take_profit_floor")
                        return _result(False, "failed", "take_profit_signal_expired")

                logger.info(f"✅ {stock_code} 止盈信号验证通过，盈利 {profit_ratio:.2%}")

            # 验证通过说明委托/持仓状态已恢复：清除阻断类节流记录，
            # 使下一次真正的阻断能立即输出，而不是落进上一轮的抑制窗口
            reset_log_throttle(f"pending_order_block:{stock_code}")
            reset_log_throttle(f"available_zero_block:{stock_code}")
            return _result(True)

        except Exception as e:
            logger.error(f"🚨 {stock_code} 信号验证失败: {e}")
            return _result(False, "failed", "validation_exception")

    def _order_field_any(self, order, field_names, default=None):
        """兼容 QMT 原始对象、字典和 DataFrame 行，读取委托字段。"""
        if order is None:
            return default
        if isinstance(order, dict):
            for name in field_names:
                if name in order:
                    return order.get(name)
            return default
        if isinstance(order, pd.Series):
            for name in field_names:
                if name in order.index:
                    return order[name]
            return default
        for name in field_names:
            value = getattr(order, name, default)
            if value is not default:
                return value
        return default

    def _plain_stock_code(self, stock_code):
        code = str(stock_code or '').strip().upper()
        return code.split('.')[0] if '.' in code else code

    def _safe_int(self, value, default=None):
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return default

    def _normalize_order_side(self, order_type):
        if order_type is None or order_type == '':
            return None
        numeric_type = self._safe_int(order_type)
        if numeric_type == 23:
            return 'BUY'
        if numeric_type == 24:
            return 'SELL'
        text = str(order_type).strip().upper()
        if text in ('23', 'BUY', 'B', '买入', '证券买入') or ('买' in text and '卖' not in text):
            return 'BUY'
        if text in ('24', 'SELL', 'S', '卖出', '证券卖出') or '卖' in text:
            return 'SELL'
        return None

    def _order_id_from_record(self, order):
        return self._safe_int(
            self._order_field_any(
                order,
                [
                    'order_id', '订单编号', '委托编号',
                    'm_nOrderID', 'm_strOrderID',
                    'order_sysid', '柜台合同编号', '合同编号',
                    'm_strOrderSysID', '系统订单号',
                ],
                None,
            )
        )

    def _order_id_seq_candidates(self, seq):
        candidates = []
        for value in (seq, str(seq) if seq is not None else None):
            if value is not None and value not in candidates:
                candidates.append(value)
        try:
            int_seq = int(seq)
            if int_seq not in candidates:
                candidates.append(int_seq)
        except (TypeError, ValueError):
            pass
        return candidates

    def _is_mock_object(self, obj):
        return type(obj).__module__.startswith('unittest.mock')

    def _get_cached_order_id_mapping(self, returned_id):
        qmt_trader = getattr(self, 'qmt_trader', None)
        if not qmt_trader:
            return None

        getter = getattr(qmt_trader, 'get_order_id_by_seq', None)
        if callable(getter) and not self._is_mock_object(getter):
            try:
                mapped = getter(returned_id)
                if mapped:
                    return mapped
            except Exception as e:
                logger.debug(f"读取order_id映射封装失败，回退直接查dict: {e}")

        order_id_map = getattr(qmt_trader, 'order_id_map', {}) or {}
        for key in self._order_id_seq_candidates(returned_id):
            if key in order_id_map:
                return order_id_map[key]
        return None

    def _cache_order_id_mapping(self, returned_id, real_order_id):
        qmt_trader = getattr(self, 'qmt_trader', None)
        if not qmt_trader:
            return

        setter = getattr(qmt_trader, 'set_order_id_mapping', None)
        if callable(setter) and not self._is_mock_object(setter):
            try:
                setter(returned_id, real_order_id)
                return
            except Exception as e:
                logger.debug(f"写入order_id映射封装失败，回退直接写dict: {e}")

        order_id_map = getattr(qmt_trader, 'order_id_map', None)
        if isinstance(order_id_map, dict):
            for key in self._order_id_seq_candidates(returned_id):
                order_id_map[key] = real_order_id

    def _text_matches_exact_or_truncated(self, expected, actual, min_prefix=8):
        expected = str(expected or '').strip()
        actual = str(actual or '').strip()
        if not expected or not actual:
            return True
        if expected == actual:
            return True
        short_len = min(len(expected), len(actual))
        if short_len >= min_prefix and (expected.startswith(actual) or actual.startswith(expected)):
            return True
        return False

    def _order_brief(self, order):
        return {
            'stock': self._plain_stock_code(
                self._order_field_any(order, ['stock_code', '证券代码', 'code', 'm_strInstrumentID'], '')
            ),
            'side': self._normalize_order_side(
                self._order_field_any(order, ['order_type', '委托类型', 'trade_type', '操作'], None)
            ),
            'volume': self._safe_int(
                self._order_field_any(
                    order,
                    ['order_volume', '委托数量', 'volume', 'traded_volume', '成交数量'],
                    None,
                )
            ),
            'price': self._order_field_any(
                order,
                ['price', '委托价格', '委托价', 'traded_price', '成交均价', '成交价格'],
                None,
            ),
            'status': self._order_field_any(order, ['order_status', '委托状态', 'status'], None),
            'time': self._order_field_any(
                order,
                ['order_time', '报单时间', '委托时间', 'traded_time', '成交时间'],
                None,
            ),
            'order_id': self._order_id_from_record(order),
            'strategy': self._order_field_any(order, ['strategy_name', '策略名称', 'strategy'], ''),
            'remark': self._order_field_any(order, ['order_remark', '委托备注', 'remark'], ''),
        }

    def _order_time_to_timestamp(self, value):
        if value is None:
            return None
        try:
            if pd.isna(value):
                return None
        except (TypeError, ValueError):
            pass
        if isinstance(value, pd.Timestamp):
            return value.to_pydatetime().timestamp()
        if isinstance(value, datetime):
            return value.timestamp()
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if value <= 0:
                return None
            int_value = int(value)
            int_text = str(int_value)
            if len(int_text) >= 14:
                try:
                    return datetime.strptime(int_text[:14], '%Y%m%d%H%M%S').timestamp()
                except ValueError:
                    pass
            if 0 < int_value <= 235959:
                hour = int_value // 10000
                minute = (int_value % 10000) // 100
                second = int_value % 100
                if 0 <= hour <= 23 and 0 <= minute <= 59 and 0 <= second <= 59:
                    return datetime.now().replace(
                        hour=hour, minute=minute, second=second, microsecond=0
                    ).timestamp()
            # 兼容毫秒时间戳
            if value > 100000000000:
                value = value / 1000
            try:
                return float(value)
            except (TypeError, ValueError):
                return None
        text = str(value).strip()
        if not text:
            return None
        if len(text) >= 14 and text[:14].isdigit():
            try:
                return datetime.strptime(text[:14], '%Y%m%d%H%M%S').timestamp()
            except ValueError:
                pass
        if len(text) == 8 and text.isdigit():
            hour = int(text[:2])
            minute = int(text[2:4])
            second = int(text[4:6])
            if 0 <= hour <= 23 and 0 <= minute <= 59 and 0 <= second <= 59:
                try:
                    return datetime.strptime(
                        f"{datetime.now().strftime('%Y%m%d')} {text[:2]}:{text[2:4]}:{text[4:6]}",
                        '%Y%m%d %H:%M:%S',
                    ).timestamp()
                except ValueError:
                    pass
        if len(text) == 6 and text.isdigit():
            return self._order_time_to_timestamp(int(text))
        if text.isdigit():
            return self._order_time_to_timestamp(int(text))
        parsed = pd.to_datetime(text, errors='coerce')
        if pd.isna(parsed):
            return None
        return parsed.to_pydatetime().timestamp()

    def _order_records_to_list(self, orders):
        if orders is None:
            return []
        if isinstance(orders, pd.DataFrame):
            return [row for _, row in orders.iterrows()]
        return list(orders)

    def _query_today_order_records(self, stock_code=None):
        qmt_trader = getattr(self, 'qmt_trader', None)
        if not qmt_trader:
            return []

        records = []
        active_info = getattr(qmt_trader, 'get_active_order_info_by_stock', None)
        if callable(active_info) and stock_code:
            try:
                records.extend(self._order_records_to_list(active_info(self._plain_stock_code(stock_code))))
            except Exception as e:
                logger.warning(f"[ASYNC_ORDER_QUERY_FAILED] 活跃委托查询失败，尝试原始委托查询: {e}")

        xt_trader = getattr(qmt_trader, 'xt_trader', None)
        acc = getattr(qmt_trader, 'acc', None)
        query_raw = getattr(xt_trader, 'query_stock_orders', None)
        if callable(query_raw) and acc is not None:
            try:
                try:
                    orders = query_raw(acc, cancelable_only=False)
                except TypeError:
                    orders = query_raw(acc)
                records.extend(self._order_records_to_list(orders))
            except Exception as e:
                logger.warning(f"[ASYNC_ORDER_QUERY_FAILED] 原始委托查询失败，尝试包装查询: {e}")

        query_df = getattr(qmt_trader, 'query_stock_orders', None)
        if callable(query_df):
            try:
                orders = query_df()
                records.extend(self._order_records_to_list(orders))
            except Exception as e:
                logger.warning(f"[ASYNC_ORDER_QUERY_FAILED] 包装委托查询失败: {e}")

        query_raw_trades = getattr(xt_trader, 'query_stock_trades', None)
        if callable(query_raw_trades) and acc is not None:
            try:
                trades = query_raw_trades(acc)
                records.extend(self._order_records_to_list(trades))
            except Exception as e:
                logger.warning(f"[ASYNC_ORDER_QUERY_FAILED] 原始成交查询失败，尝试包装查询: {e}")

        query_df_trades = getattr(qmt_trader, 'query_stock_trades', None)
        if callable(query_df_trades):
            try:
                trades = query_df_trades()
                records.extend(self._order_records_to_list(trades))
            except Exception as e:
                logger.warning(f"[ASYNC_ORDER_QUERY_FAILED] 包装成交查询失败: {e}")

        return records

    def _order_side_matches(self, order_type, side):
        if order_type is None or order_type == '':
            return True
        normalized = self._normalize_order_side(order_type)
        return normalized is None or normalized == str(side or '').upper()

    def _order_price_matches(self, order_price, expected_price):
        if expected_price is None:
            return True
        try:
            order_price = float(order_price)
            expected_price = float(expected_price)
        except (TypeError, ValueError):
            return True
        if order_price <= 0:
            return True
        return abs(order_price - expected_price) <= 0.05

    def _resolve_real_order_id_from_orders(self, returned_id, stock_code, side,
                                           volume, strategy, order_remark,
                                           submitted_at, price=None):
        if not stock_code or not side or volume is None:
            return None

        stock_base = self._plain_stock_code(stock_code)
        expected_volume = self._safe_int(volume)
        expected_strategy = str(strategy or '').strip()
        submitted_at = submitted_at or time.time()
        pre_window = float(getattr(config, 'ASYNC_ORDER_QUERY_MATCH_PRE_WINDOW_SECONDS', 5.0))
        post_window = float(getattr(config, 'ASYNC_ORDER_QUERY_MATCH_POST_WINDOW_SECONDS', 30.0))

        matches = []
        partial_matches = []
        rejects = {}
        inspected = 0
        for order in self._query_today_order_records(stock_base):
            inspected += 1
            brief = self._order_brief(order)
            order_stock = self._plain_stock_code(
                self._order_field_any(order, ['stock_code', '证券代码', 'code', 'm_strInstrumentID'], '')
            )
            if order_stock != stock_base:
                rejects['stock'] = rejects.get('stock', 0) + 1
                continue

            order_type = self._order_field_any(order, ['order_type', '委托类型', 'trade_type', '操作'], None)
            if not self._order_side_matches(order_type, side):
                rejects['side'] = rejects.get('side', 0) + 1
                continue

            order_volume = self._safe_int(
                self._order_field_any(
                    order,
                    ['order_volume', '委托数量', 'volume'],
                    None,
                )
            )
            traded_volume = self._safe_int(
                self._order_field_any(order, ['traded_volume', '成交数量'], None)
            )
            matched_by_partial_deal = False
            if expected_volume is not None:
                if order_volume is not None:
                    if order_volume != expected_volume:
                        rejects['volume'] = rejects.get('volume', 0) + 1
                        continue
                elif traded_volume is not None:
                    if not (0 < traded_volume <= expected_volume):
                        rejects['volume'] = rejects.get('volume', 0) + 1
                        continue
                    matched_by_partial_deal = traded_volume != expected_volume

            order_price = self._order_field_any(
                order,
                ['price', '委托价格', '委托价', 'traded_price', '成交均价', '成交价格'],
                None,
            )
            if not self._order_price_matches(order_price, price):
                rejects['price'] = rejects.get('price', 0) + 1
                continue

            order_ts = self._order_time_to_timestamp(
                self._order_field_any(
                    order,
                    ['order_time', '报单时间', '委托时间', 'traded_time', '成交时间'],
                    None,
                )
            )
            if order_ts is not None:
                if order_ts < submitted_at - pre_window:
                    rejects['time_before'] = rejects.get('time_before', 0) + 1
                    continue
                if order_ts > submitted_at + post_window:
                    rejects['time_after'] = rejects.get('time_after', 0) + 1
                    continue

            order_strategy = str(
                self._order_field_any(order, ['strategy_name', '策略名称', 'strategy'], '') or ''
            ).strip()
            order_remark_value = str(
                self._order_field_any(order, ['order_remark', '委托备注', 'remark'], '') or ''
            ).strip()
            if expected_strategy and order_strategy and not self._text_matches_exact_or_truncated(
                    expected_strategy, order_strategy):
                rejects['strategy'] = rejects.get('strategy', 0) + 1
                continue
            if order_remark and order_remark_value and order_remark_value != str(order_remark):
                rejects['remark_mismatch_ignored'] = rejects.get('remark_mismatch_ignored', 0) + 1

            order_id = self._order_id_from_record(order)
            if order_id is None or order_id <= 0:
                rejects['order_id'] = rejects.get('order_id', 0) + 1
                continue
            if matched_by_partial_deal:
                partial_matches.append(order_id)
            else:
                matches.append(order_id)
            logger.debug(
                f"[ASYNC_ORDER_QUERY_CANDIDATE] 请求序号={returned_id} 候选委托: {brief}"
            )

        unique_matches = sorted(set(matches))
        if len(unique_matches) == 1:
            real_order_id = unique_matches[0]
            logger.info(
                f"[ASYNC_ORDER_QUERY_RESOLVED] 请求序号={returned_id} 通过委托列表反查到真实委托号={real_order_id} "
                f"({side} {stock_base}, volume={expected_volume}, strategy={expected_strategy})"
            )
            self._cache_order_id_mapping(returned_id, real_order_id)
            return real_order_id

        if len(unique_matches) > 1:
            logger.warning(
                f"[ASYNC_ORDER_QUERY_AMBIGUOUS] 请求序号={returned_id} 反查到多个候选委托号={unique_matches}，"
                f"保守返回None"
            )
            return None

        partial_unique_matches = sorted(set(partial_matches))
        if len(partial_unique_matches) == 1:
            real_order_id = partial_unique_matches[0]
            logger.info(
                f"[ASYNC_ORDER_QUERY_RESOLVED_PARTIAL] 请求序号={returned_id} 通过成交列表部分成交反查到真实委托号={real_order_id} "
                f"({side} {stock_base}, expected_volume={expected_volume}, strategy={expected_strategy})"
            )
            self._cache_order_id_mapping(returned_id, real_order_id)
            return real_order_id
        if len(partial_unique_matches) > 1:
            logger.warning(
                f"[ASYNC_ORDER_QUERY_AMBIGUOUS] 请求序号={returned_id} 反查到多个部分成交候选委托号={partial_unique_matches}，"
                f"保守返回None"
            )
            return None

        if inspected:
            logger.info(
                f"[ASYNC_ORDER_QUERY_NO_MATCH] 请求序号={returned_id} 反查未命中: "
                f"stock={stock_base}, side={side}, volume={expected_volume}, "
                f"strategy={expected_strategy}, inspected={inspected}, rejects={rejects}"
            )
        else:
            logger.info(
                f"[ASYNC_ORDER_QUERY_EMPTY] 请求序号={returned_id} 未查询到今日委托记录: "
                f"stock={stock_base}, side={side}, volume={expected_volume}"
            )
        return None

    def _get_real_order_id(self, returned_id, stock_code=None, side=None,
                           volume=None, strategy=None, order_remark=None,
                           submitted_at=None, price=None):
        """
        将buy/sell返回的ID转换为真实order_id

        说明:
        - 同步模式(USE_SYNC_ORDER_API=True): buy/sell直接返回order_id
        - 异步模式(USE_SYNC_ORDER_API=False): buy/sell返回seq号，优先通过回调映射获取order_id；
          回调未及时到达时，再主动查询当日委托列表反查真实order_id。

        参数:
            returned_id: buy/sell方法返回的ID (可能是seq或order_id)

        返回:
            真实的order_id，如果映射失败返回None
        """
        if config.USE_SYNC_ORDER_API:
            # 同步模式直接返回order_id
            logger.debug(f"同步模式，直接使用order_id: {returned_id}")
            return returned_id
        else:
            # 异步模式需要从映射表获取
            import time
            logger.debug(f"异步模式，查找请求序号={returned_id}的映射")

            wait_timeout = float(getattr(config, 'ASYNC_ORDER_ID_WAIT_TIMEOUT_SECONDS', 2.0))
            wait_interval = float(getattr(config, 'ASYNC_ORDER_ID_WAIT_INTERVAL_SECONDS', 0.1))
            if wait_interval <= 0:
                wait_interval = 0.1
            wait_count = max(1, int(wait_timeout / wait_interval))

            # 等待配置时间让回调建立映射
            for i in range(wait_count):
                real_order_id = self._get_cached_order_id_mapping(returned_id)
                if real_order_id:
                    logger.debug(f"映射成功: 请求序号={returned_id} -> 委托号={real_order_id}")
                    return real_order_id
                time.sleep(wait_interval)

            logger.warning(f"请求序号={returned_id}未在order_id_map中找到映射，等待超时")
            logger.debug(f"当前order_id_map内容: {self.qmt_trader.order_id_map}")
            fallback_timeout = float(getattr(config, 'ASYNC_ORDER_QUERY_FALLBACK_TIMEOUT_SECONDS', 3.0))
            fallback_interval = float(getattr(config, 'ASYNC_ORDER_QUERY_FALLBACK_INTERVAL_SECONDS', 0.2))
            if fallback_interval <= 0:
                fallback_interval = 0.2
            deadline = time.time() + max(0, fallback_timeout)
            while True:
                try:
                    real_order_id = self._resolve_real_order_id_from_orders(
                        returned_id=returned_id,
                        stock_code=stock_code,
                        side=side,
                        volume=volume,
                        strategy=strategy,
                        order_remark=order_remark,
                        submitted_at=submitted_at,
                        price=price,
                    )
                except Exception as e:
                    logger.warning(f"[ASYNC_ORDER_QUERY_FAILED] 请求序号={returned_id} 委托列表反查异常: {e}")
                    real_order_id = None
                if real_order_id:
                    return real_order_id
                if time.time() >= deadline:
                    break
                time.sleep(fallback_interval)
            return None

    def _has_pending_orders(self, stock_code):
        """
        检查股票是否有未成交的委托单

        优化说明:
        - 主要方法: 使用 easy_qmt_trader.get_active_orders_by_stock() 直接查询活跃委托
        - 后备方法: 如果主要方法失败,使用原始 query_stock_orders() 查询
        - 优势: 更简洁、更准确、代码复用性更好

        参数:
        stock_code (str): 股票代码(可能带.SZ/.SH后缀)

        返回:
        bool: 是否有未成交委托单
        """
        logger.debug(f"查询 {stock_code} 的活跃委托单")

        try:
            # 在实盘模式下查询委托单
            if not config.ENABLE_SIMULATION_MODE and self.qmt_trader:
                logger.debug(f"实盘模式, QMT已连接: {self.qmt_connected}")

                try:
                    # 主要方法: 使用新增的活跃委托查询方法
                    active_orders = self.qmt_trader.get_active_orders_by_stock(stock_code)

                    logger.debug(f"主要查询方法: 查询到 {len(active_orders)} 个活跃委托")

                    if active_orders:
                        # 找到活跃委托
                        for order in active_orders:
                            logger.info(f"[OK] 发现活跃委托单: {stock_code}, "
                                      f"委托号={order.order_id}, 状态={order.order_status}, "
                                      f"委托量={order.order_volume}, 已成交={order.traded_volume}")
                        return True
                    else:
                        logger.debug(f"未找到 {stock_code} 的活跃委托单")
                        return False

                except AttributeError as ae:
                    # 如果 get_active_orders_by_stock 方法不存在,使用后备方法
                    logger.warning(f"主要查询方法不可用: {str(ae)}, 切换到后备查询方法")

                    # 后备方法: 使用原始 query_stock_orders 查询
                    return self._has_pending_orders_fallback(stock_code)

                except Exception as e:
                    logger.warning(f"主要查询方法失败: {str(e)}, 尝试后备查询方法")
                    logger.exception(e)

                    # 尝试后备方法
                    try:
                        return self._has_pending_orders_fallback(stock_code)
                    except Exception as fallback_error:
                        logger.error(f"后备查询方法也失败: {str(fallback_error)}")
                        # 查询完全失败时保守返回True,避免在不确定情况下执行交易
                        logger.error(f"[X] {stock_code} 委托查询异常，采取保守策略拒绝新信号")
                        return True
            else:
                logger.debug(f"跳过查询: 模拟模式={config.ENABLE_SIMULATION_MODE}, QMT连接={self.qmt_trader is not None}")
                return False

        except Exception as e:
            logger.error(f"_has_pending_orders 异常: {str(e)}")
            logger.exception(e)
            # 保守策略
            return True

    def _has_pending_orders_fallback(self, stock_code):
        """
        后备方法: 使用原始 query_stock_orders 查询活跃委托

        此方法作为 get_active_orders_by_stock() 的后备方案,
        在主要方法不可用或失败时使用

        参数:
        stock_code (str): 股票代码

        返回:
        bool: 是否有未成交委托单
        """
        # 标准化股票代码(去除市场后缀)
        stock_code_base = stock_code.split('.')[0]

        logger.debug(f"[后备方法] 查询 {stock_code} (标准化: {stock_code_base}) 的委托单")

        try:
            # 查询活跃委托单（未成交和部分成交）
            orders = self.qmt_trader.xt_trader.query_stock_orders(self.qmt_trader.acc, cancelable_only=False)

            logger.debug(f"[后备方法] 查询到 {len(orders) if orders else 0} 条委托单")

            if orders:
                for order in orders:
                    # 标准化订单中的股票代码
                    order_code_base = order.stock_code.split('.')[0] if '.' in order.stock_code else order.stock_code

                    logger.debug(f"  订单: {order.stock_code} (标准化: {order_code_base}), "
                               f"状态={order.order_status}, 委托量={order.order_volume}, 已成交={order.traded_volume}")

                    # 使用标准化后的代码进行比对
                    if order_code_base == stock_code_base:
                        # 扩展活跃委托状态码范围
                        # 48=未报, 49=待报, 50=已报, 51=已报待撤, 52=部分待撤, 55=部成
                        if order.order_status in [48, 49, 50, 51, 52, 55]:
                            logger.info(f"[后备方法][OK] 发现未成交委托单: {stock_code}, "
                                      f"订单代码={order.stock_code}, 状态={order.order_status}, "
                                      f"委托量={order.order_volume}, 已成交={order.traded_volume}")
                            return True

            logger.debug(f"[后备方法] 未找到 {stock_code} 的活跃委托单")
            return False

        except Exception as e:
            logger.error(f"[后备方法] 查询失败: {str(e)}")
            raise  # 抛出异常让上层处理

    def _get_profit_level_info(self, cost_price, highest_price):
        """获取当前匹配的止盈级别信息"""
        try:
            if cost_price <= 0 or highest_price <= 0:
                return 0.0, 1.0
                
            highest_profit_ratio = (highest_price - cost_price) / cost_price
            
            # 找到匹配的级别
            for profit_level, coefficient in sorted(config.DYNAMIC_TAKE_PROFIT, reverse=True):
                if highest_profit_ratio >= profit_level:
                    return profit_level, coefficient
                    
            return 0.0, 1.0  # 未匹配任何级别
            
        except Exception as e:
            logger.error(f"获取止盈级别信息时出错: {str(e)}")
            return 0.0, 1.0


    # ========== 新增：模拟交易持仓调整功能 ==========
    def simulate_buy_position(self, stock_code, buy_volume, buy_price, strategy='simu'):
        """
        模拟交易：买入股票，支持成本价加权平均计算
        
        参数:
        stock_code (str): 股票代码
        buy_volume (int): 买入数量
        buy_price (float): 买入价格
        strategy (str): 策略标识
        
        返回:
        bool: 是否操作成功
        """
        try:
            # 获取当前持仓
            position = self.get_position(stock_code)
            
            logger.info(f"[模拟交易] 开始处理 {stock_code} 买入，数量: {buy_volume}, 价格: {buy_price:.2f}")
            
            # 记录交易到数据库
            trade_time = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            trade_id = f"SIM_{datetime.now().strftime('%Y%m%d%H%M%S')}_{stock_code}_BUY"
            
            # 保存交易记录
            trade_saved = self._save_simulated_trade_record(
                stock_code=stock_code,
                trade_time=trade_time,
                trade_type='BUY',
                price=buy_price,
                volume=buy_volume,
                amount=buy_price * buy_volume,
                trade_id=trade_id,
                strategy=strategy
            )
            
            if not trade_saved:
                logger.error(f"[模拟交易] 保存交易记录失败: {stock_code}")
                return False
            
            # 计算买入成本（扣除手续费）
            # 费用口径与落库的 commission 必须同源，否则模拟账户"扣的钱"
            # 和流水"记的费"对不上，回测盈亏无法自洽。
            buy_amount = buy_price * buy_volume
            commission, _ = settlement_db.estimate_trade_cost(buy_amount, 'BUY')
            cost = buy_amount + commission
            
            if position:
                # 已有持仓，计算加权平均成本价
                old_volume = int(position.get('volume', 0))
                old_cost_price = float(position.get('cost_price', 0))
                old_available = int(position.get('available', old_volume))

                # 计算新的持仓数据
                new_volume = old_volume + buy_volume
                new_available = old_available + buy_volume

                # 加权平均成本价计算
                total_cost = (old_volume * old_cost_price) + (buy_volume * buy_price)
                new_cost_price = total_cost / new_volume

                logger.info(f"[模拟交易] {stock_code} 加仓:")
                logger.info(f"  - 原持仓: 数量={old_volume}, 成本价={old_cost_price:.2f}")
                logger.info(f"  - 新买入: 数量={buy_volume}, 价格={buy_price:.2f}")
                logger.info(f"  - 合并后: 数量={new_volume}, 新成本价={new_cost_price:.2f}")

                # 获取其他持仓信息
                current_price = position.get('current_price', buy_price)
                profit_triggered = position.get('profit_triggered', False)
                highest_price = max(float(position.get('highest_price', 0)), buy_price)
                open_date = position.get('open_date')  # 保持原开仓日期
                stock_name = position.get('stock_name')
                # 保持原始基准成本价不变
                base_cost_price = position.get('base_cost_price', old_cost_price)

            else:
                # 新建仓
                new_volume = buy_volume
                new_available = buy_volume
                new_cost_price = buy_price
                current_price = buy_price
                profit_triggered = False
                highest_price = buy_price
                open_date = datetime.now().strftime('%Y-%m-%d %H:%M:%S')  # 新开仓时间
                stock_name = self.data_manager.get_stock_name(stock_code)
                # 新建仓：基准成本价=买入价格
                base_cost_price = buy_price

                logger.info(f"[模拟交易] {stock_code} 新建仓: 数量={new_volume}, 成本价={new_cost_price:.2f}")
            
            # 重新计算止损价格
            new_stop_loss_price = self.calculate_stop_loss_price(
                new_cost_price, highest_price, profit_triggered
            )
            
            # 更新持仓 - 关键：在模拟模式下特殊处理
            success = self._simulate_update_position(
                stock_code=stock_code,
                volume=new_volume,
                available=new_available,
                cost_price=new_cost_price,
                current_price=current_price,
                profit_triggered=profit_triggered,
                highest_price=highest_price,
                open_date=open_date,
                stop_loss_price=new_stop_loss_price,
                stock_name=stock_name,
                base_cost_price=base_cost_price
            )
            
            if success:
                logger.info(f"[模拟交易] {stock_code} 买入完成")

                # 更新模拟账户资金
                config.SIMULATION_BALANCE -= cost
                logger.info(f"[模拟交易] 账户资金减少: -{cost:.2f}, 当前余额: {config.SIMULATION_BALANCE:.2f}")

                # 触发数据版本更新
                self._increment_data_version()

                # 盘中新增持仓：确保已订阅到 xtdata 实时推送
                self.data_manager.ensure_subscribed(stock_code)
            else:
                logger.error(f"[模拟交易] {stock_code} 持仓更新失败")
            
            return success
            
        except Exception as e:
            logger.error(f"模拟买入 {stock_code} 时出错: {str(e)}")
            return False

    def _simulate_update_position(self, stock_code, volume, cost_price, available=None,
                                current_price=None, profit_triggered=False, highest_price=None,
                                open_date=None, stop_loss_price=None, stock_name=None,
                                base_cost_price=None):
        """
        模拟交易专用的持仓更新方法 - 只更新内存数据库

        这个方法确保模拟交易的数据变更只影响内存数据库，不会同步到SQLite
        """
        try:
            # 确保stock_code有效
            if stock_code is None or stock_code == "":
                logger.error("股票代码不能为空")
                return False

            if stock_name is None:
                stock_name = self.data_manager.get_stock_name(stock_code)

            # 类型转换
            p_volume = int(float(volume)) if volume is not None else 0
            p_cost_price = float(cost_price) if cost_price is not None else 0.0
            p_current_price = float(current_price) if current_price is not None else p_cost_price
            p_available = int(float(available)) if available is not None else p_volume
            p_highest_price = float(highest_price) if highest_price is not None else p_current_price
            p_stop_loss_price = float(stop_loss_price) if stop_loss_price is not None else None
            # 修复：base_cost_price 保留初始建仓成本，不随加仓/卖出而变化；未传入时用 cost_price 兜底
            p_base_cost_price = round(float(base_cost_price), 2) if base_cost_price is not None and float(base_cost_price) > 0 else p_cost_price

            # 布尔值转换
            if isinstance(profit_triggered, str):
                p_profit_triggered = profit_triggered.lower() in ['true', '1', 't', 'y', 'yes']
            else:
                p_profit_triggered = bool(profit_triggered)

            # 如果当前价格为None，获取最新行情
            if p_current_price is None or p_current_price <= 0:
                latest_data = self.data_manager.get_latest_data(stock_code)
                if latest_data and 'lastPrice' in latest_data and latest_data['lastPrice'] is not None:
                    p_current_price = float(latest_data['lastPrice'])
                else:
                    p_current_price = p_cost_price

            # 计算市值和收益率
            p_market_value = round(p_volume * p_current_price, 2)

            if p_cost_price > 0:
                p_profit_ratio = round(100 * (p_current_price - p_cost_price) / p_cost_price, 2)
            else:
                p_profit_ratio = 0.0

            # 处理止损价格
            if p_stop_loss_price is None:
                calculated_slp = self.calculate_stop_loss_price(p_cost_price, p_highest_price, p_profit_triggered)
                p_stop_loss_price = round(calculated_slp, 2) if calculated_slp is not None else None

            # 获取当前时间
            now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

            if open_date is None:
                open_date = now

            with self.memory_conn_lock:
                # 检查是否已有持仓记录
                cursor = self.memory_conn.cursor()
                cursor.execute("SELECT open_date FROM positions WHERE stock_code=?", (stock_code,))
                result = cursor.fetchone()

                if result:
                    # 更新持仓 - 保持原开仓日期
                    original_open_date = result[0]
                    cursor.execute("""
                        UPDATE positions
                        SET volume=?, cost_price=?, base_cost_price=?, current_price=?, market_value=?, available=?,
                            profit_ratio=?, last_update=?, highest_price=?, stop_loss_price=?,
                            profit_triggered=?, stock_name=?
                        WHERE stock_code=?
                    """, (p_volume, round(p_cost_price, 2), round(p_base_cost_price, 2),
                        round(p_current_price, 2), p_market_value,
                        p_available, p_profit_ratio, now, round(p_highest_price, 2),
                        round(p_stop_loss_price, 2) if p_stop_loss_price else None,
                        p_profit_triggered, stock_name, stock_code))
                else:
                    # 新增持仓
                    cursor.execute("""
                        INSERT INTO positions
                        (stock_code, stock_name, volume, cost_price, base_cost_price, current_price, market_value,
                        available, profit_ratio, last_update, open_date, profit_triggered,
                        highest_price, stop_loss_price)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (stock_code, stock_name, p_volume, round(p_cost_price, 2),
                        round(p_base_cost_price, 2),
                        round(p_current_price, 2), p_market_value, p_available, p_profit_ratio,
                        now, open_date, p_profit_triggered, round(p_highest_price, 2),
                        round(p_stop_loss_price, 2) if p_stop_loss_price else None))

                self.memory_conn.commit()

            # 注意：这里不调用 _increment_data_version()，由调用方决定何时触发
            self._increment_data_version()
            logger.debug(f"[模拟交易] 内存数据库更新成功: {stock_code}")
            return True

        except Exception as e:
            logger.error(f"模拟更新 {stock_code} 持仓时出错: {str(e)}")
            with self.memory_conn_lock:
                self.memory_conn.rollback()
            return False

    def simulate_sell_position(self, stock_code, sell_volume, sell_price, sell_type='partial'):
        """
        模拟交易：直接调整持仓数据 - 优化版本
        
        参数:
        stock_code (str): 股票代码
        sell_volume (int): 卖出数量
        sell_price (float): 卖出价格
        sell_type (str): 卖出类型，'partial'(部分卖出)或'full'(全部卖出)
        
        返回:
        bool: 是否操作成功
        """
        try:
            # 获取当前持仓
            position = self.get_position(stock_code)
            if not position:
                logger.error(f"模拟卖出失败：未持有 {stock_code}")
                return False
            
            # 安全获取当前持仓数据
            current_volume = int(position.get('volume', 0))
            current_available = int(position.get('available', current_volume))
            current_cost_price = float(position.get('cost_price', 0))
            
            # 检查卖出数量是否有效
            if sell_volume <= 0:
                logger.error(f"模拟卖出失败：卖出数量必须大于0，当前卖出数量: {sell_volume}")
                return False
                
            if sell_volume > current_volume:
                logger.error(f"模拟卖出失败：卖出数量超过持仓，当前持仓: {current_volume}, 卖出数量: {sell_volume}")
                return False
                
            if sell_volume > current_available:
                logger.error(f"模拟卖出失败：卖出数量超过可用数量，当前可用: {current_available}, 卖出数量: {sell_volume}")
                return False
            
            logger.info(f"[模拟交易] 开始处理 {stock_code} 卖出，数量: {sell_volume}, 价格: {sell_price:.2f}")
            logger.info(f"[模拟交易] 卖出前持仓：总数={current_volume}, 可用={current_available}, 成本价={current_cost_price:.2f}")
            
            # 记录交易到数据库
            trade_time = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            trade_id = f"SIM_{datetime.now().strftime('%Y%m%d%H%M%S')}_{stock_code}_{sell_type}"
            
            # 保存交易记录
            trade_saved = self._save_simulated_trade_record(
                stock_code=stock_code,
                trade_time=trade_time,
                trade_type='SELL',
                price=sell_price,
                volume=sell_volume,
                amount=sell_price * sell_volume,
                trade_id=trade_id,
                strategy=f'simu_{sell_type}'
            )
            
            if not trade_saved:
                logger.error(f"[模拟交易] 保存交易记录失败: {stock_code}")
                return False
            
            # 计算卖出收入（扣除手续费，含印花税）
            sell_amount = sell_price * sell_volume
            commission, _ = settlement_db.estimate_trade_cost(sell_amount, 'SELL')
            revenue = sell_amount - commission
            
            if sell_volume >= current_volume:
                # 全仓卖出，从内存数据库删除持仓记录
                success = self._simulate_remove_position(stock_code)
                if success:
                    logger.info(f"[模拟交易] {stock_code} 全仓卖出完成，持仓已清零")
                    
                    # 更新模拟账户资金
                    config.SIMULATION_BALANCE += revenue
                    logger.info(f"[模拟交易] 账户资金增加: +{revenue:.2f}, 当前余额: {config.SIMULATION_BALANCE:.2f}")
                    
                    # 触发数据版本更新
                    self._increment_data_version()
                return success
            else:
                # 部分卖出，更新持仓数量
                new_volume = current_volume - sell_volume
                new_available = current_available - sell_volume
                
                # 确保新的可用数量不为负数
                new_available = max(0, new_available)
                
                # 获取其他持仓信息
                current_price = position.get('current_price', sell_price)
                profit_triggered = position.get('profit_triggered', False)
                highest_price = position.get('highest_price', current_price)
                open_date = position.get('open_date')
                stock_name = position.get('stock_name')
                # 保持原始基准成本价不变
                base_cost_price = position.get('base_cost_price', current_cost_price)
                
                # 关键修改：动态成本价计算
                if sell_type == 'partial' and not profit_triggered:
                    # 首次止盈卖出，计算获利分摊后的新成本价
                    sell_cost = sell_volume * current_cost_price  # 卖出部分的原成本
                    sell_profit = revenue - sell_cost  # 卖出获利
                    remaining_cost = new_volume * current_cost_price  # 剩余持仓原成本
                    
                    # 将获利分摊到剩余持仓，降低成本价
                    final_cost_price = max(0.01, (remaining_cost - sell_profit) / new_volume)
                    
                    logger.info(f"[模拟交易] {stock_code} 动态成本价计算:")
                    logger.info(f"  - 卖出获利: {sell_profit:.2f}元")
                    logger.info(f"  - 原成本价: {current_cost_price:.2f} -> 新成本价: {final_cost_price:.2f}")
                    
                    profit_triggered = True
                    self.mark_profit_triggered(stock_code)
                    logger.info(f"[模拟交易] {stock_code} 首次止盈完成，已标记profit_triggered=True")
                else:
                    # 其他情况保持原成本价
                    final_cost_price = current_cost_price
                
                # 重新计算止损价格
                new_stop_loss_price = self.calculate_stop_loss_price(
                    final_cost_price, highest_price, profit_triggered
                )
                
                # 更新持仓 - 使用模拟专用方法
                success = self._simulate_update_position(
                    stock_code=stock_code,
                    volume=new_volume,
                    available=new_available,
                    cost_price=final_cost_price,
                    current_price=current_price,
                    profit_triggered=profit_triggered,
                    highest_price=highest_price,
                    open_date=open_date,
                    stop_loss_price=new_stop_loss_price,
                    stock_name=stock_name,
                    base_cost_price=base_cost_price
                )
                
                if success:
                    logger.info(f"[模拟交易] {stock_code} 部分卖出完成:")
                    logger.info(f"  - 剩余持仓: 总数={new_volume}, 可用={new_available}")
                    logger.info(f"  - 成本价: {final_cost_price:.2f} (保持不变)")
                    logger.info(f"  - 新止损价: {new_stop_loss_price:.2f}")
                    logger.info(f"  - 已触发首次止盈: {profit_triggered}")
                    
                    # 更新模拟账户资金
                    config.SIMULATION_BALANCE += revenue
                    logger.info(f"[模拟交易] 账户资金增加: +{revenue:.2f}, 当前余额: {config.SIMULATION_BALANCE:.2f}")
                    
                    # 触发数据版本更新
                    self._increment_data_version()
                    
                    # 验证更新结果
                    updated_position = self.get_position(stock_code)
                    if updated_position:
                        logger.info(f"[模拟交易] 验证更新结果: 总数={updated_position.get('volume')}, "
                                f"可用={updated_position.get('available')}, 成本价={updated_position.get('cost_price'):.2f}")
                    else:
                        logger.warning(f"[模拟交易] 无法获取更新后的持仓数据进行验证")
                else:
                    logger.error(f"[模拟交易] {stock_code} 持仓更新失败")
                
                return success
                
        except Exception as e:
            logger.error(f"模拟卖出 {stock_code} 时出错: {str(e)}")
            return False

    def _simulate_remove_position(self, stock_code):
        """
        模拟交易专用：从内存数据库删除持仓记录

        参数:
        stock_code (str): 股票代码

        返回:
        bool: 是否删除成功
        """
        try:
            with self.memory_conn_lock:
                cursor = self.memory_conn.cursor()
                cursor.execute("DELETE FROM positions WHERE stock_code=?", (stock_code,))
                self.memory_conn.commit()

                if cursor.rowcount > 0:
                    logger.info(f"[模拟交易] 已从内存数据库删除 {stock_code} 的持仓记录")
                    return True
                else:
                    logger.warning(f"[模拟交易] 未找到 {stock_code} 的持仓记录，无需删除")
                    return False

        except Exception as e:
            logger.error(f"删除 {stock_code} 的模拟持仓记录时出错: {str(e)}")
            with self.memory_conn_lock:
                self.memory_conn.rollback()
            return False

    def _save_simulated_trade_record(self, stock_code, trade_time, trade_type, price, volume, amount, trade_id, strategy='simu'):
        """保存模拟交易记录。

        统一走 settlement_db.record_trade() 落到 trade_records_sim ——
        模拟单与实盘同表是归因污染的高危来源，必须物理隔离。
        """
        try:
            # 获取股票名称
            stock_name = self.data_manager.get_stock_name(stock_code)
            # 模拟成交按与实盘同一套费率估算，口径一致才能横向比对策略收益
            commission, commission_rate = settlement_db.estimate_trade_cost(
                amount, trade_type)

            db_path = self.conn.execute('PRAGMA database_list').fetchone()[2]
            result = settlement_db.record_trade({
                'stock_code': stock_code,
                'stock_name': stock_name,
                'trade_time': trade_time,
                'trade_type': trade_type,
                'price': price,
                'volume': volume,
                'amount': amount,
                'trade_id': trade_id,
                'commission': commission,
                'commission_source': settlement_db.COMMISSION_SOURCE_ESTIMATED,
                'commission_rate': commission_rate,
                'strategy': strategy,
                'is_simulation': True,
                'time_source': settlement_db.TIME_SOURCE_LOCAL,
            }, db_path=db_path, conn=None if db_path else self.conn)

            if result in ('failed',):
                logger.error(f"[模拟交易] 交易记录写入失败: {stock_code} {trade_type} {volume}")
                return False
            logger.info(f"[模拟交易] 保存交易记录: {stock_code}({stock_name}) {trade_type} 价格:{price:.2f} 数量:{volume} 策略:{strategy}")
            return True

        except Exception as e:
            logger.error(f"保存模拟交易记录时出错: {str(e)}")
            return False

    def _full_refresh_simulation_data(self):
        """模拟交易模式下的全量数据刷新"""
        try:
            logger.info("开始执行模拟交易全量数据刷新")
            
            # 1. 获取所有持仓
            positions = self.get_all_positions()
            if positions.empty:
                logger.debug("没有持仓数据，跳过全量刷新")
                return
            
            refresh_count = 0
            
            # 2. 逐个更新每只股票的完整数据
            for _, position in positions.iterrows():
                stock_code = position['stock_code']
                if stock_code is None:
                    continue
                    
                try:
                    success = self._refresh_single_position_full_data(stock_code, position)
                    if success:
                        refresh_count += 1
                        
                except Exception as e:
                    logger.error(f"刷新 {stock_code} 完整数据时出错: {str(e)}")
                    continue
            
            # 3. 强制触发版本更新
            self._increment_data_version()
            
            logger.info(f"模拟交易全量刷新完成，更新了 {refresh_count} 只股票的数据")
            
        except Exception as e:
            logger.error(f"执行模拟交易全量刷新时出错: {str(e)}")

    def _refresh_single_position_full_data(self, stock_code, position):
        """刷新单只股票的完整持仓数据"""
        try:
            # 1. 获取最新行情数据
            latest_quote = self.data_manager.get_latest_data(stock_code)
            if not latest_quote:
                logger.debug(f"无法获取 {stock_code} 的最新行情，跳过刷新")
                return False
            
            current_price = float(latest_quote.get('lastPrice', 0))
            if current_price <= 0:
                logger.debug(f"{stock_code} 最新价格无效: {current_price:.2f}")
                return False
            
            # 2. 提取现有持仓数据
            volume = int(position.get('volume', 0))
            cost_price = float(position.get('cost_price', 0))
            base_cost_price = float(position.get('base_cost_price', 0)) if position.get('base_cost_price') else None
            available = int(position.get('available', volume))
            profit_triggered = bool(position.get('profit_triggered', False))
            open_date = position.get('open_date')
            stock_name = position.get('stock_name')

            # 🔧 修复: 当cost_price无效时,使用base_cost_price计算盈亏率
            effective_cost_price = cost_price
            if cost_price <= 0 and base_cost_price is not None and base_cost_price > 0:
                effective_cost_price = base_cost_price
                logger.info(f"[止损修复] {stock_code} cost_price无效({cost_price:.2f}),使用base_cost_price: {effective_cost_price:.2f}")
            elif cost_price <= 0:
                effective_cost_price = 0.01  # 兜底值
                logger.warning(f"[止损修复] {stock_code} cost_price和base_cost_price都无效,使用兜底值: {effective_cost_price:.2f}")

            # 3. 计算/更新最高价（重要：基于历史数据重新计算）
            updated_highest_price = self._calculate_highest_price_since_open(stock_code, open_date, current_price)

            # 4. 重新计算所有衍生数据 (使用effective_cost_price)
            market_value = round(volume * current_price, 2)
            profit_ratio = round(100 * (current_price - effective_cost_price) / effective_cost_price, 2) if effective_cost_price > 0 else 0.0

            # 5. 重新计算动态止损价格 (使用effective_cost_price)
            logger.debug(f"[止损修复] {stock_code} 计算止损价: effective_cost={effective_cost_price:.2f}, highest={updated_highest_price:.2f}, triggered={profit_triggered}")
            stop_loss_price = self.calculate_stop_loss_price(effective_cost_price, updated_highest_price, profit_triggered)
            stop_loss_value = stop_loss_price if stop_loss_price is not None else 0.0
            logger.debug(f"[止损修复] {stock_code} 计算结果: stop_loss_price={stop_loss_value:.2f}")

            # 6. 执行数据库更新（P0修复: 添加锁保护）
            with self.memory_conn_lock:
                cursor = self.memory_conn.cursor()
                cursor.execute("""
                    UPDATE positions
                    SET current_price=?, market_value=?, profit_ratio=?, highest_price=?,
                        stop_loss_price=?, last_update=?
                    WHERE stock_code=?
                """, (
                    round(current_price, 2),
                    market_value,
                    profit_ratio,
                    round(updated_highest_price, 2),
                    round(stop_loss_price, 2) if stop_loss_price else None,
                    datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                    stock_code
                ))

                self.memory_conn.commit()

            logger.debug(f"全量刷新 {stock_code}: 价格={current_price:.2f}, 最高价={updated_highest_price:.2f}, "
                        f"盈亏率={profit_ratio:.2f}%, 止损价={stop_loss_price:.2f}")

            return True

        except Exception as e:
            logger.error(f"刷新 {stock_code} 完整数据时出错: {str(e)}")
            # P0修复: rollback也需要锁保护
            with self.memory_conn_lock:
                self.memory_conn.rollback()
            return False

    def _calculate_highest_price_since_open(self, stock_code, open_date, current_price):
        """计算开仓以来的最高价 - 基于历史数据"""
        try:
            # 1. 从持仓记录获取当前最高价
            position = self.get_position(stock_code)
            current_highest = float(position.get('highest_price', current_price)) if position else current_price
            
            # 2. 在交易时间内，尝试获取当日高点
            if config.is_trade_time():
                latest_quote = self.data_manager.get_latest_data(stock_code)
                if latest_quote:
                    today_high = latest_quote.get('high', current_price)
                    if today_high and today_high > current_highest:
                        current_highest = float(today_high)
            
            # 3. 确保最高价不低于当前价
            final_highest = max(current_highest, current_price)
            
            return final_highest
            
        except Exception as e:
            logger.error(f"计算 {stock_code} 开仓以来最高价时出错: {str(e)}")
            return current_price

        
    def _mark_profit_breakout(self, stock_code, current_price):
        """标记已突破盈利阈值 - 修正版本"""
        try:
            # 更新内存数据库（P0修复: 添加锁保护）
            with self.memory_conn_lock:
                cursor = self.memory_conn.cursor()
                cursor.execute("""
                    UPDATE positions
                    SET profit_breakout_triggered = ?, breakout_highest_price = ?
                    WHERE stock_code = ?
                """, (True, current_price, stock_code))
                self.memory_conn.commit()

                if cursor.rowcount > 0:
                    logger.debug(f"{stock_code} 标记突破状态成功")
                    # BUG-1修复: 立即失效缓存，防止监控循环在10秒TTL内读到旧的
                    # profit_breakout_triggered=False，导致"首次突破"日志重复输出
                    self._invalidate_positions_cache(f"{stock_code} 标记突破状态")
                    return True
                else:
                    logger.warning(f"{stock_code} 标记突破状态失败，未找到记录")
                    return False

        except Exception as e:
            logger.error(f"标记 {stock_code} 突破状态失败: {str(e)}")
            return False

    def _reset_profit_breakout(self, stock_code, reason=""):
        """清除首次止盈突破状态，避免过期回撤信号跨日继续执行。"""
        try:
            with self.memory_conn_lock:
                cursor = self.memory_conn.cursor()
                cursor.execute("""
                    UPDATE positions
                    SET profit_breakout_triggered = ?, breakout_highest_price = ?
                    WHERE stock_code = ?
                """, (False, 0.0, stock_code))
                self.memory_conn.commit()

                if cursor.rowcount > 0:
                    self._invalidate_positions_cache(f"{stock_code} 清除突破状态")
                    reason_text = f"（原因: {reason}）" if reason else ""
                    logger.info(f"{stock_code} 首次止盈突破状态已清除{reason_text}")
                    return True

                logger.warning(f"{stock_code} 清除突破状态失败，未找到记录")
                return False

        except Exception as e:
            logger.error(f"清除 {stock_code} 突破状态失败: {str(e)}")
            return False

    def _get_initial_take_profit_min_valid_price(self, cost_price):
        """首次止盈回撤信号的最低有效价格，允许一个回撤阈值的行情采样滑点。"""
        try:
            cost_price = float(cost_price)
            if cost_price <= 0:
                return 0.0

            take_profit_ratio = getattr(config, 'INITIAL_TAKE_PROFIT_RATIO', 0.0)
            pullback_ratio = getattr(config, 'INITIAL_TAKE_PROFIT_PULLBACK_RATIO', 0.0)
            trigger_floor = cost_price * (1 + take_profit_ratio) * (1 - pullback_ratio)
            return trigger_floor * (1 - pullback_ratio)

        except (TypeError, ValueError) as e:
            logger.error(f"计算首次止盈最低有效价格失败: {e}")
            return 0.0

    def _update_breakout_highest_price(self, stock_code, new_highest_price):
        """更新突破后最高价 - 修正版本"""
        try:
            # 更新内存数据库（P0修复: 添加锁保护）
            with self.memory_conn_lock:
                cursor = self.memory_conn.cursor()
                cursor.execute("""
                    UPDATE positions
                    SET breakout_highest_price = ?
                    WHERE stock_code = ?
                """, (new_highest_price, stock_code))
                self.memory_conn.commit()
            
            if cursor.rowcount > 0:
                logger.debug(f"{stock_code} 更新突破后最高价成功: {new_highest_price:.2f}")
                return True
            else:
                logger.warning(f"{stock_code} 更新突破后最高价失败，未找到记录")
                return False
                    
        except Exception as e:
            logger.error(f"更新 {stock_code} 突破后最高价失败: {str(e)}")
            return False


    def initialize_all_positions_data(self):
        """
        初始化所有持仓数据 - 重新计算"买后最高"和"动态止损"
        复用现有逻辑，支持实盘和模拟交易
        """
        try:
            logger.info("开始初始化所有持仓数据...")
            
            # 1. 获取所有持仓（复用现有方法）
            positions = self.get_all_positions()
            if positions.empty:
                logger.info("没有持仓数据需要初始化")
                return {
                    'success': True, 
                    'message': '没有持仓数据需要初始化', 
                    'updated_count': 0
                }
            
            logger.info(f"找到 {len(positions)} 只股票需要初始化")
            
            refresh_count = 0
            error_count = 0
            
            # 2. 逐个更新每只股票（复用现有的刷新逻辑）
            for _, position in positions.iterrows():
                stock_code = position['stock_code']
                if stock_code is None:
                    continue
                    
                try:
                    # 直接使用现有的单股票刷新方法
                    success = self._refresh_single_position_full_data(stock_code, position)
                    if success:
                        refresh_count += 1
                        logger.debug(f"初始化 {stock_code} 成功")
                    else:
                        error_count += 1
                        logger.warning(f"初始化 {stock_code} 失败")
                        
                except Exception as e:
                    error_count += 1
                    logger.error(f"初始化 {stock_code} 时出错: {str(e)}")
                    continue
            
            # 3. 强制触发版本更新（复用现有机制）
            self._increment_data_version()
            
            # 4. 清理缓存
            self._invalidate_positions_cache("初始化全部持仓数据")
            
            success_message = f"持仓数据初始化完成！成功更新 {refresh_count} 只股票"
            if error_count > 0:
                success_message += f"，{error_count} 只股票处理失败"
            
            logger.info(success_message)
            
            return {
                'success': True,
                'message': success_message,
                'updated_count': refresh_count,
                'error_count': error_count
            }
            
        except Exception as e:
            logger.error(f"初始化持仓数据时发生错误: {str(e)}")
            return {
                'success': False,
                'message': f'初始化失败: {str(e)}',
                'updated_count': 0
            }

    def mark_profit_triggered(self, stock_code):
        """标记股票已触发首次止盈"""
        try:
            # P0修复: 添加锁保护
            with self.memory_conn_lock:
                cursor = self.memory_conn.cursor()
                cursor.execute("UPDATE positions SET profit_triggered = ? WHERE stock_code = ?", (True, stock_code))
                self.memory_conn.commit()
            logger.info(f"已标记 {stock_code} profit_triggered已标记为True")
            # BUG-1修复: 立即失效缓存，防止监控循环在10秒TTL内读到旧的
            # profit_triggered=False，导致止盈信号在已标记True后仍被重复生成
            self._invalidate_positions_cache(f"{stock_code} 标记首次止盈")
            return True
        except Exception as e:
            logger.error(f"标记 {stock_code} profit_triggered时出错: {str(e)}")
            # P0修复: rollback也需要锁保护
            with self.memory_conn_lock:
                self.memory_conn.rollback()
            return False

    def start_position_monitor_thread(self):
        """启动持仓监控线程"""
        
        if self.monitor_thread and self.monitor_thread.is_alive():
            logger.warning("持仓监控线程已在运行")
            return
            
        self.stop_flag = False
        self.monitor_thread = threading.Thread(target=self._position_monitor_loop)
        self.monitor_thread.daemon = True
        self.monitor_thread.start()
       
        logger.info("持仓监控线程已启动")
    
    def stop_position_monitor_thread(self):
        """停止持仓监控线程"""
        if self.monitor_thread and self.monitor_thread.is_alive():
            self.stop_flag = True
            self.monitor_thread.join(timeout=5)
            
            logger.info("持仓监控线程已停止")

    def get_all_positions_with_all_fields(self):
        """获取所有持仓的所有字段（包括内存数据库中的所有字段）"""
        try:
            # IPC 只读已校验的本地快照，盘后也要刷新可卖量和来源时间。
            if config.ENABLE_QMT_IPC_FALLBACK and not config.ENABLE_SIMULATION_MODE:
                self.get_all_positions()
            query = "SELECT * FROM positions"
            # P0修复: 添加锁保护防止并发访问导致 "Gaps in blk ref_locs" 错误
            with self.memory_conn_lock:
                df = pd.read_sql_query(query, self.memory_conn)
            
            # 批量获取所有股票的行情
            if not df.empty:
                stock_codes = df['stock_code'].tolist()
                all_latest_data = {}
                
                # 批量获取所有股票的最新行情（如果交易时间）
                # if config.is_trade_time():
                for stock_code in stock_codes:
                    latest_data = self.data_manager.get_latest_data(stock_code)
                    if latest_data:
                        all_latest_data[stock_code] = latest_data

                # 用最新行情价格实时更新 df 中的 current_price/market_value/profit_ratio
                # 修复：不再只针对 current_price=0 的情况，有行情就始终用最新价更新
                # 这样盘后/重启后第一次 Web 查询即可返回正确盈亏率，无需等待同步线程
                prices_changed = {}
                for stock_code, latest_data in all_latest_data.items():
                    fresh_price = latest_data.get('lastPrice', 0)
                    if fresh_price and fresh_price > 0:
                        row = df[df['stock_code'] == stock_code]
                        if not row.empty:
                            db_price = row.iloc[0].get('current_price')
                            db_price_val = float(db_price) if (db_price is not None and not pd.isna(db_price)) else 0

                            # 始终用最新价更新 df（直接影响本次 API 响应）
                            df.loc[df['stock_code'] == stock_code, 'current_price'] = fresh_price
                            vol = df.loc[df['stock_code'] == stock_code, 'volume']
                            if not vol.empty:
                                df.loc[df['stock_code'] == stock_code, 'market_value'] = fresh_price * float(vol.iloc[0])
                            cost = df.loc[df['stock_code'] == stock_code, 'cost_price']
                            if not cost.empty:
                                cost_val = float(cost.iloc[0])
                                if cost_val > 0:
                                    df.loc[df['stock_code'] == stock_code, 'profit_ratio'] = round(100 * (fresh_price - cost_val) / cost_val, 2)

                            # 当价格与内存 DB 不一致时写回内存 DB（持久化，避免下次查询仍拿到旧值）
                            if db_price_val == 0 or abs(fresh_price - db_price_val) > 0.001:
                                prices_changed[stock_code] = fresh_price
                                logger.debug(f"价格更新: {stock_code} {db_price_val:.2f} -> {fresh_price:.2f}")

                if prices_changed:
                    try:
                        with self.memory_conn_lock:
                            for stock_code, fresh_price in prices_changed.items():
                                self.memory_conn.execute(
                                    "UPDATE positions SET current_price=?, market_value=?*volume, "
                                    "profit_ratio=CASE WHEN cost_price>0 THEN 100.0*(?-cost_price)/cost_price ELSE 0 END "
                                    "WHERE stock_code=?",
                                    (fresh_price, fresh_price, fresh_price, stock_code))
                            self.memory_conn.commit()
                    except Exception as e:
                        logger.debug(f"内存DB价格写回失败: {e}")

                # 计算涨跌幅
                change_percentages = {}
                for stock_code in df['stock_code']:
                    latest_data = all_latest_data.get(stock_code)
                    if latest_data:
                        lastPrice = latest_data.get('lastPrice')
                        lastClose = latest_data.get('lastClose')
                        if lastPrice is not None and lastClose is not None and lastClose != 0:
                            change_percentage = round((lastPrice - lastClose) / lastClose * 100, 2)
                            change_percentages[stock_code] = change_percentage
                        else:
                            change_percentages[stock_code] = 0.0
                    else:
                        change_percentages[stock_code] = 0.0
                
                # 将涨跌幅添加到 DataFrame 中
                df['change_percentage'] = df['stock_code'].map(change_percentages)
            
            logger.debug(f"获取到 {len(df)} 条持仓记录（所有字段），并计算了涨跌幅")
            for index, row in df.iterrows():
                for key, value in self.get_position_restriction(row['stock_code'], row.to_dict()).items():
                    df.at[index, key] = value
            return df
        except Exception as e:
            logger.error(f"获取所有持仓信息（所有字段）时出错: {str(e)}")
            return pd.DataFrame()

    def get_pending_signals(self):
        """获取待处理的信号 - 增加时效性检查"""
        with self.signal_lock:
            current_time = datetime.now()
            valid_signals = {}
            
            for stock_code, signal_data in self.latest_signals.items():
                signal_timestamp = signal_data.get('timestamp', current_time)
                # 信号有效期5分钟
                if (current_time - signal_timestamp).total_seconds() < 300:
                    valid_signals[stock_code] = signal_data
                else:
                    logger.debug(f"{stock_code} 信号已过期，自动清除")
            
            # 更新有效信号
            self.latest_signals = valid_signals
            return dict(valid_signals)
    
    def mark_signal_processed(self, stock_code):
        """标记信号已处理 - 增加状态跟踪"""
        with self.signal_lock:
            if stock_code in self.latest_signals:
                signal_type = self.latest_signals[stock_code]['type']
                logger.info(f"{stock_code} {signal_type}信号已标记为已处理并清除")
                self.latest_signals.pop(stock_code, None)
            else:
                logger.debug(f"{stock_code} 信号已不存在，无需处理")

    def clear_all_signals(self, reason=""):
        """清除所有待处理信号"""
        with self.signal_lock:
            count = len(self.latest_signals)
            if count > 0:
                logger.warning(f"清除 {count} 个待处理信号{f'（原因: {reason}）' if reason else ''}: {list(self.latest_signals.keys())}")
                self.latest_signals.clear()

    def set_stop_profit_enabled(self, stock_code, enabled):
        """设置个股「动态止盈止损」开关（内存库 + SQLite 双写）。

        对齐 GridTradingManager.set_session_enabled 的开关操作范式：只更新单列，
        不触碰 update_position 核心路径。写入后自增数据版本触发前端刷新。

        返回 {'success': bool, 'error': str}。
        """
        if not stock_code:
            return {'success': False, 'error': '股票代码不能为空'}
        flag = 1 if enabled else 0
        try:
            # 内存库
            with self.memory_conn_lock:
                cursor = self.memory_conn.cursor()
                cursor.execute(
                    "UPDATE positions SET stop_profit_enabled=? WHERE stock_code=?",
                    (flag, stock_code))
                updated = cursor.rowcount
                self.memory_conn.commit()
            if updated == 0:
                return {'success': False, 'error': f'未找到{stock_code}的持仓'}

            # SQLite 持久化
            try:
                with self.sync_lock, settlement_db.write_transaction(self.conn) as writer:
                    writer.execute(
                        "UPDATE positions SET stop_profit_enabled=? WHERE stock_code=?",
                        (flag, stock_code))
            except Exception as e:
                logger.error(f"{stock_code} stop_profit_enabled 持久化到 SQLite 失败: {e}")

            self._increment_data_version()
            logger.info(f"{stock_code} 动态止盈止损开关已{'开启' if enabled else '关闭'}")
            return {'success': True, 'error': None}
        except Exception as e:
            logger.error(f"设置 {stock_code} stop_profit_enabled 失败: {e}")
            return {'success': False, 'error': str(e)}

    def _is_stop_profit_enabled(self, stock_code):
        """读取个股「动态止盈止损」开关（轻量单列查询）。

        缺列/缺行/异常一律返回 True（向后兼容：全局开关开启时默认每只股票都参与止盈止损）。
        供 _detect_and_enqueue_dynamic_signal 每 3 秒 × 每股调用，故只查单列，不走
        get_all_positions_with_all_fields 重路径。
        """
        try:
            with self.memory_conn_lock:
                cursor = self.memory_conn.cursor()
                cursor.execute(
                    "SELECT stop_profit_enabled FROM positions WHERE stock_code=?",
                    (stock_code,))
                row = cursor.fetchone()
            if row is None or row[0] is None:
                return True
            return bool(row[0])
        except Exception as e:
            logger.debug(f"{stock_code} 读取 stop_profit_enabled 失败，默认视为开启: {e}")
            return True

    def _should_keep_alive_signal_unlocked(self, stock_code):
        """
        判断已入队的动态信号是否应在「本轮未检测到信号」时保留。

        调用方必须已持有 self.signal_lock。

        仅保留同时满足以下条件的信号：
          1. 保活开关开启
          2. 已存在待消费的动态信号（grid_ 前缀的网格信号不归本函数管）
          3. 信号年龄在 DYNAMIC_SIGNAL_KEEPALIVE_SECONDS 窗口内

        窗口外返回 False，让调用方按原逻辑删除，避免过期信号长期滞留。
        """
        if not getattr(config, 'ENABLE_DYNAMIC_SIGNAL_KEEPALIVE', True):
            return False
        existing = self.latest_signals.get(stock_code)
        if not existing:
            return False
        if str(existing.get('type', '')).startswith('grid_'):
            return False
        keepalive = getattr(config, 'DYNAMIC_SIGNAL_KEEPALIVE_SECONDS', 90)
        if not keepalive or keepalive <= 0:
            return False
        timestamp = existing.get('timestamp')
        if not isinstance(timestamp, datetime):
            return False
        age = (datetime.now() - timestamp).total_seconds()
        return 0 <= age <= keepalive

    def _detect_and_enqueue_dynamic_signal(self, stock_code, current_price):
        """检测动态止盈止损信号并写入 latest_signals（含开关门控）。

        仅在「检测开关 ENABLE_DYNAMIC_STOP_PROFIT」与「自动执行开关 ENABLE_AUTO_TRADING」
        同时开启时才检测并入队；二者任一关闭时该信号永远不会被执行，若仍持续检测会形成
        detect(监控) → 策略"自动交易已关闭"清除 → detect 的循环，每 3 秒在日志刷屏
        （曾出现账户级 take_profit_full 一天刷屏近 2 万行）。

        网格信号走独立分支(ENABLE_GRID_TRADING)，不受此门控影响；因此清理残留信号时
        仅清理非 grid_ 前缀的动态信号。

        返回入队的 signal_type（未入队时返回 None），便于单元测试断言。
        """
        if config.ENABLE_DYNAMIC_STOP_PROFIT and config.ENABLE_AUTO_TRADING:
            # 个股级开关：全局开启时仍允许对单只股票单独暂停动态止盈止损。
            # 关闭的个股走下方清理分支，避免残留信号被策略线程反复读取。
            if not self._is_stop_profit_enabled(stock_code):
                with self.signal_lock:
                    stale = self.latest_signals.get(stock_code)
                    if stale and not str(stale.get('type', '')).startswith('grid_'):
                        self.latest_signals.pop(stock_code, None)
                return None

            if self._has_tracked_pending_order(stock_code):
                with self.signal_lock:
                    self.latest_signals.pop(stock_code, None)
                logger.debug(f"{stock_code} 存在跟踪中的委托单，跳过动态止盈止损信号入队")
                return None

            signal_type, signal_info = self.check_trading_signals(stock_code, current_price)
            position = self.get_position(stock_code)
            if isinstance(position, dict):
                self._notify_position_restriction(stock_code, position, signal_type == 'stop_loss')
            if signal_type and signal_info.get('volume') == 0:
                with self.signal_lock:
                    stale = self.latest_signals.get(stock_code)
                    if stale and not str(stale.get('type', '')).startswith('grid_'):
                        self.latest_signals.pop(stock_code, None)
                return None
            with self.signal_lock:
                if signal_type:
                    previous = self.latest_signals.get(stock_code)
                    self.latest_signals[stock_code] = {
                        'type': signal_type,
                        'info': signal_info,
                        'timestamp': datetime.now()
                    }
                    if not previous or previous.get('type') != signal_type:
                        logger.info(f"🔔 {stock_code} 检测到信号: {signal_type},等待策略处理")
                elif self._should_keep_alive_signal_unlocked(stock_code):
                    # 本轮未检测到信号，但已有信号尚未被策略线程消费且仍在保活窗口内：
                    # 保留而非删除。首次止盈等"跨过即触发"的瞬时信号，价格回踩一次就会
                    # 让本轮返回 None，若直接删除，该信号在策略线程取走前就永久消失。
                    logger.debug(f"{stock_code} 本轮无信号，但已入队信号在保活窗口内，保留待消费")
                else:
                    self.latest_signals.pop(stock_code, None)
            return signal_type

        # 自动止盈止损未启用：清理可能残留的动态信号（不触碰网格信号），
        # 避免策略线程反复读取并打印"自动交易已关闭"。
        with self.signal_lock:
            stale = self.latest_signals.get(stock_code)
            if stale and not str(stale.get('type', '')).startswith('grid_'):
                self.latest_signals.pop(stock_code, None)
        return None

    def _position_monitor_loop(self):
        """持仓监控循环 - 鲁棒性优化版本,支持无人值守运行"""
        logger.info("🚀 持仓监控循环已启动")

        # 线程异常监控（智能告警机制）
        loop_count = 0
        last_loop_time = time.time()
        consecutive_errors = 0  # 连续错误计数
        last_gap_warning_time = 0  # 最后一次GAP告警时间(去重机制)
        max_gap = 0  # 最大空档时间记录
        gap_count = 0  # 空档次数统计

        while not self.stop_flag:
            try:
                loop_start = time.time()
                loop_count += 1

                # ⭐ 关键优化1: 非交易时段立即跳过,避免无效API调用
                if not config.is_trade_time():
                    # ── 非交易时段 QMT 连接健康检查（24/7，不受交易时段限制）──────────────────
                    # 即使非交易时段，也必须保持对 QMT 断连的感知和重连能力，
                    # 否则用户在 18:xx 测试时永远观察不到重连效果。
                    if not config.ENABLE_SIMULATION_MODE and not getattr(config, 'ENABLE_XTQUANT_MANAGER', False):
                        # 🔧 Fix: 盘前同步可能将 xt_trader 置 None 但不触发 on_disconnected 回调
                        # 此处主动检测 xt_trader 与 qmt_connected 是否一致，确保监控线程能感知断连
                        if (self.qmt_connected and
                                self.qmt_trader is not None and
                                hasattr(self.qmt_trader, 'xt_trader') and
                                (self.qmt_trader.xt_trader is None or self.qmt_trader.xt_trader == '')):
                            logger.warning(
                                '[MONITOR][非交易时段] 检测到 xt_trader=None 但 qmt_connected=True，'
                                '可能是盘前同步connect()失败导致，强制标记断连'
                            )
                            self.qmt_connected = False
                        if config.ENABLE_QMT_IPC_FALLBACK and not self.qmt_connected and self._probe_qmt_recovered():
                            self.qmt_connected = True
                            self.last_position_update_time = 0
                            logger.info('[MONITOR] IPC 源数据已恢复，结束等待')
                        qmt_ok = self.qmt_connected
                        logger.debug(
                            f'[MONITOR][非交易时段][loop#{loop_count}] '
                            f'qmt_connected={qmt_ok}, consecutive_errors={consecutive_errors}, '
                            f'is_trade_time=False'
                        )
                        if not qmt_ok:
                            consecutive_errors += 1
                            # 检查是否在重连冷却期内，减少警告噪音
                            cooldown = self._qmt_reconnect_interval()
                            in_cooldown = (time.time() - self._last_reconnect_time) < cooldown

                            if (consecutive_errors >= getattr(config, 'QMT_RECONNECT_ON_ERRORS', 3)
                                    and not in_cooldown):
                                # 达到阈值且冷却已结束时，报告本次重连尝试
                                (logger.debug if config.ENABLE_QMT_IPC_FALLBACK else logger.error)(
                                    f'❌ [MONITOR][非交易时段] 连续 {consecutive_errors} 次断连，触发重连'
                                )
                                self._attempt_qmt_reconnect()
                                consecutive_errors = 0
                            elif not in_cooldown:
                                # 非冷却期：输出WARNING提醒用户
                                (logger.debug if config.ENABLE_QMT_IPC_FALLBACK else logger.warning)(
                                    f'[MONITOR][非交易时段] QMT 已断连，累计 {consecutive_errors}/'
                                    f'{getattr(config, "QMT_RECONNECT_ON_ERRORS", 3)} 次，将尝试重连'
                                )
                            # 冷却期内：仅累计错误，不输出警告（避免日志刷屏）
                        else:
                            if consecutive_errors > 0:
                                logger.info(
                                    f'[MONITOR][非交易时段] QMT 已恢复，重置错误计数 {consecutive_errors}->0'
                                )
                            consecutive_errors = 0
                    # ─────────────────────────────────────────────────────────────────────────
                    # QMT 断连时的休眠策略优化
                    if not config.ENABLE_SIMULATION_MODE and not self.qmt_connected:
                        # 检查是否在重连冷却期内
                        cooldown = self._qmt_reconnect_interval()
                        time_since_last_reconnect = time.time() - self._last_reconnect_time

                        if time_since_last_reconnect < cooldown:
                            # 冷却期内：使用较长间隔，减少日志噪音
                            sleep_sec = (config.QMT_IPC_HEALTH_PROBE_INTERVAL_SECONDS
                                         if config.ENABLE_QMT_IPC_FALLBACK else
                                         min(60, config.MONITOR_NON_TRADE_SLEEP))
                            logger.debug(
                                f"非交易时间(第{loop_count}次循环), QMT断连冷却中"
                                f"(剩余{int(cooldown - time_since_last_reconnect)}秒), 休眠{sleep_sec}秒"
                            )
                        else:
                            # 非冷却期：缩短休眠，让重连检测更及时
                            sleep_sec = config.QMT_IPC_HEALTH_PROBE_INTERVAL_SECONDS if config.ENABLE_QMT_IPC_FALLBACK else 10
                            logger.debug(f"非交易时间(第{loop_count}次循环), QMT断连, 休眠{sleep_sec}秒")
                    else:
                        sleep_sec = config.MONITOR_NON_TRADE_SLEEP
                        logger.debug(f"非交易时间(第{loop_count}次循环), 休眠{sleep_sec}秒")
                    time.sleep(sleep_sec)
                    last_loop_time = time.time()
                    continue

                # 检测循环间隔异常(仅交易时段)
                gap = loop_start - last_loop_time
                if gap > 10:
                    gap_count += 1
                    if gap > max_gap:
                        max_gap = gap

                    # 去重机制：60秒内只告警一次
                    if loop_start - last_gap_warning_time > 60:
                        logger.warning(
                            f"⚠ [MONITOR_GAP] 监控线程空档 {gap:.1f}秒"
                            f"（累计{gap_count}次,最大{max_gap:.1f}秒,已执行{loop_count}次循环）"
                        )
                        last_gap_warning_time = loop_start

                    # 严重阻塞(>60秒)触发ERROR级别告警
                    if gap > 60:
                        logger.error(f"❌ [MONITOR_CRITICAL] 严重阻塞 {gap:.1f}秒！")

                # ⭐ 关键优化2: 更新最高价使用短超时,失败不阻塞
                if time.time() - self.last_update_highest_time >= self.update_highest_interval:
                    try:
                        timeout = config.MONITOR_CALL_TIMEOUT
                        run_with_timeout(self.update_all_positions_highest_price, timeout)
                    except concurrent.futures.TimeoutError:
                        logger.warning(f"[MONITOR_TIMEOUT] 更新最高价超时({timeout}秒),跳过")
                        # 不阻塞,继续执行
                    except Exception as e:
                        logger.error(f"[MONITOR_ERROR] 更新最高价异常: {e}")
                        # 同样不阻塞
                    finally:
                        # 无论成功与否都记录时间，避免频繁阻塞
                        self.last_update_highest_time = time.time()

                # ⭐ 关键优化3: 获取持仓使用短超时
                try:
                    timeout = config.MONITOR_CALL_TIMEOUT
                    positions_df = run_with_timeout(self.get_all_positions, timeout)

                    if not config.ENABLE_SIMULATION_MODE and not self.qmt_connected:
                        # 断连回调可触发保护，缓存读取成功不代表恢复。
                        # get_all_positions() 内部吞掉了 qmt_trader.position() 的异常，
                        # 返回的是旧缓存数据——不能视为真实成功，也不能将 qmt_connected 翻回 True。
                        #
                        # 但 QMT 可能已自行恢复（进程被杀后自动重启等）。此时若不主动探测，
                        # 会一直按断连计数并触发一次本可避免的完整 stop/connect 重连——而 stop()
                        # 每次都有卡死风险（旧 trader 残留）。因此先用 ping 主动确认：
                        # ping 是真实的 query_stock_asset 探针，返回 True 说明 QMT 确已应答。
                        # 注意不能用"持仓为空"当作恢复依据——position() 在断连时同样返回空
                        # DataFrame，与"真的没有持仓"无法区分。
                        if self._probe_qmt_recovered():
                            self.qmt_connected = True
                            consecutive_errors = 0
                            self.last_position_update_time = 0  # 强制下轮拉真实持仓
                            logger.info('[MONITOR] 探测到 QMT 已自行恢复，标记连接正常（免去一次冗余重连）')
                        else:
                            consecutive_errors += 1
                            log_throttled(
                                logger, logging.WARNING, 'qmt_disconnected_cache',
                                f'[MONITOR] QMT 已断连，缓存数据不计为成功'
                                f'（{consecutive_errors}/{getattr(config, "QMT_RECONNECT_ON_ERRORS", 3)}）'
                            )
                            in_cooldown = (time.time() - self._last_reconnect_time) < self._qmt_reconnect_interval()
                            if (consecutive_errors >= getattr(config, 'QMT_RECONNECT_ON_ERRORS', 3)
                                    and not in_cooldown):
                                (logger.debug if config.ENABLE_QMT_IPC_FALLBACK else logger.error)(
                                    f'❌ [MONITOR_CRITICAL] 连续{consecutive_errors}次QMT断连，触发重连'
                                )
                                self._attempt_qmt_reconnect()
                            time.sleep(config.QMT_IPC_HEALTH_PROBE_INTERVAL_SECONDS if config.ENABLE_QMT_IPC_FALLBACK else 5)
                            last_loop_time = time.time()
                            continue

                    # QMT 连通（或模拟模式）：重置错误计数，不在此处写 qmt_connected
                    # qmt_connected=True 由 _attempt_qmt_reconnect() 在重连成功后设置
                    consecutive_errors = 0
                    reset_log_throttle('qmt_disconnected_cache')
                except concurrent.futures.TimeoutError:
                    consecutive_errors += 1
                    logger.warning(f"[MONITOR_TIMEOUT] 获取持仓超时,连续{consecutive_errors}次")
                    if consecutive_errors >= getattr(config, 'QMT_RECONNECT_ON_ERRORS', 3):
                        logger.error(f"❌ [MONITOR_CRITICAL] 连续{consecutive_errors}次超时，标记断连并尝试重连")
                        self.qmt_connected = False
                        self._attempt_qmt_reconnect()
                    time.sleep(5)
                    last_loop_time = time.time()
                    continue
                except Exception as e:
                    consecutive_errors += 1
                    logger.error(f"[MONITOR_ERROR] 获取持仓失败: {e}")
                    if consecutive_errors >= getattr(config, 'QMT_RECONNECT_ON_ERRORS', 3):
                        logger.error(f"❌ [MONITOR_CRITICAL] 连续{consecutive_errors}次失败，标记断连并尝试重连")
                        self.qmt_connected = False
                        self._attempt_qmt_reconnect()
                    time.sleep(5)
                    last_loop_time = time.time()
                    continue

                if (
                        getattr(self.qmt_trader, 'position_snapshot_valid', None) is False):
                    log_throttled(logger, logging.WARNING, 'ipc_position_unavailable',
                                  '[IPC] 持仓来源不可用，保留缓存并等待新快照')
                    self.check_pending_orders_timeout()
                    time.sleep(config.MONITOR_LOOP_INTERVAL)
                    last_loop_time = time.time()
                    continue

                # 估值任务单独处理异常，不能触发断连、重连或跳过后续交易流程。
                try:
                    run_with_timeout(self._monitor_total_asset_consistency, timeout)
                except concurrent.futures.TimeoutError:
                    log_throttled(logger, logging.WARNING, 'asset_consistency_unavailable',
                                  f'[ASSET_CONSISTENCY] 总资产核对超时({timeout}秒)，仅告警')
                except Exception as exc:
                    log_throttled(logger, logging.WARNING, 'asset_consistency_unavailable',
                                  f'[ASSET_CONSISTENCY] 总资产核对异常: {exc}，仅告警')

                # 成交流水对账兜底：放在信号检测之前，补回的流水先于下一轮策略判断落地
                self._maybe_reconcile_missing_trades(positions_df)

                # 网格会话巡检：必须放在 positions_df.empty 之前。下面的信号检测按持仓
                # 列表遍历，已清仓股票的会话永远轮不到，到期/清仓退出会一直触发不了。
                if self.grid_manager and config.ENABLE_GRID_TRADING:
                    try:
                        self.grid_manager.sweep_stale_sessions()
                    except Exception as e:
                        logger.error(f"[网格] 会话巡检异常: {e}")

                # 委托单超时检查必须与持仓列表解耦：清仓后 positions_df 为空会走下方
                # continue，若把检查留在循环尾部，清仓那一刻挂出的委托（典型就是触发
                # 本次清仓的止损单）将永不被撤单/确认，成交流水随之丢失。
                self.check_pending_orders_timeout()

                if positions_df.empty:
                    logger.debug("当前没有持仓，无需监控")
                    time.sleep(60)
                    last_loop_time = time.time()
                    continue

                # 处理所有持仓
                for _, position_row in positions_df.iterrows():
                    stock_code = position_row['stock_code']

                    # 🔑 优化: 一次性获取行情数据,避免重复调用API
                    try:
                        latest_quote = self.data_manager.get_latest_data(stock_code)
                        if not latest_quote:
                            if config.ENABLE_QMT_IPC_FALLBACK:
                                try:
                                    reader = getattr(getattr(self.data_manager, "xt", None), "get_quote_status", None)
                                    diagnostic = reader(stock_code) if callable(reader) else {}
                                except Exception as exc:
                                    diagnostic = dict(reason="diagnostic_unavailable",
                                                      message="行情不可用且诊断读取失败", detail=str(exc))
                                diagnostic = diagnostic if isinstance(diagnostic, dict) else {}
                                reason = diagnostic.get('reason', 'unavailable')
                                in_transition_grace = (
                                    reason == 'quote_expired'
                                    and getattr(config, 'is_session_transition_grace_period', lambda: False)()
                                )
                                # 文件本身新鲜、仅单股源时间静默（冷门股常态，价格未变则源时间不推进）：
                                # 仍严格跳过信号检测，但降为 DEBUG，避免每分钟级 WARNING 刷屏；
                                # 通道级/快照不可用等真实故障保持 WARNING。
                                single_stock_silence = (
                                    reason == 'quote_expired'
                                    and bool(diagnostic.get('exported_at'))
                                )
                                quiet = in_transition_grace or single_stock_silence
                                if in_transition_grace:
                                    notice_key = f"ipc_quote_transition_grace:{stock_code}"
                                elif single_stock_silence:
                                    notice_key = f"ipc_quote_stale:{stock_code}"
                                else:
                                    notice_key = f"ipc_quote_unavailable:{stock_code}"
                                log_throttled(
                                    logger,
                                    logging.DEBUG if quiet else logging.WARNING,
                                    notice_key,
                                    f"[IPC_QUOTE] {stock_code} {diagnostic.get('message', '行情不可用')}，跳过信号检测 "
                                    f"(reason={reason}, "
                                    f"quote_time={diagnostic.get('quote_asof')}, age={diagnostic.get('quote_age_seconds')}, "
                                    f"max_age={diagnostic.get('max_age_seconds')}, exported_at={diagnostic.get('exported_at')}, "
                                    f"detail={diagnostic.get('detail', '')})")
                            else:
                                logger.warning(f"{stock_code} 获取行情失败,跳过本次检查")
                            continue
                        reset_log_throttle(f"ipc_quote_unavailable:{stock_code}")
                        reset_log_throttle(f"ipc_quote_transition_grace:{stock_code}")
                        reset_log_throttle(f"ipc_quote_stale:{stock_code}")

                        current_price = float(latest_quote.get('lastPrice', 0))
                        if current_price <= 0:
                            logger.warning(f"{stock_code} 价格无效: {current_price:.2f},跳过本次检查")
                            continue
                        if not self.data_manager.is_quote_tradable(stock_code, latest_quote):
                            continuous = config.is_continuous_trade_time()
                            warming_up = (latest_quote.get('_source') == 'QMT_IPC' and
                                          latest_quote.get('_tradable') is True and
                                          latest_quote.get('_health_score') is None)
                            reason = ("行情健康评分预热，暂缓交易" if warming_up else
                                      "行情不可用于交易" if continuous else "非连续竞价时段，仅保留参考行情")
                            notice_key = (f"market_quote_warming:{stock_code}" if warming_up else
                                          f"market_quote_untradable:{stock_code}:{continuous}")
                            log_throttled(
                                logger, logging.WARNING if continuous and not warming_up else logging.DEBUG,
                                notice_key,
                                f"[MARKET_HEALTH] {stock_code} {reason}，跳过信号检测 "
                                f"(source={latest_quote.get('_source')}, "
                                f"score={latest_quote.get('_health_score')}, "
                                f"tradable={latest_quote.get('_tradable')}, "
                                f"quote_time={latest_quote.get('time') or latest_quote.get('timetag')})"
                            )
                            continue
                        reset_log_throttle(f"market_quote_untradable:{stock_code}:True")
                        reset_log_throttle(f"market_quote_untradable:{stock_code}:False")
                        reset_log_throttle(f"market_quote_warming:{stock_code}")
                    except Exception as e:
                        logger.error(f"{stock_code} 获取行情异常: {e}")
                        continue

                    global_monitor_enabled = config.is_global_monitor_enabled()
                    if not global_monitor_enabled:
                        with self.signal_lock:
                            self.latest_signals.pop(stock_code, None)
                        logger.debug(f"[MONITOR_CALL] 全局自动操作总开关关闭，跳过 {stock_code} 自动策略检测")
                    else:
                        # 调试日志
                        logger.debug(f"[MONITOR_CALL] 开始检查 {stock_code} 的交易信号 (价格: {current_price:.2f})")

                        # 动态止盈止损信号检测与入队（含开关门控，见方法内注释）。
                        self._detect_and_enqueue_dynamic_signal(stock_code, current_price)

                        # 网格交易独立检测并直接执行，不进入 latest_signals/strategy 动态止盈链路。
                        if (self.grid_manager and config.ENABLE_GRID_TRADING
                                and not self._has_tracked_pending_order(stock_code)):
                            try:
                                grid_signal = self.grid_manager.check_grid_signals(stock_code, current_price)
                                if grid_signal:
                                    grid_signal_type = f"grid_{grid_signal['signal_type'].lower()}"
                                    logger.info(f"[网格] {stock_code} 检测到网格信号: {grid_signal_type}")
                                    success = self.grid_manager.execute_grid_trade(grid_signal)
                                    if success:
                                        logger.info(f"[网格] {stock_code} 网格交易执行成功: {grid_signal_type}")
                                    elif not grid_signal.get('execution_blocked'):
                                        logger.warning(f"[网格] {stock_code} 网格交易执行失败: {grid_signal_type}")
                            except Exception as e:
                                logger.error(f"[网格] {stock_code} 网格信号检测/执行异常: {e}")

                    # 更新最高价（如果当前价格更高,使用已获取的价格）
                    try:
                        highest_price = float(position_row.get('highest_price', 0))

                        if current_price > highest_price:
                            new_highest_price = current_price
                            new_stop_loss_price = self.calculate_stop_loss_price(
                                float(position_row.get('cost_price', 0)),
                                new_highest_price,
                                bool(position_row.get('profit_triggered', False))
                            )
                            self.update_position(
                                stock_code=stock_code,
                                volume=int(position_row.get('volume', 0)),
                                cost_price=float(position_row.get('cost_price', 0)),
                                highest_price=new_highest_price,
                                profit_triggered=bool(position_row.get('profit_triggered', False)),
                                open_date=position_row.get('open_date'),
                                stop_loss_price=new_stop_loss_price
                            )
                    except (TypeError, ValueError) as e:
                        logger.error(f"更新最高价时类型转换错误 - {stock_code}: {e}")

                # 记录本次循环耗时（只在异常时告警）
                loop_end = time.time()
                loop_duration = loop_end - loop_start
                if loop_duration > 7:  # 循环超过7秒告警
                    logger.warning(f"⚠ [MONITOR_SLOW] 耗时 {loop_duration:.2f}秒（超7秒），"
                                 f"已处理{len(positions_df)}只股票")
                last_loop_time = loop_end

                # 等待下一次监控
                time.sleep(config.MONITOR_LOOP_INTERVAL)

            except Exception as e:
                logger.error(f"🚨 [MONITOR_FATAL] 持仓监控循环出错: {str(e)}", exc_info=True)
                time.sleep(60)  # 出错后等待一分钟再继续

    # ========== 委托单超时管理功能 ==========

    def _on_trade_callback(self, trade):
        """
        QMT成交回报回调：逐笔记账，累计全部成交后才移除委托跟踪，
        部分成交继续保留超时管理和同股防重保护。
        同时立即同步 profit_triggered 到 SQLite（P1修复）。
        """
        try:
            order_id = self._field_any(trade, ['order_id', 'm_strOrderID', '订单编号'])
            stock_code = self._field_any(trade, ['stock_code', 'm_strInstrumentID', '证券代码'])
            stock_code_short = self._base_stock_code(stock_code)

            handled_by_pending = self._confirm_filled_order(
                stock_code_short,
                order_id,
                "成交回报",
                trade=trade
            )

            # 网格实盘委托只在成交回报到达后确认落账
            grid_handled = False
            grid_manager = getattr(self, 'grid_manager', None)
            if getattr(config, 'ENABLE_GRID_TRADING', False) and grid_manager:
                try:
                    grid_handled = bool(grid_manager.handle_deal_callback(trade))
                except Exception as grid_err:
                    logger.warning(f"[网格] 成交回调确认网格委托失败: {grid_err}")

            if not handled_by_pending and not grid_handled and stock_code_short:
                if self._has_tracked_pending_order(stock_code_short):
                    logger.warning(
                        f"[外部成交] {stock_code_short} 委托号={order_id} 未匹配本机委托，"
                        "但同股仍有待确认委托，跳过自动补账"
                    )
                else:
                    self._record_external_trade_after_callback(stock_code_short, order_id, trade)
        except Exception as e:
            logger.error(f"_on_trade_callback 处理异常: {e}")

    def _on_order_callback(self, order):
        """QMT委托状态回调：将撤单、废单等终态转发给网格管理器。"""
        try:
            order_status = getattr(order, 'order_status', None)
            stock_code = str(getattr(order, 'stock_code', '') or '')[:6]
            order_id = self._field_any(
                order,
                ['order_id', 'm_strOrderID', '订单编号', 'order_sysid', 'm_strOrderSysID', '系统订单号']
            )
            self._update_pending_order_broker_volume(stock_code, order_id, order)
            if stock_code and order_status in (53, 54):
                self._confirm_canceled_order(stock_code, order_id, "撤单回报", defer_reorder=True)
            elif stock_code and order_status == 57:
                self._confirm_rejected_order(stock_code, order_id, "废单回报", defer_reorder=True)

            if stock_code and order_status not in [48, 49, 50, 51, 52, 55]:
                self._request_immediate_position_refresh(stock_code, f"委托终态({order_status})")

            grid_manager = getattr(self, 'grid_manager', None)
            if getattr(config, 'ENABLE_GRID_TRADING', False) and grid_manager:
                grid_manager.handle_order_callback(order, defer_reorder=True)
        except Exception as e:
            logger.warning(f"[网格] 委托状态回调处理失败: {e}")

    def _sync_profit_triggered_to_sqlite(self, stock_code):
        """P1修复: 立即将内存中的profit_triggered=True同步到SQLite，不等待定时同步"""
        conn = None
        try:
            import sqlite3 as _sqlite3
            conn = _sqlite3.connect(config.DB_PATH)
            conn.row_factory = _sqlite3.Row
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE positions SET profit_triggered=1, last_update=? WHERE stock_code=?",
                (datetime.now().strftime('%Y-%m-%d %H:%M:%S'), stock_code)
            )
            conn.commit()
            logger.info(f"[P1修复] {stock_code} profit_triggered=True 已立即同步到SQLite")
        except Exception as e:
            logger.error(f"_sync_profit_triggered_to_sqlite 失败: {e}")
        finally:
            # 见 get_position 中同类修复：异常 traceback 会拖住连接，
            # 不显式关闭会导致写事务泄漏并永久持有 RESERVED 锁。
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    def track_order(self, stock_code, order_id, signal_type, signal_info):
        """
        跟踪新提交的委托单

        参数:
        stock_code (str): 股票代码
        order_id (str): 委托单ID
        signal_type (str): 信号类型
        signal_info (dict): 信号详细信息
        """
        try:
            stock_code = self._base_stock_code(stock_code)
            if not stock_code:
                logger.error("跟踪委托单失败: 股票代码为空")
                return
            with self.pending_orders_lock:
                self.pending_orders[stock_code] = {
                    'order_id': order_id,
                    'submit_time': datetime.now(),
                    'signal_type': signal_type,
                    'signal_info': signal_info,
                    'stock_code': stock_code,
                    'status': 'submitted'
                }
                logger.info(f"📋 开始跟踪委托单: {stock_code} {signal_type} 委托号={order_id}")
        except Exception as e:
            logger.error(f"跟踪委托单失败: {str(e)}")

    def _has_tracked_pending_order(self, stock_code):
        """检查本地 pending_orders 是否已有同一股票的在途委托。"""
        try:
            stock_code_base = str(stock_code).split('.')[0]
            with self.pending_orders_lock:
                for key, info in self.pending_orders.items():
                    tracked_code = info.get('stock_code') if isinstance(info, dict) else key
                    tracked_base = str(tracked_code).split('.')[0]
                    key_base = str(key).split('.')[0]
                    if stock_code_base in (tracked_base, key_base):
                        return True
            return False
        except Exception as e:
            logger.warning(f"检查本地跟踪委托失败，保守视为存在委托: {e}")
            return True

    def _base_stock_code(self, stock_code):
        return str(stock_code or '').split('.')[0][:6]

    def _iter_query_records(self, records):
        if records is None:
            return []
        if hasattr(records, 'empty') and hasattr(records, 'to_dict'):
            if records.empty:
                return []
            return records.to_dict('records')
        if isinstance(records, dict):
            return [records]
        return list(records)

    def _field_any(self, record, names, default=None):
        if record is None:
            return default
        for name in names:
            if isinstance(record, dict) and name in record:
                return record.get(name)
            if hasattr(record, name):
                return getattr(record, name)
            try:
                return record[name]
            except Exception:
                pass
        return default

    def _same_order_id(self, left, right):
        if left is None or right is None:
            return False
        return str(left).strip() == str(right).strip()

    def _find_pending_order_key_locked(self, stock_code, order_id):
        if order_id is None or not str(order_id).strip():
            return None
        stock_code_base = self._base_stock_code(stock_code)
        for key, info in self.pending_orders.items():
            if not isinstance(info, dict):
                continue
            tracked_id = info.get('order_id')
            tracked_code = self._base_stock_code(info.get('stock_code') or key)
            if stock_code_base and tracked_code != stock_code_base:
                continue
            if self._same_order_id(tracked_id, order_id):
                return key
        return None

    def _update_pending_order_broker_volume(self, stock_code, order_id, order):
        """保存券商累计成交量，供撤单后扣除已成交部分，回调内不查询券商。"""
        if not hasattr(self, 'pending_orders_lock'):
            return
        try:
            volume = int(self._field_any(
                order, ['traded_volume', 'm_nVolumeTraded', '成交数量']))
        except (TypeError, ValueError, OverflowError):
            return
        if volume < 0:
            return
        with self.pending_orders_lock:
            key = self._find_pending_order_key_locked(stock_code, order_id)
            if key:
                pending = self.pending_orders[key]
                pending['broker_filled_volume'] = max(
                    pending.get('broker_filled_volume', 0), volume)

    def _record_trade_after_confirmation(self, order_id, order_info, trade=None):
        """成交确认后补写 trade_records；模拟模式跳过，避免测试/模拟盘误触发实盘流水。"""
        if getattr(config, 'ENABLE_SIMULATION_MODE', False):
            return False
        try:
            from trading_executor import get_trading_executor
            trading_executor = get_trading_executor()
            return trading_executor.confirm_live_order_filled(
                order_id,
                fallback_order_info=order_info,
                deal_info=trade
            )
        except Exception as e:
            logger.warning(f"成交确认后写交易流水失败（不影响pending清理）: 委托号={order_id}, error={e}")
            return False

    def _record_external_trade_after_callback(self, stock_code, order_id, trade):
        """补写未匹配本机待确认委托的 QMT 成交流水。

        注意 order_info 里的 'external' 只是兜底值：真正落库的策略优先取下单时的
        委托缓存，手动买入等本机委托仍会记为原策略（如 M_real）。
        """
        order_info = {
            'stock_code': stock_code,
            'strategy': 'external',
            'signal_type': 'external'
        }
        recorded = self._record_trade_after_confirmation(order_id, order_info, trade=trade)
        if recorded:
            logger.debug(
                f"[外部成交] 已确认交易流水: {stock_code} 委托号={order_id}"
                f"（未匹配本机待确认委托；落库策略以下单缓存为准，缺失时才记为 external）"
            )
        self.last_position_update_time = 0
        logger.debug(f"[外部成交] {stock_code} 已标记下轮监控强制同步持仓")
        return recorded

    def _pause_grid_after_full_exit(self, stock_code, reason):
        """全仓止盈/止损成交后，按配置暂停该股票的网格会话。

        只翻转 grid_trading_sessions.enabled，不修改任何网格配置
        (中心价/档位/投入上限/有效期)，便于人工复核后原样恢复。
        """
        if not getattr(config, 'ENABLE_PAUSE_GRID_AFTER_TAKE_PROFIT_FULL', True):
            return

        grid_manager = getattr(self, 'grid_manager', None)
        if not grid_manager or not hasattr(grid_manager, 'pause_session_by_stock'):
            return

        try:
            result = grid_manager.pause_session_by_stock(
                stock_code,
                reason=reason
            ) or {}
            if result.get('paused'):
                logger.info(
                    f"[网格] {stock_code} {reason} 可卖部分已成交，已暂停该股网格会话，剩余持仓以券商同步为准 "
                    f"(session_id={result.get('session_id')})"
                )
        except Exception as e:
            logger.warning(f"[网格] {stock_code} {reason} 成交后暂停网格会话失败: {e}")

    def _confirm_filled_order(self, stock_code, order_id, source, trade=None, order_info=None):
        """逐笔记账；累计全成或查询确认全成后，才清跟踪并更新策略状态。"""
        stock_code_base = self._base_stock_code(stock_code)
        pending_snapshot = dict(order_info or {})
        matched_key = None
        fully_filled = trade is None

        with self.pending_orders_lock:
            matched_key = self._find_pending_order_key_locked(stock_code_base, order_id)
            if matched_key:
                pending = self.pending_orders[matched_key]
                if trade is not None:
                    deal_id = str(self._field_any(
                        trade, ['traded_id', 'm_strTradeID', '成交编号'], '') or '').strip()
                    try:
                        volume = int(self._field_any(
                            trade, ['traded_volume', 'm_nVolume', '成交数量'], 0))
                        expected_volume = int((pending.get('signal_info') or {}).get('volume', 0))
                    except (TypeError, ValueError, OverflowError):
                        volume = expected_volume = 0
                    seen = pending.setdefault('filled_trade_ids', set())
                    if deal_id and volume > 0 and deal_id not in seen:
                        seen.add(deal_id)
                        pending['filled_volume'] = pending.get('filled_volume', 0) + volume
                    # 无可靠成交编号或委托量时保留跟踪，由已成状态查询兜底。
                    fully_filled = (
                        expected_volume > 0 and
                        pending.get('filled_volume', 0) >= expected_volume
                    )
                pending_snapshot = dict(pending)
                if fully_filled:
                    del self.pending_orders[matched_key]

        if matched_key and not fully_filled:
            logger.info(
                f"[{source}] {stock_code_base} 部分成交，保留委托跟踪 "
                f"委托号={order_id}, 累计成交={pending_snapshot.get('filled_volume', 0)}"
            )
            self._record_trade_after_confirmation(order_id, pending_snapshot, trade=trade)
            self._request_immediate_position_refresh(stock_code_base, source)
            return True

        if matched_key or order_info:
            signal_type = pending_snapshot.get('signal_type', '')
            logger.info(
                f"✅ [{source}] {stock_code_base} 委托已成交(委托号={order_id})，"
                f"移除跟踪并执行成交确认(信号={signal_type})"
            )

            if signal_type == 'take_profit_half':
                if self.mark_profit_triggered(stock_code_base):
                    threading.Thread(
                        target=self._sync_profit_triggered_to_sqlite,
                        args=(stock_code_base,),
                        daemon=True
                    ).start()
                else:
                    logger.error(f"{stock_code_base} 成交确认后标记profit_triggered失败")

            pending_snapshot.setdefault('stock_code', stock_code_base)
            self._record_trade_after_confirmation(order_id, pending_snapshot, trade=trade)
            # 全仓止盈与止损都是清仓语义(卖出 available 全量)，成交后均暂停同股网格
            if signal_type in ('take_profit_full', 'stop_loss'):
                self._pause_grid_after_full_exit(stock_code_base, signal_type)

        if matched_key or order_info:
            self._request_immediate_position_refresh(stock_code_base, source)
        return bool(matched_key or order_info)

    def _confirm_canceled_order(self, stock_code, order_id, source, defer_reorder=False):
        """收到部撤或已撤终态后清理旧委托，按配置仅重挂未成交余量。"""
        stock_code_base = self._base_stock_code(stock_code)
        pending_snapshot = {}
        matched_key = None

        with self.pending_orders_lock:
            matched_key = self._find_pending_order_key_locked(stock_code_base, order_id)
            if matched_key:
                pending_entry = self.pending_orders[matched_key]
                if pending_entry.get('status') == 'reordering':
                    return False
                pending_snapshot = dict(pending_entry)
                if pending_snapshot.get('reorder_after_cancel', False):
                    # 重挂发出到新委托登记之间仍须阻断同股信号和重复撤单回报。
                    pending_entry['status'] = 'reordering'
                else:
                    del self.pending_orders[matched_key]

        if not matched_key:
            return False

        signal_type = pending_snapshot.get('signal_type', '')
        signal_info = dict(pending_snapshot.get('signal_info') or {})
        should_reorder = bool(pending_snapshot.get('reorder_after_cancel', False))
        if should_reorder:
            filled_volume = max(pending_snapshot.get('filled_volume', 0),
                                pending_snapshot.get('broker_filled_volume', 0))
            try:
                signal_info['volume'] = max(0, int(signal_info.get('volume', 0)) - filled_volume)
            except (TypeError, ValueError, OverflowError):
                signal_info['volume'] = 0

        logger.info(
            f"✅ [{source}] {stock_code_base} 委托已撤(委托号={order_id})，"
            f"撤单完成确认已收到(信号={signal_type})"
        )

        if should_reorder:
            logger.info(
                f"🔄 [REORDER] {stock_code_base} 撤单完成，按配置重新挂单 "
                f"(价格模式: {config.PENDING_ORDER_REORDER_PRICE_MODE})"
            )
            def _reorder():
                try:
                    self._reorder_after_cancel(stock_code_base, signal_type, signal_info)
                finally:
                    with self.pending_orders_lock:
                        if self.pending_orders.get(matched_key) is pending_entry:
                            self.pending_orders.pop(matched_key, None)

            if defer_reorder:
                # QMT 回调内不能等待下一次异步回报，否则会阻塞 seq 映射和成交推送。
                try:
                    threading.Thread(target=_reorder, name=f"OrderReorder-{stock_code_base}",
                                     daemon=True).start()
                except Exception:
                    with self.pending_orders_lock:
                        if self.pending_orders.get(matched_key) is pending_entry:
                            pending_entry['status'] = pending_snapshot.get('status', 'cancel_requested')
                    raise
            else:
                _reorder()
        elif pending_snapshot.get('status') == 'cancel_requested':
            logger.warning(
                f"⚠️ [REORDER] {stock_code_base} 撤单完成，但 PENDING_ORDER_AUTO_REORDER=False，"
                f"不自动重挂，请人工确认是否需要补单"
            )
        else:
            logger.info(f"ℹ️ {stock_code_base} 委托已撤，未处于系统自动重挂流程，不自动重挂")

        return True

    def _confirm_rejected_order(self, stock_code, order_id, source, defer_reorder=False):
        """废单(57)终态：清理跟踪，并按配置重挂一次未成交余量。

        与撤单不同，废单是交易所/柜台拒绝，原委托从未进入撮合，因此允许无条件
        重试一次；重试次数由 signal_info['reject_retry_count'] 传递并限制。
        """
        if not hasattr(self, 'pending_orders_lock'):
            return False
        stock_code_base = self._base_stock_code(stock_code)
        pending_snapshot = {}
        matched_key = None

        with self.pending_orders_lock:
            matched_key = self._find_pending_order_key_locked(stock_code_base, order_id)
            if not matched_key:
                return False
            pending_entry = self.pending_orders[matched_key]
            if pending_entry.get('status') == 'reordering':
                return True

            pending_snapshot = dict(pending_entry)
            signal_info = dict(pending_snapshot.get('signal_info') or {})
            try:
                retry_count = int(signal_info.get('reject_retry_count') or 0)
            except (TypeError, ValueError):
                retry_count = 0

            if not getattr(config, 'PENDING_ORDER_AUTO_REORDER', True):
                logger.warning(
                    f"⚠️ [REORDER] {stock_code_base} 委托废单(委托号={order_id})，"
                    f"PENDING_ORDER_AUTO_REORDER=False，不自动重挂，请人工确认是否需要补单"
                )
                del self.pending_orders[matched_key]
                return True
            if retry_count >= 1:
                logger.error(
                    f"❌ [REORDER] {stock_code_base} 废单后重挂已达上限 委托号={order_id}，"
                    f"请人工确认是否需要补单"
                )
                del self.pending_orders[matched_key]
                return True

            filled_volume = max(pending_snapshot.get('filled_volume', 0) or 0,
                                pending_snapshot.get('broker_filled_volume', 0) or 0)
            try:
                signal_info['volume'] = max(0, int(signal_info.get('volume', 0)) - filled_volume)
            except (TypeError, ValueError, OverflowError):
                signal_info['volume'] = 0
            signal_info['reject_retry_count'] = retry_count + 1
            pending_entry['status'] = 'reordering'

        signal_type = pending_snapshot.get('signal_type', '')
        logger.warning(
            f"⚠️ [{source}] {stock_code_base} 委托废单(委托号={order_id}, 信号={signal_type})，"
            f"按配置重挂一次 剩余数量={signal_info.get('volume')}"
        )

        def _reorder():
            try:
                self._reorder_after_cancel(stock_code_base, signal_type, signal_info)
            finally:
                with self.pending_orders_lock:
                    if self.pending_orders.get(matched_key) is pending_entry:
                        self.pending_orders.pop(matched_key, None)

        if defer_reorder:
            try:
                threading.Thread(target=_reorder, name=f"OrderReorder-{stock_code_base}",
                                 daemon=True).start()
            except Exception:
                with self.pending_orders_lock:
                    if self.pending_orders.get(matched_key) is pending_entry:
                        pending_entry['status'] = pending_snapshot.get('status', 'submitted')
                raise
        else:
            _reorder()
        return True

    def _get_pending_order_timeout_minutes(self, signal_type):
        """按信号类型获取委托超时阈值，止损/止盈单使用更短等待时间。"""
        if signal_type == 'stop_loss':
            return float(getattr(
                config,
                'STOP_LOSS_PENDING_ORDER_TIMEOUT_MINUTES',
                config.PENDING_ORDER_TIMEOUT_MINUTES
            ))
        if signal_type in ('take_profit_half', 'take_profit_full'):
            return float(getattr(
                config,
                'TAKE_PROFIT_PENDING_ORDER_TIMEOUT_MINUTES',
                config.PENDING_ORDER_TIMEOUT_MINUTES
            ))
        return float(config.PENDING_ORDER_TIMEOUT_MINUTES)

    def check_pending_orders_timeout(self):
        """
        检查所有待处理委托单是否超时
        在持仓监控线程中定期调用
        """
        try:
            # 功能开关检查
            if not config.ENABLE_PENDING_ORDER_AUTO_CANCEL:
                return

            # 仅在实盘模式下检查
            if config.ENABLE_SIMULATION_MODE:
                return

            # 预挂窗口允许提交订单，但休市期间冻结委托超时计时和撤挂处理。
            if not config.is_continuous_trade_time():
                return

            # 检查间隔控制
            current_time = time.time()
            if current_time - self.last_order_check_time < self.order_check_interval:
                return

            self.last_order_check_time = current_time

            # 检查每个待处理委托单
            timeout_orders = []

            check_time = datetime.now()
            with self.pending_orders_lock:
                for stock_code, order_info in list(self.pending_orders.items()):
                    if order_info.get('status') == 'reordering':
                        continue
                    submit_time = order_info['submit_time']
                    signal_type = order_info.get('signal_type')
                    timeout_minutes = self._get_pending_order_timeout_minutes(signal_type)
                    elapsed_minutes = config.get_continuous_trading_seconds(
                        submit_time,
                        check_time
                    ) / 60

                    # 检查是否超时
                    if elapsed_minutes >= timeout_minutes:
                        self.last_order_timeout_delay_seconds = max(
                            0.0, (elapsed_minutes - timeout_minutes) * 60)
                        timeout_info = dict(order_info)
                        timeout_info['timeout_minutes'] = timeout_minutes
                        timeout_info['elapsed_minutes'] = elapsed_minutes
                        timeout_orders.append(timeout_info)

            # 处理超时委托单
            for order_info in timeout_orders:
                self._handle_timeout_order(order_info)

        except Exception as e:
            logger.error(f"检查委托单超时失败: {str(e)}")

    def _handle_timeout_order(self, order_info):
        """
        处理超时的委托单

        参数:
        order_info (dict): 委托单信息
        """
        if order_info.get('status') == 'reordering':
            return
        try:
            stock_code = order_info['stock_code']
            order_id = order_info['order_id']
            signal_type = order_info['signal_type']
            signal_info = order_info['signal_info']
            submit_time = order_info['submit_time']
            timeout_minutes = order_info.get(
                'timeout_minutes',
                self._get_pending_order_timeout_minutes(signal_type)
            )
            elapsed = order_info.get('elapsed_minutes')
            if elapsed is None:
                elapsed = config.get_continuous_trading_seconds(
                    submit_time,
                    datetime.now()
                ) / 60
            local_status = order_info.get('status')

            if local_status == 'cancel_requested':
                logger.info(f"⏳ {stock_code} 撤单请求已提交: 委托号={order_id}, "
                            f"等待 54=已撤 后再决定是否重挂")
            else:
                logger.warning(f"⏰ [E_ORDER_TIMEOUT_001] {stock_code} 委托单超时: 委托号={order_id}, "
                             f"信号类型={signal_type}, 已等待{elapsed:.1f}分钟 (超时阈值={timeout_minutes}分钟)，"
                             f"将查询当前状态并决定是否提交撤单请求")

            # 查询委托单当前状态
            order_status = self._query_order_status(stock_code, order_id)

            if order_status is None:
                logger.error(f"❌ [E_ORDER_TIMEOUT_004] 无法查询委托单状态: {stock_code} 委托号={order_id}，"
                             f"QMT连接可能异常，请人工登录QMT客户端确认委托状态并手动处理")
                logger.warning(f"{stock_code} 委托状态未知，保留 pending 跟踪以阻断重复下单")
                return

            # 如果已成交，执行与成交回报一致的确认逻辑
            if order_status in [56]:  # 56=已成
                logger.info(f"✅ {stock_code} 委托单已成交: {order_id}")
                self._confirm_filled_order(
                    stock_code,
                    order_id,
                    "成交兜底确认",
                    order_info=order_info
                )
                return

            if order_status in (53, 54):  # 53=部撤，54=已撤
                self._confirm_canceled_order(stock_code, order_id, "撤单状态查询")
                return

            if local_status == 'cancel_requested':
                if order_status in [48, 49, 50, 51, 52, 55]:
                    logger.info(f"⏳ {stock_code} 撤单尚未完成: 委托号={order_id}, "
                                f"当前状态={order_status}，继续等待 54=已撤")
                    return

                logger.info(f"ℹ️ {stock_code} 撤单等待中收到终态/其他状态={order_status}，移除跟踪")
                with self.pending_orders_lock:
                    current_order = self.pending_orders.get(stock_code)
                    if (current_order and
                            str(current_order.get('order_id')) == str(order_id)):
                        self.pending_orders.pop(stock_code, None)
                return

            # 如果是未成交状态，执行撤单
            if order_status in [48, 49, 50, 55]:  # 未成交状态
                logger.warning(f"🚨 [E_ORDER_TIMEOUT_002] {stock_code} 委托单超时未成交 (状态={order_status})，"
                               f"原因可能是: 价格偏离、流动性不足或交易所限制，准备提交撤单请求...")

                # 执行撤单
                cancel_result = self._cancel_order(stock_code, order_id)

                if cancel_result:
                    logger.info(f"✅ {stock_code} 撤单请求已提交: {order_id}，等待 54=已撤 后再重挂")

                    with self.pending_orders_lock:
                        current_order = self.pending_orders.get(stock_code)
                        if (not current_order or
                                str(current_order.get('order_id')) == str(order_id)):
                            pending_info = current_order or dict(order_info)
                            pending_info.update({
                                'status': 'cancel_requested',
                                'cancel_request_time': datetime.now(),
                                'reorder_after_cancel': bool(config.PENDING_ORDER_AUTO_REORDER),
                                'cancel_requested_order_status': order_status,
                            })
                            self.pending_orders[stock_code] = pending_info

                    if config.PENDING_ORDER_AUTO_REORDER:
                        logger.info(f"🔄 [REORDER] {stock_code} PENDING_ORDER_AUTO_REORDER=True，"
                                    f"将在撤单完成(54=已撤)后重新挂单")
                    else:
                        logger.warning(f"⚠️ [REORDER] {stock_code} PENDING_ORDER_AUTO_REORDER=False，撤单完成后不自动重挂，"
                                       f"请人工确认是否需要手动补单 (信号类型={signal_type}，委托号={order_id})")
                else:
                    logger.error(f"❌ [E_ORDER_TIMEOUT_003] {stock_code} 自动撤单失败: 委托号={order_id}，"
                                 f"请人工介入处理：登录QMT客户端手动撤销该委托，并确认持仓状态后视情况补单")
            elif order_status in [51, 52]:  # 已报待撤/部分待撤，等待撤单终态
                logger.info(f"⏳ {stock_code} 委托正在撤单中: 委托号={order_id}, 状态={order_status}，等待 54=已撤")
                with self.pending_orders_lock:
                    current_order = self.pending_orders.get(stock_code)
                    if (not current_order or
                            str(current_order.get('order_id')) == str(order_id)):
                        pending_info = current_order or dict(order_info)
                        pending_info.update({
                            'status': 'cancel_requested',
                            'cancel_request_time': pending_info.get('cancel_request_time', datetime.now()),
                            'reorder_after_cancel': bool(config.PENDING_ORDER_AUTO_REORDER),
                            'cancel_requested_order_status': order_status,
                        })
                        self.pending_orders[stock_code] = pending_info
            else:
                # 其他状态（已撤、废单等），直接移除跟踪
                logger.info(f"ℹ️ {stock_code} 委托单状态={order_status} (已撤/废单/其他)，无需操作，移除跟踪")
                with self.pending_orders_lock:
                    self.pending_orders.pop(stock_code, None)

        except Exception as e:
            logger.error(f"处理超时委托单失败: {str(e)}")

    def _query_order_status(self, stock_code, order_id):
        """
        查询委托单状态

        参数:
        stock_code (str): 股票代码
        order_id (str or int): 委托单ID (会自动转换为int类型)

        返回:
        int: 委托单状态码，查询失败返回None
        """
        try:
            if not self.qmt_trader or not self.qmt_connected:
                return None

            original_order_id = order_id
            # 修复: 尽量转换为int类型；HTTP/DF 查询路径仍保留原始字符串匹配
            if isinstance(order_id, str):
                try:
                    order_id_int = int(order_id)
                    logger.debug(f"{stock_code} 委托单ID从str转换为int: '{order_id}' -> {order_id_int}")
                    order_id = order_id_int
                except ValueError:
                    logger.warning(f"{stock_code} 委托单ID无法转换为int: '{order_id}'，将使用通用委托列表查询")
            elif not isinstance(order_id, int):
                logger.warning(f"{stock_code} 委托单ID类型非int: {type(order_id)}，将使用通用委托列表查询")

            xt_trader = getattr(self.qmt_trader, 'xt_trader', None)
            if xt_trader and hasattr(xt_trader, 'query_stock_order') and isinstance(order_id, int):
                order = xt_trader.query_stock_order(
                    getattr(self.qmt_trader, 'acc', None), order_id
                )

                if order:
                    returned_id = self._field_any(order, ['order_id', '订单编号'])
                    returned_code = self._field_any(order, ['stock_code', 'm_strInstrumentID', '证券代码'])
                    if ((returned_id is not None and not self._same_order_id(returned_id, original_order_id))
                            or (returned_code and self._base_stock_code(returned_code) != self._base_stock_code(stock_code))):
                        logger.warning(f'{stock_code} 查询委托 {original_order_id} 返回的委托身份不符，保留跟踪')
                        return None
                    status = self._field_any(order, ['order_status', 'm_nOrderStatus', '委托状态'])
                    if status is not None:
                        self._update_pending_order_broker_volume(stock_code, original_order_id, order)
                        return status

            orders = None
            if hasattr(self.qmt_trader, 'query_stock_orders'):
                orders = self.qmt_trader.query_stock_orders()
            elif xt_trader and hasattr(xt_trader, 'query_stock_orders'):
                orders = xt_trader.query_stock_orders(
                    getattr(self.qmt_trader, 'acc', None),
                    cancelable_only=False
                )

            stock_code_base = self._base_stock_code(stock_code)
            for order in self._iter_query_records(orders):
                order_id_value = self._field_any(order, ['order_id', 'm_strOrderSysID', '订单编号'])
                order_stock = self._field_any(order, ['stock_code', 'm_strInstrumentID', '证券代码'])
                if not self._same_order_id(order_id_value, original_order_id):
                    continue
                if order_stock and self._base_stock_code(order_stock) != stock_code_base:
                    continue
                self._update_pending_order_broker_volume(stock_code, original_order_id, order)
                return self._field_any(order, ['order_status', 'm_nOrderStatus', '委托状态'])

            return None

        except Exception as e:
            logger.error(f"查询委托单状态失败: {str(e)}")
            return None

    def _cancel_order(self, stock_code, order_id):
        """
        撤销委托单

        参数:
        stock_code (str): 股票代码
        order_id (str or int): 委托单ID (会自动转换为int类型)

        返回:
        bool: 是否撤单成功
        """
        try:
            if not self.qmt_trader or not self.qmt_connected:
                logger.error("QMT未连接，无法撤单")
                return False

            # 修复: 确保order_id是int类型
            if isinstance(order_id, str):
                try:
                    order_id_int = int(order_id)
                    logger.debug(f"{stock_code} 撤单ID从str转换为int: '{order_id}' -> {order_id_int}")
                    order_id = order_id_int
                except ValueError:
                    logger.error(f"{stock_code} 撤单ID无法转换为int: '{order_id}'")
                    return False
            elif not isinstance(order_id, int):
                logger.error(f"{stock_code} 撤单ID类型不支持: {type(order_id)}")
                return False

            # 调用QMT撤单接口 (order_id已确保是int类型)
            # 调用QMT撤单接口 (order_id已确保是int类型)，失败时重试
            max_retries = getattr(config, 'MAX_CANCEL_RETRIES', 3)
            retry_interval = getattr(config, 'CANCEL_RETRY_INTERVAL_SECONDS', 1)
            for attempt in range(1, max_retries + 1):
                xt_trader = getattr(self.qmt_trader, 'xt_trader', None)
                if xt_trader and hasattr(xt_trader, 'cancel_order_stock'):
                    result = xt_trader.cancel_order_stock(
                        getattr(self.qmt_trader, 'acc', None), order_id
                    )
                elif hasattr(self.qmt_trader, 'cancel_order_stock'):
                    result = self.qmt_trader.cancel_order_stock(order_id)
                else:
                    logger.error("当前交易接口不支持撤单")
                    return False

                if result == 0:
                    return True

                logger.warning(f"{stock_code} 撤单失败: 委托号={order_id}, 尝试 {attempt}/{max_retries}")
                if attempt < max_retries:
                    time.sleep(retry_interval)

            return False

        except Exception as e:
            logger.error(f"撤单失败: {str(e)}")
            return False

    def _reorder_after_cancel(self, stock_code, signal_type, signal_info):
        """
        撤单后重新挂单

        参数:
        stock_code (str): 股票代码
        signal_type (str): 信号类型
        signal_info (dict): 原信号信息
        """
        try:
            # 方向门控：本函数只实现卖出重挂(买三价 + sell_stock)，
            # 买入委托(如 add_position 补仓)若走到这里会被反向卖出，必须拦截。
            sell_signal_types = ('stop_loss', 'take_profit_half', 'take_profit_full')
            order_side = str((signal_info or {}).get('order_side', '')).upper()
            is_sell_order = (
                order_side == 'SELL' or
                (not order_side and signal_type in sell_signal_types)
            )
            if not is_sell_order:
                logger.warning(
                    f"⚠️ [REORDER] {stock_code} 委托方向非卖出"
                    f"(order_side={order_side or '未知'}, 信号类型={signal_type})，"
                    f"自动重挂仅支持卖出委托，已放弃重挂，请人工确认是否需要补单"
                )
                return

            def _positive_price(value):
                try:
                    price_value = float(value)
                except (TypeError, ValueError):
                    return None
                return price_value if price_value > 0 else None

            # 获取最新价格
            if not config.is_global_monitor_enabled():
                logger.info(f"[REORDER] {stock_code} 自动操作已关闭，放弃重挂")
                return
            latest_quote = self.data_manager.get_latest_data(stock_code)
            if not latest_quote:
                logger.error(f"{stock_code} 无法获取最新价格，放弃重新挂单")
                return
            if (latest_quote.get('_tradable') is False or
                    not self.data_manager.is_quote_tradable(stock_code, latest_quote)):
                logger.warning(f"[REORDER] {stock_code} 行情不可用于交易，放弃重挂")
                return

            current_price = (
                _positive_price(latest_quote.get('lastPrice')) or
                _positive_price(latest_quote.get('close')) or
                _positive_price(signal_info.get('current_price'))
            )

            # 根据配置的价格模式确定新挂单价格
            price_mode = config.PENDING_ORDER_REORDER_PRICE_MODE

            if price_mode == "market":
                # 市价模式：使用当前价
                new_price = current_price
                if new_price is None:
                    logger.error(f"{stock_code} 市价模式无法获取有效价格，放弃重新挂单")
                    return
                logger.info(f"📌 使用市价模式: {new_price:.2f}")

            elif price_mode == "best":
                # 对手价模式：卖单用买三价，买单用卖三价
                # 对于卖出信号，使用买三价
                bid_prices = latest_quote.get('bidPrice')
                bid3_from_list = None
                bid1_from_list = None
                if isinstance(bid_prices, (list, tuple)):
                    if len(bid_prices) >= 3:
                        bid3_from_list = bid_prices[2]
                    if len(bid_prices) >= 1:
                        bid1_from_list = bid_prices[0]

                price_candidates = [
                    ("买三价", latest_quote.get('bid3')),
                    ("买三价", latest_quote.get('bidPrice3')),
                    ("买三价", bid3_from_list),
                    ("买一价", latest_quote.get('bid1')),
                    ("买一价", latest_quote.get('bidPrice1')),
                    ("买一价", bid1_from_list),
                    ("最新价", latest_quote.get('lastPrice')),
                    ("收盘价", latest_quote.get('close')),
                    ("原信号价", signal_info.get('current_price')),
                ]

                new_price = None
                price_source = None
                for source, candidate in price_candidates:
                    candidate_price = _positive_price(candidate)
                    if candidate_price is not None:
                        new_price = candidate_price
                        price_source = source
                        break

                if new_price is None:
                    logger.error(f"{stock_code} 对手价模式无法获取有效价格，放弃重新挂单")
                    return

                if price_source != "买三价":
                    logger.warning(f"{stock_code} 买三价无效，重挂价格降级使用{price_source}: {new_price:.2f}")
                logger.info(f"📌 使用对手价模式({price_source}): {new_price:.2f}")

            else:  # "limit"
                # 限价模式：使用原价格
                new_price = _positive_price(signal_info.get('current_price')) or current_price
                if new_price is None:
                    logger.error(f"{stock_code} 限价模式无法获取有效价格，放弃重新挂单")
                    return
                logger.info(f"📌 使用限价模式(原价格): {new_price:.2f}")

            # 获取卖出数量
            volume = signal_info.get('volume', 0)

            if volume <= 0:
                logger.error(f"{stock_code} 卖出数量无效: {volume}，放弃重新挂单")
                return

            # 调用交易执行器重新挂单
            from trading_executor import get_trading_executor
            trading_executor = get_trading_executor()

            if not config.is_global_monitor_enabled():
                logger.info(f"[REORDER] {stock_code} 提交前自动操作已关闭，放弃重挂")
                return
            logger.info(f"🔄 {stock_code} 重新挂单: 数量={volume}, 价格={new_price:.2f}")

            # 执行卖出
            result = trading_executor.sell_stock(
                stock_code=stock_code,
                volume=volume,
                price=new_price,
                strategy=f"reorder_{signal_type}",
                signal_type=signal_type,
                signal_info={**signal_info, 'is_reorder': True}
            )

            if result:
                logger.info(f"✅ {stock_code} 重新挂单成功")
            else:
                logger.error(f"❌ {stock_code} 重新挂单失败")

        except Exception as e:
            logger.error(f"重新挂单失败: {str(e)}")

    def init_grid_manager(self, trading_executor):
        """初始化网格交易管理器

        双重检查保护: 防止多线程并发调用时重复创建 GridTradingManager 实例。
        场景: Web API 延迟初始化 + Flask 多线程模式下，两个请求可能同时
        判断 grid_manager is None 并都进入创建流程。
        """
        if not config.ENABLE_GRID_TRADING:
            logger.info("网格交易功能未启用")
            return

        # 双重检查: 已初始化则跳过
        if self.grid_manager is not None:
            logger.debug("网格交易管理器已存在，跳过重复初始化")
            return

        try:
            if self.db_manager is None:
                from grid_database import DatabaseManager
                self.db_manager = DatabaseManager()
                self.db_manager.init_grid_tables()
                logger.info("网格交易数据库管理器延迟初始化完成")

            from grid_trading_manager import GridTradingManager
            new_manager = GridTradingManager(
                self.db_manager,
                self,
                trading_executor
            )
            # 赋值前再次检查，防止竞态条件下覆盖已有实例
            if self.grid_manager is None:
                self.grid_manager = new_manager
                logger.info("网格交易管理器初始化完成")
            else:
                logger.warning("网格交易管理器已被并发初始化，丢弃重复创建的实例")
        except Exception as e:
            logger.error(f"网格交易管理器初始化失败: {str(e)}")


# 单例模式
_instance = None
_instance_lock = threading.RLock()

def get_position_manager():
    """串行完成实例初始化，防止启动回调与主线程重复创建对象。"""
    global _instance
    with _instance_lock:
        if _instance is None:
            _instance = PositionManager()
        return _instance
