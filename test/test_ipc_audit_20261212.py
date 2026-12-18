"""IPC 专项补充：真实文件与虚拟柜台，断言交易安全契约，保留未通过项。"""
import concurrent.futures
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import Mock, patch

import config
import qmt_ipc_trader as ipc
from qmt_ipc_data import IpcSnapshotUnavailable, QmtIpcDataAdapter
from test.test_ipc_full_chain import _IpcSnapshotBase, _NativeIpcBase
from test.test_qmt_ipc_executor import FakeTrader, ex


class TestClientAudit(_IpcSnapshotBase):
    def setUp(self):
        super().setUp()
        for item in (patch.object(config, "USE_SYNC_ORDER_API", False),
                     patch.object(config, "QMT_IPC_SECRET", "")):
            item.start()
            self.addCleanup(item.stop)
        self.snapshot()
        self.write("status/heartbeat.json", {"account_id": self.acc, "ts": time.time()})

    def write(self, relative, value):
        path = Path(self.trader.ipc_root) / relative
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def receipt(self, **values):
        result = dict(order_id=9001, account_id=self.acc, status="filled", action="buy",
                      stock_code="000001.SZ", total_volume=100, filled_volume=100,
                      filled_price=10, orig_timestamp=datetime.now().isoformat(),
                      deals=[dict(trade_id="REAL_9001", volume=100, price=10, amount=1000,
                                  time=int(time.time()))])
        result.update(values)
        return result

    def poll_once(self):
        self.trader._poller_stop = False
        owner, real_sleep = threading.current_thread(), time.sleep
        def stop_owner(interval):
            if threading.current_thread() is owner:
                self.trader._poller_stop = True
            else:
                real_sleep(interval)
        with patch.object(ipc.time, "sleep", side_effect=stop_owner):
            self.trader._deal_poll_loop()

    def test_fractional_volume_is_rejected_before_publication(self):
        result = self.trader.buy("000001.SZ", amount=100.5, price=10)
        self.assertIsNone(result, "非整数数量不得被静默截断后发布")

    def test_boolean_volume_is_rejected_before_publication(self):
        self.assertIsNone(self.trader.buy("000001.SZ", amount=True, price=10))

    def test_unknown_order_direction_is_rejected(self):
        self.assertIsNone(self.trader.order_stock("000001.SZ", order_type=999,
                                                 order_volume=100, price=10))

    def test_nonfinite_prices_are_rejected_without_pending_files(self):
        for price in (float("nan"), float("inf"), -10):
            self.assertIsNone(self.trader.buy("000001.SZ", amount=100, price=price))
        self.assertEqual(list(Path(self.trader._dir("orders", "pending")).glob("*.json")), [])

    def test_stale_snapshot_blocks_publication_despite_fresh_heartbeat(self):
        self.snapshot(timestamp=(datetime.now() - timedelta(hours=1)).isoformat())
        self.assertIsNone(self.trader.buy("000001.SZ", amount=100, price=10))
        self.assertEqual(list(Path(self.trader._dir("orders", "pending")).glob("*.json")), [])

    def test_wrong_account_receipt_is_not_dispatched(self):
        received = []
        self.trader.register_trade_callback(received.append)
        self.write("orders/done/ord_9001.json", self.receipt(account_id="ANOTHER_ACCOUNT"))
        self.assertTrue(self.trader.query_stock_trades().empty)
        self.poll_once()
        self.assertEqual(received, [], "查询已过滤的异账号回报也不得进入成交回调")

    def test_wrong_account_receipt_is_not_used_for_sync_order(self):
        self.write("orders/done/ord_9001.json", self.receipt(account_id="ANOTHER_ACCOUNT"))
        self.trader.order_timeout = 0.01
        with patch.object(config, "USE_SYNC_ORDER_API", True), \
             patch.object(ipc, "_next_order_id", return_value=9001):
            self.trader.buy("000001.SZ", amount=100, price=10)
        self.assertIn(9001, self.trader._timeout_orders,
                      "忽略异账号回执后应保留本次提交的未知状态")

    def test_duplicate_fill_ids_in_one_receipt_are_delivered_once(self):
        received = []
        self.trader.register_trade_callback(received.append)
        receipt = self.receipt()
        receipt["deals"].append(dict(receipt["deals"][0]))
        self.trader._dispatch_deals(receipt)
        self.assertEqual(len(received), 1)

    def test_trade_callback_failure_is_retried(self):
        callback = Mock(side_effect=[RuntimeError("临时失败"), None])
        self.trader.register_trade_callback(callback)
        self.trader._dispatch_deals(self.receipt())
        self.trader._dispatch_deals(self.receipt())
        self.trader._dispatch_deals(self.receipt())
        self.assertEqual(callback.call_count, 2)

    def test_malformed_receipt_does_not_starve_next_valid_receipt(self):
        received = []
        self.trader.register_trade_callback(received.append)
        bad = self.receipt(order_id=9000, deals=[{"volume": 100}])
        self.write("orders/done/ord_9000.json", bad)
        self.write("orders/done/ord_9001.json", self.receipt())
        real_listdir = os.listdir
        def ordered(path):
            if str(path) == self.trader._dir("orders", "done"):
                return ["ord_9000.json", "ord_9001.json"]
            return real_listdir(path)
        with patch.object(ipc.os, "listdir", side_effect=ordered):
            self.poll_once()
        self.assertEqual([trade.traded_id for trade in received], ["REAL_9001"])

    def test_future_heartbeat_beyond_tolerance_blocks_publication(self):
        path = self.trader._dir("status", "heartbeat.json")
        stamp = time.time() + config.QMT_IPC_TIMESTAMP_FUTURE_TOLERANCE_SECONDS + 10
        os.utime(path, (stamp, stamp))
        self.assertIsNone(self.trader.buy("000001.SZ", amount=100, price=10))

    def test_threaded_order_ids_are_unique_below_sequence_wrap(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
            ids = list(pool.map(lambda _: ipc._next_order_id(), range(2000)))
        self.assertEqual(len(ids), len(set(ids)))

    def test_fresh_empty_snapshot_and_zero_cash_remain_valid(self):
        self.snapshot(positions=[], available=0, frozen=0, market_value=0, total_asset=0)
        self.assertTrue(self.trader.position().empty)
        self.assertEqual(self.trader.balance().iloc[0]["可用金额"], 0)

    def test_snapshot_json_corruption_fails_closed(self):
        Path(self.trader._dir("status", "account.json")).write_text("{bad", encoding="utf-8")
        with self.assertRaises(IpcSnapshotUnavailable):
            self.trader.position()
        self.assertIsNone(self.trader.buy("000001.SZ", amount=100, price=10))

    def test_concurrent_subscriptions_preserve_every_stock(self):
        adapter = QmtIpcDataAdapter(account=self.acc)
        codes = ["%06d.SZ" % value for value in range(1000, 1020)]
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(adapter.subscribe_quote, codes))
        value = json.loads(Path(self.trader._dir("status", "subscriptions.json")).read_text())
        self.assertEqual(set(value["stocks"]), set(codes))

    def test_heartbeat_loss_notifies_once_and_recovery_notifies_again(self):
        received = []
        self.trader.register_disconnect_callback(lambda: received.append("lost"))
        count = [0]
        owner, real_sleep = threading.current_thread(), time.sleep
        def step(interval):
            if threading.current_thread() is not owner:
                return real_sleep(interval)
            count[0] += 1
            if count[0] >= 4:
                self.trader._poller_stop = True
        with patch.object(self.trader, "_is_qmt_alive", side_effect=[True, False, True, False]), \
             patch.object(ipc.time, "sleep", side_effect=step):
            # 模拟其他后台线程在全局 sleep 替身生效时运行。
            foreign = threading.Thread(target=lambda: [time.sleep(0) for _ in range(4)])
            foreign.start()
            foreign.join(3)
            self.assertFalse(foreign.is_alive())
            self.trader._deal_poll_loop()
        self.assertEqual(received, ["lost", "lost"])


class TestNativeAudit(_NativeIpcBase):
    def test_valid_secret_is_accepted(self):
        self.acc["ipc_secret"] = "audit-local-secret"
        path = self._write_pending(9101)
        value = ex._load_json(path)
        value["secret"] = self.acc["ipc_secret"]
        ex._atomic_write_json(path, value)
        ex.process_one_order(self.acc, path)
        self.assertEqual(len(self.submissions), 1)

    def test_invalid_secret_is_rejected_before_submission(self):
        self.acc["ipc_secret"] = "audit-local-secret"
        path = self._write_pending(9102)
        ex.process_one_order(self.acc, path)
        self.assertEqual(self.submissions, [])
        self.assertEqual(self.receipt(9102)["status"], "error")

    def test_replayed_completed_request_is_not_submitted_twice(self):
        path = self._write_pending(9103)
        original = ex._load_json(path)
        ex.process_one_order(self.acc, path)
        self.orders = [self.broker_order(9103, status=56, traded=1000)]
        self.deals = [self.deal(9103, "FINISHED", 1000, 10)]
        self.poll()
        self.assertEqual(self.receipt(9103)["status"], "filled")
        ex._atomic_write_json(path, original)
        ex.process_one_order(self.acc, path)
        self.assertEqual(len(self.submissions), 1, "同一委托号的已完成请求重放不得再次下单")

    def test_cancel_failure_does_not_claim_cancelled(self):
        path = self._write_pending(9104)
        ex.process_one_order(self.acc, path)
        self.orders = [self.broker_order(9104)]
        cancel_path = os.path.join(self.acc["dirs"]["cancel"], "cancel_9104.json")
        ex._atomic_write_json(cancel_path, {"order_id": 9104})
        with patch.object(ex, "cancel", return_value=False):
            self.poll()
        self.assertEqual(self.receipt(9104)["status"], "pending")
        self.assertTrue(os.path.exists(cancel_path))

    def test_sell_side_preserves_direction_and_real_fill(self):
        path = self._write_pending(9105, action="sell")
        ex.process_one_order(self.acc, path)
        order = self.broker_order(9105, status=56, traded=1000)
        deal = self.deal(9105, "SELL_FILL", 1000, 10)
        order.m_nOffsetFlag = deal.m_nOffsetFlag = 49
        self.orders, self.deals = [order], [deal]
        self.poll()
        self.assertEqual(self.submissions[0][0], 24)
        self.assertEqual(self.receipt(9105)["action"], "sell")
        self.assertEqual(self.receipt(9105)["deals"][0]["trade_id"], "SELL_FILL")

    def test_duplicate_native_fill_rows_are_aggregated_once(self):
        path = self._write_pending(9106)
        ex.process_one_order(self.acc, path)
        self.orders = [self.broker_order(9106, status=56, traded=1000)]
        fill = self.deal(9106, "ONE_FILL", 1000, 10)
        self.deals = [fill, fill]
        self.poll()
        self.assertEqual(self.receipt(9106)["filled_volume"], 1000)

    def test_wrong_account_native_fill_cannot_complete_order(self):
        path = self._write_pending(9107)
        ex.process_one_order(self.acc, path)
        self.orders = [self.broker_order(9107, status=56, traded=1000)]
        fill = self.deal(9107, "FOREIGN_FILL", 1000, 10)
        fill.m_strAccountID = "ANOTHER_ACCOUNT"
        self.deals = [fill]
        self.poll()
        self.assertIsNone(self.receipt(9107))

    def test_unknown_submission_is_retained_across_recovery(self):
        path = self._write_pending(9108)
        with patch.object(ex, "passorder", side_effect=RuntimeError("已提交但应答丢失")):
            ex.process_one_order(self.acc, path)
        processing = os.path.join(self.acc["dirs"]["processing"], "ord_9108.json")
        os.utime(processing, (time.time() - ex.PROCESSING_STALE_SEC - 10,) * 2)
        ex.recover_leftovers(self.acc)
        self.assertTrue(os.path.exists(processing))
        self.assertIsNone(self.receipt(9108))

    def test_rejected_native_order_is_terminal_without_cancel(self):
        path = self._write_pending(9109)
        with patch.object(ex, "passorder", return_value=-1):
            ex.process_one_order(self.acc, path)
        self.assertEqual(self.receipt(9109)["status"], "rejected")
        self.assertEqual(self.cancels, [])

    def test_xttrader_submit_timeout_remains_unknown(self):
        path = self._write_pending(9110)
        fake = FakeTrader()
        original_call = ex._call_with_timeout
        def timeout_submit(function, arguments, timeout):
            if function == fake.order_stock:
                return False, None, "timeout"
            return original_call(function, arguments, timeout)
        with patch.object(ex, "_get_vba_reader", return_value=None), \
             patch.object(ex, "_try_connect_xttrader", return_value=fake), \
             patch.object(ex, "_call_with_timeout", side_effect=timeout_submit):
            ex.process_one_order(self.acc, path)
        receipt = self.receipt(9110)
        self.assertTrue(receipt is None or receipt["status"] in ("submitted", "unknown"),
                        "下单调用超时无法证明柜台拒绝，不得回报 rejected")

    def test_xttrader_cancel_failure_does_not_claim_terminal_cancel(self):
        path = self._write_pending(9111, timeout_sec=0)
        fake = FakeTrader(fill_status=50)
        with patch.object(ex, "_get_vba_reader", return_value=None), \
             patch.object(ex, "_try_connect_xttrader", return_value=fake), \
             patch.object(ex, "_cancel_xt_order", return_value=(False, None, "失败")):
            ex.process_one_order(self.acc, path)
        receipt = self.receipt(9111)
        self.assertTrue(receipt is None or receipt["status"] in ("pending", "unknown"),
                        "未确认撤单且委托仍在途，不得回报 cancelled_timeout")


class TestProcessIdAudit(unittest.TestCase):
    def test_two_processes_same_second_do_not_generate_same_order_id(self):
        program = ("import qmt_ipc_trader as m; m.time.time=lambda:1797040000; "
                   "print(m._next_order_id())")
        first = subprocess.check_output([sys.executable, "-c", program], text=True).strip().splitlines()[-1]
        second = subprocess.check_output([sys.executable, "-c", program], text=True).strip().splitlines()[-1]
        self.assertNotEqual(first, second, "不同进程同一秒的首笔委托号发生碰撞")


if __name__ == "__main__":
    unittest.main()
