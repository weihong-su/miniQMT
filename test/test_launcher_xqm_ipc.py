"""控制台网关后端配置、只读诊断、回执和通道互斥验证。"""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch, MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import _launcher


class TestLauncherGatewayIpc(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="launcher_xqm_")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.path = self.root / "account_config.json"
        self.raw = {"note": "保留顶层字段", "accounts": [
            {"account_id": "IPC_TEST", "qmt_path": "MOCK", "custom": {"keep": 1}},
            {"account_id": "NATIVE", "qmt_path": "OTHER"}]}
        self.path.write_text(json.dumps(self.raw, ensure_ascii=False), encoding="utf-8")
        self.env_path = self.root / ".env"
        filtered = {k: v for k, v in os.environ.items()
                    if not k.startswith(("ENABLE_", "XQM_", "QMT_", "XTQUANT_"))}
        for item in (
            patch.dict(os.environ, filtered, clear=True),
            patch.object(_launcher, "PROJECT_ROOT", self.root),
            patch.object(_launcher, "CONFIG_PATH", self.path),
            patch.object(_launcher, "XQM_CONFIG_PATH", self.root / "xtquant_manager_config.json"),
            patch.object(_launcher, "ENV_PATH", self.env_path),
            patch.object(_launcher, "_xqm_is_port_in_use", return_value=False),
            patch.object(_launcher, "_resolve_account_process", return_value=(None, "none")),
        ):
            item.start()
            self.addCleanup(item.stop)

    def arguments(self, **values):
        args = dict(account="IPC_TEST", backend="ipc",
                    ipc_root=str(self.root / "ipc"), apply=False)
        args.update(values)
        return argparse.Namespace(**args)

    def test_backend_preview_does_not_modify_configuration(self):
        original = self.path.read_bytes()
        with patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(_launcher.cmd_xqm_backend(self.arguments()), 0)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertIn("--apply", output.getvalue())

    def test_apply_preserves_other_accounts_and_unknown_fields(self):
        self.assertEqual(_launcher.cmd_xqm_backend(self.arguments(apply=True)), 0)
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(saved["accounts"][0]["backend"], "ipc")
        self.assertEqual(saved["accounts"][0]["custom"], {"keep": 1})
        self.assertEqual(saved["accounts"][1], self.raw["accounts"][1])
        self.assertEqual(saved["note"], self.raw["note"])

    def test_single_account_keeps_single_account_shape(self):
        self.path.write_text(json.dumps({"account_id": "IPC_TEST", "label": "保留"}))
        self.assertEqual(_launcher.cmd_xqm_backend(self.arguments(apply=True)), 0)
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertNotIn("accounts", saved)
        self.assertEqual(saved["label"], "保留")

    def test_invalid_account_does_not_write(self):
        original = self.path.read_bytes()
        self.assertEqual(_launcher.cmd_xqm_backend(self.arguments(account="MISSING", apply=True)), 1)
        self.assertEqual(self.path.read_bytes(), original)

    def test_native_backend_requires_qmt_path(self):
        self.path.write_text(json.dumps({"account_id": "IPC_TEST", "backend": "ipc"}))
        self.assertEqual(_launcher.cmd_xqm_backend(
            self.arguments(backend="xttrader", ipc_root=None, apply=True)), 1)

    def test_running_gateway_blocks_apply(self):
        original = self.path.read_bytes()
        with patch.object(_launcher, "_xqm_is_port_in_use", return_value=True):
            self.assertEqual(_launcher.cmd_xqm_backend(self.arguments(apply=True)), 1)
        self.assertEqual(self.path.read_bytes(), original)

    def test_running_account_blocks_apply(self):
        with patch.object(_launcher, "_resolve_account_process", return_value=(100, "pid")):
            self.assertEqual(_launcher.cmd_xqm_backend(self.arguments(apply=True)), 1)

    def test_unresolved_request_blocks_apply(self):
        folder = self.root / "data" / "xqm_requests"
        folder.mkdir(parents=True)
        target = folder / (hashlib.sha256(b"IPC_TEST").hexdigest() + ".db")
        with sqlite3.connect(target) as conn:
            conn.execute("CREATE TABLE ipc_requests(request_id TEXT,status TEXT)")
            conn.execute("INSERT INTO ipc_requests VALUES('unknown-request','unknown')")
        original = self.path.read_bytes()
        self.assertEqual(_launcher.cmd_xqm_backend(self.arguments(apply=True)), 1)
        self.assertEqual(self.path.read_bytes(), original)

    def test_diagnostics_are_read_only_when_producer_is_offline(self):
        self.raw["accounts"][0].update(backend="ipc", ipc_root=str(self.root / "ipc"))
        self.path.write_text(json.dumps(self.raw), encoding="utf-8")
        before = sorted(str(p) for p in self.root.rglob("*"))
        self.assertEqual(_launcher.cmd_xqm_ipc_status(argparse.Namespace(account="IPC_TEST")), 1)
        self.assertEqual(sorted(str(p) for p in self.root.rglob("*")), before)

    def test_only_ipc_account_is_required_for_generated_gateway_config(self):
        self.path.write_text(json.dumps({"account_id": "IPC_TEST", "backend": "ipc"}))
        target = _launcher._ensure_xqm_config(host="127.0.0.1")
        self.assertIsNotNone(target)
        data = json.loads(target.read_text())
        self.assertFalse(data["enable_stop_profit"])

    def test_gateway_channel_has_its_own_status(self):
        self.env_path.write_text("ENABLE_XTQUANT_MANAGER=true\n", encoding="utf-8")
        self.assertEqual(_launcher._read_xttrader_status(), "gateway")

    def test_conflicting_channels_are_reported(self):
        self.env_path.write_text(
            "ENABLE_XTQUANT_MANAGER=true\nENABLE_QMT_IPC_FALLBACK=true\n", encoding="utf-8")
        self.assertEqual(_launcher._read_xttrader_status(), "conflict")

    def test_channel_switch_saves_all_three_mutually_exclusive_flags(self):
        for mode in ("miniqmt", "ipc", "rpc", "gateway"):
            with self.subTest(mode=mode):
                _launcher._set_trader_channel(mode)
                enabled = [key for key in ("ENABLE_XTQUANT_MANAGER", "ENABLE_QMT_IPC_FALLBACK",
                                           "ENABLE_QMT_RPC_FALLBACK")
                           if _launcher._read_env_key(key) == "true"]
                self.assertEqual(len(enabled), 0 if mode == "miniqmt" else 1)
                self.assertEqual(_launcher._read_xttrader_status(), mode)

    def test_request_query_uses_only_get_and_does_not_display_token(self):
        with patch.object(_launcher, "_xqm_get_json",
                          return_value={"success": True, "data": {
                              "request_id": "same-request", "order_id": 123, "status": "unknown"}}) as query, \
             patch("sys.stdout", new_callable=io.StringIO) as output:
            code = _launcher.cmd_xqm_request(argparse.Namespace(account="IPC_TEST", request_id="same-request"))
        self.assertEqual(code, 0)
        self.assertIn("unknown", output.getvalue())
        self.assertIn("/requests/same-request", query.call_args.args[0])

    def test_cli_routes_are_registered(self):
        with patch.object(sys, "argv", ["_launcher.py", "xqm-ipc-status", "--account", "IPC_TEST"]), \
             patch.object(_launcher, "cmd_xqm_ipc_status", return_value=0) as command:
            self.assertEqual(_launcher.main(), 0)
        self.assertEqual(command.call_args.args[0].account, "IPC_TEST")


    def test_http_helper_sends_authenticated_get(self):
        response = MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = b'{"success": true, "data": {"status": "unknown"}}'
        with patch.dict(os.environ, {"XQM_API_TOKEN": "test-private-token"}), \
             patch("urllib.request.urlopen", return_value=response) as opener:
            self.assertTrue(_launcher._xqm_get_json("/api/v1/accounts/IPC_TEST/requests/r1")["success"])
        request = opener.call_args.args[0]
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(request.get_header("X-api-token"), "test-private-token")

    def test_concurrent_configuration_edit_is_not_overwritten(self):
        changed = dict(self.raw, note="其他写入")
        def guard(accounts):
            self.path.write_text(json.dumps(changed, ensure_ascii=False), encoding="utf-8")
            return False
        with patch.object(_launcher, "_xqm_configuration_blocked", side_effect=guard):
            self.assertEqual(_launcher.cmd_xqm_backend(self.arguments(apply=True)), 1)
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), changed)


class TestMiniqmtBatchCommands(unittest.TestCase):
    def test_batch_stays_ascii_with_crlf(self):
        batch = Path(__file__).resolve().parents[1] / "miniqmt.bat"
        content = batch.read_bytes()
        content.decode("ascii")
        self.assertIn(b"\r\n", content)
        self.assertNotIn(b"\n", content.replace(b"\r\n", b""))

    @unittest.skipUnless(os.name == "nt", "Windows 批处理运行验证")
    def test_batch_help_and_version_work_without_account_configuration(self):
        import shutil
        import subprocess
        project = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(prefix="mini qmt batch ") as temporary:
            root = Path(temporary)
            (root / "scripts").mkdir()
            shutil.copy2(project / "miniqmt.bat", root / "miniqmt.bat")
            shutil.copy2(project / "scripts" / "_launcher.py", root / "scripts" / "_launcher.py")
            shutil.copy2(project / "release_version.json", root / "release_version.json")
            env = dict(os.environ, MINIQMT_PYTHON_EXE=sys.executable)
            for arguments in (["--help"], ["--version"], ["xqm-backend", "--help"]):
                with self.subTest(arguments=arguments):
                    result = subprocess.run(
                        [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/c", ".\\miniqmt.bat"] + arguments,
                        cwd=str(root), env=env, input="", capture_output=True,
                        text=True, encoding="utf-8", errors="replace", timeout=30)
                    self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
                    self.assertNotIn("[WARN] account_config.json missing", result.stdout)
                    if arguments == ["--version"]:
                        version = json.loads((project / "release_version.json").read_text(encoding="utf-8"))
                        self.assertIn(version["releaseVersion"], result.stdout)
                        if version.get("releaseName"):
                            self.assertIn(version["releaseName"], result.stdout)
                    else:
                        self.assertIn("xqm-backend", result.stdout)
