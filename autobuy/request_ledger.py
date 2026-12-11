"""自动买入请求台账：先持久化再提交，重复请求只返回既有结果。"""
from contextlib import closing
from datetime import datetime
import re
import sqlite3

import config
import settlement_db


def _connect():
    conn = sqlite3.connect(config.DB_PATH, timeout=config.AUTOBUY_REQUEST_DB_TIMEOUT_SECONDS)
    conn.row_factory = sqlite3.Row
    conn.execute("""CREATE TABLE IF NOT EXISTS autobuy_requests (
        account TEXT NOT NULL, request_id TEXT NOT NULL, source TEXT NOT NULL,
        stock_code TEXT NOT NULL, trade_date TEXT NOT NULL, state TEXT NOT NULL,
        order_id TEXT, order_remark TEXT NOT NULL, created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL, simulation INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(account,request_id))""")
    columns = {r[1] for r in conn.execute("PRAGMA table_info(autobuy_requests)")}
    if "simulation" not in columns:
        conn.execute("ALTER TABLE autobuy_requests ADD COLUMN simulation INTEGER NOT NULL DEFAULT 0")
    conn.commit()
    return conn


def read_request(rid, account=None):
    if not re.fullmatch("[0-9a-f]{64}", str(rid or "")):
        raise ValueError("自动买入请求标识无效")
    account = str(account or settlement_db.get_account_id())
    with closing(_connect()) as conn:
        row = conn.execute("SELECT * FROM autobuy_requests WHERE account=? AND request_id=?",
                           (account, rid)).fetchone()
        return dict(row) if row else None


def claim_request(rid, source, code, day):
    account = str(settlement_db.get_account_id())
    read_request(rid, account)
    stamp = datetime.now().isoformat()
    with closing(_connect()) as conn:
        cur = conn.execute(
            "INSERT OR IGNORE INTO autobuy_requests "
            "(account,request_id,source,stock_code,trade_date,state,order_id,order_remark,created_at,updated_at,simulation) "
            "VALUES (?,?,?,?,?,'unknown',NULL,?,?,?,?)",
            (account, rid, source, code, day, "ab_" + rid[:24], stamp, stamp, int(config.ENABLE_SIMULATION_MODE)))
        conn.commit()
        return cur.rowcount == 1


def finish_request(rid, state, order_id=None):
    if state not in ("submitted", "rejected"):
        raise ValueError("请求只能以有证据的结果完成")
    with closing(_connect()) as conn:
        conn.execute(
            "UPDATE autobuy_requests SET state=?,order_id=?,updated_at=? "
            "WHERE account=? AND request_id=? AND state='unknown'",
            (state, str(order_id) if order_id is not None else None,
             datetime.now().isoformat(), str(settlement_db.get_account_id()), rid))
        conn.commit()


def resolve_request(rid, executor):
    row = read_request(rid)
    if not row or row["state"] not in ("unknown", "submitted"):
        return row
    # 只根据准确的请求备注、证券、方向及账号确认，空仓或空委托列表不构成未提交证据。
    trader = getattr(executor.position_manager, "qmt_trader", None)
    if trader is None:
        return row
    raw = trader.query_stock_orders()
    if raw is None:
        return row
    matched = []
    filled = set()
    for order in executor._iter_query_records(raw):
        field = executor._field_any
        remark = field(order, ["order_remark", "备注", "委托备注", "m_strRemark"])
        stock = str(field(order, ["stock_code", "证券代码"], ""))
        digits = re.search(r"\d{6}", stock)
        side = str(field(order, ["order_type", "委托类型"], "")).upper()
        owner = str(field(order, ["account_id", "资金账号"], "") or "")
        if (remark != row["order_remark"] or not digits
                or digits.group() != row["stock_code"].split(".")[0]
                or side not in ("23", "48", "BUY") or (owner and owner != row["account"])):
            continue
        oid = field(order, ["order_id", "订单编号"])
        if str(oid).isdigit() and int(oid) > 0:
            matched.append(str(oid))
            try:
                total = float(field(order, ["order_volume", "委托数量"], 0) or 0)
                done = float(field(order, ["traded_volume", "成交数量"], 0) or 0)
                if total > 0 and done >= total:
                    filled.add(str(oid))
            except (ValueError, TypeError):
                pass
    if len(set(matched)) == 1:
        finish_request(rid, "submitted", matched[0])
        result = read_request(rid)
        if matched[0] in filled:
            result["fill_state"] = "filled"
        return result
    return row
