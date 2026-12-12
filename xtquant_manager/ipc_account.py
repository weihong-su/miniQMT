"""文件 IPC 账号适配器：复用协议客户端，向网关提供统一账号接口。"""
import math
import os
import re
import sqlite3
import sys
import time
import uuid

import config as project_config
from .account import XtQuantAccount
from .exceptions import XtQuantDataUnavailableError, XtQuantOrderUnknownError
from .request_store import RequestStore
from order_utils import classify_position_restriction

_ipc_directory = os.path.join(os.path.dirname(os.path.dirname(__file__)), "qmt-trader")
if _ipc_directory not in sys.path:
    sys.path.insert(0, _ipc_directory)
from qmt_ipc_trader import QmtIpcTrader, _next_order_id
from qmt_ipc_data import IpcSnapshotUnavailable, QmtIpcDataAdapter


class XtQuantIpcAccount(XtQuantAccount):
    def __init__(self, config):
        super().__init__(config)
        self._ipc = QmtIpcTrader(account=config.account_id, account_type=config.account_type,
                                path=config.qmt_path or None, ipc_root=config.ipc_root)
        self._data = QmtIpcDataAdapter(account=config.account_id, ipc_root=self._ipc.ipc_base_root)
        self._requests = RequestStore(config.account_id)
        self._closed = False
        self._ipc.register_disconnect_callback(self._on_disconnect_event)

    def connect(self):
        with self._conn_lock:
            self._closed = False
            self._reconnect_abort.clear()
            return super().connect()

    def _do_connect(self):
        if self._closed:
            return False
        try:
            if self._ipc.connect() is None or not self.ping():
                self._connected = False
                return False
            self._connected = True
            self._connected_at = self._last_ping_ok_time = time.time()
            return True
        except (OSError, RuntimeError):
            self._connected = False
            return False

    def disconnect(self):
        self._closed = True
        self._reconnect_abort.set()
        with self._conn_lock:
            self._connected = False
            self._last_ping_ok_time = None
        self._ipc.stop()

    def reconnect(self):
        with self._conn_lock:
            if self._reconnecting or self._closed:
                return False
            self._reconnecting = True
        try:
            self._reconnect_abort.clear()
            wait = min(self.config.reconnect_base_wait * 2**min(self._reconnect_attempts, 10),
                       project_config.QMT_IPC_RECONNECT_MAX_INTERVAL_SECONDS)
            if self._reconnect_abort.wait(wait):
                return False
            success = self._do_connect()
            self._reconnect_attempts = 0 if success else self._reconnect_attempts + 1
            return success
        finally:
            self._reconnecting = False

    def ping(self):
        try:
            ready = self._data.get_readiness(stock_list=[])
            valid = ready['heartbeat']['available'] and ready['account']['available']
        except (OSError, RuntimeError):
            valid = False
        with self._conn_lock:
            if self._closed:
                return False
            if valid:
                self._ipc._start_deal_poller()
                self._last_ping_ok_time = time.time()
            self._connected = valid
        return valid

    def is_healthy(self):
        return self._connected and self.ping()

    def _invoke(self, operation, function):
        started = time.monotonic()
        try:
            result = function()
        except (IpcSnapshotUnavailable, OSError, ValueError, TypeError) as error:
            self.metrics.record_call(operation, success=False,
                                     latency_ms=(time.monotonic()-started)*1000, error_msg=str(error))
            raise XtQuantDataUnavailableError(str(error)) from error
        self.metrics.record_call(operation, success=True,
                                 latency_ms=(time.monotonic()-started)*1000)
        return result

    @staticmethod
    def _records(value):
        return value.astype(object).where(value.notna(), None).to_dict("records") if hasattr(value, "to_dict") else value

    def query_positions(self, strict=False):
        try:
            rows = self._invoke("query_positions", lambda: self._records(self._ipc.position()))
            for index, value in enumerate(rows):
                row = rows[index] = dict.fromkeys(self.POSITION_COLUMNS)
                row.update(value)
                available = row.get('可用余额')
                row['冻结数量'] = row['股票余额'] - available if available is not None else None
                row.update(classify_position_restriction(
                    row, orders=self.query_orders(strict=True), trades=self.query_trades(),
                    position_asof=row.get("快照时间")))
            return rows
        except XtQuantDataUnavailableError:
            if strict:
                return None
            raise

    def query_asset(self):
        rows = self._invoke("query_asset", lambda: self._records(self._ipc.balance()))
        return rows[0]

    def _sync_requests(self):
        for row in self._requests.live():
            receipt = self._ipc._find_done_record(row["order_id"])
            if receipt and receipt.get("status") in ("submitted", "pending", "partial", "filled", "partial_cancelled", "cancelled", "rejected", "error"):
                self._requests.update(row["request_id"], receipt.get("status", "unknown"),
                                      receipt.get("error"))

    def query_orders(self, strict=False):
        try:
            self._invoke("query_orders", self._ipc._read_account_snapshot)
            self._sync_requests()
            rows = self._records(self._ipc.query_stock_orders())
            known = {str(row["订单编号"]) for row in rows}
            for request in self._requests.live():
                if str(request["order_id"]) in known:
                    continue
                payload = request["payload"]
                rows.append({"资金账号": self.config.account_id,
                    "证券代码": payload["stock_code"][:6], "订单编号": request["order_id"],
                    "委托类型": payload["order_type"], "委托数量": payload["order_volume"],
                    "委托价格": payload["price"], "委托状态": 48, "成交数量": 0,
                    "报单时间": int(request["created_at"]), "状态描述": request["status"],
                    "策略名称": payload["strategy_name"], "委托备注": payload["order_remark"]})
            return rows
        except XtQuantDataUnavailableError:
            if strict:
                return None
            raise

    def query_trades(self):
        self._invoke("query_trades", self._ipc._read_account_snapshot)
        rows = self._records(self._ipc.query_stock_trades())
        for row in rows:
            row["成交价格"] = row["成交均价"]
        return rows

    def get_full_tick(self, stock_codes):
        result = self._invoke("get_full_tick", lambda: self._data.get_full_tick(stock_codes))
        return {code: dict(tick, _source="QMT_IPC",
                           _quote_status=self._data.get_quote_status(code))
                for code, tick in result.items()}

    def get_quote_status(self, stock_code):
        return self._data.get_quote_status(stock_code)

    def get_instrument_detail(self, stock_code):
        return self._invoke("get_instrument_detail", lambda: self._data.get_instrument_detail(stock_code))

    def get_market_data_ex(self, fields, stock_list, **kwargs):
        return {}

    def download_history_data(self, stock_code, **kwargs):
        return False

    def order_stock(self, stock_code, order_type, order_volume, price_type, price,
                    strategy_name="", order_remark="", request_id=None):
        if (order_type not in (23, 24) or isinstance(order_volume, bool) or
                not isinstance(order_volume, int) or order_volume <= 0 or
                not isinstance(price, (int, float)) or not math.isfinite(price) or price < 0 or
                (price_type == 11 and price <= 0)):
            raise ValueError("委托方向、数量或价格无效")
        stock_code = self._ipc.adjust_stock(stock_code)
        if not re.fullmatch(r"\d{6}\.(SH|SZ|BJ)", stock_code or ""):
            raise ValueError("证券代码无效")
        request_id = request_id or uuid.uuid4().hex
        if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", request_id):
            raise ValueError("request_id 格式无效")
        payload = dict(stock_code=stock_code, order_type=order_type, order_volume=order_volume,
                       price_type=price_type, price=float(price), strategy_name=strategy_name,
                       order_remark=order_remark)
        self._sync_requests()
        # 旧请求即使断连也可核对；新请求必须取得有效账户来源。
        existing = self._requests.get(request_id)
        if existing is None:
            if not self.ping():
                raise XtQuantDataUnavailableError("IPC 账户尚未就绪")
        for _ in range(project_config.QMT_IPC_ORDER_ID_RETRIES):
            try:
                row, created = self._requests.reserve(request_id, payload, self._ipc.ipc_base_root,
                                                      _next_order_id())
                break
            except sqlite3.IntegrityError:
                continue
        else:
            raise RuntimeError("无法取得唯一委托号")
        if not created:
            return row["order_id"]
        try:
            order_id = self._ipc.order_stock_async(**payload, order_id=row["order_id"],
                                                   request_id=request_id)
            if order_id is None:
                self._requests.update(request_id, "error", "指令未发布")
                return -1
            self._requests.update(request_id, "published")
            return order_id
        except Exception as error:
            self._requests.update(request_id, "unknown", str(error))
            raise XtQuantOrderUnknownError(request_id, row["order_id"]) from error

    def get_request(self, request_id):
        self._sync_requests()
        row = self._requests.get(request_id)
        if row is None:
            return None
        return {key: row[key] for key in ("request_id", "order_id", "status", "created_at", "updated_at", "error")}

    def has_live_requests(self):
        self._sync_requests()
        return bool(self._requests.live())

    def cancel_order(self, order_id):
        return self._invoke("cancel_order", lambda: self._ipc.cancel_order_stock(order_id))

    def register_trade_callback(self, cb):
        self._ipc.register_trade_callback(cb)

    def register_order_callback(self, cb):
        self._ipc.register_order_callback(cb)

    def register_disconnect_callback(self, cb):
        with self._conn_lock:
            if cb not in self._disconnect_callbacks:
                self._disconnect_callbacks.append(cb)

    def _on_disconnect_event(self):
        with self._conn_lock:
            self._connected = False
            self._last_ping_ok_time = None
            callbacks = list(self._disconnect_callbacks)
        for callback in callbacks:
            callback()

    def get_state(self):
        try:
            stocks = list(self._data._snapshot().get("quotes", {}))
        except IpcSnapshotUnavailable:
            stocks = []
        ready = self._data.get_readiness(stock_list=stocks)
        return dict(account_id=self.config.account_id, backend="ipc",
                    connected=self.is_healthy(), reconnecting=self._reconnecting, slippage=self._ipc.slippage,
                    reconnect_attempts=self._reconnect_attempts,
                    last_ping_ok_time=self._last_ping_ok_time, connected_at=self._connected_at,
                    xtdata_available=False, xttrader_available=False, readiness=ready,
                    ready=ready['ready'], trading_ready=ready['trading_ready'],
                    capabilities=dict(history=False, instruments=True, requests=True,
                                      source="QMT_IPC"))
