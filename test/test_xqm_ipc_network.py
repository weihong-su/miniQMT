"""真实 HTTP、网关进程、大 QMT 模拟生产进程和主程序记账的集成测试。"""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import config


def serve_gateway(root, port):
    import uvicorn
    from xtquant_manager.account import AccountConfig
    from xtquant_manager.manager import XtQuantManager
    from xtquant_manager.security import SecurityConfig
    from xtquant_manager.server import create_app
    config.XQM_REQUEST_DATA_DIR = str(Path(root) / "local_requests")
    manager = XtQuantManager.get_instance()
    for account in ("IPC_NETWORK_A", "IPC_NETWORK_B"):
        manager.register_account(AccountConfig(account_id=account, backend="ipc", ipc_root=root))
    server = uvicorn.Server(uvicorn.Config(
        create_app(SecurityConfig(api_token="network-audit-token", rate_limit=0)),
        host="127.0.0.1", port=port, log_level="error", lifespan="off"))
    def stop_when_requested():
        while not (Path(root) / "STOP_GATEWAY").exists():
            time.sleep(0.05)
        server.should_exit = True
    threading.Thread(target=stop_when_requested, daemon=True).start()
    try:
        server.run()
    finally:
        manager.shutdown()


class TestGatewayNetwork(unittest.TestCase):
    def setUp(self):
        import requests
        self.requests = requests
        self.temporary = tempfile.TemporaryDirectory(prefix="xqm_network_")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.processes, self.logs, self.clients = [], [], []
        self.addCleanup(self.shutdown)
        for account in ("IPC_NETWORK_A", "IPC_NETWORK_B"):
            directory = self.root / account
            directory.mkdir()
            (directory / "config.json").write_text(json.dumps({
                "account_id": account, "stocks": ["000001.SZ"], "quote_interval": 0.1}),
                encoding="utf-8")
        producer = str(Path(__file__).with_name("test_ipc_process_e2e.py"))
        self.launch([sys.executable, producer, "--producer", str(self.root), "ledger"], "producer")
        self.wait_for(lambda: (self.root / "IPC_NETWORK_A/status/account.json").exists())
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            self.port = listener.getsockname()[1]
        self.base = "http://127.0.0.1:%s" % self.port
        self.launch([sys.executable, str(Path(__file__).resolve()),
                     "--gateway", str(self.root), str(self.port)], "gateway")
        self.wait_for(self.available)

    def launch(self, command, label):
        log = open(self.root / (label + ".log"), "w", encoding="utf-8")
        self.logs.append(log)
        process = subprocess.Popen(command, stdout=log, stderr=log,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.processes.append(process)

    def available(self):
        try:
            response = self.requests.get(self.base + "/api/v1/health",
                                         headers={"X-API-Token": "network-audit-token"}, timeout=1)
            return response.status_code == 200
        except self.requests.RequestException:
            return False

    def wait_for(self, condition, seconds=20):
        deadline = time.monotonic()+seconds
        while time.monotonic()<deadline:
            if condition():
                return
            time.sleep(0.03)
        detail = "\n".join(path.read_text(encoding="utf-8")[-2500:]
                           for path in self.root.glob("*.log"))
        self.fail("网络集成状态等待超时: " + detail)

    def client(self, account="IPC_NETWORK_A"):
        from xtquant_manager.client import XtQuantClient, ClientConfig
        client = XtQuantClient(ClientConfig(base_url=self.base, account_id=account,
                               api_token="network-audit-token", timeout=3))
        self.clients.append(client)
        self.assertIsNotNone(client.connect())
        return client

    def shutdown(self):
        for client in self.clients:
            client.close()
        (self.root / "STOP_GATEWAY").touch()
        (self.root / "STOP").touch()
        for process in reversed(self.processes):
            try:
                process.wait(6)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            self.assertEqual(process.returncode, 0)
        for handle in self.logs:
            handle.close()

    def test_real_http_two_accounts_buy_sell_and_callbacks(self):
        first, second = self.client(), self.client("IPC_NETWORK_B")
        received_a, received_b = [], []
        first.register_trade_callback(received_a.append)
        second.register_trade_callback(received_b.append)
        oid_a = first.order_stock("000001.SZ", 23, 1000, 11, 10, request_id="network-buy")
        oid_b = second.order_stock("000001.SZ", 24, 1000, 11, 10, request_id="network-sell")
        self.assertEqual(first.order_stock("000001.SZ", 23, 1000, 11, 10,
                                          request_id="network-buy"), oid_a)
        self.wait_for(lambda: sum(t.traded_volume for t in received_a)==1000
                             and sum(t.traded_volume for t in received_b)==1000)
        self.assertEqual({t.order_id for t in received_a}, {oid_a})
        self.assertEqual({t.order_id for t in received_b}, {oid_b})
        self.assertEqual({t.account_id for t in received_a}, {"IPC_NETWORK_A"})
        self.assertEqual({t.order_type for t in received_b}, {24})
        self.assertEqual(len(first.query_stock_trades()), 2)
        self.wait_for(lambda: first.position().iloc[0]["股票余额"] == 2000)

    def test_real_http_reply_loss_does_not_create_second_broker_order(self):
        import httpx
        client = self.client()
        session = client._get_session()
        original = session.request
        def lose_response(method, *args, **kwargs):
            response = original(method, *args, **kwargs)
            if method.upper() == "POST":
                raise httpx.ReadTimeout("模拟真实 HTTP 响应丢失")
            return response
        with patch.object(session, "request", side_effect=lose_response):
            oid = client.order_stock("000001.SZ", 23, 1000, 11, 10, request_id="network-lost")
        self.wait_for(lambda: (client.get_request("network-lost") or {}).get("status")=="filled")
        self.assertEqual(client.get_request("network-lost")["order_id"], oid)
        self.assertEqual(len(list((self.root / "IPC_NETWORK_A/orders/done").glob("*.json"))), 1)

    def test_position_manager_and_executor_record_real_fills(self):
        import data_manager
        import position_manager
        import trading_executor
        from contextlib import ExitStack
        data_folder = self.root / "main_data"
        data_folder.mkdir()
        with ExitStack() as stack:
            for name, value in {
                "ENABLE_SIMULATION_MODE": False, "ENABLE_XTQUANT_MANAGER": True,
                "ENABLE_QMT_IPC_FALLBACK": False, "ENABLE_QMT_RPC_FALLBACK": False,
                "ENABLE_GRID_TRADING": False, "XTQUANT_MANAGER_URL": self.base,
                "XTQUANT_MANAGER_TOKEN": "network-audit-token", "USE_SYNC_ORDER_API": False,
                "DATA_DIR": str(data_folder), "DB_PATH": str(data_folder / "trading.db"),
                "STOCK_POOL": ["000001.SZ"], "STOCK_POOL_FILE": str(data_folder / "stock_pool.json"),
            }.items():
                stack.enter_context(patch.object(config, name, value))
            stack.enter_context(patch.object(config, "get_account_config",
                return_value={"account_id": "IPC_NETWORK_A", "account_type": "STOCK"}))
            stack.enter_context(patch.object(config, "is_trade_time", return_value=True))
            stack.enter_context(patch.object(config, "is_continuous_trade_time", return_value=True))
            stack.enter_context(patch.object(data_manager, "_instance", None))
            stack.enter_context(patch.object(position_manager, "_instance", None))
            stack.enter_context(patch.object(trading_executor, "_instance", None))
            stack.enter_context(patch.object(position_manager.PositionManager, "start_sync_thread"))
            pm = position_manager.get_position_manager()
            executor = trading_executor.get_trading_executor()
            import settlement_db
            self.assertTrue(settlement_db.ensure_schema(config.DB_PATH))
            try:
                oid = executor.buy_stock("000001.SZ", volume=1000, price=10, strategy="network_test")
                self.assertIsNotNone(oid)
                def fills():
                    with pm.data_manager._db_lock:
                        return pm.conn.execute("SELECT trade_id FROM trade_records WHERE trade_id IN (?,?)",
                            ("ipc:%sA" % oid, "ipc:%sB" % oid)).fetchall()
                self.wait_for(lambda: len(fills())==2)
                self.assertEqual(len(fills()), 2)
                self.assertEqual(pm.qmt_trader.order_id_map[oid], oid)
            finally:
                pm.stop_flag = True
                pm.qmt_trader.close()
                adapter_client = getattr(pm.data_manager.xt, "_client", None)
                if adapter_client:
                    adapter_client.close()
                pm.memory_conn.close()
                pm.conn.close()


if __name__ == "__main__":
    if len(sys.argv)>1 and sys.argv[1]=="--gateway":
        serve_gateway(sys.argv[2], int(sys.argv[3]))
    else:
        unittest.main()
