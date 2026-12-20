"""
miniqmt_autobuy 买入条件检查。

复用 data_manager 取行情/历史K线，自算指标(不改 config.MA_PERIODS):
  - 换手率 = 当日成交量(股) / 流通股本
  - 量比   = 当日成交量 / 前5个完整交易日均量   (盘中累计口径，默认关闭)
  - 近N日量比 = 近 N 个【已收盘】交易日的收盘量比须全部 >= 阈值
  - 涨幅   = (现价 - 前收) / 前收            (可选)
  - MA8 方向 = ma8[-1] > ma8[-2]
  - 价格相对 MA8 = 现价 / ma8 <= 阈值
  - 价格相对 MA20 = 现价/ma20 - 1 落在 [min, max] 偏离区间内
  - ST/退市整理股防护 (按证券名称前缀，非 InstrumentStatus)
  - 涨停/停牌防护 (借 xt.get_instrument_detail，复用 grid 思路)

check() 返回 (passed, reason_dict)，reason 含每项条件实际值与通过判定，供复盘。
"""
from __future__ import annotations

from datetime import datetime
from .config import AutoBuyConfig, get_autobuy_logger

logger = get_autobuy_logger("autobuy.filter")

# 涨跌停价比较容差
_PRICE_EPS = 0.001
# 偏离度比较容差: 10.5/10.0-1 = 0.050000000000000044，直接比较会误拒恰好在界上的价格
_DEVIATION_EPS = 1e-9


def _sort_history_asc(df):
    """有日期列时将历史行情按日期升序排列。"""
    if df is not None and not getattr(df, "empty", True) and "date" in df.columns:
        return df.sort_values("date").reset_index(drop=True)
    return df


def _append_intraday_close_for_ma(df, price: float):
    """将实时价作为当日收盘价参与均线计算，已有当日记录时更新副本。"""
    import pandas as pd

    if df is None or getattr(df, "empty", True) or "close" not in df.columns or price <= 0:
        return df
    today_str = datetime.now().strftime("%Y-%m-%d")
    if "date" in df.columns and len(df) > 0:
        last_date = str(df["date"].iloc[-1]).strip()[:10]
        if last_date >= today_str:
            out = df.copy()
            out.iloc[-1, out.columns.get_loc("close")] = float(price)
            return out
    new_row = {"close": float(price)}
    if "date" in df.columns:
        new_row["date"] = today_str
    return pd.concat([df, pd.DataFrame([new_row])], ignore_index=True)


def score_candidate_reason(reason: dict) -> float:
    """根据均线偏离、涨幅和上影线、当日量比及换手率计算 0～100 分。"""
    score = 0.0
    dev20 = reason.get("price_to_ma20_deviation")
    if dev20 is not None:
        score += max(0.0, 30.0 - abs(float(dev20) - 0.03) * 600.0)
    else:
        score += 12.0

    pct = reason.get("pct_change")
    if pct is not None:
        pct_v = float(pct)
        if 0.0 <= pct_v <= 0.045:
            score += 15.0
        elif pct_v > -0.01:
            score += 7.0
    if reason.get("body_yang") is True:
        score += 5.0
    ush = reason.get("upper_shadow_ratio")
    if ush is not None:
        score += max(0.0, 5.0 * (1.0 - min(1.0, float(ush) / 0.5)))

    vrt = reason.get("today_volume_ratio")
    if vrt is not None:
        vrt_v = float(vrt)
        if vrt_v < 0.85:
            score += 25.0
        elif vrt_v < 1.05:
            score += 18.0
        elif vrt_v < 1.35:
            score += 8.0
    else:
        score += 10.0

    if reason.get("ma8_gt_ma20") is True:
        score += 10.0
    trn = reason.get("turnover_rate")
    if trn is not None:
        trn_v = float(trn)
        if 0.03 <= trn_v <= 0.10:
            score += 10.0
        elif trn_v <= 0.15:
            score += 5.0
    return round(score, 2)
MARKET_INDEX_CODES = ("999999", "399001", "399005")
_MARKET_INDEX_XT_CODES = {
    "999999": "999999.SH",
    "399001": "399001.SZ",
    "399005": "399005.SZ",
}
_MARKET_INDEX_ALIASES = {
    # 999999 是通达信口径的上证指数；xtdata 使用 000001.SH。
    "999999": ("000001.SH", "999999.SH", "sh.000001"),
    "399001": ("399001.SZ", "sz.399001"),
    "399005": ("399005.SZ", "sz.399005"),
}


def _first_positive(detail: dict, keys) -> float | None:
    for k in keys:
        v = detail.get(k)
        if v is not None:
            try:
                fv = float(v)
                if fv > 0:
                    return fv
            except (TypeError, ValueError):
                continue
    return None


def is_st_name(name) -> bool:
    """按证券名称判断是否为 ST / *ST / 退市整理股。

    不能用 InstrumentStatus 判定 —— 实测多数 ST 股该字段同样为 0
    (*ST美丽/*ST皇庭/ST海王/ST晨鸣 均为 0)，与正常股无区别。

    名称可能含空格或全角字符(如 '万 科Ａ')，故先剔除空白再做前缀匹配。
    """
    if not name:
        return False
    s = str(name).replace(" ", "").replace("　", "").upper()
    return s.startswith(("ST", "*ST", "S*ST", "SST")) or "退" in s


def _has_valid_index_history(df) -> bool:
    return (
        df is not None
        and not getattr(df, "empty", True)
        and "close" in df.columns
        and len(df) >= 6
    )


def _recent_volume_ratios(df, days: int, baseline: int):
    """近 `days` 个已收盘交易日的收盘量比，按【由远及近】返回。

    第 i 日量比 = 第 i 日成交量 / 该日【之前】 `baseline` 个交易日的均量，
    每日各自独立回看，互不重叠。

    df 需含 volume 列；date 列存在时内部按升序排列后再取，因此对调用方传入的
    是升序(回测)还是降序(data_manager.download_history_data 返回最新在前)都正确。
    数据不足或任一基准均量 <= 0 时返回 None（由调用方判定为不通过）。
    """
    if df is None or getattr(df, "empty", True) or "volume" not in df.columns:
        return None
    if days < 1 or baseline < 1 or len(df) < days + baseline:
        return None

    ordered = df.sort_values("date") if "date" in df.columns else df
    vols = ordered["volume"].astype(float).tolist()
    ratios = []
    for offset in range(days - 1, -1, -1):        # 由远及近
        idx = len(vols) - 1 - offset              # 目标日下标
        window = vols[idx - baseline: idx]        # 该日之前 baseline 根
        avg = sum(window) / len(window)
        if avg <= 0:
            return None
        ratios.append(vols[idx] / avg)
    return ratios


def download_market_index_history(data_manager, code: str):
    """指数历史服从统一源策略；失败时仅复用足量且日期合法的本地历史。"""
    df = data_manager.download_history_data(code, period="day")
    if _has_valid_index_history(df):
        df.attrs["data_status"] = "fresh"
        return df
    cached = None
    if hasattr(type(data_manager), "get_history_data_from_db"):
        cached = data_manager.get_history_data_from_db(code)
    if _has_valid_index_history(cached):
        cached = cached.copy()
        cutoff = data_manager._get_completed_history_end_date()
        cached = data_manager._filter_history_date_range(cached, end_date=cutoff)
        if _has_valid_index_history(cached):
            cached.attrs["data_status"] = "cache"
            return cached
    return None

class BuyConditionFilter:
    def __init__(self, cfg: AutoBuyConfig, data_manager):
        self.cfg = cfg
        self.dm = data_manager

    def _instrument_detail(self, code: str) -> dict:
        """取标的明细(流通股本/涨跌停价)。失败返回 {}。"""
        xt = getattr(self.dm, "xt", None)
        if xt is None or not hasattr(xt, "get_instrument_detail"):
            return {}
        try:
            full_code = code
            adjust = getattr(self.dm, "_adjust_stock", None)
            if callable(adjust):
                full_code = adjust(code)
            detail = xt.get_instrument_detail(full_code)
            return detail if isinstance(detail, dict) else {}
        except Exception as e:
            logger.debug(f"{code} get_instrument_detail 失败: {e}")
            return {}

    def check(self, code: str) -> tuple:
        """对单只股票做全部已启用的买入条件检查。"""
        cfg = self.cfg
        reason: dict = {"code": code, "failed": []}

        # --- 取实时行情 ---
        quote = self.dm.get_latest_data(code)
        if not quote or quote.get("lastPrice", 0) <= 0:
            reason["failed"].append("无有效实时行情")
            return False, reason
        price = float(quote.get("lastPrice", 0))
        last_close = float(quote.get("lastClose", 0) or 0)
        today_volume = float(quote.get("volume", 0) or 0)
        reason["price"] = price

        detail = self._instrument_detail(code)

        # --- ST/退市整理股防护 (放在最前: 判定最便宜且一票否决) ---
        if cfg.skip_st:
            inst_name = detail.get("InstrumentName") or detail.get("证券名称")
            if is_st_name(inst_name):
                reason["instrument_name"] = inst_name
                reason["failed"].append(f"ST股({inst_name})")
                return False, reason

        # --- 涨停/停牌防护 ---
        if cfg.skip_limit_up:
            up_limit = _first_positive(detail, ("UpStopPrice", "upStopPrice", "HighLimit", "涨停价"))
            if up_limit is not None and price >= up_limit - _PRICE_EPS:
                reason["limit_up"] = {"price": price, "up_limit": up_limit}
                reason["failed"].append("已涨停")
                return False, reason

        # --- 取历史K线 (按日期升序排列，彻底规避 Tushare 降序倒置 Bug) ---
        df = self.dm.download_history_data(code, period="day")
        if df is None or getattr(df, "empty", True) or "close" not in df.columns:
            reason["failed"].append("无有效历史K线")
            return False, reason
        df = _sort_history_asc(df)

        # --- 换手率 (支持下限与 OptA2 上限封顶) ---
        if cfg.enable_turnover_rate:
            float_vol = _first_positive(detail, ("FloatVolume", "FloatVol", "流通股本", "流通股", "FloatA"))
            if float_vol and today_volume > 0:
                turnover = (today_volume * cfg.volume_unit_multiplier) / float_vol
                reason["turnover_rate"] = round(turnover, 4)
                if turnover < cfg.min_turnover_rate:
                    reason["failed"].append(f"换手率{turnover:.2%}<{cfg.min_turnover_rate:.2%}")
                if getattr(cfg, "max_turnover_rate", 0.0) > 0 and turnover > cfg.max_turnover_rate:
                    reason["failed"].append(f"换手率{turnover:.2%}>{cfg.max_turnover_rate:.2%}")
            else:
                reason["turnover_rate"] = None
                reason["failed"].append("换手率无法计算(缺流通股本或成交量)")

        # --- 盘中累计量比 (旧接口保持兼容；另计算 today_volume_ratio 供 OptA2 上限与打分使用) ---
        if "volume" in df.columns and len(df) >= 5 and today_volume > 0:
            avg5_completed = float(df["volume"].iloc[-5:].mean())
            if avg5_completed > 0:
                reason["today_volume_ratio"] = round(today_volume / avg5_completed, 3)
                if (
                    getattr(cfg, "max_today_volume_ratio", 0.0) > 0
                    and (today_volume / avg5_completed) > cfg.max_today_volume_ratio
                ):
                    reason["failed"].append(
                        f"当日量比{today_volume / avg5_completed:.2f}>{cfg.max_today_volume_ratio}"
                    )

        if cfg.enable_volume_ratio:
            if "volume" in df.columns and len(df) >= 6 and today_volume > 0:
                avg5 = float(df["volume"].iloc[-6:-1].mean())
                if avg5 > 0:
                    vol_ratio = today_volume / avg5
                    reason["volume_ratio"] = round(vol_ratio, 3)
                    if vol_ratio < cfg.min_volume_ratio:
                        reason["failed"].append(f"量比{vol_ratio:.2f}<{cfg.min_volume_ratio}")
                else:
                    reason["volume_ratio"] = None
                    reason["failed"].append("量比无法计算(前5日均量为0)")
            else:
                reason["volume_ratio"] = None
                reason["failed"].append("量比无法计算(历史数据不足)")

        # --- 近 N 个已收盘交易日的收盘量比须全部达标 ---
        # 每日量比各自独立回看: 第 i 日量比 = 第 i 日量 / 其【之前】 baseline 日均量。
        # 相比盘中累计量比，分子分母时间跨度对等，且盘中不随时间漂移。
        if cfg.enable_recent_volume_ratio:
            ratios = _recent_volume_ratios(
                df, cfg.recent_volume_ratio_days, cfg.volume_ratio_baseline_days
            )
            if ratios is None:
                reason["recent_volume_ratios"] = None
                reason["failed"].append("近N日量比无法计算(历史数据不足或基准均量为0)")
            else:
                reason["recent_volume_ratios"] = [round(r, 3) for r in ratios]
                below = [r for r in ratios if r < cfg.min_recent_volume_ratio]
                if below:
                    shown = "/".join(f"{r:.2f}" for r in ratios)
                    reason["failed"].append(
                        f"近{cfg.recent_volume_ratio_days}日量比{shown}"
                        f"未全部>={cfg.min_recent_volume_ratio}"
                    )

        # --- 涨幅区间与K线实体/上影线质量 ---
        max_pct_chg = getattr(cfg, "max_pct_change", 0.0)
        if last_close > 0:
            pct = (price - last_close) / last_close
            reason["pct_change"] = round(pct, 4)
            if cfg.enable_pct_change and pct < cfg.min_pct_change:
                reason["failed"].append(f"涨幅{pct:.2%}<{cfg.min_pct_change:.2%}")
            if max_pct_chg > 0 and pct > max_pct_chg:
                reason["failed"].append(f"涨幅{pct:.2%}>{max_pct_chg:.2%}")
        elif cfg.enable_pct_change or max_pct_chg > 0:
            reason["pct_change"] = None
            reason["failed"].append("涨幅无法计算(无前收价)")

        q_open = float(quote.get("open", 0) or 0)
        q_high = float(quote.get("high", 0) or 0)
        q_low = float(quote.get("low", 0) or 0)
        if q_open > 0:
            reason["body_yang"] = price > q_open
        if q_open > 0 and q_high > q_low > 0:
            upper_shadow = (q_high - max(q_open, price)) / (q_high - q_low)
            reason["upper_shadow_ratio"] = round(upper_shadow, 4)
            if (
                getattr(cfg, "max_upper_shadow_ratio", 0.0) > 0
                and upper_shadow > cfg.max_upper_shadow_ratio
            ):
                reason["failed"].append(
                    f"上影线占比{upper_shadow:.2%}>{cfg.max_upper_shadow_ratio:.2%}"
                )

        # --- 前 20 日累计涨幅上限 (防高位追涨接盘) ---
        if getattr(cfg, "max_20d_return", 0.0) > 0:
            closes_asc = df["close"].astype(float)
            if len(closes_asc) >= 21 and float(closes_asc.iloc[-21]) > 0:
                ret_20d = float(closes_asc.iloc[-1]) / float(closes_asc.iloc[-21]) - 1.0
                reason["ret_20d"] = round(ret_20d, 4)
                if ret_20d > cfg.max_20d_return:
                    reason["failed"].append(f"20日涨幅{ret_20d:.2%}>{cfg.max_20d_return:.2%}")

        df_ma = _append_intraday_close_for_ma(df, price) if getattr(cfg, "use_intraday_ma", False) else df

        # --- MA8 方向 / 价格相对 MA8 ---
        ma8_now = None
        if cfg.enable_ma8_uptrend or cfg.enable_price_below_ma8_ratio or getattr(cfg, "require_ma8_gt_ma20", False):
            ma = df_ma["close"].astype(float).rolling(8).mean()
            if len(ma) >= 9 and ma.iloc[-1] == ma.iloc[-1] and ma.iloc[-2] == ma.iloc[-2]:  # 非NaN
                ma8_now = float(ma.iloc[-1])
                ma8_prev = float(ma.iloc[-2])
                reason["ma8"] = round(ma8_now, 3)
                if cfg.enable_ma8_uptrend:
                    reason["ma8_uptrend"] = ma8_now > ma8_prev
                    if not (ma8_now > ma8_prev):
                        reason["failed"].append("MA8方向向下")
                if cfg.enable_price_below_ma8_ratio and ma8_now > 0:
                    ratio = price / ma8_now
                    reason["price_to_ma8"] = round(ratio, 4)
                    if ratio > cfg.max_price_to_ma8_ratio:
                        reason["failed"].append(
                            f"现价/MA8={ratio:.3f}>{cfg.max_price_to_ma8_ratio}"
                        )
            else:
                reason["ma8"] = None
                reason["failed"].append("MA8无法计算(历史数据不足)")

        # --- MA20 区间 & MA8 > MA20 多头排列确认 ---
        ma20_now = None
        if cfg.enable_ma20_range or getattr(cfg, "require_ma8_gt_ma20", False):
            ma20 = df_ma["close"].astype(float).rolling(20).mean()
            ma20_val = float(ma20.iloc[-1]) if len(ma20) >= 20 else float("nan")
            if ma20_val == ma20_val and ma20_val > 0:  # 非 NaN 且为正
                ma20_now = ma20_val
                deviation = price / ma20_now - 1
                reason["ma20"] = round(ma20_now, 3)
                reason["price_to_ma20_deviation"] = round(deviation, 4)
                if cfg.enable_ma20_range:
                    lo, hi = cfg.min_price_to_ma20_deviation, cfg.max_price_to_ma20_deviation
                    if not (lo - _DEVIATION_EPS <= deviation <= hi + _DEVIATION_EPS):
                        reason["failed"].append(
                            f"现价偏离MA20 {deviation:+.2%} 不在[{lo:+.1%},{hi:+.1%}]"
                        )
            else:
                reason["ma20"] = None
                reason["failed"].append("MA20无法计算(历史数据不足)")

        if getattr(cfg, "require_ma8_gt_ma20", False):
            if ma8_now is not None and ma20_now is not None:
                ma8_gt = ma8_now > ma20_now
                reason["ma8_gt_ma20"] = ma8_gt
                if not ma8_gt:
                    reason["failed"].append(f"MA8({ma8_now:.3f})<=MA20({ma20_now:.3f})")
            else:
                reason["ma8_gt_ma20"] = False
                reason["failed"].append("MA8>MA20无法计算(历史数据不足)")
        elif ma8_now is not None and ma20_now is not None:
            reason["ma8_gt_ma20"] = ma8_now > ma20_now

        reason["score"] = score_candidate_reason(reason)
        passed = len(reason["failed"]) == 0
        return passed, reason


class MarketIndexFilter:
    """大盘指数门禁: 至少 min_up_count 个指数 MA5 向上才允许自动买入。"""

    def __init__(self, data_manager, index_codes=MARKET_INDEX_CODES, min_up_count: int = 1):
        self.dm = data_manager
        self.index_codes = tuple(index_codes)
        self.min_up_count = max(1, int(min_up_count))

    def check(self) -> tuple:
        """返回 (是否通过, 详情)。

        MA5 向上定义为最近一个 MA5 大于前一个 MA5。需至少 min_up_count 个指数满足。
        """
        details = {}
        failed = []
        passed_indices = []
        required = min(self.min_up_count, max(1, len(self.index_codes)))
        for raw_code in self.index_codes:
            aliases = _MARKET_INDEX_ALIASES.get(raw_code, (_MARKET_INDEX_XT_CODES.get(raw_code, raw_code),))
            df = None
            used_code = aliases[0]
            errors = []
            for code in aliases:
                used_code = code
                try:
                    df = download_market_index_history(self.dm, code)
                except Exception as e:
                    errors.append(f"{code}: {e}")
                    logger.warning(f"指数 {raw_code}({code}) 历史数据异常: {e}")
                    continue
                if _has_valid_index_history(df):
                    break
                errors.append(f"{code}: 历史数据不足")

            if df is None or getattr(df, "empty", True) or "close" not in df.columns or len(df) < 6:
                details[raw_code] = {"code": used_code, "aliases": aliases, "error": "; ".join(errors)}
                failed.append(f"{raw_code}历史数据不足")
                continue

            # 修复 Tushare 降序倒置均线 Bug: 统一按日期升序
            df = _sort_history_asc(df)
            close = df["close"].astype(float)
            ma5 = close.rolling(5).mean()
            if len(ma5) < 6 or ma5.iloc[-1] != ma5.iloc[-1] or ma5.iloc[-2] != ma5.iloc[-2]:
                details[raw_code] = {"code": used_code, "aliases": aliases, "error": "MA5无法计算"}
                failed.append(f"{raw_code} MA5无法计算")
                continue

            ma5_now = float(ma5.iloc[-1])
            ma5_prev = float(ma5.iloc[-2])
            ma5_up = ma5_now > ma5_prev
            details[raw_code] = {
                "code": used_code,
                "aliases": aliases,
                "ma5": round(ma5_now, 4),
                "ma5_prev": round(ma5_prev, 4),
                "ma5_up": ma5_up,
            }
            if ma5_up:
                passed_indices.append(raw_code)
                if len(passed_indices) >= required:
                    return True, {
                        "passed": True,
                        "passed_index": passed_indices[0],
                        "passed_indices": passed_indices,
                        "passed_count": len(passed_indices),
                        "required_count": required,
                        "details": details,
                    }
            else:
                failed.append(f"{raw_code} MA5未向上")

        return False, {
            "passed": False,
            "passed_indices": passed_indices,
            "passed_count": len(passed_indices),
            "required_count": required,
            "failed": failed,
            "details": details,
        }
