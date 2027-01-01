"""只读历史服务客户端；选股机不持有或直接调用 Tushare Token。"""
import json
import math
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import pandas as pd
import config
from .market_recovery import access_key

_lock = threading.Lock()
_cooldowns = {}


_request_lock = threading.Lock()


def _read_document(path, params, deadline):
    if not _request_lock.acquire(timeout=max(0, deadline-time.monotonic())):
        raise TimeoutError("历史读取等待已超过父任务预算")
    try:
        return _read_document_unlocked(path, params, deadline)
    finally:
        _request_lock.release()


def _read_document_unlocked(path, params, deadline):
    url, key = config.AUTOBUY_HISTORY_URL, access_key()
    if not url or not key:
        raise RuntimeError("自动选股历史灾备未配置")
    if time.monotonic() >= deadline:
        raise TimeoutError("历史灾备已超过父任务预算")
    with _lock:
        if time.monotonic() < _cooldowns.get((url, key), 0):
            raise RuntimeError("自动选股历史服务处于冷却期")
    query = urllib.parse.urlencode(params)
    request = urllib.request.Request(url+path+("?"+query if query else ""),
                                    headers={"X-Autobuy-Data-Token": key})
    try:
        with urllib.request.urlopen(request, timeout=min(config.AUTOBUY_HISTORY_TIMEOUT_SECONDS,
                                                         deadline-time.monotonic())) as response:
            raw = response.read(config.AUTOBUY_HISTORY_MAX_RESPONSE_BYTES+1)
        if len(raw) > config.AUTOBUY_HISTORY_MAX_RESPONSE_BYTES:
            raise ValueError("历史响应超过大小限制")
        value = json.loads(raw)
        if value.get("source") != "Tushare":
            raise ValueError("历史来源无效")
        return value
    except urllib.error.HTTPError as exc:
        if exc.code == 400:
            raise ValueError("该标的历史数据暂不可用") from None
        with _lock:
            _cooldowns[(url, key)] = time.monotonic()+config.AUTOBUY_MARKET_COOLDOWN_SECONDS
        raise RuntimeError("历史服务未授权或暂不可用") from None
    except Exception:
        with _lock:
            _cooldowns[(url, key)] = time.monotonic()+config.AUTOBUY_MARKET_COOLDOWN_SECONDS
        raise


def _fetch_window(normalized, count, end, deadline, adjustment):
    value = _read_document("/history", {"code": normalized, "bars": count, "end": end}, deadline)
    if (value.get("code") != normalized or value.get("asof") != end
            or value.get("volume_unit") != "shares" or value.get("amount_unit") != "yuan"
            or value.get("adjustment") != adjustment):
        raise ValueError("历史来源口径或日期不符")
    frame = pd.DataFrame(value["data"])
    required = ["date", "open", "high", "low", "close", "volume", "amount"]
    if frame.empty or any(name not in frame for name in required):
        raise ValueError("历史响应缺少有效日线")
    dates = pd.to_datetime(frame["date"], errors="coerce")
    if (dates.isna().any() or not dates.is_monotonic_increasing or dates.duplicated().any()
            or str(frame["date"].iloc[-1]) != end or len(frame)>count):
        raise ValueError("历史日期或根数无效")
    numeric = required[1:]
    frame[numeric] = frame[numeric].apply(pd.to_numeric, errors="raise")
    if (not all(math.isfinite(float(v)) for v in frame[numeric].to_numpy().flat)
            or (frame[["open","high","low","close"]]<=0).any().any()
            or (frame[["volume","amount"]]<0).any().any()
            or (frame["high"]<frame[["open","low","close"]].max(axis=1)).any()
            or (frame["low"]>frame[["open","high","close"]].min(axis=1)).any()):
        raise ValueError("历史量价关系无效")
    frame.attrs.update(source="Tushare", volume_unit="shares", amount_unit="yuan",
                       adjustment=adjustment, history_only=True)
    return frame


def fetch_history(code, count, end, deadline):
    pure = str(code).split(".")[0]
    normalized = pure+(".SH" if pure.startswith("6") else ".SZ")
    return _fetch_window(normalized, count, end, deadline, "qfq-factor-v1")


def fetch_index_history(code, count, end, deadline):
    pure = str(code).split(".")[0]
    if pure == "999999":
        pure = "000001"
    if pure not in ("000001", "000300", "399001", "399005"):
        raise ValueError("历史灾备不替代通达信板块指数")
    normalized = pure+(".SZ" if pure.startswith("399") else ".SH")
    return _fetch_window(normalized, count, end, deadline, "none")


def fetch_universe(deadline):
    value = _read_document("/universe", {}, deadline)
    rows = value.get("data", [])
    if not rows or len({row["code"] for row in rows}) != len(rows):
        raise ValueError("股票列表缺失或重复")
    if any(not row["code"].endswith((".SH", ".SZ")) or not row.get("name") for row in rows):
        raise ValueError("股票列表格式无效")
    return rows


def fetch_calendar(start, end, deadline):
    from datetime import timedelta
    value = _read_document("/calendar", {"start": start.isoformat(), "end": end.isoformat()}, deadline)
    rows = value.get("data", [])
    expected = [(start+timedelta(days=i)).isoformat() for i in range((end-start).days+1)]
    if [row[0] for row in rows] != expected or any(row[1] not in (0, 1) for row in rows):
        raise ValueError("日历覆盖不完整")
    return rows
