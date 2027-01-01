"""单采集机按交易日缓存全市场日线和因子，供各选股实例复用。"""
from datetime import datetime, timedelta
import math
import time

import pandas as pd
import config


def initialize(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS raw_days (date TEXT PRIMARY KEY)")
    conn.execute("""CREATE TABLE IF NOT EXISTS raw_daily (
        ts_code TEXT, trade_date TEXT, open REAL, high REAL, low REAL, close REAL,
        vol REAL, amount REAL, adj_factor REAL, PRIMARY KEY(ts_code, trade_date))""")
    conn.commit()


def _check_budget(store, deadline):
    now = datetime.now()
    import trade_calendar
    if (store._stop.is_set() or time.monotonic()>=deadline
            or (trade_calendar.is_trading_day(now) and
                config.AUTOBUY_PREWARM_CUTOFF <= now.strftime("%H:%M") < config.AUTOBUY_PREWARM_TIMES[-1])):
        raise TimeoutError("批量历史达到预算或进入交易保护时段，保留日级检查点")


def _pages(store, endpoint, date, deadline):
    frames, seen = [], set()
    for page in range(config.AUTOBUY_HISTORY_MAX_PAGES):
        _check_budget(store, deadline)
        frame = store._query(endpoint, trade_date=date,
                             limit=config.AUTOBUY_HISTORY_PAGE_SIZE,
                             offset=page*config.AUTOBUY_HISTORY_PAGE_SIZE)
        if not isinstance(frame, pd.DataFrame):
            raise ValueError("批量分页响应无效")
        if frame.empty:
            break
        codes = set(frame["ts_code"])
        if len(codes)!=len(frame) or seen & codes:
            raise ValueError("批量分页重复，不能确认完整性")
        seen.update(codes)
        frames.append(frame)
        if len(frame)<config.AUTOBUY_HISTORY_PAGE_SIZE:
            break
    else:
        raise ValueError("批量分页未结束，保留检查点等待核验")
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def prewarm(store, end, count):
    day = store._validate("000001.SZ", count, end)
    deadline = time.monotonic()+config.AUTOBUY_PREWARM_TIMEOUT_SECONDS
    _check_budget(store, deadline)
    with store._lock:
        calendar = store._query("trade_cal", exchange="SSE",
            start_date=(day-timedelta(days=count*config.AUTOBUY_HISTORY_LOOKBACK_MULTIPLIER+
                                      config.AUTOBUY_HISTORY_LOOKBACK_PADDING_DAYS)).strftime("%Y%m%d"),
            end_date=day.strftime("%Y%m%d"))
    if not isinstance(calendar, pd.DataFrame) or calendar.empty:
        raise ValueError("批量历史缺少交易日历")
    dates = sorted(str(row.cal_date) for row in calendar.itertuples(index=False) if int(row.is_open)==1)[-count:]
    if len(dates)!=count or dates[-1]!=day.strftime("%Y%m%d"):
        raise ValueError("批量历史日历覆盖不足")
    completed = 0
    for date in dates:
        _check_budget(store, deadline)
        with store._lock:
            exists = store.conn.execute("SELECT 1 FROM raw_days WHERE date=?", (date,)).fetchone()
            if not exists:
                daily = _pages(store, "daily", date, deadline)
                factor = _pages(store, "adj_factor", date, deadline)
                if (not isinstance(daily, pd.DataFrame) or daily.empty
                        or not isinstance(factor, pd.DataFrame) or factor.empty):
                    raise ValueError("批量行情缺失或达到接口截断上限")
                frame = daily.merge(factor[["ts_code","trade_date","adj_factor"]],
                                    on=["ts_code","trade_date"], how="left", validate="one_to_one")
                frame = frame[frame["ts_code"].str.endswith((".SH", ".SZ"))]
                numeric = ["open","high","low","close","vol","amount","adj_factor"]
                frame[numeric] = frame[numeric].apply(pd.to_numeric, errors="raise")
                if (frame.empty or not frame["trade_date"].eq(date).all()
                        or not all(math.isfinite(float(value)) for value in frame[numeric].to_numpy().flat)
                        or (frame[["open","high","low","close","adj_factor"]]<=0).any().any()
                        or (frame[["vol","amount"]]<0).any().any()):
                    raise ValueError("批量行情代码、日期、量价或因子无效")
                columns = ["ts_code","trade_date"]+numeric
                records = [(row[0], row[1])+tuple(float(value) for value in row[2:])
                           for row in frame[columns].itertuples(index=False, name=None)]
                store.conn.executemany("INSERT OR REPLACE INTO raw_daily VALUES (?,?,?,?,?,?,?,?,?)", records)
                store.conn.execute("INSERT OR REPLACE INTO raw_days VALUES (?)", (date,))
                cutoff = (day-timedelta(days=max(count, config.AUTOBUY_HISTORY_BULK_BARS)*
                    config.AUTOBUY_HISTORY_LOOKBACK_MULTIPLIER+
                    config.AUTOBUY_HISTORY_LOOKBACK_PADDING_DAYS)).strftime("%Y%m%d")
                store.conn.execute("DELETE FROM raw_daily WHERE trade_date<?", (cutoff,))
                store.conn.execute("DELETE FROM raw_days WHERE date<?", (cutoff,))
                store.conn.commit()
        completed += 1
        with store._warm_lock:
            store._warm_status.update(end=end, completed_days=completed, total_days=len(dates))
    return dict(end=end, completed_days=completed)


def history(store, code, count, end):
    compact = end.replace("-", "")
    dates = store.conn.execute(
        "SELECT date FROM raw_days WHERE date<=? ORDER BY date DESC LIMIT ?", (compact, count)).fetchall()
    if len(dates)<count or dates[0][0]!=compact:
        return None
    return pd.read_sql_query(
        "SELECT * FROM raw_daily WHERE ts_code=? AND trade_date<=? ORDER BY trade_date DESC LIMIT ?",
        store.conn, params=(code, compact, count))
