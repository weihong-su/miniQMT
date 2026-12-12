"""IPC 网关请求台账：跨线程、跨进程防重，保留未知提交状态。"""
from contextlib import closing
import hashlib
import json
import os
import sqlite3
import time

import config

TERMINAL_STATUSES = ("filled", "partial_cancelled", "cancelled", "cancelled_timeout",
                     "cancelled_by_user", "rejected", "error")


class RequestStore:
    def __init__(self, account_id):
        self.account_id = account_id
        os.makedirs(config.XQM_REQUEST_DATA_DIR, exist_ok=True)
        name = hashlib.sha256(str(account_id).encode("utf-8")).hexdigest() + ".db"
        self.path = os.path.join(config.XQM_REQUEST_DATA_DIR, name)
        with closing(self._connect()) as conn, conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS ipc_requests(
                request_id TEXT PRIMARY KEY, order_id INTEGER UNIQUE NOT NULL,
                payload TEXT NOT NULL, ipc_root TEXT NOT NULL, status TEXT NOT NULL,
                created_at REAL NOT NULL, updated_at REAL NOT NULL, error TEXT)""")

    def _connect(self):
        conn = sqlite3.connect(self.path, timeout=config.XQM_REQUEST_DB_TIMEOUT)
        conn.row_factory = sqlite3.Row
        return conn

    def _record(self, row):
        if row is None:
            return None
        record = dict(row)
        record["account_id"] = self.account_id
        record["payload"] = json.loads(record["payload"])
        return record

    def get(self, request_id):
        with closing(self._connect()) as conn:
            return self._record(conn.execute(
                "SELECT * FROM ipc_requests WHERE request_id=?", (request_id,)).fetchone())

    def reserve(self, request_id, payload, ipc_root, order_id):
        canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, allow_nan=False)
        root = os.path.normcase(os.path.abspath(ipc_root))
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM ipc_requests WHERE request_id=?",
                               (request_id,)).fetchone()
            if row is not None:
                if row["payload"] != canonical or row["ipc_root"] != root:
                    raise ValueError("同一 request_id 的委托参数或 IPC 根目录冲突")
                return self._record(row), False
            placeholders = ",".join("?" for _ in TERMINAL_STATUSES)
            active = conn.execute(
                "SELECT 1 FROM ipc_requests WHERE ipc_root<>? AND status NOT IN (" +
                placeholders + ") LIMIT 1", (root,) + TERMINAL_STATUSES).fetchone()
            if active:
                raise ValueError("账号仍有其他 IPC 目录的在途或未知委托，禁止切换")
            now = time.time()
            conn.execute("INSERT INTO ipc_requests VALUES(?,?,?,?,?,?,?,?)",
                         (request_id, order_id, canonical, root, "reserved", now, now, None))
            row = conn.execute("SELECT * FROM ipc_requests WHERE request_id=?",
                               (request_id,)).fetchone()
            return self._record(row), True

    def update(self, request_id, status, error=None):
        placeholders = ",".join("?" for _ in TERMINAL_STATUSES)
        with closing(self._connect()) as conn, conn:
            conn.execute("UPDATE ipc_requests SET status=?,updated_at=?,error=? "
                         "WHERE request_id=? AND status NOT IN (" + placeholders + ")",
                         (status, time.time(), error, request_id) + TERMINAL_STATUSES)

    def live(self):
        placeholders = ",".join("?" for _ in TERMINAL_STATUSES)
        with closing(self._connect()) as conn:
            rows = conn.execute("SELECT * FROM ipc_requests WHERE status NOT IN (" +
                                placeholders + ") ORDER BY created_at",
                                TERMINAL_STATUSES).fetchall()
            return [self._record(row) for row in rows]
