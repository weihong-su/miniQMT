"""尾盘日志降噪、错误传递、扫描诊断与任务恢复回归。"""
from datetime import timedelta
import json
import logging
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import config
import test.test_autobuy_console_20261211 as console_tests
from autobuy.locking import read_json
from autobuy.runtime import AutoBuyRuntime
from autobuy.sector.config import AppConfig


class TestAuditRuntime(unittest.TestCase):
    setUp = console_tests.TestConsoleRuntime.setUp
    ready_cache = console_tests.TestConsoleRuntime.ready_cache

    def test_repeated_progress_is_bounded_but_stage_and_completion_are_kept(self):
        with patch("autobuy.runtime.time.monotonic", return_value=100), \
             self.assertLogs("autobuy.runtime", level="INFO") as output:
            self.runtime.log_progress({"phase": "stocks", "completed": 1, "total": 100})
            for value in range(2, 100):
                self.runtime.log_progress({"phase": "stocks", "completed": value, "total": 100})
            self.runtime.log_progress({"phase": "stocks", "completed": 100, "total": 100})
            self.runtime.log_progress({"phase": "stocks", "completed": 100, "total": 100})
        self.assertEqual(len(output.output), 2)
        self.assertIn("100/100", output.output[-1])

    def test_dependency_failure_is_warning_and_recovery_is_reported_once(self):
        with self.assertLogs("autobuy.runtime", level="INFO") as output:
            self.runtime.publish(dependency="backend_incompatible")
            self.runtime.publish(dependency="backend_incompatible")
            self.runtime.publish(dependency="ready")
        failures = [line for line in output.output if "WARNING" in line and "重启" in line]
        self.assertEqual(len(failures), 1)
        self.assertTrue(any("恢复" in line for line in output.output))

    def test_idle_status_writes_heartbeat_without_printing_every_30_seconds(self):
        with patch("autobuy.runtime.time.monotonic", return_value=100):
            self.assertTrue(self.runtime.log_heartbeat())
        with patch("autobuy.runtime.time.monotonic", return_value=131), \
             patch("autobuy.runtime.logger.info") as info:
            self.assertFalse(self.runtime.log_heartbeat())
        info.assert_not_called()

    def test_partial_worker_warning_survives_successful_exit(self):
        command = (
            "import json,pickle,sys; from pathlib import Path; "
            "r=json.loads(Path(sys.argv[1]).read_text()); "
            "Path(r['issues']).write_text(json.dumps({'issues':[{'level':'WARNING',"
            "'message':'板块取数缺失 3 只','count':3}]})); "
            "Path(r['result']).write_bytes(pickle.dumps({}))")
        self.runtime.worker_command = [sys.executable, "-c", command]
        with self.assertLogs("autobuy.runtime", level="WARNING") as output:
            self.runtime.worker("prewarm", timeout=5)
        self.assertTrue(any("板块取数缺失" in line for line in output.output))
        self.assertTrue(self.runtime.state["worker_issues"])
        self.assertIsNone(self.runtime._process)

    def test_task_completion_has_retry_action_and_keeps_issue(self):
        key = self.runtime.key("prewarm", "unit", self.now)
        self.runtime.store.claim_job(key, self.now.date().isoformat(), "prewarm", self.now.isoformat(), 3)
        with self.assertLogs("autobuy.runtime", level="WARNING") as output:
            self.runtime._finish(key, {"status": "failed", "error": "行情节点故障"}, retry=True)
        self.assertTrue(any("重试" in line and "行情节点故障" in line for line in output.output))

    def test_broken_after_stop_task_can_recover_from_stale_running_claim(self):
        request = {"id": "unit-resume", "status": "running"}
        from autobuy.locking import write_json
        write_json(self.runtime.prewarm_path, request)
        self.runtime.poll(MagicMock())
        self.assertEqual(read_json(self.runtime.prewarm_path)["status"], "completed")

    def test_stalled_task_warns_once_then_reports_progress_recovery(self):
        self.runtime._process = object()
        self.runtime._last_progress_at = 100
        with patch("autobuy.runtime.time.monotonic", return_value=170), \
             self.assertLogs("autobuy.runtime", level="WARNING") as output:
            self.runtime.log_heartbeat()
            self.runtime.log_heartbeat()
        self.assertEqual(len(output.output), 1)
        with patch("autobuy.runtime.time.monotonic", return_value=171), \
             self.assertLogs("autobuy.runtime", level="INFO") as output:
            self.runtime.log_progress({"phase": "stocks", "completed": 2, "total": 3})
        self.assertTrue(any("恢复" in line for line in output.output))
        self.runtime._process = None

    def test_fatal_child_exit_keeps_sanitized_error_tail(self):
        self.runtime.worker_command = [sys.executable, "-c",
            "import sys; print('native failure unit-private-secret',flush=True); sys.exit(6)"]
        with patch.dict(__import__("os").environ, {"UNIT_SECRET": "unit-private-secret"}):
            with self.assertRaisesRegex(RuntimeError, "退出码 6.*native failure") as error:
                self.runtime.worker("scan", timeout=5)
        self.assertNotIn("unit-private-secret", str(error.exception))
        self.assertIsNone(self.runtime._process)

    def test_completed_task_clears_old_scheduler_error(self):
        self.runtime.state["last_error"] = "旧调度故障"
        key = self.runtime.key("calendar", "unit", self.now)
        self.runtime.store.claim_job(key, self.now.date().isoformat(), "calendar", self.now.isoformat(), 3)
        self.runtime._finish(key, {"status": "completed"})
        self.assertIsNone(self.runtime.state["last_error"])

    def test_selection_result_includes_reason_and_gate_details(self):
        import test.test_sector_autobuy as sector_tests
        fixture = sector_tests.TestSectorPipeline()
        fixture.setUp()
        try:
            fixture.report.stock_candidates = []
            result = fixture.app().run("unit")
            self.assertEqual(result["status"], "completed")
            self.assertEqual(result["empty_reason"], "no_formula_match")
            self.assertIn("market_gate", result)
        finally:
            fixture.doCleanups()


class TestGateFreshness(unittest.TestCase):
    def test_expected_date_does_not_relabel_stale_benchmark_as_today(self):
        import pandas as pd
        from autobuy.sector.scanner import evaluate_market_gate
        stale = pd.DataFrame({"date": ["2026-12-10"] * 40, "close": list(range(40, 80))})
        result = evaluate_market_gate({"000001": stale}, expected_trade_date="2026-12-11")
        self.assertEqual(result.latest_trade_date, "2026-12-10")
        self.assertFalse(result.passed)

    def test_yesterday_index_cannot_open_today_gate(self):
        import pandas as pd
        from autobuy.sector.scanner import evaluate_market_gate
        today = pd.DataFrame({"date": ["2026-12-11"] * 40,
                              "close": list(range(80, 40, -1))})
        stale = pd.DataFrame({"date": ["2026-12-10"] * 40,
                              "close": list(range(40, 80))})
        result = evaluate_market_gate({"000001": today, "399001": stale}, "miniqmt_ma5")
        self.assertFalse(result.passed)
        self.assertIn("399001", result.details["data_issues"])


class TestWorkerIssueCapture(unittest.TestCase):
    def test_propagated_record_is_counted_once(self):
        from autobuy.worker import WorkerIssueHandler
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "issues.json"
            handler = WorkerIssueHandler(path)
            record = logging.LogRecord("autobuy.provider", logging.WARNING, "", 1, "取数不完整", (), None)
            handler.emit(record)
            handler.emit(record)
            self.assertEqual(read_json(path)["issues"][0]["count"], 1)

    def test_warnings_are_bounded_counted_and_secret_is_redacted(self):
        from autobuy.worker import WorkerIssueHandler
        with tempfile.TemporaryDirectory() as directory, \
             patch.dict(__import__("os").environ, {"TUSHARE_TOKEN": "unit-private-secret"}):
            path = Path(directory) / "issues.json"
            handler = WorkerIssueHandler(path)
            for _ in range(3):
                handler.emit(logging.LogRecord("autobuy.provider", logging.WARNING, "", 1,
                    "网络错误 unit-private-secret", (), None))
            data = read_json(path)
        self.assertEqual(data["issues"][0]["count"], 3)
        self.assertNotIn("unit-private-secret", json.dumps(data))



class TestCompactLogging(unittest.TestCase):
    """验证降噪后状态变化、任务完成和故障诊断仍可见。"""

    setUp = console_tests.TestConsoleRuntime.setUp
    ready_cache = console_tests.TestConsoleRuntime.ready_cache

    def test_idle_changes_are_visible_before_periodic_interval(self):
        with patch.object(config, "AUTOBUY_IDLE_LOG_SECONDS", 1800), \
             patch("autobuy.runtime.time.monotonic", return_value=100), \
             self.assertLogs("autobuy.runtime", level="INFO") as output:
            self.runtime.log_heartbeat()
            for values in (
                {"next_task": "12-21 08:50 缓存检查"},
                {"cache": {"asof": "2026-12-18", "ready": True}},
                {"cache": {"asof": "2026-12-18", "ready": False}},
                {"dependency": "account_stale"},
            ):
                self.runtime.publish(**values)
                self.assertTrue(self.runtime.log_heartbeat())
        waits = [line for line in output.output if "服务等待" in line]
        self.assertEqual(len(waits), 5)
        self.assertIn("未就绪", waits[-1])
        self.assertIn("WARNING", waits[-1])

    def test_quiet_idle_keeps_status_fresh_and_periodic_summary(self):
        with patch.object(config, "AUTOBUY_IDLE_LOG_SECONDS", 1800), \
             self.assertLogs("autobuy.runtime", level="INFO") as output:
            with patch("autobuy.runtime.time.monotonic", return_value=100):
                self.assertTrue(self.runtime.log_heartbeat())
            before = read_json(self.runtime.status_path)["heartbeat_at"]
            self.now += timedelta(seconds=31)
            self.runtime.publish()
            with patch("autobuy.runtime.time.monotonic", return_value=131):
                self.assertFalse(self.runtime.log_heartbeat())
            self.assertNotEqual(read_json(self.runtime.status_path)["heartbeat_at"], before)
            with patch("autobuy.runtime.time.monotonic", return_value=1899):
                self.assertFalse(self.runtime.log_heartbeat())
            with patch("autobuy.runtime.time.monotonic", return_value=1900):
                self.assertTrue(self.runtime.log_heartbeat())
        self.assertEqual(len(output.output), 2)

    def test_parallel_strategies_cannot_bypass_progress_throttle(self):
        with patch.object(config, "AUTOBUY_PROGRESS_LOG_SECONDS", 60), \
             patch("autobuy.runtime.time.monotonic", return_value=100), \
             self.assertLogs("autobuy.runtime", level="INFO") as output:
            for completed in range(1, 26):
                for strategy in ("尾盘板块共振", "缠论"):
                    self.runtime.log_progress(dict(
                        phase="stocks", completed=completed, total=100, strategy=strategy))
            for _ in range(2):
                for strategy in ("尾盘板块共振", "缠论"):
                    self.runtime.log_progress(dict(
                        phase="stocks", completed=100, total=100, strategy=strategy))
        self.assertEqual(len(output.output), 4)
        for strategy in ("尾盘板块共振", "缠论"):
            rows = [line for line in output.output if strategy in line]
            self.assertEqual(len(rows), 2)
            self.assertIn("100/100", rows[-1])

    def test_waiting_phase_still_persists_without_extra_info_line(self):
        with self.assertLogs("autobuy.runtime", level="INFO") as output:
            self.runtime.publish(phase="scanning")
            self.runtime.publish(phase="waiting")
        self.assertEqual(read_json(self.runtime.status_path)["phase"], "waiting")
        self.assertEqual(len(output.output), 1)
        self.assertIn("行情扫描", output.output[0])

    def test_suppressed_progress_still_prevents_false_stall_warning(self):
        with patch.object(config, "AUTOBUY_PROGRESS_LOG_SECONDS", 60), \
             patch.object(config, "AUTOBUY_STALL_WARNING_SECONDS", 60):
            with patch("autobuy.runtime.time.monotonic", return_value=100):
                self.runtime.log_progress(dict(phase="stocks", completed=1, total=100))
            with patch("autobuy.runtime.time.monotonic", return_value=150):
                self.assertFalse(self.runtime.log_progress(
                    dict(phase="stocks", completed=2, total=100)))
            self.runtime._process = object()
            try:
                with self.assertLogs("autobuy.runtime", level="WARNING") as output:
                    with patch("autobuy.runtime.time.monotonic", return_value=200):
                        self.runtime.log_heartbeat()
                    with patch("autobuy.runtime.time.monotonic", return_value=211):
                        self.runtime.log_heartbeat()
                        self.runtime.log_heartbeat()
                self.assertEqual(len(output.output), 1)
                with patch("autobuy.runtime.time.monotonic", return_value=212), \
                     self.assertLogs("autobuy.runtime", level="INFO") as output:
                    self.runtime.log_progress(dict(phase="stocks", completed=3, total=100))
                self.assertTrue(any("已恢复" in line for line in output.output))
            finally:
                self.runtime._process = None

    def test_next_worker_keeps_first_progress_for_same_strategy_and_phase(self):
        command = (
            "import json,pickle,sys; from pathlib import Path; "
            "r=json.loads(Path(sys.argv[1]).read_text()); "
            "Path(r['progress']).write_text(json.dumps({'phase':'stocks','completed':1,"
            "'total':2,'strategy':'chan'})); "
            "Path(r['result']).write_bytes(pickle.dumps({}))")
        self.runtime.worker_command = [sys.executable, "-c", command]
        with self.assertLogs("autobuy.runtime", level="INFO") as output:
            self.runtime.worker("prewarm", timeout=5)
            self.runtime.worker("prewarm", timeout=5)
        progress = [line for line in output.output if "行情进度:" in line]
        self.assertEqual(len(progress), 2)

    def test_selection_summary_keeps_both_parts_without_repeated_totals(self):
        result = {"status": "completed", "checked": 100, "candidates": 1, "passed": 1,
                  "bought": ["000001.SZ"], "market_gate": {"passed": True},
                  "provider_stats": {"strategy": "both", "analysis": {"formula_miss": 99},
                      "ma20_pullback": {"analysis": {"total": 60, "candidates": 1}},
                      "chan_f6b": {"analysis": {"total": 40, "candidates": 0}}}}
        with self.assertLogs("autobuy.runtime", level="INFO") as output:
            self.runtime.log_task_result("buy", result, None)
        self.assertTrue(any("选股结束" in line for line in output.output))
        self.assertEqual(sum("策略分项" in line for line in output.output), 2)
        self.assertFalse(any("筛选统计" in line for line in output.output))
