"""实时批次异常隔离及大盘诊断回归：只使用假行情和临时缓存。"""
from datetime import datetime
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
import pandas as pd

import config
from autobuy.sector.config import AppConfig
from autobuy.sector.provider import MootdxProvider
from autobuy.sector.scanner import evaluate_market_gate


def quote(code):
    return dict(code=code, price=10.2, last_close=10.2, open=10., high=10.3, low=9.9,
                vol=1000., amount=10000., bid1=10.19, ask1=10.21)


class TestQuoteBatchIsolation(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        cfg = AppConfig()
        cfg.scan.history_cache_path = str(Path(temporary.name)/"history.pkl")
        cfg.scan.max_workers = 2
        cfg.scan.skip_limit_up = False
        self.provider = MootdxProvider(cfg)
        self.addCleanup(self.provider.close)
        self.adapter = Mock()
        self.provider._get_adapter = Mock(return_value=self.adapter)
        self.codes = [str(i).zfill(6) for i in range(1,9)]

    def poison(self, bad):
        def fetch(codes):
            if set(codes) & bad:
                raise ValueError("模拟 SDK 无效行情记录")
            return pd.DataFrame([quote(code) for code in codes])
        self.adapter.quotes.side_effect = fetch

    def test_one_bad_symbol_does_not_discard_other_valid_symbols(self):
        self.poison({"000003"})
        result = self.provider.fetch_batch_quotes(self.codes)
        self.assertEqual(set(result), set(self.codes)-{"000003"})
        self.assertEqual(self.provider._quote_stats["unresolved_samples"], ["000003"])

    def test_real_batch_shape_recovers_150_collateral_quotes(self):
        codes = [str(i).zfill(6) for i in range(1,234)]
        codes[110], codes[145], codes[220] = "301639", "301698", "688815"
        bad = {"301639","301698","688815"}
        self.poison(bad)
        result = self.provider.fetch_batch_quotes(codes)
        stats = self.provider._quote_stats
        self.assertEqual(len(result), 230)
        self.assertEqual(stats["initial_received"], 80)
        self.assertEqual(stats["recovered_quotes"], 150)
        self.assertEqual(stats["unresolved_count"], 3)
        self.assertEqual(set(stats["unresolved_samples"]), bad)
        self.assertLessEqual(stats["repair_requests"], config.AUTOBUY_QUOTE_REPAIR_MAX_REQUESTS)

    def test_malformed_row_cannot_drop_later_valid_rows(self):
        def fetch(codes):
            rows = [quote(code) for code in codes]
            for row in rows:
                if row["code"] == "000002":
                    row["price"] = "bad-number"
            return pd.DataFrame(rows)
        self.adapter.quotes.side_effect = fetch
        result = self.provider.fetch_batch_quotes(self.codes[:3])
        self.assertEqual(set(result), {"000001","000003"})
        self.assertGreater(self.provider._quote_stats["invalid_rows"], 0)

    def test_nonfinite_quote_is_excluded(self):
        def fetch(codes):
            rows = [quote(code) for code in codes]
            for row in rows:
                if row["code"] == "000002":
                    row["high"] = float("inf")
            return pd.DataFrame(rows)
        self.adapter.quotes.side_effect = fetch
        self.assertEqual(set(self.provider.fetch_batch_quotes(self.codes[:3])), {"000001","000003"})

    def test_partial_response_repairs_only_unresolved_codes(self):
        requests = []
        def fetch(codes):
            requests.append(list(codes))
            return pd.DataFrame([quote(code) for code in (codes[:2] if len(codes)==4 else codes)])
        self.adapter.quotes.side_effect = fetch
        result = self.provider.fetch_batch_quotes(self.codes[:4])
        self.assertEqual(set(result), set(self.codes[:4]))
        self.assertTrue(all(set(batch)<=set(self.codes[2:4]) for batch in requests[1:]))

    def test_unsolicited_and_duplicate_codes_cannot_inflate_counts(self):
        self.adapter.quotes.side_effect = lambda codes: pd.DataFrame(
            [quote(code) for code in codes]+[quote(codes[0]),quote("999999")])
        result = self.provider.fetch_batch_quotes(self.codes)
        self.assertEqual(set(result), set(self.codes))
        self.assertEqual(self.provider._quote_stats["initial_received"], len(self.codes))

    def test_repair_request_budget_is_shared_across_threads(self):
        self.poison(set(self.codes))
        with patch.object(config,"AUTOBUY_QUOTE_REPAIR_MAX_REQUESTS",4,create=True):
            result = self.provider.fetch_batch_quotes(self.codes,batch_size=4)
        stats = self.provider._quote_stats
        self.assertFalse(result)
        self.assertEqual(stats["repair_requests"],4)
        self.assertTrue(stats["repair_budget_exhausted"])
        self.assertEqual(self.adapter.quotes.call_count, stats["primary_requests"]+4)

    def test_zero_repair_budget_keeps_initial_healthy_quotes(self):
        self.adapter.quotes.side_effect = lambda codes: pd.DataFrame([quote(code) for code in codes[:2]])
        with patch.object(config,"AUTOBUY_QUOTE_REPAIR_MAX_REQUESTS",0,create=True):
            result = self.provider.fetch_batch_quotes(self.codes[:4])
        self.assertEqual(set(result),set(self.codes[:2]))
        self.assertEqual(self.provider._quote_stats["repair_requests"],0)
        self.assertEqual(self.adapter.quotes.call_count,1)

    def test_deadline_during_failure_prevents_further_network_requests(self):
        def fetch(codes):
            self.provider.deadline = time.monotonic()-1
            raise ValueError("模拟行情失败")
        self.adapter.quotes.side_effect = fetch
        with self.assertRaises(TimeoutError):
            self.provider.fetch_batch_quotes(self.codes)
        self.assertEqual(self.adapter.quotes.call_count,1)

    def test_error_samples_are_bounded_and_do_not_publish_exception_secrets(self):
        self.adapter.quotes.side_effect = ValueError("unit-private-secret")
        with patch.object(config,"AUTOBUY_DIAGNOSTIC_SAMPLE_LIMIT",1):
            self.provider.fetch_batch_quotes(self.codes)
        stats = self.provider._quote_stats
        self.assertLessEqual(len(stats["error_samples"]),1)
        self.assertNotIn("unit-private-secret",str(stats))
        self.assertGreater(stats["batch_errors"],0)

    def test_primary_batches_finish_before_any_repair_requests(self):
        self.provider.cfg.scan.max_workers = 1
        calls = []
        def fetch(codes):
            calls.append(tuple(codes))
            if "000003" in codes:
                raise ValueError("模拟坏证券")
            return pd.DataFrame([quote(code) for code in codes])
        self.adapter.quotes.side_effect = fetch
        result = self.provider.fetch_batch_quotes(self.codes, batch_size=4)
        self.assertEqual(calls[:2], [tuple(self.codes[:4]), tuple(self.codes[4:])])
        self.assertEqual(set(result), set(self.codes)-{"000003"})

    def test_insufficient_analysis_time_skips_repairs_without_failing_scan(self):
        self.provider.deadline = 125.
        self.poison({"000003"})
        with patch("autobuy.sector.provider.time.monotonic", return_value=100.), \
             patch.object(config,"AUTOBUY_QUOTE_REPAIR_MAX_SECONDS",10.,create=True), \
             patch.object(config,"AUTOBUY_QUOTE_ANALYSIS_RESERVE_SECONDS",20.,create=True):
            result = self.provider.fetch_batch_quotes(self.codes,batch_size=4)
        self.assertEqual(set(result),set(self.codes[4:]))
        self.assertEqual(self.provider._quote_stats["repair_requests"],0)
        self.assertTrue(self.provider._quote_stats["repair_time_exhausted"])
        self.assertEqual(self.adapter.quotes.call_count,2)

    def test_slow_repair_stops_before_analysis_reserve_is_consumed(self):
        self.provider.cfg.scan.max_workers=1
        self.provider.deadline=200.
        now=[100.]
        def fetch(codes):
            if len(codes)==8:
                raise ValueError("模拟首包解析失败")
            now[0]+=6.
            return pd.DataFrame([quote(code) for code in codes])
        self.adapter.quotes.side_effect=fetch
        with patch("autobuy.sector.provider.time.monotonic",side_effect=lambda:now[0]), \
             patch.object(config,"AUTOBUY_QUOTE_REPAIR_MAX_SECONDS",10.,create=True), \
             patch.object(config,"AUTOBUY_QUOTE_ANALYSIS_RESERVE_SECONDS",20.,create=True):
            result=self.provider.fetch_batch_quotes(self.codes)
        self.assertEqual(len(result),4)
        self.assertEqual(self.provider._quote_stats["repair_requests"],1)
        self.assertTrue(self.provider._quote_stats["repair_time_exhausted"])
        self.assertLess(now[0],self.provider.deadline-20)

    def test_healthy_batch_needs_no_repair(self):
        self.adapter.quotes.side_effect = lambda codes: pd.DataFrame([quote(code) for code in codes])
        self.assertEqual(len(self.provider.fetch_batch_quotes(self.codes)),8)
        self.assertEqual(self.adapter.quotes.call_count,1)
        self.assertEqual(self.provider._quote_stats["repair_requests"],0)

    def test_repaired_quotes_reach_live_scan_and_bad_symbol_stays_excluded(self):
        names = {str(i).zfill(6):"测试" for i in range(1,61)}
        self.poison({"000003"})
        self.provider._history_cache_loaded = True
        frame = pd.DataFrame(dict(date=pd.bdate_range(end="2026-12-16",periods=65).strftime("%Y-%m-%d"),
            open=[10.]*65,high=[10.3]*65,low=[9.9]*65,close=[10.2]*65,
            volume=[100000.]*65,amount=[10000.]*65))
        self.provider._history_cache = {code:frame.copy() for code in names}
        with patch("autobuy.sector.provider.trade_calendar.previous_trading_day",
                   return_value=datetime(2026,12,16)), \
             patch("autobuy.runtime.completed_day",return_value="2026-12-16"):
            frames, stats = self.provider.fetch_stocks_daily_fast(
                names,"2026-12-17",datetime(2026,12,17,14,30),True)
        self.assertEqual(len(frames),59)
        self.assertNotIn("000003",frames)
        self.assertEqual(stats["quote_fetch"]["unresolved_count"],1)
        self.assertGreater(stats["quote_fetch"]["recovered_quotes"],0)


class TestAllAMa34Diagnostics(unittest.TestCase):
    def frame(self, last):
        return pd.DataFrame({"date":["2026-12-16"]*36,"close":[90.,90.]+[100.]*33+[last]})

    def test_below_ma34_can_be_inside_tolerance_without_being_above_ma34(self):
        value = evaluate_market_gate({"880008":self.frame(99.5)},mode="allA_ma34")
        details = value.details["allA_ma34"]
        self.assertTrue(value.passed)
        self.assertFalse(details["above_ma34"])
        self.assertTrue(details["within_ma34_tolerance"])
        self.assertEqual(details["min_price_ratio"],0.98)

    def test_outside_tolerance_still_blocks_market_gate(self):
        value = evaluate_market_gate({"880008":self.frame(90.)},mode="allA_ma34")
        self.assertFalse(value.passed)
        self.assertFalse(value.details["allA_ma34"]["within_ma34_tolerance"])


if __name__ == "__main__":
    unittest.main()
