"""IPC中文查询字段进入网格成交、撤单终态及身份复核的回归测试。"""
import json
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "qmt-trader"))
import config
from grid_database import DatabaseManager
from grid_trading_manager import GridSession, GridTradingManager, PriceTracker
from qmt_ipc_trader import QmtIpcTrader


class TestGridIpcReconcileFields(unittest.TestCase):
    def setUp(self):
        self.patches = [
            patch.object(config, "ENABLE_SIMULATION_MODE", True),
            patch.object(config, "GRID_CONFIRM_LIVE_ORDER_BY_DEAL", True),
            patch.object(config, "GRID_PENDING_ORDER_AUTO_REORDER", False),
            patch.object(config, "ACCOUNT_CONFIG", {"account_id": "IPC_FIELD_TEST"}),
        ]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)
        self.temp = tempfile.TemporaryDirectory(prefix="grid_ipc_fields_")
        self.addCleanup(self.temp.cleanup)
        self.ipc = QmtIpcTrader(account="IPC_FIELD_TEST", ipc_root=self.temp.name, ipc_secret="")
        self.ipc._ensure_dirs()
        self.db = DatabaseManager(":memory:")
        self.db.init_grid_tables()
        self.addCleanup(self.db.close)
        self.position = Mock()
        self.position.signal_lock = threading.Lock()
        self.position.latest_signals = {}
        self.position.get_position.return_value = {
            "stock_code": "603466.SH", "volume": 1500, "available": 1500,
            "cost_price": 16.09, "current_price": 13.0}
        self.executor = Mock()
        self.executor._save_trade_record.return_value = True
        self.executor.query_stock_orders.side_effect = self.ipc.query_stock_orders
        self.executor.query_stock_trades.side_effect = self.ipc.query_stock_trades
        self.manager = GridTradingManager(self.db, self.position, self.executor)
        self.session = GridSession(
            stock_code="603466.SH", center_price=14.5, current_center_price=14.5,
            max_investment=10297.5, start_time=datetime.now(),
            end_time=datetime.now() + timedelta(days=7))
        data = asdict(self.session)
        data["start_time"] = self.session.start_time.isoformat()
        data["end_time"] = self.session.end_time.isoformat()
        self.session.id = self.db.create_grid_session(data)
        self.manager.sessions["603466"] = self.session
        self.manager.trackers[self.session.id] = PriceTracker(
            session_id=self.session.id, last_price=13.0, waiting_callback=True)
        self.oid = "215318290305924"
        self.signal = {
            "stock_code": self.session.stock_code, "signal_type": "BUY",
            "session_id": self.session.id, "grid_level": 13.775,
            "trigger_price": 13.0, "reserved_price": 13.26,
            "timestamp": datetime.now().isoformat()}
        self.manager._register_pending_grid_order(
            self.oid, self.session, self.signal, "BUY", 300, 13.0)
        self.pending = self.manager.pending_grid_orders[self.oid]
        self.pending.update(status="cancel_requested",
                            cancel_requested_at=datetime.now().isoformat())
        self.db.update_grid_order(self.oid, {"status": "cancel_requested"},
                                  stock_code=self.session.stock_code,
                                  trading_date=datetime.now().date().isoformat())

    def receipt(self, status="cancelled", volume=0, deals=None):
        rec = {
            "order_id": int(self.oid), "account_id": self.ipc.account,
            "stock_code": self.session.stock_code, "action": "buy",
            "status": status, "total_volume": 300,
            "filled_volume": volume, "filled_price": 13.0,
            "orig_timestamp": self.pending["created_at"],
            "exec_timestamp": datetime.now().isoformat(), "entrust_id": "BROKER_1"}
        if deals is not None:
            rec["deals"] = deals
        path = Path(self.ipc._dir("orders", "done", "ord_" + self.oid + ".json"))
        path.write_text(json.dumps(rec), encoding="utf-8")
        return rec

    def order_row(self):
        rows = self.manager._coerce_records(self.ipc.query_stock_orders())
        self.assertEqual(len(rows), 1)
        self.assertIn("订单编号", rows[0])
        self.assertNotIn("order_id", rows[0])
        return rows[0]

    def reconcile(self):
        with patch.object(config, "ENABLE_SIMULATION_MODE", False):
            return self.manager._reconcile_open_grid_orders(reason="IPC字段回归")

    def assert_closed(self, status):
        self.assertNotIn(self.oid, self.manager.pending_grid_orders)
        self.assertEqual(self.db.get_grid_order(self.oid)["status"], status)
        self.assertEqual(self.manager._get_reserved_buy_amount_unlocked(self.session.id), 0)

    def test_cancelled_dataframe_closes_pending_and_releases_budget(self):
        self.receipt()
        self.order_row()
        self.assertGreater(self.manager._get_reserved_buy_amount_unlocked(self.session.id), 0)
        result = self.reconcile()
        self.assertEqual(result["closed"], 1)
        self.assertEqual(result["remaining"], 0)
        self.assert_closed("canceled")
        self.assertFalse(self.manager.trackers[self.session.id].waiting_callback)
        self.executor.buy_stock.assert_not_called()

    def test_stopping_session_finishes_from_dataframe_terminal(self):
        self.receipt()
        self.session.status = "stopping"
        self.session.stop_reason = "manual"
        self.pending["stop_requested"] = True
        self.reconcile()
        self.assert_closed("canceled")
        self.assertNotIn("603466", self.manager.sessions)
        self.assertEqual(self.db.get_grid_session(self.session.id)["status"], "stopped")

    def test_cancel_terminal_allows_next_same_side_signal(self):
        self.receipt()
        self.reconcile()
        self.assertFalse(self.manager._has_open_same_side_order_unlocked(self.session.id, "BUY"))

    def test_restart_does_not_restore_closed_pending(self):
        self.receipt()
        self.reconcile()
        restarted = GridTradingManager(self.db, self.position, self.executor)
        self.assertEqual(restarted.pending_grid_orders, {})
        self.assertFalse(restarted.trackers[self.session.id].waiting_callback)

    def test_startup_reconcile_handles_dataframe_terminal(self):
        self.receipt()
        with patch.object(config, "ENABLE_SIMULATION_MODE", False):
            restarted = GridTradingManager(self.db, self.position, self.executor)
        self.assertEqual(restarted.pending_grid_orders, {})
        self.assertEqual(self.db.get_grid_order(self.oid)["status"], "canceled")

    def test_rejected_dataframe_closes_without_reorder_when_disabled(self):
        self.receipt("rejected")
        self.reconcile()
        self.assert_closed("rejected")
        self.executor.buy_stock.assert_not_called()

    def test_repeated_terminal_is_idempotent(self):
        self.receipt()
        first = self.reconcile()
        second = self.reconcile()
        self.assertEqual((first["closed"], second["checked"]), (1, 0))
        self.assertEqual(len(self.db.get_grid_trades(self.session.id)), 0)
        self.executor._save_trade_record.assert_not_called()

    def test_no_terminal_preserves_pending(self):
        self.receipt("pending")
        self.reconcile()
        self.assertIn(self.oid, self.manager.pending_grid_orders)
        self.assertEqual(self.db.get_grid_order(self.oid)["status"], "cancel_requested")
        self.executor.buy_stock.assert_not_called()

    def test_unrelated_orders_cannot_close_pending(self):
        self.receipt()
        row = self.order_row()
        self.executor.query_stock_orders.side_effect = None
        self.executor.query_stock_orders.return_value = [
            dict(row, **{"订单编号": n}) for n in range(4)]
        self.reconcile()
        self.assertIn(self.oid, self.manager.pending_grid_orders)

    def test_chinese_security_and_direction_cannot_close_other_order(self):
        self.receipt()
        row = self.order_row()
        for fields in ({"证券代码": "600509"}, {"委托类型": 24}):
            with self.subTest(fields=fields):
                self.assertFalse(self.manager.handle_order_callback(dict(row, **fields)))
                self.assertIn(self.oid, self.manager.pending_grid_orders)
        self.assertTrue(self.manager.handle_order_callback(row))

    def test_chinese_account_cannot_close_other_account(self):
        self.receipt()
        row = dict(self.order_row(), **{"资金账号": "OTHER_ACCOUNT"})
        self.assertFalse(self.manager.handle_order_callback(row))
        self.assertIn(self.oid, self.manager.pending_grid_orders)

    def test_reused_order_id_uses_chinese_date_for_terminal(self):
        self.receipt()
        row = dict(self.order_row(), **{
            "报单时间": int((datetime.now() - timedelta(days=1)).timestamp())})
        self.assertFalse(self.manager.handle_order_callback(row))
        self.assertIn(self.oid, self.manager.pending_grid_orders)

    def test_wrong_identity_filled_order_cannot_synthesize_fill(self):
        self.receipt("filled", volume=300)
        row = self.order_row()
        self.executor.query_stock_trades.side_effect = None
        self.executor.query_stock_trades.return_value = []
        self.executor.query_stock_orders.side_effect = None
        for fields in ({"证券代码": "600509"}, {"委托类型": 24},
                       {"报单时间": int((datetime.now() - timedelta(days=1)).timestamp())},
                       {"资金账号": "OTHER_ACCOUNT"}):
            with self.subTest(fields=fields):
                self.executor.query_stock_orders.return_value = [dict(row, **fields)]
                self.reconcile()
                self.assertIn(self.oid, self.manager.pending_grid_orders)
                self.assertEqual(self.session.trade_count, 0)

    def test_old_reused_id_before_current_terminal_does_not_block_match(self):
        self.receipt()
        row = self.order_row()
        old = dict(row, **{"报单时间": int((datetime.now() - timedelta(days=1)).timestamp())})
        self.executor.query_stock_orders.side_effect = None
        self.executor.query_stock_orders.return_value = [old, row]
        self.reconcile()
        self.assert_closed("canceled")

    def test_real_ipc_deal_dataframe_preserves_fill_ids_and_weighted_price(self):
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        deals = [
            {"trade_id": "FILL_A", "time": now, "price": 13.0, "volume": 100},
            {"trade_id": "FILL_B", "time": now, "price": 12.9, "volume": 200},
        ]
        self.receipt("filled", volume=300, deals=deals)
        self.reconcile()
        self.assert_closed("filled")
        trades = self.db.get_grid_trades(self.session.id)
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades[0]["volume"], 300)
        self.assertAlmostEqual(trades[0]["amount"], 3880.0)
        meta = self.executor._save_trade_record.call_args.kwargs["deal_meta"]
        self.assertEqual(set(meta["fill_ids"].split(",")), {"FILL_A", "FILL_B"})
        self.assertEqual(meta["fills"], 2)
        self.assertEqual(meta["time_source"], "exchange")

    def test_duplicate_partial_dataframe_fill_is_counted_once(self):
        self.receipt("partial", volume=100, deals=[
            {"trade_id": "FILL_A", "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
             "price": 13.0, "volume": 100}])
        self.reconcile()
        self.reconcile()
        self.assertEqual(self.pending["filled_volume"], 100)
        self.assertEqual(len(self.db.get_grid_trades(self.session.id)), 0)
        self.assertEqual(self.pending["confirmed_trade_ids"], {"FILL_A"})

    def test_partial_cancel_without_fill_evidence_keeps_pending(self):
        self.receipt("partial_cancelled", volume=100, deals=[])
        self.reconcile()
        self.assertIn(self.oid, self.manager.pending_grid_orders)
        self.assertEqual(self.session.trade_count, 0)
        self.executor.buy_stock.assert_not_called()

    def test_partial_cancel_books_confirmed_fills_before_release(self):
        self.receipt("partial_cancelled", volume=100, deals=[
            {"trade_id": "FILL_PART", "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
             "price": 12.9, "volume": 100}])
        self.reconcile()
        self.assert_closed("partial_filled_canceled")
        trades = self.db.get_grid_trades(self.session.id)
        self.assertEqual((len(trades), trades[0]["volume"]), (1, 100))
        self.assertAlmostEqual(trades[0]["amount"], 1290.0)
        self.assertEqual(self.session.total_buy_volume, 100)
        self.assertEqual(self.db.get_grid_order(self.oid)["filled_volume"], 100)
        self.assertTrue(self.manager.handle_order_callback(self.order_row()))
        self.assertEqual(len(self.db.get_grid_trades(self.session.id)), 1)

    def test_partial_cancel_db_failure_keeps_pending_for_retry(self):
        self.receipt("partial_cancelled", volume=100, deals=[
            {"trade_id": "FILL_PART", "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
             "price": 13.0, "volume": 100}])
        with patch.object(self.db, "record_grid_trade_and_update_session",
                          side_effect=RuntimeError("模拟数据库故障")):
            self.reconcile()
        self.assertIn(self.oid, self.manager.pending_grid_orders)
        self.assertEqual(self.session.trade_count, 0)
        self.assertEqual(len(self.db.get_grid_trades(self.session.id)), 0)
        self.reconcile()
        self.assert_closed("partial_filled_canceled")
        self.assertEqual(self.session.total_buy_volume, 100)

    def test_canceled_order_with_missing_fill_evidence_is_not_zero_fill(self):
        self.receipt("cancelled", volume=100)
        self.reconcile()
        self.assertIn(self.oid, self.manager.pending_grid_orders)
        self.assertEqual(self.session.trade_count, 0)

    def test_chinese_deal_identity_guards_apply_before_fill(self):
        self.receipt("filled", volume=300, deals=[
            {"trade_id": "FILL_FULL", "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
             "price": 13.0, "volume": 300}])
        row = self.manager._coerce_records(self.ipc.query_stock_trades())[0]
        for fields in ({"证券代码": "600509"}, {"委托类型": 24},
                       {"资金账号": "OTHER_ACCOUNT"},
                       {"成交时间": (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")}):
            with self.subTest(fields=fields):
                self.assertFalse(self.manager.handle_deal_callback(dict(row, **fields)))
                self.assertEqual(self.pending["filled_volume"], 0)

    def test_reused_id_history_terminal_updates_only_its_date(self):
        self.receipt()
        row = self.order_row()
        previous = (datetime.now() - timedelta(days=1)).isoformat()
        self.db.create_grid_order({
            "order_id": self.oid, "session_id": self.session.id,
            "stock_code": self.session.stock_code, "side": "BUY",
            "requested_volume": 300, "expected_price": 13.0,
            "submitted_at": previous})
        self.manager.pending_grid_orders.clear()
        self.assertTrue(self.manager.handle_order_callback(row))
        current = self.db.get_grid_order(self.oid, stock_code=self.session.stock_code,
                                         trading_date=datetime.now().date().isoformat())
        old = self.db.get_grid_order(self.oid, stock_code=self.session.stock_code,
                                     trading_date=previous[:10])
        self.assertEqual((current["status"], old["status"]), ("canceled", "submitted"))

    def test_legacy_english_terminal_still_closes(self):
        self.assertTrue(self.manager.handle_order_callback({
            "order_id": self.oid, "stock_code": self.session.stock_code,
            "order_type": 23, "order_time": self.pending["created_at"],
            "order_status": 54, "traded_volume": 0}))
        self.assert_closed("canceled")


if __name__ == "__main__":
    unittest.main()
