"""只读行情工作进程，不导入买入客户端或交易执行器。"""
import json
import logging
import os
from pathlib import Path
import pickle
import sys
import traceback
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime


def atomic_json(path, value):
    from .locking import write_json
    write_json(path, value)


class WorkerIssueHandler(logging.Handler):
    """把子进程警告有界传回父进程，避免临时日志删除后丢失问题。"""
    def __init__(self, path):
        super().__init__(logging.WARNING)
        self.path = path
        self.issues = {}
        self.omitted = 0

    def emit(self, record):
        # 同一记录可能沿子 logger 和根 logger 到达，计数只能增加一次。
        if getattr(record, "_autobuy_issue_reported", False):
            return
        record._autobuy_issue_reported = True
        import config
        message = record.getMessage()
        for key, value in os.environ.items():
            if value and any(word in key.upper() for word in ("TOKEN", "PASSWORD", "SECRET", "CREDENTIAL", "API_KEY")):
                message = message.replace(value, "***")
        message = message[:config.AUTOBUY_WORKER_ISSUE_MAX_CHARS]
        key = (record.levelname, message)
        if key in self.issues:
            self.issues[key]["count"] += 1
        elif len(self.issues) < config.AUTOBUY_WORKER_ISSUE_LIMIT:
            self.issues[key] = {"level": record.levelname, "message": message, "count": 1}
        else:
            self.omitted += 1
        atomic_json(self.path, {"issues": list(self.issues.values()), "omitted_count": self.omitted})


def candidate_scan(request):
    """原候选池策略只取数，结果交父进程审计和执行。"""
    import random
    import config
    config.DB_PATH = request["market_db"]
    config.DATA_DIR = str(Path(config.DB_PATH).parent)
    config.ENABLE_SIMULATION_MODE = True
    config.ENABLE_AUTO_OPERATION = False
    from .config import AutoBuyConfig
    from .pool import read_candidates, normalize_code
    from .filter import BuyConditionFilter, MarketIndexFilter
    from data_manager import get_data_manager
    cfg = AutoBuyConfig()
    for key, value in request["config"].items():
        if key != "api_token":
            setattr(cfg, key, value)
    codes = read_candidates(cfg)
    result = {"status": "completed", "candidates": len(codes), "checked": 0,
              "passed": 0, "chosen": [], "decisions": [], "market_filter": {}}
    if not codes:
        return result
    from .market_data import AutoBuyMarketData
    dm = AutoBuyMarketData(get_data_manager())
    try:
        market_ok, reason = MarketIndexFilter(
            dm, min_up_count=getattr(cfg, "min_index_ma5_up_count", 1)
        ).check()
        result["market_filter"] = reason
        if not market_ok:
            if not any("ma5" in value for value in reason.get("details", {}).values()):
                raise RuntimeError("大盘行情数据不可用")
            result["status"] = "market_gate_blocked"
            return result
        excluded = set(request["excluded"])
        eligible = [code for code in codes if normalize_code(code) not in excluded]
        random.shuffle(eligible)
        condition = BuyConditionFilter(cfg, dm)
        use_score = getattr(cfg, "selection_mode", "random") == "score"
        scan_pool = eligible[:max(1, int(getattr(cfg, "score_scan_limit", 50)))] if use_score else eligible
        scored_hits = []
        for code in scan_pool:
            if not use_score and len(result["chosen"]) >= cfg.max_buys_per_run:
                break
            ok, detail = condition.check(code)
            result["decisions"].append((code, ok, detail))
            result["checked"] += 1
            if ok:
                if use_score:
                    scored_hits.append((float(detail.get("score", 0.0)), code))
                else:
                    result["chosen"].append(code)
            atomic_json(request["progress"], {"phase": "candidate_scan",
                "completed": result["checked"], "total": len(scan_pool),
                "updated_at": datetime.now().isoformat()})
        if use_score and scored_hits:
            scored_hits.sort(key=lambda item: (-item[0], item[1]))
            result["chosen"] = [code for _, code in scored_hits[:cfg.max_buys_per_run]]
        result["passed"] = len(scored_hits) if use_score else len(result["chosen"])
        return result
    finally:
        dm.close()


def main():
    request = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    kind = request["kind"]
    issue_handler = WorkerIssueHandler(Path(request["result"]).parent / "issues.json")
    for name in ("autobuy", "miniQMT", ""):
        logging.getLogger(name).addHandler(issue_handler)
    if kind not in ("calendar", "prewarm", "scan", "candidate_scan"):
        raise ValueError("行情工作进程不接受交易任务")
    now = datetime.fromisoformat(request["now"])
    provider = None
    try:
        if kind == "candidate_scan":
            result = candidate_scan(request)
        elif kind == "calendar":
            import trade_calendar
            import config
            if config.AUTOBUY_HISTORY_URL:
                import time
                from .history_client import fetch_calendar
                deadline = time.monotonic()+request["timeout_seconds"]
                result = trade_calendar.refresh(today=now.date(), fetcher=lambda start, end:
                    fetch_calendar(start, end, deadline))
            elif not config.TUSHARE_TOKEN:
                from .calendar_cache import bootstrap_calendar
                result = bootstrap_calendar(now)
                result.update(degraded=not result["confident"], count=result["written"],
                              updated_at=now.isoformat())
            else:
                result = trade_calendar.refresh(today=now.date())
        else:
            from .sector.config import AppConfig
            from .sector.provider import MootdxProvider
            from .sector.chan import create_scanner, scanner_configs, ChanProvider, strategy_label
            cfg = AppConfig(request["settings"])
            if request.get("timeout_seconds") is not None:
                cfg.scan.timeout_seconds = (request["timeout_seconds"] if kind == "prewarm" else
                                           min(cfg.scan.timeout_seconds, request["timeout_seconds"]))
            provider = None
            progress_lock = threading.Lock()
            def progress_for(selected):
                def progress(phase, completed, total):
                    with progress_lock:
                        atomic_json(request["progress"], {
                            "phase": phase, "completed": completed, "total": total,
                            "strategy": strategy_label(selected),
                            "updated_at": datetime.now().isoformat()})
                return progress
            if kind == "prewarm":
                def warm(selected):
                    item = ChanProvider(selected) if selected.scan.strategy_mode == "chan_f6b" else MootdxProvider(selected)
                    try:
                        item.progress = progress_for(selected)
                        return strategy_label(selected), item.prewarm_history_cache(now_dt=now)
                    finally:
                        item.close()
                selected = scanner_configs(cfg)
                with ThreadPoolExecutor(max_workers=len(selected)) as pool:
                    parts = dict(pool.map(warm, selected))
                result = next(iter(parts.values())) if len(parts) == 1 else {"parts": parts}
            else:
                provider = create_scanner(cfg)
                for scanner in getattr(provider, "scanners", [provider]):
                    scanner.provider.progress = progress_for(scanner.cfg)
                result = provider.run_scan(now_dt=now, is_live_intraday=True)
                provider.close()
                provider = None
        target = Path(request["result"])
        temporary = target.with_name(target.name + ".tmp")
        with temporary.open("wb") as stream:
            pickle.dump(result, stream, protocol=pickle.HIGHEST_PROTOCOL)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(str(temporary), str(target))
        return 0
    except Exception as exc:
        message = str(exc)
        for key, value in os.environ.items():
            if "TOKEN" in key and value:
                message = message.replace(value, "***")
        atomic_json(Path(request["result"]).parent / "error.json", {"error": message})
        traceback.print_exc()
        return 1
    finally:
        try:
            if provider is not None:
                provider.close()
        finally:
            for name in ("autobuy", "miniQMT", ""):
                logging.getLogger(name).removeHandler(issue_handler)
            issue_handler.close()


if __name__ == "__main__":
    raise SystemExit(main())
