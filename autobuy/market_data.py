"""候选池专用行情适配，保持原筛选量单位，不修改主程序数据管理器。"""
from datetime import datetime
from pathlib import Path
import pandas as pd

import config
from .sector.config import AppConfig
from .sector.provider import MootdxProvider


class AutoBuyMarketData:
    def __init__(self, core, provider=None):
        self.core = core
        if provider is None:
            settings = AppConfig()
            settings.scan.history_cache_path = str(Path(config.DATA_DIR)/"candidate_history.pkl")
            provider = MootdxProvider(settings)
        self.provider = provider

    def __getattr__(self, name):
        return getattr(self.core, name)

    def get_history_data_from_db(self, *args, **kwargs):
        return self.core.get_history_data_from_db(*args, **kwargs)

    def download_history_data(self, code, period="day", start_date=None, end_date=None):
        if period not in (None, "day", "1d"):
            raise ValueError("自动选股只使用日线")
        full = str(code).upper()
        count = self.provider.cfg.scan.kline_count
        from .runtime import completed_day
        end = pd.Timestamp(end_date).strftime("%Y-%m-%d") if end_date else completed_day(datetime.now())
        self.provider._history_end_date = end
        if full in ("000001.SH", "999999.SH") or full.startswith("399"):
            symbol = "000001" if full in ("000001.SH", "999999.SH") else full.split(".")[0]
            frame = self.provider.fetch_index_daily(symbol, count)
        else:
            frame = self.provider.fetch_stock_daily(full.split(".")[0], count)
        if frame is None or frame.empty:
            return frame
        frame = frame.copy().rename(columns={"datetime": "date"})
        frame["date"] = pd.to_datetime(frame["date"]).dt.strftime("%Y-%m-%d")
        if "volume" not in frame and "vol" in frame:
            frame["volume"] = frame["vol"]
        if frame.attrs.get("volume_unit") == "shares":
            frame["volume"] /= config.SECTOR_AUTOBUY_VOLUME_MULTIPLIER
            frame.attrs["volume_unit"] = "lots"
        frame = frame[frame["date"]<=end]
        if start_date:
            frame = frame[frame["date"]>=pd.Timestamp(start_date).strftime("%Y-%m-%d")]
        return frame.sort_values("date").reset_index(drop=True)

    def get_latest_data(self, code):
        quote = self.core.get_latest_xtdata(code)
        if quote and quote.get("lastPrice", 0)>0:
            return quote
        value = self.provider.fetch_batch_quotes([str(code).split(".")[0]]).get(str(code).split(".")[0])
        if not value:
            return None
        return dict(lastPrice=value["price"], lastClose=value["last_close"],
                    open=value["open"], high=value["high"], low=value["low"],
                    volume=value["volume"]/config.SECTOR_AUTOBUY_VOLUME_MULTIPLIER,
                    amount=value["amount"], _source="Mootdx")

    def close(self):
        self.provider.close()
        self.core.close()
