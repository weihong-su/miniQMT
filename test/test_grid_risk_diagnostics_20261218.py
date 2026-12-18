"""网格额度阻断诊断回归：假柜台、内存库，不改变交易数量和限额。"""
import inspect
import threading
import unittest
from unittest.mock import Mock, patch

import config
import grid_trading_manager as gm
import trading_executor as te
from test import test_buy_risk_basis_20261215 as basis_tests
from test import test_grid_live_order_confirmation as grid_tests


class TestRiskRejectionDiagnostics(unittest.TestCase):
    setUp = basis_tests.TestBuyRiskBasis.setUp

    def reserve(self, price=7.39, volume=2700, detail=None):
        self.trader.position.return_value = [
            dict(stock_code="000823.SZ", volume=12500, market_value=12500 * price)]
        kwargs = {}
        if detail is not None:
            self.assertIn("rejection_detail", inspect.signature(self.executor._reserve_auto_buy).parameters)
            kwargs["rejection_detail"] = detail
        return self.executor._reserve_auto_buy("000823.SZ", price, volume, "grid", **kwargs)

    def test_changing_prices_do_not_reset_quota_rejection_throttle(self):
        with patch.object(te.logger, "log") as output:
            self.assertIsNone(self.reserve(7.39))
            self.assertIsNone(self.reserve(7.40))
            self.assertEqual(output.call_count, 1)

    def test_quota_block_has_per_call_reason_and_no_reservation(self):
        detail = {}
        self.assertIsNone(self.reserve(detail=detail))
        self.assertEqual(detail["reason_code"], "risk_limit_exceeded")
        self.assertIn("92375.00", detail["message"])
        self.assertIn("19953.00", detail["message"])
        self.assertEqual(self.executor.order_cache, {})

    def test_real_buy_entry_passes_quota_detail_without_calling_broker(self):
        self.assertIn("rejection_detail", inspect.signature(self.executor.buy_stock).parameters)
        self.executor.trade_lock = threading.RLock()
        self.executor.position_manager.get_position = Mock(return_value=None)
        self.executor._has_recent_unknown_order_submission = lambda *args: False
        self.executor._clamp_order_price_to_daily_limits = lambda code, price, side: price
        self.trader.position.return_value = [
            dict(stock_code="000823.SZ", volume=12500, market_value=92375)]
        self.trader.buy = Mock()
        detail = {}
        with patch.object(te.config, "ENABLE_SIMULATION_MODE", False), \
             patch.object(te.config, "ENABLE_ALLOW_BUY", True), \
             patch.object(te.config, "is_trade_time", return_value=True):
            self.assertIsNone(self.executor.buy_stock("000823.SZ", price=7.39, volume=2700,
                                                     strategy="grid", rejection_detail=detail))
        self.assertEqual(detail["reason_code"], "risk_limit_exceeded")
        self.trader.buy.assert_not_called()
        self.assertEqual(self.executor.order_cache, {})

    def test_invalid_limit_is_not_reported_as_normal_quota_wait(self):
        detail = {}
        with patch.object(te.config, "MAX_POSITION_VALUE", float("nan")):
            self.assertIsNone(self.reserve(detail=detail))
        self.assertNotEqual(detail.get("reason_code"), "risk_limit_exceeded")
        self.assertEqual(self.executor.order_cache, {})

    def test_evidence_failure_cannot_reuse_previous_quota_reason(self):
        detail = {}
        self.assertIsNone(self.reserve(detail=detail))
        self.trader.query_stock_orders.return_value = None
        self.assertIsNone(self.reserve(detail=detail))
        self.assertNotEqual(detail.get("reason_code"), "risk_limit_exceeded")

    def test_recovery_clears_reason_and_next_quota_block_is_visible(self):
        detail = {}
        with patch.object(te.logger, "log") as output:
            self.assertIsNone(self.reserve(detail=detail))
            self.assertIsNotNone(self.reserve(volume=100, detail=detail))
            self.assertEqual(detail, {})
            self.executor.order_cache.clear()
            self.assertIsNone(self.reserve(7.40, detail=detail))
            self.assertEqual(output.call_count, 2)

    def test_concurrent_rejections_keep_their_own_details(self):
        self.assertIn("rejection_detail", inspect.signature(self.executor._reserve_auto_buy).parameters)
        self.trader.position.return_value = [
            dict(stock_code="000823.SZ", volume=12500, market_value=92375)]
        details = [{}, {}]
        barrier = threading.Barrier(2)
        def attempt(index, price):
            barrier.wait()
            self.executor._reserve_auto_buy("000823.SZ", price, 2700, "grid",
                                            rejection_detail=details[index])
        threads = [threading.Thread(target=attempt, args=(i, price))
                   for i, price in enumerate((7.39, 7.40))]
        for item in threads:
            item.start()
        for item in threads:
            item.join(3)
            self.assertFalse(item.is_alive())
        self.assertIn("19953.00", details[0]["message"])
        self.assertIn("19980.00", details[1]["message"])


class TestGridQuotaBlockClassification(unittest.TestCase):
    def setUp(self):
        grid_tests.TestGridLiveOrderConfirmation.setUp(self)
        self.executor.supports_buy_rejection_detail = True

    tearDown = grid_tests.TestGridLiveOrderConfirmation.tearDown
    _make_session = grid_tests.TestGridLiveOrderConfirmation._make_session
    _buy_signal = grid_tests.TestGridLiveOrderConfirmation._buy_signal

    def prepare(self):
        config.ENABLE_SIMULATION_MODE = False
        config.GRID_CONFIRM_LIVE_ORDER_BY_DEAL = True
        self.session = self._make_session()
        self.signal = self._buy_signal(self.session)
        self.tracker = self.manager.trackers[self.session.id]
        self.tracker.waiting_callback = True
        self.tracker.crossed_level = 9.5
        return self.signal

    def quota_block(self, **kwargs):
        detail = kwargs.get("rejection_detail")
        if detail is not None:
            detail.update(reason_code="risk_limit_exceeded", message="单股额度不足")
        return None

    def test_quota_block_is_not_an_order_error_and_leaves_no_pending_trade(self):
        signal = self.prepare()
        self.executor.buy_stock.side_effect = self.quota_block
        with patch.object(gm.logger, "error") as error, patch.object(gm.logger, "warning") as warning:
            self.assertFalse(self.manager.execute_grid_trade(signal))
        error.assert_not_called()
        warning.assert_not_called()
        self.assertEqual(signal["execution_blocked"]["reason_code"], "risk_limit_exceeded")
        self.assertEqual(self.manager.pending_grid_orders, {})
        self.assertEqual(self.manager.submitting_grid_orders, {})
        self.assertEqual(self.db.get_grid_trades(self.session.id), [])
        self.assertEqual(self.session.trade_count, 0)
        self.assertFalse(self.tracker.waiting_callback)
        self.assertIsNone(self.tracker.crossed_level)
        self.executor._save_trade_record.assert_not_called()

    def test_unexplained_none_keeps_error_classification(self):
        signal = self.prepare()
        self.executor.buy_stock.return_value = None
        with patch.object(gm.logger, "error") as error:
            self.assertFalse(self.manager.execute_grid_trade(signal))
        self.assertTrue(error.called)
        self.assertNotIn("execution_blocked", signal)

    def test_evidence_unavailable_is_not_hidden_as_normal_quota_wait(self):
        signal = self.prepare()
        def fail(**kwargs):
            detail = kwargs.get("rejection_detail")
            if detail is not None:
                detail.update(reason_code="risk_evidence_unavailable", message="持仓查询失败")
            return None
        self.executor.buy_stock.side_effect = fail
        with patch.object(gm.logger, "error") as error:
            self.assertFalse(self.manager.execute_grid_trade(signal))
        self.assertTrue(error.called)
        self.assertNotIn("execution_blocked", signal)

    def test_old_signal_block_marker_cannot_hide_a_later_order_failure(self):
        signal = self.prepare()
        signal["execution_blocked"] = {"reason_code": "risk_limit_exceeded"}
        self.executor.buy_stock.return_value = None
        with patch.object(gm.logger, "error") as error:
            self.assertFalse(self.manager.execute_grid_trade(signal))
        self.assertTrue(error.called)
        self.assertNotIn("execution_blocked", signal)

    def test_original_quantity_is_kept_and_recovery_can_accept_new_signal(self):
        signal = self.prepare()
        self.executor.buy_stock.side_effect = self.quota_block
        self.assertFalse(self.manager.execute_grid_trade(signal))
        volume = self.executor.buy_stock.call_args.kwargs["volume"]
        self.executor.buy_stock.side_effect = None
        self.executor.buy_stock.return_value = {"order_id": "QUOTA_RECOVERED"}
        self.assertTrue(self.manager.execute_grid_trade(signal))
        self.assertEqual(self.executor.buy_stock.call_args.kwargs["volume"], volume)
        self.assertNotIn("execution_blocked", signal)
        self.assertIn("QUOTA_RECOVERED", self.manager.pending_grid_orders)

    def test_reorder_disabled_clears_previous_call_quota_reason(self):
        plan = {"side": "BUY", "stock_code": "000001.SZ", "volume": 100, "order_price": 10,
                "parent_order_id": "PARENT",
                "rejection_detail": {"reason_code": "risk_limit_exceeded"}}
        with patch.object(config, "is_global_monitor_enabled", return_value=False):
            self.assertIsNone(self.manager._submit_grid_order_outside_lock(plan))
        self.assertNotIn("rejection_detail", plan)
        self.executor.buy_stock.assert_not_called()

    def test_legacy_executor_keeps_original_buy_signature(self):
        signal = self.prepare()
        legacy = Mock(spec=["buy_stock", "sell_stock", "_save_trade_record"])
        calls = []
        def buy(stock_code, volume, price, strategy):
            calls.append((stock_code, volume, price, strategy))
            return {"order_id": "LEGACY_SIGNATURE"}
        legacy.buy_stock = buy
        self.manager.executor = legacy
        with patch.object(self.manager, "_check_tradable", return_value=(True, "")):
            self.assertTrue(self.manager.execute_grid_trade(signal))
        self.assertEqual(len(calls), 1)
        self.assertIn("LEGACY_SIGNATURE", self.manager.pending_grid_orders)

    def test_sell_submission_does_not_receive_buy_risk_metadata(self):
        plan = {"side": "SELL", "stock_code": "000001.SZ", "volume": 100, "order_price": 10}
        self.executor.sell_stock.return_value = 42
        self.assertEqual(self.manager._submit_grid_order_outside_lock(plan), 42)
        self.assertNotIn("rejection_detail", self.executor.sell_stock.call_args.kwargs)

    def test_broker_exception_remains_an_error_and_cleans_tracker(self):
        signal = self.prepare()
        self.executor.buy_stock.side_effect = RuntimeError("模拟券商异常")
        with patch.object(gm.logger, "error") as error:
            self.assertFalse(self.manager.execute_grid_trade(signal))
        self.assertTrue(error.called)
        self.assertFalse(self.tracker.waiting_callback)
        self.assertEqual(self.manager.submitting_grid_orders, {})
