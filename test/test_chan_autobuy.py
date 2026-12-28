"""缠论选股：规则、模式合并、缓存就绪及无人值守标签回归。"""
import copy
import contextlib
from datetime import datetime, timedelta
import json
import logging
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import numpy as np
import pandas as pd

import config
from autobuy.sector.config import AppConfig
from autobuy.sector.scanner import StockCandidate, ScanReport, MarketGateResult


def settings(mode="chan_f6b"):
    raw = copy.deepcopy(config.SECTOR_AUTOBUY_CONFIG)
    raw["scan"]["strategy_mode"] = mode
    return raw


def frame():
    rng = np.random.RandomState(11)
    close = 20 + np.cumsum(rng.normal(0, 1, 400))
    close = close - close.min() + 5
    opened = np.r_[close[0], close[:-1]]
    return pd.DataFrame(dict(date=pd.bdate_range("2024-01-01", periods=len(close)).strftime("%Y-%m-%d"),
        open=opened, high=np.maximum(opened, close)+0.1, low=np.minimum(opened, close)-0.1,
        close=close, volume=np.full(len(close), 100000.0), amount=close*100000))


def candidate(code="000001.SZ", score=80):
    return StockCandidate(pure_code=code[:6], xt_code=code, stock_name="测试",
        trade_date="2026-12-11", close=10, pct_chg_1d=0.03, dist_ma20=0,
        surge_atr=0, surge_pct=0.08, v_ratio_15_60=1.5, vol_shrink_ratio=0,
        candle_pos=0.9, formula_matched="缠论:线段买点", industry_code="880471",
        industry_name="银行", resonance_tier=2, total_score=score,
        details={"strategy":"chan_f6b","precomputed_score":score})


def report(candidates):
    return ScanReport("test", "2026-12-11 14:30:00", "2026-12-11 14:30:01", 1,
        "2026-12-11", MarketGateResult(True,"miniqmt_ma5","2026-12-11"),
        8, [], [], 100, candidates, {})


class TestChanConfiguration(unittest.TestCase):
    def test_mode_defaults_and_chinese_labels(self):
        from autobuy.sector.chan import strategy_label
        self.assertEqual(AppConfig().scan.strategy_mode, "ma20_pullback")
        self.assertEqual(strategy_label(AppConfig(settings())), "缠论")
        self.assertIn("缠论", strategy_label(AppConfig(settings("both"))))

    def test_invalid_mode_and_industry_are_rejected(self):
        for mode in ("wrong", ""):
            with self.assertRaises(ValueError):
                AppConfig(settings(mode))
        raw = settings()
        raw["chan_f6b"]["allowed_industries"] = ["不存在"]
        with self.assertRaises(ValueError):
            AppConfig(raw)

    def test_chan_cache_has_independent_800_bar_configuration(self):
        from autobuy.sector.chan import scanner_configs
        cfg = AppConfig(settings("both"))
        first, second = scanner_configs(cfg)
        self.assertEqual(first.scan.kline_count, config.SECTOR_AUTOBUY_CONFIG["scan"]["kline_count"])
        self.assertEqual(second.scan.kline_count, 800)
        self.assertNotEqual(first.scan.history_cache_path, second.scan.history_cache_path)
        self.assertEqual(cfg.scan.kline_count, first.scan.kline_count)

    def test_precomputed_score_is_used_only_for_chan_and_clamped(self):
        from autobuy.sector.selector import score_stock_candidate
        for score in (-1, 80, 101):
            self.assertEqual(score_stock_candidate(candidate(score=score)), max(0,min(100,score)))
        invalid = candidate()
        invalid.details["precomputed_score"] = float("nan")
        with self.assertRaises(ValueError):
            score_stock_candidate(invalid)


class TestChanAlgorithm(unittest.TestCase):
    def test_industry_names_match_archive_eight_sectors(self):
        from autobuy.sector.chan import resolve_allowed_industry_codes
        cfg = AppConfig(settings())
        self.assertEqual(resolve_allowed_industry_codes(cfg.chan_f6b.allowed_industries),
                         {"880471","880414","880465","880454","880473","880372","880459","880431"})

    def test_bearish_and_short_history_cannot_emit_signal(self):
        from autobuy.sector.chan import evaluate_chan_f6b_today
        cfg = AppConfig(settings()).chan_f6b
        self.assertFalse(evaluate_chan_f6b_today("000001", frame().head(20), cfg)["hit"])
        bars = frame()
        bars.loc[len(bars)-1,"open"] = bars.iloc[-1]["close"]+1
        self.assertFalse(evaluate_chan_f6b_today("000001", bars, cfg)["hit"])

    def test_f6b_avoids_unused_bollinger_calculation(self):
        from autobuy.sector.chan import evaluate_chan_f6b_today
        from autobuy.sector.vendor.chan_py.Math.BOLL import BollModel
        with patch.object(BollModel, "add", side_effect=AssertionError("F6b 不使用布林带")):
            value = evaluate_chan_f6b_today(
                "000001", frame().iloc[:309], AppConfig(settings()).chan_f6b)
        self.assertTrue(value["hit"])

    def test_all_signal_fields_equal_with_original_bollinger_metrics(self):
        from autobuy.sector.chan import evaluate_chan_f6b_today
        from autobuy.sector.vendor.chan_py.KLine.KLine_Unit import CKLine_Unit
        from autobuy.sector.vendor.chan_py.Math.BOLL import BollModel
        original = CKLine_Unit.set_metric
        def with_bollinger(klu, models):
            # 还原原版附带指标，逐字段核对真实双快照结果。
            if not any(isinstance(model, BollModel) for model in models):
                models.append(BollModel())
            return original(klu, models)
        cfg = AppConfig(settings()).chan_f6b
        bars = frame()
        for size in (308, 309, 310, 350, 400):
            for strict in (False, True):
                cfg.bi_strict = strict
                with self.subTest(size=size, strict=strict):
                    sample = bars.iloc[:size].copy()
                    untouched = sample.copy(deep=True)
                    actual = evaluate_chan_f6b_today("000001", sample, cfg)
                    with patch.object(CKLine_Unit, "set_metric", with_bollinger):
                        expected = evaluate_chan_f6b_today("000001", sample, cfg)
                    self.assertEqual(actual, expected)
                    pd.testing.assert_frame_equal(sample, untouched)

    def test_real_engine_imports_are_namespaced_on_python39(self):
        from autobuy.sector.vendor.chan_py.Chan import CChan
        from autobuy.sector.vendor.chan_py.Common.CEnum import KL_TYPE
        from autobuy.sector.chan import evaluate_chan_f6b_today
        result = evaluate_chan_f6b_today("000001", frame(), AppConfig(settings()).chan_f6b)
        self.assertIsInstance(result["hit"], bool)
        self.assertIsNotNone(CChan)
        self.assertIsNotNone(KL_TYPE)

    def test_confirmation_threshold_and_no_repeat_use_actual_engine(self):
        from autobuy.sector.chan import evaluate_chan_f6b_today
        cfg = AppConfig(settings()).chan_f6b
        bars = frame()
        index = 309
        value = evaluate_chan_f6b_today("000001", bars.iloc[:index].copy(), cfg)
        self.assertTrue(value["hit"], "固定序列必须覆盖真实缠论类一买确认")
        self.assertTrue(value["has_t1p"])
        self.assertEqual(value["pivot_date"], "2025-03-05")
        self.assertEqual(value["total_score"], 64.04)
        stricter = copy.copy(cfg)
        stricter.min_strong_fx_ratio = value["premium_over_pivot"]+0.02
        self.assertFalse(evaluate_chan_f6b_today("000001", bars.iloc[:index].copy(),stricter)["hit"])
        self.assertEqual(value["trade_date"], bars.iloc[index-1]["date"])
        if index < len(bars):
            tomorrow = evaluate_chan_f6b_today("000001",bars.iloc[:index+1].copy(),cfg)
            if tomorrow["hit"]:
                self.assertNotEqual((value["pivot_date"],value["formula_matched"]),
                                    (tomorrow["pivot_date"],tomorrow["formula_matched"]))


class TestChanCombined(unittest.TestCase):
    def test_both_modes_merge_same_stock_once_and_keep_chan_evidence(self):
        from autobuy.sector.chan import CombinedScanner
        cfg = AppConfig(settings("both"))
        first = candidate(score=70)
        first.details = {}
        first.formula_matched = "balanced"
        second = candidate(score=80)
        old, chan = Mock(), Mock()
        old.run_scan.return_value, chan.run_scan.return_value = report([first]), report([second])
        result = CombinedScanner(cfg, scanners=[old,chan]).run_scan(datetime(2026,12,11,14,30))
        self.assertEqual(len(result.stock_candidates),1)
        self.assertEqual(result.stock_candidates[0].total_score,90)
        self.assertIn("缠论", result.stock_candidates[0].formula_matched)


class TestChanRuntime(unittest.TestCase):
    def setUp(self):
        from test.test_autobuy_unattended import TestUnattendedRuntime
        from autobuy.runtime import AutoBuyRuntime
        self.harness = TestUnattendedRuntime()
        self.harness.setUp()
        self.addCleanup(self.harness.doCleanups)
        self.harness.runtime.__exit__(None,None,None)
        self.harness.sector.scan.strategy_mode = "both"
        self.harness.sector.chan_f6b.history_cache_path = str(self.harness.root/"cache"/"chan.pkl")
        self.runtime = AutoBuyRuntime(self.harness.cfg, self.harness.sector,
            root=self.harness.root,clock=lambda:self.harness.now,client=self.harness.client)
        self.runtime.__enter__()
        self.addCleanup(lambda:self.runtime.__exit__(None,None,None))

    def ready(self, cfg):
        import hashlib,pickle
        from autobuy.runtime import write_json,cache_signature
        path = Path(cfg.scan.history_cache_path)
        path.parent.mkdir(exist_ok=True)
        payload=pickle.dumps({})
        path.write_bytes(payload)
        write_json(str(path)+".meta.json",dict(
            schema_version=config.AUTOBUY_CACHE_SCHEMA_VERSION,ready=True,volume_unit="shares",
            sha256=hashlib.sha256(payload).hexdigest(),asof="2026-12-09",data_signature=cache_signature(cfg)))

    def test_joint_requires_both_independent_valid_caches(self):
        from autobuy.sector.chan import scanner_configs
        first,second=scanner_configs(self.harness.sector)
        self.ready(first)
        self.assertFalse(self.runtime.cache_ready())
        self.ready(second)
        self.assertTrue(self.runtime.cache_ready())
        self.assertEqual(len(self.runtime.state["cache"]["parts"]),2)
        Path(second.scan.history_cache_path).write_bytes(b"corrupted")
        self.assertFalse(self.runtime.cache_ready())

    def test_industry_mapping_change_invalidates_only_chan_cache(self):
        from autobuy.sector.chan import scanner_configs
        from autobuy.sector.provider import T_PREFIX_TO_880
        with patch.dict(T_PREFIX_TO_880, {'T0302': '880367'}):
            for cfg in scanner_configs(self.harness.sector):
                self.ready(cfg)
            self.assertTrue(self.runtime.cache_ready())
        self.assertFalse(self.runtime.cache_ready())
        parts = self.runtime.state['cache']['parts']
        self.assertTrue(parts['尾盘板块共振']['ready'])
        self.assertFalse(parts['缠论']['ready'])

    def test_changed_chan_parameters_invalidate_only_chan_cache(self):
        from autobuy.sector.chan import scanner_configs
        for cfg in scanner_configs(self.harness.sector):
            self.ready(cfg)
        self.assertTrue(self.runtime.cache_ready())
        self.harness.sector.chan_f6b.min_strong_fx_ratio=0.1
        self.assertFalse(self.runtime.cache_ready())
        parts=self.runtime.state["cache"]["parts"]
        self.assertTrue(parts["尾盘板块共振"]["ready"])
        self.assertFalse(parts["缠论"]["ready"])

    def test_profile_and_status_keep_selection_and_chinese_label(self):
        from autobuy.runtime import read_json
        self.runtime.save_profile()
        profile=read_json(self.runtime.profile_path)
        self.assertEqual(profile["sector_settings"]["scan"]["strategy_mode"],"both")
        self.assertEqual(profile["sector_settings"]["chan_f6b"]["chan_kline_count"],800)
        self.assertIn("缠论",self.runtime.state["strategy_label"])

    def test_chinese_result_and_progress_logs(self):
        with self.assertLogs("autobuy.runtime",level=logging.INFO) as captured:
            self.runtime.log_task_result("buy",{"status":"completed","bought":[]},None)
            self.runtime.log_task_result("buy",{"status":"failed","error":"测试失败"},None)
            self.runtime.log_task_result("prewarm",{"status":"cache_not_ready"},None)
            self.runtime.log_progress({"phase":"chan","completed":1,"total":1})
        self.assertTrue(all("缠论" in message for message in captured.output))


class TestChanPipeline(unittest.TestCase):
    def test_sector_runner_reuses_simulation_dedup_and_audit(self):
        from autobuy.config import AutoBuyConfig
        from autobuy.sector.runner import SectorAutoBuy
        from autobuy.store import AutoBuyStore
        with tempfile.TemporaryDirectory() as temporary, contextlib.ExitStack() as resources:
            store=AutoBuyStore(str(Path(temporary)/"autobuy.db"))
            resources.callback(store.close)
            cfg=AppConfig(settings())
            web=AutoBuyConfig(simulation_mode=True)
            client=Mock()
            client.get_sector_state.return_value=dict(account="CHAN_TEST",held=set(),pending=set(),
                settings=dict(isMonitoring=True,allowBuy=True,simulationMode=False))
            scanner=Mock()
            scanner.run_scan.return_value=report([candidate()])
            now=datetime(2026,12,11,14,30)
            app=SectorAutoBuy(web,store,client,cfg=cfg,scanner=scanner,clock=lambda:now)
            with patch("autobuy.sector.runner.trade_calendar.is_trading_day",return_value=True), \
                 patch.dict("os.environ",{"QMT_ACCOUNT_ID":""}):
                first=app.run("daily-14:30")
                second=app.run("daily-14:30")
            self.assertEqual(first["strategy_label"],"缠论")
            self.assertEqual(first["bought"],["000001.SZ"])
            self.assertEqual(second["status"],"duplicate_slot")
            client.buy_sector.assert_not_called()

    def test_control_configuration_exposes_chan_without_changing_default(self):
        from autobuy.sector.chan import strategy_label
        cfg=AppConfig(config.get_sector_autobuy_config({"SECTOR_AUTOBUY_STRATEGY_MODE":"chan_f6b",
            "SECTOR_AUTOBUY_CHAN_STRENGTH":"0.08","SECTOR_AUTOBUY_CHAN_BARS":"800"}))
        self.assertEqual(strategy_label(cfg),"缠论")
        self.assertEqual(cfg.chan_f6b.min_strong_fx_ratio,0.08)
        self.assertEqual(config.SECTOR_AUTOBUY_CONFIG["scan"]["strategy_mode"],"ma20_pullback")


class TestChanScanner(unittest.TestCase):
    def scanner(self, bars=None, day=None):
        from autobuy.sector.chan import ChanScanner
        cfg=AppConfig(settings())
        provider=Mock()
        bars = frame().iloc[:309].copy() if bars is None else bars.copy()
        day=day or bars.iloc[-1]["date"]
        rising=bars.copy()
        rising["date"]=pd.bdate_range(end=day,periods=len(rising)).strftime("%Y-%m-%d")
        rising["close"]=np.linspace(10,30,len(rising))
        provider.fetch_benchmarks.return_value={code:rising for code in ("000001","399001","399005")}
        provider.discover_universes.return_value=(
            [{"sector_code":"880471","sector_name":"银行","category":"industry","is_standard56":True}],
            {"000001":"测试银行","000333":"测试化工"})
        provider.load_sector_stock_mappings.return_value=({"000001":"880471","000333":"880335"},{})
        provider.fetch_sectors_daily_parallel.return_value={}
        provider.fetch_stocks_daily_fast.return_value=({"000001":bars},{})
        return ChanScanner(cfg,provider),provider,datetime.fromisoformat(day+"T14:30:00")

    def test_actual_scanner_uses_real_signal_and_industry_whitelist(self):
        scanner,provider,now=self.scanner()
        result=scanner.run_scan(now)
        self.assertTrue(result.market_gate.passed)
        self.assertEqual([c.xt_code for c in result.stock_candidates],["000001.SZ"])
        self.assertEqual(provider.fetch_stocks_daily_fast.call_args.args[0],{"000001":"测试银行"})
        self.assertEqual(result.stock_candidates[0].details["pivot_date"],"2025-03-05")
        self.assertIn("缠论",result.stock_candidates[0].formula_matched)

    def test_stale_stock_and_dropped_latest_bar_cannot_trade(self):
        scanner,provider,now=self.scanner(day="2025-03-07")
        self.assertEqual(scanner.run_scan(now).stock_candidates,[])
        bars=frame().iloc[:309].copy()
        bars.loc[bars.index[-1],"close"]=float("nan")
        scanner,provider,now=self.scanner(bars)
        self.assertEqual(scanner.run_scan(now).stock_candidates,[])

    def test_stale_benchmark_aborts(self):
        scanner,provider,now=self.scanner()
        with self.assertRaises(RuntimeError):
            scanner.run_scan(now+timedelta(days=1))

    def test_nonfinite_current_bar_cannot_produce_buy(self):
        from autobuy.sector.chan import evaluate_chan_f6b_today
        bars=frame().iloc[:309].copy()
        bars.loc[bars.index[-1],"high"]=float("inf")
        self.assertFalse(evaluate_chan_f6b_today("000001",bars,AppConfig(settings()).chan_f6b)["hit"])

    def test_joint_date_mismatch_is_rejected(self):
        from autobuy.sector.chan import CombinedScanner
        old,chan=Mock(),Mock()
        first,second=report([]),report([])
        second.trade_date="2026-12-10"
        old.run_scan.return_value,chan.run_scan.return_value=first,second
        with self.assertRaises(RuntimeError):
            CombinedScanner(AppConfig(settings("both")),scanners=[old,chan]).run_scan()


class TestChanWorker(unittest.TestCase):
    setUp = TestChanRuntime.setUp
    ready = TestChanRuntime.ready

    def test_readonly_worker_prewarms_both_and_scans_real_chan_signal(self):
        import sys
        self.runtime.worker_command=[sys.executable,str(Path(__file__).with_name("chan_worker_fixture.py"))]
        self.assertTrue(self.runtime.run_data_job("prewarm","manual-test"))
        self.assertTrue(self.runtime.cache_ready())
        with self.assertLogs("autobuy.runtime",level=logging.INFO) as captured:
            result=self.runtime.worker("scan",timeout=15)
        self.assertEqual([row.xt_code for row in result.stock_candidates],["000001.SZ"])
        self.assertIn("缠论",result.stock_candidates[0].formula_matched)
        self.assertTrue(self.runtime.state["cache"]["ready"])
        self.assertIsNone(self.runtime._process)
        self.assertIn("缠论",str(captured.output))

    def test_unknown_submission_is_shared_when_selection_changes(self):
        self.runtime.cfg.simulation_mode = False
        self.harness.sector.autobuy.simulation_mode = False
        from autobuy.sector.chan import scanner_configs
        for cfg in scanner_configs(self.harness.sector):
            self.ready(cfg)
        self.assertIsNotNone(self.runtime.prepare_buy("daily-14:30"))
        self.runtime.before_submit("000001","same-unknown-request")
        self.runtime.finish_buy({"status":"failed"},retry=True)
        self.harness.sector.scan.strategy_mode="chan_f6b"
        self.assertIsNone(self.runtime.prepare_buy("daily-14:30"))
        self.assertEqual(len(self.runtime.store.unresolved_attempts(self.runtime.account)),1)


class TestChanConsole(unittest.TestCase):
    def setUp(self):
        from test.test_sector_launcher import TestSectorLauncher
        self.harness=TestSectorLauncher()
        self.harness.setUp()
        self.addCleanup(self.harness.doCleanups)

    def test_selection_menu_saves_chan_and_keeps_credentials(self):
        from test.test_sector_launcher import launcher
        with patch.object(launcher,"input",side_effect=["h","chan_f6b","b"]):
            self.assertEqual(launcher.cmd_autobuy_config(None),0)
        self.assertEqual(launcher._sector_config().scan.strategy_mode,"chan_f6b")
        self.assertIn("QMT_API_TOKEN=fixture-token",
                      self.harness.env_path.read_text(encoding="utf-8"))
        self.assertIn("缠论",self.harness.stdout.getvalue())

    def test_chan_start_has_chinese_label_and_correct_child_configuration(self):
        import argparse
        from unittest.mock import MagicMock
        from test.test_sector_launcher import launcher
        launcher._save_sector_config("SECTOR_AUTOBUY_STRATEGY_MODE","chan_f6b")
        with patch.object(launcher.subprocess,"Popen",return_value=MagicMock(pid=4321)) as spawn:
            self.assertEqual(launcher.cmd_sector_autobuy_start(argparse.Namespace(simulate=True)),0)
        self.assertEqual(spawn.call_args.kwargs["env"]["SECTOR_AUTOBUY_STRATEGY_MODE"],"chan_f6b")
        self.assertIn("策略=缠论",self.harness.stdout.getvalue())

    def test_invalid_chan_configuration_is_not_written(self):
        from test.test_sector_launcher import launcher
        original=self.harness.env_path.read_bytes()
        for key,value in (("SECTOR_AUTOBUY_STRATEGY_MODE","unknown"),
                          ("SECTOR_AUTOBUY_CHAN_STRENGTH","nan"),
                          ("SECTOR_AUTOBUY_CHAN_BARS","119")):
            with self.subTest(key=key):
                with self.assertRaises(ValueError):
                    launcher._save_sector_config(key,value)
                self.assertEqual(self.harness.env_path.read_bytes(),original)


class TestChanSegmentSignal(unittest.TestCase):
    def test_real_segment_buy_and_disable_switch(self):
        from autobuy.sector.chan import evaluate_chan_f6b_today
        rng=np.random.RandomState(19)
        close=20+np.cumsum(rng.normal(0,1,700))
        close=close-close.min()+5
        opened=np.r_[close[0],close[:-1]]
        bars=pd.DataFrame(dict(
            date=pd.bdate_range("2020-01-01",periods=700).strftime("%Y-%m-%d"),
            open=opened,high=np.maximum(opened,close)+0.1,
            low=np.minimum(opened,close)-0.1,close=close,volume=100000.,amount=close*100000))
        cfg=AppConfig(settings()).chan_f6b
        value=evaluate_chan_f6b_today("300001",bars.iloc[:569],cfg)
        self.assertTrue(value["hit"])
        self.assertTrue(value["has_seg_bsp"])
        self.assertEqual(value["formula_matched"],"缠论:线段买点")
        self.assertEqual(value["pivot_date"],"2022-03-04")
        self.assertEqual(value["total_score"],82.1)
        disabled=copy.copy(cfg)
        disabled.include_seg_bsp=False
        self.assertFalse(evaluate_chan_f6b_today("300001",bars.iloc[:569],disabled)["hit"])
        next_day=evaluate_chan_f6b_today("300001",bars.iloc[:570],cfg)
        if next_day["hit"]:
            self.assertNotEqual((value["pivot_date"],value["formula_matched"]),
                                (next_day["pivot_date"],next_day["formula_matched"]))
