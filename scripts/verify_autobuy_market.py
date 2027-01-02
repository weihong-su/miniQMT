"""只读验证自动选股行情；不会导入交易执行器或提交订单。"""
import argparse
from datetime import datetime
import importlib.metadata
import json
from pathlib import Path
import sys
import tempfile
import time

for stream in (sys.stdout, sys.stderr):
    if hasattr(stream, "reconfigure"):
        stream.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import config
from autobuy.runtime import completed_day


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gateway", action="store_true", help="直接验证单采集机的历史灾备")
    parser.add_argument("--fail-first-node", action="store_true", help="仅在临时配置中加入本机不可用节点")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    config.ENABLE_SIMULATION_MODE = True
    report = dict(at=datetime.now().isoformat(), mode="gateway" if args.gateway else "mootdx",
                  expected_date=completed_day(datetime.now()), samples=[], versions={})
    from autobuy.calendar_cache import bootstrap_calendar
    report["calendar"] = bootstrap_calendar(datetime.now(), report["expected_date"])
    for name in ("mootdx", "pytdx", "pandas", "numpy", "tushare"):
        try:
            report["versions"][name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            report["versions"][name] = None
    with tempfile.TemporaryDirectory(prefix="autobuy_market_probe_") as temporary:
        from autobuy.sector.config import AppConfig
        from autobuy.sector.provider import MootdxProvider
        from autobuy.history_client import fetch_history
        cfg = AppConfig()
        cfg.scan.history_cache_path = str(Path(temporary)/"history.pkl")
        if args.fail_first_node:
            cfg.scan.mootdx_servers = [["127.0.0.1", 1]]+list(cfg.scan.mootdx_servers)
        provider = MootdxProvider(cfg)
        provider.deadline = time.monotonic()+config.AUTOBUY_CALENDAR_TIMEOUT_SECONDS
        try:
            for code in ("000001", "600000"):
                started = time.monotonic()
                try:
                    frame = (fetch_history(code, cfg.scan.kline_count, report["expected_date"], provider.deadline)
                             if args.gateway else provider.fetch_stock_daily(code, cfg.scan.kline_count))
                    if frame is None or frame.empty:
                        raise ValueError("无有效日线")
                    date = str(frame["date"].iloc[-1] if "date" in frame else frame["datetime"].iloc[-1])[:10]
                    report["samples"].append(dict(code=code, bars=len(frame), date=date,
                        source=frame.attrs.get("source", "Mootdx"),
                        valid=date==report["expected_date"] and report["calendar"]["confident"],
                        seconds=round(time.monotonic()-started, 3)))
                except Exception as exc:
                    report["samples"].append(dict(code=code, valid=False, error_type=type(exc).__name__,
                        seconds=round(time.monotonic()-started, 3)))
            report["recovery"] = provider._recovery.snapshot()
        finally:
            provider.close()
    report["trading_modules_imported"] = [name for name in
        ("main", "trading_executor", "position_manager") if name in sys.modules]
    report["passed"] = all(row["valid"] for row in report["samples"]) and not report["trading_modules_imported"]
    path = Path(args.output)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
