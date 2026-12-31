"""使用临时IPC文件与虚构交易样本验证补账和维护边界，禁止真实交易。"""
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import config
from test import test_runtime_repair_20261231 as _fixtures


class TestRealQuotePipeline(unittest.TestCase):
    def setUp(self):
        self.h = _fixtures.TestAutobuyPreflight()
        self.h.setUp()
        self.addCleanup(self.h.doCleanups)
        from qmt_ipc_data import QmtIpcDataAdapter
        from data_manager import DataManager
        from position_manager import PositionManager
        self.adapter = QmtIpcDataAdapter(account="UNIT_A", ipc_root=self.h.tmp.name)
        Path(self.adapter.root, "status").mkdir(parents=True, exist_ok=True)
        self.export({})
        dm = object.__new__(DataManager)
        dm.xt = self.adapter
        dm._adjust_stock = lambda code: code
        dm._record_market_health = Mock()
        dm._decorate_quote = lambda quote, *args: quote
        self.h.executor.data_manager = dm
        pm = SimpleNamespace(signal_lock=threading.RLock(), latest_signals={},
            _has_tracked_pending_order=lambda code: False,
            _has_pending_orders=lambda code: False, get_position=lambda code: None)
        pm.validate_trading_signal = lambda *args, **kwargs: PositionManager.validate_trading_signal(
            pm, *args, **kwargs)
        self.h.pm = pm

    def export(self, quotes):
        from datetime import datetime
        Path(self.adapter.root, "status", "quotes.json").write_text(json.dumps({
            "account_id": "UNIT_A", "timestamp": datetime.now().isoformat(), "quotes": quotes}),
            encoding="utf-8")

    def test_new_candidate_subscribes_then_uses_next_real_snapshot(self):
        def next_export(_):
            self.export({"600001.SH": {"lastPrice": 8.21, "time": int(time.time() * 1000)}})
        with patch.object(config, "ENABLE_QMT_IPC_FALLBACK", True), \
             patch.object(config, "is_continuous_trade_time", return_value=True), \
             patch("autobuy.sector.execution.time.sleep", side_effect=next_export):
            oid, detail = self.h.execute()
        self.assertEqual(oid, 901)
        subscription = json.loads(Path(self.adapter.root, "status", "subscriptions.json").read_text())
        self.assertIn("600001.SH", subscription["stocks"])
        self.assertEqual(detail["quote"]["reason"], "success")
        self.h.executor.buy_stock.assert_called_once()

    def test_wrong_account_snapshot_is_rejected_before_validation(self):
        path = Path(self.adapter.root, "status", "quotes.json")
        value = json.loads(path.read_text())
        value["account_id"] = "OTHER"
        path.write_text(json.dumps(value))
        with patch.object(config, "ENABLE_QMT_IPC_FALLBACK", True):
            oid, detail = self.h.execute()
        self.assertIsNone(oid)
        self.assertIn("账号", detail["quote"]["detail"])
        self.h.executor.buy_stock.assert_not_called()

    def test_http_returns_exact_preflight_reason(self):
        from test.test_simulation_web_execute_buy import web_server
        self.h.executor.data_manager = SimpleNamespace(get_latest_data=lambda code: None)
        with patch.object(config, "WEB_API_TOKEN", ""), \
             patch.object(web_server, "get_position_manager_instance", return_value=self.h.pm), \
             patch.object(web_server, "trading_executor", self.h.executor):
            response = web_server.app.test_client().post("/api/actions/execute_buy", json=dict(
                self.h.body, strategy="custom_stock", quantity=1, stocks=["600001.SH"]))
        value = response.get_json()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(value["success_count"], 0)
        self.assertEqual(value["orders"][0]["reason"], "quote_unavailable")
        self.assertEqual(value["orders"][0]["stage"], "quote")


class TestActivitySettlement(unittest.TestCase):
    def test_external_fill_reaches_trade_records_once(self):
        from test.test_runtime_ops_20261127 import TestCrossDayLedger as _LedgerHarness
        activity = _fixtures.TestExternalActivity()
        activity.setUp()
        self.addCleanup(activity.doCleanups)
        activity.poll()
        ledger = _LedgerHarness()
        ledger.setUp()
        self.addCleanup(ledger.doCleanups)
        import db_migrate
        import settlement_db
        columns = {row[1] for row in ledger.e.conn.execute("PRAGMA table_info(trade_records)")}
        for name, definition in db_migrate.TRADE_RECORDS_NEW_COLUMNS:
            if name not in columns:
                ledger.e.conn.execute("ALTER TABLE trade_records ADD COLUMN " + name + " " + definition)
        ledger.e.conn.commit()
        ledger.e.query_stock_trades = activity.client.query_stock_trades
        with patch.object(config, "ENABLE_SIMULATION_MODE", False), \
             patch.dict(settlement_db._SCHEMA_CACHE, {config.DB_PATH: True}), \
             patch("settlement_db.get_account_id", return_value=activity.acc["account_id"]):
            self.assertEqual(ledger.e.reconcile_missing_trades(), 1)
            self.assertEqual(ledger.e.reconcile_missing_trades(), 0)
        record = ledger.e.conn.execute("SELECT stock_code,trade_type,volume,strategy FROM trade_records").fetchone()
        self.assertEqual(tuple(record), ("600002", "SELL", 1200, "external"))


class TestInventoryMaintenance(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name, "account.db")
        self.h = _fixtures.TestClearedGridInventory()
        self.h.setUp()
        self.addCleanup(self.h.doCleanups)
        with sqlite3.connect(str(self.path)) as destination:
            self.h.db.conn.backup(destination)
        conn = sqlite3.connect(str(self.path))
        conn.execute("ALTER TABLE trade_records ADD COLUMN account TEXT")
        conn.execute("INSERT INTO trade_records(stock_code,trade_type,price,volume,amount,account) "
                     "VALUES ('600002','BUY',10.0,1200,12000,'UNIT_A')")
        conn.execute("CREATE TABLE position_snapshot(account,snapshot_date,snapshot_type,code,volume,source)")
        conn.execute("INSERT INTO position_snapshot VALUES('UNIT_A','2026-12-29','close','600001',100,'qmt_ipc')")
        conn.execute("UPDATE grid_trading_sessions SET status='stopped',stop_reason='position_cleared',"
                     "stop_time='2026-12-29T14:00:00' WHERE id=?", (self.h.sid,))
        conn.commit()
        conn.close()

    def repair(self, apply=False, account="UNIT_A", volume=1200):
        from scripts.repair_external_grid_inventory import repair
        return repair(self.path, account, self.h.sid, volume, "人工确认清仓与收盘快照", apply,
                      Path(self.tmp.name, "backup"))

    def test_preview_does_not_change_any_database_bytes(self):
        before = hashlib.sha256(self.path.read_bytes()).hexdigest()
        self.assertFalse(self.repair()["applied"])
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(), before)

    def test_apply_has_backup_is_idempotent_and_rebuild_safe(self):
        from grid_database import DatabaseManager
        value = self.repair(True)
        self.assertTrue(value["applied"])
        self.assertTrue(Path(value["backup"]).exists())
        self.assertEqual(value["after"]["open_volume"], 0)
        self.assertFalse(self.repair(True)["applied"])
        db = DatabaseManager(str(self.path))
        self.addCleanup(db.close)
        self.assertEqual(db.rebuild_grid_ledger_for_session(self.h.sid)["open_volume"], 0)
        self.assertEqual(db.conn.execute("SELECT COUNT(*) FROM trade_records").fetchone()[0], 1)

    def test_wrong_account_is_rejected_without_mutation(self):
        before = self.path.read_bytes()
        with self.assertRaises(ValueError):
            self.repair(True, account="OTHER")
        self.assertEqual(self.path.read_bytes(), before)

    def test_unexpected_volume_is_rejected(self):
        with self.assertRaises(ValueError):
            self.repair(True, volume=6200)

    def test_post_clear_holding_blocks_repair(self):
        with sqlite3.connect(str(self.path)) as conn:
            conn.execute("INSERT INTO positions(stock_code,volume) VALUES ('600002',100)")
        with self.assertRaises(ValueError):
            self.repair(True)


class TestReconcileRetry(unittest.TestCase):
    def test_failure_retries_without_waiting_for_new_stock(self):
        import pandas as pd
        from position_manager import PositionManager
        pm = object.__new__(PositionManager)
        pm._trade_reconcile_done = False
        executor = Mock()
        executor.reconcile_missing_trades.side_effect = [RuntimeError("临时失联"), 0]
        with patch.object(config, "ENABLE_SIMULATION_MODE", False), \
             patch("trading_executor.get_trading_executor", return_value=executor):
            pm._maybe_reconcile_missing_trades(pd.DataFrame())
            pm._maybe_reconcile_missing_trades(pd.DataFrame())
        self.assertEqual(executor.reconcile_missing_trades.call_count, 2)
