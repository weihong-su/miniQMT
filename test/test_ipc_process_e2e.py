"""两个独立 Python 进程通过真实 IPC 文件完成交易闭环，柜台由内存模型模拟。"""
from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import patch

import config
from qmt_ipc_trader import QmtIpcTrader


def producer(root, mode):
    """在子进程主线程运行原版执行器，只替换 QMT 原生 API。"""
    os.environ["QMT_IPC_ROOT"] = root
    os.environ["QMT_IPC_TOP_LEVEL_WORKER"] = "0"
    # 执行器导入时还会调用一次 main，导入期禁止发现测试账号。
    os.environ["QMT_IPC_ACCOUNT_FILTER"] = "AUDIT_IMPORT_BLOCK"
    import QMT_trade_executor as ex
    orders = {}
    def quantity(value):
        if mode == "reject":
            return 0
        if value.get("cancelled"):
            return 200
        age = time.monotonic() - value["created"]
        return 1000 if age > 0.45 and mode != "cancel" else (200 if age > 0.12 else 0)
    def submit(*args):
        account, stock, volume, marker = args[2], args[3], args[6], args[9]
        orders[marker] = dict(account=account, stock=stock, volume=volume,
                              created=time.monotonic(), side=48 if args[0] == 23 else 49)
        if mode == "unknown":
            raise RuntimeError("模拟已提交后响应丢失")
        return -1 if mode == "reject" else None
    def cancel(sysid, account, kind, context):
        orders[sysid.removeprefix("SYS_")]["cancelled"] = True
        return True
    def reader(account, kind, category):
        if mode == "ledger" and category.upper() in ("ACCOUNT", "POSITION"):
            volume, cash = 1000, 30000.0
            for value in orders.values():
                if value["account"] != account:
                    continue
                filled = quantity(value)
                amount = min(filled, 200)*10 + max(0, filled-200)*10.5
                direction = 1 if value["side"] == 48 else -1
                volume += direction*filled
                cash -= direction*amount
            if category.upper() == "ACCOUNT":
                return [types.SimpleNamespace(m_dBalance=cash+volume*10,
                                              m_dAvailable=cash, m_dFrozen=0)]
            return [types.SimpleNamespace(m_strAccountID=account, m_strInstrumentID="000001",
                    m_nVolume=volume, m_nCanUseVolume=volume, m_dOpenPrice=10,
                    m_dLastPrice=10, m_dMarketValue=volume*10)] if volume else []
        if category.upper() == "ACCOUNT":
            return [types.SimpleNamespace(m_dBalance=20000, m_dAvailable=10000, m_dFrozen=0)]
        if category.upper() == "POSITION":
            return [types.SimpleNamespace(m_strAccountID=account, m_strInstrumentID="000001",
                    m_nVolume=1000, m_nCanUseVolume=1000, m_dOpenPrice=10,
                    m_dLastPrice=10, m_dMarketValue=10000)]
        rows = []
        for marker, value in orders.items():
            if value["account"] != account:
                continue
            volume = quantity(value)
            common = dict(m_strAccountID=account, m_strInstrumentID=value["stock"][:6],
                          m_strExchangeID=value["stock"].split(".")[-1],
                          m_strOrderSysID="SYS_" + marker, m_nOffsetFlag=value["side"])
            if category == "ORDER":
                status = 53 if value.get("cancelled") else (56 if volume == 1000 else 55 if volume else 50)
                rows.append(types.SimpleNamespace(**common, m_strRemark=marker,
                            m_nVolumeTotalOriginal=value["volume"],
                            m_nVolumeTraded=volume, m_nOrderStatus=status))
            elif category == "DEAL" and volume:
                fills = [(200, 10, "A")] + ([(800, 10.5, "B")] if volume == 1000 else [])
                for count, price, suffix in fills:
                    rows.append(types.SimpleNamespace(**common, m_strTradeID=marker + suffix,
                        m_nVolume=count, m_dPrice=price, m_dTradeAmount=count * price,
                        m_strTradeDate=datetime.now().strftime("%Y%m%d"),
                        m_strTradeTime=datetime.now().strftime("%H:%M:%S")))
        return rows
    context = types.SimpleNamespace(
        get_full_tick=lambda stocks: {stock: dict(lastPrice=10, time=int(time.time()*1000))
                                     for stock in stocks},
        get_instrumentdetail=lambda stock: dict(UpStopPrice=11, DownStopPrice=9))
    ex.get_trade_detail_data, ex.passorder, ex.cancel = reader, submit, cancel
    ex._CONTEXT_INFO["obj"] = context
    ex._ensure_heartbeat_thread = lambda account: False
    ex.ACCOUNT_FILTER = ""
    if mode == "ledger":
        ex.SNAPSHOT_INTERVAL_SEC = 0.1
    deadline = time.monotonic() + (90 if mode == "ledger" else 20)
    while time.monotonic() < deadline and not (Path(root) / "STOP").exists():
        for account in ex.discover_accounts():
            ex.handle_account(account)
        time.sleep(0.02)
    (Path(root) / "submissions.json").write_text(json.dumps(list(orders)), encoding="utf-8")


class TestFileProcessEndToEnd(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="ipc_process_")
        self.addCleanup(self.temporary.cleanup)
        self.root = self.temporary.name
        for item in (patch.object(config, "QMT_IPC_ROOT", self.root),
                     patch.object(config, "ENABLE_SIMULATION_MODE", True),
                     patch.object(config, "USE_SYNC_ORDER_API", False),
                     patch.object(config, "QMT_IPC_DEAL_POLL_INTERVAL", 0.02),
                     patch.object(config, "QMT_IPC_SECRET", "")):
            item.start()
            self.addCleanup(item.stop)
        self.traders = []
        self.process = None
        self.addCleanup(self.shutdown)

    def shutdown(self):
        for trader in self.traders:
            trader.stop()
            if trader._poller_thread:
                trader._poller_thread.join(2)
        if self.process is not None:
            (Path(self.root) / "STOP").touch()
            try:
                self.process.wait(5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
            self.assertEqual(self.process.returncode, 0)

    def wait_for(self, condition, seconds=10):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if condition():
                return
            time.sleep(0.02)
        logs = list((Path(self.root) / "qmt_log").glob("*.txt"))
        detail = "\n".join(path.read_text(encoding="utf-8")[-2500:] for path in logs)
        self.fail("等待独立生产进程的 IPC 状态超时: " + detail)

    def start(self, mode="fill", accounts=("IPC_PROCESS_A",)):
        for account in accounts:
            trader = QmtIpcTrader(account=account, is_slippage=False)
            trader._ensure_dirs()
            trader._write_ipc_config()
            self.traders.append(trader)
        self.process = subprocess.Popen([sys.executable, str(Path(__file__).resolve()),
            "--producer", self.root, mode], stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.wait_for(lambda: all(Path(trader._dir("status", "account.json")).exists()
                                   for trader in self.traders))
        for trader in self.traders:
            self.assertIsNotNone(trader.connect())
        return self.traders[0]

    def test_buy_partial_then_full_fill_preserves_real_deals(self):
        trader = self.start()
        received = []
        trader.register_trade_callback(received.append)
        oid = trader.buy("000001.SZ", amount=1000, price=10)
        self.wait_for(lambda: sum(row.traded_volume for row in received) == 1000)
        self.assertEqual([row.traded_volume for row in received], [200, 800])
        self.assertEqual([row.traded_price for row in received], [10, 10.5])
        self.assertEqual(trader.xt_trader.query_stock_order(trader.acc, oid).order_status, 56)
        self.assertEqual(trader.query_stock_trades()["成交数量"].sum(), 1000)
        self.assertEqual(trader.position().iloc[0]["股票余额"], 1000)

    def test_partial_fill_then_cancel_retains_filled_quantity(self):
        trader = self.start("cancel")
        received = []
        trader.register_trade_callback(received.append)
        oid = trader.buy("000001.SZ", amount=1000, price=10)
        self.wait_for(lambda: len(received) == 1)
        self.assertEqual(trader.cancel_order_stock(oid), 0)
        self.wait_for(lambda: trader.xt_trader.query_stock_order(trader.acc, oid).order_status == 53)
        self.assertEqual(sum(row.traded_volume for row in received), 200)

    def test_unknown_submit_is_reconciled_without_second_request(self):
        trader = self.start("unknown")
        received = []
        trader.register_trade_callback(received.append)
        trader.buy("000001.SZ", amount=1000, price=10)
        self.wait_for(lambda: sum(row.traded_volume for row in received) == 1000)
        self.assertEqual(len(list(Path(trader._dir("orders", "done")).glob("*.json"))), 1)

    def test_two_accounts_keep_real_file_callbacks_isolated(self):
        self.start(accounts=("IPC_PROCESS_A", "IPC_PROCESS_B"))
        first, second = self.traders
        received_a, received_b = [], []
        first.register_trade_callback(received_a.append)
        second.register_trade_callback(received_b.append)
        first.buy("000001.SZ", amount=1000, price=10)
        second.sell("000001.SZ", amount=1000, price=10)
        self.wait_for(lambda: sum(row.traded_volume for row in received_a) == 1000
                             and sum(row.traded_volume for row in received_b) == 1000)
        self.assertEqual({row.account_id for row in received_a}, {"IPC_PROCESS_A"})
        self.assertEqual({row.account_id for row in received_b}, {"IPC_PROCESS_B"})
        self.assertEqual({row.order_type for row in received_a}, {23})
        self.assertEqual({row.order_type for row in received_b}, {24})


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--producer":
        producer(sys.argv[2], sys.argv[3])
    else:
        unittest.main()
