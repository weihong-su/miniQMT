"""原生IPC查询兼容与无匹配状态可追溯回归，全部使用模拟柜台。"""
import json
import os
import threading
import time
from unittest.mock import Mock, patch

from test.test_ipc_full_chain import _NativeIpcBase
from test.test_qmt_ipc_executor import ex


class TestNativeQueryCompatibility(_NativeIpcBase):
    def setUp(self):
        super().setUp()
        for item in (patch.object(ex, "_VBA_QUERY_STYLE", {}),
                     patch.object(ex, "_EXPORT_STATE", {})):
            item.start()
            self.addCleanup(item.stop)
        self.oid = 2153182903059247

    def prepare(self, status=50):
        path = self._write_pending(self.oid, stock="603466.SH", volume=300)
        ex.process_one_order(self.acc, path)
        order = self.broker_order(self.oid, status=status, volume=300)
        order.m_strInstrumentID = "603466"
        order.m_strExchangeID = "SH"
        self.orders = [order]
        return order

    def processing(self):
        return os.path.join(self.acc["dirs"]["processing"], "ord_%s.json" % self.oid)

    def read_processing(self):
        return ex._load_json(self.processing())

    def test_uppercase_empty_lowercase_orders_reaches_canceled_receipt(self):
        self.prepare(status=54)
        def reader(account, account_type, kind):
            return self.orders if (account_type, kind) == ("stock", "order") else []
        with patch.object(ex, "get_trade_detail_data", side_effect=reader):
            self.poll()
        self.assertEqual(self.receipt(self.oid)["status"], "cancelled")
        self.assertFalse(os.path.exists(self.processing()))
        self.assertEqual(len(self.submissions), 1)

    def test_native_query_uses_successful_snapshot_argument_style_first(self):
        ex._VBA_QUERY_STYLE[self.acc["account_id"]] = "lower"
        reader = Mock(return_value=[self.broker_order(self.oid)])
        with patch.object(ex, "get_trade_detail_data", reader):
            rows = ex._native_details(self.acc, "ORDER")
        reader.assert_called_once_with(self.acc["account_id"], "stock", "order")
        self.assertEqual(len(rows), 1)

    def test_preferred_style_failure_falls_back_without_losing_pending(self):
        ex._VBA_QUERY_STYLE[self.acc["account_id"]] = "lower"
        expected = self.broker_order(self.oid)
        def reader(account, account_type, kind):
            if kind == "order":
                raise ValueError("模拟小写接口不支持")
            return [expected]
        with patch.object(ex, "get_trade_detail_data", side_effect=reader):
            rows = ex._native_details(self.acc, "ORDER")
        self.assertEqual(rows, [expected])
        self.assertEqual(ex._VBA_QUERY_STYLE[self.acc["account_id"]], "upper")

    def test_both_styles_empty_does_not_invent_a_terminal(self):
        self.prepare()
        with patch.object(ex, "get_trade_detail_data", return_value=[]):
            self.poll()
        self.assertTrue(os.path.exists(self.processing()))
        self.assertIsNone(self.receipt(self.oid))
        self.assertEqual(self.cancels, [])
        self.assertEqual(len(self.submissions), 1)

    def test_none_or_error_in_all_query_styles_keeps_order_unknown(self):
        self.prepare()
        for behavior in (Mock(return_value=None), Mock(side_effect=RuntimeError("模拟柜台查询失败"))):
            with self.subTest(behavior=behavior):
                with patch.object(ex, "get_trade_detail_data", behavior):
                    self.poll()
                self.assertTrue(os.path.exists(self.processing()))
                self.assertIsNone(self.receipt(self.oid))
                self.assertEqual(self.cancels, [])
                export = ex._EXPORT_STATE[self.acc["account_id"]]["orders"]
                self.assertIsNotNone(export["last_error"])

    def test_native_query_still_requires_qmt_main_thread(self):
        failures = []
        def query():
            try:
                ex._native_details(self.acc, "ORDER")
            except Exception as error:
                failures.append(error)
        thread = threading.Thread(target=query)
        thread.start()
        thread.join(2)
        self.assertEqual(len(failures), 1)
        self.assertIsInstance(failures[0], RuntimeError)

    def test_empty_remark_does_not_hide_exact_user_order_marker(self):
        row = self.prepare(status=54)
        row.m_strRemark = ""
        row.user_order_id = "ipc:%s" % self.oid
        self.poll()
        self.assertEqual(self.receipt(self.oid)["status"], "cancelled")

    def test_unrelated_remark_does_not_hide_exact_user_order_marker(self):
        row = self.prepare(status=54)
        row.m_strRemark = "another strategy"
        row.user_order_id = "ipc:%s" % self.oid
        self.poll()
        self.assertEqual(self.receipt(self.oid)["status"], "cancelled")

    def test_empty_native_sysid_uses_supported_order_sys_id(self):
        row = self.prepare(status=54)
        row.order_sys_id = row.m_strOrderSysID
        row.m_strOrderSysID = ""
        self.poll()
        self.assertEqual(self.receipt(self.oid)["status"], "cancelled")
        self.assertEqual(self.receipt(self.oid)["entrust_id"], row.order_sys_id)

    def test_no_match_produces_bounded_persisted_diagnostic_without_resubmit(self):
        row = self.prepare()
        row.m_strRemark = "wrong marker"
        clock = time.time()
        with patch.object(ex.time, "time", return_value=clock), patch.object(ex, "log") as logger:
            self.poll()
            first = self.read_processing()
            self.poll()
            self.assertEqual(self.read_processing(), first)
            messages = [call.args[0] for call in logger.call_args_list if "native match pending" in call.args[0]]
            self.assertEqual(len(messages), 1)
        detail = first["native"]["match_diagnostic"]
        self.assertEqual(detail["reason"], "no_match")
        self.assertEqual(detail["queried_orders"], 1)
        self.assertEqual(detail["matched_orders"], 0)
        self.assertEqual(detail["marker_matches"], 0)
        self.assertEqual(detail["stock_matches"], 1)
        self.assertIsNone(self.receipt(self.oid))
        self.assertEqual(len(self.submissions), 1)
        self.assertEqual(self.cancels, [])

    def test_diagnostic_refreshes_after_existing_log_interval(self):
        row = self.prepare()
        row.m_strRemark = "wrong marker"
        clock = time.time()
        with patch.object(ex.time, "time", return_value=clock):
            self.poll()
        before = self.read_processing()["native"]["match_diagnostic_at"]
        with patch.object(ex.time, "time", return_value=clock + ex.MAIN_LOG_INTERVAL_SEC + 1):
            self.poll()
        self.assertGreater(self.read_processing()["native"]["match_diagnostic_at"], before)

    def test_ambiguous_broker_identity_never_cancels_or_resubmits(self):
        first = self.prepare()
        second = self.broker_order(self.oid, volume=300)
        second.m_strInstrumentID, second.m_strExchangeID = "603466", "SH"
        second.m_strOrderSysID = "OTHER_BROKER"
        self.orders = [first, second]
        self.poll()
        detail = self.read_processing()["native"]["match_diagnostic"]
        self.assertEqual(detail["reason"], "ambiguous")
        self.assertEqual(detail["matched_orders"], 2)
        self.assertIsNone(self.receipt(self.oid))
        self.assertEqual(self.cancels, [])
        self.assertEqual(len(self.submissions), 1)

    def test_matching_keeps_account_stock_side_and_volume_guards(self):
        row = self.prepare(status=54)
        values = (
            ("m_strAccountID", "OTHER"), ("m_strInstrumentID", "600509"),
            ("m_nOffsetFlag", 49), ("m_nVolumeTotalOriginal", 400))
        for name, wrong in values:
            with self.subTest(field=name):
                original = getattr(row, name)
                setattr(row, name, wrong)
                self.poll()
                self.assertIsNone(self.receipt(self.oid))
                self.assertEqual(self.cancels, [])
                setattr(row, name, original)

    def test_fresh_producer_status_includes_order_query_health(self):
        self.prepare(status=54)
        self.poll()
        ex._write_producer_status(self.acc)
        data = ex._load_json(os.path.join(self.acc["dirs"]["status"], "producer.json"))
        self.assertIn("orders", data["exports"])
        self.assertIsNone(data["exports"]["orders"]["last_error"])
        self.assertEqual(data["version"], "2026.12.28.1")

    def test_real_fill_with_lowercase_query_is_kept_and_terminal_once(self):
        self.prepare(status=56)
        self.orders[0].m_nVolumeTraded = 300
        deal = self.deal(self.oid, "NATIVE_FILL", 300, 12.5)
        deal.m_strInstrumentID, deal.m_strExchangeID = "603466", "SH"
        self.deals = [deal]
        def reader(account, account_type, kind):
            if kind == "order":
                return self.orders
            if kind == "deal":
                return self.deals
            return []
        with patch.object(ex, "get_trade_detail_data", side_effect=reader):
            self.poll()
            self.poll()
        receipt = self.receipt(self.oid)
        self.assertEqual((receipt["status"], receipt["filled_volume"]), ("filled", 300))
        self.assertEqual(receipt["deals"][0]["trade_id"], "NATIVE_FILL")
        self.assertEqual(len(self.submissions), 1)

    def test_native_canceled_receipt_closes_existing_grid_pending_end_to_end(self):
        import config
        from qmt_ipc_trader import QmtIpcTrader
        from test.test_grid_ipc_reconcile_fields_20261228 import TestGridIpcReconcileFields as _GridHarness
        fixture = _GridHarness(methodName="test_legacy_english_terminal_still_closes")
        try:
            fixture.setUp()
            self.oid = int(fixture.oid)
            self.prepare(status=54)
            def reader(account, account_type, kind):
                if kind == "order":
                    return self.orders
                if kind == "deal":
                    return []
                return []
            with patch.object(ex, "get_trade_detail_data", side_effect=reader):
                self.poll()
            client = QmtIpcTrader(account=self.acc["account_id"], ipc_root=self.tmp, ipc_secret="")
            fixture.executor.query_stock_orders.side_effect = client.query_stock_orders
            fixture.executor.query_stock_trades.side_effect = client.query_stock_trades
            with patch.object(config, "ACCOUNT_CONFIG", {"account_id": self.acc["account_id"]}):
                result = fixture.reconcile()
            self.assertEqual(result["closed"], 1)
            self.assertEqual(result["remaining"], 0)
            fixture.assert_closed("canceled")
            self.assertFalse(fixture.manager.trackers[fixture.session.id].waiting_callback)
            fixture.executor.buy_stock.assert_not_called()
            self.assertEqual(len(self.submissions), 1)
        finally:
            fixture.doCleanups()

    def test_executor_source_remains_ascii_for_big_qmt_editor(self):
        from pathlib import Path
        Path(ex.__file__).read_bytes().decode("ascii")

    def test_successful_match_does_not_cancel_before_broker_identity(self):
        self.prepare(status=50)
        cancel_path = os.path.join(self.acc["dirs"]["cancel"], "cancel_%s.json" % self.oid)
        with open(cancel_path, "w", encoding="utf-8") as handle:
            json.dump({"order_id": self.oid}, handle)
        self.poll()
        self.assertEqual(len(self.cancels), 1)
        self.assertEqual(self.cancels[0][0], "BROKER_%s" % self.oid)
        self.assertEqual(self.read_processing()["native"]["broker_sysid"], "BROKER_%s" % self.oid)
        self.assertNotEqual(self.receipt(self.oid)["status"], "cancelled")
