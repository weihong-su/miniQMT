"""自动选股专用的单机 Tushare 历史服务；远端只读缓存，不分发上游凭证。"""
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import argparse
import hashlib
import hmac
import json
import math
import secrets
import socket
import sqlite3
import tempfile
import threading
import time
import urllib.parse

import pandas as pd
import config
from .locking import FileLock, write_json
from .market_recovery import access_key


class HistoryStore:
    def __init__(self, path, query=None, interval=None):
        self.path = str(path)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), check_same_thread=False, timeout=10)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("CREATE TABLE IF NOT EXISTS history (key TEXT PRIMARY KEY, payload TEXT, saved_at REAL NOT NULL DEFAULT 0)")
        if "saved_at" not in {row[1] for row in self.conn.execute("PRAGMA table_info(history)")}:
            self.conn.execute("ALTER TABLE history ADD COLUMN saved_at REAL NOT NULL DEFAULT 0")
        self.conn.execute("UPDATE history SET saved_at=? WHERE saved_at=0", (time.time(),))
        self.conn.execute("CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value REAL)")
        self.conn.commit()
        self.query = query
        self._pro = None
        self.interval = config.AUTOBUY_HISTORY_INTERVAL_SECONDS if interval is None else interval
        self._lock = threading.Lock()
        self._warm_lock = threading.Lock()
        self._stop = threading.Event()
        self._warm_thread = None
        self._warm_status = {}
        from .history_bulk import initialize
        initialize(self.conn)

    def close(self):
        self._stop.set()
        if self._warm_thread is not None:
            self._warm_thread.join(timeout=2*config.AUTOBUY_HISTORY_TIMEOUT_SECONDS+config.AUTOBUY_HISTORY_INTERVAL_SECONDS+1)
        with self._lock:
            self.conn.close()

    def prewarm(self, end, count):
        from .history_bulk import prewarm
        return prewarm(self, end, count)

    def warm_status(self):
        with self._warm_lock:
            return dict(self._warm_status)

    def start_prewarm(self, end):
        with self._warm_lock:
            if self._warm_thread is not None and self._warm_thread.is_alive():
                return
            self._warm_status = dict(running=True, end=end, completed_days=0,
                                     total_days=config.AUTOBUY_HISTORY_BULK_BARS)
            def work():
                try:
                    self.prewarm(end, config.AUTOBUY_HISTORY_BULK_BARS)
                except Exception as exc:
                    with self._warm_lock:
                        self._warm_status["error_type"] = type(exc).__name__
                finally:
                    with self._warm_lock:
                        self._warm_status["running"] = False
            self._warm_thread = threading.Thread(target=work, name="autobuy-history-prewarm", daemon=True)
            self._warm_thread.start()

    def _state(self, name):
        row = self.conn.execute("SELECT value FROM state WHERE key=?", (name,)).fetchone()
        return float(row[0]) if row else 0.

    def _set_state(self, name, value):
        self.conn.execute("INSERT OR REPLACE INTO state VALUES (?,?)", (name, value))
        self.conn.commit()

    def _query(self, endpoint, **params):
        if time.time() < self._state("cooldown"):
            raise RuntimeError("上游行情处于冷却期")
        delay = self._state("last_request")+self.interval-time.time()
        if delay > 0:
            time.sleep(min(delay, config.AUTOBUY_HISTORY_TIMEOUT_SECONDS))
        if delay > config.AUTOBUY_HISTORY_TIMEOUT_SECONDS:
            raise TimeoutError("历史服务限流等待超出预算")
        self._set_state("last_request", time.time())
        try:
            if self.query is not None:
                return self.query(endpoint, **params)
            if config.AUTOBUY_HISTORY_COLLECTOR_HOST.casefold() != socket.gethostname().casefold():
                raise RuntimeError("此计算机不是指定主采集机")
            if self._pro is None:
                if not config.TUSHARE_TOKEN:
                    raise RuntimeError("主采集机未配置 Tushare")
                import tushare
                self._pro = tushare.pro_api(config.TUSHARE_TOKEN,
                                            timeout=config.AUTOBUY_HISTORY_TIMEOUT_SECONDS)
            return self._pro.query(endpoint, **params)
        except Exception as exc:
            message = str(exc)
            for secret in (config.TUSHARE_TOKEN, access_key()):
                if secret:
                    message = message.replace(secret, "***")
            authorization = any(word in message.lower() for word in ("权限", "积分", "凭证", "无效token", "绑定ip", "ip数量"))
            try:
                write_json(Path(self.path).with_suffix(".error.json"),
                           dict(endpoint=endpoint, error_type=type(exc).__name__,
                                reason="authorization" if authorization else "upstream",
                                message=message[:config.AUTOBUY_WORKER_ISSUE_MAX_CHARS],
                                at=datetime.now().isoformat()))
            except OSError:
                pass
            delay = (config.AUTOBUY_HISTORY_AUTH_COOLDOWN_SECONDS if authorization
                     else config.AUTOBUY_MARKET_COOLDOWN_SECONDS)
            self._set_state("cooldown", time.time()+delay)
            raise RuntimeError("上游历史请求失败；已进入冷却期") from None

    def _cache(self, key, payload):
        self.conn.execute("INSERT OR REPLACE INTO history (key,payload,saved_at) VALUES (?,?,?)",
                          (key, payload, time.time()))
        self.conn.execute("DELETE FROM history WHERE saved_at<?",
                          (time.time()-config.AUTOBUY_HISTORY_CACHE_DAYS*24*3600,))
        rows = self.conn.execute(
            "SELECT key,length(CAST(payload AS BLOB)) FROM history ORDER BY saved_at DESC").fetchall()
        total, expired = 0, []
        for name, size in rows:
            total += size
            if total > config.AUTOBUY_MARKET_CACHE_MAX_BYTES:
                expired.append((name,))
        self.conn.executemany("DELETE FROM history WHERE key=?", expired)
        self.conn.commit()

    def _document(self, key, fetch):
        if not self._lock.acquire(timeout=config.AUTOBUY_HISTORY_TIMEOUT_SECONDS):
            raise TimeoutError("历史服务队列繁忙")
        try:
            row = self.conn.execute("SELECT payload FROM history WHERE key=?", (key,)).fetchone()
            if row:
                return json.loads(row[0])
            value = fetch()
            self._cache(key, json.dumps(value, ensure_ascii=False, allow_nan=False))
            return value
        finally:
            self._lock.release()

    def universe(self):
        day = datetime.now().strftime("%Y-%m-%d")
        def fetch():
            frame = self._query("stock_basic", exchange="", list_status="L", fields="ts_code,name")
            if not isinstance(frame, pd.DataFrame) or frame.empty:
                raise ValueError("股票列表不可用")
            data = []
            seen = set()
            for row in frame.to_dict("records"):
                code, name = str(row["ts_code"]), str(row["name"]).strip()
                if not code.endswith((".SH", ".SZ")):
                    continue
                if code in seen or not name:
                    raise ValueError("股票列表不完整")
                seen.add(code)
                data.append(dict(code=code, name=name))
            if not data:
                raise ValueError("沪深股票列表为空")
            return dict(source="Tushare", asof=day, data=data)
        return self._document("universe|"+day, fetch)

    def calendar(self, start, end):
        first, last = datetime.strptime(start, "%Y-%m-%d"), datetime.strptime(end, "%Y-%m-%d")
        if not 0 <= (last-first).days <= config.AUTOBUY_HISTORY_MAX_BARS:
            raise ValueError("日历范围无效")
        def fetch():
            frame = self._query("trade_cal", exchange="SSE",
                                start_date=first.strftime("%Y%m%d"), end_date=last.strftime("%Y%m%d"))
            if not isinstance(frame, pd.DataFrame) or frame.empty:
                raise ValueError("日历不可用")
            rows = sorted((datetime.strptime(str(row.cal_date), "%Y%m%d").strftime("%Y-%m-%d"),
                           int(row.is_open)) for row in frame.itertuples(index=False))
            expected = [(first+timedelta(days=i)).strftime("%Y-%m-%d")
                        for i in range((last-first).days+1)]
            if [row[0] for row in rows] != expected or any(row[1] not in (0, 1) for row in rows):
                raise ValueError("日历覆盖不完整")
            return dict(source="Tushare", data=[list(row) for row in rows])
        return self._document("calendar|"+start+"|"+end, fetch)

    @staticmethod
    def _validate(code, count, end):
        pure, separator, market = str(code).partition(".")
        if (not separator or len(pure)!=6 or not pure.isdigit()
                or market not in ("SH", "SZ")
                or (code not in ("000001.SH", "000300.SH")
                    and market != ("SH" if pure.startswith("6") else "SZ"))):
            raise ValueError("仅支持明确交易所的沪深股票代码")
        if not 1 <= count <= config.AUTOBUY_HISTORY_MAX_BARS:
            raise ValueError("历史根数超出范围")
        day = datetime.strptime(end, "%Y-%m-%d")
        from .runtime import completed_day
        if end > completed_day(datetime.now()):
            raise ValueError("只提供已完成日线")
        return day

    def history(self, code, count, end):
        day = self._validate(code, count, end)
        cache_key = "|".join((code, str(count), end, "qfq-factor-v1"))
        if not self._lock.acquire(timeout=config.AUTOBUY_HISTORY_TIMEOUT_SECONDS):
            raise TimeoutError("历史服务队列繁忙")
        try:
            row = self.conn.execute("SELECT payload FROM history WHERE key=?", (cache_key,)).fetchone()
            if row:
                return json.loads(row[0])
            params = dict(ts_code=code, start_date=(day-timedelta(days=count*config.AUTOBUY_HISTORY_LOOKBACK_MULTIPLIER+config.AUTOBUY_HISTORY_LOOKBACK_PADDING_DAYS)).strftime("%Y%m%d"),
                          end_date=day.strftime("%Y%m%d"))
            is_index = code in ("000001.SH", "000300.SH") or code.startswith("399")
            from .history_bulk import history as raw_history
            raw = None if is_index else raw_history(self, code, count, end)
            if (raw is None and not is_index and config.AUTOBUY_HISTORY_AUTO_PREWARM
                    and count<=config.AUTOBUY_HISTORY_BULK_BARS):
                self.start_prewarm(end)
                raise RuntimeError("全市场历史正在批量准备，请稍后重试")
            daily = (raw.drop(columns=["adj_factor"]) if raw is not None else
                     self._query("index_daily" if is_index else "daily", **params))
            if not isinstance(daily, pd.DataFrame) or daily.empty:
                raise ValueError("日线尚未发布或没有有效历史")
            daily = daily.copy()
            if len(daily)<count:
                raise ValueError("历史窗口尚未补齐，不能缩短计算上下文")
            daily["date"] = pd.to_datetime(daily["trade_date"], format="%Y%m%d",
                                            errors="raise").dt.strftime("%Y-%m-%d")
            if ("ts_code" not in daily or not daily["ts_code"].eq(code).all()
                    or daily["date"].duplicated().any() or daily["date"].max()!=end):
                raise ValueError("日线代码、日期或覆盖范围无效")
            factor = (raw[["trade_date","adj_factor"]] if raw is not None else
                      daily[["trade_date"]].assign(adj_factor=1.) if is_index
                      else self._query("adj_factor", **params))
            if not isinstance(factor, pd.DataFrame) or factor.empty:
                raise ValueError("缺少前复权因子")
            factor = factor.copy()
            factor["date"] = pd.to_datetime(factor["trade_date"], format="%Y%m%d",
                                             errors="raise").dt.strftime("%Y-%m-%d")
            if factor["date"].duplicated().any():
                raise ValueError("复权因子日期重复")
            frame = daily.merge(factor[["date","adj_factor"]], on="date", how="left", validate="one_to_one")
            frame = frame.sort_values("date").tail(count).reset_index(drop=True)
            columns = ["open","high","low","close","vol","amount","adj_factor"]
            frame[columns] = frame[columns].apply(pd.to_numeric, errors="raise")
            if not all(math.isfinite(float(v)) for v in frame[columns].to_numpy().flat):
                raise ValueError("量价或复权因子包含无效数值")
            if ((frame[["open","high","low","close","adj_factor"]]<=0).any().any()
                    or (frame[["vol","amount"]]<0).any().any()):
                raise ValueError("量价或复权因子超出范围")
            ratio = frame["adj_factor"]/frame["adj_factor"].iloc[-1]
            for column in ("open","high","low","close"):
                frame[column] *= ratio
            if ((frame["high"] < frame[["open","close","low"]].max(axis=1)).any()
                    or (frame["low"] > frame[["open","close","high"]].min(axis=1)).any()):
                raise ValueError("最高最低价关系无效")
            frame["volume"] = frame["vol"]*100
            frame["amount"] *= 1000
            result = dict(code=code, asof=end, source="Tushare",
                          adjustment="none" if is_index else "qfq-factor-v1", volume_unit="shares", amount_unit="yuan",
                          data=frame[["date","open","high","low","close","volume","amount"]].to_dict("records"))
            payload = json.dumps(result, ensure_ascii=False, allow_nan=False)
            self._cache(cache_key, payload)
            return result
        finally:
            self._lock.release()


def create_server(address, store, key):
    if len(key) < 8:
        raise ValueError("历史服务需要独立的读取密钥")
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, status, value):
            payload = json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            try:
                self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def do_GET(self):
            supplied = self.headers.get("X-Autobuy-Data-Token", "")
            if not hmac.compare_digest(supplied.encode("utf-8"), key.encode("utf-8")):
                return self.reply(401, {"error": "需要历史服务读取凭证"})
            parsed = urllib.parse.urlsplit(self.path)
            if parsed.path == "/health":
                return self.reply(200, {"service": "autobuy-history", "version": 1,
                                        "mode": "history-only", "prewarm": store.warm_status()})
            if parsed.path not in ("/history", "/universe", "/calendar"):
                return self.reply(404, {"error": "不存在此只读接口"})
            try:
                params = urllib.parse.parse_qs(parsed.query, strict_parsing=True)
                if parsed.path == "/history":
                    value = store.history(params["code"][0], int(params["bars"][0]), params["end"][0])
                elif parsed.path == "/universe":
                    value = store.universe()
                else:
                    value = store.calendar(params["start"][0], params["end"][0])
                self.reply(200, value)
            except (ValueError, KeyError, TypeError):
                self.reply(400, {"error": "历史参数或数据完整性校验失败"})
            except Exception:
                self.reply(503, {"error": "历史服务暂不可用，请等待恢复"})
    server = ThreadingHTTPServer(address, Handler)
    server.daemon_threads = True
    return server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=config.AUTOBUY_HISTORY_PORT)
    args = parser.parse_args()
    if config.AUTOBUY_HISTORY_COLLECTOR_HOST.casefold() != socket.gethostname().casefold():
        raise RuntimeError("仅允许配置指定的主采集机启动，避免单 Token 多机取数")
    if not config.TUSHARE_TOKEN:
        raise RuntimeError("主采集机未配置 Tushare Token")
    path = Path(config.AUTOBUY_HISTORY_KEY_FILE)
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="ascii") as handle:
            handle.write(secrets.token_urlsafe(32))
    key = access_key()
    # 同一计算机的不同副本也只能有一个此 Token 的采集进程。
    identity = hashlib.sha256(config.TUSHARE_TOKEN.encode()).hexdigest()[:24]
    with FileLock(Path(tempfile.gettempdir())/("miniqmt-autobuy-history-"+identity+".lock")):
        store = HistoryStore(config.AUTOBUY_HISTORY_DB)
        server = create_server((args.bind, args.port), store, key)
        try:
            server.serve_forever()
        finally:
            server.server_close()
            store.close()


if __name__ == "__main__":
    main()
