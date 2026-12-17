"""收盘预热独立预算与重试状态回归；全部使用模拟账号和临时目录。"""
from datetime import datetime, timedelta
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

import config
from autobuy import worker
from autobuy.sector.config import AppConfig
from test import test_autobuy_console_20261211 as console_tests


class TestPrewarmBudget(unittest.TestCase):
    setUp = console_tests.TestConsoleRuntime.setUp
    ready_cache = console_tests.TestConsoleRuntime.ready_cache

    def run_prewarm(self, hour, minute):
        self.now = self.now.replace(hour=hour, minute=minute)
        with patch.object(config, "AUTOBUY_PREWARM_TIMEOUT_SECONDS", 600, create=True), \
             patch.object(self.runtime, "cache_ready", side_effect=[False, True]), \
             patch.object(self.runtime, "worker", return_value={}) as run:
            self.runtime.run_data_job("prewarm", "15:40", self.now)
        return run

    def test_after_close_prewarm_has_its_own_budget(self):
        run = self.run_prewarm(15, 40)
        run.assert_called_once_with("prewarm", self.now, 600)
        self.assertEqual(self.sector.scan.timeout_seconds, 300)

    def test_morning_prewarm_is_not_clamped_to_scan_timeout(self):
        run = self.run_prewarm(8, 50)
        run.assert_called_once_with("prewarm", self.now, 600)

    def test_intraday_prewarm_still_stops_at_1420(self):
        run = self.run_prewarm(14, 19)
        run.assert_called_once_with("prewarm", self.now, 60)

    def test_smaller_prewarm_budget_is_honored(self):
        self.now = self.now.replace(hour=13, minute=40)
        with patch.object(config, "AUTOBUY_PREWARM_TIMEOUT_SECONDS", 30, create=True), \
             patch.object(self.runtime, "cache_ready", side_effect=[False, True]), \
             patch.object(self.runtime, "worker", return_value={}) as run:
            self.runtime.run_data_job("prewarm", "13:40", self.now)
        run.assert_called_once_with("prewarm", self.now, 30)

    def test_scan_signal_budget_keeps_submission_reserve(self):
        self.runtime._context = {"signal_time": self.now.isoformat()}
        self.addCleanup(setattr, self.runtime, "_context", None)
        self.assertEqual(self.runtime.scan_budget(),
                         config.SECTOR_AUTOBUY_SIGNAL_MAX_AGE_SECONDS - config.AUTOBUY_SUBMIT_RESERVE_SECONDS)
        self.now += timedelta(seconds=30)
        self.assertEqual(self.runtime.scan_budget(),
                         config.SECTOR_AUTOBUY_SIGNAL_MAX_AGE_SECONDS - config.AUTOBUY_SUBMIT_RESERVE_SECONDS - 30)

    def test_direct_prewarm_worker_uses_independent_timeout(self):
        command = ("import json,pickle,sys; from pathlib import Path; "
                   "r=json.loads(Path(sys.argv[1]).read_text()); "
                   "Path(r['result']).write_bytes(pickle.dumps(r['timeout_seconds']))")
        self.runtime.worker_command = [sys.executable, "-c", command]
        with patch.object(config, "AUTOBUY_PREWARM_TIMEOUT_SECONDS", 600, create=True):
            self.assertEqual(self.runtime.worker("prewarm"), 600)
        self.assertIsNone(self.runtime._process)

    def test_real_worker_finishes_both_caches_beyond_scan_budget(self):
        self.now = self.now.replace(hour=16, minute=0)
        self.sector.scan.strategy_mode = "both"
        self.sector.scan.timeout_seconds = 0.2
        self.sector.chan_f6b.history_cache_path = str(self.root / "cache" / "chan.pkl")
        self.runtime.worker_command = [sys.executable, "-B",
            str(Path(__file__).with_name("prewarm_worker_fixture.py"))]
        with patch.object(config, "AUTOBUY_PREWARM_TIMEOUT_SECONDS", 10):
            result = self.runtime.worker("prewarm", self.now)
        self.assertEqual(len(result["parts"]), 2)
        self.assertTrue(self.runtime.cache_ready(self.now))
        self.assertTrue(all(part["valid_stocks"] == 2 for part in result["parts"].values()))
        self.assertIsNone(self.runtime._process)
        self.client.buy_sector.assert_not_called()


class TestPrewarmRetryStatus(unittest.TestCase):
    setUp = console_tests.TestConsoleRuntime.setUp
    ready_cache = console_tests.TestConsoleRuntime.ready_cache

    def failed_prewarm(self, slot="15:40", now=None, identity=None):
        stamp = now or self.now
        key = self.runtime.key("prewarm", slot, stamp)
        if identity:
            key = identity + key[len(self.runtime.identity):]
        self.runtime.store.claim_job(key, stamp.date().isoformat(), "prewarm", stamp.isoformat(), 3)
        self.runtime.store.finish_job(key, "retry_wait", stamp.isoformat(),
            {"status": "failed", "error": "模拟预热超时"}, (stamp + timedelta(seconds=15)).isoformat())
        return key

    def test_next_task_prefers_persisted_retry_with_seconds(self):
        self.now = self.now.replace(hour=15, minute=45, second=1)
        self.failed_prewarm()
        self.assertEqual(self.runtime.next_task(self.now), "12-11 15:45:16 缓存预热重试")

    def test_poll_keeps_retry_phase_and_does_not_start_early(self):
        self.now = self.now.replace(hour=15, minute=45, second=1)
        key = self.failed_prewarm()
        calendar_slot = str(self.now.date().toordinal() // config.AUTOBUY_CALENDAR_REFRESH_DAYS)
        calendar_key = self.runtime.key("calendar", calendar_slot, self.now)
        self.runtime.store.claim_job(calendar_key, self.now.date().isoformat(), "calendar", self.now.isoformat(), 3)
        self.runtime.store.finish_job(calendar_key, "completed", self.now.isoformat(), {})
        self.runtime._last_reconcile = time.monotonic()
        with patch.object(config, "ENABLE_DB_MAINTENANCE", False), \
             patch.object(self.runtime, "worker") as run:
            self.runtime.poll(MagicMock())
        run.assert_not_called()
        self.assertEqual(self.runtime.state["phase"], "retry_wait")
        self.assertEqual(self.runtime.state["next_retry_at"], "2026-12-11T15:45:16")
        self.assertEqual(self.runtime.store.get_job(key)["attempts"], 1)
        self.assertEqual(self.runtime.state["next_task"], "12-11 15:45:16 缓存预热重试")

    def test_completed_retry_disappears_from_next_task(self):
        self.now = self.now.replace(hour=15, minute=45)
        key = self.failed_prewarm()
        self.runtime.store.finish_job(key, "completed", self.now.isoformat(), {})
        self.assertNotIn("重试", self.runtime.next_task(self.now))

    def test_another_identity_and_previous_day_do_not_change_next_task(self):
        self.now = self.now.replace(hour=15, minute=45)
        self.failed_prewarm(identity="other-identity")
        self.failed_prewarm(now=self.now - timedelta(days=1))
        self.assertNotIn("重试", self.runtime.next_task(self.now))

    def test_exhausted_retry_is_not_advertised(self):
        self.now = self.now.replace(hour=15, minute=45)
        key = self.failed_prewarm()
        with self.runtime.store._lock:
            self.runtime.store.conn.execute("UPDATE autobuy_jobs SET attempts=? WHERE job_key=?",
                (config.AUTOBUY_PREWARM_MAX_ATTEMPTS, key))
            self.runtime.store.conn.commit()
        self.assertNotIn("重试", self.runtime.next_task(self.now))

    def test_morning_retry_after_cutoff_is_not_advertised(self):
        self.now = self.now.replace(hour=14, minute=19, second=59)
        self.failed_prewarm(slot="13:40")
        self.assertNotIn("重试", self.runtime.next_task(self.now))

    def test_manual_request_retry_is_visible(self):
        from autobuy.locking import write_json
        self.now = self.now.replace(hour=16, minute=0)
        write_json(self.runtime.prewarm_path, {"id": "active", "status": "retry_wait"})
        self.failed_prewarm(slot="manual:active")
        self.assertEqual(self.runtime.next_task(self.now), "12-11 16:00:15 缓存预热重试")

    def test_abandoned_manual_request_is_not_advertised(self):
        self.now = self.now.replace(hour=16, minute=0)
        self.failed_prewarm(slot="manual:abandoned")
        self.assertNotIn("重试", self.runtime.next_task(self.now))

    def test_disabled_automatic_prewarm_retry_is_not_advertised(self):
        self.now = self.now.replace(hour=16, minute=0)
        self.failed_prewarm()
        with patch.object(config, "AUTOBUY_ENABLE_AUTOMATIC_PREWARM", False):
            self.assertNotIn("重试", self.runtime.next_task(self.now))


class TestWorkerPrewarmBudget(unittest.TestCase):
    def invoke(self, kind, timeout):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            cfg = AppConfig()
            cfg.scan.strategy_mode = "both"
            cfg.scan.history_cache_path = str(base / "history.pkl")
            cfg.chan_f6b.history_cache_path = str(base / "chan.pkl")
            request = {"kind": kind, "now": datetime(2026, 12, 17, 15, 40).isoformat(),
                       "settings": cfg.as_dict(), "timeout_seconds": timeout,
                       "result": str(base / "result.pkl"), "progress": str(base / "progress.json")}
            path = base / "request.json"
            path.write_text(json.dumps(request), encoding="utf-8")
            budgets = []
            def provider(selected):
                budgets.append(selected.scan.timeout_seconds)
                value = MagicMock()
                value.prewarm_history_cache.return_value = {"ok": True}
                return value
            scanner = MagicMock()
            scanner.scanners = []
            scanner.run_scan.return_value = {"ok": True}
            with patch.object(sys, "argv", ["autobuy.worker", str(path)]), \
                 patch("autobuy.sector.provider.MootdxProvider", side_effect=provider), \
                 patch("autobuy.sector.chan.ChanProvider", side_effect=provider), \
                 patch("autobuy.sector.chan.create_scanner", return_value=scanner) as create:
                self.assertEqual(worker.main(), 0)
            self.assertTrue((base / "result.pkl").exists())
            return budgets, create.call_args

    def test_both_prewarm_providers_receive_full_parent_budget(self):
        budgets, _ = self.invoke("prewarm", 600)
        self.assertEqual(budgets, [600, 600])

    def test_short_prewarm_budget_reaches_both_providers(self):
        budgets, _ = self.invoke("prewarm", 60)
        self.assertEqual(budgets, [60, 60])

    def test_scan_budget_remains_bounded_by_scan_setting(self):
        _, call = self.invoke("scan", 600)
        self.assertEqual(call.args[0].scan.timeout_seconds, 300)

    def test_scan_short_parent_budget_still_wins(self):
        _, call = self.invoke("scan", 100)
        self.assertEqual(call.args[0].scan.timeout_seconds, 100)
