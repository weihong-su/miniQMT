"""自动选股行情恢复与单采集机灾备回归；使用临时目录及模拟上游。"""
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

import pandas as pd
import config
from autobuy.sector.config import AppConfig
from autobuy.sector.provider import MootdxProvider


def bars():
    return pd.DataFrame({"date": ["2026-12-29", "2026-12-30"],
        "open": [10., 5.], "high": [10., 5.], "low": [10., 5.],
        "close": [10., 5.], "vol": [100., 200.], "amount": [1000., 1000.]})


class TestMootdxRecovery(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        cfg = AppConfig()
        cfg.scan.history_cache_path = str(Path(temporary.name) / "history.pkl")
        cfg.scan.mootdx_timeout = .01
        self.provider = MootdxProvider(cfg)
        self.addCleanup(self.provider.close)
        self.bad, self.good = Mock(), Mock()
        self.bad.server, self.good.server = ("bad", 1), ("good", 2)
        self.bad.bars.side_effect = ConnectionResetError("模拟断连")
        self.good.bars.return_value = bars()
        self.good.xdxr.return_value = pd.DataFrame()

    def test_connected_but_broken_session_is_discarded(self):
        self.provider._tls.adapter = self.bad
        self.provider._all_adapters.append(self.bad)
        with patch.object(self.provider, "_create_worker_adapter", return_value=self.good):
            result = self.provider.fetch_stock_daily("000001", 85)
        self.assertEqual(len(result), 2)
        self.bad.close.assert_called_once()
        self.assertNotIn(self.bad, self.provider._all_adapters)
        self.assertIs(self.provider._tls.adapter, self.good)

    def test_history_source_fallback_replaces_whole_window(self):
        replacement = bars().rename(columns={"vol": "volume"})
        replacement.attrs["volume_unit"] = "shares"
        with patch.object(config, "AUTOBUY_HISTORY_URL", "http://history.invalid"), \
             patch.object(self.provider, "_get_adapter", side_effect=ConnectionError("离线")), \
             patch("autobuy.history_client.fetch_history", return_value=replacement) as fallback:
            result = self.provider.fetch_stock_daily("000001", 85)
        self.assertEqual(result.attrs["volume_unit"], "shares")
        self.assertEqual(result["close"].tolist(), replacement["close"].tolist())
        fallback.assert_called_once()

    def test_deadline_stops_before_opening_a_session(self):
        self.provider.deadline = time.monotonic() - 1
        with patch.object(self.provider, "_create_worker_adapter") as create:
            with self.assertRaises(TimeoutError):
                self.provider.fetch_stock_daily("000001", 85)
        create.assert_not_called()

    def test_shared_circuit_persists_and_reopens_after_cooldown(self):
        from autobuy.market_recovery import RecoveryState
        path = str(Path(self.provider.cfg.scan.history_cache_path).parent / "state.json")
        state = RecoveryState(path)
        with patch.object(config, "AUTOBUY_MARKET_FAILURE_LIMIT", 2):
            state.failure("history", "bad:1", "000001", "bars", ConnectionError())
            state.failure("history", "bad:1", "000002", "bars", ConnectionError())
        other = RecoveryState(path)
        self.assertFalse(other.available("history", "bad:1"))
        with patch("autobuy.market_recovery.time.time", return_value=time.time()+1000):
            self.assertTrue(other.available("history", "bad:1"))

    def test_local_formula_error_is_not_retried_on_every_stock(self):
        from autobuy.market_recovery import RecoveryState
        state = RecoveryState(str(Path(self.provider.cfg.scan.history_cache_path).parent / "local.json"))
        with patch.object(config, "AUTOBUY_MARKET_FAILURE_LIMIT", 2):
            for code in ("000001", "000002"):
                state.failure("history", "local", code, "reversion", ValueError("样本异常"))
        self.assertFalse(state.available("history", "local"))
        self.assertTrue(state.available("quotes", "local"))



    def test_systemic_failure_stops_bulk_network_requests(self):
        self.provider.cfg.scan.max_workers = 1
        with patch.object(config, "AUTOBUY_HISTORY_URL", ""), \
             patch.object(self.provider, "_get_adapter", side_effect=ConnectionError("离线")) as connect:
            _, stats = self.provider.fetch_stocks_daily_fast(
                {str(i).zfill(6): "测试" for i in range(20)},
                "2026-12-30", datetime(2026, 12, 31, 8, 50), False)
        self.assertEqual(stats["fetch_errors"], 20)
        self.assertLessEqual(connect.call_count,
                             config.AUTOBUY_MARKET_FAILURE_LIMIT*config.AUTOBUY_MARKET_RETRY_NODES)

    def test_fallback_volume_is_not_multiplied_twice(self):
        frame = bars().rename(columns={"vol": "volume"})
        frame["volume"] *= 100
        frame.attrs.update(source="Tushare", volume_unit="shares")
        with patch.object(config, "AUTOBUY_HISTORY_URL", "http://history.invalid"), \
             patch.object(self.provider, "_get_adapter", side_effect=ConnectionError("离线")), \
             patch("autobuy.history_client.fetch_history", return_value=frame):
            result, stats = self.provider.fetch_stocks_daily_fast(
                {"000001": "测试"}, "2026-12-30", datetime(2026, 12, 31, 8, 50), False)
        self.assertEqual(result["000001"]["volume"].iloc[0], 10000.)
        self.assertEqual(stats["history_sources"]["Tushare"], 1)



    def test_sdk_connection_error_also_rotates_connected_session(self):
        from tdxpy.exceptions import TdxConnectionError
        self.bad.bars.side_effect = TdxConnectionError("模拟 SDK 断连")
        self.provider._tls.adapter = self.bad
        with patch.object(self.provider, "_create_worker_adapter", return_value=self.good):
            result = self.provider.fetch_stock_daily("000001", 85)
        self.assertEqual(len(result), 2)
        self.bad.close.assert_called_once()


class TestHistoryGateway(unittest.TestCase):
    def setUp(self):
        from autobuy.history_gateway import HistoryStore
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.calls = []
        def query(endpoint, **params):
            self.calls.append(endpoint)
            if endpoint == "adj_factor":
                return pd.DataFrame({"trade_date": ["20261229", "20261230"],
                                     "adj_factor": [1., 2.]})
            return pd.DataFrame({"ts_code": ["000001.SZ"]*2,
                "trade_date": ["20261229", "20261230"],
                "open": [10., 5.], "high": [10., 5.], "low": [10., 5.],
                "close": [10., 5.], "vol": [100., 200.], "amount": [1., 2.]})
        self.query = query
        self.store = HistoryStore(str(Path(temporary.name)/"market.db"), query=query, interval=0)
        self.addCleanup(self.store.close)

    def test_qfq_and_units_are_normalized_once(self):
        result = self.store.history("000001.SZ", 2, "2026-12-30")
        self.assertEqual([r["close"] for r in result["data"]], [5., 5.])
        self.assertEqual([r["volume"] for r in result["data"]], [10000., 20000.])
        self.assertEqual([r["amount"] for r in result["data"]], [1000., 2000.])
        self.assertEqual(result["asof"], "2026-12-30")
        self.assertEqual(result["volume_unit"], "shares")

    def test_repeated_request_is_served_from_durable_cache(self):
        self.store.history("000001.SZ", 2, "2026-12-30")
        self.store.history("000001.SZ", 2, "2026-12-30")
        self.assertEqual(self.calls, ["daily", "adj_factor"])
        from autobuy.history_gateway import HistoryStore
        other = HistoryStore(self.store.path, query=Mock(side_effect=AssertionError("不应联网")), interval=0)
        self.addCleanup(other.close)
        self.assertEqual(len(other.history("000001.SZ", 2, "2026-12-30")["data"]), 2)

    def test_concurrent_consumers_share_one_upstream_request(self):
        results = []
        threads = [threading.Thread(target=lambda: results.append(
            self.store.history("000001.SZ", 2, "2026-12-30"))) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(results), 4)
        self.assertEqual(self.calls, ["daily", "adj_factor"])

    def test_missing_adjustment_factor_never_returns_unadjusted_prices(self):
        original = self.query
        self.store.query = lambda endpoint, **kw: (
            pd.DataFrame() if endpoint == "adj_factor" else original(endpoint, **kw))
        with self.assertRaises(ValueError):
            self.store.history("000001.SZ", 2, "2026-12-30")
        self.assertEqual(self.store.conn.execute("SELECT count(*) FROM history").fetchone()[0], 0)

    def test_future_or_invalid_requests_are_rejected_before_network(self):
        for code, count, day in (("bad", 2, "2026-12-30"),
                                 ("000001.SZ", 0, "2026-12-30"),
                                 ("000001.SZ", 2, "2099-01-01")):
            with self.assertRaises(ValueError):
                self.store.history(code, count, day)
        self.assertEqual(self.calls, [])

    def test_source_errors_do_not_expose_tushare_credentials(self):
        from autobuy.history_gateway import create_server
        self.store.query = Mock(side_effect=RuntimeError("sensitive-token"))
        server = create_server(("127.0.0.1", 0), self.store, "reader-key")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        request = urllib.request.Request("http://127.0.0.1:%d/history?code=000001.SZ&bars=2&end=2026-12-30"
            % server.server_address[1], headers={"X-Autobuy-Data-Token": "reader-key"})
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(request, timeout=2)
        self.assertNotIn("sensitive-token", caught.exception.read().decode())

    def test_http_auth_and_client_contract(self):
        from autobuy.history_gateway import create_server
        from autobuy.history_client import fetch_history
        server = create_server(("127.0.0.1", 0), self.store, "reader-key")
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = "http://127.0.0.1:%d" % server.server_address[1]
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(url+"/health", timeout=2)
        self.assertEqual(caught.exception.code, 401)
        with patch.object(config, "AUTOBUY_HISTORY_URL", url), \
             patch.object(config, "AUTOBUY_HISTORY_API_KEY", "reader-key"):
            frame = fetch_history("000001", 2, "2026-12-30", time.monotonic()+3)
        self.assertEqual(frame.attrs["volume_unit"], "shares")
        self.assertEqual(frame["close"].tolist(), [5., 5.])




    def test_calendar_is_shared_and_validated(self):
        self.store.query = lambda endpoint, **kw: pd.DataFrame(
            {"cal_date": ["20261229", "20261230"], "is_open": [1, 1]})
        first = self.store.calendar("2026-12-29", "2026-12-30")
        self.store.query = Mock(side_effect=AssertionError("缓存不应重复取数"))
        self.assertEqual(self.store.calendar("2026-12-29", "2026-12-30"), first)
        self.assertEqual(len(first["data"]), 2)

    def test_stock_universe_is_available_when_tdx_listing_fails(self):
        self.store.query = lambda endpoint, **kw: pd.DataFrame({
            "ts_code": ["000001.SZ", "600000.SH"], "name": ["测试甲", "测试乙"]})
        result = self.store.universe()
        self.assertEqual(len(result["data"]), 2)
        self.assertEqual(result["source"], "Tushare")

    def test_wrong_collector_host_never_calls_tushare(self):
        import sys
        api = Mock()
        self.store.query = None
        with patch.object(config, "AUTOBUY_HISTORY_COLLECTOR_HOST", "another-machine"), \
             patch.object(config, "TUSHARE_TOKEN", "only-one-secret"), \
             patch.dict(sys.modules, {"tushare": SimpleNamespace(pro_api=api)}):
            with self.assertRaises(RuntimeError):
                self.store.history("000001.SZ", 2, "2026-12-30")
        api.assert_not_called()



    def test_missing_symbol_does_not_disable_other_history_requests(self):
        from autobuy.history_gateway import create_server
        from autobuy.history_client import fetch_history
        original = self.query
        self.store.query = lambda endpoint, **kw: (
            pd.DataFrame() if kw.get("ts_code")=="000002.SZ" else original(endpoint, **kw))
        server = create_server(("127.0.0.1", 0), self.store, "reader-key")
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with patch.object(config, "AUTOBUY_HISTORY_URL", "http://127.0.0.1:%d"%server.server_address[1]), \
             patch.object(config, "AUTOBUY_HISTORY_API_KEY", "reader-key"):
            with self.assertRaises(ValueError):
                fetch_history("000002", 2, "2026-12-30", time.monotonic()+3)
            self.assertEqual(len(fetch_history("000001", 2, "2026-12-30", time.monotonic()+3)), 2)



    def test_index_uses_explicit_exchange_and_no_stock_adjustment(self):
        self.store.query = lambda endpoint, **kw: (
            self.fail("指数不应查询股票复权因子") if endpoint=="adj_factor"
            else self.query(endpoint, **kw).assign(ts_code="000001.SH"))
        value = self.store.history("000001.SH", 2, "2026-12-30")
        self.assertEqual(value["adjustment"], "none")
        self.assertEqual(value["data"][0]["close"], 10.)

    def test_client_rejects_nonfinite_remote_prices(self):
        from autobuy.history_client import fetch_history
        value = self.store.history("000001.SZ", 2, "2026-12-30")
        value["data"][0]["close"] = float("nan")
        response = Mock()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.read.return_value = json.dumps(value).encode()
        with patch.object(config, "AUTOBUY_HISTORY_URL", "http://invalid-test"), \
             patch.object(config, "AUTOBUY_HISTORY_API_KEY", "reader-key"), \
             patch("urllib.request.urlopen", return_value=response):
            with self.assertRaises(ValueError):
                fetch_history("000001", 2, "2026-12-30", time.monotonic()+3)



    def test_old_cache_is_pruned_without_removing_fresh_results(self):
        old = time.time()-8*24*3600
        with patch("autobuy.history_gateway.time.time", return_value=old):
            self.store.history("000001.SZ", 2, "2026-12-30")
        self.store.history("000001.SZ", 1, "2026-12-30")
        self.store.history("000001.SZ", 2, "2026-12-30")
        self.assertEqual(self.calls, ["daily", "adj_factor"]*3)

    def test_upstream_diagnostics_are_local_and_redacted(self):
        self.store.query = Mock(side_effect=RuntimeError("模拟凭证 sensitive-token 被拒绝"))
        with patch.object(config, "TUSHARE_TOKEN", "sensitive-token"):
            with self.assertRaises(RuntimeError):
                self.store.history("000001.SZ", 2, "2026-12-30")
        diagnostic = Path(self.store.path).with_suffix(".error.json").read_text(encoding="utf-8")
        self.assertNotIn("sensitive-token", diagnostic)
        self.assertIn("daily", diagnostic)



    def test_bulk_days_are_reused_by_multiple_stocks(self):
        self.calls.clear()
        def query(endpoint, **kw):
            self.calls.append((endpoint, kw))
            if endpoint=="trade_cal":
                return pd.DataFrame({"cal_date": ["20261229", "20261230"], "is_open": [1, 1]})
            day = kw["trade_date"]
            if endpoint=="adj_factor":
                return pd.DataFrame({"ts_code": ["000001.SZ", "600000.SH"],
                    "trade_date": [day]*2, "adj_factor": [1. if day=="20261229" else 2.]*2})
            price = 10. if day=="20261229" else 5.
            return pd.DataFrame({"ts_code": ["000001.SZ", "600000.SH"], "trade_date": [day]*2,
                "open": [price]*2, "high": [price]*2, "low": [price]*2,
                "close": [price]*2, "vol": [100.]*2, "amount": [1.]*2})
        self.store.query = query
        self.store.prewarm("2026-12-30", 2)
        requests = len(self.calls)
        for code in ("000001.SZ", "600000.SH"):
            result = self.store.history(code, 2, "2026-12-30")
            self.assertEqual([r["close"] for r in result["data"]], [5., 5.])
        self.assertEqual(len(self.calls), requests)
        self.assertEqual(sum(item[0]=="daily" for item in self.calls), 2)

    def test_bulk_missing_factors_cannot_mark_day_complete(self):
        def query(endpoint, **kw):
            if endpoint=="trade_cal":
                return pd.DataFrame({"cal_date": ["20261230"], "is_open": [1]})
            if endpoint=="adj_factor":
                return pd.DataFrame()
            return self.query("daily", **kw)
        self.store.query = query
        with self.assertRaises(ValueError):
            self.store.prewarm("2026-12-30", 1)
        self.assertEqual(self.store.conn.execute("SELECT count(*) FROM raw_days").fetchone()[0], 0)



    def test_bulk_pagination_covers_stocks_beyond_first_page(self):
        def query(endpoint, **kw):
            if endpoint=="trade_cal":
                return pd.DataFrame({"cal_date": ["20261230"], "is_open": [1]})
            codes = ["000001.SZ", "000002.SZ", "600000.SH"][kw.get("offset", 0):kw.get("offset", 0)+2]
            result = dict(ts_code=codes, trade_date=["20261230"]*len(codes))
            if endpoint=="adj_factor":
                result["adj_factor"] = [1.]*len(codes)
            else:
                result.update({name: [5.]*len(codes) for name in ("open","high","low","close","vol","amount")})
            return pd.DataFrame(result)
        self.store.query = query
        with patch.object(config, "AUTOBUY_HISTORY_PAGE_SIZE", 2, create=True):
            self.store.prewarm("2026-12-30", 1)
        self.assertEqual(self.store.history("600000.SH", 1, "2026-12-30")["data"][0]["close"], 5.)



    def test_cold_request_starts_resumable_background_bulk_cache(self):
        def query(endpoint, **kw):
            if endpoint=="trade_cal":
                return pd.DataFrame({"cal_date": ["20261229", "20261230"], "is_open": [1, 1]})
            frame = self.query(endpoint, **kw).copy()
            if "ts_code" not in frame:
                frame["ts_code"] = "000001.SZ"
            return frame[frame["trade_date"].eq(kw["trade_date"])]
        self.store.query = query
        with patch.object(config, "AUTOBUY_HISTORY_AUTO_PREWARM", True), \
             patch.object(config, "AUTOBUY_HISTORY_BULK_BARS", 2):
            with self.assertRaises(RuntimeError):
                self.store.history("000001.SZ", 2, "2026-12-30")
            self.store._warm_thread.join(timeout=5)
            self.assertFalse(self.store.warm_status()["running"])
            self.assertNotIn("error_type", self.store.warm_status())
            self.assertEqual(len(self.store.history("000001.SZ", 2, "2026-12-30")["data"]), 2)



    def test_bulk_prewarm_stops_before_network_in_trading_window(self):
        with patch("autobuy.history_bulk.datetime") as clock, \
             patch("trade_calendar.is_trading_day", return_value=True):
            clock.now.return_value = datetime(2026, 12, 30, 14, 21)
            with self.assertRaises(TimeoutError):
                self.store.prewarm("2026-12-30", 1)
        self.assertEqual(self.calls, [])



    def test_collector_does_not_silently_shorten_an_existing_stock_history(self):
        frame = self.query("daily").iloc[-1:].copy()
        self.store.query = lambda endpoint, **kw: (
            pd.DataFrame({"trade_date":["20261230"], "adj_factor":[2.]})
            if endpoint=="adj_factor" else frame)
        with self.assertRaises(ValueError):
            self.store.history("000001.SZ", 800, "2026-12-30")


class TestAutoBuyIsolation(unittest.TestCase):
    def test_remote_workers_receive_reader_key_but_never_tushare_token(self):
        import os
        from autobuy.runtime import AutoBuyRuntime
        runtime = object.__new__(AutoBuyRuntime)
        with patch.object(config, "AUTOBUY_HISTORY_URL", "http://collector:18089"), \
             patch.object(config, "AUTOBUY_HISTORY_API_KEY", "reader-key"), \
             patch.object(config, "TUSHARE_TOKEN", "only-one-secret"), \
             patch.dict(os.environ, {"TUSHARE_TOKEN": "only-one-secret", "QMT_API_TOKEN": "trade-secret"}):
            for kind in ("calendar", "candidate_scan", "prewarm", "scan"):
                environment = runtime._worker_environment(kind)
                self.assertNotIn("TUSHARE_TOKEN", environment)
                self.assertNotIn("QMT_API_TOKEN", environment)
                self.assertEqual(environment["AUTOBUY_HISTORY_API_KEY"], "reader-key")

    def test_recovery_stays_outside_trading_window(self):
        from test.test_autobuy_console_20261211 import TestConsoleRuntime
        case = TestConsoleRuntime()
        case.setUp()
        self.addCleanup(case.doCleanups)
        runtime = case.runtime
        with patch.object(runtime, "cache_ready", return_value=False), \
             patch.object(runtime, "run_data_job", return_value=True) as job:
            self.assertFalse(runtime.recover_market_data(datetime(2026, 12, 30, 14, 25)))
            self.assertFalse(runtime.recover_market_data(datetime(2026, 12, 30, 14, 30)))
            job.assert_not_called()
            self.assertTrue(runtime.recover_market_data(datetime(2026, 12, 30, 13, 0)))
            job.assert_called_once()

    def test_candidate_pool_uses_only_autobuy_history_adapter(self):
        from autobuy.market_data import AutoBuyMarketData
        core = Mock()
        core.get_latest_xtdata.return_value = {"lastPrice": 10, "lastClose": 9}
        provider = Mock()
        provider.fetch_stock_daily.return_value = bars()
        dm = AutoBuyMarketData(core, provider)
        result = dm.download_history_data("000001.SZ", period="day")
        self.assertEqual(len(result), 2)
        core.download_history_data.assert_not_called()
        provider.fetch_stock_daily.assert_called_once()
        self.assertEqual(dm.get_latest_data("000001.SZ")["lastPrice"], 10)




    def test_recovery_job_failure_waits_for_next_recovery_slot(self):
        from test.test_autobuy_console_20261211 import TestConsoleRuntime
        case = TestConsoleRuntime()
        case.setUp()
        self.addCleanup(case.doCleanups)
        runtime = case.runtime
        runtime._market_recovery_budget = 30
        now = datetime(2026, 12, 30, 13, 0)
        with patch.object(runtime, "cache_ready", return_value=False), \
             patch.object(runtime, "worker", side_effect=RuntimeError("模拟离线")):
            runtime.run_data_job("prewarm", "recovery-1", now)
        row = runtime.store.get_job(runtime.key("prewarm", "recovery-1", now))
        self.assertEqual(row["status"], "failed")
        self.assertIsNone(row["next_retry_at"])


class TestCollectorProcess(unittest.TestCase):
    def test_same_token_cannot_start_two_collectors_on_this_computer(self):
        import os
        import socket
        import subprocess
        import sys
        import uuid
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        env = dict(os.environ, MINIQMT_DISABLE_DOTENV="1",
                   TUSHARE_TOKEN="test-only-"+uuid.uuid4().hex,
                   AUTOBUY_HISTORY_API_KEY="reader-key",
                   AUTOBUY_HISTORY_COLLECTOR_HOST=socket.gethostname(),
                   AUTOBUY_HISTORY_KEY_FILE=str(Path(temporary.name)/"key"),
                   AUTOBUY_HISTORY_DB=str(Path(temporary.name)/"history.db"))
        executable = sys.executable
        if os.name == "nt" and sys.prefix != sys.base_prefix:
            # 避免仅结束 venv 转发进程；保留该环境的依赖路径并直接持有实际子进程。
            executable = sys._base_executable
            env["PYTHONPATH"] = str(Path(sys.prefix) / "Lib" / "site-packages") + os.pathsep + env.get("PYTHONPATH", "")
        command = [executable, "-B", "-m", "autobuy.history_gateway", "--port", str(port)]
        root = str(Path(__file__).resolve().parents[1])
        process = subprocess.Popen(command, cwd=root, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        def stop():
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=5)
            process.stdout.close()
        self.addCleanup(stop)
        deadline = time.monotonic()+15
        while True:
            try:
                request = urllib.request.Request("http://127.0.0.1:%d/health"%port,
                    headers={"X-Autobuy-Data-Token": "reader-key"})
                with urllib.request.urlopen(request, timeout=.5) as response:
                    self.assertEqual(json.load(response)["service"], "autobuy-history")
                break
            except (OSError, urllib.error.URLError):
                if process.poll() is not None:
                    self.fail(process.stdout.read().decode("utf-8", errors="replace"))
                if time.monotonic()>=deadline:
                    self.fail("主采集服务未就绪")
                time.sleep(.05)
        duplicate = subprocess.run(command[:-1]+["0"], cwd=root, env=env,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=15)
        self.assertNotEqual(duplicate.returncode, 0)
        self.assertIn("BlockingIOError", duplicate.stdout.decode("utf-8", errors="replace"))



class TestMootdxReversionCompatibility(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        cfg = AppConfig()
        cfg.scan.history_cache_path = str(Path(temporary.name) / "history.pkl")
        self.provider = MootdxProvider(cfg)
        self.addCleanup(self.provider.close)
        self.adapter = Mock(server=("sample", 7709))
        self.raw = bars()
        self.events = pd.DataFrame([dict(year=2026, month=12, day=30, category=1,
                                        fenhong=0., peigu=0., peigujia=0., songzhuangu=10.)])
        self.adapter.bars.return_value = self.raw
        self.adapter.xdxr.return_value = self.events
        self.provider._tls.adapter = self.adapter
        control = patch.object(config, "AUTOBUY_HISTORY_URL", "")
        control.start()
        self.addCleanup(control.stop)

    def test_new_public_reversion_is_not_called(self):
        with patch("mootdx.tools.reversion.reversion",
                   side_effect=ValueError("The truth value of a DataFrame is ambiguous")) as public:
            result = self.provider.fetch_stock_daily("000001", 2)
        self.assertEqual(result["close"].tolist(), [5., 5.])
        public.assert_not_called()

    def test_legacy_qfq_prices_and_latest_anchor_are_preserved(self):
        result = self.provider.fetch_stock_daily("000001", 2)
        self.assertEqual(result["close"].tolist(), [5., 5.])
        self.assertEqual(result["date"].tolist(), ["2026-12-29", "2026-12-30"])

    def test_corporate_actions_with_date_column_are_adjusted(self):
        self.adapter.xdxr.return_value = self.events.drop(columns=["year", "month", "day"]).assign(date="2026-12-30")
        result = self.provider.fetch_stock_daily("000001", 2)
        self.assertEqual(result["close"].tolist(), [5., 5.])

    def test_corporate_actions_with_datetime_index_are_adjusted(self):
        self.adapter.xdxr.return_value = self.events.drop(columns=["year", "month", "day"]).set_axis(
            pd.DatetimeIndex(["2026-12-30"]))
        result = self.provider.fetch_stock_daily("000001", 2)
        self.assertEqual(result["close"].tolist(), [5., 5.])

    def test_invalid_event_dates_never_return_unadjusted_prices(self):
        self.events.loc[0, "month"] = 99
        with self.assertRaises(ValueError):
            self.provider.fetch_stock_daily("000001", 2)

    def test_adjustment_does_not_modify_shared_raw_frames(self):
        raw, events = self.raw.copy(deep=True), self.events.copy(deep=True)
        self.provider.fetch_stock_daily("000001", 2)
        pd.testing.assert_frame_equal(self.raw, raw)
        pd.testing.assert_frame_equal(self.events, events)

    def test_empty_corporate_actions_do_not_need_adjustment(self):
        self.adapter.xdxr.return_value = pd.DataFrame()
        with patch("mootdx.tools.reversion._reversion", side_effect=AssertionError("不应复权")):
            result = self.provider.fetch_stock_daily("000001", 2)
        self.assertEqual(result["close"].tolist(), [10., 5.])



class TestCalendarColdStart(unittest.TestCase):
    def setUp(self):
        import os
        import trade_calendar
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.database = self.root / "calendar.db"
        for control in (
            patch.dict(os.environ, {"MINIQMT_TRADE_CALENDAR_DB": str(self.database), "TUSHARE_TOKEN": ""}),
            patch.object(config, "TUSHARE_TOKEN", ""),
            patch.object(config, "AUTOBUY_HISTORY_URL", "")):
            control.start()
            self.addCleanup(control.stop)
        trade_calendar.clear_cache()
        self.addCleanup(trade_calendar.clear_cache)

    def test_january_second_without_cache_uses_december_last_session(self):
        from autobuy.runtime import completed_day
        self.assertEqual(completed_day(datetime(2027, 1, 2, 8, 54)), "2026-12-31")

    def test_new_year_after_publication_cutoff_is_still_closed(self):
        from autobuy.runtime import completed_day
        self.assertEqual(completed_day(datetime(2027, 1, 1, 20)), "2026-12-31")

    def test_first_reopening_day_before_close_uses_previous_session(self):
        from autobuy.runtime import completed_day
        self.assertEqual(completed_day(datetime(2027, 1, 4, 10)), "2026-12-31")

    def test_real_session_after_cutoff_uses_current_session(self):
        from autobuy.runtime import completed_day
        self.assertEqual(completed_day(datetime(2027, 1, 4, 20)), "2027-01-04")

    def test_calendar_bootstrap_never_needs_tushare_import_or_network(self):
        import sys
        from autobuy.runtime import completed_day
        with patch.dict(sys.modules, {"tushare": None}), \
             patch("trade_calendar._fetch_tushare_rows", side_effect=AssertionError("不应外呼")) as fetch:
            self.assertEqual(completed_day(datetime(2027, 1, 2, 9)), "2026-12-31")
        fetch.assert_not_called()

    def test_authoritative_emergency_closure_is_not_overwritten(self):
        import trade_calendar
        from autobuy.runtime import completed_day
        trade_calendar.upsert_calendar([("2027-01-04", 0)], source="tushare")
        self.assertEqual(completed_day(datetime(2027, 1, 5, 9)), "2026-12-31")
        self.assertEqual(trade_calendar.is_trading_day_confident("2027-01-04"), (False, True))

    def test_untrusted_weekday_rows_are_replaced_by_snapshot(self):
        import trade_calendar
        from autobuy.runtime import completed_day
        trade_calendar.upsert_calendar([("2027-01-01", 1)], source="weekday_fallback")
        self.assertEqual(completed_day(datetime(2027, 1, 2, 9)), "2026-12-31")
        self.assertEqual(trade_calendar.is_trading_day_confident("2027-01-01"), (False, True))

    def run_probe(self, now, sample_date):
        import importlib.util
        import sys
        script = Path(__file__).resolve().parents[1] / "scripts" / "verify_autobuy_market.py"
        spec = importlib.util.spec_from_file_location("calendar_probe_test", script)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        result = self.root / "report.json"
        provider = Mock()
        provider._recovery.snapshot.return_value = {}
        provider.fetch_stock_daily.return_value = pd.DataFrame({"date": [sample_date] * 85})
        # 模拟独立校验进程的模块表，避免整库回归先前导入的交易模块污染结果。
        with patch.dict(sys.modules), \
             patch.object(sys, "argv", [str(script), "--output", str(result)]), \
             patch.object(module, "datetime") as clock, \
             patch("autobuy.sector.provider.MootdxProvider", return_value=provider):
            for name in ("main", "trading_executor", "position_manager"):
                sys.modules.pop(name, None)
            clock.now.return_value = now
            status = module.main()
        return status, json.loads(result.read_text(encoding="utf-8"))

    def test_probe_passes_on_tokenless_cold_machine_and_reports_calendar(self):
        status, report = self.run_probe(datetime(2027, 1, 2, 8, 54), "2026-12-31")
        self.assertEqual(status, 0)
        self.assertEqual(report["expected_date"], "2026-12-31")
        self.assertTrue(report["calendar"]["confident"])
        self.assertTrue(report["passed"])

    def test_probe_still_rejects_stale_market_data(self):
        status, report = self.run_probe(datetime(2027, 1, 2, 8, 54), "2026-12-30")
        self.assertEqual(status, 1)
        self.assertFalse(report["passed"])

    def test_probe_does_not_certify_dates_outside_calendar_coverage(self):
        status, report = self.run_probe(datetime(2030, 1, 2, 8, 54), "2030-01-01")
        self.assertEqual(status, 1)
        self.assertFalse(report["calendar"]["confident"])
        self.assertFalse(report["passed"])


    def write_snapshot(self, filename, source, rows):
        import hashlib
        value = dict(source=source, exchange="SSE", start="2026-12-31", end="2027-01-02",
                     data=rows, sha256=hashlib.sha256(
                         json.dumps(rows, separators=(",", ":")).encode()).hexdigest())
        path = self.root / filename
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def test_snapshot_with_a_date_gap_is_not_certified(self):
        path = self.write_snapshot("gap.json", "tushare",
                                  [["2026-12-31", 1], ["2027-01-02", 0]])
        with patch.object(config, "AUTOBUY_CALENDAR_SNAPSHOT_FILE", str(path), create=True):
            status, report = self.run_probe(datetime(2027, 1, 2, 9), "2027-01-01")
        self.assertEqual(status, 1)
        self.assertFalse(report["calendar"]["confident"])

    def test_weekday_snapshot_is_not_certified(self):
        path = self.write_snapshot("weekday.json", "weekday_fallback",
                                  [["2026-12-31", 1], ["2027-01-01", 1], ["2027-01-02", 0]])
        with patch.object(config, "AUTOBUY_CALENDAR_SNAPSHOT_FILE", str(path), create=True):
            status, report = self.run_probe(datetime(2027, 1, 2, 9), "2027-01-01")
        self.assertEqual(status, 1)
        self.assertFalse(report["calendar"]["confident"])

    def test_modified_snapshot_with_wrong_checksum_is_not_certified(self):
        path = self.write_snapshot("tampered.json", "tushare",
                                  [["2026-12-31", 1], ["2027-01-01", 1], ["2027-01-02", 0]])
        value = json.loads(path.read_text(encoding="utf-8"))
        value["data"][1][1] = 0
        path.write_text(json.dumps(value), encoding="utf-8")
        with patch.object(config, "AUTOBUY_CALENDAR_SNAPSHOT_FILE", str(path)):
            status, report = self.run_probe(datetime(2027, 1, 2, 9), "2027-01-01")
        self.assertEqual(status, 1)
        self.assertFalse(report["calendar"]["confident"])
        self.assertEqual(report["calendar"]["snapshot_error"], "ValueError")

    def test_tokenless_calendar_worker_never_calls_tushare(self):
        import pickle
        import sys
        from autobuy import worker
        result = self.root / "calendar.pkl"
        request = self.root / "request.json"
        request.write_text(json.dumps(dict(kind="calendar", now="2027-01-02T09:00:00",
                                          timeout_seconds=30, result=str(result))), encoding="utf-8")
        with patch.object(sys, "argv", ["worker", str(request)]), \
             patch.dict(sys.modules, {"tushare": None}), \
             patch("trade_calendar._fetch_tushare_rows", side_effect=AssertionError("不应外呼")) as fetch:
            self.assertEqual(worker.main(), 0)
        fetch.assert_not_called()
        with result.open("rb") as stream:
            report = pickle.load(stream)
        self.assertFalse(report["degraded"])
        self.assertTrue(report["confident"])
        self.assertGreater(report["count"], 0)


if __name__ == "__main__":
    unittest.main()
