"""无人值守运行的跨日、故障恢复、资源边界和请求幂等测试。"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import hashlib
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import pickle
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, PropertyMock, patch

import config
from autobuy.config import AutoBuyConfig
from autobuy.locking import FileLock
from autobuy.runtime import AutoBuyRuntime, request_id, cache_signature, write_json, read_json
from autobuy.sector.config import AppConfig
from autobuy.store import AutoBuyStore


NOW = datetime(2026, 12, 10, 14, 30)


class TestUnattendedRuntime(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.now = NOW
        self.holidays = {datetime(2027, 1, 1).date()} | {
            datetime(2027, 2, day).date() for day in range(6, 15)}
        self.is_open = lambda value: value.weekday() < 5 and (
            value.date() if isinstance(value, datetime) else value) not in self.holidays
        self.cfg = AutoBuyConfig()
        self.cfg.strategy = "sector_pullback"
        self.cfg.simulation_mode = True
        self.cfg.api_token = "unit-secret-do-not-save"
        self.sector = AppConfig()
        self.sector.scan.history_cache_path = str(self.root / "cache" / "history.pkl")
        self.client = MagicMock()
        self.snapshot = {"account": "UNIT_A", "held": set(), "pending": set(),
                         "settings": {"isMonitoring": True, "allowBuy": True,
                                      "simulationMode": False}}
        self.client.get_sector_state.side_effect = lambda: self.snapshot
        controls = [
            patch.dict(os.environ, {"QMT_ACCOUNT_ID": ""}),
            patch.object(config, "is_market_hours", side_effect=lambda:
                         self.is_open(self.now) and 9 <= self.now.hour < 15),
            patch("autobuy.runtime.trade_calendar.is_trading_day",
                  side_effect=lambda value: self.is_open(value)),
            patch("autobuy.runtime.trade_calendar.is_trading_day_confident",
                  side_effect=lambda value: (self.is_open(value), True)),
            patch("autobuy.runtime.trade_calendar.previous_trading_day",
                  side_effect=self.previous_day)]
        for control in controls:
            control.start()
            self.addCleanup(control.stop)
        self.runtime = AutoBuyRuntime(self.cfg, self.sector, root=self.root,
            clock=lambda: self.now, client=self.client)
        self.runtime.__enter__()
        self.addCleanup(lambda: self.runtime.__exit__(None, None, None))
        self.ready_cache()

    def previous_day(self, value):
        value = value.date() if isinstance(value, datetime) else value
        value -= timedelta(days=1)
        while value.weekday() >= 5:
            value -= timedelta(days=1)
        return value

    def ready_cache(self):
        path = Path(self.sector.scan.history_cache_path)
        path.parent.mkdir(exist_ok=True)
        payload = pickle.dumps({})
        path.write_bytes(payload)
        write_json(str(path) + ".meta.json", {
            "schema_version": config.AUTOBUY_CACHE_SCHEMA_VERSION,
            "sha256": hashlib.sha256(payload).hexdigest(), "ready": True,
            "volume_unit": "shares", "asof": self.previous_day(self.now).isoformat(),
            "data_signature": cache_signature(self.sector)})

    def test_interrupted_scan_claim_can_retry_only_before_any_attempt(self):
        store = self.runtime.store
        args = ("UNIT_A", "2026-12-10", "14:30", False)
        self.assertTrue(store.claim_sector_run(*args))
        self.assertTrue(store.claim_sector_run(*args, retry=True))
        store.record_sector_attempt("UNIT_A", "600000", "2026-12-10", "14:30", False, "unknown", {})
        self.assertFalse(store.claim_sector_run(*args, retry=True))

    def test_environment_account_must_match_saved_profile(self):
        self.runtime.account = "UNIT_A"
        self.runtime.save_profile()
        with patch.dict(os.environ, {"QMT_ACCOUNT_ID": "UNIT_B"}):
            with self.assertRaises(ValueError):
                AutoBuyRuntime(self.cfg, self.sector, root=self.root)

    def test_expired_signal_is_rejected_before_persisting_submission(self):
        self.runtime.prepare_buy("daily-14:30")
        self.now += timedelta(seconds=config.SECTOR_AUTOBUY_SIGNAL_MAX_AGE_SECONDS + 1)
        with self.assertRaises(RuntimeError):
            self.runtime.before_submit("600000", "a" * 64)
        self.assertFalse(self.runtime._context["sent"])
        self.assertEqual(self.runtime.store.unresolved_attempts("UNIT_A"), [])

    def test_late_recovery_obeys_existing_manual_stop(self):
        self.runtime.__exit__(None, None, None)
        resumed = AutoBuyRuntime(self.cfg, self.sector, root=self.root,
                                client=self.client, recovering=True)
        with self.assertRaises(RuntimeError):
            resumed.__enter__()
        self.assertFalse(read_json(self.runtime.control_path)["desired_running"])

    def test_manual_stop_during_recovery_is_not_overwritten(self):
        self.runtime.__exit__(None, None, None)
        write_json(self.runtime.control_path, {"desired_running": True})
        resumed = AutoBuyRuntime(self.cfg, self.sector, root=self.root,
            client=self.client, clock=lambda: self.now, recovering=True)
        with patch.object(resumed, "save_profile", side_effect=lambda:
                          write_json(resumed.control_path, {"desired_running": False})):
            with resumed:
                self.assertFalse(read_json(resumed.control_path)["desired_running"])
                callback = MagicMock()
                resumed.poll(callback)
                self.assertTrue(resumed.stop_event.is_set())
                callback.assert_not_called()

    def test_manual_stop_is_checked_again_immediately_before_submit(self):
        self.runtime.prepare_buy("daily-14:30")
        write_json(self.runtime.control_path, {"desired_running": False})
        with self.assertRaises(RuntimeError):
            self.runtime.before_submit("600000", "b" * 64)
        self.assertFalse(self.runtime._context["sent"])

    def test_heartbeat_reads_progress_path_once_during_worker_cleanup(self):
        path = self.root / "progress.json"
        write_json(path, {"completed": 1, "updated_at": NOW.isoformat()})
        with patch.object(AutoBuyRuntime, "_worker_progress", new_callable=PropertyMock,
                          create=True) as progress, \
             patch.object(self.runtime._heartbeat_stop, "wait", side_effect=[False, True]):
            progress.side_effect = [path, None]
            self.runtime._heartbeat_loop()
            self.assertEqual(progress.call_count, 1)
        self.assertEqual(self.runtime.state["progress"]["completed"], 1)

    def test_single_instance_lock_is_enforced_in_application(self):
        with self.assertRaises(BlockingIOError):
            FileLock(self.root / "data" / ".autobuy.lock").acquire()

    def test_profile_never_saves_api_token(self):
        profile = (self.root / "data" / ".autobuy_profile.json").read_text(encoding="utf-8")
        self.assertNotIn("unit-secret-do-not-save", profile)
        self.assertNotIn("api_token", read_json(self.runtime.profile_path)["config"])

    def test_query_failure_can_retry_without_consuming_slot(self):
        self.snapshot = None
        self.assertIsNone(self.runtime.prepare_buy("daily-14:30"))
        self.snapshot = {"account": "UNIT_A", "held": set(), "pending": set(),
                         "settings": {"isMonitoring": True, "allowBuy": True, "simulationMode": False}}
        self.now += timedelta(seconds=16)
        self.assertIsNotNone(self.runtime.prepare_buy("daily-14:30"))
        self.runtime.finish_buy({"status": "completed", "bought": []})
        self.assertIsNone(self.runtime.prepare_buy("daily-14:30"))

    def test_partial_submission_is_never_replayed(self):
        self.runtime.prepare_buy("daily-14:30")
        rid = request_id("UNIT_A", "2026-12-10", "14:30", "sector_pullback", "600000", True)
        self.runtime.before_submit("600000", rid)
        self.runtime.finish_buy({"status": "failed"}, retry=True)
        self.now += timedelta(seconds=60)
        self.assertIsNone(self.runtime.prepare_buy("daily-14:30"))

    def test_account_change_is_blocked(self):
        self.runtime.prepare_buy("daily-14:30")
        self.runtime.finish_buy({"status": "failed"}, retry=True)
        self.snapshot["account"] = "UNIT_B"
        self.now += timedelta(seconds=16)
        self.assertIsNone(self.runtime.prepare_buy("daily-14:30"))
        self.assertEqual(self.runtime.state["status"], "account_mismatch")

    def test_corrupt_cache_is_not_ready(self):
        Path(self.sector.scan.history_cache_path).write_bytes(b"broken")
        self.assertFalse(self.runtime.cache_ready())
        self.assertIsNone(self.runtime.prepare_buy("daily-14:30"))
        self.assertEqual(self.runtime.state["status"], "cache_not_ready")

    def test_strategy_changes_do_not_invalidate_market_cache(self):
        self.sector.selection.top_n = 5
        self.assertTrue(self.runtime.cache_ready())
        self.sector.scan.kline_count += 1
        self.assertFalse(self.runtime.cache_ready())

    def test_low_disk_never_submits(self):
        with patch("autobuy.runtime.shutil.disk_usage",
                   return_value=SimpleNamespace(free=0)):
            self.assertIsNone(self.runtime.prepare_buy("daily-14:30"))
        self.client.buy_sector.assert_not_called()

    def test_worker_hard_timeout_reclaims_process(self):
        self.runtime.worker_command = [sys.executable, "-c", "import time; time.sleep(60)"]
        started = time.monotonic()
        with self.assertRaises(TimeoutError):
            self.runtime.worker("scan", timeout=0.3)
        self.assertLess(time.monotonic() - started, 6)
        self.assertIsNone(self.runtime._process)

    def test_worker_cleanup_retries_transient_windows_file_lock(self):
        real_cleanup = __import__("shutil").rmtree
        attempts = []
        def cleanup(path, *args, **kwargs):
            attempts.append(path)
            if len(attempts) == 1:
                raise PermissionError("临时共享占用")
            return real_cleanup(path, *args, **kwargs)
        command = ("import sys,json,pickle; r=json.load(open(sys.argv[1],encoding='utf-8')); "
                   "pickle.dump({'ok':True},open(r['result'],'wb'))")
        self.runtime.worker_command = [sys.executable, "-c", command]
        with patch("autobuy.runtime.shutil.rmtree", side_effect=cleanup):
            result = self.runtime.worker("scan", timeout=5)
        self.assertTrue(result["ok"])
        self.assertEqual(len(attempts), 2)
        self.assertIsNone(self.runtime._process)

    def test_worker_has_no_buy_token(self):
        command = (
            "import os,sys,json,pickle; r=json.load(open(sys.argv[1])); "
            "pickle.dump({'has_token':bool(os.environ.get('QMT_API_TOKEN'))},open(r['result'],'wb'))")
        self.runtime.worker_command = [sys.executable, "-c", command]
        with patch.dict(os.environ, {"QMT_API_TOKEN": "private-trading-token"}):
            result = self.runtime.worker("scan", timeout=5)
        self.assertFalse(result["has_token"])
        self.assertIsNone(self.runtime._process)

    def test_stop_prevents_new_worker(self):
        self.runtime.request_stop()
        with self.assertRaises(RuntimeError):
            self.runtime.worker("scan")
        self.assertIsNone(self.runtime._process)

    def test_unknown_reconciliation_requires_evidence(self):
        rid = request_id("UNIT_A", "2026-12-10", "14:30", "sector_pullback", "600000")
        self.runtime.account = "UNIT_A"
        self.runtime.store.record_sector_attempt("UNIT_A", "600000", "2026-12-10",
                                                "14:30", False, "unknown", {"request_id": rid})
        self.client.get_automatic_request.return_value = None
        self.runtime.reconcile()
        self.assertEqual(len(self.runtime.store.unresolved_attempts("UNIT_A")), 1)
        self.client.get_automatic_request.return_value = {"state": "submitted", "order_id": "901"}
        self.runtime.reconcile()
        self.assertEqual(self.runtime.store.unresolved_attempts("UNIT_A"), [])

    def test_reconcile_distinguishes_rejection_submission_and_confirmed_fill(self):
        self.runtime.account = 'UNIT_A'
        self.cfg.simulation_mode = False
        day = self.now.date().isoformat()
        for code, status in [('600000', 'unknown'), ('600001', 'submitted'), ('600002', 'submitted')]:
            self.runtime.store.record_sector_attempt('UNIT_A', code, day, '14:30', False,
                                                     status, {'request_id': code})
        self.runtime.store.record_sector_attempt('UNIT_B', '600003', day, '14:30', False, 'rejected', {})
        self.runtime.store.record_sector_attempt('UNIT_A', '600004', '2026-12-09', '14:30', False, 'rejected', {})
        receipts = {'600000': {'state': 'rejected'}, '600001': {'state': 'submitted'},
                    '600002': {'state': 'submitted', 'fill_state': 'filled'}}
        self.client.get_automatic_request.side_effect = receipts.get
        self.runtime.reconcile()
        self.assertEqual(self.runtime.state['unknown_count'], 0)
        self.assertEqual(self.runtime.state['rejected'], ['600000'])
        self.assertEqual(self.runtime.state['confirmed'], ['600002'])
        self.assertIsNone(self.runtime.prepare_buy('daily-14:30'))
        self.assertEqual(self.runtime.state['rejected'], ['600000'])
        self.assertEqual(self.runtime.state['last_result']['rejected'], ['600000'])
        self.assertEqual(set(self.runtime.state['submitted']), {'600001', '600002'})

    def test_90_day_clock_covers_weekends_and_restarts(self):
        completed = set()
        def job(kind, slot, now):
            key = self.runtime.key(kind, slot, now)
            if key in completed:
                return False
            completed.add(key)
            return True
        self.runtime.run_data_job = job
        self.runtime.cache_ready = lambda now=None: True
        successful = []
        def buy(trigger):
            if self.runtime.prepare_buy(trigger) is not None:
                successful.append(self.now.date())
                self.runtime.finish_buy({"status": "completed", "bought": []})
        start = NOW.date()
        for offset in range(90):
            day = start + timedelta(days=offset)
            for hour, minute in ((8, 50), (13, 40), (14, 30), (14, 31), (15, 40)):
                self.now = datetime.combine(day, datetime.min.time()).replace(hour=hour, minute=minute)
                for _ in range(4):
                    self.runtime.poll(buy)
            if offset % 13 == 0:
                self.runtime.__exit__(None, None, None)
                self.runtime = AutoBuyRuntime(self.cfg, self.sector, root=self.root,
                    clock=lambda: self.now, client=self.client)
                self.runtime.__enter__()
                self.runtime.run_data_job = job
                self.runtime.cache_ready = lambda now=None: True
        expected = [start + timedelta(days=i) for i in range(90)
                    if self.is_open(start + timedelta(days=i))]
        self.assertEqual(successful, expected)
        self.assertEqual(len(successful), len(set(successful)))

    def test_100_worker_results_leave_no_live_process(self):
        command = "import sys,json,pickle; r=json.load(open(sys.argv[1])); pickle.dump({},open(r['result'],'wb'))"
        self.runtime.worker_command = [sys.executable, "-c", command]
        before = len(__import__("threading").enumerate())
        for _ in range(100):
            self.runtime.worker("scan", timeout=5)
            self.assertIsNone(self.runtime._process)
        self.assertEqual(len(__import__("threading").enumerate()), before)

    def test_stopped_status_is_preserved(self):
        self.runtime.__exit__(None, None, None)
        state = read_json(self.runtime.status_path)
        self.assertEqual(state["phase"], "stopped")
        self.assertFalse(read_json(self.runtime.control_path)["desired_running"])


class TestAutomaticRequestLedger(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = str(Path(self.tmp.name) / "requests.db")
        from autobuy.sector import execution
        self.execution = execution
        for control in [
            patch.dict(os.environ, {"AUTOBUY_POSITION_UNIT": ""}),
            patch.object(config, "DB_PATH", self.db),
            patch.object(config, "ENABLE_AUTO_OPERATION", True),
            patch.object(config, "ENABLE_ALLOW_BUY", True),
            patch.object(config, "ENABLE_SIMULATION_MODE", True),
            patch.object(config, "is_trade_time", return_value=True),
            patch("autobuy.sector.execution.settlement_db.get_account_id", return_value="UNIT_A"),
            patch("autobuy.sector.execution.datetime", wraps=datetime)]:
            value = control.start()
            if hasattr(value, "now"):
                value.now.return_value = NOW
            self.addCleanup(control.stop)
        self.pm = SimpleNamespace(get_position=lambda code: None,
                                  validate_trading_signal=lambda *args, **kwargs: (True, "passed", ""))
        self.executor = SimpleNamespace(
            data_manager=SimpleNamespace(get_latest_data=lambda code: {"lastPrice": 10.0}),
            position_manager=SimpleNamespace(qmt_trader=None),
            buy_stock=MagicMock(return_value=901),
            _has_recent_unknown_order_submission=lambda *args: False)
        self.rid = request_id("UNIT_A", "2026-12-10", "daily-14:30", "candidate_pool", "600000", True)
        self.body = {"automatic_source": "candidate_pool", "account_id": "UNIT_A",
                     "signal_time": NOW.isoformat(), "request_id": self.rid, "simulation_mode": True}

    def test_duplicate_request_only_submits_once(self):
        first = self.execution.execute_sector_buy("600000", self.body, self.pm, self.executor)
        second = self.execution.execute_sector_buy("600000", self.body, self.pm, self.executor)
        self.assertEqual(str(first), str(second))
        self.executor.buy_stock.assert_called_once()
        self.assertEqual(self.executor.buy_stock.call_args.kwargs["request_id"], self.rid)

    def test_independent_amount_applies_to_both_automatic_sources(self):
        with patch.dict(os.environ, {"AUTOBUY_POSITION_UNIT": "7500"}):
            for source in ("candidate_pool", "sector_pullback"):
                body = dict(self.body, automatic_source=source, amount=99999,
                            request_id=request_id("UNIT_A", "2026-12-10", "14:30",
                                                  source, "600000", True))
                self.assertEqual(self.execution.execute_sector_buy(
                    "600000", body, self.pm, self.executor), 901)
        self.assertEqual(self.executor.buy_stock.call_count, 2)
        for call in self.executor.buy_stock.call_args_list:
            self.assertEqual(call.kwargs["amount"], 7500)

    def test_blank_amount_reads_current_main_quota_at_submission(self):
        with patch.dict(os.environ, {"AUTOBUY_POSITION_UNIT": ""}):
            for code, amount in (("600000", 6000), ("600001", 9000)):
                body = dict(self.body, request_id=request_id(
                    "UNIT_A", "2026-12-10", "14:30", "candidate_pool", code, True))
                with patch.object(config, "POSITION_UNIT", amount):
                    self.assertEqual(self.execution.execute_sector_buy(
                        code, body, self.pm, self.executor), 901)
        self.assertEqual([call.kwargs["amount"] for call in
                          self.executor.buy_stock.call_args_list], [6000, 9000])

    def test_invalid_amount_does_not_claim_or_submit_request(self):
        from autobuy.request_ledger import read_request
        for raw in ("0", "-1", "nan", "inf", "wrong"):
            with self.subTest(raw=raw), patch.dict(
                    os.environ, {"AUTOBUY_POSITION_UNIT": raw}):
                self.assertIsNone(self.execution.execute_sector_buy(
                    "600000", self.body, self.pm, self.executor))
                self.assertIsNone(read_request(self.rid))
        self.executor.buy_stock.assert_not_called()

    def test_amount_change_does_not_resubmit_previous_request(self):
        with patch.dict(os.environ, {"AUTOBUY_POSITION_UNIT": "8000"}):
            first = self.execution.execute_sector_buy(
                "600000", self.body, self.pm, self.executor)
        with patch.dict(os.environ, {"AUTOBUY_POSITION_UNIT": "16000"}):
            second = self.execution.execute_sector_buy(
                "600000", self.body, self.pm, self.executor)
        self.assertEqual(str(first), str(second))
        self.executor.buy_stock.assert_called_once()
        self.assertEqual(self.executor.buy_stock.call_args.kwargs["amount"], 8000)

    def test_unknown_request_never_retries_broker(self):
        from autobuy.request_ledger import read_request
        self.executor.buy_stock.return_value = None
        self.executor._has_recent_unknown_order_submission = lambda *args: True
        self.execution.execute_sector_buy("600000", self.body, self.pm, self.executor)
        self.execution.execute_sector_buy("600000", self.body, self.pm, self.executor)
        self.assertEqual(read_request(self.rid)["state"], "unknown")
        self.executor.buy_stock.assert_called_once()

    def test_global_switch_blocks_candidate_strategy(self):
        with patch.object(config, "ENABLE_AUTO_OPERATION", False):
            self.assertIsNone(self.execution.execute_sector_buy(
                "600000", self.body, self.pm, self.executor))
        self.executor.buy_stock.assert_not_called()

    def test_cross_mode_receipt_is_not_reused(self):
        self.execution.execute_sector_buy("600000", self.body, self.pm, self.executor)
        with patch.object(config, "ENABLE_SIMULATION_MODE", False):
            self.assertIsNone(self.execution.execute_sector_buy(
                "600000", self.body, self.pm, self.executor))
        self.executor.buy_stock.assert_called_once()

    def test_request_id_normalizes_code_and_separates_modes(self):
        self.assertEqual(request_id("a", "d", "s", "k", "600000.SH"),
                         request_id("a", "d", "s", "k", "sh.600000"))
        self.assertNotEqual(request_id("a", "d", "s", "k", "600000", False),
                            request_id("a", "d", "s", "k", "600000", True))


class TestUnattendedMaintenance(unittest.TestCase):
    def test_new_tables_keep_real_and_unknown_records(self):
        from maintenance import cleanup_autobuy_db
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "autobuy.db")
            store = AutoBuyStore(path)
            try:
                store.init_runtime_tables()
                for code, simulation, state in (("600001", False, "submitted"),
                    ("600002", False, "unknown"), ("600003", False, "rejected"),
                    ("600004", True, "simulated")):
                    store.record_sector_attempt("a", code, "2020-01-01", "14:30",
                                                simulation, state, {})
                result = cleanup_autobuy_db(path, now=NOW)
                self.assertEqual(result["sector_attempts"], 2)
                self.assertEqual(store.recent_sector_codes("a", "2026-12-10", -1),
                                 {"600001", "600002"})
            finally:
                store.close()

    def test_scheduled_cleanup_backs_up_and_runs_once(self):
        from maintenance import cleanup_autobuy_db
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "autobuy.db")
            store = AutoBuyStore(path)
            try:
                store.init_runtime_tables()
                with patch.object(config, "is_market_hours", return_value=False):
                    first = cleanup_autobuy_db(path, now=NOW, scheduled=True)
                    second = cleanup_autobuy_db(path, now=NOW, scheduled=True)
                self.assertTrue(Path(first["backup_path"]).is_file())
                self.assertEqual(second["skipped"], "already_done")
            finally:
                store.close()

    def test_backup_failure_preserves_online_records(self):
        from maintenance import cleanup_autobuy_db
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "autobuy.db")
            store = AutoBuyStore(path)
            try:
                store.record_decision("2020-01-01", "600000", True, {})
                with patch.object(config, "is_market_hours", return_value=False), \
                     patch("runtime_retention.create_regression_backup", side_effect=OSError("故障注入")):
                    with self.assertRaises(OSError):
                        cleanup_autobuy_db(path, now=NOW, scheduled=True)
                self.assertEqual(store.conn.execute("SELECT count(*) FROM decision_log").fetchone()[0], 1)
            finally:
                store.close()


class TestUnattendedLogging(unittest.TestCase):
    def test_one_writer_and_bounded_windows_rollover(self):
        import autobuy.config as cfg
        parent = logging.getLogger("autobuy")
        original = list(parent.handlers)
        original_flag = getattr(parent, "_autobuy_configured", False)
        for handler in original:
            parent.removeHandler(handler)
        parent._autobuy_configured = False
        try:
            with tempfile.TemporaryDirectory() as directory, \
                 patch.object(cfg, "LOG_PATH", str(Path(directory) / "autobuy.log")), \
                 patch.object(config, "AUTOBUY_LOG_MAX_BYTES", 512), \
                 patch.object(config, "AUTOBUY_LOG_BACKUP_COUNT", 2):
                a = cfg.get_autobuy_logger("autobuy.test.a")
                b = cfg.get_autobuy_logger("autobuy.test.b")
                self.assertEqual(len([h for h in parent.handlers if isinstance(h, RotatingFileHandler)]), 1)
                self.assertFalse(a.handlers)
                self.assertFalse(b.handlers)
                for index in range(100):
                    (a if index % 2 else b).info("日志轮转故障验证 %s %s", index, "x" * 80)
                for handler in list(parent.handlers):
                    parent.removeHandler(handler)
                    handler.close()
                paths = list(Path(directory).glob("autobuy.log*"))
                self.assertLessEqual(len(paths), 3)
                self.assertLessEqual(sum(p.stat().st_size for p in paths), 3 * 800)
        finally:
            for handler in list(parent.handlers):
                parent.removeHandler(handler)
                handler.close()
            for handler in original:
                parent.addHandler(handler)
            parent._autobuy_configured = original_flag

class TestUnattendedRecovery(unittest.TestCase):
    def setUp(self):
        from autobuy import supervisor
        self.module = supervisor
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.data = self.root / "data"
        write_json(self.data / ".autobuy_control.json", {"desired_running": True})
        write_json(self.data / ".autobuy_profile.json", {
            "account": "UNIT_A", "simulation_mode": True, "config": {"strategy": "sector_pullback"}})
        write_json(self.data / ".autobuy_status.json", {
            "pid": 999999, "process_token": "old", "heartbeat_at": NOW.isoformat()})

    def test_manual_stop_never_restarts(self):
        write_json(self.data / ".autobuy_control.json", {"desired_running": False})
        with patch.object(self.module.subprocess, "Popen") as spawn:
            self.assertIn("人工停止", self.module.recover(self.root, NOW))
        spawn.assert_not_called()

    def test_pid_reuse_never_kills_unrelated_process(self):
        with patch.object(self.module, "process_token", return_value="new"), \
             patch.object(self.module, "terminate_owned") as terminate, \
             patch.object(self.module.subprocess, "Popen") as spawn:
            self.module.recover(self.root, NOW)
        terminate.assert_not_called()
        self.assertIn("--resume-profile", spawn.call_args.args[0])

    def test_restart_rate_is_bounded(self):
        with patch.object(self.module, "process_token", return_value=None), \
             patch.object(self.module.subprocess, "Popen") as spawn:
            for _ in range(config.AUTOBUY_RECOVERY_MAX_STARTS + 2):
                self.module.recover(self.root, NOW)
        self.assertEqual(spawn.call_count, config.AUTOBUY_RECOVERY_MAX_STARTS)
        self.assertEqual(read_json(self.data / ".autobuy_status.json")["status"], "recovery_blocked")

    def test_phase_timeout_is_detected_even_with_fresh_heartbeat(self):
        write_json(self.data / ".autobuy_status.json", {
            "pid": 999999, "process_token": "old", "heartbeat_at": NOW.isoformat(),
            "deadline_at": (NOW - timedelta(seconds=1)).isoformat()})
        with patch.object(self.module, "owned_process", side_effect=lambda st: st.get("pid") == 999999), \
             patch.object(self.module, "terminate_owned") as terminate, \
             patch.object(self.module.subprocess, "Popen"):
            self.module.recover(self.root, NOW)
        terminate.assert_called_once()

    def test_current_process_birth_token_is_stable(self):
        from autobuy.locking import process_token
        self.assertTrue(process_token(os.getpid()))
        self.assertEqual(process_token(os.getpid()), process_token(os.getpid()))
        self.assertIsNone(process_token(-1))

    def test_stop_preserves_status_and_does_not_kill_unverified_pid(self):
        with patch.object(self.module, "process_token", return_value="another"), \
             patch.object(self.module.subprocess, "run") as kill:
            self.module.stop(self.root, timeout=0)
        kill.assert_not_called()
        self.assertFalse(read_json(self.data / ".autobuy_control.json")["desired_running"])
        self.assertEqual(read_json(self.data / ".autobuy_status.json")["phase"], "stopped")

    def test_task_xml_is_valid_without_registering_real_task(self):
        captured = []
        def run(command, **kwargs):
            if "/Create" in command:
                import xml.etree.ElementTree as ET
                path = command[command.index("/XML") + 1]
                tree = ET.parse(path)
                texts = [node.text for node in tree.iter() if node.text]
                self.assertIn("PT1M", texts)
                self.assertIn("InteractiveToken", texts)
                self.assertTrue(any("autobuy-recover" in value for value in texts))
                self.assertFalse(any("unit-secret" in value for value in texts))
            captured.append(command)
            return SimpleNamespace(returncode=0, stderr="", stdout="")
        with patch.object(self.module.subprocess, "run", side_effect=run):
            self.module.configure_task(self.root, True)
            self.module.configure_task(self.root, False)
        self.assertEqual(len(captured), 2)
        self.assertIn("/Delete", captured[1])


class TestUnattendedCache(unittest.TestCase):
    def setUp(self):
        from autobuy.sector.provider import MootdxProvider
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = AppConfig()
        self.cfg.scan.history_cache_path = str(Path(self.tmp.name) / "history.pkl")
        self.provider = MootdxProvider(self.cfg)
        self.addCleanup(self.provider.close)

    def save(self, value):
        import pandas as pd
        self.provider._history_cache = {"600000": pd.DataFrame({"close": [value]})}
        self.provider._cache_dirty = True
        self.provider.save_history_cache()

    def test_corrupt_current_cache_falls_back_to_verified_previous(self):
        from autobuy.sector.provider import MootdxProvider
        self.provider._cache_context = {"ready": True}
        self.save(1)
        self.provider._cache_context = None
        self.save(2)
        self.save(3)
        Path(self.cfg.scan.history_cache_path).write_bytes(b"broken")
        other = MootdxProvider(self.cfg)
        other.load_history_cache()
        self.assertEqual(other._history_cache["600000"]["close"].iloc[0], 1)
        other.close()

    def test_broken_metadata_can_be_repaired_by_next_checkpoint(self):
        self.save(1)
        Path(self.cfg.scan.history_cache_path + ".meta.json").write_text("{broken")
        self.save(2)
        payload = Path(self.cfg.scan.history_cache_path).read_bytes()
        metadata = read_json(self.cfg.scan.history_cache_path + ".meta.json")
        self.assertEqual(metadata["sha256"], hashlib.sha256(payload).hexdigest())
        self.assertFalse(metadata["ready"])

    def test_bounded_submission_never_queues_entire_universe(self):
        import threading
        gate = threading.Event()
        submitted = []
        class Pool:
            def __init__(self):
                self.pool = ThreadPoolExecutor(max_workers=2)
            def submit(self, fn, item):
                submitted.append(item)
                return self.pool.submit(fn, item)
        pool = Pool()
        iterator = self.provider._bounded(pool, lambda value: (gate.wait(2), value), range(5000))
        thread = threading.Thread(target=lambda: next(iterator))
        thread.start()
        try:
            deadline = time.monotonic() + 1
            while not submitted and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertLessEqual(len(submitted), self.cfg.scan.max_workers * config.AUTOBUY_INFLIGHT_FACTOR)
        finally:
            gate.set()
            thread.join(3)
            iterator.close()
            pool.pool.shutdown(wait=True)

    def test_100_collections_keep_threads_and_memory_bounded(self):
        import gc
        import threading
        import tracemalloc
        import pandas as pd
        from test.test_sector_formula_samples import _make_pullback_df
        frame = _make_pullback_df()
        frame["date"] = pd.bdate_range(end="2026-12-09", periods=len(frame)).strftime("%Y-%m-%d")
        self.provider._history_cache_loaded = True
        self.provider.fetch_stock_daily = lambda *args, **kwargs: frame.copy()
        names = {"600000": "测试"}
        before_threads = len(threading.enumerate())
        tracemalloc.start()
        try:
            for _ in range(5):
                self.provider.fetch_stocks_daily_fast(names, "2026-12-09", NOW, False)
            gc.collect()
            start = tracemalloc.get_traced_memory()[0]
            for _ in range(100):
                self.provider.fetch_stocks_daily_fast(names, "2026-12-09", NOW, False)
            gc.collect()
            growth = tracemalloc.get_traced_memory()[0] - start
            self.assertLess(growth, 8 * 1024 * 1024)
            self.assertEqual(len(threading.enumerate()), before_threads)
            print("100 次行情采集：Python 分配增长=%s 字节，线程增量=0" % growth)
        finally:
            tracemalloc.stop()

    def test_market_cache_budget_only_removes_rebuildable_database(self):
        import sqlite3
        from maintenance import cleanup_autobuy_market_cache
        target = Path(self.tmp.name) / "autobuy_market.db"
        conn = sqlite3.connect(str(target))
        conn.execute("CREATE TABLE bars(value)")
        conn.commit()
        conn.close()
        with patch.object(config, "AUTOBUY_MARKET_CACHE_MAX_BYTES", 1):
            self.assertTrue(cleanup_autobuy_market_cache(target)["removed"])
        self.assertFalse(target.exists())
        with self.assertRaises(ValueError):
            cleanup_autobuy_market_cache(Path(self.tmp.name) / "positions.db")

class TestAtomicRuntimeFiles(unittest.TestCase):
    def test_windows_sharing_error_retries_and_preserves_complete_json(self):
        import autobuy.locking as module
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "progress.json"
            write_json(path, {"completed": 1})
            replace = module.os.replace
            attempts = []
            def transient(source, target):
                attempts.append(source)
                if len(attempts) <= 2:
                    error = PermissionError("文件占用故障注入")
                    error.winerror = 5
                    raise error
                return replace(source, target)
            with patch.object(module.os, "replace", side_effect=transient), \
                 patch.object(module.time, "sleep"):
                write_json(path, {"completed": 2})
            self.assertEqual(read_json(path), {"completed": 2})
            self.assertEqual(len(attempts), 3)
            self.assertEqual(list(Path(directory).glob("*.tmp")), [])

    def test_persistent_sharing_failure_preserves_old_file_and_cleans_temporary(self):
        import autobuy.locking as module
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "progress.json"
            write_json(path, {"completed": 1})
            error = PermissionError("持续占用故障注入")
            error.winerror = 32
            with patch.object(module.os, "replace", side_effect=error) as replace, \
                 patch.object(module.time, "sleep"):
                with self.assertRaises(PermissionError):
                    write_json(path, {"completed": 2})
            self.assertEqual(read_json(path), {"completed": 1})
            self.assertEqual(replace.call_count, len(config.AUTOBUY_ATOMIC_RETRY_SECONDS) + 1)
            self.assertEqual(list(Path(directory).glob("*.tmp")), [])
