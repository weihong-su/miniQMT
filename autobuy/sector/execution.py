"""尾盘买入执行前校验；成交和持仓仍由原执行器管理。"""
from datetime import datetime
import logging
import math

import config
import Methods
import settlement_db

logger = logging.getLogger("autobuy.sector.execution")


def execute_sector_buy(stock_code, request_data, position_manager, executor):
    """只接受当前账号、尾盘窗口内的新信号，并走自动买入资金预占。"""
    if not config.ENABLE_AUTO_OPERATION or not config.ENABLE_ALLOW_BUY:
        return None
    if str(request_data.get("account_id") or "") != str(settlement_db.get_account_id()):
        return None
    try:
        stamp = datetime.fromisoformat(request_data["signal_time"])
        now = datetime.now()
        age = (now - stamp).total_seconds()
        if not 0 <= age <= config.SECTOR_AUTOBUY_SIGNAL_MAX_AGE_SECONDS:
            return None
        from .config import find_slot
        if not config.is_trade_time() or find_slot(now) is None:
            return None
        code = Methods.add_xt_suffix(stock_code)
        quote = executor.data_manager.get_latest_data(code)
        price = float((quote or {}).get("lastPrice") or 0)
        if not math.isfinite(price) or price <= 0:
            return None
        if not position_manager.validate_trading_signal(
                code, "sector_pullback_buy", {"current_price": price}):
            return None
        if position_manager.get_position(code):
            return None
        return executor.buy_stock(
            code, amount=config.POSITION_UNIT,
            strategy=config.SECTOR_AUTOBUY_STRATEGY_NAME)
    except (KeyError, TypeError, ValueError) as exc:
        logger.warning("尾盘买入参数无效: %s", exc)
        return None
