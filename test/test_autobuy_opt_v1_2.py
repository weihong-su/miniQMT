"""自动买入优化补丁回归：日期顺序、筛选边界、指数门禁、评分和盘中均线。"""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import pandas as pd

FILES_ROOT = str(Path(__file__).resolve().parents[1])
from autobuy.config import AutoBuyConfig, load_config
from autobuy.filter import (
    BuyConditionFilter,
    MarketIndexFilter,
    score_candidate_reason,
)


def _make_dm(quote=None, df=None, detail=None):
    dm = MagicMock()
    dm.get_latest_data.return_value = quote
    dm.download_history_data.return_value = df
    dm._adjust_stock.side_effect = lambda c: c if "." in c else c + ".SH"
    dm.xt.get_instrument_detail.return_value = detail or {}
    return dm


def _make_sorted_uptrend_df(n: int = 30, desc: bool = False) -> pd.DataFrame:
    dates = pd.bdate_range("2026-04-01", periods=n).strftime("%Y-%m-%d").tolist()
    closes = [9.50 + 0.04 * i for i in range(n)]  # 收盘价从 9.50 平稳升至 10.66
    vols = [1000.0] * (n - 1) + [1500.0]  # 最近已收盘日量比为 1.5
    df = pd.DataFrame({"date": dates, "close": closes, "volume": vols})
    if desc:
        return df.iloc[::-1].reset_index(drop=True)
    return df


class TestBugfixesAndOptA2(unittest.TestCase):
    def test_01_backward_compat_python_defaults_and_cfg_presets(self):
        raw = AutoBuyConfig()
        self.assertAlmostEqual(raw.min_price_to_ma20_deviation, -0.03)
        self.assertAlmostEqual(raw.max_price_to_ma20_deviation, 0.05)
        self.assertEqual(raw.recent_volume_ratio_days, 2)
        self.assertEqual(raw.min_index_ma5_up_count, 1)
        self.assertEqual(raw.selection_mode, "random")
        cfg = load_config(os.path.join(FILES_ROOT, "autobuy", "miniqmt_autobuy.opta2.cfg"))
        self.assertEqual(cfg.min_index_ma5_up_count, 2)
        self.assertAlmostEqual(cfg.min_turnover_rate, 0.03)
        self.assertAlmostEqual(cfg.max_turnover_rate, 0.15)
        self.assertEqual(cfg.recent_volume_ratio_days, 1)
        self.assertAlmostEqual(cfg.max_today_volume_ratio, 1.50)
        self.assertTrue(cfg.enable_pct_change)
        self.assertAlmostEqual(cfg.min_pct_change, 0.00)
        self.assertAlmostEqual(cfg.max_pct_change, 0.055)
        self.assertAlmostEqual(cfg.max_upper_shadow_ratio, 0.40)
        self.assertTrue(cfg.require_ma8_gt_ma20)
        self.assertAlmostEqual(cfg.min_price_to_ma20_deviation, 0.01)
        self.assertAlmostEqual(cfg.max_20d_return, 0.25)
        self.assertTrue(cfg.use_intraday_ma)
        self.assertEqual(cfg.selection_mode, "score")
        self.assertEqual(cfg.mode, "daily")
        cfg_chan = load_config(os.path.join(FILES_ROOT, "autobuy", "miniqmt_autobuy.chan_aligned.cfg"))
        self.assertEqual(cfg_chan.latest_n_dates, 5)
        self.assertAlmostEqual(cfg_chan.min_turnover_rate, 0.02)

    def test_02_descending_tushare_sort_bug_fixed_in_stock_and_index_filters(self):
        cfg = AutoBuyConfig()
        cfg.recent_volume_ratio_days = 1
        df_asc = _make_sorted_uptrend_df(30, desc=False)
        df_desc = _make_sorted_uptrend_df(30, desc=True)
        quote = {"lastPrice": 10.65, "lastClose": 10.50, "open": 10.52, "high": 10.68, "low": 10.48, "volume": 1000}
        detail = {"FloatVolume": 1_000_000, "UpStopPrice": 11.55}

        ok_asc, r_asc = BuyConditionFilter(cfg, _make_dm(quote, df_asc, detail)).check("600000")
        ok_desc, r_desc = BuyConditionFilter(cfg, _make_dm(quote, df_desc, detail)).check("600000")
        self.assertTrue(ok_asc, r_asc)
        self.assertTrue(ok_desc, r_desc)
        self.assertAlmostEqual(r_asc["ma8"], r_desc["ma8"], places=4)
        self.assertAlmostEqual(r_asc["ma20"], r_desc["ma20"], places=4)
        n_idx = 90
        dates_idx = pd.bdate_range("2026-01-01", periods=n_idx).strftime("%Y-%m-%d").tolist()
        closes_idx = [4000.0 - 10 * i for i in range(84)] + [3170.0, 3190.0, 3210.0, 3230.0, 3250.0, 3280.0]
        idx_desc = pd.DataFrame({"date": dates_idx, "close": closes_idx}).iloc[::-1].reset_index(drop=True)
        dm_idx = MagicMock()
        dm_idx.download_history_data.return_value = idx_desc
        ok_m, r_m = MarketIndexFilter(dm_idx, index_codes=("999999",)).check()
        self.assertTrue(ok_m, r_m)
        self.assertTrue(r_m["details"]["999999"]["ma5_up"])

    def test_03_market_index_min_up_count_2(self):
        down = pd.DataFrame({"close": [10, 9, 8, 7, 6, 5]})
        up = pd.DataFrame({"close": [1, 2, 3, 4, 5, 6]})
        dm = MagicMock()
        dm.download_history_data.side_effect = [up, down, down]
        ok_2, r_2 = MarketIndexFilter(dm, min_up_count=2).check()
        self.assertFalse(ok_2)
        self.assertEqual(r_2["passed_count"], 1)

        dm.download_history_data.side_effect = [up, down, up]
        ok_pass, r_pass = MarketIndexFilter(dm, min_up_count=2).check()
        self.assertTrue(ok_pass)
        self.assertEqual(r_pass["passed_count"], 2)
        self.assertEqual(r_pass["passed_indices"], ["999999", "399005"])

    def test_04_opta2_boundary_filters_and_intraday_ma(self):
        cfg = load_config(os.path.join(FILES_ROOT, "autobuy", "miniqmt_autobuy.opta2.cfg"))
        df = _make_sorted_uptrend_df(30, desc=False)
        base_q = {"lastPrice": 10.75, "lastClose": 10.66, "open": 10.68, "high": 10.78, "low": 10.64, "volume": 800}
        detail = {"FloatVolume": 1_000_000, "UpStopPrice": 11.73}  # 当日换手率为 8%

        ok, r = BuyConditionFilter(cfg, _make_dm(base_q, df, detail)).check("600000")
        self.assertTrue(ok, r)
        self.assertGreater(r["score"], 60.0)
        q_high_turn = dict(base_q, volume=2000)  # 当日换手率为 20%
        ok_t, r_t = BuyConditionFilter(cfg, _make_dm(q_high_turn, df, detail)).check("600000")
        self.assertFalse(ok_t)
        self.assertTrue(any("15.00%" in x for x in r_t["failed"]))
        q_vr = dict(base_q, volume=1800)
        ok_v, r_v = BuyConditionFilter(cfg, _make_dm(q_vr, df, detail)).check("600000")
        self.assertFalse(ok_v)
        self.assertTrue(any("当日量比" in x for x in r_v["failed"]))
        q_red = dict(base_q, lastPrice=10.55, lastClose=10.66)
        ok_r, r_r = BuyConditionFilter(cfg, _make_dm(q_red, df, detail)).check("600000")
        self.assertFalse(ok_r)
        self.assertTrue(any("涨幅" in x for x in r_r["failed"]))
        q_shadow = dict(base_q, lastPrice=10.75, open=10.70, high=11.10, low=10.65)
        ok_s, r_s = BuyConditionFilter(cfg, _make_dm(q_shadow, df, detail)).check("600000")
        self.assertFalse(ok_s)
        self.assertTrue(any("上影线占比" in x for x in r_s["failed"]))
        df_chase = df.copy()
        df_chase.loc[df_chase.index[-21], "close"] = 7.0
        ok_c, r_c = BuyConditionFilter(cfg, _make_dm(base_q, df_chase, detail)).check("600000")
        self.assertFalse(ok_c)
        self.assertTrue(any("20日涨幅" in x for x in r_c["failed"]))

    def test_05_score_ranking(self):
        r_good = {"price_to_ma20_deviation": 0.03, "pct_change": 0.015, "body_yang": True,
                  "upper_shadow_ratio": 0.10, "today_volume_ratio": 0.80, "ma8_gt_ma20": True, "turnover_rate": 0.06}
        r_weak = {"price_to_ma20_deviation": 0.049, "pct_change": 0.052, "body_yang": False,
                  "upper_shadow_ratio": 0.39, "today_volume_ratio": 1.30, "ma8_gt_ma20": True, "turnover_rate": 0.14}
        self.assertGreater(score_candidate_reason(r_good), score_candidate_reason(r_weak))

    def test_06_worker_score_selection_mode_picks_highest_score(self):
        from autobuy.worker import candidate_scan
        df = _make_sorted_uptrend_df(30, desc=False)

        fake_dm = MagicMock()
        fake_dm.download_history_data.return_value = df
        fake_dm._adjust_stock.side_effect = lambda c: c + ".SH"
        fake_dm.xt.get_instrument_detail.return_value = {"FloatVolume": 1_000_000, "UpStopPrice": 12.0}
        def quote_side(code):
            if "600001" in code:
                return {"lastPrice": 10.61, "lastClose": 10.50, "open": 10.51, "high": 10.63, "low": 10.49, "volume": 800}
            return {"lastPrice": 10.80, "lastClose": 10.50, "open": 10.78, "high": 10.95, "low": 10.48, "volume": 1400}
        fake_dm.get_latest_data.side_effect = quote_side

        cfg = load_config(os.path.join(FILES_ROOT, "autobuy", "miniqmt_autobuy.opta2.cfg"))
        cfg.min_index_ma5_up_count = 1
        cfg.max_pct_change = 0.06
        cfg.max_price_to_ma20_deviation = 0.06

        with tempfile.TemporaryDirectory() as td:
            req = {
                "market_db": os.path.join(td, "m.db"),
                "config": vars(cfg),
                "excluded": [],
                "progress": os.path.join(td, "prog.json"),
            }
            with patch("data_manager.get_data_manager", return_value=fake_dm), \
                    patch("autobuy.market_data.AutoBuyMarketData", return_value=fake_dm), \
                    patch("autobuy.pool.read_candidates", return_value=["600002", "600001"]), \
                    patch.multiple("config", DB_PATH=req["market_db"], DATA_DIR=td,
                                   ENABLE_SIMULATION_MODE=True, ENABLE_AUTO_OPERATION=False):
                res = candidate_scan(req)
            self.assertEqual(res["status"], "completed")
            self.assertEqual(res["chosen"], ["600001"])


    def test_07_intraday_breakdown_changes_ma8_direction(self):
        cfg = AutoBuyConfig(enable_turnover_rate=False, enable_recent_volume_ratio=False,
                            enable_price_below_ma8_ratio=False, enable_ma20_range=False)
        df = pd.DataFrame({"close": [10.0] * 22 + [11.0] * 8,
                           "volume": [1000.0] * 30})
        original = df.copy(deep=True)
        quote = {"lastPrice": 9.0, "lastClose": 11.0, "volume": 1000}
        condition = BuyConditionFilter(cfg, _make_dm(quote, df))
        passed, _ = condition.check("600000")
        self.assertTrue(passed)

        cfg.use_intraday_ma = True
        passed, reason = condition.check("600000")

        self.assertFalse(passed)
        self.assertIn("MA8方向向下", reason["failed"])
        self.assertAlmostEqual(reason["ma8"], 10.75)
        pd.testing.assert_frame_equal(df, original)

    def test_08_intraday_ma_replaces_existing_today_bar(self):
        from datetime import datetime
        cfg = AutoBuyConfig(enable_turnover_rate=False, enable_recent_volume_ratio=False,
                            enable_price_below_ma8_ratio=False, enable_ma20_range=False,
                            use_intraday_ma=True)
        df = pd.DataFrame({"date": pd.bdate_range(end="2026-12-18", periods=30),
                           "close": [float(i) for i in range(1, 31)]})
        quote = {"lastPrice": 38.0, "lastClose": 30.0, "volume": 1000}

        with patch("autobuy.filter.datetime") as clock:
            clock.now.return_value = datetime(2026, 12, 18, 14, 40)
            passed, reason = BuyConditionFilter(cfg, _make_dm(quote, df)).check("600000")

        self.assertTrue(passed, reason)
        self.assertAlmostEqual(reason["ma8"], 27.5)
        self.assertEqual(len(df), 30)
        self.assertEqual(df["close"].iloc[-1], 30.0)

    def test_09_direct_app_selects_highest_score_in_simulation(self):
        from autobuy.app import AutoBuyApp
        app = AutoBuyApp.__new__(AutoBuyApp)
        app.cfg = AutoBuyConfig(simulation_mode=True, selection_mode="score")
        app.sector = None
        app.store = MagicMock()
        app.client = MagicMock()
        app.market_filter = MagicMock()
        app.market_filter.check.return_value = (True, {"passed_index": "999999"})
        app._dedup_filter = MagicMock(return_value=["600002", "600001"])
        app.filter = MagicMock()
        app.filter.check.side_effect = lambda code: (
            True, {"score": 90.0 if code == "600001" else 60.0})
        app._write_status = MagicMock()

        with patch("autobuy.app.read_candidates", return_value=["600002", "600001"]):
            app._run_candidate_once("test-score")

        status = app._write_status.call_args[0][0]
        self.assertEqual(status["bought"], ["600001"])
        self.assertEqual(status["checked"], 2)
        self.assertEqual(status["passed"], 2)
        self.assertEqual(app.store.record_decision.call_count, 2)
        app.client.buy.assert_not_called()

    def test_10_invalid_optimization_config_is_rejected(self):
        for changes in ({"min_index_ma5_up_count": 0},
                        {"max_turnover_rate": 0.01},
                        {"enable_pct_change": True, "max_pct_change": 0.01},
                        {"selection_mode": "invalid"}, {"score_scan_limit": 0}):
            with self.subTest(changes=changes):
                with self.assertRaises(ValueError):
                    AutoBuyConfig(**changes).validate()


if __name__ == "__main__":
    unittest.main(verbosity=2)
