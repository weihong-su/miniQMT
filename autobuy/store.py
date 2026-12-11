"""
miniqmt_autobuy 自有存储 (data/autobuy.db)。

两张表:
  buy_history  — 每次买入尝试记录，用于防重(dedup_window_days)与资金/成交复盘
  decision_log — 每轮每只的条件检查明细，复盘"为什么买/没买"

代码格式约定: buy_history.stock_code 按写入方给定的格式原样存储(通常为
'600000.SH')，防重查询 recently_bought_codes() 统一用 normalize_code() 归一
成 6 位数字后返回，与 app._dedup_filter 的比较口径保持一致。
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime, timedelta

from .pool import normalize_code

MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(MODULE_DIR)
DEFAULT_DB_PATH = os.path.join(PROJECT_ROOT, "data", "autobuy.db")


class AutoBuyStore:
    def __init__(self, db_path: str = DEFAULT_DB_PATH):
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        self.db_path = db_path
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=FULL")
        self._create_tables()

    def _create_tables(self) -> None:
        with self._lock:
            self.conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS buy_history (
                    id           INTEGER PRIMARY KEY AUTOINCREMENT,
                    stock_code   TEXT NOT NULL,
                    buy_time     TEXT NOT NULL,
                    run_trigger  TEXT,
                    success      INTEGER NOT NULL DEFAULT 0,
                    http_status  INTEGER,
                    order_result TEXT,
                    amount       REAL
                );
                CREATE INDEX IF NOT EXISTS idx_buy_history_code_time
                    ON buy_history (stock_code, buy_time);

                CREATE TABLE IF NOT EXISTS decision_log (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_time    TEXT NOT NULL,
                    stock_code  TEXT NOT NULL,
                    passed      INTEGER NOT NULL,
                    reason_json TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_decision_log_time
                    ON decision_log (run_time);
                """
            )
            # 幂等补列: 老库无 is_simulation 列，补 0(实盘)以兼容存量行
            cols = {r[1] for r in self.conn.execute("PRAGMA table_info(buy_history)")}
            if "is_simulation" not in cols:
                self.conn.execute(
                    "ALTER TABLE buy_history ADD COLUMN is_simulation INTEGER NOT NULL DEFAULT 0"
                )
            cols = {r[1] for r in self.conn.execute("PRAGMA table_info(buy_history)")}
            if "account" not in cols:
                self.conn.execute("ALTER TABLE buy_history ADD COLUMN account TEXT NOT NULL DEFAULT ''")
            self.conn.commit()


    def init_sector_tables(self):
        """尾盘状态单独建表，账号和模拟模式参与唯一约束。"""
        import config
        with self._lock:
            self.conn.execute(f"PRAGMA busy_timeout={int(config.SECTOR_AUTOBUY_DB_TIMEOUT * 1000)}")
            self.conn.executescript("""
                CREATE TABLE IF NOT EXISTS sector_runs (
                    account TEXT, trade_date TEXT, slot TEXT, simulation INTEGER,
                    status TEXT, summary TEXT,
                    PRIMARY KEY (account, trade_date, slot, simulation)
                );
                CREATE TABLE IF NOT EXISTS sector_attempts (
                    account TEXT, stock_code TEXT, trade_date TEXT, slot TEXT,
                    simulation INTEGER, status TEXT, result TEXT,
                    PRIMARY KEY (account, stock_code, trade_date, slot, simulation)
                );
            """)
            self.conn.commit()

    def claim_sector_run(self, account, day, slot, simulation, retry=False):
        with self._lock:
            cur = self.conn.execute(
                "INSERT OR IGNORE INTO sector_runs VALUES (?,?,?,?,?,?)",
                (account, day, slot, int(simulation), "running", "{}"))
            if cur.rowcount == 0 and retry:
                cur = self.conn.execute(
                    "UPDATE sector_runs SET status='running',summary='{}' "
                    "WHERE account=? AND trade_date=? AND slot=? AND simulation=? "
                    "AND status IN ('running','failed','query_failed','stale_market_data','signal_expired') "
                    "AND NOT EXISTS (SELECT 1 FROM sector_attempts a WHERE a.account=sector_runs.account "
                    "AND a.trade_date=sector_runs.trade_date AND a.slot=sector_runs.slot "
                    "AND a.simulation=sector_runs.simulation)",
                    (account, day, slot, int(simulation)))
            self.conn.commit()
            return cur.rowcount == 1

    def finish_sector_run(self, account, day, slot, simulation, summary):
        with self._lock:
            self.conn.execute(
                "UPDATE sector_runs SET status=?, summary=? "
                "WHERE account=? AND trade_date=? AND slot=? AND simulation=?",
                (summary["status"], json.dumps(summary, ensure_ascii=False),
                 account, day, slot, int(simulation)))
            self.conn.commit()

    def record_sector_attempt(self, account, code, day, slot, simulation, status, result):
        with self._lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO sector_attempts VALUES (?,?,?,?,?,?,?)",
                (account, normalize_code(code), day, slot, int(simulation),
                 status, json.dumps(result, ensure_ascii=False)))
            self.conn.commit()

    def recent_sector_codes(self, account, day, window_days):
        cutoff = (datetime.strptime(day, "%Y-%m-%d") - timedelta(
            days=max(0, window_days))).strftime("%Y-%m-%d")
        with self._lock:
            rows = self.conn.execute(
                "SELECT stock_code FROM sector_attempts WHERE account=? AND simulation=0 "
                "AND (status='unknown' OR (status='submitted' AND (?<0 OR trade_date>=?)))",
                (account, window_days, cutoff)).fetchall()
            return {row[0] for row in rows}


    def init_runtime_tables(self):
        self.init_sector_tables()
        with self._lock:
            columns = {r[1] for r in self.conn.execute("PRAGMA table_info(buy_history)")}
            if "account" not in columns:
                self.conn.execute("ALTER TABLE buy_history ADD COLUMN account TEXT NOT NULL DEFAULT ''")
            self.conn.executescript("""
                CREATE TABLE IF NOT EXISTS autobuy_jobs (
                    job_key TEXT PRIMARY KEY, trade_date TEXT NOT NULL, kind TEXT NOT NULL,
                    status TEXT NOT NULL, attempts INTEGER NOT NULL,
                    next_retry_at TEXT, updated_at TEXT NOT NULL, result TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS ix_sector_attempt_lookup
                    ON sector_attempts(account, simulation, status, trade_date);
                CREATE INDEX IF NOT EXISTS ix_autobuy_job_retry
                    ON autobuy_jobs(status, next_retry_at);
            """)
            self.conn.commit()

    def get_job(self, key):
        with self._lock:
            row = self.conn.execute("SELECT * FROM autobuy_jobs WHERE job_key=?", (key,)).fetchone()
            return dict(row) if row else None

    def claim_job(self, key, day, kind, now, max_attempts):
        with self._lock:
            self.conn.execute(
                "INSERT OR IGNORE INTO autobuy_jobs VALUES (?,?,?,'pending',0,NULL,?,'{}')",
                (key, day, kind, now))
            cur = self.conn.execute(
                "UPDATE autobuy_jobs SET status='running',attempts=attempts+1,updated_at=? "
                "WHERE job_key=? AND attempts<? AND status IN ('pending','retry_wait') "
                "AND (next_retry_at IS NULL OR next_retry_at<=?)",
                (now, key, max_attempts, now))
            self.conn.commit()
            return cur.rowcount == 1

    def finish_job(self, key, status, now, result, next_retry=None):
        with self._lock:
            self.conn.execute(
                "UPDATE autobuy_jobs SET status=?,updated_at=?,result=?,next_retry_at=? WHERE job_key=?",
                (status, now, json.dumps(result, ensure_ascii=False), next_retry, key))
            self.conn.commit()

    def recover_running_jobs(self, now):
        with self._lock:
            self.conn.execute(
                "UPDATE autobuy_jobs SET status='retry_wait',next_retry_at=?,updated_at=? "
                "WHERE status='running'", (now, now))
            self.conn.commit()

    def unresolved_attempts(self, account):
        with self._lock:
            return [dict(row) for row in self.conn.execute(
                "SELECT * FROM sector_attempts WHERE account=? AND simulation=0 AND status='unknown'",
                (account,)).fetchall()]

    def resolve_attempt(self, account, code, day, slot, status, result):
        if status not in ("submitted", "rejected"):
            raise ValueError("仅允许由可靠对账结果确认提交或拒绝")
        with self._lock:
            self.conn.execute(
                "UPDATE sector_attempts SET status=?,result=? WHERE account=? AND stock_code=? "
                "AND trade_date=? AND slot=? AND simulation=0 AND status='unknown'",
                (status, json.dumps(result, ensure_ascii=False), account, code, day, slot))
            self.conn.commit()

    # ---- 写入 ----
    def record_decision(self, run_time: str, stock_code: str, passed: bool, reason: dict) -> None:
        with self._lock:
            self.conn.execute(
                "INSERT INTO decision_log (run_time, stock_code, passed, reason_json) VALUES (?, ?, ?, ?)",
                (run_time, stock_code, 1 if passed else 0, json.dumps(reason, ensure_ascii=False)),
            )
            self.conn.commit()

    def record_buy(self, stock_code: str, run_trigger: str, success: bool,
                   http_status=None, order_result=None, amount=None,
                   is_simulation: bool = False, account=None) -> None:
        with self._lock:
            self.conn.execute(
                "INSERT INTO buy_history "
                "(stock_code, buy_time, run_trigger, success, http_status, order_result, amount, is_simulation, account) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    stock_code,
                    datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    run_trigger,
                    1 if success else 0,
                    http_status,
                    json.dumps(order_result, ensure_ascii=False) if order_result is not None else None,
                    amount,
                    1 if is_simulation else 0,
                    account or '',
                ),
            )
            self.conn.commit()

    # ---- 防重查询 ----
    def recently_bought_codes(self, window_days: int, account=None) -> set:
        """返回防重窗口内已成功买入的股票代码集合(规范化为 6 位数字)。

        window_days: -1=永久(全部历史), 0=仅当天, N=最近 N 天(含今天)

        仅统计实盘买入(is_simulation=0): 模拟运行不产生真实持仓，若计入防重会
        让试跑污染实盘风控、挡住当天真实买入。
        返回值统一经 normalize_code 归一，与 app._dedup_filter 的比较口径一致
        (历史 bug: 库里存 '600000.SH' 而比较用 '600000'，防重恒不命中)。
        """
        with self._lock:
            if window_days < 0:
                rows = self.conn.execute(
                    "SELECT DISTINCT stock_code FROM buy_history "
                    "WHERE success = 1 AND is_simulation = 0"
                ).fetchall()
            else:
                # window_days=0 → 今天 00:00 起; N → (今天-N) 00:00 起
                start = (datetime.now() - timedelta(days=window_days)).strftime("%Y-%m-%d 00:00:00")
                rows = self.conn.execute(
                    "SELECT DISTINCT stock_code FROM buy_history "
                    "WHERE success = 1 AND is_simulation = 0 AND buy_time >= ?",
                    (start,),
                ).fetchall()
            if account is not None:
                cutoff = (datetime.now() - timedelta(days=max(0, window_days))).strftime("%Y-%m-%d 00:00:00")
                rows = self.conn.execute(
                    "SELECT stock_code FROM buy_history WHERE success=1 AND is_simulation=0 "
                    "AND account IN (?,'') AND (?<0 OR buy_time>=?)",
                    (account, window_days, cutoff)).fetchall()
            return {normalize_code(r["stock_code"]) for r in rows}

    def close(self) -> None:
        with self._lock:
            try:
                self.conn.close()
            except Exception:
                pass
