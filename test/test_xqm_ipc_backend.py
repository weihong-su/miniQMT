"""网关 IPC 接入的配置、持久防重、失效保护与客户端衔接回归。"""
import concurrent.futures
from datetime import datetime, timedelta
import json
import subprocess
import sys
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import config
from test.test_ipc_full_chain import _IpcSnapshotBase
from xtquant_manager.account import AccountConfig, XtQuantAccount
from xtquant_manager.manager import XtQuantManager


class TestGatewayIpcBackend(_IpcSnapshotBase):
    def setUp(self):
        super().setUp()
        self.snapshot()
        self.patches = [
            patch.object(config, "XQM_REQUEST_DATA_DIR", str(Path(self.root) / "requests"), create=True),
            patch.object(config, "QMT_IPC_DEAL_POLL_INTERVAL", 0.02),
        ]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)
        self.write("status/heartbeat.json", {"account_id": self.acc, "ts": time.time()})
        self.write("status/quotes.json", {
            "account_id": self.acc, "timestamp": datetime.now().isoformat(),
            "quotes": {"000001.SZ": {"lastPrice": 10, "time": int(time.time()*1000)}},
            "instruments": {"000001.SZ": {"UpStopPrice": 11, "DownStopPrice": 9}}})
        self.manager = XtQuantManager()
        self.addCleanup(self.manager.shutdown)

    def write(self, relative, value):
        path = Path(self.trader.ipc_root) / relative
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def connect(self):
        with patch.object(XtQuantAccount, "_connect_xttrader",
                          side_effect=AssertionError("IPC 不得连接原生交易服务")), \
             patch.object(XtQuantAccount, "_connect_xtdata",
                          side_effect=AssertionError("IPC 不得连接原生行情服务")):
            self.assertTrue(self.manager.register_account(AccountConfig(
                account_id=self.acc, backend="ipc", ipc_root=self.root)))
        return self.manager.get_account(self.acc)

    def submit(self, account, request_id="same-request", **overrides):
        order = dict(stock_code="000001.SZ", order_type=23, order_volume=100,
                     price_type=11, price=10, request_id=request_id)
        order.update(overrides)
        return account.order_stock(**order)

    def test_explicit_ipc_connects_without_native_sdk(self):
        account = self.connect()
        self.assertEqual(account.get_state()["backend"], "ipc")
        self.assertFalse(account.get_state()["xttrader_available"])
        self.assertEqual(account.query_positions(strict=True)[0]["股票余额"], 500)
        self.assertEqual(account.query_asset()["总资产"], 10000)

    def test_duplicate_request_returns_one_order(self):
        account = self.connect()
        first = self.submit(account)
        self.assertEqual(first, self.submit(account))
        self.assertEqual(len(list(Path(self.trader._dir("orders", "pending")).glob("*.json"))), 1)

    def test_concurrent_duplicate_request_is_published_once(self):
        account = self.connect()
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            ids = list(pool.map(lambda _: self.submit(account), range(20)))
        self.assertEqual(len(set(ids)), 1)
        self.assertGreater(ids[0], 0)
        self.assertEqual(len(list(Path(self.trader._dir("orders", "pending")).glob("*.json"))), 1)

    def test_conflicting_duplicate_request_is_rejected(self):
        account = self.connect()
        self.submit(account)
        with self.assertRaises(ValueError):
            self.submit(account, order_volume=200)

    def test_request_survives_new_account_instance(self):
        account = self.connect()
        oid = self.submit(account)
        account.disconnect()
        from xtquant_manager.ipc_account import XtQuantIpcAccount
        other = XtQuantIpcAccount(AccountConfig(account_id=self.acc, backend="ipc", ipc_root=self.root))
        self.addCleanup(other.disconnect)
        self.assertTrue(other.connect())
        self.assertEqual(self.submit(other), oid)
        self.assertEqual(other.get_request("same-request")["order_id"], oid)

    def test_stale_snapshot_is_not_empty_portfolio(self):
        account = self.connect()
        self.snapshot(timestamp=(datetime.now()-timedelta(hours=1)).isoformat())
        self.assertIsNone(account.query_positions(strict=True))
        from xtquant_manager.exceptions import XtQuantDataUnavailableError
        with self.assertRaises(XtQuantDataUnavailableError):
            account.query_positions()
        self.assertFalse(account.ping())

    def test_missing_benchmark_quote_does_not_disconnect_account(self):
        account = self.connect()
        self.write("status/quotes.json", {
            "account_id": self.acc, "timestamp": datetime.now().isoformat(), "quotes": {}})
        self.assertTrue(account.ping())
        self.assertTrue(account.is_healthy())

    def test_details_and_unsupported_history_capability(self):
        account = self.connect()
        self.assertEqual(account.get_instrument_detail("000001.SZ")["UpStopPrice"], 11)
        self.assertFalse(account.get_state()["capabilities"]["history"])
        self.assertEqual(account.get_market_data_ex([], ["000001.SZ"]), {})
        self.assertFalse(account.download_history_data("000001.SZ"))

    def test_stop_terminates_poller_and_reconnect_creates_only_one(self):
        account = self.connect()
        first = account._ipc._poller_thread
        account.disconnect()
        self.assertFalse(first.is_alive())
        self.assertTrue(account.connect())
        self.assertTrue(account._ipc._poller_thread.is_alive())
        self.assertIsNot(first, account._ipc._poller_thread)

    def test_real_fill_identity_and_account_are_preserved(self):
        account = self.connect()
        received = []
        account.register_trade_callback(received.append)
        oid = self.submit(account)
        self.write("orders/done/ord_%s.json" % oid, dict(
            account_id=self.acc, order_id=oid, status="filled", action="buy",
            stock_code="000001.SZ", filled_volume=100, total_volume=100,
            filled_price=10, orig_timestamp=datetime.now().isoformat(),
            deals=[dict(trade_id="REAL_FILL", volume=100, price=10, amount=1000,
                        time=int(time.time()))]))
        deadline = time.monotonic()+2
        while not received and time.monotonic()<deadline:
            time.sleep(0.02)
        self.assertEqual([t.traded_id for t in received], ["REAL_FILL"])
        self.assertEqual(account.query_trades()[0]["成交编号"], "REAL_FILL")
        self.assertEqual(account.get_request("same-request")["status"], "filled")

    def test_backend_change_with_inflight_order_is_rejected(self):
        account = self.connect()
        self.submit(account)
        with self.assertRaises(ValueError):
            self.manager.register_account(AccountConfig(account_id=self.acc, qmt_path="NO_REAL_QMT"))
        self.assertIs(self.manager.get_account(self.acc), account)

    def test_per_instance_roots_do_not_mutate_global_configuration(self):
        from qmt_ipc_trader import QmtIpcTrader
        from qmt_ipc_data import QmtIpcDataAdapter
        original = config.QMT_IPC_ROOT
        other_root = str(Path(self.root) / "other")
        trader = QmtIpcTrader(account="OTHER", ipc_root=other_root)
        adapter = QmtIpcDataAdapter(account="OTHER", ipc_root=other_root)
        self.assertEqual(trader.ipc_root, str(Path(other_root) / "OTHER"))
        self.assertEqual(adapter.root, trader.ipc_root)
        self.assertEqual(config.QMT_IPC_ROOT, original)

    def test_native_default_and_invalid_backend(self):
        self.assertEqual(AccountConfig(account_id="NATIVE", qmt_path="dummy").backend, "xttrader")
        with self.assertRaises(ValueError):
            AccountConfig(account_id="INVALID", qmt_path="dummy", backend="unsupported")

    def test_account_path_escape_is_rejected(self):
        with self.assertRaises(ValueError):
            AccountConfig(account_id="../escape", backend="ipc", ipc_root=self.root)




class TestGatewayIpcHttp(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        from xtquant_manager.client import ClientConfig, XtQuantClient
        from xtquant_manager.security import SecurityConfig
        from xtquant_manager.server import create_app
        self.harness = TestGatewayIpcBackend()
        self.harness.setUp()
        self.addCleanup(self.harness.doCleanups)
        self.account = self.harness.connect()
        self.patch = patch.object(XtQuantManager, "get_instance", return_value=self.harness.manager)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.session = TestClient(create_app(SecurityConfig(api_token="audit-local-token", rate_limit=0)))
        self.addCleanup(self.session.close)
        self.client = XtQuantClient(ClientConfig(base_url="http://127.0.0.1",
                                   account_id=self.harness.acc, api_token="audit-local-token"))
        self.client._session = self.session
        self.addCleanup(self.client.close)
        interval = patch.object(config, "XQM_CALLBACK_POLL_INTERVAL", 0.02, create=True)
        interval.start()
        self.addCleanup(interval.stop)
        self.assertIsNotNone(self.client.connect())

    def order(self, request_id="http-request"):
        return self.client.order_stock("000001.SZ", 23, 100, 11, 10, request_id=request_id)

    def test_http_response_loss_recovers_original_order_id(self):
        import httpx
        original = self.session.request
        def lose_post(method, *args, **kwargs):
            response = original(method, *args, **kwargs)
            if method.upper() == "POST":
                raise httpx.ReadTimeout("模拟服务端已处理但响应丢失")
            return response
        with patch.object(self.session, "request", side_effect=lose_post):
            oid = self.order()
        self.assertEqual(oid, self.account.get_request("http-request")["order_id"])
        self.assertEqual(self.order(), oid)
        self.assertEqual(len(list(Path(self.harness.trader._dir("orders", "pending")).glob("*.json"))), 1)

    def test_unreachable_receipt_remains_unknown_without_resubmission(self):
        import httpx
        from xtquant_manager.exceptions import XtQuantOrderUnknownError
        original = self.session.request
        def lose_all(method, *args, **kwargs):
            if method.upper() == "POST":
                original(method, *args, **kwargs)
            raise httpx.ReadTimeout("模拟响应与核对通道都不可用")
        with patch.object(self.session, "request", side_effect=lose_all):
            with self.assertRaises(XtQuantOrderUnknownError) as caught:
                self.order()
        self.assertEqual(caught.exception.request_id, "http-request")
        self.assertGreater(self.order(), 0)
        self.assertEqual(len(list(Path(self.harness.trader._dir("orders", "pending")).glob("*.json"))), 1)

    def test_http_stale_snapshot_never_becomes_empty_portfolio(self):
        from xtquant_manager.exceptions import XtQuantDataUnavailableError
        self.harness.snapshot(timestamp=(datetime.now()-timedelta(hours=1)).isoformat())
        with self.assertRaises(XtQuantDataUnavailableError):
            self.client.position()
        self.assertFalse(self.client.position_snapshot_valid)

    def test_actual_position_manager_async_mapping_and_cancel_shim(self):
        import position_manager
        oid = self.order()
        manager = position_manager.PositionManager.__new__(position_manager.PositionManager)
        manager.qmt_trader = self.client
        with patch.object(config, "USE_SYNC_ORDER_API", False):
            started = time.monotonic()
            self.assertEqual(manager._get_real_order_id(oid), oid)
            self.assertLess(time.monotonic()-started, 0.5)
        queried = self.client.xt_trader.query_stock_order(self.client.acc, oid)
        self.assertEqual(queried.order_id, oid)
        self.assertEqual(self.client.xt_trader.cancel_order_stock(self.client.acc, oid), 0)

    def test_http_instrument_details_and_capabilities(self):
        self.assertEqual(self.client.get_instrument_detail("000001.SZ")["UpStopPrice"], 11)
        self.assertFalse(self.client.get_account_status()["capabilities"]["history"])

    def test_invalid_http_volume_and_direction_are_rejected(self):
        for values in ({"order_volume": True}, {"order_volume": 100.5}, {"order_type": 999}):
            payload = dict(stock_code="000001.SZ", order_type=23, order_volume=100,
                           price_type=11, price=10)
            payload.update(values)
            response = self.session.post("/api/v1/accounts/%s/orders" % self.harness.acc,
                                        json=payload, headers={"X-API-Token": "audit-local-token"})
            self.assertEqual(response.status_code, 422)

    def test_http_callback_delivers_real_fill_once(self):
        received = []
        self.client.register_trade_callback(received.append)
        oid = self.order()
        self.harness.write("orders/done/ord_%s.json" % oid, dict(
            account_id=self.harness.acc, order_id=oid, status="filled", action="buy",
            stock_code="000001.SZ", filled_volume=100, total_volume=100,
            filled_price=10, orig_timestamp=datetime.now().isoformat(),
            deals=[dict(trade_id="HTTP_REAL_FILL", volume=100, price=10, amount=1000,
                        time=int(time.time()))]))
        deadline = time.monotonic()+3
        while not received and time.monotonic()<deadline:
            time.sleep(0.02)
        self.assertEqual([trade.traded_id for trade in received], ["HTTP_REAL_FILL"])
        time.sleep(0.08)
        self.assertEqual(len(received), 1)


    def test_remote_quote_diagnostics_preserve_trade_rejection(self):
        from data_manager import DataManager, MarketDataHealthTracker
        from xtquant_manager.client import XtDataAdapter
        self.harness.write("status/quotes.json", {
            "account_id": self.harness.acc, "timestamp": datetime.now().isoformat(),
            "quotes": {"000001.SZ": {"lastPrice": 8, "time": int((time.time()-120)*1000)}}})
        manager = DataManager.__new__(DataManager)
        manager.xt = XtDataAdapter(self.client)
        manager.market_health = MarketDataHealthTracker()
        with patch.object(config, "ENABLE_QMT_IPC_FALLBACK", False), \
             patch.object(config, "is_continuous_trade_time", return_value=True):
            self.assertIsNone(manager.get_latest_data("000001"))
        self.assertEqual(self.client.get_quote_status("000001.SZ")["reason"], "quote_expired")
        with patch.object(config, "is_continuous_trade_time", return_value=False):
            reference = manager.get_latest_data("000001")
        self.assertEqual(reference["_source"], "QMT_IPC")
        self.assertFalse(reference["_tradable"])
        self.assertFalse(manager.is_quote_tradable("000001", reference))

    def test_ipc_stop_profit_does_not_trade_from_stale_account_price(self):
        from xtquant_manager.stop_profit import StopProfitConfig, StopProfitMonitor
        monitor = StopProfitMonitor(self.harness.manager)
        position = {"证券代码": "000001", "股票余额": 500, "可用余额": 300,
                    "成本价": 10, "市价": 8}
        self.harness.write("status/quotes.json", {
            "account_id": self.harness.acc, "timestamp": datetime.now().isoformat(),
            "quotes": {"000001.SZ": {"lastPrice": 8, "time": int((time.time()-120)*1000)}}})
        with patch.object(config, "is_continuous_trade_time", return_value=True), \
             patch.object(monitor, "_emit_signal") as emit:
            monitor._check_position(self.harness.acc, self.account, position, StopProfitConfig())
        emit.assert_not_called()


    def test_explicit_rejection_maps_without_async_lookup_delay(self):
        import position_manager
        self.harness.write("status/heartbeat.json", {"account_id": self.harness.acc,
                           "ts": time.time()-120})
        oid = self.order()
        self.assertEqual(oid, -1)
        manager = position_manager.PositionManager.__new__(position_manager.PositionManager)
        manager.qmt_trader = self.client
        with patch.object(config, "USE_SYNC_ORDER_API", False):
            start = time.monotonic()
            self.assertEqual(manager._get_real_order_id(oid), -1)
            self.assertLess(time.monotonic()-start, 0.5)

    def test_unknown_gateway_sell_cannot_expire_into_new_submission(self):
        from types import SimpleNamespace
        from trading_executor import TradingExecutor
        executor = TradingExecutor.__new__(TradingExecutor)
        executor.position_manager = SimpleNamespace(qmt_trader=self.client)
        executor.order_cache = {}
        executor._mark_unknown_order_submission("000001.SZ", "SELL", None, 10, 100,
                                                "stop_loss", request_id="unknown-sell")
        with patch.object(config, "ASYNC_ORDER_UNKNOWN_COOLDOWN_SECONDS", 0):
            self.assertTrue(executor._has_recent_unknown_order_submission("000001.SZ", "SELL"))
            oid = self.client.order_stock("000001.SZ", 24, 100, 11, 10, request_id="unknown-sell")
            self.assertFalse(executor._has_recent_unknown_order_submission("000001.SZ", "SELL"))
        self.assertIn(str(oid), executor.order_cache)

    def test_archived_receipt_resolves_persistent_request(self):
        oid = self.order("archived-request")
        folder = Path(self.harness.trader.ipc_root) / "orders" / "done_archive"
        folder.mkdir()
        (folder / ("ord_%s.json" % oid)).write_text(json.dumps(dict(
            account_id=self.harness.acc, order_id=oid, status="filled", action="buy",
            stock_code="000001.SZ", total_volume=100, filled_volume=100,
            filled_price=10, orig_timestamp=datetime.now().isoformat(),
            deals=[dict(trade_id='ARCHIVED_FILL', volume=100, price=10, amount=1000)])), encoding="utf-8")
        self.assertEqual(self.client.get_request("archived-request")["status"], "filled")
        self.assertFalse(self.account.has_live_requests())


    def test_ipc_gateway_does_not_require_importable_native_sdk(self):
        program = (
            "import importlib.abc,sys,json,config; "
            "exec('class NoSdk(importlib.abc.MetaPathFinder):\\n"
            " def find_spec(self, fullname, path=None, target=None):\\n"
            "  if fullname == \"xtquant\" or fullname.startswith(\"xtquant.\"): "
            "raise ModuleNotFoundError(\"原生SDK不可用\")'); "
            "sys.meta_path.insert(0,NoSdk()); "
            "from xtquant_manager.account import AccountConfig; "
            "from xtquant_manager.ipc_account import XtQuantIpcAccount; "
            "config.XQM_REQUEST_DATA_DIR=" + repr(str(Path(self.harness.root)/"no_sdk_requests")) + "; "
            "a=XtQuantIpcAccount(AccountConfig(account_id=" + repr(self.harness.acc) +
            ",backend='ipc',ipc_root=" + repr(self.harness.root) + ")); "
            "assert a.connect(); "
            "assert a.query_positions()[0]['股票余额']==500; "
            "assert a.get_full_tick(['000001.SZ'])['000001.SZ']['lastPrice']==10; "
            "a.disconnect(); print('NO_SDK_OK')")
        result = subprocess.run([sys.executable, "-c", program], capture_output=True,
                                text=True, encoding="utf-8", timeout=20)
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        self.assertIn("NO_SDK_OK", result.stdout)

    def test_gateway_accepted_publish_exception_is_not_replayed(self):
        original = self.account._ipc.order_stock_async
        def published_then_failed(*args, **kwargs):
            original(*args, **kwargs)
            raise RuntimeError("模拟发布后回执写入失败")
        with patch.object(self.account._ipc, "order_stock_async", side_effect=published_then_failed):
            oid = self.order("publish-unknown")
        self.assertEqual(self.order("publish-unknown"), oid)
        self.assertEqual(len(list(Path(self.harness.trader._dir("orders", "pending")).glob("*.json"))), 1)

    def test_launcher_accepts_ipc_without_qmt_path(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
        import _launcher
        target = Path(self.harness.root)/"account_config.json"
        target.write_text(json.dumps({"account_id": "IPC_ONLY", "backend": "ipc",
                                      "ipc_root": self.harness.root}), encoding="utf-8")
        with patch.object(_launcher, "CONFIG_PATH", target):
            self.assertEqual(_launcher.load_accounts()[0]["backend"], "ipc")
            self.assertEqual(_launcher.check_account_config()["accounts"][0]["issues"], [])


    def test_cold_registration_publishes_config_before_producer_starts(self):
        from xtquant_manager.ipc_account import XtQuantIpcAccount
        root = Path(self.harness.root)/"cold_root"
        account = XtQuantIpcAccount(AccountConfig(account_id="COLD_IPC", backend="ipc",
                                                ipc_root=str(root), reconnect_base_wait=0))
        self.addCleanup(account.disconnect)
        self.assertFalse(account.connect())
        folder = root/"COLD_IPC"
        self.assertEqual(json.loads((folder/"config.json").read_text(encoding="utf-8"))["account_id"],
                         "COLD_IPC")
        self.assertEqual(list((folder/"orders/pending").glob("*.json")), [])
        (folder/"status/heartbeat.json").write_text(json.dumps(
            {"account_id": "COLD_IPC", "ts": time.time()}), encoding="utf-8")
        (folder/"status/account.json").write_text(json.dumps(
            {"account_id": "COLD_IPC", "timestamp": datetime.now().isoformat(),
             "positions": [], "available": 10000, "total_asset": 10000,
             "frozen": 0, "market_value": 0}), encoding="utf-8")
        self.assertTrue(account.ping())
        self.assertTrue(account._ipc._poller_thread.is_alive())


    def test_embedded_gateway_forwards_ipc_backend_and_has_one_strategy_owner(self):
        import main
        server_factory = Mock()
        manager = Mock()
        with patch.object(config, "ENABLE_XTQUANT_MANAGER", True), \
             patch.object(config, "get_all_accounts_config", return_value=[
                 {"account_id": "EMBEDDED_IPC", "backend": "ipc", "ipc_root": self.harness.root}]), \
             patch("xtquant_manager.XtQuantServer", server_factory), \
             patch("xtquant_manager.XtQuantManager.get_instance", return_value=manager):
            self.assertIs(main._start_xtquant_manager_server(), server_factory.return_value)
        account_config = manager.register_account.call_args.args[0]
        self.assertEqual(account_config.backend, "ipc")
        self.assertEqual(account_config.ipc_root, self.harness.root)
        self.assertEqual(account_config.qmt_path, "")
        self.assertFalse(server_factory.call_args.kwargs["config"].enable_stop_profit)

    def test_standalone_strategy_settings_reach_actual_server_config(self):
        from xtquant_manager.standalone_config import StandaloneConfig
        from xtquant_manager.standalone import StandaloneApplication
        settings = StandaloneConfig(enable_stop_profit=False, stop_loss_ratio=-0.1,
                                    stop_profit_interval=4, stop_profit_dedup_seconds=80)
        server_config = StandaloneApplication(settings)._build_server_config()
        self.assertFalse(server_config.enable_stop_profit)
        self.assertFalse(server_config.stop_profit_config.enabled)
        self.assertEqual(server_config.stop_profit_config.stop_loss_ratio, -0.1)
        self.assertEqual(server_config.stop_profit_config.monitor_interval, 4)
        self.assertEqual(server_config.stop_profit_config.signal_dedup_seconds, 80)


    def test_malformed_receipt_does_not_poison_http_trade_queries(self):
        oid = self.order("valid-trade")
        good = dict(account_id=self.harness.acc, order_id=oid, status="filled", action="buy",
                    stock_code="000001.SZ", total_volume=100, filled_volume=100,
                    filled_price=10, orig_timestamp=datetime.now().isoformat(),
                    deals=[dict(trade_id="VALID_HTTP_FILL", volume=100, price=10, amount=1000)])
        self.harness.write("orders/done/ord_%s.json" % oid, good)
        self.harness.write("orders/done/ord_1.json", dict(good, order_id=1, deals=[{"volume": 100}]))
        self.assertEqual(self.client.query_stock_trades()["成交编号"].tolist(), ["VALID_HTTP_FILL"])

    def test_position_columns_and_precision_match_gateway_contract(self):
        from qmt_ipc_trader import QmtIpcTrader
        row = self.account.query_positions()[0]
        self.assertTrue(set(XtQuantAccount.POSITION_COLUMNS).issubset(row))
        self.assertEqual(row["冻结数量"], 200)
        local = QmtIpcTrader(account=self.harness.acc, ipc_root=self.harness.root)
        for code in ("000001.SZ", "159001.SZ", "123001.SZ", "519001.SH"):
            self.assertEqual(self.client.select_slippage(code, 10), local.select_slippage(code, 10))


    def test_zero_fill_terminal_receipt_remains_unknown(self):
        oid = self.order("zero-fill")
        self.harness.write("orders/done/ord_%s.json" % oid, dict(
            account_id=self.harness.acc, order_id=oid, status="filled", action="buy",
            stock_code="000001.SZ", total_volume=100, filled_volume=0, filled_price=0,
            orig_timestamp=datetime.now().isoformat(), deals=[]))
        self.assertEqual(self.client.get_request("zero-fill")["status"], "published")
        self.assertEqual(self.client.xt_trader.query_stock_order(self.client.acc, oid).order_status, 48)

    def test_gateway_recovery_probe_only_contacts_actual_http_client(self):
        import threading
        import position_manager
        manager = position_manager.PositionManager.__new__(position_manager.PositionManager)
        manager.qmt_trader = self.client
        manager._reconnect_lock = threading.Lock()
        manager._reconnect_in_progress = False
        with patch.object(config, "ENABLE_SIMULATION_MODE", False), \
             patch.object(config, "ENABLE_XTQUANT_MANAGER", True):
            self.assertTrue(manager._probe_qmt_recovered())


    def test_ipc_history_capability_skips_native_history_requests(self):
        with patch.object(self.session, "request") as request:
            self.assertEqual(self.client.get_market_data_ex([], ["000001.SZ"]), {})
            self.assertFalse(self.client.download_history_data("000001.SZ"))
        request.assert_not_called()


    def test_native_and_ipc_accounts_share_gateway_without_quote_leakage(self):
        from types import SimpleNamespace
        with patch.object(XtQuantAccount, "connect", return_value=True):
            self.harness.manager.register_account(AccountConfig(account_id="NATIVE", qmt_path="MOCK_NATIVE"))
        native = self.harness.manager.get_account("NATIVE")
        native._connected = True
        native._last_ping_ok_time = time.time()
        native._acc = SimpleNamespace(account_id="NATIVE", account_type="STOCK")
        native._xt_trader = SimpleNamespace(
            query_stock_positions=lambda account: [SimpleNamespace(
                account_id="NATIVE", account_type="STOCK", stock_code="600000.SH",
                volume=1000, can_use_volume=500, open_price=10, market_value=10000)],
            query_stock_orders=lambda account: [], query_stock_trades=lambda account: [], stop=lambda: None)
        native._xtdata = SimpleNamespace(get_full_tick=Mock(side_effect=AssertionError("不读取其他账号行情")))
        with self.harness.manager._registry_lock:
            account = self.harness.manager._accounts.pop(self.harness.acc)
            self.harness.manager._accounts[self.harness.acc] = account
        self.harness.write("status/quotes.json", {
            "account_id": self.harness.acc, "timestamp": datetime.now().isoformat(),
            "quotes": {"000001.SZ": {"lastPrice": 10, "lastClose": 5, "time": int(time.time()*1000)}}})
        response = self.session.get("/api/positions", headers={
            "X-API-Token": "audit-local-token", "X-Account-Id": self.harness.acc})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        positions = data.get("positions", data.get("data", []))
        if isinstance(positions, dict):
            positions = positions["positions"]
        self.assertEqual(positions[0]["change_percentage"], 100)
        native._xtdata.get_full_tick.assert_not_called()
        response = self.session.get("/api/v1/accounts/NATIVE/positions",
                                    headers={"X-API-Token": "audit-local-token"})
        self.assertEqual(response.json()["data"]["positions"][0]["股票余额"], 1000)
        self.assertEqual(self.client.position().iloc[0]["股票余额"], 500)
