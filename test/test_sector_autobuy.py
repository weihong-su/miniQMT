"""尾盘策略的调度、接口契约、账号隔离及异常提交测试。"""
import os
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pandas as pd
import config
from autobuy.client import WebClient
from autobuy.config import AutoBuyConfig
from autobuy.store import AutoBuyStore
from autobuy.sector.config import AppConfig
from autobuy.sector.provider import MootdxProvider
from autobuy.sector.runner import SectorAutoBuy, find_slot
from autobuy.sector.scanner import MarketGateResult, ScanReport, MarketPullbackScanner
from autobuy.sector.selector import select_top_n_candidates
from test.test_sector_formula_samples import _make_cand, _make_pullback_df

NOW = datetime(2026, 12, 10, 14, 30)


class TestSectorPipeline(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "autobuy.db")
        self.store = AutoBuyStore(self.path)
        self.addCleanup(self.store.close)
        self.cfg = AppConfig()
        self.cfg.autobuy.simulation_mode = False
        self.web_cfg = AutoBuyConfig()
        self.client = MagicMock()
        self.state = {"account": "test_a", "held": set(), "pending": set(),
                      "settings": {"isMonitoring": True, "allowBuy": True, "simulationMode": False}}
        self.client.get_sector_state.side_effect = lambda: self.state
        self.client.buy_sector.return_value = (True, 200, {"status": "success", "success_count": 1})
        self.scanner = MagicMock()
        self.report = ScanReport(
            "sample", NOW.isoformat(), NOW.isoformat(), 1.0, "2026-12-10",
            MarketGateResult(True, "miniqmt_ma5", "2026-12-10"),
            56, [], [], 5000, [
                _make_cand("002371", "测试甲", "880491", "半导体", 1, 7.2),
                _make_cand("688041", "测试乙", "880491", "半导体", 1, 6.9),
                _make_cand("000333", "测试丙", "880387", "家用电器", 2, 6.1)])
        for cand in self.report.stock_candidates:
            cand.trade_date = "2026-12-10"
        self.scanner.run_scan.return_value = self.report
        self.calendar = patch("autobuy.sector.runner.trade_calendar.is_trading_day", return_value=True)
        self.calendar.start()
        self.addCleanup(self.calendar.stop)
        env = patch.dict(os.environ, {"QMT_ACCOUNT_ID": ""})
        env.start()
        self.addCleanup(env.stop)

    def app(self, **kw):
        return SectorAutoBuy(self.web_cfg, self.store, self.client,
                             cfg=self.cfg, scanner=self.scanner, clock=kw.get("clock", lambda: NOW))

    def test_ordered_top_n_and_industry_cap(self):
        result = self.app().run("test")
        self.assertEqual(result["bought"], ["002371.SZ", "000333.SZ"])
        self.assertEqual(self.client.buy_sector.call_count, 2)

    def test_rejections_are_distinct_from_submissions_and_no_selection(self):
        self.client.buy_sector.return_value = (False, 200, {'success_count': 0})
        result = self.app().run('test')
        self.assertEqual(result['rejected'], ['002371.SZ', '000333.SZ'])
        self.assertEqual(result['bought'], [])
        self.assertEqual(result['empty_reason'], 'submission_rejected')

    def test_mixed_submission_and_rejection_are_reported_separately(self):
        self.client.buy_sector.side_effect = [(False, 200, {'success_count': 0}),
                                              (True, 200, {'success_count': 1})]
        result = self.app().run('test')
        self.assertEqual(result['rejected'], ['002371.SZ'])
        self.assertEqual(result['bought'], ['000333.SZ'])
        self.assertNotIn('empty_reason', result)

    def test_simulation_never_submits_and_does_not_block_live(self):
        self.cfg.autobuy.simulation_mode = True
        self.assertEqual(len(self.app().run("test")["bought"]), 2)
        self.client.buy_sector.assert_not_called()
        self.cfg.autobuy.simulation_mode = False
        self.assertEqual(len(self.app().run("test")["bought"]), 2)
        self.assertEqual(self.client.buy_sector.call_count, 2)

    def test_restart_does_not_refill_slot(self):
        self.app().run("test")
        self.assertEqual(self.app().run("restart")["status"], "duplicate_slot")
        self.assertEqual(self.scanner.run_scan.call_count, 1)

    def test_accounts_are_isolated(self):
        self.app().run("test")
        self.state["account"] = "test_b"
        self.assertEqual(len(self.app().run("test")["bought"]), 2)

    def test_concurrent_claim_is_atomic(self):
        self.store.init_sector_tables()
        other = AutoBuyStore(self.path)
        self.addCleanup(other.close)
        other.init_sector_tables()
        gate = threading.Barrier(2)
        results = []
        def claim(store):
            gate.wait()
            results.append(store.claim_sector_run("test_a", "2026-12-10", "14:30", False))
        threads = [threading.Thread(target=claim, args=(s,)) for s in (self.store, other)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)
        self.assertEqual(sorted(results), [False, True])

    def test_unknown_is_reserved_before_post_and_stops_remaining(self):
        def submit(code, stamp, account):
            self.assertIn("002371", self.store.recent_sector_codes(account, "2026-12-10", 5))
            return False, None, {"unknown": True}
        self.client.buy_sector.side_effect = submit
        self.assertEqual(self.app().run("test")["status"], "submission_unknown")
        self.assertEqual(self.client.buy_sector.call_count, 1)
        self.assertIn("002371", self.store.recent_sector_codes("test_a", "2027-12-10", 0))

    def test_query_failure_stops_before_scan(self):
        self.state = None
        self.assertEqual(self.app().run("test")["status"], "query_failed")
        self.scanner.run_scan.assert_not_called()

    def test_query_failure_after_scan_never_posts(self):
        self.client.get_sector_state.side_effect = [self.state, None]
        self.assertEqual(self.app().run("test")["status"], "query_failed")
        self.client.buy_sector.assert_not_called()

    def test_market_gate_blocks(self):
        self.report.market_gate.passed = False
        self.assertEqual(self.app().run("test")["status"], "market_gate_blocked")
        self.client.buy_sector.assert_not_called()

    def test_scan_must_finish_with_fresh_signal(self):
        clock = iter([NOW, NOW + timedelta(minutes=3)])
        self.assertEqual(self.app(clock=lambda: next(clock)).run("test")["status"], "signal_expired")
        self.client.buy_sector.assert_not_called()

    def test_stale_benchmark_blocks(self):
        self.report.trade_date = "2026-12-09"
        self.assertEqual(self.app().run("test")["status"], "stale_market_data")
        self.client.buy_sector.assert_not_called()

    def test_held_and_pending_excluded(self):
        self.state["held"] = {"002371"}
        self.state["pending"] = {"688041"}
        self.assertEqual(self.app().run("test")["bought"], ["000333.SZ"])

    def test_position_cap_includes_pending(self):
        self.cfg.autobuy.max_total_positions = 2
        self.state["held"] = {"600000"}
        self.state["pending"] = {"600036"}
        self.assertEqual(self.app().run("test")["bought"], [])

    def test_unknown_industry_does_not_bypass_cap(self):
        for cand in self.report.stock_candidates:
            cand.industry_code = ""
        self.assertEqual(self.app().run("test")["bought"], [])

    def test_switch_or_target_mode_blocks(self):
        for settings in ({"isMonitoring": False, "allowBuy": True},
                         {"isMonitoring": True, "allowBuy": False},
                         {"isMonitoring": True, "allowBuy": True, "simulationMode": True}):
            self.state["settings"] = settings
            self.client.buy_sector.reset_mock()
            self.app().run("test")
            self.client.buy_sector.assert_not_called()

    def test_holiday_and_window(self):
        self.assertIsNone(find_slot(NOW.replace(hour=13), self.cfg))
        self.assertEqual(find_slot(NOW.replace(minute=44), self.cfg), "14:30")
        self.assertIsNone(find_slot(NOW.replace(minute=45), self.cfg))
        self.assertIsNone(find_slot(NOW.replace(hour=15, minute=0), self.cfg))
        with patch("autobuy.sector.runner.trade_calendar.is_trading_day", return_value=False):
            self.assertEqual(self.app().run("test")["status"], "skipped_off_hours")
        self.client.buy_sector.assert_not_called()

    def test_tick_fires_once_per_day(self):
        app = self.app()
        self.assertIsNotNone(app.tick(NOW))
        self.assertIsNone(app.tick(NOW))


    def test_existing_app_dispatches_sector_without_data_manager(self):
        import sys
        from autobuy.app import AutoBuyApp
        self.web_cfg.strategy = "sector_pullback"
        dm = MagicMock()
        with patch.dict(sys.modules, {"data_manager": dm}), \
             patch("autobuy.app.AutoBuyStore", return_value=self.store), \
             patch("autobuy.app.WebClient", return_value=self.client):
            app = AutoBuyApp(self.web_cfg)
        dm.get_data_manager.assert_not_called()
        app.sector = self.app()
        app._write_status = MagicMock()
        app.run_once("test")
        self.assertEqual(app._write_status.call_args.args[0]["bought"], ["002371.SZ", "000333.SZ"])

    def test_other_account_is_rejected(self):
        with patch.dict(os.environ, {"QMT_ACCOUNT_ID": "test_b"}):
            self.assertEqual(self.app().run("test")["status"], "account_mismatch")


class TestSectorHTTP(unittest.TestCase):
    def setUp(self):
        self.posts = []
        self.bad_orders = False
        outer = self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                if self.path == "/api/status":
                    payload = {"status": "success", "account": {"id": "test_a", "dataStatus": "fresh"},
                               "settings": {"isMonitoring": True, "allowBuy": True, "simulationMode": False}}
                elif self.path.startswith("/api/positions"):
                    payload = {"status": "success", "data": {
                        "positions": [{"stock_code": "600000.SH", "volume": 100}]}}
                else:
                    payload = {"status": "error"} if outer.bad_orders else {"status": "success", "data": [
                        {"stock_code": "000001.SZ", "trade_type": "BUY", "is_pending": True}]}
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(payload).encode())
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.posts.append((body, self.headers.get("X-Automatic-Trade")))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"status":"success","success_count":1}')
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        cfg = AutoBuyConfig()
        cfg.base_url = "http://127.0.0.1:" + str(self.server.server_port)
        self.client = WebClient(cfg)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)

    def test_real_http_nested_positions_and_pending_orders(self):
        state = self.client.get_sector_state()
        self.assertEqual(state["held"], {"600000"})
        self.assertEqual(state["pending"], {"000001"})
        ok, _, _ = self.client.buy_sector("000333.SZ", NOW.isoformat(), "test_a")
        self.assertTrue(ok)
        self.assertEqual(self.posts[0][0]["automatic_source"], "sector_pullback")
        self.assertEqual(self.posts[0][1], "1")

    def test_order_business_error_is_not_empty_portfolio(self):
        self.bad_orders = True
        self.assertIsNone(self.client.get_sector_state())
        self.assertEqual(self.posts, [])

    def test_incomplete_submission_response_is_unknown(self):
        with patch("autobuy.client.requests.post") as post:
            post.return_value.status_code = 200
            post.return_value.json.return_value = {"status": "success"}
            ok, _, result = self.client.buy_sector("000333.SZ", NOW.isoformat(), "test_a")
        self.assertFalse(ok)
        self.assertTrue(result["unknown"])

    def test_malformed_positions_rejected(self):
        with patch.object(self.client, "_sector_get", side_effect=[
                {"status": "success", "account": {"id": "test_a"}, "settings": {}},
                {"status": "success", "data": {}}, {"status": "success", "data": []}]):
            self.assertIsNone(self.client.get_sector_state())


class TestSectorProvider(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = AppConfig()
        self.cfg.scan.history_cache_path = os.path.join(self.tmp.name, "history.pkl")
        self.provider = MootdxProvider(self.cfg)
        self.addCleanup(self.provider.close)
        self.adapter = MagicMock()
        self.adapter.xdxr.return_value = pd.DataFrame()
        self.provider._get_adapter = lambda: self.adapter

    def test_block_file_argument_and_industry_map(self):
        self.adapter.client.get_report_file.side_effect = [
            {"chunksize": 19, "chunkdata": b"0|002371|T1203|||\r\n"},
            {"chunksize": 0, "chunkdata": b""}]
        self.adapter.block.return_value = pd.DataFrame(
            [{"blockname": "半导体", "code": "002371"}])
        sectors = [{"sector_name": "半导体", "sector_code": "880491"}]
        industry, _ = self.provider.load_sector_stock_mappings(sectors)
        self.assertEqual(industry["002371"], "880491")
        self.assertIn("tofile", self.adapter.block.call_args.kwargs)

    def test_tdx_primary_industry_prefixes_match_index_definitions(self):
        self.cfg.scan.tdxhy_cfg_path = os.path.join(self.tmp.name, 'tdxhy.cfg')
        with open(self.cfg.scan.tdxhy_cfg_path, 'w', encoding='gbk') as stream:
            stream.write('0|000001|T0205|||\n0|000002|T0206|||\n0|000003|T0207|||\n'
                         '0|000004|T0208|||\n0|000005|T0301|||\n0|002567|T030204|||\n'
                         '0|003016|T030302|||\n0|000006|T0304|||\n1|600519|T030501|||\n')
        self.assertEqual(self.provider._load_industry_map(), {
            '000002': '880344', '000003': '880350', '000004': '880351', '000005': '880355',
            '002567': '880360', '003016': '880367', '000006': '880372', '600519': '880380'})

    def test_missing_industry_mapping_fails(self):
        self.adapter.client.get_report_file.return_value = {"chunksize": 0, "chunkdata": b""}
        self.adapter.block.return_value = pd.DataFrame()
        with self.assertRaises(RuntimeError):
            self.provider.load_sector_stock_mappings([])

    def test_index_request_includes_current_bar(self):
        self.adapter.index.return_value = _make_pullback_df()
        self.provider.fetch_index_daily("000001")
        self.assertEqual(self.adapter.index.call_args.kwargs["start"], 0)

    def test_stale_cache_is_not_stitched(self):
        codes = [str(600000 + i) for i in range(50)]
        df = _make_pullback_df()
        df["date"] = pd.bdate_range(end="2026-12-08", periods=len(df)).strftime("%Y-%m-%d")
        self.provider._history_cache = {c: df for c in codes}
        self.provider._history_cache_loaded = True
        self.provider.fetch_batch_quotes = lambda _: {c: {
            "price": 11.0, "open": 10.5, "high": 11.1, "low": 10.4, "last_close": 10.9,
            "volume": 1000000, "amount": 11000000, "ask1": 11.01} for c in codes}
        self.adapter.bars.return_value = pd.DataFrame()
        with patch("autobuy.sector.provider.trade_calendar.previous_trading_day",
                   return_value=NOW.date() - timedelta(days=1)):
            _, stats = self.provider.fetch_stocks_daily_fast(
                {c: "测试" for c in codes}, "2026-12-10", NOW, True)
        self.assertEqual(stats["cache_hits"], 0)
        self.assertEqual(stats["network_fetches"], 50)

    def test_scanner_rejects_stale_benchmark(self):
        self.provider.fetch_benchmarks = lambda: {"000001": _make_pullback_df()}
        scanner = MarketPullbackScanner(self.cfg, provider=self.provider)
        with self.assertRaises(RuntimeError):
            scanner.run_scan(now_dt=NOW)


    def test_mapping_download_is_cached(self):
        payload = b"0|002371|T1203|||\r\n"
        self.adapter.client.get_report_file.side_effect = [
            {"chunksize": len(payload), "chunkdata": payload},
            {"chunksize": 0, "chunkdata": b""}]
        self.assertEqual(self.provider._load_industry_map()["002371"], "880491")
        self.assertEqual(self.provider._load_industry_map()["002371"], "880491")
        self.assertEqual(self.adapter.client.get_report_file.call_count, 2)

    def test_partial_mapping_is_rejected(self):
        self.adapter.client.get_report_file.return_value = {
            "chunksize": 100, "chunkdata": b"partial"}
        with self.assertRaises(RuntimeError):
            self.provider._load_industry_map()
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "tdxhy.cfg")))

    def test_new_handshake_precedes_market_queries(self):
        with patch("mootdx.quotes.TdxHq_API") as factory:
            transport = factory.return_value
            transport.need_setup = True
            transport.send_raw_pkg.return_value = b"\x01"
            def connect(*args, **kw):
                self.assertFalse(transport.need_setup)
                return True
            transport.connect.side_effect = connect
            self.provider._create_worker_adapter()
            self.assertEqual(transport.send_raw_pkg.call_count, 2)

    def test_lot_volume_conversion_and_intraday_cache(self):
        df = _make_pullback_df().rename(columns={"volume": "vol"})
        df["date"] = pd.bdate_range(end="2026-12-10", periods=len(df)).strftime("%Y-%m-%d")
        df["vol"] = 50.0
        self.adapter.bars.return_value = df
        self.provider.fetch_batch_quotes = lambda codes: {}
        with patch("autobuy.sector.provider.trade_calendar.previous_trading_day",
                   return_value=NOW.date() - timedelta(days=1)):
            result, _ = self.provider.fetch_stocks_daily_fast(
                {"002371": "测试"}, "2026-12-10", NOW, True)
        self.assertEqual(result["002371"]["volume"].iloc[-1], 5000.0)
        self.assertEqual(self.provider._history_cache["002371"]["date"].iloc[-1], "2026-12-09")


    def test_formula_scanner_to_simulated_pipeline(self):
        """以行情样本贯通真实公式、扫描、排序和模拟执行。"""
        df = _make_pullback_df()
        df["date"] = pd.bdate_range(end="2026-12-10", periods=len(df)).strftime("%Y-%m-%d")
        bench = df.copy()
        bench["close"] = range(100, 100 + len(bench))
        provider = SimpleNamespace(
            fetch_benchmarks=lambda: {"000001": bench, "000300": bench, "880008": bench},
            discover_universes=lambda: ([{"sector_code": "880491", "sector_name": "半导体",
                                          "category": "industry", "is_standard56": True}],
                                        {"002371": "测试股票"}),
            load_sector_stock_mappings=lambda sectors: ({"002371": "880491"}, {}),
            fetch_sectors_daily_parallel=lambda sectors: {"880491": df},
            fetch_stocks_daily_fast=lambda **kw: ({"002371": df}, {"cache_hits": 1}))
        scanner = MarketPullbackScanner(self.cfg, provider=provider)
        store = AutoBuyStore(os.path.join(self.tmp.name, "pipeline.db"))
        self.addCleanup(store.close)
        client = MagicMock()
        client.get_sector_state.return_value = {
            "account": "test_a", "held": set(), "pending": set(),
            "settings": {"isMonitoring": True, "allowBuy": True, "simulationMode": False}}
        runner = SectorAutoBuy(AutoBuyConfig(), store, client, cfg=self.cfg,
                               scanner=scanner, clock=lambda: NOW)
        with patch("autobuy.sector.runner.trade_calendar.is_trading_day", return_value=True), \
             patch.dict(os.environ, {"QMT_ACCOUNT_ID": ""}):
            result = runner.run("sample")
        self.assertEqual(result["bought"], ["002371.SZ"])
        self.assertEqual(result["selected_stocks"][0]["tier"], 1)
        client.buy_sector.assert_not_called()
        with patch("autobuy.sector.scanner.time.monotonic", side_effect=[0, 1, 301]):
            with self.assertRaises(TimeoutError):
                scanner.run_scan(now_dt=NOW)


    def test_qfq_uses_same_connection_and_preserves_latest_price(self):
        self.adapter.bars.return_value = pd.DataFrame({
            "date": ["2026-12-08", "2026-12-09", "2026-12-10"],
            "open": [10.0, 5.0, 5.5], "high": [10.0, 5.0, 5.5],
            "low": [10.0, 5.0, 5.5], "close": [10.0, 5.0, 5.5],
            "vol": [100.0, 200.0, 200.0], "amount": [1000.0, 1000.0, 1100.0]})
        self.adapter.xdxr.return_value = pd.DataFrame([{
            "year": 2026, "month": 12, "day": 9, "category": 1,
            "fenhong": 0.0, "peigu": 0.0, "peigujia": 0.0, "songzhuangu": 10.0}])
        result = self.provider.fetch_stock_daily("002371", 85)
        self.assertEqual(list(result["close"]), [5.0, 5.0, 5.5])
        self.assertEqual(self.adapter.bars.call_args.kwargs["adjust"], "")
        self.adapter.xdxr.assert_called_once_with(symbol="002371")


    def test_invalid_simulation_environment_keeps_dry_run(self):
        import subprocess
        import sys
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        env = dict(os.environ, SECTOR_AUTOBUY_SIMULATION_MODE="typo",
                   MINIQMT_DISABLE_DOTENV="1", QMT_ACCOUNT_ID="")
        process = subprocess.run(
            [sys.executable, "-B", "-c",
             "import config; print(config.SECTOR_AUTOBUY_CONFIG['autobuy']['simulation_mode'])"],
            cwd=root, env=env, capture_output=True, text=True, check=True)
        self.assertEqual(process.stdout.strip().splitlines()[-1], "True")

    def test_config_validation(self):
        for section, key, value in (("scan", "kline_count", 60),
                                    ("scan", "max_workers", 0),
                                    ("scan", "allow_bse", True),
                                    ("selection", "top_n", 0)):
            cfg = AppConfig()
            setattr(getattr(cfg, section), key, value)
            with self.assertRaises(ValueError):
                cfg.validate()
