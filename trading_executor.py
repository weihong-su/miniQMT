"""
交易执行模块，负责执行交易指令
"""
import time
import logging
from datetime import datetime
import threading
import pandas as pd
import numpy as np
import sqlite3
from xtquant import xtdata as xt
from xtquant import xttrader as xtt
from xtquant import xtconstant as xtc

import config
import Methods
import settlement_db
from logger import get_logger, log_throttled, reset_log_throttle
from order_utils import is_restricted_stop_loss
from data_manager import get_data_manager
from position_manager import get_position_manager

# 获取logger
logger = get_logger("trading_executor")

# 常量定义，替代枚举类型
DIRECTION_BUY = 48   # 买入方向
DIRECTION_SELL = 49  # 卖出方向

class TradingExecutor:
    """ 交易执行类，负责执行交易指令   """
    """处理Web页面来的模拟/实盘交易指令"""
    """维护虚拟账户以实现模拟盘交易功能"""
    
    def __init__(self):
        """初始化交易执行器"""
        self.data_manager = get_data_manager()
        self.position_manager = get_position_manager()
        self.conn = self.data_manager.conn
        
        # 交易API客户端
        self.trader = None
        
        # 初始化迅投交易API
        self._init_xttrader()
        
        # 回调字典，用于存储订单状态变化回调
        self.callbacks = {}
        
        # 委托记录缓存
        self.order_cache = {}
        
        # 交易锁，防止并发交易
        self.trade_lock = threading.Lock()
        self._trade_record_lock = threading.RLock()
        
        # 模拟交易订单ID计数器
        self.sim_order_counter = 0
        
        # 模拟账户资金 - 新增
        self.init_simulation_account()
        
        # 调试模式标志 - 新增
        self.debug_mode = True
        self._unknown_order_submissions = {}

    def init_simulation_account(self, balance=1000000):
        """初始化模拟账户资金，在测试中使用"""
        try:
            # 检查是否为模拟交易模式
            if not hasattr(config, 'ENABLE_SIMULATION_MODE') or not config.ENABLE_SIMULATION_MODE:
                logger.debug("实盘模式，跳过模拟账户初始化")
                return False
                
            # 记录初始模拟资金到日志
            logger.info(f"初始化模拟账户，初始资金: {balance:.2f}")
            
            # 设置模拟账户资金
            self.simulation_balance = balance
            
            # 如果需要，可以将此值保存到某个位置，以便其他模块访问
            if hasattr(config, "SIMULATION_BALANCE"):
                config.SIMULATION_BALANCE = balance
            
            return True
        except Exception as e:
            logger.error(f"初始化模拟账户出错: {str(e)}")
            return False

    def _unknown_order_key(self, stock_code, side):
        return (str(stock_code), str(side).upper())

    def _unknown_order_submissions_map(self):
        if not hasattr(self, '_unknown_order_submissions'):
            self._unknown_order_submissions = {}
        return self._unknown_order_submissions

    def _has_recent_unknown_order_submission(self, stock_code, side):
        cooldown = float(getattr(config, 'ASYNC_ORDER_UNKNOWN_COOLDOWN_SECONDS', 300))
        submissions = self._unknown_order_submissions_map()
        key = self._unknown_order_key(stock_code, side)
        info = submissions.get(key)
        if not info:
            return False
        if cooldown <= 0 and str(side).upper() != 'BUY' and not info.get('request_id'):
            return False

        seq = info.get('seq')
        qmt_trader = getattr(self.position_manager, 'qmt_trader', None)
        mapped_order_id = None
        if info.get('request_id') and callable(getattr(qmt_trader, 'get_request', None)):
            try:
                receipt = qmt_trader.get_request(info['request_id'])
                if receipt:
                    mapped_order_id = -1 if receipt.get('status') in ('error', 'rejected') else receipt.get('order_id')
            except Exception:
                pass
        get_cached = getattr(self.position_manager, '_get_cached_order_id_mapping', None)
        if not mapped_order_id and callable(get_cached) and not type(get_cached).__module__.startswith('unittest.mock'):
            try:
                mapped_order_id = get_cached(seq)
            except Exception as e:
                logger.debug(f"读取未知委托迟到映射失败: {e}")
        if not mapped_order_id and qmt_trader:
            order_id_map = getattr(qmt_trader, 'order_id_map', {}) or {}
            for seq_key in (seq, str(seq)):
                if seq_key in order_id_map:
                    mapped_order_id = order_id_map[seq_key]
                    break
        if mapped_order_id:
            logger.info(
                f"[E_ORDER_UNKNOWN_RESOLVED] {side} {stock_code} 的未知委托已收到order_id，"
                f"请求序号={seq}, 委托号={mapped_order_id}"
            )
            self._register_resolved_unknown_order_submission(stock_code, side, mapped_order_id, info)
            submissions.pop(key, None)
            return False

        elapsed = time.time() - info.get('timestamp', 0)
        if elapsed < cooldown:
            remaining = int(cooldown - elapsed)
            logger.warning(
                f"[E_ORDER_UNKNOWN_GUARD] {side} {stock_code} 存在未确认异步委托，"
                f"请求序号={seq}, volume={info.get('volume')}, price={info.get('price')}, "
                f"strategy={info.get('strategy')}, 剩余冷却{remaining}秒，拒绝重复提交"
            )
            return True

        if str(side).upper() == 'BUY' or info.get('request_id'):
            logger.warning(f"[E_ORDER_UNKNOWN_GUARD] {stock_code} 委托结果仍未知，等待只读核对")
            return True
        submissions.pop(key, None)
        return False

    def _mark_unknown_order_submission(self, stock_code, side, seq, price, volume, strategy,
                                       signal_type=None, signal_info=None, request_id=None):
        self._unknown_order_submissions_map()[self._unknown_order_key(stock_code, side)] = {
            'seq': seq,
            'timestamp': time.time(),
            'price': price,
            'volume': volume,
            'strategy': strategy,
            'signal_type': signal_type,
            'signal_info': dict(signal_info or {}),
            'request_id': request_id,
        }

    def _order_query_match_price(self, price_type, price):
        """仅固定价委托用价格辅助反查；市价/最优价委托由QMT回填实际价格。"""
        try:
            fixed_price_type = int(price_type) == 11
            price_value = float(price)
        except (TypeError, ValueError):
            return None
        if fixed_price_type and price_value > 0:
            return price_value
        return None

    def _quote_api(self):
        """IPC 行情直接读取大 QMT 导出，不反向连接失效的本地服务。"""
        if (getattr(config, 'ENABLE_QMT_IPC_FALLBACK', False) or
                getattr(config, 'ENABLE_XTQUANT_MANAGER', False)):
            api = getattr(self.data_manager, 'xt', None)
            if api is None:
                from data_manager import _create_xtdata
                api = _create_xtdata()
                self.data_manager.xt = api
            return api
        return xt

    def _clamp_order_price_to_daily_limits(self, stock_code, price, side):
        """把限价委托价夹到当日涨跌停区间内。

        改用限价委托(price_type=11)后，委托价会原样送到交易所。若取价快照过期，
        或滑点把价格推出区间（例如跌停时"买三价-0.01"低于跌停价），交易所会直接
        废单。涨跌停价取自 xtdata.get_instrument_detail，主板/创业板/科创板/北交所
        与 ST 股自动正确。夹取时预留滑点余量，保证滑点后仍落在区间内。
        """
        try:
            price_value = float(price)
        except (TypeError, ValueError):
            return price

        try:
            detail = self._quote_api().get_instrument_detail(stock_code)
            up_stop = float((detail or {}).get('UpStopPrice') or 0)
            down_stop = float((detail or {}).get('DownStopPrice') or 0)
        except Exception as e:
            logger.warning(f"{stock_code} 获取涨跌停价失败，保持原价 {price_value:.2f}: {e}")
            return price

        if up_stop <= 0 or down_stop <= 0:
            return price

        try:
            slippage = abs(float(getattr(self.position_manager.qmt_trader, 'slippage', 0.0) or 0.0))
        except (TypeError, ValueError):
            slippage = 0.0

        lower = down_stop + slippage
        upper = up_stop - slippage
        if lower > upper:
            lower, upper = down_stop, up_stop

        clamped = min(max(price_value, lower), upper)
        if abs(clamped - price_value) > 1e-9:
            logger.warning(
                f"{stock_code} {side}委托价 {price_value:.2f} 超出当日涨跌停区间 "
                f"[{down_stop:.2f}, {up_stop:.2f}]，已夹取为 {clamped:.2f}"
            )
        return clamped

    def _register_resolved_unknown_order_submission(self, stock_code, side, order_id, info):
        """未知异步委托迟到映射后，补齐最小订单缓存和本地跟踪。"""
        try:
            price = float(info.get('price') or 0)
        except (TypeError, ValueError):
            price = 0.0
        try:
            volume = int(float(info.get('volume') or 0))
        except (TypeError, ValueError):
            volume = 0

        order_key = str(order_id)
        with self._buy_risk_lock:
            for key, entry in list(self.order_cache.items()):
                if (entry.get('risk_reservation') and
                        ((info.get('seq') is not None and str(entry.get('risk_order_id')) == str(info['seq'])) or
                         (info.get('request_id') and entry.get('gateway_request_id') == info['request_id'])) and
                        entry.get('stock_code') == str(stock_code).split('.')[0]):
                    if str(order_id) == '-1':
                        self.order_cache.pop(key, None)
                    else:
                        entry['risk_order_id'] = order_id
        if str(order_id) == '-1':
            return
        self.order_cache.setdefault(order_key, {
            'stock_code': str(stock_code).split('.')[0],
            'strategy': info.get('strategy') or 'default',
            'trade_type': str(side).upper(),
            'price': price,
            'volume': volume,
            'order_time': datetime.now(),
            'amount': price * volume,
        })

        signal_type = info.get('signal_type')
        signal_info = info.get('signal_info') or {}
        track_order = getattr(self.position_manager, 'track_order', None)
        if signal_type and signal_info and callable(track_order):
            try:
                tracking_info = dict(signal_info)
                tracking_info.setdefault('order_side', str(side).upper())
                tracking_info['volume'] = volume
                tracking_info.setdefault('current_price', price)
                track_order(
                    stock_code=stock_code,
                    order_id=order_key,
                    signal_type=signal_type,
                    signal_info=tracking_info
                )
            except Exception as e:
                logger.warning(f"补齐未知委托跟踪失败（不影响order_id映射）: {e}")

    def _clear_unknown_order_submission(self, stock_code, side):
        self._unknown_order_submissions_map().pop(self._unknown_order_key(stock_code, side), None)

    def _ensure_trade_push_ready_before_submit(self, stock_code, side):
        qmt_trader = getattr(self.position_manager, 'qmt_trader', None)
        ensure_push_ready = getattr(qmt_trader, 'ensure_trade_push_ready', None)
        if not callable(ensure_push_ready):
            return True
        try:
            if ensure_push_ready():
                return True
            logger.error(
                f"[E_ORDER_PUSH_NOT_READY] {side} {stock_code} 下单前交易主推订阅不可用，"
                f"拒绝提交实盘委托"
            )
            return False
        except Exception as e:
            logger.error(f"[E_ORDER_PUSH_NOT_READY] {side} {stock_code} 下单前确认交易主推异常: {e}")
            return False

    def _init_xttrader(self):
        """初始化迅投交易API"""
        try:
            # 从配置获取账户信息
            account_config = config.get_account_config()
            self.account_id = account_config.get('account_id', '')
            self.account_type = account_config.get('account_type', 'STOCK')
            
            if not self.account_id:
                logger.warning("未配置交易账户ID，交易功能将不可用")
                return
            
            # 打印可用的交易API方法，便于调试
            # logger.info(f"xtquant.xttrader支持的方法: {[f for f in dir(xtt) if not f.startswith('_')]}")
            
            # 检查可能的交易API初始化方法
            if hasattr(xtt, 'create_trader'):
                # 尝试创建交易API客户端
                self.trader = xtt.create_trader()
                logger.info("使用create_trader()创建交易API客户端")
                
                # 登录账户
                result = self.trader.login(self.account_id, self.account_type)
                logger.info(f"登录账户结果: {result}")
                
                # 等待账户连接
                is_connected = False
                for _ in range(5):
                    if hasattr(self.trader, 'is_connected') and self.trader.is_connected():
                        is_connected = True
                        logger.info(f"交易账户 {self.account_id} 连接成功")
                        break
                    time.sleep(1)
                
                if not is_connected:
                    logger.warning(f"交易账户 {self.account_id} 连接状态未确认")

            elif hasattr(xtt, 'connect'):
                # 尝试直接连接
                result = xtt.connect()
                logger.info(f"使用connect()连接交易API，结果: {result}")
                
                # 添加账户
                if hasattr(xtt, 'add_account'):
                    result = xtt.add_account(self.account_type, self.account_id)
                    logger.info(f"添加账户结果: {result}")
                    
                    # 注册回调函数
                    self._register_callbacks()
                    
            else:
                # 尝试其他可能的初始化方法
                init_methods = [m for m in dir(xtt) if m.lower() in ["start", "initialize", "login"]]
                
                if init_methods:
                    logger.info(f"找到可能的初始化方法: {init_methods}")
                    # 尝试第一个可能的方法
                    method_name = init_methods[0]
                    init_method = getattr(xtt, method_name)
                    
                    if method_name.lower() == "start":
                        # start方法可能不需要参数
                        result = init_method()
                        logger.info(f"调用 {method_name} 方法初始化交易API，结果: {result}")
                        
                        # 尝试添加账户
                        if hasattr(xtt, 'add_account'):
                            result = xtt.add_account(self.account_type, self.account_id)
                            logger.info(f"添加账户结果: {result}")
                    else:
                        # 其他方法可能需要账户参数
                        try:
                            result = init_method(self.account_id, self.account_type)
                            logger.info(f"调用 {method_name} 方法初始化交易API，结果: {result}")
                        except TypeError:
                            # 如果参数不匹配，尝试不带参数
                            result = init_method()
                            logger.info(f"无参数调用 {method_name} 方法初始化交易API，结果: {result}")
                    
                    # 注册回调函数
                    self._register_callbacks()
                # else:
                #     logger.error("未找到可用的交易API初始化方法")
            
            # Retry logic if initial connection fails
            if not (self.trader and hasattr(self.trader, 'is_connected') and self.trader.is_connected()) and hasattr(xtt, 'connect'):
                max_retries = 3
                retry_delay = 5  # seconds
                for attempt in range(max_retries):
                    logger.info(f"尝试重新连接交易API (尝试 {attempt + 1}/{max_retries})")
                    result = xtt.connect()
                    if result == 0:
                        logger.info("重新连接成功")
                        if hasattr(xtt, 'add_account'):
                            xtt.add_account(self.account_type, self.account_id)
                            self._register_callbacks()
                        break
                    else:
                        logger.warning(f"重新连接失败，{retry_delay}秒后重试")
                        time.sleep(retry_delay)

        except Exception as e:
            logger.error(f"初始化交易API出错: {str(e)}")
    
    def _trade_callback(self, callback_type, data):
        """统一的交易回调函数"""
        try:
            if callback_type == "order":
                self._on_order_callback(data)
            elif callback_type == "deal":
                self._on_deal_callback(data)
            elif callback_type == "account":
                self._on_account_callback(data)
            elif callback_type == "position":
                self._on_position_callback(data)
            elif callback_type == "error":
                self._on_error_callback(data)
            else:
                logger.warning(f"收到未知类型的回调: {callback_type}")
                
        except Exception as e:
            logger.error(f"处理交易回调时出错: {str(e)}")
    
    def _register_callbacks(self):
        """注册交易回调函数"""
        try:
            # 注册成交回调
            if hasattr(xtt, 'register_callback'):
                xtt.register_callback('deal_callback', self._on_deal_callback)
                # 注册委托回调
                xtt.register_callback('order_callback', self._on_order_callback)
                # 注册账户资金回调
                xtt.register_callback('account_callback', self._on_account_callback)
                # 注册持仓回调
                xtt.register_callback('position_callback', self._on_position_callback)
                # 注册错误回调
                xtt.register_callback('error_callback', self._on_error_callback)
                
                logger.info("交易回调函数注册成功")
            elif hasattr(xtt, 'set_callback'):
                # 另一种可能的回调注册方法
                xtt.set_callback(self._trade_callback)
                logger.info("设置统一回调函数成功")
            elif self.trader and hasattr(self.trader, 'set_callback'):
                # 对象方法的回调注册
                self.trader.set_callback(self._trade_callback)
                logger.info("设置交易对象回调函数成功")
            else:
                logger.warning("未找到支持的回调注册方法")
            
        except Exception as e:
            logger.error(f"注册交易回调函数出错: {str(e)}")
    
    def _on_deal_callback(self, deal_info):
        """
        成交回调函数
        
        参数:
        deal_info: 成交信息对象
        """
        try:
            # 检查是否为模拟交易模式
            if hasattr(config, 'ENABLE_SIMULATION_MODE') and config.ENABLE_SIMULATION_MODE:
                logger.info("模拟交易模式，忽略成交回调")
                return

            logger.info(f"收到成交回调: {deal_info.m_strInstrumentID}, 成交价: {deal_info.m_dPrice:.2f}, 成交量: {deal_info.m_nVolume}")
            
            # 提取成交信息
            stock_code = deal_info.m_strInstrumentID
            trade_type = 'BUY' if deal_info.m_nDirection == DIRECTION_BUY else 'SELL'
            price = deal_info.m_dPrice
            volume = deal_info.m_nVolume
            amount = price * volume
            trade_id = deal_info.m_strTradeID
            commission = deal_info.m_dComssion
            trade_time = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            order_id = deal_info.m_strOrderID

            strategy = self._get_order_strategy(order_id)
            grid_manager = getattr(self.position_manager, 'grid_manager', None)
            defer_grid_record = self._should_defer_trade_record_until_deal(strategy, is_simulation=False)
            if (not defer_grid_record and grid_manager
                    and getattr(config, 'ENABLE_GRID_TRADING', False)
                    and getattr(config, 'GRID_CONFIRM_LIVE_ORDER_BY_DEAL', True)):
                pending_orders = getattr(grid_manager, 'pending_grid_orders', {})
                if isinstance(pending_orders, dict) and str(order_id) in pending_orders:
                    strategy = getattr(config, 'GRID_STRATEGY_NAME', 'grid')
                    defer_grid_record = True

            grid_handled = False
            if getattr(config, 'ENABLE_GRID_TRADING', False) and grid_manager:
                try:
                    grid_handled = bool(grid_manager.handle_deal_callback(deal_info))
                except Exception as grid_err:
                    logger.warning(f"网格成交确认处理失败: {grid_err}")

            if defer_grid_record:
                if str(strategy) == getattr(config, 'GRID_STRATEGY_NAME', 'grid'):
                    if not grid_handled:
                        logger.warning(
                            f"实盘网格成交回报未匹配待确认委托，跳过通用交易流水写入: "
                            f"委托号={order_id}, 流水号={trade_id}"
                        )
                else:
                    self.record_live_deal_after_confirmation(deal_info)
            else:
                self._save_trade_record(
                    stock_code, trade_time, trade_type, price, volume, amount,
                    trade_id, commission, strategy, placeholder_order_id=order_id
                )

            # 更新持仓信息
            self._update_position_after_trade(stock_code, trade_type, price, volume)

            # 执行回调函数
            if trade_id in self.callbacks:
                callback_fn = self.callbacks.pop(trade_id)
                callback_fn(deal_info)

        except Exception as e:
            logger.error(f"处理成交回调时出错: {str(e)}")

    def _on_order_callback(self, order_info):
        """
        委托回调函数

        参数:
        order_info: 委托信息对象
        """
        try:
            order_id = order_info.m_strOrderSysID
            stock_code = order_info.m_strInstrumentID
            status = order_info.m_nOrderStatus

            # 缓存委托记录
            existing_order_info = self._get_order_cache_entry(order_id)
            if isinstance(existing_order_info, dict):
                cached_order_info = dict(existing_order_info)
                cached_order_info['raw_order_info'] = order_info
                cached_order_info['order_status'] = status
            else:
                cached_order_info = order_info
            self.order_cache[str(order_id)] = cached_order_info

            logger.info(
                f"收到委托回调: 股票代码={stock_code}, 委托号={order_id}, "
                f"委托状态={config.ORDER_STATUS_LABELS.get(status, '未知')}({status})"
            )

            # 如果委托已完成（已成、已撤、废单），移除回调
            grid_manager = getattr(self.position_manager, 'grid_manager', None)
            if getattr(config, 'ENABLE_GRID_TRADING', False) and grid_manager:
                try:
                    grid_manager.handle_order_callback(order_info, defer_reorder=True)
                except Exception as grid_err:
                    logger.warning(f"网格委托状态回调处理失败: {grid_err}")

            if status in [54, 56, 57]:
                if order_id in self.callbacks:
                    logger.debug(f"委托 {order_id} 已完成，移除回调")
                    # 不要在这里执行回调，因为成交回调会处理

        except Exception as e:
            logger.error(f"处理委托回调时出错: {str(e)}")

    def query_stock_orders(self):
        """查询当日委托，供网格启动对账使用。"""
        qmt_trader = getattr(self.position_manager, 'qmt_trader', None)
        if qmt_trader and hasattr(qmt_trader, 'query_stock_orders'):
            return qmt_trader.query_stock_orders()
        return []

    def query_stock_trades(self):
        """查询当日成交，供网格启动对账使用。"""
        qmt_trader = getattr(self.position_manager, 'qmt_trader', None)
        if qmt_trader and hasattr(qmt_trader, 'query_stock_trades'):
            return qmt_trader.query_stock_trades()
        return []

    def _on_account_callback(self, account_info):
        """
        账户资金回调函数

        参数:
        account_info: 账户资金信息对象
        """
        try:
            logger.debug(f"收到账户回调: 可用资金: {account_info.m_dAvailable:.2f}, 总资产: {account_info.m_dBalance:.2f}")

        except Exception as e:
            logger.error(f"处理账户回调时出错: {str(e)}")

    def _on_position_callback(self, position_info):
        """
        持仓回调函数
        
        参数:
        position_info: 持仓信息对象
        """
        try:
            stock_code = position_info.m_strInstrumentID
            volume = position_info.m_nVolume
            cost_price = position_info.m_dOpenPrice
            current_price = position_info.m_dLastPrice
            
            logger.debug(f"收到持仓回调: {stock_code}, 数量: {volume}, 成本价: {cost_price:.2f}, 当前价: {current_price:.2f}")
            
            # 更新持仓信息
            if volume > 0:
                self.position_manager.update_position(stock_code, volume, cost_price, current_price)
            else:
                # 如果数量为0，删除持仓记录
                self.position_manager.remove_position(stock_code)
                
        except Exception as e:
            logger.error(f"处理持仓回调时出错: {str(e)}")
    
    def _on_error_callback(self, error_info):
        """
        错误回调函数
        
        参数:
        error_info: 错误信息对象
        """
        try:
            logger.error(f"交易API错误: {error_info}")
            
        except Exception as e:
            logger.error(f"处理错误回调时出错: {str(e)}")

    def _get_order_cache_entry(self, order_id):
        """从委托缓存读取记录，兼容字符串和数字订单号。"""
        if order_id is None:
            return None
        candidates = [order_id, str(order_id)]
        try:
            candidates.append(int(order_id))
        except (TypeError, ValueError):
            pass
        for candidate in candidates:
            if candidate in self.order_cache:
                return self.order_cache[candidate]
        return None

    def _get_order_strategy(self, order_id, default='default'):
        """读取委托对应的策略名称。"""
        order_info = self._get_order_cache_entry(order_id)
        if isinstance(order_info, dict):
            return order_info.get('strategy', default)
        if hasattr(order_info, 'strategy'):
            return order_info.strategy
        return default

    def _should_defer_trade_record_until_deal(self, strategy, is_simulation=None):
        """需要等真实成交确认后再写入交易流水的实盘策略。"""
        if is_simulation is None:
            is_simulation = getattr(config, 'ENABLE_SIMULATION_MODE', True)
        if is_simulation:
            return False

        strategy_name = str(strategy or '')
        if (getattr(config, 'GRID_CONFIRM_LIVE_ORDER_BY_DEAL', True)
                and strategy_name == getattr(config, 'GRID_STRATEGY_NAME', 'grid')):
            return True

        return (
            strategy_name in {'stop_loss', 'auto_partial', 'auto_full', 'add_position'}
            or strategy_name.startswith('reorder_')
        )

    def _iter_query_records(self, records):
        """把 DataFrame/list/dict 查询结果统一迭代为记录。"""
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
        """兼容 dict、DataFrame 行、对象属性读取字段。"""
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

    def _to_float(self, value, default=0.0):
        try:
            return float(value)
        except (TypeError, ValueError):
            return default

    def _to_int(self, value, default=0):
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return default

    def _fallback_strategy_from_signal(self, signal_type):
        return {
            'stop_loss': 'stop_loss',
            'take_profit_half': 'auto_partial',
            'take_profit_full': 'auto_full',
            'add_position': 'add_position',
        }.get(signal_type, 'default')

    def _infer_trade_type(self, deal_info, order_id, fallback_order_info=None, order_cache=None):
        if order_cache is None:
            order_cache = self._get_order_cache_entry(order_id)
        if isinstance(order_cache, dict) and order_cache.get('trade_type'):
            return order_cache.get('trade_type')

        order_side = None
        if isinstance(fallback_order_info, dict):
            signal_info = fallback_order_info.get('signal_info') or {}
            order_side = signal_info.get('order_side') or fallback_order_info.get('order_side')
        if order_side:
            return str(order_side).upper()

        order_type = self._field_any(deal_info, ['order_type', '委托类型'])
        action = self._field_any(deal_info, ['action', '买卖方向'])
        direction = self._field_any(deal_info, ['m_nDirection', 'direction'])
        for value in (order_type, action, direction):
            text = str(value).upper()
            if text in ('BUY', 'B', '买入'):
                return 'BUY'
            if text in ('SELL', 'S', '卖出'):
                return 'SELL'
            numeric = self._to_int(value, default=None)
            if numeric in (DIRECTION_BUY, 23):
                return 'BUY'
            if numeric in (DIRECTION_SELL, 24):
                return 'SELL'
        return 'SELL'

    def _build_trade_record_from_deal(self, deal_info, fallback_order_info=None):
        """从成交回报/成交查询记录构造 trade_records 入库字段。"""
        order_id = self._field_any(deal_info, ['order_id', 'm_strOrderID', '订单编号'])
        order_cache = self._get_order_cache_entry(order_id)
        order_cache = order_cache if isinstance(order_cache, dict) else {}
        _, actual_time = settlement_db.parse_deal_time(self._field_any(
            deal_info, ['traded_time', 'm_strTradeTime', '成交时间']))
        cached_time = order_cache.get('order_time')
        actual_stock = self._field_any(deal_info, ['stock_code', 'm_strInstrumentID', '证券代码'])
        if ((actual_time and cached_time and
             self._trade_record_date(actual_time) != self._trade_record_date(cached_time)) or
            (actual_stock and order_cache.get('stock_code') and
             self._normalize_trade_record_stock_code(actual_stock) !=
             self._normalize_trade_record_stock_code(order_cache['stock_code']))):
            order_cache = {}
        fallback_order_info = fallback_order_info or {}
        signal_info = fallback_order_info.get('signal_info') or {}

        stock_code = (
            self._field_any(deal_info, ['stock_code', 'm_strInstrumentID', '证券代码'])
            or order_cache.get('stock_code')
            or fallback_order_info.get('stock_code')
        )
        if stock_code:
            stock_code = str(stock_code).split('.')[0]

        price = self._to_float(
            self._field_any(deal_info, ['traded_price', 'm_dPrice', '成交均价', 'price']),
            default=0.0
        )
        if price <= 0:
            price = self._to_float(order_cache.get('price'), default=0.0)
        if price <= 0:
            price = self._to_float(signal_info.get('current_price'), default=0.0)

        volume = self._to_int(
            self._field_any(deal_info, ['traded_volume', 'm_nVolume', '成交数量', 'volume']),
            default=0
        )
        if volume <= 0:
            volume = self._to_int(order_cache.get('volume'), default=0)
        if volume <= 0:
            volume = self._to_int(signal_info.get('volume'), default=0)

        amount = self._to_float(
            self._field_any(deal_info, ['traded_amount', '成交金额', 'amount']),
            default=0.0
        )
        if amount <= 0 and price > 0 and volume > 0:
            amount = price * volume

        trade_id = (
            self._field_any(deal_info, ['traded_id', 'trade_id', 'm_strTradeID', '成交编号'])
            or f"ORDER_{order_id}"
        )
        trade_type = self._infer_trade_type(deal_info, order_id, fallback_order_info, order_cache)

        signal_type = fallback_order_info.get('signal_type')
        strategy = (
            order_cache.get('strategy')
            or fallback_order_info.get('strategy')
            or self._field_any(deal_info, ['strategy_name', '策略名称'])
            or self._fallback_strategy_from_signal(signal_type)
        )

        commission = self._to_float(
            self._field_any(deal_info, ['commission', 'm_dComssion', '手续费']),
            default=0.0
        )

        # 交易所成交时间。XtTrade.traded_time 是 Unix 秒，但编码不止一种；
        # 解析不出来时 deal_time 留空、time_source 标 local_fallback，
        # **绝不拿 now() 冒充成交时间**（这是上一轮交割单最致命的问题）。
        raw_deal_time = self._field_any(
            deal_info, ['traded_time', 'm_strTradeTime', '成交时间'])
        deal_time, deal_time_str = settlement_db.parse_deal_time(raw_deal_time)

        return {
            'order_id': order_id,
            'stock_code': stock_code,
            'trade_time': deal_time_str or datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            'trade_type': trade_type,
            'price': price,
            'volume': volume,
            'amount': amount,
            'trade_id': str(trade_id),
            'commission': commission,
            'strategy': strategy,
            # 扩展元信息，交给统一 helper 落库
            'deal_time': deal_time,
            'deal_time_str': deal_time_str,
            'time_source': (settlement_db.TIME_SOURCE_EXCHANGE if deal_time_str
                            else settlement_db.TIME_SOURCE_LOCAL),
            'fills': 1,
            'fill_ids': str(trade_id),
            'side_source': 'deal',
        }

    def record_live_deal_after_confirmation(self, deal_info, fallback_order_info=None,
                                            time_source_override=None):
        """成交回报确认后写 trade_records；网格流水由 GridTradingManager 负责。

        time_source_override 用于对账补记路径：成交时间解析不出来时 trade_time 就等于
        补记时刻，必须标 reconcile_backfill，不能让补记时刻冒充交易所成交时间。
        """
        try:
            record = self._build_trade_record_from_deal(deal_info, fallback_order_info)
            if time_source_override and record.get('time_source') == settlement_db.TIME_SOURCE_LOCAL:
                record['time_source'] = time_source_override
            strategy = str(record.get('strategy') or '')
            if strategy == getattr(config, 'GRID_STRATEGY_NAME', 'grid'):
                return False

            if not record.get('stock_code') or record.get('price', 0) <= 0 or record.get('volume', 0) <= 0:
                logger.warning(
                    f"成交确认流水字段不足，跳过写入: 委托号={record.get('order_id')}, "
                    f"stock={record.get('stock_code')}, price={record.get('price')}, volume={record.get('volume')}"
                )
                return False

            return self._save_trade_record(
                stock_code=record['stock_code'],
                trade_time=record['trade_time'],
                trade_type=record['trade_type'],
                price=record['price'],
                volume=record['volume'],
                amount=record['amount'],
                trade_id=record['trade_id'],
                commission=record['commission'],
                strategy=record['strategy'],
                allow_qmt_name_lookup=False,
                placeholder_order_id=record.get('order_id'),
                deal_meta={
                    'order_id': record.get('order_id'),
                    'deal_time': record.get('deal_time'),
                    'deal_time_str': record.get('deal_time_str'),
                    'time_source': record.get('time_source'),
                    'fills': record.get('fills', 1),
                    'fill_ids': record.get('fill_ids'),
                    'side_source': record.get('side_source', 'deal'),
                }
            )
        except Exception as e:
            logger.error(f"成交确认后写交易流水失败: {e}")
            return False

    def confirm_live_order_filled(self, order_id, fallback_order_info=None, deal_info=None):
        """根据成交回报或成交查询结果补写实盘交易流水。

        一笔委托可能被撮合成多笔成交。此处必须把命中的**全部**成交都写库：
        推送通道正常时每笔分笔各自回调、不经过本路径；一旦推送失效（成交回报
        不再送达），本路径就是唯一入口，只写第一笔会永久丢失其余分笔
        （2026-10-15 实盘: 3600 股的止盈委托只记了首笔 800 股）。
        """
        if deal_info is not None:
            return self.record_live_deal_after_confirmation(deal_info, fallback_order_info)

        try:
            trades = self.query_stock_trades()
            matched = [
                trade for trade in self._iter_query_records(trades)
                if self._same_order_id(
                    self._field_any(trade, ['order_id', 'm_strOrderID', '订单编号']),
                    order_id
                )
            ]
            if matched:
                if len(matched) > 1:
                    logger.info(f"委托号={order_id} 命中 {len(matched)} 笔成交，逐笔补写交易流水")
                recorded = False
                for trade in matched:
                    if self.record_live_deal_after_confirmation(trade, fallback_order_info):
                        recorded = True
                return recorded

            logger.warning(f"未查询到订单 {order_id} 的成交明细，将使用委托缓存/信号信息补写交易流水")
            fallback_deal = {
                '订单编号': order_id,
                '证券代码': (fallback_order_info or {}).get('stock_code'),
                '成交编号': f"ORDER_{order_id}",
            }
            return self.record_live_deal_after_confirmation(fallback_deal, fallback_order_info)
        except Exception as e:
            logger.error(f"订单成交兜底确认写流水失败: 委托号={order_id}, error={e}")
            return False

    def reconcile_missing_trades(self, reason=''):
        """用当日成交补齐 trade_records 中缺失的成交（成交流水对账兜底）。

        推送通道失效时成交回报不会送达，本机委托与外部成交都只能在事后补账，
        否则交割单会缺流水（2026-10-15 实盘: 一笔 3600 股止盈只记了首笔 800 股，
        另一笔外部策略买入 5700 股完全没有流水）。

        判重以**委托**为单位逐层收敛：
        - 该委托当日已入库成交量合计 >= 成交查询合计 → 视为已记账，整单跳过。
          网格路径是按委托聚合落一行的，逐笔比对会把聚合行误判成缺失而重复入账。
        - 否则按 (成交价, 数量) 做多重集匹配，只补写账上找不到对应行的分笔。

        幂等：重复调用不产生重复流水（上述匹配 + trade_id 唯一约束）。
        返回本次补写的成交笔数。
        """
        if getattr(config, 'ENABLE_SIMULATION_MODE', False):
            return 0

        try:
            trades = self.query_stock_trades()
        except Exception as e:
            logger.warning(f"[对账] 查询当日成交失败，跳过成交流水对账: {e}")
            return 0

        fills_by_order = {}
        for trade in self._iter_query_records(trades):
            order_id = self._field_any(trade, ['order_id', 'm_strOrderID', '订单编号'])
            if order_id is None or str(order_id).strip() == '':
                continue
            record = self._build_trade_record_from_deal(trade)
            account = self._field_any(trade, ['account_id', 'account', '资金账号'])
            if account and str(account) != settlement_db.get_account_id():
                continue
            key = (str(order_id).strip(), self._trade_record_date(record['trade_time']),
                   record['stock_code'], record['trade_type'])
            fills_by_order.setdefault(key, []).append(trade)

        if not fills_by_order:
            return 0

        recorded_count = 0
        for (order_id, _, _, _), fills in fills_by_order.items():
            try:
                recorded_count += self._backfill_order_fills(order_id, fills)
            except Exception as e:
                logger.error(f"[对账] 委托号={order_id} 补写流水失败: {e}")

        if recorded_count:
            logger.warning(
                f"[对账] 当日成交核对补写流水 {recorded_count} 笔"
                f"(触发: {reason or '成交流水对账'})，请核对交割单"
            )
        return recorded_count

    def _backfill_order_fills(self, order_id, fills):
        """补写单笔委托下账上缺失的分笔成交，返回补写笔数。"""
        # 与成交回调共用记账锁，查询与补写之间不留并发窗口。
        if not hasattr(self, '_trade_record_lock'):
            self._trade_record_lock = threading.RLock()
        with self._trade_record_lock:
            return self._backfill_order_fills_locked(order_id, fills)

    def _backfill_order_fills_locked(self, order_id, fills):
        sample = self._build_trade_record_from_deal(fills[0])
        rows = self._load_today_order_records(order_id, sample)
        fallback_order_info = {
            # 本机委托已入过账时沿用原流水口径，避免把自家成交误标成 external
            'stock_code': rows[0]['stock_code'] if rows else None,
            'strategy': ((rows[0]['strategy'] or 'external') if rows else
                         self._field_any(fills[0], ['strategy_name', '策略名称']) or 'external'),
            'order_side': rows[0]['trade_type'] if rows else None,
        }
        known_trade_ids = {str(row['trade_id']) for row in rows if row.get('trade_id') is not None}

        pending = []
        for trade in fills:
            record = self._build_trade_record_from_deal(trade, fallback_order_info)
            if not record.get('stock_code') or record.get('price', 0) <= 0 or record.get('volume', 0) <= 0:
                continue
            pending.append((record, trade))

        if not pending:
            return 0

        if sum(row['volume'] for row in rows) >= sum(record['volume'] for record, _ in pending):
            return 0

        # 账上已有的分笔按 (价, 量) 计数抵扣，剩下的才是本次要补的
        remaining = {}
        for row in rows:
            key = (round(row['price'], 4), row['volume'])
            remaining[key] = remaining.get(key, 0) + 1

        recorded = 0
        for record, trade in pending:
            if str(record.get('trade_id')) in known_trade_ids:
                continue  # 该分笔已在账上，只是成交总量对不上（改了价/量的重写）
            key = (round(record['price'], 4), record['volume'])
            if remaining.get(key, 0) > 0:
                remaining[key] -= 1
                continue
            if self.record_live_deal_after_confirmation(
                    trade,
                    fallback_order_info,
                    time_source_override=settlement_db.TIME_SOURCE_RECONCILE):
                recorded += 1
        return recorded

    def _load_today_order_records(self, order_id, record=None):
        """按成交日期、账号、证券及方向读取有效流水；失败时暂停本轮补写。"""
        record = record or {}
        trade_date = self._trade_record_date(record.get('trade_time'))
        try:
            columns = {row[1] for row in self.conn.execute("PRAGMA table_info(trade_records)")}
            date_column = ("COALESCE(NULLIF(deal_time_str,''), trade_time)"
                           if 'deal_time_str' in columns else "trade_time")
            scope = ""
            params = [str(order_id), trade_date]
            if record.get('stock_code'):
                scope += " AND (stock_code=? OR stock_code LIKE ?) AND trade_type=?"
                code = self._normalize_trade_record_stock_code(record['stock_code'])
                params += [code, code + '.%', record['trade_type']]
            if 'account' in columns:
                scope += " AND COALESCE(NULLIF(account,''),?)=?"
                params += [settlement_db.get_account_id()] * 2
            cursor = self.conn.execute(
                "SELECT stock_code, trade_type, price, volume, strategy, trade_id FROM trade_records "
                "WHERE order_id=? "
                "AND substr(replace(CAST(" + date_column + " AS TEXT),'T',' '),1,10)=? "
                "AND COALESCE(row_status,'active')='active'" + scope, params)
            return [
                {
                    'stock_code': row[0],
                    'trade_type': row[1],
                    'price': self._to_float(row[2]),
                    'volume': self._to_int(row[3]),
                    'strategy': row[4],
                    'trade_id': row[5],
                }
                for row in cursor.fetchall()
            ]
        except Exception as e:
            # 查询失败不能当作没有记录，否则聚合行会再次补成分笔。
            logger.warning(f"[对账] 读取委托号={order_id} 流水失败，本轮暂停补写: {e}")
            raise

    @staticmethod
    def _normalize_trade_record_stock_code(stock_code):
        return str(stock_code or '').split('.')[0]

    @staticmethod
    def _normalize_trade_record_time(trade_time):
        """统一 trade_records.trade_time 为秒级字符串。"""
        if isinstance(trade_time, datetime):
            return trade_time.strftime('%Y-%m-%d %H:%M:%S')

        if trade_time is None:
            return datetime.now().strftime('%Y-%m-%d %H:%M:%S')

        text = str(trade_time).strip()
        if not text:
            return datetime.now().strftime('%Y-%m-%d %H:%M:%S')

        normalized = text.replace('T', ' ')
        for fmt in ('%Y-%m-%d %H:%M:%S.%f', '%Y-%m-%d %H:%M:%S'):
            try:
                return datetime.strptime(normalized, fmt).strftime('%Y-%m-%d %H:%M:%S')
            except ValueError:
                pass

        try:
            return datetime.fromisoformat(normalized).strftime('%Y-%m-%d %H:%M:%S')
        except ValueError:
            pass

        return normalized[:19] if len(normalized) >= 19 else normalized

    @staticmethod
    def _trade_record_date(trade_time):
        if isinstance(trade_time, datetime):
            return trade_time.strftime('%Y-%m-%d')
        text = str(trade_time or '').replace('T', ' ')
        return text[:10] if len(text) >= 10 else datetime.now().strftime('%Y-%m-%d')

    def _trade_record_identity_params(self, stock_code, trade_time, trade_type,
                                      price, volume, amount, trade_id):
        return (
            str(trade_id),
            self._normalize_trade_record_stock_code(stock_code),
            str(trade_type),
            self._trade_record_date(trade_time),
            round(float(price or 0), 4),
            int(volume or 0),
            round(float(amount or 0), 2),
        )

    def _trade_record_identity_where(self):
        return """
            trade_id=?
            AND (
                CASE
                    WHEN instr(stock_code, '.') > 0
                    THEN substr(stock_code, 1, instr(stock_code, '.') - 1)
                    ELSE stock_code
                END
            )=?
            AND trade_type=?
            AND substr(replace(COALESCE(CAST(trade_time AS TEXT), ''), 'T', ' '), 1, 10)=?
            AND ABS(COALESCE(price, 0) - ?) < 0.0001
            AND CAST(COALESCE(volume, 0) AS INTEGER)=?
            AND ABS(COALESCE(amount, 0) - ?) < 0.01
        """

    def _trade_record_exists(self, trade_id, stock_code=None, trade_time=None,
                             trade_type=None, price=None, volume=None, amount=None):
        if trade_id is None:
            return False
        try:
            cursor = self.conn.cursor()
            if all(value is not None for value in (stock_code, trade_time, trade_type, price, volume, amount)):
                cursor.execute(
                    f"SELECT 1 FROM trade_records WHERE {self._trade_record_identity_where()} LIMIT 1",
                    self._trade_record_identity_params(
                        stock_code, trade_time, trade_type, price, volume, amount, trade_id
                    )
                )
            else:
                cursor.execute("SELECT 1 FROM trade_records WHERE trade_id=? LIMIT 1", (str(trade_id),))
            return cursor.fetchone() is not None
        except Exception as e:
            logger.warning(f"检查交易流水是否已存在失败: 流水号={trade_id}, error={e}")
            return False

    def _save_trade_record(self, stock_code, trade_time, trade_type, price, volume, amount, trade_id, commission,
                           strategy='default', allow_qmt_name_lookup=True, deal_meta=None, placeholder_order_id=None):
        """保存交易记录到数据库。

        实际写入统一走 settlement_db.record_trade()（INSERT OR IGNORE + 唯一索引），
        本方法只负责股票名补全、字段归一化与日志。

        deal_meta 携带成交回报专有的元信息（deal_time / time_source / order_id 等），
        由 _build_trade_record_from_deal 产出；下单占位等无成交回报的路径不传。
        """
        try:
            trade_time = self._normalize_trade_record_time(trade_time)
            record_lock = getattr(self, '_trade_record_lock', None)
            if record_lock is None:
                record_lock = threading.RLock()
                self._trade_record_lock = record_lock

            # 获取股票名称
            try:
                stock_name = self.data_manager.get_stock_name(
                    stock_code,
                    allow_qmt_lookup=allow_qmt_name_lookup
                )
            except TypeError:
                stock_name = self.data_manager.get_stock_name(stock_code)

            with record_lock:
                identity_params = None
                if trade_id is not None:
                    identity_params = self._trade_record_identity_params(
                        stock_code, trade_time, trade_type, price, volume, amount, trade_id
                    )
                    # 唯一索引建立前，这道 SELECT 判重是唯一防线，保留
                    if self._trade_record_exists(
                            trade_id, stock_code, trade_time, trade_type, price, volume, amount):
                        if placeholder_order_id is not None:
                            with settlement_db.write_transaction(self.conn) as writer:
                                settlement_db.drop_trade_placeholder(
                                    writer, placeholder_order_id, stock_code, trade_time, trade_id)
                        logger.info(
                            f"历史成交已入账，跳过重复记录: 流水号={trade_id}, "
                            f"stock={stock_code}, type={trade_type}, volume={volume}, price={price:.2f}"
                        )
                        return True

                logger.debug(f"保存交易记录: {stock_code}({stock_name}) {trade_type} 价:{price:.2f} 量:{volume} 金额:{amount:.2f} 策略:{strategy}")

                record = {
                    'stock_code': stock_code,
                    'stock_name': stock_name,
                    'trade_time': trade_time,
                    'trade_type': trade_type,
                    'price': price,
                    'volume': volume,
                    'amount': amount,
                    'trade_id': str(trade_id) if trade_id is not None else None,
                    'commission': commission,
                    'strategy': strategy,
                    'placeholder_order_id': placeholder_order_id,
                }
                if deal_meta:
                    record.update(deal_meta)

                db_path = self.conn.execute('PRAGMA database_list').fetchone()[2]
                if db_path:
                    result = settlement_db.record_trade(record, db_path=db_path)
                else:
                    with settlement_db.write_transaction(self.conn) as writer:
                        result = settlement_db.record_trade(record, conn=writer)
                        if result == 'failed':
                            raise sqlite3.DatabaseError('交易流水写入失败')

                if result == 'duplicate':
                    logger.info(
                        f"历史成交已入账，跳过重复记录: 流水号={trade_id}, "
                        f"stock={stock_code}, type={trade_type}, volume={volume}, price={price:.2f}"
                    )
                    return True
                # legacy_inserted：迁移未执行时的降级写入，同样算成功
                # inserted_collision_suffixed：键冲突但内容不同，已强制写入（防丢单）
                if result not in ('inserted', 'legacy_inserted',
                                  'inserted_collision_suffixed'):
                    return False

                logger.info(f"保存交易记录成功: {stock_code}({stock_name}), {trade_type}, 价: {price:.2f}, 量: {volume}, 策略: {strategy}")
                return True

        except Exception as e:
            logger.error(f"保存交易记录时出错: {str(e)}")
            return False
        
    def _update_position_after_trade(self, stock_code, trade_type, price, volume):
        """
        交易后更新持仓信息
        
        参数:
        stock_code (str): 股票代码
        trade_type (str): 交易类型（BUY/SELL）
        price (float): 成交价格
        volume (int): 成交数量
        """
        try:
            if self.debug_mode:
                logger.info(f"更新持仓: stock_code={stock_code}, trade_type={trade_type}, price={price:.2f}, volume={volume}")
                
            # 获取当前持仓
            position = self.position_manager.get_position(stock_code)
            stock_name = self.data_manager.get_stock_name(stock_code)
            
            if trade_type == 'BUY':
                if position:
                    # 已有持仓，计算新的持仓量和成本价
                    old_volume = position['volume']
                    old_cost = position['cost_price']
                    new_volume = old_volume + volume
                    new_cost = (old_volume * old_cost + volume * price) / new_volume
                    
                    # 更新持仓
                    result = self.position_manager.update_position(stock_code, new_volume, new_cost, price, stock_name=stock_name)
                    logger.info(f"更新持仓成功: {stock_code}({stock_name}), 新数量: {new_volume}, 新成本: {new_cost:.2f}, 结果: {result}")
                else:
                    # 新建持仓
                    result = self.position_manager.update_position(stock_code, volume, price, price, stock_name=stock_name)
                    logger.info(f"新建持仓成功: {stock_code}({stock_name}), 数量: {volume}, 成本: {price:.2f}, 结果: {result}")

            else:  # SELL
                if position:
                    # 减少持仓
                    old_volume = position['volume']
                    old_cost = position['cost_price']
                    new_volume = old_volume - volume
                    
                    if new_volume > 0:
                        # 更新持仓
                        result = self.position_manager.update_position(stock_code, new_volume, old_cost, price)
                        logger.info(f"减少持仓成功: {stock_code}, 新数量: {new_volume}, 结果: {result}")
                    else:
                        # 清仓
                        result = self.position_manager.remove_position(stock_code)
                        logger.info(f"清仓成功: {stock_code}, 结果: {result}")
                else:
                    logger.warning(f"卖出 {stock_code} 时未找到持仓记录")
                    
        except Exception as e:
            logger.error(f"更新 {stock_code} 的持仓信息时出错: {str(e)}")
            # 即使出错也尝试强制更新持仓
            try:
                if trade_type == 'BUY':
                    self.position_manager.update_position(stock_code, volume, price, price)
                logger.info(f"强制更新持仓成功: {stock_code}")
            except Exception as inner_e:
                logger.error(f"强制更新持仓失败: {str(inner_e)}")
    
    def _handle_grid_trade_after_deal(self, stock_code, trade_type, price, volume, trade_id):
        """
        成交后处理网格交易
        
        参数:
        stock_code (str): 股票代码
        trade_type (str): 交易类型（BUY/SELL）
        price (float): 成交价格
        volume (int): 成交数量
        trade_id (str): 成交编号
        """
        try:
            if trade_type == 'BUY':
                # 检查是否有网格买入记录
                grid_trades = self.position_manager.get_grid_trades(stock_code, status='PENDING')
                for _, grid in grid_trades.iterrows():
                    grid_id = grid['id']
                    buy_price = grid['buy_price']
                    
                    # 如果买入价格接近网格买入价，更新网格状态为激活
                    if abs(price - buy_price) / buy_price < 0.01:  # 价差小于1%
                        self.position_manager.update_grid_trade_status(grid_id, 'ACTIVE')
                        logger.info(f"网格交易 {grid_id} 买入成交，更新状态为激活")
                        
                        # 创建卖出网格
                        sell_price = price * (1 + config.GRID_STEP_RATIO)
                        self.create_grid_trade(stock_code, buy_price, sell_price, int(volume * config.GRID_POSITION_RATIO))
                        
            elif trade_type == 'SELL':
                # 检查是否有网格卖出记录
                grid_trades = self.position_manager.get_grid_trades(stock_code, status='ACTIVE')
                for _, grid in grid_trades.iterrows():
                    grid_id = grid['id']
                    sell_price = grid['sell_price']
                    
                    # 如果卖出价格接近网格卖出价，更新网格状态为完成
                    if abs(price - sell_price) / sell_price < 0.01:  # 价差小于1%
                        self.position_manager.update_grid_trade_status(grid_id, 'COMPLETED')
                        logger.info(f"网格交易 {grid_id} 卖出成交，更新状态为完成")
                        
                        # 如果有持仓，创建新的买入网格
                        position = self.position_manager.get_position(stock_code)
                        if position and position['volume'] > 0:
                            buy_price = price * (1 - config.GRID_STEP_RATIO)
                            self.create_grid_trade(stock_code, buy_price, price, int(volume * config.GRID_POSITION_RATIO))
                
        except Exception as e:
            logger.error(f"处理 {stock_code} 的网格交易成交后逻辑时出错: {str(e)}")
    
    def create_grid_trade(self, stock_code, buy_price, sell_price, volume):
        """
        创建网格交易
        
        参数:
        stock_code (str): 股票代码
        buy_price (float): 买入价格
        sell_price (float): 卖出价格
        volume (int): 交易数量
        
        返回:
        int: 网格交易ID
        """
        try:
            # 获取当前网格数量
            grid_trades = self.position_manager.get_grid_trades(stock_code)
            
            # 如果网格数量已达上限，不再创建新的网格
            if len(grid_trades) >= config.GRID_MAX_LEVELS:
                logger.warning(f"{stock_code} 的网格数量已达上限 {config.GRID_MAX_LEVELS}，不再创建新的网格")
                return -1
            
            # 确定网格级别
            grid_level = len(grid_trades) + 1
            
            # 创建网格交易记录
            grid_id = self.position_manager.add_grid_trade(stock_code, grid_level, buy_price, sell_price, volume)
            
            logger.info(f"创建 {stock_code} 的网格交易成功，ID: {grid_id}, 买入价: {buy_price:.2f}, 卖出价: {sell_price:.2f}, 数量: {volume}")
            return grid_id
            
        except Exception as e:
            logger.error(f"创建 {stock_code} 的网格交易时出错: {str(e)}")
            return -1
    
    def get_account_info(self):
        """
        获取账户信息
        
        返回:
        dict: 账户信息
        """
        try:
            # 如果是模拟交易模式，直接返回模拟账户信息
            if hasattr(config, 'ENABLE_SIMULATION_MODE') and config.ENABLE_SIMULATION_MODE:
                logger.info(f"返回模拟账户信息，余额: {self.simulation_balance:.2f}")
                return {
                    'account_id': self.account_id,
                    'account_type': self.account_type,
                    'balance': self.simulation_balance,
                    'available': self.simulation_balance,
                    'market_value': 0,
                    'profit_loss': 0
                }

            account_info = None
            
            # 尝试不同的API调用方式获取账户信息
            if self.trader and hasattr(self.trader, 'query_account'):
                # 如果使用对象API
                account_info = self.trader.query_account()
            elif hasattr(xtt, 'query_account'):
                # 如果使用函数式API
                account_info = xtt.query_account(self.account_id, self.account_type)
            
            if not account_info:
                logger.warning(f"未能获取账户 {self.account_id} 的信息")
                return None
            
            return {
                'account_id': self.account_id,
                'account_type': self.account_type,
                'balance': getattr(account_info, 'm_dBalance', 0),  # 总资产
                'available': getattr(account_info, 'm_dAvailable', 0),  # 可用资金
                'market_value': getattr(account_info, 'm_dInstrumentValue', 0),  # 持仓市值
                'profit_loss': getattr(account_info, 'm_dPositionProfit', 0)  # 持仓盈亏
            }
            
        except Exception as e:
            logger.error(f"获取账户信息时出错: {str(e)}")
            return None
    
    def get_stock_positions(self):
        """
        获取股票持仓信息 -- 统一从 PositionManager 内存 DB 取。

        为什么不直接调用 xtt.query_position / self.trader.query_position?
          xtquant.xttrader.create_trader() 不接受 path 参数，多账号场景下
          两个进程都 import xtquant 后调用 xtt.query_position(account_id, ...)
          可能取到错误账号的持仓（曾观测到 :5001 端口实盘模式显示 :5000
          账号持仓的 bug，根因是 xtquant 模块级共享 trader 默认绑定某个 QMT）。

          PositionManager.qmt_trader 是 easy_qmt_trader(path=config.QMT_PATH)
          实例，带账号路径隔离；它在监控线程里把真实持仓同步到内存 DB。
          从内存 DB 取数据：
            - 模拟模式：唯一持仓来源（QMT 没连接）
            - 实盘模式：经过 easy_qmt_trader 多账号隔离，最多 MONITOR_LOOP_INTERVAL
              秒延迟（默认 3 秒）

        返回:
        list: 持仓信息列表
        """
        try:
            df = self.position_manager.get_all_positions_with_all_fields()
            if df is None or df.empty:
                return []
            # 只保留 web 主表需要的字段，缺失字段补默认值，
            # 确保结构与原 QMT 路径返回一致，前端无需任何改动。
            out = []
            for r in df.to_dict('records'):
                out.append({
                    'stock_code':    r.get('stock_code', ''),
                    'stock_name':    r.get('stock_name', '') or '',
                    'volume':        int(r.get('volume', 0) or 0),
                    'available':     int(r.get('available', 0) or 0),
                    'cost_price':    float(r.get('cost_price', 0) or 0),
                    'current_price': float(r.get('current_price', 0) or 0),
                    'market_value':  float(r.get('market_value', 0) or 0),
                    'profit_ratio':  float(r.get('profit_ratio', 0) or 0),
                    **{key: r.get(key) for key in ('unavailable_volume', 'restriction_reason',
                                                   'restriction_detail', 'position_asof')},
                })
            return out
        except Exception as e:
            logger.error(f"获取持仓信息时出错: {str(e)}")
            return []
    
    def _check_trade_rules(self, stock_code, volume, price, is_buy=True):
        """
        检查交易规则
        
        参数:
        stock_code (str): 股票代码
        volume (int): 交易数量
        price (float): 交易价格
        is_buy (bool): 是否为买入交易
        
        返回:
        tuple: (是否通过检查, 错误消息)
        """
        try:
            # 检查是否为模拟交易模式
            is_simulation = hasattr(config, 'ENABLE_SIMULATION_MODE') and config.ENABLE_SIMULATION_MODE
            
            # 在模拟交易模式下简化规则检查
            if is_simulation:
                # 只检查基本条件
                if volume <= 0 or volume % 100 != 0:
                    error_msg = f"交易数量必须为100的整数倍: {volume}"
                    return False, error_msg
                    
                # 模拟交易模式下总是通过资金检查
                logger.info(f"模拟交易模式下跳过资金检查: {stock_code}, 数量: {volume}, 价格: {price:.2f}")
                return True, None
            
            # 以下是非模拟模式的原始检查逻辑
            error_msg = None
            
            # 检查交易量是否为100的整数倍
            if volume <= 0 or volume % 100 != 0:
                error_msg = f"交易数量必须为100的整数倍: {volume}"
                return False, error_msg
            
            # 获取账户信息
            account_info = self.get_account_info()
            if not account_info:
                error_msg = "无法获取账户信息，交易取消"
                return False, error_msg
            
            if is_buy:
                # 检查是否允许买入
                if hasattr(config, 'ENABLE_ALLOW_BUY') and not config.ENABLE_ALLOW_BUY:
                    error_msg = "[E_ALLOW_BUY_001] 系统当前不允许买入操作 (ENABLE_ALLOW_BUY=False)，请检查配置管理器或手动开启买入开关"
                    return False, error_msg
                
                # 计算所需资金
                required_amount = volume * price * 1.003  # 考虑手续费
                
                # 检查是否有足够资金
                if account_info['available'] < required_amount:
                    error_msg = f"可用资金不足，需要 {required_amount:.2f}，可用 {account_info['available']:.2f}"
                    return False, error_msg
            else:
                # 检查是否允许卖出
                if hasattr(config, 'ENABLE_ALLOW_SELL') and not config.ENABLE_ALLOW_SELL:
                    error_msg = "[E_ALLOW_SELL_001] 系统当前不允许卖出操作 (ENABLE_ALLOW_SELL=False)，请检查配置管理器或手动开启卖出开关"
                    return False, error_msg
                
                # 获取持仓信息
                position = self.position_manager.get_position(stock_code)
                if not position:
                    error_msg = f"未持有股票 {stock_code}，无法卖出"
                    return False, error_msg
                
                # 检查是否有足够持仓
                if position['available'] < volume:
                    error_msg = f"可用持仓不足，需要 {volume}，可用 {position['available']}"
                    return False, error_msg
            
            return True, None
                
        except Exception as e:
            logger.error(f"检查交易规则时出错: {str(e)}")
            return False, f"检查交易规则时出错: {str(e)}"
    
    def _adjust_price_for_market(self, stock_code, price, is_buy=True):
        """
        根据市场情况动态调整价格
        
        参数:
        stock_code (str): 股票代码
        price (float): 原始价格
        is_buy (bool): 是否为买入交易
        
        返回:
        float: 调整后的价格
        """
        try:
            # 获取最新行情
            latest_quote = self.data_manager.get_latest_data(stock_code)
            if not latest_quote:
                logger.warning(f"未能获取 {stock_code} 的最新行情，使用原始价格")
                return price
            
            # 提取关键价格
            current_price = latest_quote.get('lastPrice', 0)
            if current_price == 0:
                return price
            
            if is_buy:
                # 买入价格调整逻辑
                # 如果行情数据中有卖三价
                sell3_price = latest_quote.get('askPrice3', None)
                if sell3_price:
                    # 确保买入价不低于卖三价，提高成交概率
                    # 但也不要高于卖三价太多
                    adjusted_price = min(price, sell3_price * 1.003)
                else:
                    # 如果没有卖三价，使用当前价格加小幅调整
                    adjusted_price = current_price * 1.002
            else:
                # 卖出价格调整逻辑
                # 如果行情数据中有买三价
                buy3_price = latest_quote.get('bidPrice3', None)
                if buy3_price:
                    # 确保卖出价不高于买三价，提高成交概率
                    # 但也不要低于买三价太多
                    adjusted_price = max(price, buy3_price * 0.997)
                else:
                    # 如果没有买三价，使用当前价格减小幅调整
                    adjusted_price = current_price * 0.998
            
            # 确保价格在合理范围内
            adjusted_price = round(adjusted_price, 2)
            if adjusted_price <= 0:
                return price
            
            # 如果调整后的价格与原始价格差异太大，记录日志
            if abs(adjusted_price - price) / price > 0.01:
                logger.info(f"{stock_code} 价格调整: 从 {price:.2f} 到 {adjusted_price:.2f}")
            
            return adjusted_price
            
        except Exception as e:
            logger.error(f"调整 {stock_code} 的交易价格时出错: {str(e)}")
            return price
    
    def _generate_sim_order_id(self):
        """生成模拟交易订单ID"""
        self.sim_order_counter += 1
        return f"SIM{datetime.now().strftime('%Y%m%d%H%M%S')}{self.sim_order_counter:04d}"

    def _format_stock_code_for_order(self, stock_code, is_simulation):
        """统一下单代码格式，优先使用本地交易所规则识别北交所 920 段。"""
        raw_code = str(stock_code).strip()
        formatted_code = Methods.add_xt_suffix(raw_code)

        if '.' in formatted_code:
            if formatted_code != raw_code:
                logger.info(f"股票代码格式化: {raw_code} -> {formatted_code}")
            return formatted_code

        if (
            not is_simulation and
            hasattr(self.position_manager, 'qmt_trader') and
            self.position_manager.qmt_trader is not None
        ):
            formatted_code = self.position_manager.qmt_trader.adjust_stock(stock=raw_code)
            logger.info(f"股票代码格式化: {raw_code} -> {formatted_code}")

        return formatted_code

    # 接口能力声明，供网格兼容未接收诊断参数的旧执行器。
    supports_buy_rejection_detail = True
    _buy_risk_lock = threading.RLock()

    def _reject_auto_buy(self, code, reason, reason_code=None, rejection_detail=None):
        key = "buy_risk:" + settlement_db.get_account_id() + ":" + code
        with self._buy_risk_lock:
            if rejection_detail is not None:
                rejection_detail.update(stock_code=code, reason_code=reason_code, message=reason)
            if not hasattr(self, '_buy_risk_rejections'):
                self._buy_risk_rejections = {}
            marker = reason_code or reason
            if self._buy_risk_rejections.get(code) != marker:
                reset_log_throttle(key)
            self._buy_risk_rejections[code] = marker
            tag = f"reason_code={reason_code} " if reason_code else ""
            log_throttled(logger, logging.WARNING, key, f"[买入敞口拒绝] {code} {tag}{reason}")
        return None

    def _reserve_auto_buy(self, stock_code, price, volume, strategy, price_type=xtc.FIX_PRICE,
                          rejection_detail=None):
        """按单股全持仓及在途委托预占；未知提交保留，接口失败拒绝新增买入。"""
        if rejection_detail is not None:
            rejection_detail.clear()
        code = self._normalize_trade_record_stock_code(stock_code)
        today = datetime.now().strftime('%Y-%m-%d')
        account = settlement_db.get_account_id()
        try:
            trader = self.position_manager.qmt_trader
            raw_orders = trader.query_stock_orders()
            raw_positions = trader.position()
            if raw_orders is None or raw_positions is None:
                raise ValueError("持仓或委托查询未返回数据")
            orders = self._iter_query_records(raw_orders)
            positions = self._iter_query_records(raw_positions)
            relevant = [row for row in orders if
                        self._normalize_trade_record_stock_code(self._field_any(
                            row, ['stock_code', '证券代码'])) == code]
            held, market_value = 0, 0.0
            for row in positions:
                if self._normalize_trade_record_stock_code(self._field_any(
                        row, ['stock_code', '证券代码'])) == code:
                    quantity = float(self._field_any(row, ['volume', '股票余额']))
                    value = float(self._field_any(row, ['market_value', '市值']))
                    if not np.isfinite(quantity + value) or quantity < 0 or value < 0:
                        raise ValueError("持仓数量或市值无效")
                    held += int(quantity)
                    market_value += value
            reserve_price = float(trader.select_slippage(
                stock=stock_code, price=price, trader_type='buy'))
            if price_type != xtc.FIX_PRICE:
                detail = self._quote_api().get_instrument_detail(stock_code)
                reserve_price = float((detail or {}).get('UpStopPrice') or 0)
            if not np.isfinite(reserve_price) or reserve_price <= 0:
                raise ValueError("买入风险预留价无效")
            # 旧终态成交已包含在开盘持仓中；跨日活跃或本机尚未核清的委托仍保留。
            with self._buy_risk_lock:
                protected = {str(row.get('risk_order_id')) for row in self.order_cache.values()
                             if row.get('risk_reservation') and row.get('stock_code') == code}
            by_id, order_days, today_fills = {}, {}, {}
            for order in relevant:
                owner = self._field_any(order, ['account_id', '资金账号'])
                if owner not in (None, '') and str(owner) != account:
                    raise ValueError("委托账号不匹配，暂停新增买入")
                oid = str(self._field_any(order, ['order_id', '订单编号']))
                _, stamp = settlement_db.parse_deal_time(self._field_any(order, ['order_time', '报单时间']))
                day = stamp[:10] if stamp else None
                if day and day > today:
                    raise ValueError(f"委托日期晚于当前交易日：委托号={oid}，日期={day}")
                status = self._to_int(self._field_any(order, ['order_status', '委托状态']))
                amount = self._to_int(self._field_any(order, ['traded_volume', '成交数量']))
                native = self._field_any(order, ['native_deals', '成交明细'])
                dated_fills = []
                if isinstance(native, list) and native:
                    for deal in native:
                        _, trade_stamp = settlement_db.parse_deal_time(deal.get('time'))
                        quantity = self._to_int(deal.get('volume'))
                        if not trade_stamp or trade_stamp[:10] > today or quantity <= 0:
                            raise ValueError(f"分笔成交日期或数量不可用：委托号={oid}")
                        dated_fills.append((trade_stamp[:10], quantity))
                    if sum(quantity for _, quantity in dated_fills) != amount:
                        raise ValueError(f"分笔与累计成交数量不一致：委托号={oid}")
                if day and day < today and oid not in protected:
                    if amount > 0 and not dated_fills:
                        raise ValueError(f"跨日成交缺少分日核对证据：委托号={oid}，委托日期={day}")
                    if status in (53, 54, 56, 57) and not any(d == today for d, _ in dated_fills):
                        continue
                if oid in by_id and day != order_days[oid]:
                    raise ValueError(f"跨日委托同号未核清：委托号={oid}")
                by_id[oid], order_days[oid] = order, day
                today_fills[oid] = (sum(quantity for d, quantity in dated_fills if d == today)
                                    if dated_fills else amount if day == today else 0)
            def filled(row):
                return self._to_int(self._field_any(row, ['traded_volume', '成交数量']))
            def is_buy(row):
                return self._to_int(self._field_any(row, ['order_type', '委托类型'])) in (23, 48)
            totals = {oid: filled(row) * (1 if is_buy(row) else -1) for oid, row in by_id.items()}
            # 开盘基准与真实成交量可跨重启核对；不以文件重新导出作为同步完成证据。
            floor = held
            open_basis = False
            conn = getattr(self, 'conn', None)
            row, equity = None, None
            if conn is not None:
                try:
                    row = conn.execute(
                        "SELECT volume,source FROM position_snapshot WHERE account=? AND code=? "
                        "AND snapshot_date=? AND snapshot_type='open'", (account, code, today)).fetchone()
                except sqlite3.OperationalError:
                    pass  # 旧库仍由进程内数量基准保护
                if row and row[1] not in ('memory_db', 'qmt_ipc'):
                    raise ValueError(f"开盘基准来源不可信：来源={row[1]}，日期={today}")
                if row is None or row[1] == 'qmt_ipc':
                    try:
                        equity = conn.execute(
                            "SELECT validation_status,market_value FROM account_equity_daily "
                            "WHERE account=? AND date=? AND snapshot_type='open'", (account, today)).fetchone()
                    except sqlite3.OperationalError:
                        if row is not None:
                            raise
                    if (row is not None or equity is not None) and (not equity or equity[0] != 'valid'):
                        raise ValueError(f"开盘财务未通过复核：来源=qmt_ipc，日期={today}")
                if row is None and equity and equity[0] == 'valid':
                    summary = conn.execute(
                        "SELECT COUNT(*),COUNT(CASE WHEN source='qmt_ipc' THEN 1 END),SUM(market_value) "
                        "FROM position_snapshot WHERE account=? AND snapshot_date=? AND snapshot_type='open'",
                        (account, today)).fetchone()
                    if ((summary[0] == 0 and equity[1] == 0) or
                            (summary[0] == summary[1] and abs((summary[2] or 0) - equity[1])
                             <= config.SETTLEMENT_ASSET_IDENTITY_TOLERANCE)):
                        row = (0, 'qmt_ipc')  # 完整已验证开盘快照中没有该股，其开盘数量为零。
                if row:
                    quantity = float(row[0])
                    if not np.isfinite(quantity) or quantity < 0 or not quantity.is_integer():
                        raise ValueError(f"开盘数量无效：来源={row[1]}，日期={today}")
                    open_basis = True
                    today_total = sum(today_fills[oid] * (1 if is_buy(order) else -1)
                                      for oid, order in by_id.items())
                    floor = max(floor, int(quantity) + today_total)
            with self._buy_risk_lock:
                reservations = [(key, row) for key, row in list(self.order_cache.items())
                                if row.get('risk_reservation') and row.get('stock_code') == code]
                pending = 0.0
                linked = set()
                protected = {str(row.get('risk_order_id')) for _, row in reservations}
                for oid, order in by_id.items():
                    if filled(order) > 0 and oid not in protected and not order_days[oid]:
                        raise ValueError(f"成交委托缺少真实日期：委托号={oid}")
                    if is_buy(order) and filled(order) > 0 and oid not in protected:
                        cached = self.order_cache.get(oid, {})
                        if not open_basis and not (cached.get('risk_synced') and
                                                    cached.get('risk_trading_date') == today):
                            raise ValueError(f"缺少成交与持仓数量的核对基准，暂停新增买入；"
                                             f"基准日期={today}，委托号={oid}，委托日期={order_days[oid]}")
                for key, entry in reservations:
                    oid = str(entry.get('risk_order_id') or '')
                    order = by_id.get(oid)
                    # 未得到委托号时仍计入全额，绝不因超时自动释放。
                    if order is None:
                        pending += entry['volume'] * entry['price']
                        continue
                    if (order_days[oid] and entry.get('trading_date', today) != order_days[oid]):
                        raise ValueError(f"预占与委托日期不一致：委托号={oid}")
                    linked.add(oid)
                    changes = sum(value - entry['baseline_fills'].get(oid2, 0)
                                  for oid2, value in totals.items())
                    expected = max(0, entry['base_volume'] + changes)
                    floor = max(floor, expected)
                    status = self._to_int(self._field_any(order, ['order_status', '委托状态']))
                    remaining = max(0, entry['volume'] - filled(order))
                    if status not in (53, 54, 56, 57):
                        pending += remaining * entry['price']
                    elif held >= expected:
                        self.order_cache.setdefault(oid, {}).update(
                            risk_synced=True, risk_trading_date=entry.get('trading_date', today))
                        self.order_cache.pop(key, None)
                for oid, order in by_id.items():
                    status = self._to_int(self._field_any(order, ['order_status', '委托状态']))
                    if oid not in linked and is_buy(order) and status not in (53, 54, 56, 57):
                        remaining = max(0, self._to_int(self._field_any(
                            order, ['order_volume', '委托数量'])) - filled(order))
                        pending += remaining * max(reserve_price, self._to_float(
                            self._field_any(order, ['price', '委托价格'])))
                held_value = max(market_value, held * reserve_price)
                exposure = held_value + max(0, floor - held) * reserve_price + pending
                required = volume * reserve_price
                limit = float(config.MAX_POSITION_VALUE)
                if not np.isfinite(exposure + required + limit) or limit <= 0 or exposure + required > limit:
                    reason_code = ("risk_limit_exceeded" if np.isfinite(exposure + required + limit)
                                   and limit > 0 else None)
                    return self._reject_auto_buy(code, f"持仓及预占={exposure:.2f}, "
                        f"本次={required:.2f}, 单股上限={limit:.2f}",
                        reason_code=reason_code, rejection_detail=rejection_detail)
                key = 'RISK_' + str(time.time_ns())
                self.order_cache[key] = dict(risk_reservation=True, stock_code=code,
                    volume=volume, price=reserve_price, strategy=strategy,
                    base_volume=floor, baseline_fills=totals, risk_order_id=None, trading_date=today)
                getattr(self, '_buy_risk_rejections', {}).pop(code, None)
                reset_log_throttle("buy_risk:" + account + ":" + code)
                return key
        except Exception as exc:
            return self._reject_auto_buy(code, f"风控证据不可用: {exc}",
                                         rejection_detail=rejection_detail)

    def _update_buy_reservation(self, key, order_id=None, release=False, request_id=None):
        if not key:
            return
        with self._buy_risk_lock:
            if release:
                self.order_cache.pop(key, None)
            elif key in self.order_cache:
                self.order_cache[key]['risk_order_id'] = order_id
                if request_id:
                    self.order_cache[key]['gateway_request_id'] = request_id

    def buy_stock(self, stock_code, volume=None, price=None, amount=None, price_type=xtc.FIX_PRICE,
                  callback=None, strategy='default', signal_type=None, signal_info=None, request_id=None,
                  rejection_detail=None):
        """
        买入股票

        参数:
        stock_code (str): 股票代码
        volume (int): 买入数量，与amount二选一
        price (float): 买入价格，为None时使用卖三价
        amount (float): 买入金额，与volume二选一
        price_type (int): 价格类型，默认 11=FIX_PRICE(限价)。限价单由交易所接收
                          我们传入的价格；5=LATEST_PRICE 会把定价权交给 QMT 客户端。
        callback (function): 成交回调函数
        strategy (str): 策略标识
        signal_type (str): 信号类型（可选，用于委托单跟踪）
        signal_info (dict): 信号详情（可选，用于委托单跟踪）
        rejection_detail (dict): 调用方独立字典，可选接收提交前风控阻断原因
        
        返回:
        str: 委托编号，失败返回None
        """
        with self.trade_lock:
            if rejection_detail is not None:
                rejection_detail.clear()
            risk_key = None
            risk_submitted = False
            try:
                price_disp = f"{price:.2f}" if price is not None else "None"
                amount_disp = f"{amount:.2f}" if amount is not None else "None"
                logger.info(f"开始买入处理: {stock_code}, volume={volume}, price={price_disp}, amount={amount_disp}, price_type={price_type}")

                # 检查是否为模拟交易模式
                is_simulation = hasattr(config, 'ENABLE_SIMULATION_MODE') and config.ENABLE_SIMULATION_MODE
                logger.info(f"是否为模拟交易模式: {is_simulation}")

                # 检查qmt_trader是否初始化（模拟模式跳过此检查）
                if not is_simulation:
                    if not hasattr(self.position_manager, 'qmt_trader') or self.position_manager.qmt_trader is None:
                        logger.error("qmt_trader未初始化，无法下单")
                        return None

                formatted_stock_code = self._format_stock_code_for_order(stock_code, is_simulation)

                # 检查是否在交易时间
                is_trade_time = config.is_trade_time()
                logger.info(f"交易时间检查: {is_trade_time}")
                
                # 在模拟交易模式下，强制允许交易，无论是否在交易时间
                if is_simulation:
                    logger.info("模拟交易模式，强制允许交易")
                elif not is_trade_time:
                    logger.warning("当前不是交易时间，交易取消")
                    return None

                # 检查全局自动操作总开关 - 在模拟模式下放宽限制
                # if hasattr(config, 'ENABLE_AUTO_TRADING') and not config.ENABLE_AUTO_TRADING and not is_simulation:
                #     logger.warning("全局自动操作总开关已关闭，无法买入")
                #     return None
                
                # 检查买入权限 - 在模拟模式下放宽限制
                if hasattr(config, 'ENABLE_ALLOW_BUY') and not config.ENABLE_ALLOW_BUY and not is_simulation:
                    logger.warning("[E_ALLOW_BUY_001] 系统当前不允许买入操作 (ENABLE_ALLOW_BUY=False)，请检查配置管理器或手动开启买入开关")
                    return None

                def _positive_price(value):
                    try:
                        price_value = float(value)
                    except (TypeError, ValueError):
                        return None
                    return price_value if price_value > 0 else None

                if price is not None:
                    normalized_price = _positive_price(price)
                    if normalized_price is None:
                        logger.warning(f"传入买入价格无效: {price}，改为自动获取卖盘/最新价")
                    price = normalized_price

                # 如果未提供价格，获取卖三价
                if price is None:
                    try:
                        ticks = self._quote_api().get_full_tick([formatted_stock_code])
                        if ticks and formatted_stock_code in ticks:
                            tick = ticks[formatted_stock_code]
                            if hasattr(tick, 'askPrice') and len(tick.askPrice) >= 3:
                                price = _positive_price(tick.askPrice[2])
                                if price is not None:
                                    logger.info(f"获取到 {formatted_stock_code} 卖三价: {price:.2f}")
                            if price is None and hasattr(tick, 'askPrice') and len(tick.askPrice) >= 1:
                                price = _positive_price(tick.askPrice[0])
                                if price is not None:
                                    logger.info(f"获取到 {formatted_stock_code} 卖一价: {price:.2f}")
                            elif isinstance(tick, dict) and 'askPrice' in tick:
                                ask_prices = tick['askPrice']
                                if len(ask_prices) >= 3:
                                    price = _positive_price(ask_prices[2])
                                    if price is not None:
                                        logger.info(f"获取到 {formatted_stock_code} 卖三价: {price:.2f}")
                                if price is None and len(ask_prices) >= 1:
                                    price = _positive_price(ask_prices[0])
                                    if price is not None:
                                        logger.info(f"获取到 {formatted_stock_code} 卖一价: {price:.2f}")
                    except Exception as e:
                        logger.warning(f"获取 {formatted_stock_code} 价格时出错: {str(e)}")

                    # 如果仍然没有获取到价格，尝试使用最新行情
                    if price is None:
                        latest_quote = self.data_manager.get_latest_data(stock_code)
                        if latest_quote:
                            price = (
                                _positive_price(latest_quote.get('lastPrice')) or
                                _positive_price(latest_quote.get('close'))
                            )
                            if price is not None:
                                logger.info(f"使用 {formatted_stock_code} 最新价: {price:.2f}")
                
                # 确保价格有效
                if price is None or price <= 0:
                    logger.error(f"无法获取有效的买入价格，交易取消")
                    return None

                # 实盘限价委托：夹取到当日涨跌停区间，避免越界被交易所废单
                if not is_simulation:
                    price = self._clamp_order_price_to_daily_limits(formatted_stock_code, price, '买入')
                
                # 如果指定了金额而不是数量，计算数量
                if strategy not in ('M_real', 'M_simu', 'manual', 'manual_real', 'manual_simu'):
                    held = self.position_manager.get_position(formatted_stock_code)
                    if (config.ENABLE_DYNAMIC_STOP_PROFIT and is_restricted_stop_loss(
                            held, price,
                            config.STOP_LOSS_RATIO)):
                        logger.warning(f"{formatted_stock_code} 已达止损条件且股份受限，暂停新增自动买入")
                        return None
                if volume is None and amount is not None:
                    volume = int(amount / price / 100) * 100  # 向下取整到100的整数倍
                    if volume == 0 and amount > 0:
                        volume = 100  # 确保至少买入100股

                # 确保volume是整数类型 
                if volume is not None:
                    volume = int(float(volume))  # 转换为整数
                    logger.info(f"买入数量类型转换: {volume} (类型: {type(volume)})")

                if volume <= 0:
                    logger.error(f"买入数量必须大于0: {volume}")
                    return None
                
                # 模拟交易模式处理
                if is_simulation:
                    # 调用 position_manager 的模拟买入方法
                    success = self.position_manager.simulate_buy_position(
                        stock_code=formatted_stock_code,
                        buy_volume=volume,
                        buy_price=price,
                        strategy=strategy if strategy != 'default' else 'simu'
                    )
                    
                    if success:
                        sim_order_id = self._generate_sim_order_id()
                        logger.info(f"[模拟] 买入 {formatted_stock_code} 成功，委托号={sim_order_id}, 委托价={price:.2f}, 数量={volume}")
                        return sim_order_id
                    else:
                        logger.error(f"[模拟] 买入 {formatted_stock_code} 失败")
                        return None
                
                if self._has_recent_unknown_order_submission(formatted_stock_code, 'BUY'):
                    return None

                # 自动买入硬上限独立于可买入检查的异常兜底。
                if strategy not in ('M_real', 'M_simu', 'manual', 'manual_real', 'manual_simu'):
                    risk_key = self._reserve_auto_buy(formatted_stock_code, price, volume, strategy, price_type,
                        **({"rejection_detail": rejection_detail} if rejection_detail is not None else {}))
                    if risk_key is None:
                        return None

                # 实盘交易模式处理
                # 使用qmt_trader检查股票是否可买入
                can_buy = True
                try:
                    can_buy = self.position_manager.qmt_trader.check_stock_is_av_buy(
                        stock=formatted_stock_code,
                        price=price, 
                        amount=volume
                    )
                except Exception as e:
                    logger.warning(f"检查股票是否可买入时出错: {str(e)}，将继续尝试买入")
                    can_buy = True  # 如果检查失败，仍然尝试买入
                
                if not can_buy:
                    logger.error(f"买入 {formatted_stock_code} 未通过可买入检查")
                    return None

                if not self._ensure_trade_push_ready_before_submit(formatted_stock_code, 'BUY'):
                    return None

                # 重试机制
                max_retries = 3
                retry_count = 0
                order_id = None
                submitted_but_unconfirmed = False

                if self._has_recent_unknown_order_submission(formatted_stock_code, 'BUY'):
                    return None

                while retry_count < max_retries:
                    if signal_info and signal_info.get('is_reorder') and not config.is_global_monitor_enabled():
                        logger.info(f"[REORDER] {formatted_stock_code} 自动操作已关闭，停止买入重挂")
                        return None
                    try:
                        # 使用position_manager中的easy_qmt_trader进行买入
                        order_remark = "ab_" + request_id[:24] if request_id else f"auto_{strategy}"
                        submitted_at = time.time()
                        risk_submitted = True
                        returned_id = self.position_manager.qmt_trader.buy(
                            security=formatted_stock_code,
                            price=price,
                            amount=volume,
                            price_type=price_type,
                            strategy_name=strategy,
                            order_remark=order_remark,
                            **({"request_id": request_id} if request_id and
                               getattr(self.position_manager.qmt_trader, 'source_backend', None) == 'ipc' else {})
                        )

                        # 关键修复: 转换 seq 号为真实 order_id
                        if returned_id:
                            self._update_buy_reservation(risk_key, returned_id)
                            order_id = self.position_manager._get_real_order_id(
                                returned_id,
                                stock_code=formatted_stock_code,
                                side='BUY',
                                volume=volume,
                                strategy=strategy,
                                order_remark=order_remark,
                                submitted_at=submitted_at,
                                price=self._order_query_match_price(price_type, price),
                            )
                            if not order_id:
                                submitted_but_unconfirmed = True
                                self._mark_unknown_order_submission(
                                    formatted_stock_code, 'BUY', returned_id, price, volume, strategy,
                                    signal_type=signal_type,
                                    signal_info=signal_info
                                )
                                logger.error(
                                    f"[E_ORDER_BUY_UNKNOWN] 买入 {formatted_stock_code} 已收到QMT异步seq但未收到真实order_id，"
                                    f"请求序号={returned_id}。本次按未知提交处理并停止重试，避免重复实盘发单"
                                )
                                break
                            # order_id=-1 表示QMT拒绝委托（账户限制/行情未就绪等），不重试不保存记录
                            if order_id == -1:
                                risk_submitted = False
                                logger.error(f"[E_ORDER_BUY_REJECT] 买入 {formatted_stock_code} 被QMT拒绝 "
                                             f"(委托号=-1, 请求序号={returned_id}), 停止重试，不保存交易记录")
                                order_id = None
                                self._clear_unknown_order_submission(formatted_stock_code, 'BUY')
                                break
                        else:
                            risk_submitted = False
                            order_id = None

                        if order_id and order_id > 0:
                            self._update_buy_reservation(risk_key, order_id)
                            self._clear_unknown_order_submission(formatted_stock_code, 'BUY')
                            should_defer_record = self._should_defer_trade_record_until_deal(
                                strategy,
                                is_simulation=False
                            )
                            trade_saved = True
                            if should_defer_record:
                                logger.info(
                                    f"实盘买入委托已提交，等待成交确认后写入交易流水: "
                                    f"{stock_code}, 委托号={order_id}, 策略={strategy}"
                                )
                            else:
                                trade_time = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                                trade_saved= self._save_trade_record(
                                    stock_code=formatted_stock_code,
                                    trade_time=trade_time,
                                    trade_type='BUY',
                                    price=price,
                                    volume=volume,
                                    amount=price * volume,
                                    trade_id=f"ORDER_{order_id}",  # 使用订单ID作为交易ID
                                    commission=None,  # 由 settlement_db 按配置费率统一估算
                                    strategy=strategy
                                )
                            if trade_saved:
                                # 缓存订单信息，供回调使用
                                self.order_cache[str(order_id)] = {
                                    'stock_code': formatted_stock_code,
                                    'strategy': strategy,
                                    'trade_type': 'BUY',
                                    'price': price,
                                    'volume': volume,
                                    'order_time': datetime.now(),
                                    'amount': amount
                                }
                                
                                logger.info(f"实盘买入订单已下达并记录: {stock_code}, 委托号={order_id}, 策略={strategy}")

                                if signal_type and signal_info and not is_simulation:
                                    try:
                                        tracking_info = dict(signal_info)
                                        tracking_info.setdefault('order_side', 'BUY')
                                        tracking_info['volume'] = volume
                                        tracking_info.setdefault('current_price', price)
                                        self.position_manager.track_order(
                                            stock_code=formatted_stock_code,
                                            order_id=str(order_id),
                                            signal_type=signal_type,
                                            signal_info=tracking_info
                                        )
                                    except Exception as track_error:
                                        logger.warning(f"跟踪买入委托单失败（不影响交易）: {str(track_error)}")

                                # 注册回调
                                if callback:
                                    self.callbacks[order_id] = callback
                            break
                        else:
                            logger.warning(f"[E_ORDER_BUY_002] 买入 {formatted_stock_code} 下单失败 (委托号=None)，将在1秒后重试 ({retry_count + 1}/{max_retries})，原因: QMT返回空委托号，可能是行情未就绪或账户限制")
                            retry_count += 1
                            time.sleep(1)  # 等待1秒再重试
                    except Exception as e:
                        logger.error(f"[E_ORDER_BUY_003] 买入 {formatted_stock_code} 提交结果未知: {e}，保留预占并停止重试")
                        gateway_request = getattr(e, 'request_id', None)
                        self._mark_unknown_order_submission(
                            formatted_stock_code, 'BUY', None, price, volume, strategy,
                            signal_type=signal_type, signal_info=signal_info, request_id=gateway_request)
                        if gateway_request:
                            self._update_buy_reservation(risk_key, request_id=gateway_request)
                        break

                if submitted_but_unconfirmed:
                    logger.error(
                        f"[E_ORDER_BUY_UNKNOWN_FINAL] 买入 {formatted_stock_code} 返回失败给上层，"
                        f"但券商侧可能已接收该seq，请以QMT委托/成交回报和持仓同步为准"
                    )
                    return None

                if not order_id:
                    logger.error(f"[E_ORDER_BUY_099] 买入 {formatted_stock_code} 经过 {max_retries} 次重试后仍然失败，已放弃。建议: 检查QMT连接状态、账户资金是否充足、以及网络是否正常")
                    return None
                
                # 注册回调
                if callback:
                    self.callbacks[order_id] = callback
                
                return order_id
                    
            except Exception as e:
                logger.error(f"买入 {stock_code} 时出错: {str(e)}")
                return None
            finally:
                if risk_key and not risk_submitted:
                    self._update_buy_reservation(risk_key, release=True)
    
    def sell_stock(self, stock_code, volume=None, price=None, ratio=None, price_type=xtc.FIX_PRICE, callback=None, strategy='default', signal_type=None, signal_info=None):
        """
        卖出股票

        参数:
        stock_code (str): 股票代码
        volume (int): 卖出数量，与ratio二选一
        price (float): 卖出价格，为None时使用买三价
        ratio (float): 卖出比例，0-1之间，与volume二选一
        price_type (int): 价格类型，默认 11=FIX_PRICE(限价)。限价单由交易所接收
                          我们传入的价格；5=LATEST_PRICE 会把定价权交给 QMT 客户端。
        callback (function): 成交回调函数
        strategy (str): 策略标识
        signal_type (str): 信号类型（可选，用于委托单跟踪）
        signal_info (dict): 信号详情（可选，用于委托单跟踪）

        返回:
        str: 委托编号，失败返回None
        """
        with self.trade_lock:
            try:
                # 修复：处理price或ratio为None的情况，避免格式化异常
                price_str = f"{price:.2f}" if price is not None else "None"
                ratio_str = f"{ratio:.2f}" if ratio is not None else "None"
                logger.info(f"开始卖出处理: {stock_code}, volume={volume}, price={price_str}, ratio={ratio_str}, price_type={price_type}")

                # 检查是否为模拟交易模式
                is_simulation = hasattr(config, 'ENABLE_SIMULATION_MODE') and config.ENABLE_SIMULATION_MODE
                logger.info(f"是否为模拟交易模式: {is_simulation}")

                # 检查qmt_trader是否初始化（模拟模式跳过此检查）
                if not is_simulation:
                    if not hasattr(self.position_manager, 'qmt_trader') or self.position_manager.qmt_trader is None:
                        logger.error("qmt_trader未初始化，无法下单")
                        return None

                formatted_stock_code = self._format_stock_code_for_order(stock_code, is_simulation)
                
                # 检查是否在交易时间
                is_trade_time = config.is_trade_time()
                
                if not is_trade_time and not is_simulation:
                    logger.warning("当前不是交易时间，无法下单")
                    return None
                
                # 检查卖出权限
                if hasattr(config, 'ENABLE_ALLOW_SELL') and not config.ENABLE_ALLOW_SELL and not is_simulation:
                    logger.warning("[E_ALLOW_SELL_001] 系统当前不允许卖出操作 (ENABLE_ALLOW_SELL=False)，请检查配置管理器或手动开启卖出开关")
                    return None

                def _positive_price(value):
                    try:
                        price_value = float(value)
                    except (TypeError, ValueError):
                        return None
                    return price_value if price_value > 0 else None

                if price is not None:
                    normalized_price = _positive_price(price)
                    if normalized_price is None:
                        logger.warning(f"传入卖出价格无效: {price}，改为自动获取买盘/最新价")
                    price = normalized_price

                # 如果未提供价格，获取买三价（提高成交概率）
                if price is None:
                    try:
                        ticks = self._quote_api().get_full_tick([formatted_stock_code])
                        if ticks and formatted_stock_code in ticks:
                            tick = ticks[formatted_stock_code]
                            if hasattr(tick, 'bidPrice') and len(tick.bidPrice) >= 3:
                                price = _positive_price(tick.bidPrice[2])
                                if price is not None:
                                    logger.info(f"获取到 {formatted_stock_code} 买三价: {price:.2f}")
                            if price is None and hasattr(tick, 'bidPrice') and len(tick.bidPrice) >= 1:
                                price = _positive_price(tick.bidPrice[0])
                                if price is not None:
                                    logger.info(f"获取到 {formatted_stock_code} 买一价: {price:.2f}")
                            elif isinstance(tick, dict) and 'bidPrice' in tick:
                                bid_prices = tick['bidPrice']
                                if len(bid_prices) >= 3:
                                    price = _positive_price(bid_prices[2])
                                if price is None and len(bid_prices) >= 1:
                                    price = _positive_price(bid_prices[0])
                    except Exception as e:
                        logger.warning(f"获取 {formatted_stock_code} 价格时出错: {str(e)}")

                    # 如果仍然没有获取到价格，尝试使用最新行情
                    if price is None:
                        latest_quote = self.data_manager.get_latest_data(stock_code)
                        if latest_quote:
                            price = (
                                _positive_price(latest_quote.get('lastPrice')) or
                                _positive_price(latest_quote.get('close'))
                            )
                
                # 确保价格有效
                if price is None or price <= 0:
                    logger.error(f"无法获取有效的卖出价格，交易取消")
                    return None

                # 实盘限价委托：夹取到当日涨跌停区间，避免越界被交易所废单
                if not is_simulation:
                    price = self._clamp_order_price_to_daily_limits(formatted_stock_code, price, '卖出')
                
                # 如果指定了比例而不是数量，计算数量
                if volume is None and ratio is not None:
                    position = self.position_manager.get_position(formatted_stock_code)
                    if not position and formatted_stock_code != stock_code:
                        position = self.position_manager.get_position(stock_code)
                    if not position:
                        logger.error(f"未持有 {stock_code}，无法卖出")
                        return None
                    
                    total_volume = position.get('available', 0)
                    volume = int(total_volume * ratio / 100) * 100  # 转换为100的整数倍
                    
                    if volume <= 0:
                        logger.error(f"计算的卖出数量必须大于0: {volume}")
                        return None
                    
                # 确保volume是整数类型
                if volume is not None:
                    volume = int(float(volume))  # 转换为整数
                    logger.info(f"卖出数量类型转换: {volume} (类型: {type(volume)})") 

                if volume <= 0:
                    logger.error(f"卖出数量必须大于0: {volume}")
                    return None
                
                # 模拟交易模式处理
                if is_simulation:
                    # 处理模拟交易
                    sim_order_id = self._generate_sim_order_id()
                    trade_time = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                    
                    # 记录模拟交易
                    trade_saved = self._save_trade_record(
                        stock_code=formatted_stock_code,
                        trade_time=trade_time,
                        trade_type='SELL',
                        price=price,
                        volume=volume,
                        amount=price * volume,
                        trade_id=sim_order_id,
                        commission=None,  # 由 settlement_db 按配置费率统一估算
                        strategy=strategy if strategy != 'default' else 'simu'  # 如果没有指定策略，则使用'simu'
                    )

                    # 更新持仓
                    self._update_position_after_trade(formatted_stock_code, 'SELL', price, volume)
                    
                    # 更新模拟账户资金
                    revenue = price * volume * 0.9987  # 扣除手续费
                    self.simulation_balance += revenue
                    config.SIMULATION_BALANCE = self.simulation_balance
                    logger.info(f"模拟账户资金更新: +{revenue:.2f}, 余额: {self.simulation_balance:.2f}")
                    
                    logger.info(f"[模拟] 卖出 {formatted_stock_code} 成功，委托号={sim_order_id}, 委托价={price:.2f}, 数量={volume}")
                    return sim_order_id
                
                # 实盘交易模式处理
                # 使用qmt_trader检查股票是否可卖出
                can_sell = True
                try:
                    # 提取6位股票代码用于持仓检查（去掉.SZ/.SH后缀）
                    check_stock_code = formatted_stock_code.split('.')[0] if '.' in formatted_stock_code else formatted_stock_code
                    can_sell = self.position_manager.qmt_trader.check_stock_is_av_sell(
                        stock=check_stock_code,  # 使用6位代码进行检查
                        amount=volume
                    )
                    logger.info(f"可卖出检查: 原始代码={formatted_stock_code}, 检查代码={check_stock_code}, 结果={can_sell}")
                except Exception as e:
                    logger.warning(f"检查股票是否可卖出时出错: {str(e)}，暂停本次卖出")
                    can_sell = False
                
                if not can_sell:
                    logger.error(f"卖出 {formatted_stock_code} 未通过可卖出检查")
                    return None

                if not self._ensure_trade_push_ready_before_submit(formatted_stock_code, 'SELL'):
                    return None

                # 重试机制
                max_retries = 3
                retry_count = 0
                order_id = None
                submitted_but_unconfirmed = False

                if self._has_recent_unknown_order_submission(formatted_stock_code, 'SELL'):
                    return None

                while retry_count < max_retries:
                    if signal_info and signal_info.get('is_reorder') and not config.is_global_monitor_enabled():
                        logger.info(f"[REORDER] {formatted_stock_code} 自动操作已关闭，停止卖出重挂")
                        return None
                    try:
                        # 参考buy_stock：使用easy_qmt_trader进行卖出
                        order_remark = f"auto_{strategy}"
                        submitted_at = time.time()
                        returned_id = self.position_manager.qmt_trader.sell(
                            security=formatted_stock_code,
                            price=price,
                            amount=volume,
                            price_type=price_type,
                            strategy_name=strategy,
                            order_remark=order_remark
                        )

                        # 关键修复: 转换 seq 号为真实 order_id
                        if returned_id:
                            order_id = self.position_manager._get_real_order_id(
                                returned_id,
                                stock_code=formatted_stock_code,
                                side='SELL',
                                volume=volume,
                                strategy=strategy,
                                order_remark=order_remark,
                                submitted_at=submitted_at,
                                price=self._order_query_match_price(price_type, price),
                            )
                            if not order_id:
                                submitted_but_unconfirmed = True
                                self._mark_unknown_order_submission(
                                    formatted_stock_code, 'SELL', returned_id, price, volume, strategy,
                                    signal_type=signal_type,
                                    signal_info=signal_info
                                )
                                logger.error(
                                    f"[E_ORDER_SELL_UNKNOWN] 卖出 {formatted_stock_code} 已收到QMT异步seq但未收到真实order_id，"
                                    f"请求序号={returned_id}。本次按未知提交处理并停止重试，避免重复实盘发单"
                                )
                                break
                            # order_id=-1 表示QMT拒绝委托，不重试不保存记录
                            if order_id == -1:
                                logger.error(f"[E_ORDER_SELL_REJECT] 卖出 {formatted_stock_code} 被QMT拒绝 "
                                             f"(委托号=-1, 请求序号={returned_id}), 停止重试，不保存交易记录")
                                order_id = None
                                self._clear_unknown_order_submission(formatted_stock_code, 'SELL')
                                break
                        else:
                            order_id = None

                        if order_id and order_id > 0:
                            self._clear_unknown_order_submission(formatted_stock_code, 'SELL')
                            should_defer_record = self._should_defer_trade_record_until_deal(
                                strategy,
                                is_simulation=False
                            )
                            trade_saved = True
                            if should_defer_record:
                                logger.info(
                                    f"实盘卖出委托已提交，等待成交确认后写入交易流水: "
                                    f"{stock_code}, 委托号={order_id}, 策略={strategy}"
                                )
                            else:
                                trade_time = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                                trade_saved = self._save_trade_record(
                                    stock_code=formatted_stock_code,
                                    trade_time=trade_time,
                                    trade_type='SELL',
                                    price=price,
                                    volume=volume,
                                    amount=price * volume,
                                    trade_id=f"ORDER_{order_id}",  # 使用订单ID作为交易ID
                                    commission=None,  # 由 settlement_db 统一估算（卖出会计入印花税）
                                    strategy=strategy
                                )

                            if trade_saved:
                                # 参考buy_stock：缓存订单信息
                                self.order_cache[str(order_id)] = {
                                    'stock_code': formatted_stock_code,
                                    'strategy': strategy,
                                    'trade_type': 'SELL',
                                    'price': price,
                                    'volume': volume,
                                    'order_time': datetime.now(),
                                    'amount': price * volume
                                }
                                
                                # 这里的 price 是传给 qmt_trader 的报价基准；实际报出去的委托价
                                # 由 easy_qmt_trader.select_slippage() 加滑点后得到，两者并不相等，
                                # 准确的委托价以 easy_qmt_trader 的「卖出请求提交」日志为准。
                                logger.info(f"卖出 {formatted_stock_code} 下单成功，委托号={order_id}, 报价基准={price:.2f}, 数量={volume}, 价格类型={price_type}")

                                # 🔑 新增：跟踪委托单（用于超时管理，仅卖出信号）
                                if signal_type and signal_info and not is_simulation:
                                    try:
                                        tracking_info = dict(signal_info)
                                        tracking_info.setdefault('order_side', 'SELL')
                                        tracking_info['volume'] = volume
                                        tracking_info.setdefault('current_price', price)
                                        self.position_manager.track_order(
                                            stock_code=formatted_stock_code,
                                            order_id=str(order_id),
                                            signal_type=signal_type,
                                            signal_info=tracking_info
                                        )
                                    except Exception as track_error:
                                        logger.warning(f"跟踪委托单失败（不影响交易）: {str(track_error)}")

                                # 注册回调（如果有）
                                if callback:
                                    self.callbacks[order_id] = callback

                            break
                        else:
                            logger.warning(f"[E_ORDER_SELL_002] 卖出 {formatted_stock_code} 下单失败 (委托号=None)，将在1秒后重试 ({retry_count + 1}/{max_retries})，原因: QMT返回空委托号，可能是持仓不足或账户限制")
                            retry_count += 1
                            time.sleep(1)

                    except Exception as e:
                        gateway_request = getattr(e, 'request_id', None)
                        if gateway_request:
                            self._mark_unknown_order_submission(
                                formatted_stock_code, 'SELL', None, price, volume, strategy,
                                signal_type=signal_type, signal_info=signal_info, request_id=gateway_request)
                            logger.error(f"[E_ORDER_SELL_UNKNOWN] 卖出 {formatted_stock_code} 结果未知，保留原请求并停止重试")
                            break
                        logger.error(f"[E_ORDER_SELL_003] 卖出 {formatted_stock_code} 发生异常: {str(e)}，将在1秒后重试 ({retry_count + 1}/{max_retries})")
                        retry_count += 1
                        time.sleep(1)

                if submitted_but_unconfirmed:
                    logger.error(
                        f"[E_ORDER_SELL_UNKNOWN_FINAL] 卖出 {formatted_stock_code} 返回失败给上层，"
                        f"但券商侧可能已接收该seq，请以QMT委托/成交回报和持仓同步为准"
                    )
                    return None

                if not order_id:
                    logger.error(f"[E_ORDER_SELL_099] 卖出 {formatted_stock_code} 经过 {max_retries} 次重试后仍然失败，已放弃。建议: 检查QMT连接状态、持仓是否可用、是否有未成交委托单占用可卖数量")
                    return None
                
                # 注册回调
                if callback:
                    self.callbacks[order_id] = callback
                
                return order_id
                    
            except Exception as e:
                logger.error(f"卖出 {stock_code} 时出错: {str(e)}")
                return None
    
    def cancel_order(self, order_id, stock_code=None):
        """
        撤销委托

        参数:
        order_id (str): 委托编号
        stock_code (str): 股票代码，仅用于日志标识，可为None

        返回:
        bool: 是否成功发送撤单请求
        """
        try:
            order_id = str(order_id)

            # 检查是否为模拟交易模式下的订单
            if order_id.startswith("SIM"):
                logger.info(f"[模拟] 撤单请求已处理，委托号={order_id}")
                return True

            # 撤单统一委托给 PositionManager._cancel_order:
            # 它对接真实交易通道(easy_qmt_trader / IPC / RPC)并自带重试，
            # 避免在此维护第二套撤单实现
            cancel_func = getattr(self.position_manager, '_cancel_order', None)
            if not callable(cancel_func):
                logger.error(f"没有找到可用的撤单方法，委托号={order_id}")
                return False

            ret = cancel_func(stock_code or f"order#{order_id}", order_id)

            if ret:
                logger.info(f"撤单请求已发送，委托号={order_id}")
                return True
            else:
                logger.error(f"撤单请求发送失败，委托号={order_id}")
                return False
                
        except Exception as e:
            logger.error(f"撤销委托 {order_id} 时出错: {str(e)}")
            return False
    
    def get_orders(self, status=None):
        """
        获取委托列表
        
        参数:
        status (int): 委托状态过滤，为None时获取所有委托
        
        返回:
        list: 委托列表
        """
        try:
            orders = None
            
            # 尝试不同的API调用方式
            if self.trader and hasattr(self.trader, 'query_order'):
                # 如果使用对象API
                orders = self.trader.query_order()
            elif hasattr(xtt, 'query_order'):
                # 如果使用函数式API
                orders = xtt.query_order(self.account_id, self.account_type)
            
            if not orders:
                return []
            
            order_list = []
            for order in orders:
                # 如果指定了状态过滤，跳过不匹配的委托
                if status is not None and order.m_nOrderStatus != status:
                    continue
                
                order_list.append({
                    'order_id': order.m_strOrderSysID,
                    'stock_code': order.m_strInstrumentID,
                    'stock_name': order.m_strInstrumentName,
                    'direction': 'BUY' if order.m_nDirection == DIRECTION_BUY else 'SELL',
                    'price': order.m_dLimitPrice,
                    'volume': order.m_nVolumeTotalOriginal,
                    'traded_volume': order.m_nVolumeTraded,
                    'status': order.m_nOrderStatus,
                    'status_desc': self._get_order_status_desc(order.m_nOrderStatus),
                    'submit_time': order.m_strInsertTime
                })
            
            return order_list
            
        except Exception as e:
            logger.error(f"获取委托列表时出错: {str(e)}")
            return []
    
    def _get_order_status_desc(self, status):
        """获取委托状态描述"""
        return config.ORDER_STATUS_LABELS.get(status, "未知")
    
    def get_trades(self, start_date=None, end_date=None):
        """
        获取成交记录

        参数:
        start_date (str): 开始日期，格式 'YYYY-MM-DD'
        end_date (str): 结束日期，格式 'YYYY-MM-DD'

        返回:
        pandas.DataFrame: 成交记录
        """
        try:
            # ⚠️ 检查数据库连接是否已关闭
            if not self.conn:
                logger.debug("[TRADING] 数据库连接已关闭，跳过获取成交记录")
                return pd.DataFrame()

            columns = {row[1] for row in self.conn.execute("PRAGMA table_info(trade_records)")}
            query = "SELECT * FROM trade_records"
            params = []
            if 'row_status' in columns:
                query += " WHERE COALESCE(row_status,'active')='active'"

            if start_date:
                query += (" AND " if ' WHERE ' in query else " WHERE ") + "trade_time >= ?"
                params.append(start_date + " 00:00:00")

                if end_date:
                    query += " AND trade_time <= ?"
                    params.append(end_date + " 23:59:59")
            elif end_date:
                query += (" AND " if ' WHERE ' in query else " WHERE ") + "trade_time <= ?"
                params.append(end_date + " 23:59:59")

            query += " ORDER BY trade_time DESC"

            df = pd.read_sql_query(query, self.conn, params=params)
            return df

        except Exception as e:
            error_str = str(e).lower()
            # 区分数据库关闭错误和真正的错误
            if "closed database" in error_str or "database is locked" in error_str:
                logger.debug(f"[TRADING] 数据库已关闭或锁定，跳过获取成交记录: {str(e)}")
            else:
                logger.error(f"获取成交记录时出错: {str(e)}")
            return pd.DataFrame()
    
    def close(self):
        """关闭交易执行器"""
        try:
            # 尝试不同的关闭方法
            if self.trader:
                # 如果使用对象API
                if hasattr(self.trader, 'logout'):
                    self.trader.logout()
                elif hasattr(self.trader, 'close'):
                    self.trader.close()
            else:
                # 如果使用函数式API
                if hasattr(xtt, 'stop'):
                    xtt.stop()
                elif hasattr(xtt, 'disconnect'):
                    xtt.disconnect()
                
                # 取消数据订阅
                if hasattr(xtt, 'unsubscribe_trade_data'):
                    xtt.unsubscribe_trade_data(self.account_id, self.account_type)
            
            logger.info("交易执行器已关闭")
            
        except Exception as e:
            logger.error(f"关闭交易执行器时出错: {str(e)}")


# 单例模式
_instance = None
_instance_lock = threading.RLock()

def get_trading_executor():
    """串行完成实例初始化，防止启动回调与主线程重复创建对象。"""
    global _instance
    with _instance_lock:
        if _instance is None:
            _instance = TradingExecutor()
        return _instance
