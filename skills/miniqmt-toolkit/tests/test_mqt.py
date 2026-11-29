# -*- coding: utf-8 -*-
"""mqt.py 单元测试（标准库 unittest，任意操作系统可运行，不需要项目依赖）。

运行：python -m unittest discover -s skills/miniqmt-toolkit/tests -v
"""
import argparse
import contextlib
import datetime as dt
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))
import mqt  # noqa: E402

REPO = mqt.find_root()


def quiet(fn, *a, **k):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = fn(*a, **k)
    return rc, buf.getvalue()


class TempRepo(unittest.TestCase):
    """把真实仓库的关键文件复制到临时目录，避免测试修改真实仓库。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mqt-test-"))
        self.root = self.tmp / "repo"
        (self.root / "scripts").mkdir(parents=True)
        for rel in ("main.py", "config.py", ".env.example", "launcher.ini", "miniqmt.bat", "release_version.json",
                    "scripts/_launcher.py"):
            src = REPO / rel
            if src.exists():
                shutil.copy2(src, self.root / rel)
        os.environ["MINIQMT_AGENT_HOME"] = str(self.tmp / "agent")
        self._saved_env = {k: os.environ.get(k) for k in
                           ("ENABLE_QMT_IPC_FALLBACK", "ENABLE_QMT_RPC_FALLBACK", "QMT_API_TOKEN", "XQM_HOST")}
        for k in self._saved_env:
            os.environ.pop(k, None)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)
        os.environ.pop("MINIQMT_AGENT_HOME", None)
        for k, v in self._saved_env.items():
            if v is not None:
                os.environ[k] = v


class TestProbe(unittest.TestCase):
    def test_launcher_subcommands_discovered(self):
        info = mqt.parse_launcher(REPO)
        self.assertIn("start", info["subcommands"])
        self.assertIn("--simulation", info["subcommands"]["start"])
        self.assertIn("stop", info["subcommands"])
        self.assertTrue(info["dispatch"], "应解析出 dispatch 映射")
        # 菜单至少有首页的启动/停止键
        main_keys = set(info["menu"].get("main", {}))
        self.assertTrue({"7", "8", "a"} <= main_keys, main_keys)

    def test_python_range_constants(self):
        lo, hi = mqt.supported_range(REPO)
        self.assertGreaterEqual(lo, (3, 6))
        self.assertGreaterEqual(hi, lo)

    def test_config_switch_sources(self):
        cfg = mqt.parse_config(REPO)
        self.assertEqual(cfg["ENABLE_SIMULATION_MODE"]["source"], "env")
        self.assertIn("ENABLE_XTQUANT_MANAGER", cfg)
        for flag in mqt.CHANNEL_FLAGS.values():
            self.assertIn(flag, cfg)

    def test_probe_json_serializable(self):
        data = mqt.probe(REPO)
        json.dumps(data, ensure_ascii=False, default=str)
        self.assertTrue(data["web"]["web1_index"])


class TestEnv(TempRepo):
    def test_env_roundtrip_and_quotes(self):
        p = self.root / ".env"
        p.write_text("# c\nA=1\nB='x y'\n", encoding="utf-8")
        mqt.write_env_key(p, "A", "2")
        mqt.write_env_key(p, "C", "3")
        data = mqt.read_env_file(p)
        self.assertEqual(data, {"A": "2", "B": "x y", "C": "3"})
        self.assertTrue(p.read_text(encoding="utf-8").startswith("# c\n"))

    def test_env_set_guards_trading_keys(self):
        ns = argparse.Namespace(action="set", key="ENABLE_SIMULATION_MODE", value="false", generate=False,
                                force=False, yes=False, reveal=False)
        rc, _ = quiet(mqt.cmd_env, ns, self.root)
        self.assertEqual(rc, 3)
        ns.yes = True
        rc, _ = quiet(mqt.cmd_env, ns, self.root)
        self.assertEqual(rc, 0)

    def test_env_set_rejects_unknown_key(self):
        ns = argparse.Namespace(action="set", key="ENABLE_TYPO_X", value="1", generate=False,
                                force=False, yes=False, reveal=False)
        rc, _ = quiet(mqt.cmd_env, ns, self.root)
        self.assertEqual(rc, 2)

    def test_generate_token_masked(self):
        ns = argparse.Namespace(action="set", key="QMT_API_TOKEN", value=None, generate=True,
                                force=False, yes=False, reveal=False)
        rc, output = quiet(mqt.cmd_env, ns, self.root)
        self.assertEqual(rc, 0)
        tok = mqt.read_env_file(self.root / ".env")["QMT_API_TOKEN"]
        self.assertEqual(len(tok), 48)
        self.assertNotIn(tok, output)


class TestChannel(TempRepo):
    def test_switch_ipc_then_rpc_keeps_exclusive(self):
        ns = argparse.Namespace(action="set", target="ipc", apply=True, allow_source_edit=False)
        rc, _ = quiet(mqt.cmd_channel, ns, self.root)
        self.assertEqual(rc, 0)
        env = mqt.read_env_file(self.root / ".env")
        self.assertEqual(env.get("ENABLE_QMT_IPC_FALLBACK"), "true")
        ns.target = "rpc"
        quiet(mqt.cmd_channel, ns, self.root)
        env = mqt.read_env_file(self.root / ".env")
        self.assertEqual(env.get("ENABLE_QMT_IPC_FALLBACK"), "false")
        self.assertEqual(env.get("ENABLE_QMT_RPC_FALLBACK"), "true")
        st = mqt.channel_state(self.root)
        self.assertEqual(sum(1 for v in st.values() if v["enabled"]), 1)

    def test_xqm_requires_source_edit_flag_when_code_constant(self):
        cfg = mqt.parse_config(self.root)
        if cfg["ENABLE_XTQUANT_MANAGER"]["source"] != "code":
            self.skipTest("项目已改为环境变量控制")
        ns = argparse.Namespace(action="set", target="xqm", apply=True, allow_source_edit=False)
        rc, _ = quiet(mqt.cmd_channel, ns, self.root)
        self.assertEqual(rc, 3)
        ns.allow_source_edit = True
        rc, _ = quiet(mqt.cmd_channel, ns, self.root)
        self.assertEqual(rc, 0)
        self.assertTrue(mqt.parse_config(self.root)["ENABLE_XTQUANT_MANAGER"]["default"])
        ns.target = "direct"
        quiet(mqt.cmd_channel, ns, self.root)
        self.assertFalse(mqt.parse_config(self.root)["ENABLE_XTQUANT_MANAGER"]["default"])


class TestAccount(TempRepo):
    def test_add_single_then_multi(self):
        ns = argparse.Namespace(action="add", id="11112222", qmt_path=str(self.tmp), type="STOCK", reveal=False)
        quiet(mqt.cmd_account, ns, self.root)
        ns.id = "33334444"
        quiet(mqt.cmd_account, ns, self.root)
        accounts, st = mqt.load_accounts(self.root)
        self.assertEqual(st, "ok")
        self.assertEqual([a["account_id"] for a in accounts], ["11112222", "33334444"])
        raw = json.loads((self.root / "account_config.json").read_text(encoding="utf-8"))
        self.assertEqual(raw["account_id"], "11112222")   # 顶层兼容字段保留第一个账号


class TestStateAndWatchdog(TempRepo):
    def test_live_requires_confirmation(self):
        ns = argparse.Namespace(action="set", key="watchdog.mode", value="live", yes=False)
        rc, _ = quiet(mqt.cmd_state, ns, self.root)
        self.assertEqual(rc, 3)
        ns2 = argparse.Namespace(action="set", key="live_confirmed", value="true", yes=False)
        rc, _ = quiet(mqt.cmd_state, ns2, self.root)
        self.assertEqual(rc, 3)
        ns2.yes = True
        quiet(mqt.cmd_state, ns2, self.root)
        rc, _ = quiet(mqt.cmd_state, ns, self.root)
        self.assertEqual(rc, 0)
        self.assertEqual(mqt.load_state(self.root)["watchdog"]["mode"], "live")

    def test_window(self):
        monday_10 = dt.datetime(2026, 11, 30, 10, 0)
        saturday_10 = dt.datetime(2026, 11, 28, 10, 0)
        monday_20 = dt.datetime(2026, 11, 30, 20, 0)
        self.assertTrue(mqt._in_window(monday_10, "08:40-15:20", True))
        self.assertFalse(mqt._in_window(saturday_10, "08:40-15:20", True))
        self.assertTrue(mqt._in_window(saturday_10, "08:40-15:20", False))
        self.assertFalse(mqt._in_window(monday_20, "08:40-15:20", True))

    def test_watchdog_disabled_is_noop(self):
        ns = argparse.Namespace(action="run", dry_run=True, force=False, python=None)
        rc, output = quiet(mqt.cmd_watchdog, ns, self.root)
        self.assertEqual(rc, 0)
        self.assertIn("未启用", output)

    def test_schedule_preview_has_four_tasks(self):
        defs = mqt._task_defs(self.root, sys.executable, mqt.load_state(self.root))
        names = [d["name"] for d in defs]
        self.assertEqual(len(names), 4)
        self.assertTrue(all(n.startswith("miniQMT\\") for n in names))
        self.assertTrue(all("/IT" in d["create"] for d in defs))


class TestLauncherGuards(TempRepo):
    def test_unknown_subcommand(self):
        ns = argparse.Namespace(sub="no-such-cmd", rest=[], python=sys.executable, live_ok=False)
        rc, _ = quiet(mqt.cmd_launcher, ns, self.root)
        self.assertEqual(rc, 2)

    def test_live_start_blocked(self):
        ns = argparse.Namespace(sub="start", rest=[], python=sys.executable, live_ok=False)
        rc, _ = quiet(mqt.cmd_launcher, ns, self.root)
        self.assertEqual(rc, 3)


class TestBackup(TempRepo):
    def test_sqlite_backup(self):
        import sqlite3
        d = self.root / "data_X1"
        d.mkdir()
        con = sqlite3.connect(str(d / "trading.db"))
        con.execute("create table t(a)")
        con.execute("insert into t values (1)")
        con.commit()
        con.close()
        (self.root / "account_config.json").write_text('{"account_id":"X1","qmt_path":"."}', encoding="utf-8")
        dest = mqt.do_backup(self.root, "t")
        m = json.loads((dest / "manifest.json").read_text(encoding="utf-8"))
        self.assertIn("account_config.json", m["files"])
        self.assertTrue(all(x["ok"] for x in m["databases"]))
        con = sqlite3.connect(str(dest / "db" / "data_X1" / "trading.db"))
        self.assertEqual(con.execute("select a from t").fetchone()[0], 1)
        con.close()


class TestAdaptation(TempRepo):
    """模拟项目演进：技能工具应跟随源码变化，而不是依赖写死的假设。"""

    def test_channel_follows_env_driven_switch(self):
        cfgp = self.root / "config.py"
        text = cfgp.read_text(encoding="utf-8")
        text = text.replace("ENABLE_XTQUANT_MANAGER = False",
                            'ENABLE_XTQUANT_MANAGER = _env_bool("ENABLE_XTQUANT_MANAGER", False)', 1)
        cfgp.write_text(text, encoding="utf-8")
        self.assertEqual(mqt.parse_config(self.root)["ENABLE_XTQUANT_MANAGER"]["source"], "env")
        ns = argparse.Namespace(action="set", target="xqm", apply=True, allow_source_edit=False)
        rc, _ = quiet(mqt.cmd_channel, ns, self.root)
        self.assertEqual(rc, 0)
        self.assertEqual(mqt.read_env_file(self.root / ".env").get("ENABLE_XTQUANT_MANAGER"), "true")
        self.assertIn('_env_bool("ENABLE_XTQUANT_MANAGER"', cfgp.read_text(encoding="utf-8"))  # 源码未被改动

    def test_selfcheck_detects_removed_subcommand(self):
        lp = self.root / "scripts" / "_launcher.py"
        text = lp.read_text(encoding="utf-8")
        lp.write_text(text.replace('sub.add_parser("xqm-start")', 'sub.add_parser("gateway-start")'), encoding="utf-8")
        rc, output = quiet(mqt.cmd_selfcheck, argparse.Namespace(), self.root)
        self.assertEqual(rc, 1)
        self.assertIn("xqm-start", output)
        self.assertIn("gateway-start", mqt.parse_launcher(self.root)["subcommands"])

    def test_capability_diff(self):
        before = mqt.probe(self.root)
        lp = self.root / "scripts" / "_launcher.py"
        lp.write_text(lp.read_text(encoding="utf-8").replace('sub.add_parser("git-pull")',
                                                            'sub.add_parser("git-pull")\n    sub.add_parser("new-cmd")'),
                      encoding="utf-8")
        after = mqt.probe(self.root)
        _, output = quiet(mqt._print_capability_diff, before, after)
        self.assertIn("new-cmd", output)


class TestSelfcheck(unittest.TestCase):
    def test_skills_pack_consistent_with_repo(self):
        rc, output = quiet(mqt.cmd_selfcheck, argparse.Namespace(), REPO)
        self.assertEqual(rc, 0, output)


if __name__ == "__main__":
    unittest.main()
