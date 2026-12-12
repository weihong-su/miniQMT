"""
XtQuantClient — HTTP 客户端，接口兼容 easy_qmt_trader

通过 HTTP 与 XtQuantManager 服务通信，暴露与 easy_qmt_trader 相同的方法签名。
失败时返回空 DataFrame/dict，不抛异常（与现有行为一致）。

Usage:
    from xtquant_manager.client import XtQuantClient

    client = XtQuantClient(
        base_url="http://127.0.0.1:8888",
        account_id="55009640",
        api_token="",          # 局域网访问需设置
    )

    # 与 easy_qmt_trader 完全兼容
    positions = client.position()      # -> pd.DataFrame
    asset = client.balance()           # -> pd.DataFrame
    order_id = client.order_stock(...) # -> int
"""
import time
import threading
import uuid
from types import SimpleNamespace
from urllib.parse import quote

import config as project_config
from .exceptions import XtQuantDataUnavailableError, XtQuantOrderUnknownError
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

try:
    import pandas as pd
    _HAS_PANDAS = True
except ImportError:
    _HAS_PANDAS = False

try:
    from logger import get_logger
    logger = get_logger("xqm_client")
except Exception:
    import logging
    logger = logging.getLogger("xtquant_manager.client")

# 持仓 DataFrame 列名（与 easy_qmt_trader.position() 兼容）
_POSITION_COLUMNS = [
    "账号类型", "资金账号", "证券代码", "股票余额", "可用余额",
    "成本价", "参考成本价", "市值", "选择", "持股天数", "交易状态", "明细",
    "证券名称", "冻结数量", "市价", "盈亏", "盈亏比(%)",
    "当日买入", "当日卖出",
]

# 资产 DataFrame 列名（与 easy_qmt_trader.balance() 兼容）
_BALANCE_COLUMNS = [
    "账号类型", "资金账户", "可用金额", "冻结金额", "持仓市值", "总资产",
]


@dataclass
class ClientConfig:
    """客户端配置"""
    base_url: str = "http://127.0.0.1:8888"
    account_id: str = ""
    api_token: str = ""
    timeout: float = 5.0          # 请求超时（秒）
    max_retries: int = 2           # 最大重试次数（连接错误时）
    retry_delay: float = 0.5       # 重试间隔（秒）
    verify_ssl: bool = False       # 是否验证 SSL 证书（自签证书时设为 False）
    ca_cert: str = ""              # CA 证书路径（自签证书验证）


class _ClientTrader:
    """兼容主程序直接查询及撤单的底层对象接口。"""
    def __init__(self, client):
        self.client = client

    def query_stock_orders(self, acc, cancelable_only=False):
        rows = self.client._records(self.client.query_stock_orders())
        orders = [self.client._order_object(row) for row in rows]
        return [order for order in orders if order.order_status in (48,49,50,51,52,55)] if cancelable_only else orders

    def query_stock_order(self, acc, order_id):
        return next((row for row in self.query_stock_orders(acc)
                     if str(row.order_id) == str(order_id)), None)

    def query_stock_trades(self, acc):
        return [self.client._trade_object(row) for row in self.client._records(self.client.query_stock_trades())]

    def cancel_order_stock(self, acc, order_id):
        return self.client.cancel_order_stock(order_id)

    def is_connected(self):
        return self.client.is_connected()

    def stop(self):
        self.client.close()


class XtQuantClient:
    """
    XtQuantManager HTTP 客户端。

    接口与 easy_qmt_trader 兼容：
    - position()           -> pd.DataFrame（持仓）
    - balance()            -> pd.DataFrame（资产）
    - order_stock(...)     -> int（订单 ID，失败返回 -1）
    - buy(...)             -> int
    - sell(...)            -> int
    - cancel_order_stock() -> int（0=成功，非0=失败）
    - query_stock_orders() -> pd.DataFrame
    - query_stock_trades() -> pd.DataFrame
    - query_stock_asset()  -> dict

    额外接口（xtdata）：
    - get_full_tick(codes)            -> dict
    - get_market_data_ex(...)         -> dict
    - download_history_data(...)      -> bool
    """

    def __init__(self, config: ClientConfig = None, **kwargs):
        """
        初始化客户端。

        Args:
            config: ClientConfig 配置对象
            **kwargs: 直接传递配置参数（快速初始化）
                base_url, account_id, api_token, timeout, max_retries, verify_ssl
        """
        if config is None:
            config = ClientConfig(**{k: v for k, v in kwargs.items()
                                     if hasattr(ClientConfig, k) or k in ClientConfig.__dataclass_fields__})
        self.config = config

        # 延迟导入 httpx，避免在不需要时强制依赖
        try:
            import httpx
            self._httpx = httpx
        except ImportError:
            self._httpx = None
            logger.warning("httpx 未安装，XtQuantClient 不可用。请运行: pip install httpx")

        self._session = None
        self._state_lock = threading.RLock()
        self._backend = None
        self._last_status = {}
        self._quote_status = threading.local()
        self._closed = False
        self._poller_thread = None
        self._poller_stop = threading.Event()
        self._trade_callbacks, self._order_callbacks, self._disconnect_callbacks = [], [], []
        self._seen_orders, self._seen_trades = set(), set()
        self.order_id_map = {}
        self.order_id_map_lock = self._state_lock
        self.xt_trader = _ClientTrader(self)
        self.acc = SimpleNamespace(account_id=config.account_id, account_type='STOCK')
        self.position_snapshot_valid = False
        self._base = config.base_url.rstrip("/")
        self._headers = {}
        if config.api_token:
            self._headers["X-API-Token"] = config.api_token

    # ------------------------------------------------------------------
    # 会话管理
    # ------------------------------------------------------------------

    def _get_session(self):
        """获取或创建 httpx.Client 会话"""
        with self._state_lock:
            if self._session is None:
                if self._httpx is None:
                    raise ImportError("httpx 未安装")
                ssl_context = None
                if self.config.verify_ssl and self.config.ca_cert:
                    ssl_context = self.config.ca_cert
                self._session = self._httpx.Client(
                    timeout=self.config.timeout,
                    verify=ssl_context if ssl_context else self.config.verify_ssl,
                )
            return self._session

    def close(self):
        """先停止回报投递，再关闭 HTTP 会话。"""
        with self._state_lock:
            self._closed = True
            self._poller_stop.set()
            thread = self._poller_thread
        if thread and thread is not threading.current_thread():
            thread.join(project_config.QMT_IPC_STOP_TIMEOUT)
        with self._state_lock:
            session, self._session = self._session, None
        if session is not None:
            session.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    # ------------------------------------------------------------------
    # 底层 HTTP 方法
    # ------------------------------------------------------------------

    def _request(self, method: str, path: str, **kwargs) -> Optional[dict]:
        """
        发送 HTTP 请求，自动重试。

        Returns:
            响应 JSON（dict），失败返回 None
        """
        if self._httpx is None:
            logger.error("httpx 未安装，无法发送请求")
            return None

        url = f"{self._base}{path}"
        headers = dict(self._headers)

        for attempt in range(self.config.max_retries + 1):
            try:
                session = self._get_session()
                resp = session.request(method, url, headers=headers, **kwargs)
                if resp.status_code >= 400:
                    payload = resp.json()
                    if payload.get('error_code'):
                        return payload
                    if resp.status_code < 500:
                        return {'success': False, 'error_code': 'HTTP_REJECTED',
                                'error': str(payload.get('detail', '请求被拒绝'))}
                resp.raise_for_status()
                return resp.json()
            except self._httpx.ConnectError as e:
                if attempt < self.config.max_retries:
                    logger.warning(f"连接失败，{self.config.retry_delay}s 后重试 ({attempt+1}/{self.config.max_retries}): {e}")
                    time.sleep(self.config.retry_delay)
                else:
                    logger.error(f"请求失败（连接错误）: {method} {path}: {e}")
                    return None
            except self._httpx.TimeoutException as e:
                logger.warning(f"请求超时: {method} {path}: {e}")
                return None
            except self._httpx.HTTPStatusError as e:
                logger.warning(f"HTTP 错误: {method} {path}: {e.response.status_code}")
                return None
            except Exception as e:
                logger.error(f"请求异常: {method} {path}: {e}")
                return None

    def _get(self, path: str, params: dict = None) -> Optional[dict]:
        return self._request("GET", path, params=params)

    def _post(self, path: str, json: dict = None) -> Optional[dict]:
        return self._request("POST", path, json=json)

    def _delete(self, path: str) -> Optional[dict]:
        return self._request("DELETE", path)

    def _account_path(self, suffix: str = "") -> str:
        return f"/api/v1/accounts/{self.config.account_id}{suffix}"

    # ------------------------------------------------------------------
    # easy_qmt_trader 兼容接口
    # ------------------------------------------------------------------

    def position(self):
        """
        查询持仓，兼容 easy_qmt_trader.position()。

        Returns:
            pd.DataFrame，含与 easy_qmt_trader 相同的列名。
            失败返回含列名的空 DataFrame。
        """
        self.position_snapshot_valid = False
        empty = _empty_df(_POSITION_COLUMNS)
        resp = self._get(self._account_path("/positions"))
        self._check_data_response(resp)
        if resp is None or not resp.get("success"):
            return empty
        self.position_snapshot_valid = True
        positions = resp.get("data", {}).get("positions", [])
        if not positions:
            return empty
        if not _HAS_PANDAS:
            return positions  # 无 pandas 时退化为 list[dict]
        return _to_df(positions, _POSITION_COLUMNS)

    @property
    def slippage(self):
        default = project_config.QMT_IPC_SLIPPAGE if self._backend == "ipc" else 0.0
        return float(self._last_status.get("slippage", default))

    def adjust_stock(self, stock="600031.SH"):
        from Methods import add_xt_suffix
        return add_xt_suffix(stock)

    def select_data_type(self, stock="600031"):
        code = str(stock).split(".")[0]
        if code.startswith(("110", "113", "123", "127", "128", "111", "118", "11", "12")):
            return "bond"
        return "fund" if code.startswith(("510", "511", "512", "513", "514", "515", "516",
                                         "517", "518", "588", "159", "501", "164", "16")) else "stock"

    def select_slippage(self, stock="600031", price=15.01, trader_type="buy"):
        if not price or price <= 0:
            return price
        fine = self.select_data_type(stock) in ("fund", "bond")
        offset = self.slippage / 10 if fine else self.slippage
        adjusted = price + offset if trader_type in ("buy", 23) else price - offset
        return round(adjusted, 3 if fine else 2)

    def check_stock_is_av_buy(self, stock, price, amount, hold_limit=100000):
        asset = self.query_stock_asset()
        return bool(asset) and float(asset.get("可用金额", 0)) >= price * amount > 0

    def get_active_orders_by_stock(self, stock_code):
        return [row for row in self.xt_trader.query_stock_orders(self.acc, True)
                if row.stock_code[:6] == str(stock_code)[:6]]

    def get_active_order_info_by_stock(self, stock_code):
        return [vars(row) for row in self.get_active_orders_by_stock(stock_code)]

    def check_stock_is_av_sell(self, stock='128036', amount=10):
        """使用网关最新持仓核实可卖量，查询失败或缺字段时拒绝卖出。"""
        from order_utils import position_quantities
        try:
            positions = self.position()
            if hasattr(positions, 'to_dict'):
                positions = positions.to_dict('records')
            for position in positions or []:
                if str(position.get('证券代码', ''))[:6] == str(stock)[:6]:
                    quantities = position_quantities(position)
                    return quantities is not None and amount > 0 and quantities[1] >= amount
        except Exception as e:
            logger.warning(f"卖出前持仓查询失败: {e}")
        return False

    def balance(self):
        """
        查询账户资产，兼容 easy_qmt_trader.balance()。

        Returns:
            pd.DataFrame（单行），含 账号类型、资金账户、可用金额、冻结金额、持仓市值、总资产。
            失败返回空 DataFrame。
        """
        empty = _empty_df(_BALANCE_COLUMNS)
        resp = self._get(self._account_path("/asset"))
        self._check_data_response(resp)
        if resp is None or not resp.get("success"):
            return empty
        asset = resp.get("data", {})
        if not asset:
            return empty
        if not _HAS_PANDAS:
            return asset
        return _to_df([asset], _BALANCE_COLUMNS)

    def order_stock(self, stock_code, order_type, order_volume, price_type, price,
                    strategy_name="", order_remark="", request_id=None):
        """发布后返回稳定委托号；IPC 响应丢失时只读核对原请求。"""
        if self._backend is None:
            self.get_account_status()
        request_id = request_id or uuid.uuid4().hex
        payload = dict(stock_code=stock_code, order_type=order_type, order_volume=order_volume,
                       price_type=price_type, price=price, strategy_name=strategy_name,
                       order_remark=order_remark, request_id=request_id)
        resp = self._post(self._account_path("/orders"), json=payload)
        if resp and resp.get("success"):
            if resp.get("data", {}).get("status") in ("error", "rejected"):
                return self._rejected_order()
            oid = resp.get("data", {}).get("order_id", -1)
            self.cache_order_id_mapping(oid, oid)
            return oid
        if self._backend != "ipc":
            return self._rejected_order()
        if resp and resp.get("error_code") in ("DATA_UNAVAILABLE", "HTTP_REJECTED"):
            return self._rejected_order()
        if resp and resp.get("error_code") == "REQUEST_CONFLICT":
            raise ValueError(resp.get("error"))
        receipt = self.get_request(request_id)
        if receipt and receipt.get("order_id"):
            if receipt.get("status") in ("error", "rejected"):
                return self._rejected_order()
            oid = receipt["order_id"]
            self.cache_order_id_mapping(oid, oid)
            return oid
        raise XtQuantOrderUnknownError(request_id)

    def _rejected_order(self):
        self.cache_order_id_mapping(-1, -1)
        return -1

    def order_stock_async(self, *args, **kwargs):
        return self.order_stock(*args, **kwargs)

    def get_request(self, request_id):
        response = self._get(self._account_path("/requests/" + quote(request_id, safe="")))
        return response.get("data") if response and response.get("success") else None

    def cache_order_id_mapping(self, returned_id, order_id):
        if not isinstance(order_id, int) or order_id == 0 or order_id < -1:
            return
        with self.order_id_map_lock:
            self.order_id_map[returned_id] = order_id
            if len(self.order_id_map) > project_config.XQM_CLIENT_CACHE_LIMIT:
                for key in list(self.order_id_map)[:project_config.XQM_CLIENT_CACHE_LIMIT // 2]:
                    self.order_id_map.pop(key, None)

    def buy(
        self,
        security: str,
        order_type: int = 23,       # xtconstant.STOCK_BUY
        amount: int = 100,
        price_type: int = 11,       # xtconstant.FIX_PRICE
        price: float = 0.0,
        strategy_name: str = "",
        order_remark: str = "",
        request_id: Optional[str] = None,
    ) -> int:
        """买入，兼容 easy_qmt_trader.buy()"""
        return self.order_stock(
            stock_code=security,
            order_type=order_type,
            order_volume=amount,
            price_type=price_type,
            price=price,
            strategy_name=strategy_name,
            order_remark=order_remark,
            request_id=request_id,
        )

    def sell(
        self,
        security: str,
        order_type: int = 24,       # xtconstant.STOCK_SELL
        amount: int = 100,
        price_type: int = 11,       # xtconstant.FIX_PRICE
        price: float = 0.0,
        strategy_name: str = "",
        order_remark: str = "",
        request_id: Optional[str] = None,
    ) -> int:
        """卖出，兼容 easy_qmt_trader.sell()"""
        return self.order_stock(
            stock_code=security,
            order_type=order_type,
            order_volume=amount,
            price_type=price_type,
            price=price,
            strategy_name=strategy_name,
            order_remark=order_remark,
            request_id=request_id,
        )

    def cancel_order_stock(self, order_id: int) -> int:
        """
        撤单，兼容 easy_qmt_trader.cancel_order_stock()。

        Returns:
            int: 0=成功，非0=失败。
        """
        resp = self._delete(self._account_path(f"/orders/{order_id}"))
        if resp is None or not resp.get("success"):
            return -1
        return resp.get("data", {}).get("result", -1)

    def query_stock_asset(self) -> dict:
        """
        查询资产，兼容 easy_qmt_trader.query_stock_asset()。

        Returns:
            dict，含 账号类型、资金账户、可用金额、冻结金额、持仓市值、总资产。
            失败返回空 dict。
        """
        resp = self._get(self._account_path("/asset"))
        self._check_data_response(resp)
        if resp is None or not resp.get("success"):
            return {}
        return resp.get("data", {})

    def query_stock_orders(self):
        """
        查询当日委托，兼容 easy_qmt_trader.query_stock_orders()。

        Returns:
            pd.DataFrame，含委托信息列。失败返回空 DataFrame。
        """
        resp = self._get(self._account_path("/orders"))
        self._check_data_response(resp)
        if resp is None or not resp.get("success"):
            return _empty_df([])
        orders = resp.get("data", {}).get("orders", [])
        if not orders:
            return _empty_df([])
        if not _HAS_PANDAS:
            return orders
        return _to_df(orders)

    def query_stock_trades(self):
        """
        查询当日成交，兼容 easy_qmt_trader.query_stock_trades()。

        Returns:
            pd.DataFrame，含成交信息列。失败返回空 DataFrame。
        """
        resp = self._get(self._account_path("/trades"))
        self._check_data_response(resp)
        if resp is None or not resp.get("success"):
            return _empty_df([])
        trades = resp.get("data", {}).get("trades", [])
        if not trades:
            return _empty_df([])
        if not _HAS_PANDAS:
            return trades
        return _to_df(trades)

    # ------------------------------------------------------------------
    # 行情接口（扩展 xtdata 兼容）
    # ------------------------------------------------------------------

    def get_full_tick(self, stock_codes: List[str]) -> dict:
        """
        获取全推行情。

        Args:
            stock_codes: 股票代码列表

        Returns:
            dict {code: tick_data}，失败返回空 dict。
        """
        codes_str = ",".join(stock_codes)
        resp = self._get("/api/v1/market/tick", params={
            "stock_codes": codes_str,
            "account_id": self.config.account_id,
        })
        if resp is None or not resp.get("success"):
            self._quote_status.values = {code: {"reason": "snapshot_unavailable",
                "message": "网关行情请求不可用"} for code in stock_codes}
            return {}
        self._quote_status.values = (resp.get("meta") or {}).get("quote_status", {})
        return resp.get("data", {})

    def get_quote_status(self, stock_code):
        return dict(getattr(self._quote_status, "values", {}).get(stock_code, {}))

    @property
    def source_backend(self):
        return self._backend

    def get_market_data_ex(
        self,
        fields: list,
        stock_list: List[str],
        period: str = "1d",
        start_time: str = "20200101",
        end_time: str = "",
    ) -> dict:
        """
        获取历史行情数据。

        Returns:
            dict，失败返回空 dict。
        """
        if self._backend == "ipc":
            return {}
        params = {
            "stock_code": stock_list[0] if stock_list else "",
            "account_id": self.config.account_id,
            "period": period,
            "start_time": start_time,
        }
        if end_time:
            params["end_time"] = end_time
        resp = self._get("/api/v1/market/history", params=params)
        if resp is None or not resp.get("success"):
            return {}
        return resp.get("data", {})

    def download_history_data(
        self,
        stock_code: str,
        period: str = "1d",
        start_time: str = "20200101",
        end_time: str = "",
    ) -> bool:
        """
        下载历史数据到本地。

        Returns:
            bool: True=成功，False=失败。
        """
        if self._backend == "ipc":
            return False
        resp = self._post("/api/v1/market/download", json={
            "account_id": self.config.account_id,
            "stock_code": stock_code,
            "period": period,
            "start_time": start_time,
            "end_time": end_time,
        })
        if resp is None:
            return False
        return resp.get("success", False)

    def get_instrument_detail(self, stock_code: str) -> dict:
        response = self._get("/api/v1/market/instrument", params={
            "account_id": self.config.account_id, "stock_code": stock_code})
        return response.get("data", {}) if response and response.get("success") else {}

    # ------------------------------------------------------------------
    # 可观测性接口
    # ------------------------------------------------------------------

    def health(self) -> dict:
        """获取服务健康状态"""
        resp = self._get("/api/v1/health")
        if resp is None:
            return {}
        return resp.get("data", {})

    def get_account_status(self) -> dict:
        """获取本账号连接状态"""
        resp = self._get(f"/api/v1/accounts/{self.config.account_id}/status")
        if resp is None or not resp.get("success"):
            return {}
        state = resp.get("data", {})
        with self._state_lock:
            self._last_status = state
            self._backend = state.get("backend", "xttrader")
        return state

    def get_metrics(self) -> dict:
        """获取本账号调用指标"""
        resp = self._get(f"/api/v1/metrics/{self.config.account_id}")
        if resp is None or not resp.get("success"):
            return {}
        return resp.get("data", {})

    def is_connected(self) -> bool:
        """快速检查账号是否在线"""
        state = self.get_account_status()
        return state.get("connected", False)

    # ------------------------------------------------------------------
    # easy_qmt_trader 生命周期兼容接口
    # ------------------------------------------------------------------

    def connect(self):
        """核验目标账号，HTTP 存活不代表交易账号就绪。"""
        with self._state_lock:
            self._closed = False
        state = self.get_account_status()
        if state.get("connected"):
            return (self, self)
        return None

    def ping_xttrader(self):
        return self.is_connected()

    def reconnect_xttrader(self):
        return self.connect() is not None

    def register_trade_callback(self, cb):
        self._register_callback(self._trade_callbacks, cb)

    def register_order_callback(self, cb):
        self._register_callback(self._order_callbacks, cb)

    def register_disconnect_callback(self, cb):
        self._register_callback(self._disconnect_callbacks, cb)

    def subscribe_callback(self):
        self._start_poller()

    def _register_callback(self, callbacks, callback):
        with self._state_lock:
            if callback not in callbacks:
                callbacks.append(callback)
        self._start_poller()

    def _start_poller(self):
        if self._backend is None:
            self.get_account_status()
        if self._backend != "ipc" or self._closed:
            return
        with self._state_lock:
            if (self._poller_thread and self._poller_thread.is_alive()
                    and not self._poller_stop.is_set()):
                return
            stop_event = threading.Event()
            self._poller_stop = stop_event
            self._poller_thread = threading.Thread(target=self._poll_callbacks,
                args=(stop_event,), name="XtQuantHttpCallbacks", daemon=True)
            self._poller_thread.start()

    def _check_data_response(self, response):
        if (not response or not response.get("success")) and (
                self._backend == "ipc" or
                (response and response.get("error_code") == "DATA_UNAVAILABLE")):
            raise XtQuantDataUnavailableError("网关账号来源数据不可用")

    @staticmethod
    def _records(frame):
        return frame.to_dict("records") if hasattr(frame, "to_dict") else frame or []

    def _order_object(self, row):
        return SimpleNamespace(account_id=self.config.account_id, account_type="STOCK",
            order_id=row.get("订单编号"), stock_code=row.get("证券代码", ""),
            order_type=row.get("委托类型"), order_volume=row.get("委托数量", 0),
            order_status=row.get("委托状态"), traded_volume=row.get("成交数量", 0),
            traded_price=row.get("成交均价", 0), price=row.get("委托价格", 0),
            order_sysid=row.get("柜台合同编号", ""), order_time=row.get("报单时间"),
            status_msg=row.get("状态描述", row.get("委托状态描述", "")),
            strategy_name=row.get("策略名称", ""), order_remark=row.get("委托备注", ""))

    def _trade_object(self, row):
        price = row.get("成交价格", row.get("成交均价", 0))
        volume = row.get("成交数量", 0)
        return SimpleNamespace(account_id=self.config.account_id, account_type="STOCK",
            order_id=row.get("订单编号"), stock_code=row.get("证券代码", ""),
            order_type=row.get("委托类型"), traded_id=str(row.get("成交编号", "")),
            traded_time=row.get("成交时间", 0), traded_volume=volume, traded_price=price,
            traded_amount=row.get("成交金额", price*volume),
            strategy_name=row.get("策略名称", ""), order_remark=row.get("委托备注", ""))

    def _deliver(self, callbacks, value, stop_event):
        with self._state_lock:
            callbacks = list(callbacks)
        success = bool(callbacks) and not stop_event.is_set()
        for callback in callbacks:
            if stop_event.is_set():
                return False
            try:
                callback(value)
            except Exception as error:
                success = False
                logger.warning(f"HTTP 回报投递失败，保留下轮重试: {error}")
        return success

    def _poll_callbacks(self, stop_event):
        was_alive = True
        while not stop_event.is_set():
            try:
                state = self.get_account_status()
                alive = bool(state.get("connected"))
                if was_alive and not alive:
                    with self._state_lock:
                        callbacks = list(self._disconnect_callbacks)
                    for callback in callbacks:
                        try:
                            callback()
                        except Exception as error:
                            logger.warning(f"HTTP 断连回调失败: {error}")
                was_alive = alive
                for row in self._records(self.query_stock_orders()):
                    order = self._order_object(row)
                    key = (str(order.order_id), order.order_status, order.traded_volume)
                    if key not in self._seen_orders and self._deliver(self._order_callbacks, order, stop_event):
                        self._seen_orders.add(key)
                for row in self._records(self.query_stock_trades()):
                    trade = self._trade_object(row)
                    key = (str(trade.order_id), trade.traded_id)
                    if trade.traded_id and key not in self._seen_trades and self._deliver(self._trade_callbacks, trade, stop_event):
                        self._seen_trades.add(key)
                for seen in (self._seen_orders, self._seen_trades):
                    if len(seen) > project_config.XQM_CLIENT_CACHE_LIMIT:
                        for key in list(seen)[:project_config.XQM_CLIENT_CACHE_LIMIT // 2]:
                            seen.discard(key)
            except Exception as error:
                logger.debug(f"HTTP 回报暂不可用: {error}")
            stop_event.wait(project_config.XQM_CALLBACK_POLL_INTERVAL)


# ---------------------------------------------------------------------------
# 内部工具函数
# ---------------------------------------------------------------------------

def _empty_df(columns: List[str]):
    """返回含指定列名的空 DataFrame"""
    if not _HAS_PANDAS:
        return []
    import pandas as pd
    return pd.DataFrame(columns=columns)


def _to_df(records: List[dict], columns: List[str] = None):
    """将 list[dict] 转为 DataFrame，可选指定列顺序"""
    if not _HAS_PANDAS:
        return records
    import pandas as pd
    df = pd.DataFrame(records)
    if columns:
        # 只保留存在的列，按指定顺序排列
        existing = [c for c in columns if c in df.columns]
        extra = [c for c in df.columns if c not in columns]
        df = df[existing + extra]
    return df


# ---------------------------------------------------------------------------
# XtDataAdapter — 将 XtQuantClient 包装为 xtquant.xtdata 模块兼容接口
# ---------------------------------------------------------------------------

class XtDataAdapter:
    """
    将 XtQuantClient 包装为与 xtquant.xtdata 相同方法签名的适配器。

    data_manager.py 通过此类访问行情服务，与直接使用 xtquant.xtdata 保持兼容。

    Usage:
        client = XtQuantClient(config=ClientConfig(...))
        xtdata = XtDataAdapter(client)
        xtdata.connect()
        ticks = xtdata.get_full_tick(['000001.SZ'])
    """

    def __init__(self, client: "XtQuantClient"):
        self._client = client

    def connect(self) -> bool:
        """连接到 XtQuantManager 服务（兼容 xtquant.xtdata.connect()）"""
        result = self._client.connect()
        return result is not None

    @property
    def source_backend(self):
        return self._client.source_backend

    def get_quote_status(self, stock_code):
        return self._client.get_quote_status(stock_code)

    def get_full_tick(self, stock_codes: list) -> dict:
        """获取全推行情及来源诊断，保留 IPC 的交易有效性。"""
        return self._client.get_full_tick(stock_codes)

    def get_market_data_ex(
        self,
        fields: list,
        stock_list: list,
        period: str = "1d",
        start_time: str = "20200101",
        end_time: str = "",
        **kwargs,
    ) -> dict:
        """获取历史行情（兼容 xtquant.xtdata.get_market_data_ex()）"""
        return self._client.get_market_data_ex(
            fields=fields,
            stock_list=stock_list,
            period=period,
            start_time=start_time,
            end_time=end_time,
        )

    def download_history_data(
        self,
        stock_code: str,
        period: str = "1d",
        start_time: str = "20200101",
        end_time: str = "",
        incrementally: bool = None,
    ) -> None:
        """下载历史数据（兼容 xtquant.xtdata.download_history_data()，忽略返回值）"""
        self._client.download_history_data(
            stock_code=stock_code,
            period=period,
            start_time=start_time,
            end_time=end_time,
        )

    def get_instrument_detail(self, stock_code: str, iscomplete: bool = False) -> dict:
        """获取合约基础信息（兼容 xtquant.xtdata.get_instrument_detail()）。"""
        return self._client.get_instrument_detail(stock_code)

    def subscribe_quote(
        self,
        stock_code: str,
        period: str = "tick",
        start_time: str = "",
        end_time: str = "",
        count: int = 0,
        callback=None,
    ) -> None:
        """no-op：XtQuantManager 模式下行情推送由服务端管理，客户端无需主动订阅。
        保留此方法仅为兼容 xtquant.xtdata.subscribe_quote() 调用方，不报错即可。
        """
        pass

