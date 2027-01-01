"""提交诊断、IPC外部成交及清仓批次回归；证券、价量与时间均为虚构样本。"""
import os
import sqlite3
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pandas as pd
import config
from test import test_autobuy_unattended as _request_tests
from test.test_ipc_full_chain import _NativeIpcBase
from test.test_qmt_ipc_executor import ex


class TestAutobuyPreflight(_request_tests.TestAutomaticRequestLedger):
    def setUp(self):
        super().setUp()
        self.pm.validate_trading_signal = Mock(return_value=(True, "passed", ""))
        # 时间替身仅影响被测模块，避免后台线程污染调用次数和截止时间。
        clock_patch = patch.object(self.execution, "time", SimpleNamespace(**vars(self.execution.time)))
        clock_patch.start()
        self.addCleanup(clock_patch.stop)

    def execute(self):
        detail = {}
        oid = self.execution.execute_sector_buy("600001", self.body, self.pm,
                                                 self.executor, diagnostics=detail)
        return oid, detail

    def test_signal_expiration_during_quote_wait_prevents_submit(self):
        from datetime import timedelta
        dm = self.executor.data_manager
        dm.xt = SimpleNamespace(get_quote_status=lambda code: {"reason": "quote_missing"})
        dm.get_latest_data = Mock(side_effect=[None, {"lastPrice": 10.0}])
        def expire(_):
            self.execution.datetime.now.return_value += timedelta(seconds=121)
        with patch.object(config, "ENABLE_QMT_IPC_FALLBACK", True), \
             patch("autobuy.sector.execution.time.sleep", side_effect=expire):
            oid, detail = self.execute()
        self.assertIsNone(oid)
        self.assertEqual(detail["reason"], "signal_expired")
        self.executor.buy_stock.assert_not_called()

    def test_quote_wait_has_a_fixed_deadline(self):
        dm = self.executor.data_manager
        dm.xt = SimpleNamespace(get_quote_status=lambda code: {"reason": "quote_missing"})
        dm.get_latest_data = Mock(return_value=None)
        with patch.object(config, "ENABLE_QMT_IPC_FALLBACK", True), \
             patch("autobuy.sector.execution.time.monotonic", side_effect=[0, 0, 0, 5]), \
             patch("autobuy.sector.execution.time.sleep") as sleep:
            oid, detail = self.execute()
        self.assertIsNone(oid)
        self.assertEqual(detail["reason"], "quote_missing")
        self.assertEqual(dm.get_latest_data.call_count, 2)
        sleep.assert_called_once()
        self.executor.buy_stock.assert_not_called()

    def test_missing_quote_has_reason_and_never_claims_or_submits(self):
        self.executor.data_manager.get_latest_data = lambda code: None
        oid, detail = self.execute()
        self.assertIsNone(oid)
        self.assertEqual(detail["reason"], "quote_unavailable")
        self.assertEqual(detail["stage"], "quote")
        self.executor.buy_stock.assert_not_called()

    def test_signal_validator_reason_is_preserved(self):
        self.pm.validate_trading_signal.return_value = (False, "blocked", "pending_order")
        oid, detail = self.execute()
        self.assertIsNone(oid)
        self.assertEqual(detail["reason"], "pending_order")
        self.assertEqual(detail["stage"], "validation")
        self.executor.buy_stock.assert_not_called()

    def test_reference_quote_is_not_used_for_order(self):
        self.executor.data_manager.get_latest_data = lambda code: {
            "lastPrice": 10.0, "_tradable": False}
        self.assertIsNone(self.execute()[0])
        self.executor.buy_stock.assert_not_called()

    def test_first_subscription_waits_for_fresh_ipc_export(self):
        dm = self.executor.data_manager
        dm.xt = SimpleNamespace(get_quote_status=lambda code: {"reason": "quote_missing"})
        dm.get_latest_data = Mock(side_effect=[None, {"lastPrice": 10.0, "_tradable": True}])
        with patch.object(config, "ENABLE_QMT_IPC_FALLBACK", True), \
             patch("autobuy.sector.execution.time.sleep"):
            oid, detail = self.execute()
        self.assertEqual(oid, 901)
        self.assertGreaterEqual(dm.get_latest_data.call_count, 2)
        self.executor.buy_stock.assert_called_once()
        self.assertEqual(detail["state"], "submitted")

    def test_expired_ipc_quote_fails_with_source_diagnostics(self):
        dm = self.executor.data_manager
        dm.xt = SimpleNamespace(get_quote_status=lambda code: {
            "reason": "quote_expired", "quote_age_seconds": 90})
        dm.get_latest_data = Mock(return_value=None)
        with patch.object(config, "ENABLE_QMT_IPC_FALLBACK", True):
            oid, detail = self.execute()
        self.assertIsNone(oid)
        self.assertEqual(detail["quote"]["quote_age_seconds"], 90)
        dm.get_latest_data.assert_called_once()
        self.executor.buy_stock.assert_not_called()

    def test_switch_disabled_while_waiting_prevents_submit(self):
        dm = self.executor.data_manager
        dm.xt = SimpleNamespace(get_quote_status=lambda code: {"reason": "quote_missing"})
        def quote(code):
            if dm.get_latest_data.call_count > 1:
                config.ENABLE_ALLOW_BUY = False
                return {"lastPrice": 10.0}
        dm.get_latest_data = Mock(side_effect=quote)
        with patch.object(config, "ENABLE_QMT_IPC_FALLBACK", True), \
             patch.object(config, "ENABLE_ALLOW_BUY", True), \
             patch("autobuy.sector.execution.time.sleep"):
            self.assertIsNone(self.execute()[0])
        self.executor.buy_stock.assert_not_called()


class TestExternalActivity(_NativeIpcBase):
    def setUp(self):
        super().setUp()
        from qmt_ipc_trader import QmtIpcTrader
        self.client = QmtIpcTrader(account=self.acc["account_id"], ipc_root=self.tmp, ipc_secret="")
        self.deals = [self.deal(888, "00000000000000000001", 1200, 9.5)]
        self.deals[0].m_strInstrumentID = "600002"
        self.deals[0].m_strExchangeID = "SH"
        self.deals[0].m_nOffsetFlag = 49

    def test_no_local_processing_still_exports_external_fill(self):
        self.poll()
        records = self.client.query_stock_trades().to_dict("records")
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["证券代码"], "600002")
        self.assertEqual(records[0]["成交数量"], 1200)
        self.assertEqual(records[0]["委托类型"], 24)
        self.assertEqual(records[0]["成交编号"], "00000000000000000001")
        self.assertEqual(self.submissions, [])
        self.assertEqual(self.cancels, [])

    def test_foreign_account_and_old_day_are_excluded(self):
        self.deals[0].m_strAccountID = "OTHER"
        self.poll()
        self.assertTrue(self.client.query_stock_trades().empty)
        self.deals[0].m_strAccountID = self.acc["account_id"]
        self.deals[0].m_strTradeDate = "20260101"
        self.poll()
        self.assertTrue(self.client.query_stock_trades().empty)

    def test_duplicate_fills_are_collapsed(self):
        self.deals *= 2
        self.poll()
        self.assertEqual(len(self.client.query_stock_trades()), 1)

    def test_local_receipt_and_activity_keep_one_fill_and_local_order_id(self):
        oid = 778
        path = self._write_pending(oid, volume=1000)
        ex.process_one_order(self.acc, path)
        self.orders = [self.broker_order(oid, status=56, volume=1000, traded=1000)]
        self.deals = [self.deal(oid, "LOCAL_FILL", 1000, 10.0)]
        self.poll()
        records = self.client.query_stock_trades().to_dict("records")
        self.assertEqual(len(records), 1)
        self.assertEqual(str(records[0]["订单编号"]), str(oid))

    def test_archived_local_receipt_retains_local_identity(self):
        oid = 779
        ex.process_one_order(self.acc, self._write_pending(oid, volume=1000))
        self.orders = [self.broker_order(oid, status=56, volume=1000, traded=1000)]
        self.deals = [self.deal(oid, "ARCHIVED_FILL", 1000, 10.0)]
        self.poll()
        archive = self.client._dir("orders", "done_archive")
        os.makedirs(archive, exist_ok=True)
        os.replace(self.client._dir("orders", "done", "ord_779.json"),
                   os.path.join(archive, "ord_779.json"))
        records = self.client.query_stock_trades().to_dict("records")
        self.assertEqual(len(records), 1)
        self.assertEqual(str(records[0]["订单编号"]), str(oid))

    def test_stale_activity_is_not_interpreted_as_no_trades(self):
        from qmt_ipc_data import IpcSnapshotUnavailable
        self.poll()
        value = ex._load_json(self.client._activity_path())
        value["timestamp"] = "2000-01-01T00:00:00"
        ex._atomic_write_json(self.client._activity_path(), value)
        with self.assertRaises(IpcSnapshotUnavailable):
            self.client.query_stock_trades()

    def test_activity_is_not_queried_on_background_thread(self):
        errors = []
        import threading
        def poll():
            try:
                self.poll()
            except Exception as error:
                errors.append(error)
        worker = threading.Thread(target=poll)
        worker.start()
        worker.join(2)
        self.assertTrue(errors or not os.path.exists(self.client._activity_path()))


class TestReconcileTriggers(unittest.TestCase):
    def test_same_stock_reduction_and_clear_trigger_reconciliation(self):
        from position_manager import PositionManager
        pm = object.__new__(PositionManager)
        pm._trade_reconcile_done = False
        pm._reconciled_stock_codes = set()
        executor = Mock()
        with patch.object(config, "ENABLE_SIMULATION_MODE", False), \
             patch("trading_executor.get_trading_executor", return_value=executor):
            for volume in (6200, 5000, 0):
                frame = pd.DataFrame([{"stock_code": "600002", "volume": volume}]) if volume else pd.DataFrame()
                pm._maybe_reconcile_missing_trades(frame)
        self.assertEqual(executor.reconcile_missing_trades.call_count, 3)


class TestClearedGridInventory(unittest.TestCase):
    def setUp(self):
        from grid_database import DatabaseManager
        self.db = DatabaseManager(":memory:")
        self.db.init_grid_tables()
        self.addCleanup(self.db.close)
        self.sid = self.db.create_grid_session(dict(
            stock_code="600002.SH", center_price=10.0, max_investment=50000,
            price_interval=0.05, position_ratio=0.25, callback_ratio=0.005,
            max_deviation=0.15, target_profit=0.10, stop_loss=-0.10,
            start_time="2026-12-10T10:00:00", end_time="2027-01-05T15:00:00"))
        self.db.record_grid_trade_and_update_session(dict(
            session_id=self.sid, stock_code="600002.SH", trade_type="BUY",
            grid_level=10.0, trigger_price=10.0, volume=1200, amount=12000,
            trade_id="GRID_BUY", trade_time="2026-12-10T11:00:00"),
            dict(current_investment=12000, trade_count=1, buy_count=1,
                 total_buy_volume=1200, total_buy_amount=12000))

    def clear(self):
        self.db.stop_grid_session(self.sid, "position_cleared")

    def test_confirmed_clear_closes_inventory_without_fake_sale(self):
        self.clear()
        summary = self.db.get_grid_ledger_summary(self.sid)
        self.assertEqual(summary["open_volume"], 0)
        self.assertEqual(summary["external_exit_volume"], 1200)
        self.assertEqual(summary["pnl_status"], "pending_external_reconciliation")
        self.assertEqual(len(self.db.get_grid_trades(self.sid)), 1)
        self.assertEqual(self.db.get_grid_lot_matches(self.sid), [])

    def test_rebuild_does_not_resurrect_external_inventory(self):
        self.clear()
        for _ in range(2):
            summary = self.db.rebuild_grid_ledger_for_session(self.sid)
            self.assertEqual(summary["open_volume"], 0)
            self.assertEqual(summary["current_investment"], 0)

    def test_repeated_stop_does_not_duplicate_exit(self):
        self.clear()
        self.clear()
        self.assertEqual(self.db.get_grid_ledger_summary(self.sid)["external_exit_volume"], 1200)

    def test_manual_stop_preserves_real_inventory(self):
        self.db.stop_grid_session(self.sid, "manual")
        self.assertEqual(self.db.get_grid_ledger_summary(self.sid)["open_volume"], 1200)

    def test_pending_order_blocks_inventory_exit(self):
        self.db.conn.execute("""
            INSERT INTO grid_orders_scoped(trading_date,order_id,session_id,stock_code,
                side,status,submitted_at,requested_volume,expected_price)
            VALUES ('2026-12-31','PENDING',?,'600002.SH','BUY',
                    'submitted','2026-12-31T10:00:00',100,10.0)
        """, (self.sid,))
        self.db.conn.commit()
        with self.assertRaises(ValueError):
            self.clear()
        self.assertEqual(self.db.get_grid_ledger_summary(self.sid)["open_volume"], 1200)

    def test_exit_failure_rolls_back_session_and_lots(self):
        self.db.conn.execute("""CREATE TRIGGER fail_exit BEFORE INSERT ON grid_inventory_exits
                              BEGIN SELECT RAISE(ABORT, '模拟磁盘写入失败'); END""")
        with self.assertRaises(sqlite3.Error):
            self.clear()
        self.assertEqual(self.db.get_grid_ledger_summary(self.sid)["open_volume"], 1200)
        self.assertEqual(self.db.get_grid_session(self.sid)["status"], "active")
