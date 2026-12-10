"""尾盘控制台的配置落盘、启停参数和批处理入口验证。"""
import argparse
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import _launcher as launcher
import config
from autobuy.sector.config import AppConfig


class TestSectorLauncher(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.env_path = self.root / ".env"
        self.env_path.write_text("# 保留其他配置\nQMT_API_TOKEN=fixture-token\n", encoding="utf-8")
        app = self.root / "autobuy" / "app.py"
        app.parent.mkdir()
        app.write_text("", encoding="utf-8")
        cfg = app.with_name("miniqmt_autobuy.cfg")
        cfg.write_text("", encoding="utf-8")
        self.stdout = io.StringIO()
        for name, value in (("PROJECT_ROOT", self.root), ("ENV_PATH", self.env_path),
                            ("AUTOBUY_APP", app), ("AUTOBUY_CFG", cfg)):
            control = patch.object(launcher, name, value)
            control.start()
            self.addCleanup(control.stop)
        controls = [
            patch.object(launcher, "_autobuy_read_pid", return_value=None),
            patch.object(launcher, "_detect_running_web_port", return_value=(5123, "测试账号")),
            patch.dict(os.environ, {name: "" for name in
                                   ["MINIQMT_AUTOBUY_STRATEGY"] + list(config.SECTOR_AUTOBUY_ENV_FIELDS)}),
            patch("sys.stdout", self.stdout)]
        for control in controls:
            control.start()
            self.addCleanup(control.stop)

    def test_save_valid_config_preserves_other_values(self):
        launcher._save_sector_config("SECTOR_AUTOBUY_TOP_N", "5")
        text = self.env_path.read_text(encoding="utf-8")
        self.assertIn("QMT_API_TOKEN=fixture-token", text)
        self.assertIn("SECTOR_AUTOBUY_TOP_N=5", text)
        self.assertEqual(launcher._sector_config().selection.top_n, 5)

    def test_invalid_values_do_not_write(self):
        before = self.env_path.read_bytes()
        for key, value in (("SECTOR_AUTOBUY_TOP_N", "0"),
                           ("SECTOR_AUTOBUY_WINDOW_MINUTES", "99"),
                           ("SECTOR_AUTOBUY_STOCK_FORMULA", "typo"),
                           ("SECTOR_AUTOBUY_TIME", "15:00"),
                           ("SECTOR_AUTOBUY_ALLOW_STAR", "typo"),
                           ("SECTOR_AUTOBUY_DEDUP_DAYS", "-2")):
            with self.subTest(key=key):
                with self.assertRaises(ValueError):
                    launcher._save_sector_config(key, value)
                self.assertEqual(self.env_path.read_bytes(), before)

    def test_config_respects_environment_priority(self):
        self.env_path.write_text("SECTOR_AUTOBUY_TOP_N=4\n", encoding="utf-8")
        with patch.dict(os.environ, {"SECTOR_AUTOBUY_TOP_N": "6"}):
            self.assertEqual(launcher._sector_config().selection.top_n, 6)

    def test_configuration_cancel_keeps_file(self):
        before = self.env_path.read_bytes()
        with patch.object(launcher, "input", side_effect=["b"]):
            self.assertEqual(launcher.cmd_autobuy_config(None), 0)
        self.assertEqual(self.env_path.read_bytes(), before)

    def test_config_menu_saves_and_returns(self):
        with patch.object(launcher, "input", side_effect=["4", "5", "b"]):
            self.assertEqual(launcher.cmd_autobuy_config(None), 0)
        self.assertEqual(launcher._sector_config().selection.top_n, 5)

    def test_simulation_start_passes_strategy_port_and_mode(self):
        process = MagicMock(pid=4321)
        with patch.object(launcher.subprocess, "Popen", return_value=process) as spawn:
            self.assertEqual(launcher.cmd_sector_autobuy_start(
                argparse.Namespace(simulate=True)), 0)
        command = spawn.call_args.args[0]
        env = spawn.call_args.kwargs["env"]
        self.assertIn("--simulate", command)
        self.assertIn("sector_pullback", command)
        self.assertEqual(env["SECTOR_AUTOBUY_SIMULATION_MODE"], "true")
        self.assertEqual(env["MINIQMT_AUTOBUY_BASE_URL"], "http://127.0.0.1:5123")
        self.assertEqual(launcher._autobuy_pid_file().read_text(), "4321")

    def test_live_start_overrides_saved_simulation_default(self):
        with patch.dict(os.environ, {"SECTOR_AUTOBUY_SIMULATION_MODE": "true"}), \
             patch.object(launcher.subprocess, "Popen", return_value=MagicMock(pid=4321)) as spawn:
            self.assertEqual(launcher.cmd_sector_autobuy_start(
                argparse.Namespace(simulate=False)), 0)
        self.assertEqual(spawn.call_args.kwargs["env"]["SECTOR_AUTOBUY_SIMULATION_MODE"], "false")
        self.assertNotIn("--simulate", spawn.call_args.args[0])

    def test_prewarm_uses_same_single_instance_guard(self):
        with patch.object(launcher, "_autobuy_read_pid", return_value=4321), \
             patch.object(launcher, "pid_alive", return_value=True), \
             patch.object(launcher.subprocess, "Popen") as spawn:
            launcher.cmd_sector_autobuy_prewarm(None)
        spawn.assert_not_called()

    def test_prewarm_cannot_submit_orders(self):
        with patch.object(launcher.subprocess, "Popen", return_value=MagicMock(pid=4321)) as spawn:
            self.assertEqual(launcher.cmd_sector_autobuy_prewarm(None), 0)
        self.assertIn("--prewarm", spawn.call_args.args[0])
        self.assertEqual(spawn.call_args.kwargs["env"]["SECTOR_AUTOBUY_SIMULATION_MODE"], "true")

    def test_invalid_configuration_cannot_start(self):
        self.env_path.write_text("SECTOR_AUTOBUY_TOP_N=0\n", encoding="utf-8")
        with patch.object(launcher.subprocess, "Popen") as spawn:
            self.assertEqual(launcher.cmd_sector_autobuy_start(None), 1)
        spawn.assert_not_called()

    def test_submenu_routes_control_commands(self):
        with patch.object(launcher, "input", side_effect=["3", "5", "b"]), \
             patch.object(launcher, "cmd_sector_autobuy_start") as start, \
             patch.object(launcher, "cmd_autobuy_stop") as stop:
            self.assertEqual(launcher.cmd_sector_autobuy_menu(None), 0)
        self.assertTrue(start.call_args.args[0].simulate)
        stop.assert_called_once()

    def test_root_environment_fields_are_consumed_by_app(self):
        with patch.dict(os.environ, {"SECTOR_AUTOBUY_TIME": "14:35",
                                     "SECTOR_AUTOBUY_TOP_N": "4",
                                     "SECTOR_AUTOBUY_ALLOW_STAR": "false"}):
            cfg = AppConfig()
        self.assertEqual(cfg.schedule.daily_times, ["14:35"])
        self.assertEqual(cfg.selection.top_n, 4)
        self.assertFalse(cfg.scan.allow_star)


class TestSectorConsoleNavigation(unittest.TestCase):
    def test_services_page_opens_tail_control(self):
        root = Path(__file__).resolve().parents[1]
        result = subprocess.run(
            [sys.executable, str(root / "scripts" / "_launcher.py"), "menu"],
            input="2\nw\nb\nb\nq\n", capture_output=True, text=True,
            encoding="utf-8", errors="replace", cwd=str(root), timeout=90)
        self.assertEqual(result.returncode, 0)
        self.assertIn("[w] 尾盘选股与买入控制", result.stdout)
        self.assertIn("缓存预热", result.stdout)
        self.assertIn("模拟启动", result.stdout)
