"""尾盘策略配置；可调整参数统一定义于项目根 config.py。"""
from copy import deepcopy
from types import SimpleNamespace
import os

import config


def find_slot(now, cfg=None):
    schedule = cfg.schedule if cfg else AppConfig().schedule
    minute = now.hour * 60 + now.minute
    for slot in schedule.daily_times:
        hour, value = map(int, slot.split(":"))
        start = hour * 60 + value
        if start <= minute < min(start + schedule.trigger_window_minutes, 15 * 60):
            return slot
    return None


class AppConfig:
    def __init__(self, settings=None):
        raw = config.get_sector_autobuy_config() if settings is None else deepcopy(config.SECTOR_AUTOBUY_CONFIG)
        if settings is not None:
            for key, values in settings.items():
                raw.setdefault(key, {}).update(deepcopy(values))
        for key, values in raw.items():
            setattr(self, key, SimpleNamespace(**values))
        self.data_dir = os.path.join(os.path.dirname(os.path.dirname(
            os.path.dirname(os.path.abspath(__file__)))), config.DATA_DIR, "sector_autobuy")
        if not self.scan.history_cache_path:
            self.scan.history_cache_path = os.path.join(self.data_dir, "history.pkl")
        if not self.chan_f6b.history_cache_path:
            self.chan_f6b.history_cache_path = os.path.join(self.data_dir, "chan_history.pkl")
        self.validate()

    def as_dict(self):
        return {name: vars(getattr(self, name)).copy()
                for name in ("schedule", "scan", "selection", "autobuy", "chan_f6b")}

    def validate(self):
        import math
        if self.scan.strategy_mode not in ("ma20_pullback", "chan_f6b", "both"):
            raise ValueError("选股方式必须为板块共振、缠论或联合模式")
        if (not self.chan_f6b.allowed_industries or
                not 0 <= self.chan_f6b.min_strong_fx_ratio < 1 or
                not math.isfinite(self.chan_f6b.min_strong_fx_ratio) or
                self.chan_f6b.minimum_bars < 60 or
                self.chan_f6b.chan_kline_count < self.chan_f6b.minimum_bars or
                self.chan_f6b.chan_kline_count > 800 or
                self.chan_f6b.max_bi_klc_gap < 1 or self.chan_f6b.max_seg_klc_gap < 1):
            raise ValueError("缠论行业、历史根数或确认参数无效")
        from .provider import TDX_56_INDUSTRIES
        if any(str(value) not in TDX_56_INDUSTRIES and str(value) not in TDX_56_INDUSTRIES.values()
               for value in self.chan_f6b.allowed_industries):
            raise ValueError("缠论行业名称或代码无效")
        if (not math.isfinite(self.chan_f6b.combined_bonus) or
                not 0 <= self.chan_f6b.combined_bonus <= 100):
            raise ValueError("缠论联合加分必须为 0~100 的有限数值")
        if not any((self.chan_f6b.include_t1p, self.chan_f6b.include_seg_bsp, self.chan_f6b.include_t1)):
            raise ValueError("缠论必须选择至少一种买点")
        for mode in (self.scan.sector_formula_mode, self.scan.stock_formula_mode):
            if mode not in ("strict", "balanced", "both"):
                raise ValueError("尾盘公式模式必须为 strict/balanced/both")
        if self.selection.stock_pool_scope not in (
                "resonance_first", "strict_resonance_only", "all_stocks"):
            raise ValueError("尾盘股票范围配置无效")
        if self.selection.market_gate_mode not in ("off", "miniqmt_ma5", "allA_ma34", "both"):
            raise ValueError("尾盘大盘门禁模式配置无效")
        if self.chan_f6b.market_gate_mode not in ("miniqmt_ma5", "allA_ma34", "both"):
            raise ValueError("缠论大盘门禁模式必须为 miniqmt_ma5 / allA_ma34 / both")
        if self.selection.joint_gate_policy not in ("independent", "all"):
            raise ValueError("联合门禁策略必须为 independent 或 all")
        if (not math.isfinite(self.selection.min_total_score) or
                not 0 <= self.selection.min_total_score <= 100):
            raise ValueError("尾盘最低入选评分必须为 0~100 的有限数值")
        if not 1 <= self.scan.max_workers <= 16 or self.scan.kline_count < 65:
            raise ValueError("尾盘并发应为 1~16，历史根数至少为 65")
        if self.scan.allow_bse:
            raise ValueError("当前 Mootdx 全市场扫描仅支持沪深市场")
        if self.selection.top_n < 1 or self.selection.max_per_sector < 0:
            raise ValueError("尾盘 Top-N 必须为正数，行业上限不得为负")
        if self.autobuy.dedup_window_days < -1:
            raise ValueError("尾盘防重天数须为 -1（永久）或非负数")
        if self.autobuy.max_total_positions < 0 or self.scan.timeout_seconds <= 0:
            raise ValueError("尾盘仓位上限或扫描超时配置无效")
        if not self.schedule.daily_times or self.schedule.trigger_window_minutes <= 0:
            raise ValueError("尾盘调度时间和触发窗口不能为空")
        for value in self.schedule.daily_times:
            hour, minute = map(int, value.split(":"))
            if hour != 14 or not 0 <= minute < 60:
                raise ValueError("尾盘触发时间必须在 14:00~14:59")
            if hour * 60 + minute + self.schedule.trigger_window_minutes > 15 * 60:
                raise ValueError("尾盘触发窗口不得超过 15:00")
