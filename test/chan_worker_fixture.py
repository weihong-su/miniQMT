"""缠论进程测试行情桩：只提供固定日线，不连接外部服务。"""
from datetime import datetime
import json
import os
from pathlib import Path
import sys
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test.test_chan_autobuy import frame
from autobuy.sector.provider import MootdxProvider

request=json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
assert not any(value for key,value in os.environ.items()
               if any(word in key.upper() for word in ("TOKEN","PASSWORD","SECRET","CREDENTIAL")))
now=datetime.fromisoformat(request["now"])
bars=frame().iloc[:309].copy()
bars["date"]=pd.bdate_range(end=now.strftime("%Y-%m-%d"),periods=len(bars)).strftime("%Y-%m-%d")
benchmarks=bars.copy()
benchmarks["close"]=np.linspace(10,30,len(bars))
sectors=[dict(sector_code="880471",sector_name="银行",category="industry",is_standard56=True)]
MootdxProvider.discover_universes=lambda self:(sectors,{"000001":"测试银行"})
MootdxProvider._load_industry_map=lambda self:{"000001":"880471"}
MootdxProvider.load_sector_stock_mappings=lambda self,meta:({"000001":"880471"},{})
MootdxProvider.fetch_benchmarks=lambda self:{code:benchmarks for code in ("000001","399001","399005")}
MootdxProvider.fetch_sectors_daily_parallel=lambda self,meta:{}
MootdxProvider.fetch_stock_daily=lambda self,code,count:bars.tail(count).copy()
MootdxProvider.fetch_batch_quotes=lambda self,codes:{}

from autobuy.worker import main
raise SystemExit(main())
