"""尾盘联合任务诊断回归：分项总数、缠论末进度和有界行情缺失证据。"""
from datetime import datetime
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import pandas as pd

import config
from autobuy.sector.config import AppConfig
from autobuy.sector.chan import CombinedScanner
from autobuy.sector.provider import MootdxProvider
from test import test_chan_autobuy as chan_tests


def bars(end="2026-12-15", count=80):
    return pd.DataFrame(dict(date=pd.bdate_range(end=end, periods=count).strftime("%Y-%m-%d"),
        open=[10.] * count, high=[10.3] * count, low=[9.9] * count,
        close=[10.2] * count, volume=[1000.] * count, amount=[10000.] * count))


class TestJointAnalysisDiagnostics(unittest.TestCase):
    def test_joint_analysis_total_matches_all_strategy_evaluations(self):
        first, second = chan_tests.report([]), chan_tests.report([])
        first.stocks_scanned, second.stocks_scanned = 1994, 86
        first.provider_stats = {"analysis": {"total": 1994, "invalid_or_stale": 1, "formula_miss": 1993}}
        second.provider_stats = {"analysis": {"formula_miss": 86}}
        scanners = [Mock(), Mock()]
        scanners[0].run_scan.return_value, scanners[1].run_scan.return_value = first, second
        value = CombinedScanner(AppConfig(chan_tests.settings("both")), scanners).run_scan()
        counts = value.provider_stats["analysis"]
        self.assertEqual(counts["total"], value.stocks_scanned)
        self.assertEqual(counts["total"], counts["invalid_or_stale"] + counts["formula_miss"])

    def test_chan_keeps_miss_reason_and_complete_total(self):
        scanner, provider, now = chan_tests.TestChanScanner().scanner()
        with patch("autobuy.sector.chan.evaluate_chan_f6b_today",
                   return_value=dict(hit=False, reason="not_confirm_yang")):
            result = scanner.run_scan(now)
        self.assertEqual(result.provider_stats["analysis"]["total"], 1)
        self.assertEqual(result.provider_stats["analysis"]["candidates"], 0)
        self.assertEqual(result.provider_stats["miss_reasons"], {"not_confirm_yang": 1})

    def test_chan_final_progress_is_recorded_when_last_stock_is_invalid(self):
        scanner, provider, now = chan_tests.TestChanScanner().scanner(day="2025-03-07")
        result = scanner.run_scan(now)
        provider.progress.assert_any_call("chan", 1, 1)
        self.assertEqual(result.provider_stats["analysis"]["invalid_or_stale"], 1)

    def test_formula_invalid_data_preserves_code_and_reason_sample(self):
        from autobuy.sector.scanner import MarketPullbackScanner
        _, provider, now = chan_tests.TestChanScanner().scanner()
        scanner = MarketPullbackScanner(AppConfig(chan_tests.settings("ma20_pullback")), provider)
        with patch("autobuy.sector.scanner.evaluate_pullback_signal",
                   return_value=dict(valid=False, reason="nan_indicators")):
            result = scanner.run_scan(now)
        self.assertEqual(result.provider_stats["analysis"]["invalid_or_stale"], 1)
        self.assertEqual(result.provider_stats["invalid_samples"][0]["code"], "000001")
        self.assertEqual(result.provider_stats["invalid_samples"][0]["reason"], "nan_indicators")

    def test_empty_chan_data_is_failure_instead_of_no_signal(self):
        scanner, provider, now = chan_tests.TestChanScanner().scanner()
        provider.fetch_stocks_daily_fast.return_value = ({}, {})
        with self.assertRaisesRegex(RuntimeError, "有效.*行情"):
            scanner.run_scan(now)


class TestProviderMissingDiagnostics(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        cfg = AppConfig(chan_tests.settings("ma20_pullback"))
        cfg.scan.history_cache_path = str(Path(temporary.name) / "history.pkl")
        cfg.scan.max_workers = 1
        cfg.scan.skip_limit_up = False
        self.provider = MootdxProvider(cfg)
        self.provider._history_cache_loaded = True
        self.addCleanup(self.provider.close)

    def collect(self, names, live=False):
        now = datetime(2026, 12, 15, 14, 30) if live else datetime(2026, 12, 15, 16)
        with patch("autobuy.sector.provider.trade_calendar.previous_trading_day",
                   return_value=datetime(2026, 12, 14)), \
             patch("autobuy.runtime.completed_day", return_value="2026-12-14" if live else "2026-12-15"):
            return self.provider.fetch_stocks_daily_fast(names, "2026-12-15", now, live)

    def test_cache_issues_distinguish_stale_date_missing_and_short_history(self):
        self.provider._history_cache = {
            "000001": bars(), "000002": bars(count=20), "000003": bars(end="2026-12-14"),
            "000099": bars(end="2026-12-14")}
        self.provider.fetch_stock_daily = Mock(side_effect=lambda code, count:
            self.provider._history_cache.get(code, pd.DataFrame()))
        frames, stats = self.collect({code:"测试" for code in ("000001","000002","000003","000004")})
        self.assertEqual(stats["missing_stocks"], 1)
        self.assertEqual(stats["cache_issues"]["no_history"]["count"], 1)
        self.assertEqual(stats["cache_issues"]["stale_date"]["count"], 1)
        self.assertEqual(stats["cache_issues"]["insufficient_history"]["count"], 1)
        context = self.provider._cache_context
        self.assertEqual(context["missing_stocks"], 2)
        self.assertEqual(context["issues"]["stale_date"]["samples"][0]["code"], "000003")
        self.assertEqual(context["issues"]["stale_date"]["samples"][0]["asof"], "2026-12-14")
        self.assertNotIn("000099", str(context["issues"]))

    def test_cache_issue_samples_are_bounded_without_reducing_counts(self):
        names = {str(index).zfill(6): "测试" for index in range(1, 5)}
        self.provider._history_cache = {code: bars(end="2026-12-14") for code in names}
        self.provider.fetch_stock_daily = Mock(side_effect=lambda code, count:
            self.provider._history_cache[code])
        with patch.object(config, "AUTOBUY_DIAGNOSTIC_SAMPLE_LIMIT", 1):
            _, stats = self.collect(names)
        issue = stats["cache_issues"]["stale_date"]
        self.assertEqual(issue["count"], 4)
        self.assertEqual(len(issue["samples"]), 1)
        self.assertEqual(self.provider._cache_context["missing_stocks"], 4)

    def test_missing_realtime_quote_examples_are_bounded_and_not_fabricated(self):
        names = {str(index).zfill(6):"测试" for index in range(1,61)}
        quote = dict(price=10.2,open=10.,high=10.3,low=9.9,last_close=10.2,
                     volume=100000.,amount=10000.,ask1=10.2)
        self.provider._history_cache = {code:bars(end="2026-12-14") for code in names}
        self.provider.fetch_batch_quotes = Mock(return_value={code:dict(quote) for code in list(names)[:58]})
        self.provider.fetch_stock_daily = Mock(side_effect=AssertionError("有效缓存应复用"))
        with patch.object(config, "AUTOBUY_DIAGNOSTIC_SAMPLE_LIMIT", 1, create=True):
            frames, stats = self.collect(names, live=True)
        self.assertEqual(stats["live_quotes_missing"], 2)
        self.assertEqual(stats["live_quote_missing_samples"], ["000059"])
        self.assertEqual(len(frames), 58)
        self.assertNotIn("000059", frames)
        self.provider.fetch_stock_daily.assert_not_called()


class TestRuntimePartDiagnostics(unittest.TestCase):
    def setUp(self):
        self.harness = chan_tests.TestChanRuntime()
        self.harness.setUp()
        self.addCleanup(self.harness.doCleanups)
        self.runtime = self.harness.runtime

    def test_result_logs_each_strategy_count_and_chan_miss_reasons(self):
        result = dict(status="completed", checked=2080, candidates=0, provider_stats=dict(
            strategy="both", analysis=dict(total=2080,formula_miss=2079,invalid_or_stale=1),
            ma20_pullback=dict(valid_stocks=1994,analysis=dict(total=1994,formula_miss=1993)),
            chan_f6b=dict(valid_stocks=86, analysis=dict(total=86,formula_miss=86),
                          miss_reasons=dict(not_confirm_yang=20,no_new_f6b_signal_today=66))))
        with self.assertLogs("autobuy.runtime",level="INFO") as output:
            self.runtime.log_task_result("buy", result, None)
        text = "\n".join(output.output)
        self.assertIn("尾盘板块共振；扫描=1994", text)
        self.assertIn("缠论；扫描=86", text)
        self.assertIn("not_confirm_yang", text)

    def test_cache_check_exposes_existing_issue_samples_without_changing_ready_state(self):
        self.harness.ready(self.harness.harness.sector)
        from autobuy.locking import read_json, write_json
        path = self.harness.harness.sector.scan.history_cache_path + ".meta.json"
        meta = read_json(path)
        meta["issues"] = {"stale_date":{"count":1,"samples":[dict(code="000003",asof="2026-12-14")]}}
        write_json(path, meta)
        value = self.runtime._cache_state(self.harness.harness.sector, self.harness.harness.now)
        self.assertTrue(value["ready"])
        self.assertEqual(value["issues"], meta["issues"])


if __name__ == "__main__":
    unittest.main()
