"""XtQuantManager 接入文件 IPC 的能力验收；未实现的能力应明确失败。"""
from datetime import datetime
import json
from pathlib import Path
import time
from unittest.mock import patch

import config
from fastapi.testclient import TestClient
from qmt_ipc_data import QmtIpcDataAdapter
from test.test_ipc_full_chain import _IpcSnapshotBase
from xtquant_manager.account import XtQuantAccount
from xtquant_manager.manager import XtQuantManager
from xtquant_manager.security import SecurityConfig
from xtquant_manager.server import create_app


class TestGatewayIpcAcceptance(_IpcSnapshotBase):
    def setUp(self):
        super().setUp()
        self.snapshot()
        status = Path(self.trader._dir("status"))
        (status / "heartbeat.json").write_text(json.dumps(
            {"account_id": self.acc, "ts": time.time()}), encoding="utf-8")
        (status / "quotes.json").write_text(json.dumps({
            "account_id": self.acc, "timestamp": datetime.now().isoformat(),
            "quotes": {"000001.SZ": {"lastPrice": 10, "time": int(time.time()*1000)}}}),
            encoding="utf-8")
        receipt = dict(order_id=9201, account_id=self.acc, status="filled", action="buy",
                       stock_code="000001.SZ", total_volume=100, filled_volume=100,
                       filled_price=10, orig_timestamp=datetime.now().isoformat(),
                       deals=[dict(trade_id="IPC_ACCEPTANCE_FILL", volume=100,
                                   price=10, amount=1000, time=int(time.time()))])
        Path(self.trader._dir("orders", "done", "ord_9201.json")).write_text(
            json.dumps(receipt), encoding="utf-8")
        for item in (patch.object(config, "ENABLE_QMT_IPC_FALLBACK", True),
                     patch.object(config, "USE_SYNC_ORDER_API", False),
                     patch.object(config, "XQM_REQUEST_DATA_DIR", str(Path(self.root) / "requests")),
                     patch.object(XtQuantAccount, "_connect_xtdata", return_value=False),
                     patch.object(XtQuantAccount, "_connect_xttrader", return_value=False)):
            item.start()
            self.addCleanup(item.stop)
        XtQuantManager.reset_instance()
        self.addCleanup(XtQuantManager.reset_instance)
        self.client = TestClient(create_app(SecurityConfig(api_token="audit-local-token")))
        self.addCleanup(self.client.close)
        self.client.headers["X-API-Token"] = "audit-local-token"
        self.registration = self.client.post("/api/v1/accounts", json={
            "account_id": self.acc, "qmt_path": "NO_REAL_QMT",
            "backend": "ipc", "ipc_root": self.root,
            "account_type": "STOCK"}).json()
        self.base = "/api/v1/accounts/" + self.acc

    def test_control_direct_ipc_can_read_positions_and_assets(self):
        self.assertEqual(self.trader.position().iloc[0]["股票余额"], 500)
        self.assertEqual(self.trader.balance().iloc[0]["总资产"], 10000)

    def test_control_direct_ipc_can_read_quotes_and_real_fills(self):
        ticks = QmtIpcDataAdapter(account=self.acc).get_full_tick(["000001.SZ"])
        self.assertEqual(ticks["000001.SZ"]["lastPrice"], 10)
        self.assertEqual(self.trader.query_stock_trades().iloc[0]["成交编号"],
                         "IPC_ACCEPTANCE_FILL")

    def test_control_main_client_switches_are_mutually_exclusive(self):
        from position_manager import _create_qmt_trader
        with patch.object(config, "ENABLE_XTQUANT_MANAGER", True):
            with self.assertRaisesRegex(ValueError, "互斥"):
                _create_qmt_trader()

    def test_gateway_registers_available_ipc_without_native_xttrader(self):
        self.assertTrue(self.registration["data"]["connected"],
                        "文件 IPC 就绪时，网关应能通过 IPC 注册连接")

    def test_gateway_http_positions_are_read_from_ipc(self):
        response = self.client.get(self.base + "/positions")
        self.assertEqual(response.status_code, 200)
        rows = response.json()["data"]["positions"]
        self.assertEqual([row["股票余额"] for row in rows], [500])

    def test_gateway_http_assets_are_read_from_ipc(self):
        response = self.client.get(self.base + "/asset")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["data"].get("总资产"), 10000)

    def test_gateway_http_quotes_are_read_from_ipc(self):
        response = self.client.get("/api/v1/market/tick", params={
            "account_id": self.acc, "stock_codes": "000001.SZ"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["data"].get("000001.SZ", {}).get("lastPrice"), 10)

    def test_gateway_http_orders_are_read_from_ipc(self):
        response = self.client.get(self.base + "/orders")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()["data"]["orders"]), 1)

    def test_gateway_http_real_trades_are_read_from_ipc(self):
        response = self.client.get(self.base + "/trades")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()["data"]["trades"]), 1)

    def test_gateway_http_buy_publishes_ipc_request(self):
        response = self.client.post(self.base + "/orders", json={
            "stock_code": "000001.SZ", "order_type": 23, "order_volume": 100,
            "price_type": 11, "price": 10})
        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.json()["success"], response.json())
        self.assertEqual(len(list(Path(self.trader._dir("orders", "pending")).glob("*.json"))), 1)

    def test_gateway_http_sell_publishes_ipc_request(self):
        response = self.client.post(self.base + "/orders", json={
            "stock_code": "000001.SZ", "order_type": 24, "order_volume": 100,
            "price_type": 11, "price": 10})
        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.json()["success"], response.json())
        files = list(Path(self.trader._dir("orders", "pending")).glob("*.json"))
        self.assertEqual(len(files), 1)
        self.assertEqual(json.loads(files[0].read_text(encoding="utf-8"))["action"], "sell")

    def test_gateway_http_cancel_publishes_ipc_cancel(self):
        response = self.client.delete(self.base + "/orders/9202")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["data"]["result"], 0)
        self.assertTrue(Path(self.trader._dir("cancel", "cancel_9202.json")).exists())

    def test_gateway_status_reflects_available_ipc(self):
        response = self.client.get(self.base + "/status")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["data"]["connected"])
