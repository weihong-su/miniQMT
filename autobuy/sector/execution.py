"""尾盘买入执行前校验；成交和持仓仍由原执行器管理。"""
from datetime import datetime
from logger import get_logger
import json
import math
import time

import config
import Methods
import settlement_db

logger = get_logger("autobuy_api")


def execute_sector_buy(stock_code, request_data, position_manager, executor, diagnostics=None):
    """统一校验并返回委托号；可选诊断保留本地阻断环节及行情来源。"""
    detail = diagnostics if diagnostics is not None else {}
    source = request_data.get("automatic_source", "sector_pullback")
    rid = request_data.get("request_id")

    def blocked(stage, reason):
        detail.update(state="blocked", stage=stage, reason=reason, order_id=None)
        logger.warning("自动买入提交前阻断 stock=%s request_id=%s source=%s diagnostic=%s",
                       stock_code, rid, source, json.dumps(detail, ensure_ascii=False))
        return None

    def check_window():
        if not config.ENABLE_AUTO_OPERATION or not config.ENABLE_ALLOW_BUY:
            return "automatic_buy_disabled"
        if ("simulation_mode" in request_data
                and request_data["simulation_mode"] is not config.ENABLE_SIMULATION_MODE):
            return "simulation_mode_mismatch"
        now = datetime.now()
        age = (now - datetime.fromisoformat(request_data["signal_time"])).total_seconds()
        detail["signal_age_seconds"] = round(age, 3)
        if not 0 <= age <= config.SECTOR_AUTOBUY_SIGNAL_MAX_AGE_SECONDS:
            return "signal_expired"
        if not config.is_trade_time():
            return "outside_trade_time"
        if source == "sector_pullback":
            from .config import find_slot
            if find_slot(now) is None:
                return "outside_autobuy_slot"
        return None

    try:
        account = str(settlement_db.get_account_id())
        if str(request_data.get("account_id") or "") != account:
            return blocked("identity", "account_mismatch")
        code = Methods.add_xt_suffix(stock_code)
        if rid:
            from autobuy.request_ledger import read_request, claim_request, finish_request
            previous = read_request(rid)
            if previous:
                if (previous["stock_code"] != code or previous["source"] != source
                        or bool(previous["simulation"]) != bool(config.ENABLE_SIMULATION_MODE)):
                    return blocked("identity", "request_identity_mismatch")
                detail.update(state=previous["state"], stage="request_ledger",
                              reason="existing_request", order_id=previous["order_id"])
                return previous["order_id"] if previous["state"] == "submitted" else None
        reason = check_window()
        if reason:
            return blocked("preflight", reason)
        amount = config.get_autobuy_position_unit()
        dm = executor.data_manager
        deadline = time.monotonic() + config.AUTOBUY_QUOTE_WAIT_SECONDS
        while True:
            quote = dm.get_latest_data(code)
            reader = getattr(getattr(dm, "xt", None), "get_quote_status", None)
            status = reader(code) if callable(reader) else {}
            detail["quote"] = status if isinstance(status, dict) else {}
            price = float((quote or {}).get("lastPrice") or 0)
            if math.isfinite(price) and price > 0 and quote.get("_tradable") is not False:
                break
            # 仅补偿首次订阅尚未收到导出的竞态；过期或账号异常仍立即阻断。
            waiting = (getattr(config, "ENABLE_QMT_IPC_FALLBACK", False)
                       and detail["quote"].get("reason") == "quote_missing")
            if not waiting or time.monotonic() >= deadline:
                return blocked("quote", detail["quote"].get("reason") or "quote_unavailable")
            reason = check_window()
            if reason:
                return blocked("preflight", reason)
            time.sleep(min(config.AUTOBUY_QUOTE_POLL_SECONDS,
                           max(0, deadline - time.monotonic())))
        reason = check_window()
        if reason:
            return blocked("preflight", reason)
        valid, validation_status, validation_reason = position_manager.validate_trading_signal(
            code, "autobuy", {"current_price": price}, return_reason=True)
        if not valid:
            detail["validation_status"] = validation_status
            return blocked("validation", validation_reason or "signal_validation_failed")
        if request_data.get("dedup_by_position", True) and position_manager.get_position(code):
            return blocked("position", "position_already_exists")
        if rid and not claim_request(rid, source, code, datetime.now().strftime("%Y-%m-%d")):
            return blocked("request_ledger", "request_already_claimed")
        kwargs = {"amount": amount,
                  "strategy": config.SECTOR_AUTOBUY_STRATEGY_NAME if source == "sector_pullback"
                  else config.AUTOBUY_STRATEGY_NAME}
        if rid:
            kwargs["request_id"] = rid
        order_id = executor.buy_stock(code, **kwargs)
        unknown = not order_id and executor._has_recent_unknown_order_submission(code, "BUY")
        state = "submitted" if order_id else "unknown" if unknown else "rejected"
        if rid and state != "unknown":
            finish_request(rid, state, order_id)
        detail.update(state=state, stage="executor", reason=state, order_id=order_id)
        logger.info("自动买入执行结果 stock=%s request_id=%s diagnostic=%s",
                    code, rid, json.dumps(detail, ensure_ascii=False))
        return order_id
    except (KeyError, TypeError, ValueError) as exc:
        detail["error"] = str(exc)
        return blocked("parameters", "invalid_request")
