"""控制台状态、在线预热、独立窗口与恢复权限降级回归。"""
from datetime import datetime
import hashlib
import io
import json
import os
from pathlib import Path
import pickle
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import config
from autobuy.client import WebClient
from autobuy.config import AutoBuyConfig
from autobuy.locking import read_json, write_json
from autobuy.runtime import AutoBuyRuntime, cache_signature
from autobuy.sector.config import AppConfig
from autobuy import supervisor

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import _launcher as launcher


class TestConsoleRuntime(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.now = datetime(2026, 12, 11, 8, 0)
        self.cfg = AutoBuyConfig()
        self.cfg.strategy = "sector_pullback"
        self.cfg.simulation_mode = True
        self.sector = AppConfig()
        self.sector.scan.history_cache_path = str(self.root / "cache" / "history.pkl")
        self.client = MagicMock()
        self.backend = {"status": "success", "capabilities": {"autobuy_protocol": 1},
                        "account": {"id": "UNIT_A", "dataStatus": "fresh"}}
        self.client.get_backend_status.side_effect = lambda: self.backend
        self.client.get_sector_state.return_value = {
            "account": "UNIT_A", "held": set(), "pending": set(),
            "settings": {"isMonitoring": True, "allowBuy": True, "simulationMode": False}}
        for control in (
            patch.dict(os.environ, {"QMT_ACCOUNT_ID": ""}),
            patch.object(config, "is_market_hours", return_value=False),
            patch("autobuy.runtime.trade_calendar.is_trading_day", return_value=True),
            patch("autobuy.runtime.trade_calendar.is_trading_day_confident", return_value=(True, True)),
            patch("autobuy.runtime.trade_calendar.previous_trading_day", return_value=self.now.date().replace(day=10))):
            control.start()
            self.addCleanup(control.stop)
        self.ready_cache()
        self.runtime = AutoBuyRuntime(self.cfg, self.sector, root=self.root,
                                      clock=lambda: self.now, client=self.client)
        self.runtime.__enter__()
        self.addCleanup(lambda: self.runtime.__exit__(None, None, None))

    def ready_cache(self):
        path = Path(self.sector.scan.history_cache_path)
        path.parent.mkdir(exist_ok=True)
        payload = pickle.dumps({})
        path.write_bytes(payload)
        write_json(str(path) + ".meta.json", {"schema_version": 1, "ready": True,
            "asof": "2026-12-10", "volume_unit": "shares",
            "sha256": hashlib.sha256(payload).hexdigest(),
            "data_signature": cache_signature(self.sector)})

    def test_startup_binds_account_and_reads_existing_cache(self):
        self.assertEqual(self.runtime.account, "UNIT_A")
        self.assertTrue(self.runtime.state["cache"]["ready"])
        self.assertEqual(self.runtime.state["dependency"], "ready")

    def test_old_backend_is_explained_and_never_trades(self):
        self.backend["capabilities"] = {}
        self.runtime.refresh_health()
        self.assertEqual(self.runtime.state["dependency"], "backend_incompatible")
        self.assertIn("重启", self.runtime.state["dependency_message"])
        self.client.buy_sector.assert_not_called()

    def test_account_drift_never_rebinds_saved_account(self):
        self.backend["account"]["id"] = "UNIT_B"
        self.runtime.refresh_health()
        self.assertEqual(self.runtime.account, "UNIT_A")
        self.assertEqual(self.runtime.state["dependency"], "account_mismatch")

    def test_online_prewarm_runs_in_existing_process(self):
        write_json(self.runtime.data_dir / ".autobuy_prewarm.json",
                   {"id": "unit-request", "status": "pending"})
        self.runtime.poll(MagicMock())
        request = read_json(self.runtime.data_dir / ".autobuy_prewarm.json")
        self.assertEqual(request["status"], "completed")
        self.assertEqual(request["id"], "unit-request")
        self.assertEqual(self.runtime.state["last_task_kind"], "prewarm")

    def test_online_prewarm_waits_outside_buy_window(self):
        self.now = self.now.replace(hour=14, minute=30)
        write_json(self.runtime.data_dir / ".autobuy_prewarm.json",
                   {"id": "unit-request", "status": "pending"})
        self.runtime.poll(MagicMock())
        self.assertEqual(read_json(self.runtime.data_dir / ".autobuy_prewarm.json")["status"], "pending")

    def test_maintenance_completion_does_not_claim_selection_completed(self):
        now = self.now.isoformat()
        key = self.runtime.key("maintenance", "daily", self.now)
        self.runtime.store.claim_job(key, self.now.date().isoformat(), "maintenance", now, 3)
        self.runtime._finish(key, {"status": "completed"})
        self.assertEqual(self.runtime.state["last_task_kind"], "maintenance")
        self.assertIsNone(self.runtime.state["last_run"])

    def test_prewarm_retry_does_not_duplicate_work_before_backoff(self):
        write_json(self.runtime.prewarm_path, {"id": "retry-request", "status": "pending"})
        with patch.object(self.runtime, "cache_ready", side_effect=[False, False, True]), \
             patch.object(self.runtime, "worker", side_effect=[TimeoutError("超时样本"), {}]) as worker:
            self.assertTrue(self.runtime.process_prewarm_request(self.now))
            self.assertEqual(read_json(self.runtime.prewarm_path)["status"], "retry_wait")
            self.assertFalse(self.runtime.process_prewarm_request(self.now))
            self.assertEqual(worker.call_count, 1)
            from datetime import timedelta
            self.now += timedelta(seconds=16)
            self.assertTrue(self.runtime.process_prewarm_request(self.now))
        self.assertEqual(read_json(self.runtime.prewarm_path)["status"], "completed")
        self.assertEqual(worker.call_count, 2)
        self.client.buy_sector.assert_not_called()

    def test_prewarm_at_1425_defers_until_after_market(self):
        self.now = self.now.replace(hour=14, minute=25)
        write_json(self.runtime.prewarm_path, {"id": "deferred", "status": "pending"})
        with patch.object(config, "is_market_hours", return_value=True):
            self.assertFalse(self.runtime.process_prewarm_request(self.now))
        self.assertEqual(read_json(self.runtime.prewarm_path)["status"], "pending")
        self.assertIn("等待", self.runtime.state["manual_prewarm"]["message"])

    def test_manual_job_can_be_stopped_by_exact_process_identity(self):
        self.runtime.manual = True
        write_json(self.runtime.control_path, {
            "desired_running": False, "stop_pid": self.runtime.state["pid"],
            "stop_token": self.runtime.state["process_token"]})
        self.assertTrue(self.runtime.stop_requested())
        write_json(self.runtime.control_path, {
            "desired_running": False, "stop_pid": self.runtime.state["pid"], "stop_token": "another"})
        self.assertFalse(self.runtime.stop_requested())

    def test_invalid_metadata_is_reported_without_crashing(self):
        Path(self.sector.scan.history_cache_path + ".meta.json").write_text("[]", encoding="utf-8")
        self.assertFalse(self.runtime.cache_ready())
        self.assertIn("等待预热", self.runtime.state["cache"]["reason"])

    def test_final_worker_progress_is_read_before_temporary_directory_is_removed(self):
        command = (
            "import sys,json,pickle; from pathlib import Path; "
            "r=json.loads(Path(sys.argv[1]).read_text()); "
            "Path(r['progress']).write_text(json.dumps({'phase':'stocks','completed':42,'total':42,"
            "'updated_at':'2026-12-11T08:00:00'})); "
            "Path(r['result']).write_bytes(pickle.dumps({}))")
        self.runtime.worker_command = [sys.executable, "-c", command]
        self.runtime.worker("prewarm", timeout=5)
        self.assertEqual(self.runtime.state["progress"]["completed"], 42)
        self.assertEqual(self.runtime.state["progress"]["total"], 42)
        self.assertIsNone(self.runtime._process)

    def test_phase_changes_and_worker_progress_are_logged(self):
        with self.assertLogs("autobuy.runtime", level="INFO") as logs:
            self.runtime.publish(phase="prewarming")
            self.runtime.log_progress({"phase": "stocks", "completed": 123, "total": 5033})
        self.assertTrue(any("预热" in line for line in logs.output))
        self.assertTrue(any("123" in line and "5033" in line for line in logs.output))


class TestConsoleLauncher(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        app = self.root / "autobuy" / "app.py"
        app.parent.mkdir()
        app.write_text("", encoding="utf-8")
        cfg = app.with_name("miniqmt_autobuy.cfg")
        cfg.write_text("", encoding="utf-8")
        self.output = io.StringIO()
        for control in (
            patch.object(launcher, "PROJECT_ROOT", self.root),
            patch.object(launcher, "AUTOBUY_APP", app),
            patch.object(launcher, "AUTOBUY_CFG", cfg),
            patch.object(launcher, "AUTOBUY_STATUS", self.root / "data" / ".autobuy_status.json"),
            patch.object(launcher, "_autobuy_read_pid", return_value=None),
            patch.object(launcher, "_detect_running_web_port", return_value=(5123, "测试账号")),
            patch.object(launcher, "_autobuy_environment", return_value={}),
            patch("sys.stdout", self.output)):
            control.start()
            self.addCleanup(control.stop)

    def test_sector_service_and_prewarm_have_live_console(self):
        for prewarm in (False, True):
            with self.subTest(prewarm=prewarm), patch.object(launcher.subprocess, "Popen",
                    return_value=MagicMock(pid=4321)) as spawn:
                launcher.cmd_autobuy_start(simulate=True, strategy="sector_pullback", prewarm=prewarm)
                self.assertTrue(spawn.call_args.kwargs["creationflags"] & subprocess_console_flag())
                self.assertIn("-u", spawn.call_args.args[0])
                self.assertIn("--console", spawn.call_args.args[0])

    def test_running_service_accepts_online_prewarm_without_new_window(self):
        write_json(launcher.AUTOBUY_STATUS, {"pid": 4321, "process_token": "token",
                   "control_protocol": 1, "strategy": "sector_pullback", "manual": False,
                   "phase": "waiting"})
        with patch.object(launcher, "_autobuy_read_pid", return_value=4321), \
             patch.object(launcher, "pid_alive", return_value=True), \
             patch.object(supervisor, "owned_process", return_value=True), \
             patch.object(launcher.subprocess, "Popen") as spawn:
            self.assertEqual(launcher.cmd_sector_autobuy_prewarm(None), 0)
            first = read_json(self.root / "data" / ".autobuy_prewarm.json")
            self.assertEqual(launcher.cmd_sector_autobuy_prewarm(None), 0)
            second = read_json(self.root / "data" / ".autobuy_prewarm.json")
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(first["status"], "pending")
        spawn.assert_not_called()

    def test_finished_result_window_does_not_block_next_service(self):
        write_json(launcher.AUTOBUY_STATUS, {"pid": 4321, "phase": "stopped"})
        with patch.object(launcher, "_autobuy_read_pid", return_value=4321), \
             patch.object(launcher, "pid_alive", return_value=True), \
             patch.object(launcher.subprocess, "Popen", return_value=MagicMock(pid=1234)) as spawn:
            self.assertEqual(launcher.cmd_autobuy_start(simulate=True, strategy="sector_pullback"), 0)
        spawn.assert_called_once()

    def test_current_process_identity_does_not_depend_on_tasklist_permission(self):
        state = {"pid": 4321, "process_token": "unit-token"}
        with patch.object(supervisor, "owned_process", return_value=True), \
             patch.object(launcher, "pid_alive", return_value=False) as tasklist:
            self.assertTrue(launcher._autobuy_process_alive(4321, state))
        tasklist.assert_not_called()

    def test_completed_job_displays_rejection_separately_from_fills(self):
        write_json(launcher.AUTOBUY_STATUS, {
            'phase': 'waiting', 'status': 'completed', 'last_task_kind': 'buy',
            'submitted': ['600001'], 'rejected': ['600000'], 'confirmed': []})
        launcher.cmd_autobuy_status(None)
        text = self.output.getvalue()
        self.assertIn("委托拒绝 : ['600000']", text)
        self.assertIn("委托提交 : ['600001']", text)
        self.assertIn('成交确认 : []', text)

    def test_status_has_meaningful_untriggered_and_dependency_text(self):
        write_json(launcher.AUTOBUY_STATUS, {
            "phase": "waiting", "status": "completed", "last_run": None,
            "last_task_kind": "maintenance", "account": "", "simulation_mode": True,
            "dependency": "backend_incompatible", "dependency_message": "请重启目标主程序",
            "cache": {"ready": False, "reason": "检查点尚未补齐"}})
        launcher.cmd_autobuy_status(None)
        text = self.output.getvalue()
        self.assertNotIn("None", text)
        self.assertIn("尚未触发", text)
        self.assertIn("重启", text)
        self.assertIn("维护", text)


def subprocess_console_flag():
    import subprocess
    return getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010)


class TestRecoveryInstallation(unittest.TestCase):
    def test_permission_denied_uses_current_user_startup_fallback(self):
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(supervisor.subprocess, "run", return_value=SimpleNamespace(
                 returncode=1, stderr="ERROR: Access is denied.", stdout="")), \
             patch.object(supervisor, "_install_startup_watchdog", return_value={
                 "backend": "startup", "enabled": True, "name": "test"}) as fallback:
            result = supervisor.configure_task(directory, True)
        fallback.assert_called_once()
        self.assertEqual(result["backend"], "startup")

    def test_invalid_task_xml_error_is_not_hidden_by_fallback(self):
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(supervisor.subprocess, "run", return_value=SimpleNamespace(
                 returncode=1, stderr="ERROR: Invalid XML.", stdout="")), \
             patch.object(supervisor, "_install_startup_watchdog") as fallback:
            with self.assertRaises(RuntimeError):
                supervisor.configure_task(directory, True)
        fallback.assert_not_called()

    def test_startup_installation_is_scoped_and_disable_removes_own_link(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            startup = root / "startup"
            startup.mkdir()
            foreign = startup / "other.lnk"
            foreign.write_bytes(b"keep")
            name = "unit-startup"
            def create_link(command, **kwargs):
                self.assertEqual(command[0], "powershell.exe")
                self.assertNotIn("RunAs", command[-1])
                self.assertIn(str(root), command[-1])
                self.assertNotIn("QMT_API_TOKEN", command[-1])
                (startup / (name + ".lnk")).write_bytes(b"unit-link")
                return SimpleNamespace(returncode=0, stderr="", stdout="")
            with patch.object(supervisor, "startup_directory", return_value=startup), \
                 patch.object(supervisor.subprocess, "run", side_effect=create_link), \
                 patch.object(supervisor.subprocess, "Popen") as spawn:
                result = supervisor._install_startup_watchdog(root, name, "Access is denied")
            self.assertEqual(result["backend"], "startup")
            self.assertTrue(spawn.call_args.kwargs["creationflags"] & getattr(
                __import__("subprocess"), "CREATE_NO_WINDOW", 0))
            with patch.object(supervisor, "startup_directory", return_value=startup), \
                 patch.object(config, "AUTOBUY_RECOVERY_TASK_PREFIX", name), \
                 patch.object(supervisor.hashlib, "sha256") as digest:
                digest.return_value.hexdigest.return_value = ""
                supervisor.configure_task(root, False)
            self.assertTrue(foreign.exists())
            self.assertFalse((startup / (name + ".lnk")).exists())
            self.assertFalse(read_json(root / "data" / ".autobuy_recovery_config.json")["enabled"])

    def test_failed_watcher_start_rolls_back_enabled_intent(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            startup = root / "startup"
            startup.mkdir()
            def create_link(command, **kwargs):
                (startup / "unit.lnk").write_bytes(b"link")
                return SimpleNamespace(returncode=0, stderr="", stdout="")
            with patch.object(supervisor, "startup_directory", return_value=startup), \
                 patch.object(supervisor.subprocess, "run", side_effect=create_link), \
                 patch.object(supervisor.subprocess, "Popen", side_effect=OSError("故障注入")):
                with self.assertRaises(OSError):
                    supervisor._install_startup_watchdog(root, "unit", "Access is denied")
            self.assertFalse(read_json(root / "data" / ".autobuy_recovery_config.json")["enabled"])
            self.assertFalse((startup / "unit.lnk").exists())

    def test_recovered_console_does_not_wait_and_accumulate_finished_windows(self):
        import subprocess
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_json(root / "data" / ".autobuy_control.json", {"desired_running": False})
            command = (
                "import sys,runpy,builtins; from types import SimpleNamespace; "
                "import autobuy.config as c; c.PROJECT_ROOT=sys.argv[1]; "
                "c.LOG_PATH=sys.argv[1]+'/autobuy.log'; "
                "sys.stdin=SimpleNamespace(isatty=lambda:True); "
                "builtins.input=lambda *a:(_ for _ in ()).throw(AssertionError('自动恢复退出不应等待输入')); "
                "sys.argv=['autobuy.app','--resume-profile','--console']; "
                "runpy.run_module('autobuy.app',run_name='__main__')")
            env = dict(os.environ, MINIQMT_DISABLE_DOTENV="1", ENABLE_SIMULATION_MODE="true",
                       QMT_ACCOUNT_ID="", MINIQMT_AUTOBUY_CORE_LOG_PATH=str(root / "core.log"))
            result = subprocess.run([sys.executable, "-B", "-c", command, str(root)],
                                    capture_output=True, env=env, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", errors="replace"))

    def test_recovery_uses_visible_service_window(self):
        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory) / "data"
            write_json(data / ".autobuy_control.json", {"desired_running": True})
            write_json(data / ".autobuy_profile.json", {"account": "UNIT_A", "config": {"strategy": "sector_pullback"}})
            with patch.object(supervisor.subprocess, "Popen") as spawn:
                supervisor.recover(directory)
            self.assertTrue(spawn.call_args.kwargs["creationflags"] & subprocess_console_flag())
            self.assertIn("--console", spawn.call_args.args[0])


class TestMarketConsole(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.output = io.StringIO()
        self.sector = AppConfig()
        self.sector.scan.history_cache_path = str(self.root / "history.pkl")
        for control in (
            patch.object(launcher, "PROJECT_ROOT", self.root),
            patch.object(launcher, "_sector_config", return_value=self.sector),
            patch.object(config, "AUTOBUY_HISTORY_URL", "http://127.0.0.1:18089"),
            patch.object(config, "TUSHARE_TOKEN", "upstream-secret"),
            patch("autobuy.market_recovery.access_key", return_value="reader-secret"),
            patch("sys.stdout", self.output)):
            control.start()
            self.addCleanup(control.stop)

    def test_unconfigured_history_status_does_not_access_network(self):
        with patch.object(config, "AUTOBUY_HISTORY_URL", ""), \
             patch("urllib.request.urlopen") as request:
            self.assertEqual(launcher.cmd_autobuy_market_status(None), 0)
        request.assert_not_called()
        self.assertIn("未配置", self.output.getvalue())

    def test_status_authenticates_with_reader_key_and_hides_diagnostics(self):
        write_json(self.root / "market_health.json", {
            "history|node": {"until": 4102444800, "detail": "upstream-secret"}})
        response = MagicMock()
        response.__enter__.return_value.read.return_value = json.dumps({
            "service": "autobuy-history", "version": 1, "mode": "history-only"}).encode()
        with patch("urllib.request.urlopen", return_value=response) as request:
            self.assertEqual(launcher.cmd_autobuy_market_status(None), 0)
        sent = request.call_args.args[0]
        self.assertEqual(sent.get_header("X-autobuy-data-token"), "reader-secret")
        self.assertEqual(sent.full_url, config.AUTOBUY_HISTORY_URL + "/health")
        self.assertEqual(request.call_args.kwargs["timeout"], config.AUTOBUY_HISTORY_TIMEOUT_SECONDS)
        text = self.output.getvalue()
        self.assertIn("冷却记录", text)
        self.assertNotIn("upstream-secret", text)
        self.assertNotIn("reader-secret", text)

    def test_status_failure_is_nonzero_without_printing_exception_secrets(self):
        with patch("urllib.request.urlopen", side_effect=OSError("reader-secret upstream-secret")):
            self.assertEqual(launcher.cmd_autobuy_market_status(None), 1)
        self.assertNotIn("reader-secret", self.output.getvalue())
        self.assertNotIn("upstream-secret", self.output.getvalue())

    def test_missing_reader_key_never_sends_upstream_token(self):
        with patch("autobuy.market_recovery.access_key", return_value=""), \
             patch("urllib.request.urlopen") as request:
            self.assertEqual(launcher.cmd_autobuy_market_status(None), 1)
        request.assert_not_called()

    def test_market_probe_preserves_failure_and_runs_in_project_root(self):
        args = SimpleNamespace(gateway=False, fail_first_node=True, output="logs/probe result.json")
        with patch.object(launcher.subprocess, "run", return_value=SimpleNamespace(returncode=7)) as run:
            self.assertEqual(launcher.cmd_autobuy_market_check(args), 7)
        command = run.call_args.args[0]
        self.assertIn(str(self.root / "scripts" / "verify_autobuy_market.py"), command)
        self.assertIn("--fail-first-node", command)
        self.assertNotIn("--gateway", command)
        self.assertEqual(command[-2:], ["--output", args.output])
        self.assertEqual(run.call_args.kwargs["cwd"], str(self.root))

    def test_gateway_probe_cli_preserves_arguments(self):
        with patch.object(sys, "argv", ["miniqmt.bat", "autobuy-market-check", "--gateway",
                                      "--output", "logs/result.json"]), \
             patch.object(launcher, "cmd_autobuy_market_check", return_value=0, create=True) as check:
            self.assertEqual(launcher.main(), 0)
        self.assertTrue(check.call_args.args[0].gateway)
        self.assertEqual(check.call_args.args[0].output, "logs/result.json")

    def test_history_serve_delegates_to_existing_loopback_server(self):
        with patch.object(launcher.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run:
            self.assertEqual(launcher.cmd_autobuy_history_serve(None), 0)
        self.assertEqual(run.call_args.args[0], [sys.executable, "-B", "-m", "autobuy.history_gateway"])
        self.assertEqual(run.call_args.kwargs["cwd"], str(self.root))

    def test_tail_menu_routes_all_market_shortcuts(self):
        with patch.object(launcher, "input", side_effect=["f", "g", "h", "b"]), \
             patch.object(launcher, "cmd_autobuy_market_status", return_value=0, create=True) as status, \
             patch.object(launcher, "cmd_autobuy_market_check", return_value=0, create=True) as check:
            self.assertEqual(launcher.cmd_sector_autobuy_menu(None), 0)
        status.assert_called_once()
        self.assertEqual(check.call_count, 2)
        self.assertTrue(check.call_args_list[0].args[0].fail_first_node)
        self.assertFalse(check.call_args_list[0].args[0].gateway)
        self.assertTrue(check.call_args_list[1].args[0].gateway)
