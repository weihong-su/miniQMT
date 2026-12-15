"""开盘来源与跨日委托风险回归：仅使用临时库、虚拟账户及假柜台。"""
from datetime import datetime
from pathlib import Path
import sqlite3
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import config
import db_migrate
import settlement_db as sdb
import trading_executor as te
from logger import reset_log_throttle

DAY = "2026-12-15"
ACCOUNT = "BUY_BASIS_TEST"


class Clock(datetime):
    @classmethod
    def now(cls):
        return cls(2026, 12, 15, 10)


class TestBuyRiskBasis(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.db = str(Path(temporary.name) / "trading.db")
        with sqlite3.connect(self.db) as conn:
            conn.execute("CREATE TABLE trade_records(id INTEGER PRIMARY KEY, stock_code TEXT,"
                         "trade_time TEXT, trade_type TEXT, price REAL, volume INTEGER,"
                         "amount REAL, account TEXT)")
        db_migrate.migrate_settlement_schema(self.db, do_backup=False)
        self.conn = sqlite3.connect(self.db, check_same_thread=False)
        self.addCleanup(self.conn.close)
        settings = SimpleNamespace(**{k: v for k, v in vars(config).items() if not k.startswith("__")})
        settings.ENABLE_SIMULATION_MODE = True
        settings.MAX_POSITION_VALUE = 100000
        for item in (patch.object(te, "config", settings), patch.object(sdb, "config", settings),
                     patch.object(te, "datetime", Clock),
                     patch.object(sdb, "get_account_id", return_value=ACCOUNT)):
            item.start()
            self.addCleanup(item.stop)
        self.executor = te.TradingExecutor.__new__(te.TradingExecutor)
        self.executor.conn = self.conn
        self.executor.order_cache = {}
        self.executor._buy_risk_lock = threading.RLock()
        self.trader = SimpleNamespace(
            position=Mock(return_value=[dict(stock_code="000823.SZ", volume=3900, market_value=74100)]),
            query_stock_orders=Mock(return_value=[]),
            select_slippage=lambda **kw: kw["price"])
        self.executor.position_manager = SimpleNamespace(qmt_trader=self.trader)
        reset_log_throttle("buy_risk:" + ACCOUNT + ":000823")

    def write_open(self, confirmed=True, empty=False):
        position = dict(stock_code="000823", stock_name="测试", volume=3900, available=3900,
            cost_price=20.15, base_cost_price=20.15, current_price=19, market_value=74100,
            profit_ratio=0)
        candidate = dict(observed_at=DAY+"T09:25:02", source_time=DAY+" 09:25:01",
            trade_cursor=(0, 0), positions=[] if empty else [position],
            account=dict(total_asset=200000 if empty else 274100, available=200000,
                         frozen_cash=0, market_value=0 if empty else 74100,
                         valuation=dict(status="consistent")))
        self.assertEqual(sdb.write_open_snapshot(candidate, confirmed, db_path=self.db)[1], True)

    def order(self, day=DAY, oid="B1", status=56, volume=3900, filled=3900, **extra):
        return dict(account_id=ACCOUNT, stock_code="000823.SZ", order_id=oid, order_type=23,
                    order_volume=volume, traded_volume=filled, order_status=status, price=19,
                    order_time=day+" 09:31:00" if day else None,
                    native_deals=[dict(time=day+" 09:31:01" if day else None,
                                       volume=filled, price=19)] if filled else [], **extra)

    def reserve(self, volume=900):
        return self.executor._reserve_auto_buy("000823.SZ", 19, volume, "grid")

    def test_real_open_writer_ipc_source_is_accepted(self):
        self.write_open()
        self.trader.query_stock_orders.return_value = [self.order("2026-12-14")]
        self.assertIsNotNone(self.reserve())
        self.assertEqual(self.conn.execute("SELECT source FROM position_snapshot").fetchone()[0], "qmt_ipc")

    def test_today_fill_uses_real_open_quantity_before_positions_catch_up(self):
        self.write_open()
        self.trader.query_stock_orders.return_value = [self.order(volume=900, filled=900)]
        self.assertIsNone(self.reserve())

    def test_yesterday_terminal_fill_does_not_require_today_basis(self):
        self.trader.query_stock_orders.return_value = [self.order("2026-12-14")]
        self.assertIsNotNone(self.reserve())

    def test_yesterday_order_filled_today_is_not_skipped_as_history(self):
        self.write_open()
        order = self.order("2026-12-14", volume=900, filled=900)
        order["native_deals"][0]["time"] = DAY+" 09:31:01"
        self.trader.query_stock_orders.return_value = [order]
        self.assertIsNone(self.reserve())

    def test_only_today_part_of_cross_day_fills_changes_open_quantity(self):
        self.write_open()
        order = self.order("2026-12-14", volume=1800, filled=1800)
        order["native_deals"] = [dict(time=day+" 09:31:01", volume=900)
                                 for day in ("2026-12-14", DAY)]
        self.trader.query_stock_orders.return_value = [order]
        self.assertIsNotNone(self.reserve(100))

    def test_old_fill_without_real_fill_dates_is_not_assumed_settled(self):
        self.write_open()
        order = self.order("2026-12-14")
        order.pop("native_deals")
        self.trader.query_stock_orders.return_value = [order]
        self.assertIsNone(self.reserve(100))

    def test_incomplete_native_fill_volume_is_rejected(self):
        self.write_open()
        order = self.order(volume=200, filled=200)
        order["native_deals"][0]["volume"] = 100
        self.trader.query_stock_orders.return_value = [order]
        self.assertIsNone(self.reserve(100))

    def test_ipc_order_dataframe_preserves_real_fill_dates_for_risk(self):
        from qmt_ipc_trader import QmtIpcTrader
        self.write_open()
        ipc = QmtIpcTrader.__new__(QmtIpcTrader)
        ipc.account, ipc.account_type = ACCOUNT, "STOCK"
        receipt = dict(order_id="B1", stock_code="000823.SZ", action="buy",
            status="filled", total_volume=900, filled_volume=900, filled_price=19,
            orig_timestamp="2026-12-14 13:01:52",
            deals=[dict(trade_id="F1", time=DAY+" 09:31:01", volume=900, price=19)])
        frame = ipc._orders_to_df([ipc._rec_to_order(receipt)])
        self.trader.query_stock_orders.return_value = frame
        self.assertIsNone(self.reserve())

    def test_legacy_memory_basis_still_counts_today_fill(self):
        self.write_open()
        self.conn.execute("UPDATE position_snapshot SET source='memory_db'")
        self.conn.commit()
        self.trader.query_stock_orders.return_value = [self.order(volume=900, filled=900)]
        self.assertIsNone(self.reserve())

    def test_pending_ipc_quality_is_not_a_trusted_basis(self):
        self.write_open(confirmed=False)
        self.assertIsNone(self.reserve())

    def test_stale_simulated_and_unknown_sources_are_rejected(self):
        self.write_open()
        for source in ("memory_db_stale", "simulation", "other"):
            with self.subTest(source=source):
                self.conn.execute("UPDATE position_snapshot SET source=?", (source,))
                self.conn.commit()
                self.assertIsNone(self.reserve())

    def test_invalid_open_quantity_is_rejected(self):
        self.write_open()
        for quantity in (-1, None, 1.5):
            with self.subTest(quantity=quantity):
                self.conn.execute("UPDATE position_snapshot SET volume=?", (quantity,))
                self.conn.commit()
                self.assertIsNone(self.reserve())

    def test_other_account_or_day_basis_cannot_cover_today_fill(self):
        self.write_open()
        self.conn.execute("UPDATE position_snapshot SET account='OTHER',snapshot_date='2026-12-14'")
        self.conn.execute("UPDATE account_equity_daily SET account='OTHER',date='2026-12-14'")
        self.conn.commit()
        self.trader.query_stock_orders.return_value = [self.order(volume=100, filled=100)]
        self.assertIsNone(self.reserve(100))

    def test_undated_filled_order_is_rejected_even_with_valid_basis(self):
        self.write_open()
        self.trader.query_stock_orders.return_value = [self.order(day=None, volume=100, filled=100)]
        self.assertIsNone(self.reserve(100))

    def test_undated_sell_fill_cannot_reduce_reserved_quantity(self):
        self.write_open()
        order = self.order(day=None, volume=100, filled=100)
        order["order_type"] = 24
        self.trader.query_stock_orders.return_value = [order]
        self.assertIsNone(self.reserve(100))

    def test_yesterday_synced_marker_cannot_cover_reused_today_order_id(self):
        self.executor.order_cache["B1"] = dict(risk_synced=True, risk_trading_date="2026-12-14")
        self.trader.query_stock_orders.return_value = [self.order(volume=100, filled=100)]
        self.assertIsNone(self.reserve(100))

    def test_future_filled_order_is_not_treated_as_history(self):
        self.write_open()
        self.trader.query_stock_orders.return_value = [self.order("2026-12-16", volume=100, filled=100)]
        self.assertIsNone(self.reserve(100))

    def test_wrong_account_order_is_rejected(self):
        order = self.order("2026-12-14")
        order["account_id"] = "OTHER"
        self.trader.query_stock_orders.return_value = [order]
        self.assertIsNone(self.reserve(100))

    def test_previous_day_pending_order_keeps_full_reservation(self):
        self.write_open()
        self.trader.query_stock_orders.return_value = [
            self.order("2026-12-14", status=50, volume=1800, filled=0)]
        self.assertIsNone(self.reserve(100))

    def test_previous_day_partial_order_keeps_unfilled_reservation(self):
        self.write_open()
        self.trader.query_stock_orders.return_value = [
            self.order("2026-12-14", status=55, volume=1800, filled=900)]
        self.assertIsNone(self.reserve())

    def test_unknown_local_submission_is_not_expired_by_date(self):
        self.assertIsNotNone(self.reserve())
        entry = next(iter(self.executor.order_cache.values()))
        entry["trading_date"] = "2026-12-14"
        self.assertIsNone(self.reserve())

    def test_reused_order_id_does_not_hide_today_fills(self):
        self.write_open()
        self.trader.query_stock_orders.return_value = [
            self.order(volume=900, filled=900), self.order("2026-12-14")]
        self.assertIsNone(self.reserve())

    def test_cross_day_active_same_id_cannot_be_overwritten(self):
        self.write_open()
        self.trader.query_stock_orders.return_value = [
            self.order("2026-12-14", volume=1800, filled=0, status=50),
            self.order(volume=100, filled=0, status=50)]
        self.assertIsNone(self.reserve(100))

    def test_valid_empty_open_restores_zero_basis_after_restart(self):
        self.write_open(empty=True)
        self.trader.position.return_value = [dict(stock_code="000823",volume=100,market_value=1900)]
        self.trader.query_stock_orders.return_value = [self.order(volume=100, filled=100)]
        self.assertIsNotNone(self.reserve(100))

    def test_valid_open_supports_new_stock_absent_from_open_positions(self):
        self.write_open()
        self.conn.execute("UPDATE position_snapshot SET code='600000'")
        self.conn.commit()
        self.trader.position.return_value = [dict(stock_code="000823",volume=100,market_value=1900)]
        self.trader.query_stock_orders.return_value = [self.order(volume=100,filled=100)]
        self.assertIsNotNone(self.reserve(100))

    def test_pending_open_does_not_infer_zero_basis_for_missing_stock(self):
        self.write_open(confirmed=False, empty=True)
        self.trader.query_stock_orders.return_value = [self.order(volume=100,filled=100)]
        self.assertIsNone(self.reserve(100))

    def test_concurrent_reservations_remain_under_limit(self):
        self.write_open()
        barrier = threading.Barrier(2)
        results = []
        def buy():
            barrier.wait()
            results.append(self.reserve(1000))
        threads = [threading.Thread(target=buy) for _ in range(2)]
        for item in threads:
            item.start()
        for item in threads:
            item.join(3)
            self.assertFalse(item.is_alive())
        self.assertEqual(sum(value is not None for value in results), 1)

    def test_same_rejection_is_throttled_and_recovery_resets_it(self):
        self.write_open(confirmed=False)
        with patch("logger.time.time", return_value=1000), patch.object(te.logger, "log") as output:
            self.assertIsNone(self.reserve())
            self.assertIsNone(self.reserve())
            self.assertEqual(output.call_count, 1)
            self.conn.execute("UPDATE account_equity_daily SET validation_status='valid'")
            self.conn.commit()
            self.assertIsNotNone(self.reserve(100))
            self.conn.execute("UPDATE account_equity_daily SET validation_status='pending_review'")
            self.conn.commit()
            self.assertIsNone(self.reserve())
            self.assertEqual(output.call_count, 2)


if __name__ == "__main__":
    unittest.main()
