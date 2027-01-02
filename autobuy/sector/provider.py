"""使用项目已有 Mootdx 依赖扫描沪深市场；缓存只保存完整前复权日线。"""

import config
import trade_calendar
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from datetime import datetime, timedelta
import logging
import math
import hashlib
import json
import shutil
from pathlib import Path
import os
import pickle
import threading
import time
from typing import Any, Dict, List, Optional, Set, Tuple

import pandas as pd



from .config import AppConfig
from .indicators import (
    clean_kline_df,
    is_board_allowed,
    is_limit_up_unbuyable,
    is_st_name,
    to_pure_code,
)

logger = logging.getLogger("autobuy.sector.data_provider")

TDX_56_INDUSTRIES: Dict[str, str] = {
    "880301": "煤炭", "880305": "电力", "880310": "石油", "880318": "钢铁",
    "880324": "有色", "880330": "化纤", "880335": "化工", "880344": "建材",
    "880350": "造纸", "880351": "矿物制品", "880355": "日用化工", "880360": "农林牧渔",
    "880367": "纺织服饰", "880372": "食品饮料", "880380": "酿酒", "880387": "家用电器",
    "880390": "汽车类", "880398": "医疗保健", "880399": "家居用品", "880400": "医药",
    "880406": "商业连锁", "880414": "商贸代理", "880418": "传媒娱乐", "880421": "广告包装",
    "880422": "文教休闲", "880423": "酒店餐饮", "880424": "旅游", "880430": "航空",
    "880431": "船舶", "880432": "运输设备", "880437": "通用机械", "880440": "工业机械",
    "880446": "电气设备", "880447": "工程机械", "880448": "电器仪表", "880452": "电信运营",
    "880453": "公共交通", "880454": "水务", "880455": "供气供热", "880456": "环境保护",
    "880459": "运输服务", "880464": "仓储物流", "880465": "交通设施", "880471": "银行",
    "880472": "证券", "880473": "保险", "880474": "多元金融", "880476": "建筑",
    "880482": "房地产", "880489": "IT设备", "880490": "通信设备", "880491": "半导体",
    "880492": "元器件", "880493": "软件服务", "880494": "互联网", "880497": "综合类",
}

T_PREFIX_TO_880: Dict[str, str] = {
    "T0101": "880301", "T0102": "880305", "T0103": "880310",
    "T0201": "880318", "T0202": "880324", "T0203": "880330", "T0204": "880335",
    "T0206": "880344", "T0207": "880350", "T0208": "880351",
    "T0301": "880355", "T0302": "880360", "T0303": "880367", "T0304": "880372", "T0305": "880380",
    "T0401": "880387", "T0402": "880390", "T0403": "880398", "T0404": "880399", "T0405": "880400",
    "T0501": "880406", "T0502": "880414",
    "T0601": "880418", "T0602": "880421", "T0603": "880422", "T0604": "880423", "T0605": "880424",
    "T0701": "880430", "T0702": "880431", "T0703": "880432", "T0704": "880437",
    "T0705": "880440", "T0706": "880446", "T0707": "880447", "T0708": "880448",
    "T0801": "880452", "T0802": "880453", "T0803": "880454", "T0804": "880455", "T0805": "880456",
    "T0901": "880459", "T0902": "880464", "T0903": "880465",
    "T1001": "880471", "T1002": "880472", "T1003": "880473", "T1004": "880474",
    "T1101": "880476", "T1102": "880482",
    "T1201": "880489", "T1202": "880490", "T1203": "880491", "T1204": "880492",
    "T1205": "880493", "T1206": "880494",
    "T1301": "880497",
}

EXCLUDE_SECTOR_KEYWORDS = (
    "ST板块", "风险警示", "退市", "含B股",
    "昨日涨停", "昨日连板", "昨日触板", "昨日炸板", "首板", "连板", "新进指标",
)

def classify_sector_code(code: str, name: str) -> Optional[str]:
    if code.startswith("8800"):
        return None
    for kw in EXCLUDE_SECTOR_KEYWORDS:
        if kw in name:
            return None
    if code.startswith("8802"):
        return "region"
    if code.startswith(("8803", "8804")):
        return "industry"
    if code.startswith("8808"):
        return "style"
    if code.startswith(("8805", "8806", "8807", "8809")):
        return "concept"
    return None

def load_tdxhy_industry_map(tdxhy_path: str) -> Dict[str, str]:

    mapping: Dict[str, str] = {}
    if not tdxhy_path or not os.path.exists(tdxhy_path):
        return mapping
    with open(tdxhy_path, "rb") as f:
        text = f.read().decode("gbk", errors="ignore")
    for line in text.splitlines():
        parts = line.strip().split("|")
        if len(parts) >= 3:
            code = parts[1].strip()
            tcode = parts[2].strip()
            if len(code) == 6 and code.isdigit() and len(tcode) >= 5:
                sec = T_PREFIX_TO_880.get(tcode[:5])
                if sec:
                    mapping[code] = sec
    return mapping

class MootdxProvider:


    def __init__(self, cfg: AppConfig):
        self.cfg = cfg
        self.deadline = float("inf")
        self._tls = threading.local()
        self._adapters_lock = threading.Lock()
        self._all_adapters: List[Any] = []
        self._worker_counter = 0
        self._quote_stats = {}
        from autobuy.market_recovery import shared_state
        self._recovery = shared_state(str(Path(cfg.scan.history_cache_path).parent / "market_health.json"))
        self._diagnostic_keys = set()
        self._history_end_date = None

        self._history_cache: Dict[str, pd.DataFrame] = {}
        self._history_cache_loaded = False
        self._cache_dirty = False
        self._cache_lock = threading.RLock()
        self._cache_context = None
        self.progress = lambda phase, completed, total: None

    def _create_worker_adapter(self):
        from mootdx.quotes import StdQuotes, TdxHq_API
        with self._adapters_lock:
            wid = self._worker_counter
            self._worker_counter += 1
        servers = list(self.cfg.scan.mootdx_servers)
        if not servers:
            raise RuntimeError("未配置尾盘行情节点")
        for step in range(len(servers)):
            server = servers[(wid + step) % len(servers)]
            purpose = getattr(self._tls, "purpose", "connect")
            if ("%s:%s" % tuple(server) in getattr(self._tls, "tried_nodes", set())
                    or not self._recovery.available(purpose, "%s:%s" % tuple(server))):
                continue
            if time.monotonic() >= self.deadline:
                raise TimeoutError("行情建连已超过父任务预算")
            quotes = StdQuotes.__new__(StdQuotes)
            quotes.server = quotes.bestip = tuple(server)
            quotes.client = TdxHq_API(heartbeat=False, auto_retry=False, raise_exception=True)
            try:
                transport = quotes.client
                needs_setup = getattr(transport, "need_setup", False) is True
                if needs_setup:
                    transport.need_setup = False
                if not transport.connect(*server, time_out=min(self.cfg.scan.mootdx_timeout, self.deadline-time.monotonic())):
                    raise ConnectionError("行情节点连接失败")
                if needs_setup:
                    # 通达信新版握手须在未执行旧初始化的全新连接上完成。
                    transport.send_raw_pkg(bytes.fromhex("0c0218940001030003000d0001"))
                    response = transport.send_raw_pkg(bytes.fromhex(
                        "0c031899000120002000db0f7464786c6576656c"
                        "000000295cf740110000000000000000000000000005"))
                    if not response or response[0] != 1:
                        raise ConnectionError("行情节点拒绝新版握手")
                with self._adapters_lock:
                    self._all_adapters.append(quotes)
                return quotes
            except Exception as exc:
                self._recovery.failure(purpose, "%s:%s" % tuple(server),
                    getattr(self._tls, "code", "connect"), "connect", exc)
                try:
                    quotes.close()
                except Exception:
                    pass
        raise ConnectionError("全部尾盘行情节点连接失败")

    def _get_adapter(self):
        if time.monotonic() >= self.deadline:
            raise TimeoutError("尾盘扫描超过时限")
        adp = getattr(self._tls, "adapter", None)
        if adp is None:
            adp = self._create_worker_adapter()
            self._tls.adapter = adp
        return adp

    def _drop_adapter(self, adapter):
        if adapter is None:
            return
        if getattr(self._tls, "adapter", None) is adapter:
            self._tls.adapter = None
        with self._adapters_lock:
            if adapter in self._all_adapters:
                self._all_adapters.remove(adapter)
        try:
            adapter.close()
        except Exception:
            pass

    def _request(self, purpose, code, operation):
        from autobuy.market_recovery import node_name
        self._tls.purpose, self._tls.code = purpose, str(code)
        if time.monotonic() >= self.deadline:
            raise TimeoutError("行情请求已超过父任务预算")
        if not all(self._recovery.available(purpose, key) for key in ("all", "local")):
            raise RuntimeError(purpose+" 行情能力处于冷却期")
        last = None
        self._tls.tried_nodes = set()
        for _ in range(config.AUTOBUY_MARKET_RETRY_NODES):
            adapter = None
            try:
                if time.monotonic() >= self.deadline:
                    raise TimeoutError("行情请求已超过父任务预算")
                self._tls.stage = purpose
                adapter = self._get_adapter()
                node = node_name(adapter)
                if not self._recovery.available(purpose, node):
                    self._drop_adapter(adapter)
                    continue
                result = operation(adapter)
                self._recovery.success(purpose, node)
                self._recovery.success(purpose, "all")
                return result
            except Exception as exc:
                last = exc
                stage = getattr(self._tls, "stage", purpose)
                node = node_name(adapter)
                self._tls.tried_nodes.add(node)
                transport = (isinstance(exc, (OSError, EOFError, TimeoutError))
                             or type(exc).__name__ == "TdxConnectionError")
                if transport:
                    self._recovery.failure(purpose, node, str(code), stage, exc)
                    self._recovery.failure(purpose, "all", str(code), stage, exc)
                    self._drop_adapter(adapter)
                elif purpose == "history":
                    self._recovery.failure(purpose, "local", str(code), stage, exc)
                signature = (purpose, node, stage, type(exc).__name__)
                with self._adapters_lock:
                    first = signature not in self._diagnostic_keys
                    self._diagnostic_keys.add(signature)
                if first:
                    logger.warning("选股行情异常 source=Mootdx capability=%s node=%s code=%s stage=%s error_type=%s",
                                   purpose, node, code, stage, type(exc).__name__)
                if not transport:
                    raise
        raise RuntimeError(purpose+" 节点请求失败") from last

    def close(self) -> None:
        self.save_history_cache()
        with self._adapters_lock:
            for adp in self._all_adapters:
                try:
                    adp.close()
                except Exception:
                    pass
            self._all_adapters.clear()
        self._tls = threading.local()

    def load_history_cache(self):
        if self._history_cache_loaded:
            return
        self._history_cache_loaded = True
        from autobuy.runtime import read_json
        for path in (self.cfg.scan.history_cache_path, self.cfg.scan.history_cache_path + ".previous"):
            if not os.path.exists(path):
                continue
            try:
                payload = Path(path).read_bytes()
                meta = read_json(path + ".meta.json")
                from autobuy.runtime import cache_signature
                if os.path.exists(path + ".meta.json") and (
                        meta.get("schema_version") != config.AUTOBUY_CACHE_SCHEMA_VERSION
                        or meta.get("volume_unit") != "shares"
                        or meta.get("data_signature") != cache_signature(self.cfg)
                        or hashlib.sha256(payload).hexdigest() != meta.get("sha256")):
                    raise ValueError("缓存版本或校验和不一致")
                obj = pickle.loads(payload)
                if not isinstance(obj, dict) or not all(isinstance(df, pd.DataFrame) for df in obj.values()):
                    raise ValueError("缓存结构无效")
                self._history_cache = obj
                logger.info("已载入历史缓存: 股票=%s 校验=%s", len(obj), "通过" if meta else "待升级")
                return
            except Exception as exc:
                logger.warning("历史缓存不可用，尝试上一份完整快照: %s", exc)

    def save_history_cache(self):
        from autobuy.runtime import write_json, cache_signature
        with self._cache_lock:
            if not self._cache_dirty:
                return
            path = self.cfg.scan.history_cache_path
            if not path:
                return
            os.makedirs(os.path.dirname(path), exist_ok=True)
            payload = pickle.dumps(self._history_cache, protocol=pickle.HIGHEST_PROTOCOL)
            meta = {"schema_version": config.AUTOBUY_CACHE_SCHEMA_VERSION,
                    "sha256": hashlib.sha256(payload).hexdigest(), "volume_unit": "shares",
                    "data_signature": cache_signature(self.cfg), "ready": False,
                    "updated_at": datetime.now().isoformat()}
            if self._cache_context:
                meta.update(self._cache_context)
            temporary = path + "." + str(os.getpid()) + ".tmp"
            try:
                with open(temporary, "wb") as stream:
                    stream.write(payload)
                    stream.flush()
                    os.fsync(stream.fileno())
                if os.path.exists(path) and os.path.exists(path + ".meta.json"):
                    current = Path(path).read_bytes()
                    from autobuy.locking import read_json
                    prior = read_json(path + ".meta.json")
                    if prior.get("ready") is True and hashlib.sha256(current).hexdigest() == prior.get("sha256"):
                        shutil.copyfile(path, path + ".previous.tmp")
                        os.replace(path + ".previous.tmp", path + ".previous")
                        write_json(path + ".previous.meta.json", prior)
                os.replace(temporary, path)
                write_json(path + ".meta.json", meta)
                self._cache_dirty = False
            finally:
                if os.path.exists(temporary):
                    os.remove(temporary)

    def _bounded(self, pool, fn, items):
        """限制在途任务数量，截止后不再提交新的行情请求。"""
        iterator = iter(items)
        pending = set()
        for _ in range(self.cfg.scan.max_workers * config.AUTOBUY_INFLIGHT_FACTOR):
            item = next(iterator, None)
            if item is None:
                break
            pending.add(pool.submit(fn, item))
        while pending:
            if time.monotonic() >= self.deadline:
                for future in pending:
                    future.cancel()
                raise TimeoutError("行情采集已达到截止时间")
            done, pending = wait(pending, timeout=config.AUTOBUY_WORKER_POLL_SECONDS,
                                 return_when=FIRST_COMPLETED)
            for future in done:
                yield future
                item = next(iterator, None)
                if item is not None:
                    pending.add(pool.submit(fn, item))

    def discover_universes(self) -> Tuple[List[Dict[str, Any]], Dict[str, str]]:

        self.progress("universe", 0, 2)
        self._universe_degraded = False
        try:
            sh_df = self._request("stocks", "SH", lambda item: item.stocks(market=1))
            self.progress("universe", 1, 2)
            sz_df = self._request("stocks", "SZ", lambda item: item.stocks(market=0))
        except Exception:
            if not config.AUTOBUY_HISTORY_URL:
                raise
            from autobuy.history_client import fetch_universe
            rows = fetch_universe(self.deadline)
            sh_df = pd.DataFrame([dict(code=row["code"][:6], name=row["name"])
                                  for row in rows if row["code"].endswith(".SH")], columns=["code","name"])
            sz_df = pd.DataFrame([dict(code=row["code"][:6], name=row["name"])
                                  for row in rows if row["code"].endswith(".SZ")], columns=["code","name"])
            self._universe_degraded = True
            logger.warning("股票列表使用历史服务降级；仅用于历史预热，盘中扫描仍需完整通达信板块")
        self.progress("universe", 2, 2)

        for d in (sh_df, sz_df):
            d["code"] = d["code"].astype(str).str.strip()
            d["name"] = d["name"].astype(str).str.replace("\x00", "", regex=False).str.strip()

        s880 = sh_df[sh_df["code"].str.startswith("880")].drop_duplicates("code").sort_values("code")
        sectors: List[Dict[str, Any]] = []
        seen_sec: Set[str] = set()
        for _, row in s880.iterrows():
            code = row["code"]
            name = TDX_56_INDUSTRIES.get(code, row["name"])
            cat = classify_sector_code(code, name)
            if cat is None:
                continue
            is_std56 = code in TDX_56_INDUSTRIES
            if self.cfg.scan.sector_universe == "standard_56" and not is_std56:
                continue
            if self.cfg.scan.sector_universe == "industry_all" and cat != "industry":
                continue
            sectors.append({
                "sector_code": code,
                "sector_name": name,
                "category": cat,
                "is_standard56": is_std56,
            })
            seen_sec.add(code)

        for code, name in TDX_56_INDUSTRIES.items():
            if code not in seen_sec:
                sectors.append({
                    "sector_code": code,
                    "sector_name": name,
                    "category": "industry",
                    "is_standard56": True,
                })

        stock_names: Dict[str, str] = {}
        sh_stocks = sh_df[sh_df["code"].str.startswith(("600", "601", "603", "605", "688", "689"))]
        sz_stocks = sz_df[sz_df["code"].str.startswith(("000", "001", "002", "003", "300", "301"))]
        all_st = pd.concat([sh_stocks[["code", "name"]], sz_stocks[["code", "name"]]], ignore_index=True)
        all_st = all_st.drop_duplicates("code")

        for _, row in all_st.iterrows():
            code = row["code"]
            name = row["name"]
            if len(code) != 6 or not code.isdigit():
                continue
            if not is_board_allowed(
                code,
                allow_main=self.cfg.scan.allow_main_board,
                allow_chinext=self.cfg.scan.allow_chinext,
                allow_star=self.cfg.scan.allow_star,
                allow_bse=self.cfg.scan.allow_bse,
            ):
                continue
            if self.cfg.scan.skip_st and is_st_name(name):
                continue
            stock_names[code] = name

        logger.info("Discovered %d sectors and %d eligible A-share stocks", len(sectors), len(stock_names))
        return sectors, stock_names


    def _load_industry_map(self):
        """下载完整行业映射，成功解析后原子写入；过期缓存不静默放行。"""
        path = self.cfg.scan.tdxhy_cfg_path
        if path:
            mapping = load_tdxhy_industry_map(path)
            if not mapping:
                raise RuntimeError("配置的 tdxhy.cfg 不存在或没有有效行业映射")
            return mapping
        path = os.path.join(os.path.dirname(self.cfg.scan.history_cache_path), "tdxhy.cfg")
        if os.path.exists(path) and time.time() - os.path.getmtime(path) < config.SECTOR_AUTOBUY_MAPPING_CACHE_SECONDS:
            mapping = load_tdxhy_industry_map(path)
            if mapping:
                return mapping
        def download(adapter):
            payload = bytearray()
            while len(payload) < config.SECTOR_AUTOBUY_MAPPING_MAX_BYTES:
                if time.monotonic() >= self.deadline:
                    raise TimeoutError("下载行业映射超过扫描时限")
                response = adapter.client.get_report_file("tdxhy.cfg", len(payload))
                if not isinstance(response, dict):
                    raise OSError("行业映射下载响应无效")
                chunk = response.get("chunkdata", b"")
                if response.get("chunksize") != len(chunk):
                    raise OSError("行业映射下载不完整")
                if not chunk:
                    return payload
                payload.extend(chunk)
            raise RuntimeError("行业映射超过允许大小")
        payload = self._request("mapping", "tdxhy.cfg", download)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".%s.%s.tmp" % (os.getpid(), threading.get_ident())
        try:
            with open(tmp, "wb") as stream:
                stream.write(payload)
            mapping = load_tdxhy_industry_map(tmp)
            if not mapping:
                raise RuntimeError("下载的行业映射为空")
            for delay in (*config.AUTOBUY_ATOMIC_RETRY_SECONDS, None):
                try:
                    os.replace(tmp, path)
                    return mapping
                except OSError as exc:
                    if delay is None or getattr(exc, 'winerror', None) not in (5, 32, 33):
                        raise
                    time.sleep(delay)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

    def load_sector_stock_mappings(
        self, sectors: List[Dict[str, Any]]
    ) -> Tuple[Dict[str, str], Dict[str, Set[str]]]:

        stock_to_ind = self._load_industry_map()
        stock_to_concepts: Dict[str, Set[str]] = {}

        if not self.cfg.scan.enable_block_concept_mapping:
            return stock_to_ind, stock_to_concepts

        name_to_codes: Dict[str, List[str]] = {}
        for s in sectors:
            name_to_codes.setdefault(s["sector_name"], []).append(s["sector_code"])

        for blk_file in ("block.dat", "block_gn.dat", "block_fg.dat"):
            try:
                dfb = self._request("mapping", blk_file, lambda item: item.block(tofile=blk_file))
                if dfb is None or dfb.empty or "blockname" not in dfb.columns or "code" not in dfb.columns:
                    continue
                for bname, grp in dfb.groupby("blockname", sort=False):
                    block_name = str(bname).strip()
                    sec_codes = name_to_codes.get(block_name)
                    if not sec_codes:
                        continue
                    for st_code in grp["code"].astype(str).values:
                        c6 = to_pure_code(st_code)
                        if len(c6) == 6:
                            industry = next((sc for sc in sec_codes if sc in TDX_56_INDUSTRIES), None)
                            if industry:
                                stock_to_ind.setdefault(c6, industry)
                            slot = stock_to_concepts.setdefault(c6, set())
                            slot.update(sec_codes)
            except Exception as e:
                logger.warning("Block mapping %s unavailable: %s", blk_file, e)

        if self.cfg.selection.max_per_sector > 0 and not stock_to_ind:
            raise RuntimeError("行业映射为空：请配置 tdxhy_cfg_path 或检查 block.dat")
        return stock_to_ind, stock_to_concepts

    def fetch_index_daily(self, symbol: str, count: Optional[int] = None) -> pd.DataFrame:
        cnt = count or self.cfg.scan.kline_count
        market = 0 if str(symbol).startswith("399") else 1
        try:
            df = self._request("index", symbol, lambda item: item.index(
                symbol=symbol, market=market, frequency=9, start=0, offset=cnt))
            if df is not None and not df.empty:
                return clean_kline_df(df, is_index=True)
        except Exception:
            pass
        if config.AUTOBUY_HISTORY_URL:
            from autobuy.history_client import fetch_index_history
            from autobuy.runtime import completed_day
            try:
                return fetch_index_history(symbol, cnt,
                    self._history_end_date or completed_day(datetime.now()), self.deadline)
            except Exception:
                pass
        return pd.DataFrame()

    def fetch_benchmarks(self) -> Dict[str, pd.DataFrame]:

        bench_symbols = ["000001", "399001", "399005", "000300", "880008"]
        out: Dict[str, pd.DataFrame] = {}
        for index, sym in enumerate(bench_symbols, 1):
            df = self.fetch_index_daily(sym, count=self.cfg.scan.kline_count)
            if not df.empty:
                out[sym] = df
            self.progress("benchmarks", index, len(bench_symbols))
        missing = [symbol for symbol in bench_symbols if symbol not in out]
        if missing:
            logger.warning("基准指数行情缺失: %s，缺失指标不参与大盘门禁", ",".join(missing))
        return out

    def fetch_sectors_daily_parallel(self, sectors: List[Dict[str, Any]]) -> Dict[str, pd.DataFrame]:

        t0 = time.time()
        results: Dict[str, pd.DataFrame] = {}

        def _fetch_one(sec_code: str) -> Tuple[str, pd.DataFrame]:
            return sec_code, self.fetch_index_daily(sec_code, count=self.cfg.scan.kline_count)

        with ThreadPoolExecutor(max_workers=self.cfg.scan.max_workers) as pool:
            for index, fut in enumerate(self._bounded(pool, _fetch_one, (s["sector_code"] for s in sectors)), 1):
                try:
                    sc, df = fut.result()
                    if not df.empty:
                        results[sc] = df
                except Exception as e:
                    logger.debug("Sector fetch error: %s", e)
                self.progress("sectors", index, len(sectors))

        if len(results) < len(sectors):
            logger.warning("板块行情缺失 %s/%s，缺失板块不参与本轮共振", len(sectors) - len(results), len(sectors))
        self.progress("sectors", len(results), len(sectors))
        logger.info("Fetched %d/%d sector indices in %.2fs", len(results), len(sectors), time.time() - t0)
        return results

    def fetch_batch_quotes(self, codes: List[str], batch_size: int = config.SECTOR_AUTOBUY_QUOTE_BATCH_SIZE) -> Dict[str, Dict[str, float]]:

        t0 = time.time()
        batches = [codes[i : i + batch_size] for i in range(0, len(codes), batch_size)]
        quotes_map: Dict[str, Dict[str, float]] = {}
        limit = max(0, int(config.AUTOBUY_QUOTE_REPAIR_MAX_REQUESTS))
        stats = dict(primary_requests=0, repair_requests=0, batch_errors=0, invalid_rows=0,
                     initial_received=0, recovered_quotes=0, error_types={}, error_samples=[],
                     repair_budget_exhausted=False, repair_time_exhausted=False)
        repair_deadline = float("inf")
        stats_lock = threading.Lock()
        self._quote_stats = {}

        def _fetch_batch(batch, repair=False):
            if time.monotonic() >= self.deadline:
                raise TimeoutError("报价采集已达到截止时间")
            with stats_lock:
                if repair and time.monotonic() + self.cfg.scan.mootdx_timeout > repair_deadline:
                    stats["repair_time_exhausted"] = True
                    return {}
                if repair and stats["repair_requests"] >= limit:
                    stats["repair_budget_exhausted"] = True
                    return {}
                stats["repair_requests" if repair else "primary_requests"] += 1
            rows = {}
            wanted = set(batch)
            try:
                qdf = self._request("quotes", ",".join(batch), lambda item: item.quotes(batch))
                if qdf is not None and not qdf.empty:
                    for _, r in qdf.iterrows():
                        try:
                            c6 = to_pure_code(str(r.get("code", "")))
                            if c6 not in wanted:
                                raise ValueError("返回了非请求证券")
                            value = {key: float(r.get(field, 0.0) or 0.0) for key, field in (
                                ("open", "open"), ("high", "high"), ("low", "low"), ("price", "price"),
                                ("last_close", "last_close"), ("volume", "vol"), ("amount", "amount"),
                                ("bid1", "bid1"), ("ask1", "ask1"))}
                            value["volume"] *= config.SECTOR_AUTOBUY_VOLUME_MULTIPLIER
                            if not all(math.isfinite(v) for v in value.values()):
                                raise ValueError("报价包含非有限数值")
                            rows[c6] = value
                        except (ValueError, TypeError, OverflowError):
                            with stats_lock:
                                stats["invalid_rows"] += 1
            except Exception as exc:
                with stats_lock:
                    stats["batch_errors"] += 1
                    kind = type(exc).__name__
                    stats["error_types"][kind] = stats["error_types"].get(kind, 0) + 1
                    if len(stats["error_samples"]) < config.AUTOBUY_DIAGNOSTIC_SAMPLE_LIMIT:
                        stats["error_samples"].append({"error_type": kind,
                            "codes": batch[:config.AUTOBUY_DIAGNOSTIC_SAMPLE_LIMIT]})
            with stats_lock:
                stats["recovered_quotes" if repair else "initial_received"] += len(rows)
            missing = [code for code in batch if code not in rows]
            # 只拆分未取得的代码；叶节点不无限重试，仍受共享请求数和原截止时间约束。
            if repair and missing and len(batch) > 1:
                middle = max(1, len(missing) // 2)
                rows.update(_fetch_batch(missing[:middle], True))
                if missing[middle:]:
                    rows.update(_fetch_batch(missing[middle:], True))
            return rows

        with ThreadPoolExecutor(max_workers=self.cfg.scan.max_workers) as pool:
            for index, fut in enumerate(self._bounded(pool, _fetch_batch, batches), 1):
                quotes_map.update(fut.result())
                self.progress("quotes", min(index * batch_size, len(codes)), len(codes))
            # 首次取数优先完成，避免坏包的补采阻塞后续健康批次。
            repair_batches = []
            for batch in batches:
                missing = [code for code in batch if code not in quotes_map]
                if missing:
                    middle = max(1, len(missing) // 2)
                    repair_batches.append(missing[:middle])
                    if missing[middle:]:
                        repair_batches.append(missing[middle:])
            repair_deadline = min(time.monotonic() + config.AUTOBUY_QUOTE_REPAIR_MAX_SECONDS,
                                  self.deadline - config.AUTOBUY_QUOTE_ANALYSIS_RESERVE_SECONDS)
            for future in self._bounded(pool, lambda batch: _fetch_batch(batch, True), repair_batches):
                quotes_map.update(future.result())

        missing = [code for code in codes if code not in quotes_map]
        with stats_lock:
            stats.update(unresolved_count=len(missing),
                         unresolved_samples=missing[:config.AUTOBUY_DIAGNOSTIC_SAMPLE_LIMIT])
            self._quote_stats = stats
        if stats["batch_errors"] or stats["invalid_rows"] or missing:
            logger.warning("实时报价批次异常=%s；无效记录=%s；拆分请求=%s；恢复报价=%s；仍缺失=%s；补采时间不足=%s；异常类型=%s；示例=%s",
                           stats["batch_errors"], stats["invalid_rows"], stats["repair_requests"],
                           stats["recovered_quotes"], len(missing), stats["repair_time_exhausted"],
                           stats["error_types"], stats["unresolved_samples"])
        logger.info("Fetched live batch quotes for %d/%d stocks in %.2fs", len(quotes_map), len(codes), time.time() - t0)
        return quotes_map


    def fetch_stock_daily(self, code, count):
        """同连接完整复权失败后，从主采集机取得完整历史窗口。"""
        if time.monotonic() >= self.deadline:
            raise TimeoutError("个股历史已超过父任务预算")
        def fetch(adapter):
            from mootdx.tools.reversion import _reversion
            self._tls.stage = "bars"
            daily = adapter.bars(symbol=code, frequency=9, start=0, offset=count, adjust="")
            if daily is None or daily.empty:
                return pd.DataFrame()
            self._tls.stage = "xdxr"
            xdxr = adapter.xdxr(symbol=code)
            if not isinstance(xdxr, pd.DataFrame):
                raise OSError("除权行情查询失败")
            if xdxr.empty:
                return daily
            self._tls.stage = "reversion"
            daily = daily.copy()
            daily["volume"] = daily["vol"] if "vol" in daily else daily["volume"]
            daily.index = pd.to_datetime(daily["datetime"] if "datetime" in daily else daily["date"])
            # 新版公开入口会请求新浪因子，沿用两个已验证版本共有的本地除权算法。
            xdxr = xdxr.copy()
            if all(column in xdxr for column in ("year", "month", "day")):
                xdxr.index = pd.to_datetime(xdxr[["year", "month", "day"]], errors="raise")
            elif "date" in xdxr:
                xdxr.index = pd.to_datetime(xdxr["date"], errors="raise")
            elif not isinstance(xdxr.index, pd.DatetimeIndex):
                raise ValueError("除权记录缺少有效日期")
            if xdxr.index.hasnans:
                raise ValueError("除权记录包含无效日期")
            daily = _reversion(bfq_data=daily, xdxr_data=xdxr.sort_index(), type_="qfq")
            daily["date"] = daily.index.strftime("%Y-%m-%d")
            return daily
        try:
            daily = self._request("history", code, fetch)
            if daily is not None and not daily.empty:
                return daily
            if not config.AUTOBUY_HISTORY_URL:
                return pd.DataFrame()
        except Exception:
            if not config.AUTOBUY_HISTORY_URL:
                raise
        if time.monotonic() >= self.deadline:
            raise TimeoutError("历史降级已超过父任务预算")
        from autobuy.history_client import fetch_history
        from autobuy.runtime import completed_day
        end = self._history_end_date or completed_day(datetime.now())
        return fetch_history(code, count, end, self.deadline)

    def fetch_stocks_daily_fast(
        self,
        stock_names: Dict[str, str],
        latest_bench_date: str,
        now_dt: datetime,
        is_live_intraday: bool,
    ) -> Tuple[Dict[str, pd.DataFrame], Dict[str, Any]]:

        self.load_history_cache()
        from autobuy.runtime import completed_day
        self._history_end_date = completed_day(now_dt)
        all_codes = sorted(stock_names.keys())
        today_str = now_dt.strftime("%Y-%m-%d")
        previous_date = trade_calendar.previous_trading_day(now_dt).strftime("%Y-%m-%d")
        from autobuy.runtime import completed_day
        expected_date = completed_day(now_dt)
        stats: Dict[str, Any] = {
            "total_eligible_stocks": len(all_codes),
            "live_quotes_active": False,
            "prefiltered_candidates": len(all_codes),
            "cache_hits": 0,
            "network_fetches": 0,
        }

        quotes_map = self.fetch_batch_quotes(all_codes) if is_live_intraday else {}
        active_quotes = sum(1 for q in quotes_map.values() if q["price"] > 0.1 and q["volume"] >= 100.0)
        live_active = is_live_intraday and (active_quotes >= max(50, int(len(all_codes) * 0.15)))
        stats["live_quotes_active"] = live_active
        stats["quote_fetch"] = dict(self._quote_stats) if is_live_intraday else {}
        missing_quotes = [code for code in all_codes if code not in quotes_map] if is_live_intraday else []
        stats["live_quotes_received"] = len(all_codes) - len(missing_quotes) if is_live_intraday else 0
        stats["live_quotes_missing"] = len(missing_quotes)
        stats["live_quote_missing_samples"] = missing_quotes[:config.AUTOBUY_DIAGNOSTIC_SAMPLE_LIMIT]
        if is_live_intraday and stats["live_quotes_missing"]:
            logger.warning("实时行情缺失 %s/%s；%s；示例=%s", stats["live_quotes_missing"], len(all_codes),
                           "缺失股票不参与实时筛选" if live_active else "改取当日日线并严格复核日期",
                           stats["live_quote_missing_samples"])

        target_codes: List[str] = []
        if live_active:
            for code in all_codes:
                q = quotes_map.get(code)
                if not q:
                    continue
                p, o, h, l, lc, vol, ask1 = (
                    q["price"], q["open"], q["high"], q["low"], q["last_close"], q["volume"], q["ask1"]
                )
                if p <= 0.1 or o <= 0.1 or vol < 100.0:
                    continue
                if self.cfg.scan.skip_limit_up and is_limit_up_unbuyable(
                    code, p, lc, o, h, ask1=ask1, name=stock_names.get(code, "")
                ):
                    continue
                if not (p > o and p >= lc and o < h):
                    continue
                target_codes.append(code)
            stats["prefiltered_candidates"] = len(target_codes)
            logger.info(
                "Live intraday pre-filter narrowed %d -> %d bullish tradable stocks",
                len(all_codes), len(target_codes),
            )
        else:
            target_codes = all_codes

        result_dfs: Dict[str, pd.DataFrame] = {}
        need_fetch: List[str] = []

        for code in target_codes:
            cached = self._history_cache.get(code)
            if live_active and cached is not None and len(cached) >= self.cfg.scan.minimum_cache_bars - 1:
                q = quotes_map[code]
                cache_last_date = str(cached["date"].iloc[-1])
                cache_last_close = float(cached["close"].iloc[-1])
                if cache_last_date == previous_date and abs(cache_last_close - q["last_close"]) <= max(0.02, q["last_close"] * 0.002):
                    today_row = pd.DataFrame([{
                        "date": today_str,
                        "open": q["open"],
                        "high": max(q["high"], q["open"], q["price"]),
                        "low": min(q["low"], q["open"], q["price"]),
                        "close": q["price"],
                        "volume": q["volume"],
                        "amount": q["amount"],
                    }])
                    stitched = pd.concat([cached, today_row], ignore_index=True)
                    stitched.attrs.update(cached.attrs, live_source="Mootdx")
                    result_dfs[code] = stitched
                    stats["cache_hits"] += 1
                    continue
            elif (not is_live_intraday) and cached is not None and len(cached) >= self.cfg.scan.minimum_cache_bars:
                cache_last_date = str(cached["date"].iloc[-1])
                if cache_last_date == expected_date:
                    result_dfs[code] = cached
                    stats["cache_hits"] += 1
                    continue
            need_fetch.append(code)

        stats["network_fetches"] = len(need_fetch)
        stats["fetch_errors"] = 0
        self.progress("stocks", 0, len(need_fetch))
        cache_today = (not is_live_intraday and now_dt.strftime("%H:%M:%S")
                       >= config.HISTORY_TODAY_DAILY_AVAILABLE_AFTER)
        if need_fetch:
            t_net = time.time()
            k_cnt = self.cfg.scan.kline_count
            cache_lock = self._cache_lock

            def _fetch_stock(code: str) -> Tuple[str, Optional[pd.DataFrame]]:
                df = self.fetch_stock_daily(code, k_cnt)
                if df is not None and not df.empty:
                    df = df.copy()
                    raw_volume = df["vol"] if "vol" in df else df["volume"]
                    df["volume"] = pd.to_numeric(raw_volume, errors="coerce") * (1 if df.attrs.get("volume_unit") == "shares" else config.SECTOR_AUTOBUY_VOLUME_MULTIPLIER)
                if df is None or df.empty:
                    return code, None
                cdf = clean_kline_df(df, is_index=False)
                cdf.attrs.update(df.attrs)
                if cdf.empty:
                    return code, None
                to_cache = (cdf if cache_today else cdf[cdf["date"] < today_str]).tail(k_cnt).reset_index(drop=True)
                if len(to_cache) > 0:
                    with cache_lock:
                        self._history_cache[code] = to_cache
                        self._cache_dirty = True
                return code, cdf

            with ThreadPoolExecutor(max_workers=self.cfg.scan.max_workers) as pool:
                for index, fut in enumerate(self._bounded(pool, _fetch_stock, need_fetch), 1):
                    try:
                        c6, cdf = fut.result()
                        if cdf is not None and not cdf.empty:
                            result_dfs[c6] = cdf
                    except Exception:
                        stats["fetch_errors"] += 1
                    self.progress("stocks", index, len(need_fetch))
                    if index % config.AUTOBUY_CACHE_CHECKPOINT_STOCKS == 0:
                        self.save_history_cache()

            logger.info(
                "Parallel fetched %d stocks (%d valid) via Mootdx in %.2fs",
                len(need_fetch), len(result_dfs) - stats["cache_hits"], time.time() - t_net,
            )

        active = set(all_codes)
        cutoff = (now_dt - timedelta(days=config.AUTOBUY_CACHE_ORPHAN_DAYS)).strftime("%Y-%m-%d")
        with self._cache_lock:
            for code in list(self._history_cache):
                frame = self._history_cache[code]
                if code not in active and (frame.empty or str(frame["date"].iloc[-1]) < cutoff):
                    del self._history_cache[code]
            issues = {key: {"count": 0, "samples": []}
                      for key in ("no_history", "stale_date", "insufficient_history")}
            ready = 0
            for code in all_codes:
                frame = self._history_cache.get(code)
                size = len(frame) if frame is not None else 0
                asof = str(frame["date"].iloc[-1]) if size else None
                reason = ("no_history" if not size else
                          "insufficient_history" if size < self.cfg.scan.minimum_cache_bars else
                          "stale_date" if asof != expected_date else None)
                if reason is None:
                    ready += 1
                    continue
                issues[reason]["count"] += 1
                if len(issues[reason]["samples"]) < config.AUTOBUY_DIAGNOSTIC_SAMPLE_LIMIT:
                    issues[reason]["samples"].append({"code": code, "asof": asof, "bars": size})
            insufficient = issues["insufficient_history"]["count"]
            coverage = ready / max(1, len(all_codes) - insufficient)
            self._cache_context = {"asof": expected_date, "eligible": len(all_codes),
                "ready_stocks": ready, "insufficient_history": insufficient,
                "missing_stocks": max(0, len(all_codes) - ready - insufficient), "issues": issues,
                "coverage": coverage, "ready": bool(all_codes) and
                coverage >= config.AUTOBUY_CACHE_MIN_COVERAGE_RATIO and time.monotonic() < self.deadline}
            self._cache_dirty = True
        self.save_history_cache()
        stats["recovery"] = self._recovery.snapshot()
        stats["history_sources"] = {source: sum(
            frame.attrs.get("source", "Mootdx") == source for frame in result_dfs.values())
            for source in ("Mootdx", "Tushare")}
        stats["valid_stocks"] = len(result_dfs)
        stats["missing_stocks"] = max(0, len(target_codes) - len(result_dfs))
        stats["cache_issues"] = issues
        if stats["missing_stocks"] or stats["fetch_errors"] or self._cache_context["missing_stocks"]:
            examples = {key: [row["code"] for row in value["samples"]]
                        for key, value in issues.items() if value["count"]}
            logger.warning("个股日线未取得 %s/%s，取数异常 %s 次；缓存缺失或日期滞后=%s；示例=%s；缺失数据不参与筛选",
                           stats["missing_stocks"], len(target_codes), stats["fetch_errors"],
                           self._cache_context["missing_stocks"], examples)
        stats["timed_out"] = time.monotonic() >= self.deadline
        return result_dfs, stats

    def prewarm_history_cache(self, now_dt=None) -> Dict[str, Any]:
        self.deadline = time.monotonic() + self.cfg.scan.timeout_seconds
        t0 = time.time()
        benchmarks = self.fetch_benchmarks()
        latest_date = str(benchmarks["000001"]["date"].iloc[-1]) if "000001" in benchmarks else ""
        _, stock_names = self.discover_universes()
        _, stats = self.fetch_stocks_daily_fast(
            stock_names=stock_names,
            latest_bench_date=latest_date,
            now_dt=now_dt or datetime.now(),
            is_live_intraday=False,
        )
        stats["latest_bench_date"] = latest_date
        stats["elapsed_seconds"] = round(time.time() - t0, 2)
        return stats
