"""尾盘优化补丁回归：独立门禁、最低评分、共振分层和控制台配置。"""

from datetime import datetime
import os
import unittest
from unittest.mock import Mock, patch

import numpy as np
import pandas as pd

import config
from autobuy.sector.chan import ChanScanner, CombinedScanner
from autobuy.sector.config import AppConfig
from autobuy.sector.runner import SectorAutoBuy
from autobuy.sector.scanner import evaluate_market_gate
from autobuy.sector.selector import select_top_n_candidates
from test.test_chan_autobuy import candidate, frame, report, settings
from test.test_sector_formula_samples import _make_cand, _make_pullback_df
from test import test_sector_launcher as launcher_tests


def _bench_df(day: str = "2026-12-11", n: int = 45, rising: bool = True) -> pd.DataFrame:
    dates = pd.bdate_range(end=day, periods=n).strftime("%Y-%m-%d")
    close = np.linspace(1000.0, 1200.0, n) if rising else np.linspace(1200.0, 900.0, n)
    return pd.DataFrame({"date": dates, "close": close})


class TestSectorOptDefaultsAndConfig(unittest.TestCase):
    def test_v13_recommended_defaults(self):
        with patch.dict(
            os.environ,
            {k: "" for k in list(config.SECTOR_AUTOBUY_ENV_FIELDS)},
        ):
            cfg = AppConfig()
        self.assertFalse(cfg.scan.allow_star)
        self.assertTrue(cfg.scan.allow_chinext)
        self.assertEqual(cfg.autobuy.max_total_positions, 5)
        self.assertEqual(cfg.selection.min_total_score, 50.0)
        self.assertEqual(cfg.selection.market_gate_mode, "allA_ma34")
        self.assertEqual(cfg.selection.joint_gate_policy, "independent")
        self.assertEqual(cfg.chan_f6b.market_gate_mode, "miniqmt_ma5")

    def test_new_env_fields_override_and_validate(self):
        raw = config.get_sector_autobuy_config(
            {
                "SECTOR_AUTOBUY_MARKET_GATE": "off",
                "SECTOR_AUTOBUY_CHAN_MARKET_GATE": "allA_ma34",
                "SECTOR_AUTOBUY_MIN_SCORE": "55.5",
                "SECTOR_AUTOBUY_JOINT_GATE_POLICY": "all",
            }
        )
        cfg = AppConfig(raw)
        self.assertEqual(cfg.selection.market_gate_mode, "off")
        self.assertEqual(cfg.chan_f6b.market_gate_mode, "allA_ma34")
        self.assertEqual(cfg.selection.min_total_score, 55.5)
        self.assertEqual(cfg.selection.joint_gate_policy, "all")

        for bad_key, bad_val in (
            ("SECTOR_AUTOBUY_CHAN_MARKET_GATE", "invalid_gate"),
            ("SECTOR_AUTOBUY_CHAN_MARKET_GATE", "off"),
            ("SECTOR_AUTOBUY_MIN_SCORE", "-1"),
            ("SECTOR_AUTOBUY_MIN_SCORE", "105"),
            ("SECTOR_AUTOBUY_MIN_SCORE", "nan"),
            ("SECTOR_AUTOBUY_MIN_SCORE", "inf"),
            ("SECTOR_AUTOBUY_JOINT_GATE_POLICY", "merge_only"),
        ):
            with self.subTest(bad_key=bad_key, bad_val=bad_val):
                bad = config.get_sector_autobuy_config({bad_key: bad_val})
                with self.assertRaises(ValueError):
                    AppConfig(bad)

    def test_saved_off_gate_is_rejected_in_every_tail_mode(self):
        """旧恢复配置中的 off 不得因选股方式不同而静默放行。"""
        for mode in ("ma20_pullback", "chan_f6b", "both"):
            with self.subTest(mode=mode):
                saved = settings(mode)
                saved["chan_f6b"]["market_gate_mode"] = "off"
                with self.assertRaisesRegex(ValueError, "缠论大盘门禁"):
                    AppConfig(saved)
        for gate in ("miniqmt_ma5", "allA_ma34", "both"):
            with self.subTest(gate=gate):
                saved = settings("chan_f6b")
                saved["chan_f6b"]["market_gate_mode"] = gate
                self.assertEqual(AppConfig(saved).chan_f6b.market_gate_mode, gate)


class TestMarketGateOffAndMinScoreSelector(unittest.TestCase):
    def test_market_gate_off_passes_while_keeping_trade_date(self):
        down_bm = {
            "000001": _bench_df("2026-12-11", rising=False),
            "399001": _bench_df("2026-12-11", rising=False),
            "399005": _bench_df("2026-12-11", rising=False),
            "880008": _bench_df("2026-12-11", rising=False),
        }
        res_off = evaluate_market_gate(down_bm, mode="off", enabled=True, expected_trade_date="2026-12-11")
        self.assertTrue(res_off.passed)
        self.assertEqual(res_off.latest_trade_date, "2026-12-11")
        self.assertTrue(res_off.details.get("gate_disabled"))

        res_allA = evaluate_market_gate(down_bm, mode="allA_ma34", enabled=True, expected_trade_date="2026-12-11")
        self.assertFalse(res_allA.passed)

    def test_selector_enforces_min_total_score(self):
        cfg = AppConfig()
        cfg.selection.top_n = 3
        cfg.selection.stock_pool_scope = "resonance_first"
        cfg.selection.min_total_score = 50.0

        # 一级强共振候选得分超过 70，三级弱候选低于 50
        strong = _make_cand("002371", "北方华创", "880491", "半导体", tier=1, atr=7.2, formula="strict+balanced")
        weak_t3 = _make_cand("600150", "中国船舶", "880431", "船舶", tier=3, atr=4.0, formula="balanced")
        weak_t3.v_ratio_15_60 = 1.25
        weak_t3.vol_shrink_ratio = 0.69
        weak_t3.dist_ma20 = 0.025
        weak_t3.candle_pos = 0.2
        weak_t3.best_sector_rs20 = -0.02

        sel = select_top_n_candidates([strong, weak_t3], cfg, set(), set(), set())
        self.assertEqual([c.xt_code for c in sel.selected], ["002371.SZ"])
        self.assertEqual(sel.skipped_counts.get("below_min_score(50)"), 1)


    def test_min_score_boundary_and_disabled_filter(self):
        cfg = AppConfig()
        cfg.selection.top_n = 3
        cfg.selection.max_per_sector = 0
        cfg.selection.stock_pool_scope = "all_stocks"
        candidates = [candidate("000001", score=49.99), candidate("000002", score=50),
                      candidate("600000", score=100)]
        for threshold, expected in ((50.0, {"000002", "600000"}),
                                    (0.0, {"000001", "000002", "600000"}),
                                    (100.0, {"600000"})):
            with self.subTest(threshold=threshold):
                cfg.selection.min_total_score = threshold
                selected = select_top_n_candidates(candidates, cfg, set(), set(), set())
                self.assertEqual({c.xt_code for c in selected.selected}, expected)


class TestChanTierAndCombinedIndependentGate(unittest.TestCase):
    def _chan_scanner(self, sector_df: pd.DataFrame, chan_gate_mode: str = "miniqmt_ma5", down_benchmarks: bool = False):
        cfg_dict = settings("chan_f6b")
        cfg_dict["chan_f6b"]["market_gate_mode"] = chan_gate_mode
        cfg = AppConfig(cfg_dict)
        provider = Mock()
        bars = frame().iloc[:309].copy()
        day = str(bars.iloc[-1]["date"])
        bm = _bench_df(day, n=len(bars), rising=not down_benchmarks)
        provider.fetch_benchmarks.return_value = {
            code: bm.copy() for code in ("000001", "399001", "399005", "880008")
        }
        provider.discover_universes.return_value = (
            [{"sector_code": "880471", "sector_name": "银行", "category": "industry", "is_standard56": True}],
            {"000001": "测试银行"},
        )
        provider.load_sector_stock_mappings.return_value = ({"000001": "880471"}, {})
        s_df = sector_df.copy()
        s_df["date"] = pd.bdate_range(end=day, periods=len(s_df)).strftime("%Y-%m-%d")
        provider.fetch_sectors_daily_parallel.return_value = {"880471": s_df}
        provider.fetch_stocks_daily_fast.return_value = ({"000001": bars}, {})
        return ChanScanner(cfg, provider), datetime.fromisoformat(day + "T14:30:00")

    def test_chan_single_signal_in_bull_sector_gets_tier2_not_tier1(self):
        # 行业单调上涨时属于多头趋势，但没有触发回踩信号
        s_bull = _bench_df("2025-03-07", n=80, rising=True).rename(columns={"close": "c"})
        close = s_bull["c"].to_numpy()
        bull_df = pd.DataFrame(
            {
                "date": s_bull["date"],
                "open": close * 0.995,
                "high": close * 1.005,
                "low": close * 0.99,
                "close": close,
                "volume": np.full(80, 10000.0),
                "amount": np.full(80, 10000000.0),
            }
        )
        scanner, now = self._chan_scanner(bull_df, chan_gate_mode="miniqmt_ma5", down_benchmarks=False)
        res = scanner.run_scan(now)
        self.assertTrue(res.market_gate.passed)
        self.assertEqual(len(res.stock_candidates), 1)
        self.assertEqual(res.stock_candidates[0].resonance_tier, 2)

    def test_chan_triggered_sector_or_dual_signal_gets_tier1(self):
        pb_df = _make_pullback_df(80, peak_today=False)
        scanner, now = self._chan_scanner(pb_df, chan_gate_mode="miniqmt_ma5", down_benchmarks=False)
        res = scanner.run_scan(now)
        self.assertEqual(len(res.stock_candidates), 1)
        self.assertEqual(res.stock_candidates[0].resonance_tier, 1)

    def test_chan_stale_benchmark_still_aborts_even_with_default_gate(self):
        bull_df = _make_pullback_df(80, peak_today=False)
        scanner, now = self._chan_scanner(bull_df, chan_gate_mode="miniqmt_ma5", down_benchmarks=False)
        with self.assertRaises(RuntimeError):
            scanner.run_scan(now + pd.Timedelta(days=1))

    def test_chan_scanner_and_runner_block_when_market_gate_fails(self):
        pb_df = _make_pullback_df(80, peak_today=False)
        scanner, now = self._chan_scanner(pb_df, chan_gate_mode="miniqmt_ma5", down_benchmarks=True)
        res = scanner.run_scan(now)
        self.assertFalse(res.market_gate.passed)
        self.assertGreater(len(res.stock_candidates), 0)
        scanner.cfg.autobuy.simulation_mode = False

        import tempfile
        from autobuy.config import AutoBuyConfig
        from autobuy.store import AutoBuyStore

        with tempfile.TemporaryDirectory() as tmp:
            store = AutoBuyStore(os.path.join(tmp, "autobuy.db"))
            try:
                client = Mock()
                client.get_sector_state.return_value = {
                    "account": "test_acc",
                    "held": set(),
                    "pending": set(),
                    "settings": {"isMonitoring": True, "allowBuy": True, "simulationMode": False},
                }
                runner = SectorAutoBuy(
                    AutoBuyConfig(),
                    store,
                    client,
                    cfg=scanner.cfg,
                    scanner=scanner,
                    clock=lambda: now,
                )
                with patch("autobuy.sector.runner.trade_calendar.is_trading_day", return_value=True), \
                     patch.dict(os.environ, {"QMT_ACCOUNT_ID": ""}):
                    summary = runner.run("test-gate-block")
            finally:
                store.close()
        self.assertEqual(summary["status"], "market_gate_blocked")
        self.assertFalse(summary["simulation_mode"])
        self.assertEqual(summary["bought"], [])
        client.buy_sector.assert_not_called()

    def test_combined_independent_gate_strips_blocked_and_keeps_passing(self):
        cfg = AppConfig(settings("both"))
        cfg.selection.joint_gate_policy = "independent"

        pb_cand = candidate("002371", score=82)
        pb_cand.formula_matched = "strict"
        pb_cand.details = {}
        ch_cand = candidate("000001", score=78)

        # 场景一：回踩策略门禁阻断，保留缠论策略候选
        r1, r2 = report([pb_cand]), report([ch_cand])
        r1.market_gate.passed, r2.market_gate.passed = False, True
        scanners = [Mock(), Mock()]
        scanners[0].run_scan.return_value, scanners[1].run_scan.return_value = r1, r2
        merged = CombinedScanner(cfg, scanners=scanners).run_scan(datetime(2026, 12, 11, 14, 30))
        self.assertTrue(merged.market_gate.passed)
        self.assertEqual([c.xt_code for c in merged.stock_candidates], ["000001"])
        self.assertEqual(merged.market_gate.details["blocked_strategies"], ["ma20_pullback"])

        # 场景二：两路门禁均阻断，整体不通过且候选为空
        r1b, r2b = report([pb_cand]), report([ch_cand])
        r1b.market_gate.passed, r2b.market_gate.passed = False, False
        scanners[0].run_scan.return_value, scanners[1].run_scan.return_value = r1b, r2b
        merged_blocked = CombinedScanner(cfg, scanners=scanners).run_scan(datetime(2026, 12, 11, 14, 30))
        self.assertFalse(merged_blocked.market_gate.passed)
        self.assertEqual(merged_blocked.stock_candidates, [])

        # 场景三：两路放行且候选重叠，增加联合评分并升级为一级共振
        ch_overlap = candidate("002371", score=80)
        r1c, r2c = report([pb_cand]), report([ch_overlap])
        r1c.market_gate.passed, r2c.market_gate.passed = True, True
        scanners[0].run_scan.return_value, scanners[1].run_scan.return_value = r1c, r2c
        merged_ov = CombinedScanner(cfg, scanners=scanners).run_scan(datetime(2026, 12, 11, 14, 30))
        self.assertEqual(len(merged_ov.stock_candidates), 1)
        self.assertEqual(merged_ov.stock_candidates[0].total_score, 90.0)
        self.assertEqual(merged_ov.stock_candidates[0].resonance_tier, 1)


    def test_default_gate_still_rejects_missing_benchmarks(self):
        scanner, now = self._chan_scanner(_make_pullback_df(80, peak_today=False))
        scanner.provider.fetch_benchmarks.return_value = {}
        with self.assertRaises(RuntimeError):
            scanner.run_scan(now)

    def test_default_gate_still_excludes_stale_stock_bars(self):
        scanner, now = self._chan_scanner(_make_pullback_df(80, peak_today=False))
        frames, stats = scanner.provider.fetch_stocks_daily_fast.return_value
        stale = frames["000001"].copy()
        stale.loc[stale.index[-1], "date"] = str(stale["date"].iloc[-2])
        scanner.provider.fetch_stocks_daily_fast.return_value = ({"000001": stale}, stats)

        result = scanner.run_scan(now)

        self.assertEqual(result.stock_candidates, [])
        self.assertEqual(result.provider_stats["analysis"]["invalid_or_stale"], 1)


class TestLauncherNewFields(unittest.TestCase):
    def setUp(self):
        self.harness = launcher_tests.TestSectorLauncher()
        self.harness.setUp()
        self.addCleanup(self.harness.doCleanups)

    def test_launcher_saves_and_validates_v13_fields(self):
        launcher = launcher_tests.launcher

        launcher._save_sector_config("SECTOR_AUTOBUY_CHAN_MARKET_GATE", "allA_ma34")
        launcher._save_sector_config("SECTOR_AUTOBUY_MIN_SCORE", "52")
        launcher._save_sector_config("SECTOR_AUTOBUY_JOINT_GATE_POLICY", "independent")
        cfg = launcher._sector_config()
        self.assertEqual(cfg.chan_f6b.market_gate_mode, "allA_ma34")
        self.assertEqual(cfg.selection.min_total_score, 52.0)
        self.assertEqual(cfg.selection.joint_gate_policy, "independent")

        with self.assertRaises(ValueError):
            launcher._save_sector_config("SECTOR_AUTOBUY_CHAN_MARKET_GATE", "off")
        with self.assertRaises(ValueError):
            launcher._save_sector_config("SECTOR_AUTOBUY_MIN_SCORE", "150")
        with self.assertRaises(ValueError):
            launcher._save_sector_config("SECTOR_AUTOBUY_JOINT_GATE_POLICY", "invalid")

    def test_rejected_off_keeps_environment_and_file_unchanged(self):
        """无效门禁输入不能改写已验证的配置。"""
        launcher = launcher_tests.launcher
        launcher._save_sector_config("SECTOR_AUTOBUY_CHAN_MARKET_GATE", "miniqmt_ma5")
        before = self.harness.env_path.read_bytes()
        before_gate = os.environ.get("SECTOR_AUTOBUY_CHAN_MARKET_GATE")

        with self.assertRaisesRegex(ValueError, "缠论大盘门禁"):
            launcher._save_sector_config("SECTOR_AUTOBUY_CHAN_MARKET_GATE", "off")

        self.assertEqual(self.harness.env_path.read_bytes(), before)
        self.assertEqual(os.environ.get("SECTOR_AUTOBUY_CHAN_MARKET_GATE"), before_gate)


if __name__ == "__main__":
    unittest.main()
