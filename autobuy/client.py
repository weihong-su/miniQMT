"""
miniqmt_autobuy HTTP 客户端。

严格复用 web1.0 的买入 API 路径下单，并查询持仓用于防重。
下单: POST /api/actions/execute_buy {strategy, quantity, stocks}  (需 X-API-Token)
持仓: GET  /api/positions?version=-1                              (返回完整持仓)
"""
from __future__ import annotations

import requests
import config as main_config

from .config import AutoBuyConfig, get_autobuy_logger
from .pool import normalize_code

logger = get_autobuy_logger("autobuy.client")


class WebClient:

    def _sector_get(self, path, params=None):
        """严格解析自动买入查询，停止后不再发起下一次请求。"""
        stop = getattr(self, "stop_event", None)
        if stop is not None and stop.is_set():
            return None
        try:
            resp = requests.get(self.base_url + path, params=params,
                                headers=self._headers(), timeout=self.timeout)
            data = resp.json()
            if resp.status_code == 200 and isinstance(data, dict) and data.get("status") == "success":
                return data
        except (requests.RequestException, ValueError):
            pass
        return None

    def get_backend_status(self):
        """只读检查接口与账号身份，交易前仍需完整持仓和委托预检。"""
        return self._sector_get("/api/status")

    def get_sector_state(self):
        """返回目标账号、持仓和在途买单；任一接口异常返回 None。"""
        self.last_error = ""
        status = self._sector_get("/api/status")
        positions = self._sector_get("/api/positions", {"version": -1})
        orders = self._sector_get("/api/orders")
        if not all((status, positions, orders)):
            return None
        account, settings = status.get("account"), status.get("settings")
        rows = positions.get("data")
        rows = rows.get("positions") if isinstance(rows, dict) else rows
        order_rows = orders.get("data")
        if not isinstance(account, dict) or not isinstance(settings, dict):
            return None
        if (getattr(self, "runtime", None) is not None and
                status.get("capabilities", {}).get("autobuy_protocol") != main_config.AUTOBUY_PROTOCOL_VERSION):
            self.last_error = "backend_incompatible"
            return None
        account_id = str(account.get("id") or "")
        if account_id in ("", "--") or account.get("dataStatus", "fresh") != "fresh":
            return None
        if not isinstance(rows, list) or not isinstance(order_rows, list) or positions.get("no_change"):
            return None
        held, pending = set(), set()
        for row in rows:
            if not isinstance(row, dict) or not row.get("stock_code"):
                return None
            try:
                volume = float(row["volume"])
                if not (0 <= volume < float("inf")):
                    return None
            except (KeyError, TypeError, ValueError):
                return None
            if volume > 0:
                held.add(normalize_code(row["stock_code"]))
        for row in order_rows:
            if (not isinstance(row, dict) or not row.get("stock_code")
                    or row.get("trade_type") not in ("BUY", "SELL")
                    or not isinstance(row.get("is_pending"), bool)):
                return None
            if row["trade_type"] == "BUY" and row["is_pending"]:
                pending.add(normalize_code(row["stock_code"]))
        return {"account": account_id, "held": held, "pending": pending, "settings": settings}

    def get_automatic_request(self, request_id):
        response = self._sector_get("/api/autobuy/requests/" + request_id)
        record = response.get("data") if response else None
        return record if isinstance(record, dict) else None

    def buy_sector(self, code, signal_time, account_id):
        from .runtime import request_id
        context = getattr(self, "automatic_context", None) or {}
        source = context.get("source", "sector_pullback")
        day = context.get("day", signal_time[:10])
        slot = context.get("slot", signal_time[11:16])
        rid = request_id(account_id, day, slot, source, code, context.get("simulation", self.cfg.simulation_mode))
        body = {"strategy": "custom_stock", "quantity": 1, "stocks": [code],
                "automatic_source": source, "signal_time": signal_time,
                "account_id": account_id, "request_id": rid,
                "dedup_by_position": context.get("dedup_by_position", True)}
        if "simulation" in context:
            body["simulation_mode"] = bool(context["simulation"])
        runtime = getattr(self, "runtime", None)
        if runtime is not None:
            runtime.before_submit(code, rid)
        try:
            resp = requests.post(self.base_url + "/api/actions/execute_buy",
                                 json=body, headers=self._headers(), timeout=self.timeout)
            data = resp.json()
            if not isinstance(data, dict):
                data = {"unknown": True}
            success = (resp.status_code == 200 and data.get("status") == "success"
                       and type(data.get("success_count")) is int and data["success_count"] == 1)
            if (resp.status_code >= 500 or (resp.status_code == 200 and (
                    data.get("status") not in ("success", "error")
                    or (data.get("status") == "success" and type(data.get("success_count")) is not int)))):
                data["unknown"] = True
            rows = data.get("orders", [])
            if not isinstance(rows, list):
                rows, success, data["unknown"] = [], False, True
            matched = False
            for row in rows:
                if isinstance(row, dict) and row.get("request_id") == rid:
                    if runtime is not None and row.get("state") in ("submitted", "unknown", "rejected"):
                        valid = (row.get("account") == account_id and row.get("source") == source
                                 and normalize_code(row.get("stock_code", "")) == normalize_code(code)
                                 and row.get("simulation") in (0, 1)
                                 and bool(row["simulation"]) == bool(context.get("simulation", self.cfg.simulation_mode)))
                        if not valid:
                            success, data["unknown"] = False, True
                            continue
                    matched = True
                    if row.get("state") == "unknown":
                        success, data["unknown"] = False, True
                    elif row.get("state") == "submitted":
                        success = True
                    data["order_id"] = row.get("order_id")
            if runtime is not None and resp.status_code == 200 and not matched:
                success, data["unknown"] = False, True
            http = resp.status_code
        except (requests.RequestException, ValueError) as exc:
            success, http, data = False, None, {"unknown": True, "error": str(exc)}
        data["request_id"] = rid
        if runtime is not None:
            runtime.after_submit(code, "submitted" if success else (
                "unknown" if data.get("unknown") else "rejected"), data)
        return success, http, data

    def __init__(self, cfg: AutoBuyConfig):
        self.cfg = cfg
        self.base_url = cfg.base_url
        self.timeout = cfg.timeout

    def _headers(self) -> dict:
        h = {"Content-Type": "application/json", "X-Automatic-Trade": "1"}
        if self.cfg.api_token:
            h["X-API-Token"] = self.cfg.api_token
        return h

    def buy(self, code: str) -> tuple:
        """对单只股票下单。返回 (success, http_status, result_dict)。

        复用 execute_buy: strategy=custom_stock, quantity=1, stocks=[code]，
        web 端按 AUTOBUY_POSITION_UNIT 决定单笔金额，未配置时沿用当前 POSITION_UNIT。
        """
        context = getattr(self, "automatic_context", None)
        if context:
            return self.buy_sector(code, context["signal_time"], context["account"])
        url = f"{self.base_url}/api/actions/execute_buy"
        body = {"strategy": "custom_stock", "quantity": 1, "stocks": [code]}
        try:
            resp = requests.post(url, json=body, headers=self._headers(), timeout=self.timeout)
        except requests.RequestException as e:
            logger.error(f"下单请求失败 {code}: {e}")
            return False, None, {"error": str(e)}

        try:
            data = resp.json()
        except ValueError:
            data = {"raw": resp.text}

        success = resp.status_code == 200 and data.get("status") == "success" \
            and int(data.get("success_count", 0)) > 0
        logger.info(f"下单 {code}: HTTP {resp.status_code} success={success} resp={data}")
        return success, resp.status_code, data

    def get_held_codes(self) -> set | None:
        """查询当前持仓的规范化代码集合(用于防重)。查询失败返回 None。

        返回 None 会让调用方跳过本轮买入(fail-safe)，因此"服务端报错"必须与
        "确实空仓"严格区分: 除网络异常外，非 200 响应(401 Token 失败 /
        500 服务端异常)与 status != success 一律判为查询失败。
        """
        url = f"{self.base_url}/api/positions"
        try:
            resp = requests.get(url, params={"version": -1}, headers=self._headers(), timeout=self.timeout)
        except requests.RequestException as e:
            logger.warning(f"查询持仓失败: {e}")
            return None

        if resp.status_code != 200:
            logger.warning(f"查询持仓失败: HTTP {resp.status_code}")
            return None

        try:
            data = resp.json()
        except ValueError as e:
            logger.warning(f"查询持仓失败(响应非JSON): {e}")
            return None

        # 服务端以 200 返回业务错误时同样视为失败，避免误判为空仓
        if isinstance(data, dict) and data.get("status") == "error":
            logger.warning(f"查询持仓失败: {data.get('message') or data}")
            return None

        # 兼容多种返回结构: {'data':{'positions':[...]}} / {'positions':[...]} / [...]
        positions = []
        if isinstance(data, dict):
            inner = data.get("data", data)
            if isinstance(inner, dict):
                positions = inner.get("positions") or inner.get("positions_all") or []
            elif isinstance(inner, list):
                positions = inner
        elif isinstance(data, list):
            positions = data

        held = set()
        for p in positions:
            if isinstance(p, dict):
                code = p.get("stock_code") or p.get("code")
                if code:
                    held.add(normalize_code(str(code)))
        logger.debug(f"当前持仓 {len(held)} 只: {held}")
        return held
