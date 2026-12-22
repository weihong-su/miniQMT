"""状态文件持续占用后的调度暂停、恢复和退出回归。"""
from datetime import datetime
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import config
from autobuy.config import AutoBuyConfig
from autobuy.locking import FileLock, read_json, write_json
from autobuy.runtime import AutoBuyRuntime
from autobuy.sector.config import AppConfig


class TestStatusWriteRecovery(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.now = datetime(2026, 12, 22, 20, 0)
        self.cfg = AutoBuyConfig()
        self.cfg.strategy = "sector_pullback"
        self.cfg.simulation_mode = True
        self.sector = AppConfig()
        self.sector.scan.strategy_mode = "both"
        self.sector.scan.history_cache_path = str(self.root / "history.pkl")
        self.sector.chan_f6b.history_cache_path = str(self.root / "chan.pkl")
        self.client = MagicMock()
        self.client.get_backend_status.return_value = {
            "capabilities": {"autobuy_protocol": config.AUTOBUY_PROTOCOL_VERSION},
            "account": {"id": "UNIT_STATUS", "dataStatus": "fresh"}}
        self.client.get_sector_state.return_value = {
            "account": "UNIT_STATUS", "held": set(), "pending": set(),
            "settings": {"isMonitoring": True, "allowBuy": True, "simulationMode": False}}
        for control in (
                patch.dict(os.environ, {"QMT_ACCOUNT_ID": ""}),
                patch.object(config, "ENABLE_SIMULATION_MODE", True),
                patch.object(config, "is_market_hours", return_value=False),
                patch("autobuy.runtime.trade_calendar.is_trading_day", return_value=True),
                patch("autobuy.runtime.trade_calendar.is_trading_day_confident",
                      return_value=(True, True))):
            control.start()
            self.addCleanup(control.stop)
        self.runtime = self.make_runtime()
        self.addCleanup(lambda: self.runtime.__exit__(RuntimeError, None, None))

    def make_runtime(self):
        runtime = AutoBuyRuntime(self.cfg, self.sector, root=self.root,
            clock=lambda: self.now, client=self.client, recovering=False)
        runtime.__enter__()
        runtime._heartbeat_stop.set()
        runtime._heartbeat.join(timeout=5)
        return runtime

    def block_status(self, failures=None):
        import autobuy.locking as locking
        real_replace = locking.os.replace
        attempts = []
        def replace(source, target):
            if Path(target) == self.runtime.status_path:
                attempts.append(target)
                if failures is None or len(attempts) <= failures:
                    error = PermissionError("状态文件持续占用故障注入")
                    error.winerror = 5
                    raise error
            return real_replace(source, target)
        return patch.object(locking.os, "replace", side_effect=replace)

    def test_service_retries_without_scheduling_until_status_recovers(self):
        attempts = len(config.AUTOBUY_ATOMIC_RETRY_SECONDS) + 1
        completed = []
        def poll(callback):
            self.runtime.publish(calendar="authoritative")
            completed.append(True)
            self.runtime.request_stop()
        with self.block_status(attempts * 2), \
             patch("autobuy.locking.time.sleep"), \
             patch.object(self.runtime, "poll", side_effect=poll) as polling, \
             patch.object(self.runtime.stop_event, "wait") as wait:
            self.runtime.serve(MagicMock())
        self.assertEqual(completed, [True])
        self.assertEqual(polling.call_count, 2)
        self.assertEqual(wait.call_count, 3)
        self.assertFalse(self.runtime._status_write_failed)
        self.assertEqual(read_json(self.runtime.status_path)["calendar"], "authoritative")

    def test_heartbeat_failure_keeps_recovery_loop_alive(self):
        attempts = len(config.AUTOBUY_ATOMIC_RETRY_SECONDS) + 1
        with self.block_status(attempts), patch("autobuy.locking.time.sleep"), \
             patch.object(self.runtime._heartbeat_stop, "wait",
                          side_effect=[False, False, True]):
            self.runtime._heartbeat_loop()
        self.assertFalse(self.runtime.stop_event.is_set())
        self.assertFalse(self.runtime._status_write_failed)
        self.assertTrue(read_json(self.runtime.status_path)["heartbeat_at"])

    def test_persistent_failure_does_not_run_buy_callback(self):
        callback = MagicMock()
        def stop_after_wait(seconds):
            self.runtime.request_stop()
        with self.block_status(), patch("autobuy.locking.time.sleep"), \
             patch.object(self.runtime, "poll",
                          side_effect=lambda cb: self.runtime.publish()) as polling, \
             patch.object(self.runtime.stop_event, "wait", side_effect=stop_after_wait):
            self.runtime.serve(callback)
        callback.assert_not_called()
        self.assertEqual(polling.call_count, 1)
        self.assertTrue(self.runtime._status_write_failed)

    def test_exit_releases_store_and_instance_lock_when_status_is_blocked(self):
        with self.block_status(), patch("autobuy.locking.time.sleep"):
            self.runtime.__exit__(RuntimeError, RuntimeError("原始故障"), None)
        with FileLock(self.root / "data" / ".autobuy.lock"):
            pass
        with self.assertRaises(sqlite3.ProgrammingError):
            self.runtime.store.conn.execute("SELECT 1")
        self.assertTrue(read_json(self.runtime.control_path)["desired_running"])

    def test_status_failure_logging_is_bounded_and_reports_recovery(self):
        before = read_json(self.runtime.status_path)
        with self.assertLogs("autobuy.runtime", level="INFO") as logs:
            with self.block_status(), patch("autobuy.locking.time.sleep"):
                for _ in range(3):
                    with self.assertRaises(OSError):
                        self.runtime.publish(status="running")
                self.assertEqual(read_json(self.runtime.status_path), before)
                self.assertEqual(list(self.runtime.data_dir.glob("*.tmp")), [])
            self.runtime.publish(status="ready")
        self.assertEqual(sum("暂停新增任务" in line for line in logs.output), 1)
        self.assertEqual(sum("状态文件写入已恢复" in line for line in logs.output), 1)

    def test_order_is_not_sent_when_status_publish_fails(self):
        self.now = datetime(2026, 12, 22, 14, 30)
        with patch.object(config, "is_market_hours", return_value=True), \
             patch.object(self.runtime, "cache_ready", return_value=True):
            self.assertIsNotNone(self.runtime.prepare_buy("daily-14:30"))
            with self.block_status(), patch("autobuy.locking.time.sleep"):
                with self.assertRaises(OSError):
                    self.runtime.before_submit("600000", "a" * 64)
        self.client.buy_sector.assert_not_called()
        self.assertTrue(self.runtime._context["sent"])
        self.assertEqual(len(self.runtime.store.unresolved_attempts("UNIT_STATUS")), 0)
        with self.runtime.store._lock:
            row = self.runtime.store.conn.execute("SELECT status FROM sector_attempts").fetchone()
        self.assertEqual(row["status"], "unknown")

    @unittest.skipUnless(os.name == "nt", "仅 Windows 有删除共享锁语义")
    def test_real_windows_reader_lock_preserves_json_then_recovers(self):
        before = read_json(self.runtime.status_path)
        with self.runtime.status_path.open("rb") as held:
            with patch("autobuy.locking.time.sleep"):
                with self.assertRaises(OSError):
                    self.runtime.publish(status="reader_locked")
            held.seek(0)
            self.assertEqual(json.loads(held.read().decode("utf-8")), before)
        self.runtime.publish(status="reader_released")
        self.assertEqual(read_json(self.runtime.status_path)["status"], "reader_released")
        self.assertFalse(self.runtime._status_write_failed)

    def test_restart_preserves_last_buy_but_does_not_replay_completed_slot(self):
        self.now = datetime(2026, 12, 22, 14, 30)
        with patch.object(config, "is_market_hours", return_value=True), \
             patch.object(self.runtime, "cache_ready", return_value=True):
            self.assertIsNotNone(self.runtime.prepare_buy("daily-14:30"))
            self.runtime.finish_buy({"status": "market_gate_blocked", "bought": []})
        result = self.runtime.state["last_buy_result"]
        stamp = self.runtime.state["last_buy_at"]
        self.runtime.__exit__(RuntimeError, None, None)
        self.runtime = self.make_runtime()
        self.assertEqual(self.runtime.state["last_buy_result"], result)
        self.assertEqual(self.runtime.state["last_buy_at"], stamp)
        with patch.object(config, "is_market_hours", return_value=True), \
             patch.object(self.runtime, "cache_ready", return_value=True):
            self.assertIsNone(self.runtime.prepare_buy("daily-14:30"))

    def test_restart_does_not_import_other_account_buy_result(self):
        state = read_json(self.runtime.status_path)
        state.update(account="OTHER_ACCOUNT", last_buy_result={"status": "completed"},
                     last_buy_at=self.now.isoformat())
        self.runtime.__exit__(RuntimeError, None, None)
        write_json(self.runtime.status_path, state)
        self.runtime = self.make_runtime()
        self.assertNotIn("last_buy_result", self.runtime.state)

    def test_late_restart_completes_missed_1540_cache_once(self):
        original = self.runtime.run_data_job
        ready = [False]
        def prewarm(*args):
            ready[0] = True
            return {}
        self.runtime.worker = MagicMock(side_effect=prewarm)
        def cache_ready(now=None):
            return ready[0]
        def run_job(kind, slot, now):
            if kind != "prewarm":
                return False
            result = original(kind, slot, now)
            ready[0] = True
            return result
        with patch.object(self.runtime, "cache_ready", side_effect=cache_ready), \
             patch.object(self.runtime, "run_data_job", side_effect=run_job):
            callback = MagicMock()
            self.runtime.poll(callback)
            self.runtime.poll(callback)
        callback.assert_not_called()
        self.runtime.worker.assert_called_once()
        self.assertEqual(self.runtime.worker.call_args.args[0], "prewarm")
        row = self.runtime.store.get_job(self.runtime.key("prewarm", "15:40", self.now))
        self.assertEqual(row["status"], "completed")
        self.assertEqual(row["attempts"], 1)
        self.assertEqual(row["updated_at"], self.now.isoformat())

    def test_failure_report_does_not_mask_original_scheduler_error(self):
        def stop_after_wait(seconds):
            self.runtime.request_stop()
        with self.block_status(), patch("autobuy.locking.time.sleep"), \
             patch.object(self.runtime, "poll", side_effect=RuntimeError("原始调度错误")), \
             patch.object(self.runtime.stop_event, "wait", side_effect=stop_after_wait):
            self.runtime.serve(MagicMock())
        self.assertEqual(self.runtime.state["last_error"], "原始调度错误")
        self.assertTrue(self.runtime._status_write_failed)

    def test_manual_stop_remains_effective_during_status_outage(self):
        write_json(self.runtime.control_path, {"desired_running": False})
        with self.block_status(), patch("autobuy.locking.time.sleep"):
            with self.assertRaises(OSError):
                self.runtime.publish()
            with patch.object(self.runtime, "poll") as polling, \
                 patch.object(self.runtime.stop_event, "wait"):
                self.runtime.serve(MagicMock())
        polling.assert_not_called()
        self.assertTrue(self.runtime.stop_event.is_set())
        self.assertFalse(read_json(self.runtime.control_path)["desired_running"])
