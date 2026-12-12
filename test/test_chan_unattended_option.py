
"""缠论作为无人值守直接任务选项的配置、恢复与协议回归。"""
import argparse
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, patch
from autobuy.config import AutoBuyConfig


class TestChanUnattendedOption(unittest.TestCase):
    def test_chan_is_valid_autobuy_strategy(self):
        cfg=AutoBuyConfig()
        cfg.strategy="chan_f6b"
        cfg.validate()

    def test_direct_menu_sets_chan_default_and_preserves_token(self):
        from test.test_sector_launcher import TestSectorLauncher, launcher
        helper=TestSectorLauncher()
        helper.setUp()
        self.addCleanup(helper.doCleanups)
        with patch.object(launcher,"input",side_effect=["1","3","b"]):
            launcher.cmd_autobuy_config(None)
        self.assertEqual(launcher._env_value("MINIQMT_AUTOBUY_STRATEGY"),"chan_f6b")
        self.assertIn("QMT_API_TOKEN=fixture-token",helper.env_path.read_text(encoding="utf-8"))
        self.assertIn("缠论",helper.stdout.getvalue())

    def test_chan_launch_uses_dedicated_strategy_and_simulation_flag(self):
        from test.test_sector_launcher import TestSectorLauncher, launcher
        helper=TestSectorLauncher()
        helper.setUp()
        self.addCleanup(helper.doCleanups)
        with patch.object(launcher.subprocess,"Popen",return_value=MagicMock(pid=4321)) as spawn:
            self.assertEqual(launcher.cmd_chan_autobuy_start(argparse.Namespace(simulate=True)),0)
        command=spawn.call_args.args[0]
        self.assertIn("chan_f6b",command)
        self.assertIn("--simulate",command)
        self.assertIn("策略=缠论",helper.stdout.getvalue())

    def test_direct_strategy_restores_and_uses_same_submission_guard(self):
        from test.test_chan_autobuy import TestChanRuntime
        from autobuy.runtime import AutoBuyRuntime
        helper=TestChanRuntime()
        helper.setUp()
        self.addCleanup(helper.doCleanups)
        helper.runtime.__exit__(None,None,None)
        helper.harness.cfg.strategy="chan_f6b"
        helper.harness.sector.scan.strategy_mode="chan_f6b"
        runtime=AutoBuyRuntime(helper.harness.cfg,helper.harness.sector,root=helper.harness.root,
                              clock=lambda:helper.harness.now,client=helper.harness.client)
        runtime.__enter__()
        self.addCleanup(lambda:runtime.__exit__(None,None,None))
        runtime.save_profile()
        from autobuy.locking import read_json
        saved=read_json(runtime.profile_path)
        self.assertEqual(saved["strategy"],"chan_f6b")
        from autobuy.sector.chan import scanner_configs
        helper.ready(scanner_configs(helper.harness.sector)[0])
        self.assertIsNotNone(runtime.prepare_buy("daily-14:30"))
        self.assertEqual(runtime.client.automatic_context["source"],"sector_pullback")
        self.assertEqual(runtime.strategy_label,"缠论")

    def test_actual_app_routes_chan_without_loading_candidate_pool(self):
        from autobuy.app import AutoBuyApp
        from autobuy.sector.config import AppConfig
        cfg=AutoBuyConfig()
        cfg.strategy="chan_f6b"
        with patch("autobuy.app.AutoBuyStore"),patch("autobuy.app.WebClient"), \
             patch("autobuy.sector.runner.SectorAutoBuy") as factory, \
             patch.dict(sys.modules,{"data_manager":MagicMock()}):
            app=AutoBuyApp(cfg)
        factory.assert_called_once()
        self.assertIs(app.sector,factory.return_value)

    def test_online_prewarm_accepts_chan_daemon(self):
        from autobuy.supervisor import request_prewarm
        from autobuy.locking import write_json
        import tempfile
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)
            write_json(root/"data"/".autobuy_status.json",{
                "strategy":"chan_f6b","manual":False,"control_protocol":1,"phase":"waiting"})
            with patch("autobuy.supervisor.owned_process",return_value=True):
                result=request_prewarm(root)
            self.assertEqual(result["status"],"pending")


    def test_direct_runner_selects_chan_without_nested_mode_configuration(self):
        from autobuy.sector.runner import SectorAutoBuy
        from autobuy.sector.config import AppConfig
        cfg=AutoBuyConfig()
        cfg.strategy="chan_f6b"
        default=AppConfig()
        self.assertEqual(default.scan.strategy_mode,"ma20_pullback")
        runner=SectorAutoBuy(cfg,MagicMock(),MagicMock())
        self.assertEqual(runner.cfg.scan.strategy_mode,"chan_f6b")
        self.assertEqual(default.scan.strategy_mode,"ma20_pullback")

    def test_unknown_task_is_rejected(self):
        cfg=AutoBuyConfig()
        cfg.strategy="invalid"
        with self.assertRaises(ValueError):
            cfg.validate()

    def test_chan_command_is_a_direct_cli_option(self):
        sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
        import _launcher
        with patch.object(sys,"argv",["_launcher","chan-autobuy-start","--simulate"]), \
             patch.object(_launcher,"cmd_chan_autobuy_start",return_value=0) as start:
            self.assertEqual(_launcher.main(),0)
        self.assertTrue(start.call_args.args[0].simulate)
