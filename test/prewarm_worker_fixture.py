"""预热进程回归行情桩：真实缓存流程，仅替换外部取数。"""
from pathlib import Path
import sys
import time
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from autobuy.sector.provider import MootdxProvider
import autobuy.runtime as runtime

names = {"000001": "测试银行", "600000": "测试银行二"}
bars = pd.DataFrame(dict(
    date=pd.bdate_range(end="2026-12-11", periods=200).strftime("%Y-%m-%d"),
    open=[10.] * 200, high=[10.3] * 200, low=[9.9] * 200,
    close=[10.2] * 200, volume=[1000.] * 200, amount=[10000.] * 200))
MootdxProvider.discover_universes = lambda self: ([], names)
MootdxProvider._load_industry_map = lambda self: {code: "880471" for code in names}
MootdxProvider.fetch_benchmarks = lambda self: {"000001": bars}
MootdxProvider.fetch_stock_daily = lambda self, code, count: bars.tail(count).copy()
runtime.completed_day = lambda now: now.strftime("%Y-%m-%d")
original = MootdxProvider.prewarm_history_cache
def delayed_prewarm(self, now_dt=None):
    # 特意超过测试设定的扫描预算，检验父进程是否仍错误提前回收。
    time.sleep(0.5)
    return original(self, now_dt)
MootdxProvider.prewarm_history_cache = delayed_prewarm

from autobuy.worker import main
raise SystemExit(main())
