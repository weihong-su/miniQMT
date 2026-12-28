"""联合扫描超时回归：完整规模预算与清洗数值等价。"""
from datetime import datetime
from typing import Optional
import json
from pathlib import Path
import subprocess
import sys
import time
import unittest
from unittest.mock import Mock, patch

import numpy as np
import pandas as pd
from pandas.testing import assert_frame_equal

from autobuy.sector.chan import CombinedScanner
from autobuy.sector.config import AppConfig
from autobuy.sector.indicators import (
    MIN_VALID_AMOUNT, MIN_VALID_INDEX_VOLUME, MIN_VALID_STOCK_VOLUME,
    clean_kline_df, evaluate_pullback_signal,
)
from autobuy.sector.scanner import MarketGateResult, MarketPullbackScanner, ScanReport
from test.test_sector_formula_samples import _make_pullback_df

NOW = datetime(2026, 12, 21, 14, 30)


# 固定优化前规则作为数值基准，覆盖脏数据回退与快速路径的等价性。
# 兼容只读调用参数，性能对照仍始终执行优化前的独立复制与清洗。
def reference_clean(df: Optional[pd.DataFrame], is_index: bool = False, *,
                    _copy_result: bool = True) -> pd.DataFrame:

    if df is None or df.empty:
        return pd.DataFrame(columns=["date", "open", "high", "low", "close", "volume", "amount"])

    out = df.copy()
    if "date" not in out.columns and "datetime" in out.columns:
        out["date"] = pd.to_datetime(out["datetime"], errors="coerce").dt.strftime("%Y-%m-%d")
    out["date"] = out["date"].astype(str).str[:10]

    if "volume" not in out.columns and "vol" in out.columns:
        out["volume"] = out["vol"]
    if "amount" not in out.columns:
        out["amount"] = 0.0

    for col in ("open", "high", "low", "close", "volume", "amount"):
        out[col] = pd.to_numeric(out[col], errors="coerce")

    out = out.dropna(subset=["date", "open", "high", "low", "close", "volume"])
    min_vol = MIN_VALID_INDEX_VOLUME if is_index else MIN_VALID_STOCK_VOLUME

    valid_mask = (
        (out["open"] > 0.01)
        & (out["high"] > 0.01)
        & (out["low"] > 0.01)
        & (out["close"] > 0.01)
        & (out["volume"] >= min_vol)
    )
    if (out["amount"] > MIN_VALID_AMOUNT).any():
        valid_mask &= out["amount"] >= MIN_VALID_AMOUNT

    out = out[valid_mask].drop_duplicates(subset=["date"], keep="last").sort_values("date").reset_index(drop=True)
    if out.empty:
        return out

    out["high"] = np.maximum(out["high"].values, np.maximum(out["open"].values, out["close"].values))
    out["low"] = np.minimum(out["low"].values, np.minimum(out["open"].values, out["close"].values))
    return out[["date", "open", "high", "low", "close", "volume", "amount"]]

def sample_frame():
    frame = _make_pullback_df()
    frame["date"] = pd.bdate_range(end=NOW.date(), periods=len(frame)).strftime("%Y-%m-%d")
    return reference_clean(frame)


class TestCleaningEquivalence(unittest.TestCase):
    def check_frame(self, frame):
        untouched = frame.copy(deep=True)
        for is_index in (False, True):
            expected = reference_clean(frame, is_index)
            actual = clean_kline_df(frame, is_index)
            assert_frame_equal(actual, expected)
            self.assertEqual(
                evaluate_pullback_signal(frame, NOW, is_index=is_index),
                evaluate_pullback_signal(expected, NOW, is_index=is_index, already_clean=True),
            )
        assert_frame_equal(frame, untouched)

    def test_valid_sorted_history_and_extra_columns(self):
        frame = sample_frame()
        frame["unused"] = "保留输入"
        frame.index = np.arange(len(frame)) * 2 + 100
        self.check_frame(frame)

    def test_volume_and_amount_boundaries(self):
        frame = sample_frame()
        frame.loc[:5, "volume"] = [0.0, 0.99, 1.0, 99.99, 100.0, 101.0]
        frame.loc[6:10, "amount"] = [0.0, 999.0, 1000.0, 1000.01, np.nan]
        self.check_frame(frame)
        frame["amount"] = 0.0
        self.check_frame(frame)

    def test_dirty_dates_duplicate_rows_and_non_range_index(self):
        frame = sample_frame()
        frame.loc[0, "date"] += " 09:30:00"
        frame = pd.concat([frame, frame.iloc[[4]]]).sample(frac=1, random_state=7)
        frame.index = np.arange(len(frame)) + 100
        self.check_frame(frame)

    def test_numeric_text_aliases_and_missing_amount(self):
        frame = sample_frame().rename(columns={"date": "datetime", "volume": "vol"})
        frame = frame.drop(columns=["amount"])
        frame.loc[1, "open"] = "无效"
        frame["close"] = frame["close"].astype(str)
        self.check_frame(frame)

    def test_nan_infinity_and_inverted_high_low(self):
        frame = sample_frame()
        frame.loc[0:3, "open"] = [np.nan, 0.01, -1.0, np.inf]
        frame.loc[5, "volume"] = np.nan
        frame.loc[6, "high"] = 1.0
        frame.loc[7, "low"] = 100.0
        self.check_frame(frame)

    def test_integer_float32_and_nullable_numeric_columns(self):
        for dtype in ("int64", "float32", "Int64"):
            frame = sample_frame()
            frame["volume"] = frame["volume"].astype(dtype)
            self.check_frame(frame)

    def test_mixed_price_dtypes_preserve_normalized_dtypes(self):
        frame = sample_frame()
        frame["high"] = frame["high"].astype("float32")
        frame["low"] = frame["low"].astype("int64")
        self.check_frame(frame)
        frame["date"] = frame["date"].astype("string")
        self.check_frame(frame)

    def test_every_signal_field_matches_frozen_formula_results(self):
        path = Path(__file__).parent / "fixtures" / "pullback_formula_20261228.json"
        records = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(len(records), 32)
        for row in records:
            count, seed = row["count"], row["seed"]
            frame = sample_frame().iloc[np.arange(count) % 80].reset_index(drop=True)
            frame["date"] = pd.bdate_range(end=NOW.date(), periods=count).strftime("%Y-%m-%d")
            if seed:
                rng = np.random.RandomState(seed)
                for column in ("open", "high", "low", "close", "volume", "amount"):
                    frame[column] *= rng.uniform(0.2, 2.0, count)
            with self.subTest(count=count, seed=seed, projection=row["projection"]):
                actual = evaluate_pullback_signal(frame, NOW,
                    enable_intraday_volume_projection=row["projection"])
                self.assertEqual(actual, row["expected"])

    def test_clean_result_preserves_metadata_and_owned_arrays(self):
        frame = sample_frame()
        frame.columns.name = "日线字段"
        frame.attrs["source"] = "测试缓存"
        frame.flags.allows_duplicate_labels = False
        expected = reference_clean(frame)
        actual = clean_kline_df(frame)
        assert_frame_equal(actual, expected)
        self.assertEqual(actual.attrs, expected.attrs)
        self.assertEqual(actual.flags, expected.flags)
        for column in frame.columns:
            self.assertFalse(np.shares_memory(actual[column].values, frame[column].values))

    def test_result_does_not_alias_cached_history(self):
        frame = sample_frame()
        original = frame.copy(deep=True)
        result = clean_kline_df(frame)
        result.loc[0, "close"] = 999.0
        result.loc[0, "date"] = "2000-01-01"
        assert_frame_equal(frame, original)

    def test_generated_histories_preserve_every_signal_field(self):
        rng = np.random.RandomState(20261221)
        for index in range(48):
            frame = sample_frame()
            for column in ("open", "high", "low", "close", "volume", "amount"):
                frame[column] *= rng.uniform(0.1, 2.0, len(frame))
            if index % 3 == 0:
                frame.loc[index, "volume"] = 0.5
            if index % 4 == 0:
                frame = frame.sample(frac=1, random_state=index)
            with self.subTest(sample=index):
                self.check_frame(frame)


class TestJointScanBudget(unittest.TestCase):
    def scanner(self, stocks=3507, sectors=594, upstream_seconds=80.0):
        cfg = AppConfig()
        cfg.scan.strategy_mode = "both"
        cfg.scan.timeout_seconds = 100.0
        frame = sample_frame()
        provider = Mock()
        provider.fetch_benchmarks.return_value = {
            code: frame for code in ("000001", "399001", "399005", "000300", "880008")
        }
        names = {str(600000 + index): "测试股票" for index in range(stocks)}
        metadata = [
            {"sector_code": str(880000 + index), "sector_name": "测试板块",
             "category": "industry", "is_standard56": False}
            for index in range(sectors)
        ]
        provider.discover_universes.return_value = (metadata, names)
        provider.load_sector_stock_mappings.return_value = ({}, {})
        provider.fetch_sectors_daily_parallel.return_value = {
            item["sector_code"]: frame for item in metadata
        }
        real_clock = time.monotonic
        offset = [0.0]
        def history(**kwargs):
            # 复现当天前置采集约耗去 80 秒，只压缩等待，不省略公式计算。
            offset[0] = upstream_seconds
            return {code: frame for code in names}, {}
        provider.fetch_stocks_daily_fast.side_effect = history
        first = MarketPullbackScanner(cfg, provider)
        second = Mock()
        second.run_scan.side_effect = lambda **kwargs: ScanReport(
            "chan", NOW.isoformat(), NOW.isoformat(), 0.0, "2026-12-21",
            MarketGateResult(True, "miniqmt_ma5", "2026-12-21"),
            0, [], [], 142, [], {"analysis": {"total": 142}},
        )
        return cfg, provider, first, second, lambda: real_clock() + offset[0]

    def test_full_joint_universe_finishes_inside_unchanged_signal_budget(self):
        # 独立进程排除覆盖率跟踪开销，工作量、信号预算和断言保持一致。
        process = subprocess.run(
            [sys.executable, "-m", __name__, "--benchmark"],
            cwd=str(Path(__file__).resolve().parents[1]),
            capture_output=True, timeout=90,
        )
        output = process.stdout.decode("utf-8", errors="replace")
        self.assertEqual(process.returncode, 0, output + process.stderr.decode("utf-8", errors="replace"))
        result = json.loads(output.strip().splitlines()[-1])
        self.assertEqual(result["stocks_scanned"], 3507 + 142)
        self.assertEqual(result["analysis_total"], 3507)
        self.assertEqual(result["candidates"], 3507)
        self.assertLess(result["budget_elapsed_seconds"], 100.0)

    def test_real_chan_engine_and_pullback_both_finish_with_full_results(self):
        process = subprocess.run(
            [sys.executable, "-m", __name__, "--benchmark", "--real-chan"],
            cwd=str(Path(__file__).resolve().parents[1]),
            capture_output=True, timeout=90,
        )
        output = process.stdout.decode("utf-8", errors="replace")
        self.assertEqual(process.returncode, 0, output + process.stderr.decode("utf-8", errors="replace"))
        result = json.loads(output.strip().splitlines()[-1])
        self.assertEqual(result["stocks_scanned"], 3649)
        self.assertEqual(result["candidates"], 3649)
        self.assertEqual(result["chan_analysis"]["total"], 142)
        self.assertEqual(result["chan_analysis"]["calculation_error"], 0)
        self.assertEqual(result["chan_analysis"]["candidates"], 142)
        self.assertLess(result["budget_elapsed_seconds"], 100.0)

    def test_exhausted_budget_never_returns_partial_candidates(self):
        cfg, provider, first, second, clock = self.scanner(stocks=3, sectors=2, upstream_seconds=101.0)
        with patch("autobuy.sector.scanner.time.monotonic", side_effect=clock):
            with self.assertRaises(TimeoutError):
                CombinedScanner(cfg, scanners=[first, second]).run_scan(now_dt=NOW)

    def test_joint_result_requires_both_strategies(self):
        cfg, provider, first, second, clock = self.scanner(stocks=3, sectors=2, upstream_seconds=0.0)
        second.run_scan.side_effect = RuntimeError("缠论行情失败")
        with self.assertRaisesRegex(RuntimeError, "缠论行情失败"):
            CombinedScanner(cfg, scanners=[first, second]).run_scan(now_dt=NOW)


def benchmark(legacy=False, real_chan=False):
    owner = TestJointScanBudget()
    cfg, provider, first, second, clock = owner.scanner()
    if real_chan:
        from autobuy.sector.chan import ChanScanner
        from test.test_chan_autobuy import frame as chan_frame
        chan_provider = Mock()
        names = {str(1000 + index).zfill(6): "测试银行" for index in range(142)}
        bars = chan_frame().iloc[:309].copy()
        bars["date"] = pd.bdate_range(end=NOW.date(), periods=len(bars)).strftime("%Y-%m-%d")
        base = sample_frame()
        benchmark_frame = pd.DataFrame({"date": base["date"], "close": np.linspace(1000, 1200, len(base))})
        chan_provider.fetch_benchmarks.return_value = {
            code: benchmark_frame for code in ("000001", "399001", "399005", "000300", "880008")}
        chan_provider.discover_universes.return_value = (
            [{"sector_code": "880471", "sector_name": "银行", "category": "industry", "is_standard56": True}], names)
        chan_provider.load_sector_stock_mappings.return_value = ({code: "880471" for code in names}, {})
        chan_provider.fetch_sectors_daily_parallel.return_value = {"880471": base}
        chan_provider.fetch_stocks_daily_fast.return_value = ({code: bars for code in names}, {})
        second = ChanScanner(cfg, chan_provider)
    cleaner = reference_clean if legacy else clean_kline_df
    started = time.perf_counter()
    try:
        with patch("autobuy.sector.indicators.clean_kline_df", side_effect=cleaner), \
             patch("autobuy.sector.scanner.time.monotonic", side_effect=clock):
            report = CombinedScanner(cfg, scanners=[first, second]).run_scan(now_dt=NOW)
        result = {"status": "completed", "stocks_scanned": report.stocks_scanned,
                  "analysis_total": report.provider_stats["ma20_pullback"]["analysis"]["total"],
                  "candidates": len(report.stock_candidates),
                  "budget_elapsed_seconds": report.elapsed_seconds,
                  "chan_analysis": report.provider_stats["chan_f6b"]["analysis"]}
        code = 0
    except TimeoutError as exc:
        result, code = {"status": "timeout", "error": str(exc)}, 1
    result.update(legacy=legacy, compute_wall_seconds=time.perf_counter() - started,
                  simulated_upstream_seconds=80, budget_seconds=100, real_chan=real_chan)
    print(json.dumps(result), flush=True)
    return code


if __name__ == "__main__":
    if "--benchmark" in sys.argv:
        raise SystemExit(benchmark("--legacy" in sys.argv, "--real-chan" in sys.argv))
    unittest.main()
