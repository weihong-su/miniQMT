"""只读行情工作进程，不导入买入客户端或交易执行器。"""
import json
import os
from pathlib import Path
import pickle
import sys
import traceback
from datetime import datetime


def atomic_json(path, value):
    from .locking import write_json
    write_json(path, value)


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
    dm = get_data_manager()
    try:
        market_ok, reason = MarketIndexFilter(dm).check()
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
        for code in eligible:
            if len(result["chosen"]) >= cfg.max_buys_per_run:
                break
            ok, detail = condition.check(code)
            result["decisions"].append((code, ok, detail))
            result["checked"] += 1
            if ok:
                result["chosen"].append(code)
            atomic_json(request["progress"], {"phase": "candidate_scan",
                "completed": result["checked"], "total": len(eligible),
                "updated_at": datetime.now().isoformat()})
        result["passed"] = len(result["chosen"])
        return result
    finally:
        dm.close()


def main():
    request = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    kind = request["kind"]
    if kind not in ("calendar", "prewarm", "scan", "candidate_scan"):
        raise ValueError("行情工作进程不接受交易任务")
    now = datetime.fromisoformat(request["now"])
    provider = None
    try:
        if kind == "candidate_scan":
            result = candidate_scan(request)
        elif kind == "calendar":
            import trade_calendar
            result = trade_calendar.refresh(today=now.date())
        else:
            from .sector.config import AppConfig
            from .sector.provider import MootdxProvider
            from .sector.scanner import MarketPullbackScanner
            cfg = AppConfig(request["settings"])
            provider = MootdxProvider(cfg)
            def progress(phase, completed, total):
                atomic_json(request["progress"], {
                    "phase": phase, "completed": completed, "total": total,
                    "updated_at": datetime.now().isoformat()})
            provider.progress = progress
            if kind == "prewarm":
                result = provider.prewarm_history_cache(now_dt=now)
            else:
                scanner = MarketPullbackScanner(cfg, provider=provider)
                result = scanner.run_scan(now_dt=now, is_live_intraday=True)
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
        if provider is not None:
            provider.close()


if __name__ == "__main__":
    raise SystemExit(main())
