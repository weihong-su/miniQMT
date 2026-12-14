"""
盘前配置同步与初始化模块

功能:
1. 每天9:25自动同步数据库配置到内存
2. 重新初始化xtquant行情和交易接口
3. 支持reset后的补偿执行
4. 详细日志记录所有操作
"""

import threading
import time
import sqlite3
import json
from datetime import datetime, timedelta
from logger import get_logger
import config
import trade_calendar
from config_manager import get_config_manager

logger = get_logger(__name__)

# 全局调度器实例
_scheduler = None


class PreMarketSyncScheduler:
    """盘前同步调度器"""

    def __init__(self):
        # 从配置文件读取同步时间
        self.sync_time = (
            config.PREMARKET_SYNC_TIME["hour"],
            config.PREMARKET_SYNC_TIME["minute"]
        )
        self.compensation_window = config.PREMARKET_SYNC_TIME["compensation_window_minutes"]
        self.running = False
        self.timer = None
        self.readiness_timer = None
        self.config_manager = get_config_manager()

    def calculate_next_sync_time(self):
        """
        计算下次同步时间

        交易日口径统一走 trade_calendar: 只跳周末会让长假期间每天空跑一次盘前同步。

        返回: datetime对象
        """
        now = datetime.now()
        target = now.replace(hour=self.sync_time[0], minute=self.sync_time[1],
                           second=0, microsecond=0)

        # 如果已过今天的9:25,计算明天
        if now >= target:
            target += timedelta(days=1)

        # 顺延到下一个交易日(跳过周末与法定节假日)
        next_day = trade_calendar.next_trading_day(target.date())
        return datetime.combine(next_day, target.time())

    def load_persisted_schedule(self):
        """
        从数据库加载持久化的下次执行时间

        返回: datetime对象或None
        """
        try:
            conn = sqlite3.connect(config.DB_PATH, check_same_thread=False)
            cursor = conn.cursor()

            cursor.execute('SELECT next_sync_time FROM premarket_schedule WHERE id = 1')
            result = cursor.fetchone()

            conn.close()

            if result and result[0]:
                return datetime.fromisoformat(result[0])
            return None
        except Exception as e:
            logger.error(f"加载持久化调度时间失败: {e}")
            return None

    def save_persisted_schedule(self, next_time):
        """
        保存下次执行时间到数据库

        参数:
            next_time: datetime对象
        """
        conn = None
        try:
            conn = sqlite3.connect(config.DB_PATH, check_same_thread=False)
            cursor = conn.cursor()

            cursor.execute('''
                INSERT OR REPLACE INTO premarket_schedule (id, next_sync_time, updated_at)
                VALUES (1, ?, CURRENT_TIMESTAMP)
            ''', (next_time.isoformat(),))

            conn.commit()
        except Exception as e:
            logger.error(f"保存持久化调度时间失败: {e}")
        finally:
            # 异常 traceback 会引用本 frame 进而拖住连接，靠 GC 回收不可靠；
            # 带写事务泄漏的连接会持有 RESERVED 锁，导致全库写入 locked。
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    def start(self):
        """启动调度器"""
        self.running = True

        # 1. 加载持久化的下次执行时间
        persisted_time = self.load_persisted_schedule()

        now = datetime.now()

        # 2. 判断是否需要补偿执行
        if persisted_time and persisted_time < now:
            # 计划时间已过,检查是否在合理窗口内(例如9:25-9:30)
            sync_time = now.replace(
                hour=self.sync_time[0],
                minute=self.sync_time[1],
                second=0,
                microsecond=0
            )
            window_end = sync_time + timedelta(minutes=self.compensation_window)

            # 额外守卫: 连续竞价开始前触发补偿，预挂窗口不应阻断盘前同步。
            if (sync_time <= now <= window_end and trade_calendar.is_trading_day(now.date()) and
                    not config.is_continuous_trade_time()):
                logger.warning(
                    f"检测到reset场景(计划时间{persisted_time.strftime('%H:%M')},"
                    f"当前{now.strftime('%H:%M')}),立即执行补偿同步"
                )
                threading.Thread(target=perform_premarket_sync, daemon=True).start()
            else:
                logger.info(f"错过执行窗口,跳到下次调度")

        # 3. 调度下次执行
        self.schedule_next_sync()

        logger.info("盘前同步调度器已启动")

    def schedule_next_sync(self):
        """调度下次同步"""
        if not self.running:
            return

        next_time = self.calculate_next_sync_time()

        # 持久化到数据库
        self.save_persisted_schedule(next_time)

        delay = (next_time - datetime.now()).total_seconds()
        logger.info(f"下次盘前同步: {next_time.strftime('%Y-%m-%d %H:%M:%S')} (倒计时{delay/3600:.1f}小时)")

        if config.ENABLE_QMT_IPC_FALLBACK:
            if self.readiness_timer:
                self.readiness_timer.cancel()
            self.readiness_timer = threading.Timer(
                max(0.0, delay - config.QMT_IPC_PREFLIGHT_LEAD_SECONDS), check_ipc_readiness)
            self.readiness_timer.daemon = True
            self.readiness_timer.start()
        self.timer = threading.Timer(delay, self._sync_and_reschedule)
        self.timer.daemon = True
        self.timer.start()

    def _sync_and_reschedule(self):
        """执行同步并重新调度"""
        try:
            perform_premarket_sync()
        except Exception as e:
            logger.error(f"盘前同步失败: {e}", exc_info=True)
        finally:
            self.schedule_next_sync()

    def stop(self):
        """停止调度器"""
        self.running = False
        if self.timer:
            self.timer.cancel()
        if self.readiness_timer:
            self.readiness_timer.cancel()
        logger.info("盘前同步调度器已停止")


def check_ipc_readiness():
    """独立盘前检查只读数据源，不启动生产端或恢复交易开关。"""
    if not config.ENABLE_QMT_IPC_FALLBACK:
        return None
    from qmt_ipc_data import QmtIpcDataAdapter
    state = QmtIpcDataAdapter().get_readiness()
    notify = logger.info if state["ready"] else logger.warning
    notify(f"[IPC_READY] 盘前数据{'已就绪' if state['ready'] else '未就绪'} "
           f"heartbeat={state['heartbeat']}, account={state['account']}, quotes={state['quotes']}")
    return state


def _wait_for_ipc_post_auction_account_snapshot(position_manager, target_time, window_end):
    """IPC 模式下拍开盘快照前，等待新一份时间戳 >= target_time(09:25:00) 的账户快照。

    避免 09:25:05 拍开盘净值时读到 09:24:xx 集合竞价定盘前的旧 account.json，
    导致与 09:25 集合竞价行情错位并长期标记 pending_review。
    """
    if config.ENABLE_SIMULATION_MODE or not config.ENABLE_QMT_IPC_FALLBACK:
        return
    trader = getattr(position_manager, "qmt_trader", None)
    reader = getattr(trader, "_read_account_snapshot", None)
    if not callable(reader):
        return
    max_wait = float(getattr(config, "PREMARKET_IPC_OPEN_SNAPSHOT_WAIT_SECONDS", 35.0) or 0.0)
    poll = max(0.2, float(getattr(config, "PREMARKET_IPC_OPEN_SNAPSHOT_POLL_SECONDS", 2.0) or 2.0))
    if max_wait <= 0:
        return

    from qmt_ipc_data import source_timestamp
    target_ts = target_time.timestamp()
    deadline = min(window_end, datetime.now() + timedelta(seconds=max_wait))
    waited = False
    while True:
        try:
            snap = reader()
            snap_ts = source_timestamp(snap.get("timestamp")) if isinstance(snap, dict) else None
            if snap_ts is not None and snap_ts >= target_ts:
                if waited:
                    logger.info(f"开盘快照前已等到集合竞价后账户快照: asof={snap.get('timestamp')}")
                return
        except Exception:
            pass
        now = datetime.now()
        remaining = (deadline - now).total_seconds()
        if remaining <= 0:
            if waited:
                logger.warning("首次等待 09:25 后 IPC 账户快照超时，继续在盘前窗口内核验财务")
            return
        if not waited:
            logger.info(f"IPC 账户快照早于 {target_time.strftime('%H:%M:%S')}，短暂等待集合竞价后快照刷新(上限{max_wait:.0f}秒)")
            waited = True
        time.sleep(min(poll, remaining))


def _take_ipc_open_snapshot(position_manager, start, end):
    """只在开盘窗口评估新源快照；等待时不持有数据库事务或持仓锁。"""
    import settlement_db
    from qmt_ipc_data import source_timestamp

    existing = settlement_db.read_existing_open_snapshot(start.strftime('%Y-%m-%d'))
    if existing is not None:
        logger.info("开盘基准已存在，保留原始数据及财务状态")
        return existing
    initial_cursor = settlement_db.read_open_trade_cursor(start.strftime('%Y-%m-%d'))
    _wait_for_ipc_post_auction_account_snapshot(position_manager, start, end)
    first, accepted, reference = None, None, None
    last_source, stable = None, 0
    confirmed = False
    reason = '窗口内未取得合格开盘快照'
    required = max(1, config.PREMARKET_OPEN_STABLE_SAMPLES)
    poll = config.PREMARKET_IPC_OPEN_SNAPSHOT_POLL_SECONDS
    if poll <= 0:
        poll = config.PREMARKET_SNAPSHOT_RETRY_SECONDS
    logger.info(f"开始开盘财务复核: 需要{required}份不同源时间的连续合格快照")
    while datetime.now() < end:
        now = datetime.now()
        try:
            raw = position_manager.qmt_trader._read_account_snapshot()
            source = source_timestamp(raw.get('timestamp'))
            if (start.timestamp() <= source < end.timestamp()
                    and source <= now.timestamp() + config.QMT_IPC_TIMESTAMP_FUTURE_TOLERANCE_SECONDS
                    and now.timestamp() - source <= config.QMT_IPC_SNAPSHOT_MAX_AGE_SECONDS
                    and (last_source is None or source > last_source)):
                candidate = settlement_db.collect_open_snapshot(position_manager, raw,
                    target_time=start, window_end=end, now=now, quotes=reference)
                last_source = source
                valuation = candidate['account']['valuation']
                if not settlement_db.log_event('open_snapshot_observation', 'INFO',
                        dict(source_time=candidate['source_time'],
                             observed_at=candidate['observed_at'],
                             account=candidate['account'], positions=candidate['positions'],
                             raw_snapshot=candidate['raw_snapshot'], quotes=candidate['quotes'])):
                    reason = '原始开盘观测审计失败'
                    break
                if candidate['trade_cursor'] != initial_cursor:
                    reason = '等待首份有效账户快照期间成交流水已变化'
                    break
                first = first or candidate
                if candidate['signature'] != first['signature']:
                    reason = '等待期间现金、冻结资金、持仓数量或成交流水发生变化'
                    break
                if reference is None and valuation['status'] != 'unavailable':
                    reference = candidate['quotes']
                if valuation['status'] == 'consistent':
                    tolerance = config.SETTLEMENT_ASSET_IDENTITY_TOLERANCE
                    if (accepted is None or
                            any(abs(candidate['account'][key] - accepted['account'][key]) > tolerance
                                for key in ('total_asset', 'market_value'))):
                        accepted, stable = candidate, 1
                    else:
                        stable += 1
                    if stable >= required:
                        confirmed = True
                        reason = '不同源时间的开盘财务观测已连续通过'
                        break
                else:
                    accepted, stable = None, 0
                    reason = valuation['reason']
        except Exception as exc:
            accepted, stable = None, 0
            reason = str(exc)
            logger.debug(f"开盘观测暂不可用，窗口内继续等待: {exc}")
        remaining = (end - datetime.now()).total_seconds()
        if remaining <= 0:
            break
        time.sleep(min(poll, remaining))
    selected = accepted if confirmed else first
    if selected is None:
        logger.warning(f"开盘基准不可用: {reason}")
        return -1, False, False
    selected['quality_reason'] = reason
    if not confirmed:
        logger.warning(f"开盘基准保留待复核: {reason}")
    return settlement_db.write_open_snapshot(selected, confirmed)


def _take_open_snapshot_with_retry(position_manager):
    """仅在原有盘前补偿窗口内重试，窗口外不伪补开盘数据。"""
    import settlement_db
    now = datetime.now()
    start = now.replace(hour=config.PREMARKET_SYNC_TIME["hour"],
                        minute=config.PREMARKET_SYNC_TIME["minute"], second=0, microsecond=0)
    end = start + timedelta(minutes=config.PREMARKET_SYNC_TIME["compensation_window_minutes"])
    if not start <= now < end:
        return -1, False, False
    reader = getattr(getattr(position_manager, 'qmt_trader', None), '_read_account_snapshot', None)
    if (not config.ENABLE_SIMULATION_MODE and config.ENABLE_QMT_IPC_FALLBACK
            and callable(reader)):
        return _take_ipc_open_snapshot(position_manager, start, end)
    _wait_for_ipc_post_auction_account_snapshot(position_manager, start, end)
    while True:
        rows, equity_ok = settlement_db.take_snapshot(position_manager, settlement_db.SNAPSHOT_OPEN)
        fresh = (config.ENABLE_SIMULATION_MODE or not config.ENABLE_QMT_IPC_FALLBACK or
                 getattr(position_manager.qmt_trader, "position_snapshot_valid", False) is True)
        complete = rows >= 0 and equity_ok and fresh
        now = datetime.now()
        if complete or not start <= now < end:
            return rows, equity_ok, complete
        delay = min(config.PREMARKET_SNAPSHOT_RETRY_SECONDS, (end - now).total_seconds())
        if delay <= 0:
            return rows, equity_ok, complete
        logger.warning(f"开盘快照不完整，{delay:.0f}秒后在盘前窗口内重试")
        time.sleep(delay)
        if datetime.now() >= end:
            return rows, equity_ok, complete


def perform_premarket_sync():
    """
    执行盘前配置同步与初始化

    返回: dict包含同步结果
    """
    logger.info("=" * 50)
    logger.info("盘前同步开始")
    logger.info("=" * 50)

    start_time = time.time()
    results = {
        'timestamp': datetime.now().isoformat(),
        'configs_synced': 0,
        'switches_synced': 0,
        'xtdata_reconnected': False,
        'xttrader_reconnected': False,
        'connection_status': {},
        'positions_synced': False,
        'errors': []
    }

    try:
        # 步骤1: 同步持久化配置
        logger.info("[1/10] 配置同步")
        config_manager = get_config_manager()
        count = config_manager.apply_configs_to_runtime()
        results['configs_synced'] = count
        logger.info(f"✓ 配置{count}项")

        # 步骤2: 同步特殊开关
        logger.info("[2/10] 开关同步")
        switch_count = sync_special_switches()
        results['switches_synced'] = switch_count
        logger.info(f"✓ 开关{switch_count}个")

        results['ipc_readiness'] = check_ipc_readiness()

        # 步骤3: 重新初始化xtquant行情接口 (可配置)
        logger.info("[3/10] xtdata重连")
        if config.ENABLE_PREMARKET_XTQUANT_REINIT and config.PREMARKET_REINIT_XTDATA:
            xtdata_result = reinit_xtquant_data()
            results['xtdata_reconnected'] = xtdata_result
            if xtdata_result:
                logger.info("✓ xtdata已连")
            else:
                logger.warning("⚠ xtdata失败(继续)")
                results['errors'].append("xtdata初始化失败")
        else:
            logger.info("○ 跳过xtdata(已禁用)")
            results['xtdata_reconnected'] = None

        # 步骤4: 重新初始化xtquant交易接口 (可配置)
        logger.info("[4/10] xttrader重连")
        if config.ENABLE_PREMARKET_XTQUANT_REINIT and config.PREMARKET_REINIT_XTTRADER:
            xttrader_result = reinit_xtquant_trader()
            results['xttrader_reconnected'] = xttrader_result
            if xttrader_result:
                logger.info("✓ xttrader已连")
            else:
                logger.warning("⚠ xttrader失败(继续)")
                results['errors'].append("xttrader初始化失败")
        else:
            logger.info("○ 跳过xttrader(已禁用)")
            results['xttrader_reconnected'] = None

        # 步骤5: 验证xtquant连接状态
        logger.info("[5/10] 验证连接")
        connection_status = verify_xtquant_connections()
        results['connection_status'] = connection_status
        logger.info(f"✓ xtdata:{connection_status.get('xtdata', '未知')}")
        logger.info(f"✓ xttrader:{connection_status.get('xttrader', '未知')}")

        # 步骤6: 同步持仓数据(仅模拟模式)
        logger.info("[6/10] 持仓同步")
        if config.ENABLE_SIMULATION_MODE:
            from position_manager import get_position_manager
            position_manager = get_position_manager()
            position_manager._sync_db_to_memory()
            results['positions_synced'] = True
            logger.info("✓ 持仓已同步(模拟)")
        else:
            try:
                from position_manager import get_position_manager
                position_manager = get_position_manager()
                real_positions_df = position_manager.qmt_trader.position()
                if real_positions_df is not None and not real_positions_df.empty:
                    position_manager._sync_real_positions_to_memory(real_positions_df)
                results['positions_synced'] = True
                logger.info("✓ 持仓已同步(实盘：刷新QMT成本价)")
            except Exception as e:
                logger.warning(f"⚠ 实盘持仓同步失败(继续): {e}")
                results['positions_synced'] = False

        # 步骤7: 网格交易初始化
        logger.info("[7/10] 网格交易初始化")
        if config.ENABLE_GRID_TRADING:
            try:
                from position_manager import get_position_manager
                from trading_executor import get_trading_executor

                position_manager = get_position_manager()
                trading_executor = get_trading_executor()

                # 检查grid_manager是否已存在
                if hasattr(position_manager, 'grid_manager') and position_manager.grid_manager:
                    logger.info("  → 网格交易管理器已存在,重新加载活跃会话...")
                    # 重新加载活跃会话
                    loaded_count = position_manager.grid_manager._load_active_sessions()
                    logger.info(f"  ✓ 重新加载 {loaded_count} 个活跃会话")
                    results['grid_sessions_loaded'] = loaded_count
                else:
                    logger.info("  → 网格交易管理器不存在,初始化...")
                    position_manager.init_grid_manager(trading_executor)
                    logger.info("  ✓ 网格交易管理器初始化完成")
                    results['grid_sessions_loaded'] = 0
            except Exception as e:
                logger.error(f"  ✗ 网格交易初始化失败: {str(e)}")
                results['errors'].append(f"网格交易初始化失败: {str(e)}")
        else:
            logger.info("  ○ 跳过网格交易(未启用)")
            results['grid_sessions_loaded'] = None

        # 步骤8: 触发Web数据全量刷新 (可配置)
        logger.info("[8/10] Web刷新")
        if config.ENABLE_WEB_REFRESH_AFTER_REINIT:
            refresh_result = trigger_web_data_refresh(results)
            results['web_refresh'] = refresh_result
            if refresh_result['success']:
                logger.info(f"✓ Web刷新成功({refresh_result['refreshed_stocks']}只)")
            else:
                logger.warning(f"⚠ Web刷新失败:{refresh_result.get('error', '')[:30]}")
        else:
            logger.info("○ 跳过Web(已禁用)")
            results['web_refresh'] = None

        # 步骤9: 开盘持仓与净值快照
        # 必须排在持仓同步(步骤6)之后：此时 xtdata/xttrader 刚重连完成、
        # 持仓已从 QMT 刷新，快照取到的才是当日开盘的真实状态。
        # 这份 open 快照是当日持仓对账与日内盈亏的唯一基准 ——
        # positions 表会被覆盖写，不能用它回溯。
        logger.info("[9/10] 开盘快照")
        if getattr(config, 'ENABLE_SETTLEMENT_SNAPSHOT', True):
            try:
                import settlement_db
                from position_manager import get_position_manager

                settlement_db.ensure_schema()
                snapshot_pm = get_position_manager()
                snap_rows, snap_equity_ok, snap_complete = _take_open_snapshot_with_retry(snapshot_pm)
                results['snapshot_complete'] = snap_complete
                results['snapshot_positions'] = snap_rows
                results['snapshot_equity_ok'] = snap_equity_ok
                if not snap_complete:
                    results['errors'].append(
                        f"开盘快照不完整(持仓={snap_rows}, 净值={snap_equity_ok})")
                notify = logger.info if snap_complete else logger.warning
                notify(f"{'✓' if snap_complete else '⚠'} 开盘快照: 持仓{snap_rows}只, "
                       f"净值{'成功' if snap_equity_ok else '失败'}, "
                       f"基准{'完整' if snap_complete else '待复核或不完整'}, "
                       f"财务状态={settlement_db.read_open_validation()['status']}")
            except Exception as e:
                logger.error(f"✗ 开盘快照失败: {str(e)}")
                results['errors'].append(f"开盘快照失败: {str(e)}")
        else:
            logger.info("○ 跳过快照(已禁用)")
            results['snapshot_positions'] = None

        # 步骤10: 记录同步历史
        logger.info("[10/10] 记录历史")
        execution_time = int((time.time() - start_time) * 1000)
        results['execution_time_ms'] = execution_time
        record_sync_history(results)
        logger.info("✓ 已记录")

        logger.info("=" * 50)
        results['status'] = 'partial' if results['errors'] else 'success'
        (logger.warning if results['errors'] else logger.info)(
            f"盘前同步{'部分完成' if results['errors'] else '完成'}({execution_time}ms)")
        logger.info("=" * 50)

        return results

    except Exception as e:
        error_msg = f"盘前同步异常: {str(e)}"
        results['errors'].append(error_msg)
        logger.error(error_msg, exc_info=True)
        record_sync_history(results)
        raise


def sync_special_switches():
    """
    同步特殊开关到数据库

    返回: 成功同步的开关数量
    """
    count = 0
    config_manager = get_config_manager()

    # 1. ENABLE_AUTO_TRADING
    try:
        memory_value = config.ENABLE_AUTO_TRADING
        db_value = config_manager.load_config('ENABLE_AUTO_TRADING', None)

        if db_value is None:
            config_manager.save_config('ENABLE_AUTO_TRADING', memory_value, 'bool', '自动交易总开关')
            logger.info(f"  ✓ ENABLE_AUTO_TRADING: {memory_value} (初始化)")
        elif db_value != memory_value:
            config_manager.save_config('ENABLE_AUTO_TRADING', memory_value, 'bool', '自动交易总开关')
            logger.info(f"  ✓ ENABLE_AUTO_TRADING: {db_value}→{memory_value} (修复)")
        else:
            logger.info(f"  ✓ ENABLE_AUTO_TRADING: {memory_value}")

        count += 1
    except Exception as e:
        logger.error(f"同步ENABLE_AUTO_TRADING失败: {e}")

    # 2. ENABLE_SIMULATION_MODE
    try:
        memory_value = getattr(config, 'ENABLE_SIMULATION_MODE', False)
        db_value = config_manager.load_config('ENABLE_SIMULATION_MODE', None)

        if db_value is None:
            config_manager.save_config('ENABLE_SIMULATION_MODE', memory_value, 'bool', '模拟/实盘模式')
            logger.info(f"  ✓ ENABLE_SIMULATION_MODE: {memory_value} (初始化)")
        elif db_value != memory_value:
            config_manager.save_config('ENABLE_SIMULATION_MODE', memory_value, 'bool', '模拟/实盘模式')
            logger.info(f"  ✓ ENABLE_SIMULATION_MODE: {db_value}→{memory_value} (修复)")
        else:
            logger.info(f"  ✓ ENABLE_SIMULATION_MODE: {memory_value}")

        count += 1
    except Exception as e:
        logger.error(f"同步ENABLE_SIMULATION_MODE失败: {e}")

    return count


def reinit_xtquant_data():
    """
    重新初始化xtquant行情接口

    策略:
    1. 检查当前连接状态
    2. 尝试reconnect
    3. 验证连接可用性
    4. 优雅处理失败情况

    返回: bool 成功/失败
    """
    try:
        from position_manager import get_position_manager

        position_manager = get_position_manager()
        if getattr(config, 'ENABLE_QMT_IPC_FALLBACK', False):
            from data_manager import get_data_manager
            data_manager = get_data_manager()
            if data_manager.xt is None:
                data_manager.reinit_xtquant()
            connected = bool(data_manager.xt is not None and data_manager.xt.connect())
            if connected:
                data_manager._subscribe_stocks_to_xtdata(config.STOCK_POOL)
                logger.info("  ✓ IPC 行情心跳正常，已恢复股票池订阅")
            else:
                logger.warning("  ⚠ IPC 行情心跳不可用，等待大 QMT 脚本恢复")
            return connected
        qmt_trader = position_manager.qmt_trader

        # 步骤1: 检查现有连接状态
        current_status = "已连接" if getattr(qmt_trader, 'xtdata_connected', False) else "未连接"
        logger.info(f"  → 当前状态: {current_status}")

        # 步骤2: 执行reconnect (通过qmt_trader)
        logger.info("  → 使用qmt_trader重连xtdata...")
        try:
            # 临时禁用hello消息
            if qmt_trader.xtdata:
                original_hello = getattr(qmt_trader.xtdata, 'enable_hello', True)
                qmt_trader.xtdata.enable_hello = False
            else:
                original_hello = None

            reconnect_result = qmt_trader.reconnect_xtdata()

            # 恢复设置
            if original_hello is not None and qmt_trader.xtdata:
                qmt_trader.xtdata.enable_hello = original_hello

            if not reconnect_result:
                logger.warning("  ⚠ 行情接口reconnect返回失败(不阻止继续)")
                return True  # 不阻止流程

            logger.info("  ✓ reconnect执行成功")

        except Exception as e:
            logger.error(f"  ✗ reconnect调用异常: {e}")
            logger.warning("  ⚠ 行情接口初始化失败(不阻止继续)")
            return True  # 不阻止流程

        # 步骤3: 验证连接可用性
        logger.info("  → 验证连接可用性...")
        try:
            verify_result = qmt_trader.verify_xtdata_connection()

            if verify_result:
                logger.info("  ✓ 连接验证通过 (数据可用)")
                return True
            else:
                # 验证失败但不是致命错误
                logger.info("  ○ 连接已建立但数据验证未通过 (可能非交易时间)")
                return True  # 仍然返回成功,因为连接已建立

        except Exception as e:
            logger.warning(f"  ⚠ 连接验证异常: {e}")
            return True  # 验证异常不影响连接建立

    except ImportError as e:
        logger.error(f"  ✗ 导入模块失败: {e}")
        return False
    except Exception as e:
        logger.error(f"  ✗ 初始化过程异常: {e}", exc_info=True)
        return False


def reinit_xtquant_trader():
    """
    重新初始化xtquant交易接口

    设计理念: 先检测现有连接，避免无谓地断开正常连接
    - 若 xttrader 已连通 (ping 成功)，仅同步状态标记，跳过 connect()
    - 若 xttrader 已断连，则调用 connect() 重建连接
    这样解决了 QMT 持续运行时盘前初始化反而杀掉连接的问题

    返回: bool 成功/失败
    """
    try:
        from position_manager import get_position_manager

        position_manager = get_position_manager()

        # 检查 qmt_trader 对象
        if not hasattr(position_manager, 'qmt_trader') or not position_manager.qmt_trader:
            logger.info("  ○ qmt_trader未初始化,跳过交易接口初始化")
            return True

        qmt_trader = position_manager.qmt_trader

        # 🔧 Fix: 先 ping 检测现有连接，避免在连接正常时无谓 stop() + connect()
        # 历史问题: connect() 会先 stop() 旧连接，stop() 后立即重连，QMT 可能返回 -1
        logger.info("  → 探测现有 xttrader 连接状态...")
        ping_ok = False
        try:
            ping_ok = qmt_trader.ping_xttrader()
        except Exception as pe:
            logger.warning(f"  ⚠ ping_xttrader 异常: {pe}")
            ping_ok = False

        if ping_ok:
            # 连接正常，无需 connect()；但仍需确认交易主推订阅和回调链路可用。
            logger.info("  ✓ xttrader 同步查询正常，跳过 connect()（保留现有连接）")
            ensure_push_ready = getattr(qmt_trader, 'ensure_trade_push_ready', None)
            if callable(ensure_push_ready) and not ensure_push_ready():
                position_manager.qmt_connected = False
                logger.warning("  ⚠ xttrader 交易主推订阅未恢复，已标记 qmt_connected=False")
                return False
            position_manager.qmt_connected = True
            try:
                if hasattr(position_manager, '_on_trade_callback'):
                    qmt_trader.register_trade_callback(position_manager._on_trade_callback)
                    logger.info("  ✓ 已确认 trade_callback")
                if hasattr(position_manager, '_on_order_callback') and hasattr(qmt_trader, 'register_order_callback'):
                    qmt_trader.register_order_callback(position_manager._on_order_callback)
                    logger.info("  ✓ 已确认 order_callback")
                if hasattr(position_manager, '_on_qmt_disconnect'):
                    qmt_trader.register_disconnect_callback(position_manager._on_qmt_disconnect)
                    logger.info("  ✓ 已确认 disconnect_callback")
            except Exception as cb_e:
                position_manager.qmt_connected = False
                logger.warning(f"  ⚠ 重新注册 xttrader 回调失败，已标记断连: {cb_e}")
                return False
            return True

        # 连接不正常，才执行重连
        logger.info("  → xttrader 未连通，调用 qmt_trader.connect() 重新连接...")

        try:
            connect_result = qmt_trader.connect()

            if connect_result is None:
                logger.warning("  ⚠ 交易接口连接失败 (connect返回None)")
                # connect() 已将 xt_trader 置 None，必须同步标记 qmt_connected=False
                # 否则持仓监控线程看到 qmt_connected=True 以为连接正常，永不触发自动重连
                position_manager.qmt_connected = False
                logger.warning("  ⚠ 已标记 qmt_connected=False，持仓监控线程将在冷却后自动重连")
                return False
            else:
                logger.info("  ✓ 交易接口连接成功")
                # 成功后同步更新状态并重新注册回调，避免回调丢失
                position_manager.qmt_connected = True
                try:
                    if hasattr(position_manager, '_on_trade_callback'):
                        qmt_trader.register_trade_callback(position_manager._on_trade_callback)
                        logger.info("  ✓ 已重新注册 trade_callback")
                except Exception as cb_e:
                    logger.warning(f"  ⚠ 重新注册 trade_callback 失败(非致命): {cb_e}")
                try:
                    if hasattr(position_manager, '_on_order_callback') and hasattr(qmt_trader, 'register_order_callback'):
                        qmt_trader.register_order_callback(position_manager._on_order_callback)
                        logger.info("  ✓ 已重新注册 order_callback")
                except Exception as cb_e:
                    logger.warning(f"  ⚠ 重新注册 order_callback 失败(非致命): {cb_e}")
                try:
                    if hasattr(position_manager, '_on_qmt_disconnect'):
                        qmt_trader.register_disconnect_callback(position_manager._on_qmt_disconnect)
                        logger.info("  ✓ 已重新注册 disconnect_callback")
                except Exception as cb_e:
                    logger.warning(f"  ⚠ 重新注册 disconnect_callback 失败(非致命): {cb_e}")
                return True

        except Exception as e:
            logger.warning(f"  ⚠ 连接过程异常: {e}")
            # connect() 抛异常也意味着 xt_trader 状态不可信，标记断连
            position_manager.qmt_connected = False
            logger.warning("  ⚠ 连接异常，已标记 qmt_connected=False，监控线程将自动重连")
            return False

    except ImportError as e:
        logger.error(f"  ✗ 导入模块失败: {e}")
        return False
    except Exception as e:
        logger.error(f"  ✗ 初始化过程异常: {e}", exc_info=True)
        return False


def verify_xtquant_connections():
    """
    验证xtquant连接状态

    返回: dict 连接状态
    """
    status = {
        'xtdata': '未知',
        'xttrader': '未知'
    }

    # 验证 xtdata
    try:
        from data_manager import get_data_manager
        data_manager = get_data_manager()

        if data_manager.xt:
            verify_result = data_manager._verify_connection()
            status['xtdata'] = '正常' if verify_result else '异常'
        else:
            status['xtdata'] = '未初始化'
    except Exception as e:
        logger.error(f"验证xtdata状态失败: {e}")
        status['xtdata'] = '异常'

    # 验证 xttrader (使用position_manager.qmt_trader)
    try:
        from position_manager import get_position_manager
        position_manager = get_position_manager()

        if hasattr(position_manager, 'qmt_trader') and position_manager.qmt_trader:
            qmt_trader = position_manager.qmt_trader

            if getattr(config, 'ENABLE_QMT_IPC_FALLBACK', False):
                status['xttrader'] = '正常' if qmt_trader.ping_xttrader() else '未连接'
            elif hasattr(qmt_trader, 'xt_trader') and qmt_trader.xt_trader:
                # 尝试查询账户资产来验证连接
                try:
                    if hasattr(qmt_trader.xt_trader, 'query_stock_asset') and hasattr(qmt_trader, 'acc'):
                        asset = qmt_trader.xt_trader.query_stock_asset(qmt_trader.acc)
                        status['xttrader'] = '正常' if asset else '未连接'
                    else:
                        status['xttrader'] = '无法验证'
                except Exception:
                    status['xttrader'] = '异常'
            else:
                status['xttrader'] = '未连接'
        else:
            status['xttrader'] = '未初始化'

    except Exception as e:
        logger.error(f"验证xttrader状态失败: {e}")
        status['xttrader'] = '异常'

    return status


def trigger_web_data_refresh(sync_results):
    """
    触发Web界面数据全量刷新

    策略:
    1. 检查接口初始化是否成功
    2. 调用position_manager全量刷新
    3. 更新data_version触发前端更新
    4. 返回刷新结果

    参数:
        sync_results: 同步结果字典

    返回: dict包含success, refreshed_stocks, error等信息
    """
    result = {
        'success': False,
        'refreshed_stocks': 0,
        'error': None
    }

    try:
        # 步骤1: 检查接口初始化状态
        xtdata_ok = sync_results.get('xtdata_reconnected')
        xttrader_ok = sync_results.get('xttrader_reconnected')

        if xtdata_ok is False and xttrader_ok is False:
            result['error'] = "xtquant接口初始化失败,跳过刷新"
            logger.warning(f"  → {result['error']}")
            return result

        # 步骤2: 获取position_manager
        from position_manager import get_position_manager
        position_manager = get_position_manager()

        # 步骤3: 执行全量数据刷新
        logger.info("  → 执行全量持仓数据刷新...")

        if config.ENABLE_SIMULATION_MODE:
            # 模拟模式: 全量刷新模拟数据
            position_manager._full_refresh_simulation_data()
            logger.info("  → 模拟模式全量刷新完成")
        else:
            # 实盘模式: 从QMT获取最新持仓
            positions = position_manager.get_all_positions_with_all_fields()
            result['refreshed_stocks'] = len(positions)
            logger.info(f"  → 实盘模式刷新了{len(positions)}只股票")

        # 步骤4: 更新data_version
        position_manager.increment_data_version()
        logger.info("  → data_version已更新,前端将获取最新数据")

        result['success'] = True
        result['refreshed_stocks'] = len(position_manager.get_all_positions_with_all_fields())

        return result

    except Exception as e:
        error_msg = f"Web数据刷新异常: {str(e)}"
        result['error'] = error_msg
        logger.error(error_msg, exc_info=True)
        return result


def record_sync_history(results):
    """记录同步历史到数据库"""
    conn = None
    try:
        conn = sqlite3.connect(config.DB_PATH, check_same_thread=False)
        cursor = conn.cursor()

        cursor.execute('''
            INSERT INTO premarket_sync_history
            (sync_time, configs_synced, switches_synced, xtdata_reconnected,
             xttrader_reconnected, connection_status, positions_synced,
             errors, execution_time_ms)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (
            results['timestamp'],
            results['configs_synced'],
            results['switches_synced'],
            results['xtdata_reconnected'],
            results['xttrader_reconnected'],
            json.dumps(results['connection_status'], ensure_ascii=False),
            results['positions_synced'],
            json.dumps(results['errors'], ensure_ascii=False),
            results.get('execution_time_ms', 0)
        ))

        conn.commit()
    except Exception as e:
        logger.error(f"记录同步历史失败: {e}")
    finally:
        # 见 save_persisted_schedule 中同类修复：不显式关闭会泄漏写事务并持锁。
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def start_premarket_sync_scheduler():
    """启动盘前同步调度器"""
    global _scheduler

    if _scheduler is None:
        _scheduler = PreMarketSyncScheduler()
        _scheduler.start()
    else:
        logger.warning("盘前同步调度器已经在运行")


def stop_premarket_sync_scheduler():
    """停止盘前同步调度器"""
    global _scheduler

    if _scheduler:
        _scheduler.stop()
        _scheduler = None
    else:
        logger.warning("盘前同步调度器未运行")
