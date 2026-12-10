"""
miniqmt_autobuy HTTP 客户端。

严格复用 web1.0 的买入 API 路径下单，并查询持仓用于防重。
下单: POST /api/actions/execute_buy {strategy, quantity, stocks}  (需 X-API-Token)
持仓: GET  /api/positions?version=-1                              (返回完整持仓)
"""
from __future__ import annotations

import requests

from .config import AutoBuyConfig, get_autobuy_logger
from .pool import normalize_code

logger = get_autobuy_logger("autobuy.client")


class WebClient:

    def _sector_get(self, path, params=None):
        """严格解析尾盘查询，未知响应结构由调用方拒绝。"""
        try:
            resp = requests.get(self.base_url + path, params=params,
                                headers=self._headers(), timeout=self.timeout)
            data = resp.json()
            if resp.status_code == 200 and isinstance(data, dict) and data.get("status") == "success":
                return data
        except (requests.RequestException, ValueError):
            pass
        return None

    def get_sector_state(self):
        """返回目标账号、持仓和在途买单；任一接口异常返回 None。"""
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

    def buy_sector(self, code, signal_time, account_id):
        """提交尾盘来源；不重试 POST，异常响应视为提交结果未知。"""
        body = {"strategy": "custom_stock", "quantity": 1, "stocks": [code],
                "automatic_source": "sector_pullback",
                "signal_time": signal_time, "account_id": account_id}
        try:
            resp = requests.post(self.base_url + "/api/actions/execute_buy",
                                 json=body, headers=self._headers(), timeout=self.timeout)
            data = resp.json()
            if not isinstance(data, dict):
                return False, resp.status_code, {"unknown": True}
            success = (resp.status_code == 200 and data.get("status") == "success"
                       and type(data.get("success_count")) is int and data["success_count"] == 1)
            if (resp.status_code >= 500 or (resp.status_code == 200 and (
                    data.get("status") not in ("success", "error")
                    or (data.get("status") == "success" and type(data.get("success_count")) is not int)))):
                data["unknown"] = True
            return success, resp.status_code, data
        except (requests.RequestException, ValueError) as exc:
            return False, None, {"unknown": True, "error": str(exc)}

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
        web 端按 config.POSITION_UNIT 决定单笔金额。
        """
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
