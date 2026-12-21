"""尾盘买入执行前校验；成交和持仓仍由原执行器管理。"""
from datetime import datetime
from logger import get_logger
import math

import config
import Methods
import settlement_db

logger = get_logger("autobuy_api")


def execute_sector_buy(stock_code, request_data, position_manager, executor):
    """自动来源统一校验；请求台账在实际提交前占位。"""
    account = str(settlement_db.get_account_id())
    if str(request_data.get("account_id") or "") != account:
        return None
    source = request_data.get("automatic_source", "sector_pullback")
    rid = request_data.get("request_id")
    try:
        code = Methods.add_xt_suffix(stock_code)
        if rid:
            from autobuy.request_ledger import read_request, claim_request, finish_request
            previous = read_request(rid)
            if previous:
                if (previous["stock_code"] != code or previous["source"] != source
                        or bool(previous["simulation"]) != bool(config.ENABLE_SIMULATION_MODE)):
                    return None
                return previous["order_id"] if previous["state"] == "submitted" else None
        if not config.ENABLE_AUTO_OPERATION or not config.ENABLE_ALLOW_BUY:
            return None
        if ("simulation_mode" in request_data
                and request_data["simulation_mode"] is not config.ENABLE_SIMULATION_MODE):
            return None
        stamp = datetime.fromisoformat(request_data["signal_time"])
        now = datetime.now()
        if not 0 <= (now - stamp).total_seconds() <= config.SECTOR_AUTOBUY_SIGNAL_MAX_AGE_SECONDS:
            return None
        if not config.is_trade_time():
            return None
        if source == "sector_pullback":
            from .config import find_slot
            if find_slot(now) is None:
                return None
        amount = config.get_autobuy_position_unit()
        quote = executor.data_manager.get_latest_data(code)
        price = float((quote or {}).get("lastPrice") or 0)
        if not math.isfinite(price) or price <= 0:
            return None
        if not position_manager.validate_trading_signal(
                code, "autobuy", {"current_price": price}):
            return None
        if request_data.get("dedup_by_position", True) and position_manager.get_position(code):
            return None
        if rid and not claim_request(rid, source, code, now.strftime("%Y-%m-%d")):
            return None
        kwargs = {"amount": amount,
                  "strategy": config.SECTOR_AUTOBUY_STRATEGY_NAME if source == "sector_pullback"
                  else config.AUTOBUY_STRATEGY_NAME}
        if rid:
            kwargs["request_id"] = rid
        order_id = executor.buy_stock(code, **kwargs)
        if rid:
            unknown = executor._has_recent_unknown_order_submission(code, "BUY")
            if order_id:
                finish_request(rid, "submitted", order_id)
            elif not unknown:
                finish_request(rid, "rejected")
        return order_id
    except (KeyError, TypeError, ValueError) as exc:
        logger.warning("自动买入参数无效: %s", exc)
        return None
