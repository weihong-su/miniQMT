"""自动选股日历冷启动；只补齐统一日历缓存，不联网或分发上游凭证。"""
from datetime import datetime, timedelta
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import sqlite3
import threading

import config
import trade_calendar

_lock = threading.Lock()


@lru_cache(maxsize=1)
def _snapshot(path, stamp):
    value = json.loads(Path(path).read_text(encoding="utf-8"))
    start = datetime.strptime(value["start"], "%Y-%m-%d").date()
    end = datetime.strptime(value["end"], "%Y-%m-%d").date()
    rows = value["data"]
    if (value.get("source") != "tushare" or value.get("exchange") != "SSE"
            or not 0 <= (end-start).days <= config.AUTOBUY_HISTORY_MAX_BARS
            or len(rows) != (end-start).days+1):
        raise ValueError("交易日历快照来源或覆盖范围无效")
    for index, row in enumerate(rows):
        if (len(row) != 2 or row[0] != (start+timedelta(days=index)).isoformat()
                or type(row[1]) is not int or row[1] not in (0, 1)):
            raise ValueError("交易日历快照存在日期缺口或非法状态")
    digest = hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode()).hexdigest()
    if value.get("sha256") != digest:
        raise ValueError("交易日历快照校验和不符")
    return value


def bootstrap_calendar(reference, expected=None):
    info = dict(source="weekday_fallback", confident=False, written=0, start=None, end=None)
    try:
        path = Path(config.AUTOBUY_CALENDAR_SNAPSHOT_FILE)
        snapshot = _snapshot(str(path), path.stat().st_mtime_ns)
        info.update(start=snapshot["start"], end=snapshot["end"])
        with _lock:
            conn = trade_calendar._connect()
            try:
                count = conn.execute(
                    "SELECT COUNT(*) FROM trade_calendar WHERE source='tushare' AND cal_date BETWEEN ? AND ?",
                    (snapshot["start"], snapshot["end"])).fetchone()[0]
                if count < len(snapshot["data"]):
                    before = conn.total_changes
                    conn.executemany(
                        """INSERT INTO trade_calendar(cal_date,is_open,source,updated_at)
                           VALUES (?,?,'tushare',?)
                           ON CONFLICT(cal_date) DO UPDATE SET
                             is_open=excluded.is_open,source=excluded.source,updated_at=excluded.updated_at
                           WHERE trade_calendar.source IS NULL OR trade_calendar.source<>'tushare'""",
                        [(day, opened, datetime.now().isoformat()) for day, opened in snapshot["data"]])
                    conn.commit()
                    info["written"] = conn.total_changes-before
            finally:
                conn.close()
            if info["written"] or not trade_calendar.is_trading_day_confident(reference)[1]:
                trade_calendar.clear_cache()
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error) as exc:
        info["snapshot_error"] = type(exc).__name__
    last = trade_calendar._coerce_date(reference)
    first = trade_calendar._coerce_date(expected) if expected is not None else last
    days = (last-first).days
    info["confident"] = (0 <= days <= config.AUTOBUY_HISTORY_MAX_BARS and all(
        trade_calendar.is_trading_day_confident(first+timedelta(days=i))[1] for i in range(days+1)))
    if info["confident"]:
        info["source"] = "tushare_snapshot" if info["written"] else "local_cache"
    return info
