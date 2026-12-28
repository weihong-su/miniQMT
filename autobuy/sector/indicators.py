"""MA20 回踩公式与盘中成交量投影，公式移植自用户提供的压缩包。"""

from datetime import datetime, time as dt_time
import re
from typing import Any, Dict, Optional, Tuple

import numpy as np
import pandas as pd

MIN_VALID_STOCK_VOLUME = 100.0
MIN_VALID_INDEX_VOLUME = 1.0
MIN_VALID_AMOUNT = 1000.0

def to_pure_code(code: str) -> str:

    s = str(code or "").strip().upper()
    m = re.search(r"(\d{6})", s)
    return m.group(1) if m else s

def infer_exchange_suffix(pure_code: str) -> str:

    c = to_pure_code(pure_code)
    if c.startswith(("6", "5", "880", "999", "000300")):
        if c == "000300" or c.startswith(("6", "5", "880", "999")):
            return "SH"
    if c.startswith(("0", "3", "1", "2")):
        return "SZ"
    if c.startswith(("4", "8", "92")):
        return "BJ"
    return "SH"

def normalize_xt_code(code: str) -> str:

    s = str(code or "").strip().upper()
    if not s:
        return ""
    if re.match(r"^\d{6}\.(SH|SZ|BJ)$", s):
        return s
    m_pref = re.match(r"^(SH|SZ|BJ)\.(\d{6})$", s)
    if m_pref:
        return f"{m_pref.group(2)}.{m_pref.group(1)}"
    pure = to_pure_code(s)
    if len(pure) == 6 and pure.isdigit():
        return f"{pure}.{infer_exchange_suffix(pure)}"
    return s

def classify_board(pure_code: str) -> str:

    c = to_pure_code(pure_code)
    if c.startswith(("600", "601", "603", "605", "000", "001", "002", "003")):
        return "main"
    if c.startswith(("300", "301")):
        return "chinext"
    if c.startswith(("688", "689")):
        return "star"
    if c.startswith(("8", "4", "92")):
        return "bse"
    return "other"

def is_board_allowed(
    pure_code: str,
    allow_main: bool = True,
    allow_chinext: bool = True,
    allow_star: bool = True,
    allow_bse: bool = False,
) -> bool:
    board = classify_board(pure_code)
    if board == "main":
        return allow_main
    if board == "chinext":
        return allow_chinext
    if board == "star":
        return allow_star
    if board == "bse":
        return allow_bse
    return False

def is_st_name(name: str) -> bool:

    n = str(name or "").strip().upper()
    return ("ST" in n) or ("退" in n)

def get_limit_up_ratio(pure_code: str, name: str = "") -> float:
    if is_st_name(name):
        return 1.05
    board = classify_board(pure_code)
    if board in ("chinext", "star"):
        return 1.20
    if board == "bse":
        return 1.30
    return 1.10

def is_limit_up_unbuyable(
    pure_code: str,
    price: float,
    last_close: float,
    open_price: float = 0.0,
    high_price: float = 0.0,
    ask1: Optional[float] = None,
    name: str = "",
) -> bool:

    if last_close <= 0 or price <= 0:
        return True
    ratio = get_limit_up_ratio(pure_code, name)
    limit_p = round(last_close * ratio + 1e-9, 2)
    if ask1 is not None and ask1 <= 0 and price >= limit_p - 0.01:
        return True
    if open_price > 0 and high_price > 0 and abs(open_price - high_price) < 1e-6 and price >= limit_p - 0.01:
        return True
    if price >= limit_p - 1e-4:
        return True
    return False

def elapsed_a_share_trading_minutes(now_dt: datetime) -> Optional[float]:

    t = now_dt.time()
    if t < dt_time(9, 30) or t >= dt_time(15, 0):
        return None
    if t <= dt_time(11, 30):
        return (t.hour - 9) * 60 + (t.minute - 30) + t.second / 60.0
    if t < dt_time(13, 0):
        return 120.0
    return 120.0 + (t.hour - 13) * 60 + t.minute + t.second / 60.0

def get_intraday_volume_multiplier(now_dt: datetime) -> float:

    elapsed = elapsed_a_share_trading_minutes(now_dt)
    if elapsed is None:
        return 1.0
    if elapsed < 15.0:
        return 4.0
    return min(4.0, max(1.0, 240.0 / elapsed))

def clean_kline_df(df: Optional[pd.DataFrame], is_index: bool = False, *,
                   _copy_result: bool = True) -> pd.DataFrame:

    if df is None or df.empty:
        return pd.DataFrame(columns=["date", "open", "high", "low", "close", "volume", "amount"])

    columns = ["date", "open", "high", "low", "close", "volume", "amount"]
    if (df.columns.is_unique and set(columns).issubset(df.columns)
            and df["date"].dtype == object
            and all(isinstance(df[col].dtype, np.dtype) and df[col].dtype.kind in "fiu"
                    for col in columns[1:])):
        dates = df["date"].to_numpy()
        if (all(isinstance(value, str) and len(value) == 10 for value in dates)
                and (dates[1:] > dates[:-1]).all()):
            # 标准历史仍逐行验证量价；使用原生数组避免重复排序与类型转换。
            o, h, l, c, v, amount = (df[col].to_numpy() for col in columns[1:])
            min_vol = MIN_VALID_INDEX_VOLUME if is_index else MIN_VALID_STOCK_VOLUME
            valid = ((o > 0.01) & (h > 0.01) & (l > 0.01) & (c > 0.01)
                     & (v >= min_vol))
            if (amount > MIN_VALID_AMOUNT).any():
                valid &= amount >= MIN_VALID_AMOUNT
            high = np.maximum(h, np.maximum(o, c))
            low = np.minimum(l, np.minimum(o, c))
            if (valid.all() and high.dtype == h.dtype and low.dtype == l.dtype
                    and np.array_equal(h, high) and np.array_equal(l, low)):
                # 内部只读计算复用已验证的输入，公开清洗结果仍独立复制。
                if not _copy_result:
                    return df
                out = df if list(df.columns) == columns else df[columns]
                return out.reset_index(drop=True)
            out = df.loc[valid, columns].reset_index(drop=True)
            if not out.empty:
                out["high"] = high[valid]
                out["low"] = low[valid]
            return out

    out = df.copy()
    if "date" not in out.columns and "datetime" in out.columns:
        out["date"] = pd.to_datetime(out["datetime"], errors="coerce").dt.strftime("%Y-%m-%d")
    out["date"] = out["date"].astype(str).str[:10]

    if "volume" not in out.columns and "vol" in out.columns:
        out["volume"] = out["vol"]
    if "amount" not in out.columns:
        out["amount"] = 0.0

    for col in ("open", "high", "low", "close", "volume", "amount"):
        out[col] = pd.to_numeric(out[col], errors="coerce")

    out = out.dropna(subset=["date", "open", "high", "low", "close", "volume"])
    min_vol = MIN_VALID_INDEX_VOLUME if is_index else MIN_VALID_STOCK_VOLUME

    valid_mask = (
        (out["open"] > 0.01)
        & (out["high"] > 0.01)
        & (out["low"] > 0.01)
        & (out["close"] > 0.01)
        & (out["volume"] >= min_vol)
    )
    if (out["amount"] > MIN_VALID_AMOUNT).any():
        valid_mask &= out["amount"] >= MIN_VALID_AMOUNT

    out = out[valid_mask].drop_duplicates(subset=["date"], keep="last").sort_values("date").reset_index(drop=True)
    if out.empty:
        return out

    out["high"] = np.maximum(out["high"].values, np.maximum(out["open"].values, out["close"].values))
    out["low"] = np.minimum(out["low"].values, np.minimum(out["open"].values, out["close"].values))
    return out[["date", "open", "high", "low", "close", "volume", "amount"]]

def project_intraday_volume(
    df: pd.DataFrame,
    now_dt: Optional[datetime] = None,
    enable_projection: bool = True,
) -> Tuple[np.ndarray, float]:

    v = df["volume"].values.astype(np.float64, copy=True)
    if not enable_projection or now_dt is None or len(df) == 0:
        return v, 1.0
    today_str = now_dt.strftime("%Y-%m-%d")
    last_date = str(df["date"].iloc[-1])[:10]
    if last_date != today_str:
        return v, 1.0
    mult = get_intraday_volume_multiplier(now_dt)
    if mult > 1.0:
        v[-1] = v[-1] * mult
    return v, mult

def evaluate_pullback_signal(
    df: pd.DataFrame,
    now_dt: Optional[datetime] = None,
    enable_intraday_volume_projection: bool = True,
    is_index: bool = False,
    already_clean: bool = False,
) -> Dict[str, Any]:

    clean = df if (already_clean and df is not None) else clean_kline_df(
        df, is_index=is_index, _copy_result=False)
    n = len(clean)
    if n < 65:
        return {
            "valid": False,
            "reason": f"insufficient_bars({n}<65)",
            "strict_hit": False,
            "balanced_hit": False,
            "is_bull_trend": False,
        }

    o = clean["open"].values.astype(np.float64, copy=False)
    h = clean["high"].values.astype(np.float64, copy=False)
    l = clean["low"].values.astype(np.float64, copy=False)
    c = clean["close"].values.astype(np.float64, copy=False)
    v, vol_mult = project_intraday_volume(
        clean, now_dt=now_dt, enable_projection=enable_intraday_volume_projection
    )
    last_date = str(clean["date"].iloc[-1])

    i = n - 1
    ma8_now = float(c[i - 7 : i + 1].mean())
    ma8_p1 = float(c[i - 8 : i].mean())
    ma20_now = float(c[i - 19 : i + 1].mean())

    cs_c = np.empty(n + 1, dtype=np.float64)
    cs_c[0] = 0.0
    np.cumsum(c, out=cs_c[1:])
    ma34_tail12 = (cs_c[i - 10 : i + 2] - cs_c[i - 44 : i - 32]) / 34.0
    ma34_now = float(ma34_tail12[-1])
    ma34_p1 = float(ma34_tail12[-2])
    ma34_p2 = float(ma34_tail12[-3])
    ma34_p3 = float(ma34_tail12[-4])
    ma34_p5 = float(ma34_tail12[-6])

    v15_now = float(v[i - 14 : i + 1].mean())
    v60_now = float(v[i - 59 : i + 1].mean())

    c_prev = np.empty_like(c)
    c_prev[0] = c[0]
    c_prev[1:] = c[:-1]
    tr_tail14 = np.maximum(
        np.maximum(h[i - 13 : i + 1] - l[i - 13 : i + 1], np.abs(c_prev[i - 13 : i + 1] - h[i - 13 : i + 1])),
        np.abs(c_prev[i - 13 : i + 1] - l[i - 13 : i + 1]),
    )
    atr14_now = float(tr_tail14.mean())

    if np.isnan([ma8_now, ma8_p1, ma20_now, ma34_now, ma34_p3, ma34_p5, v15_now, v60_now, atr14_now]).any():
        return {
            "valid": False,
            "reason": "nan_indicators",
            "strict_hit": False,
            "balanced_hit": False,
            "is_bull_trend": False,
        }

    ma8_up = bool(ma8_now > ma8_p1)
    ma34_up = bool(ma34_now > ma34_p1)
    ma34_up3 = bool((ma34_now > ma34_p1) and (ma34_p1 > ma34_p2) and (ma34_p2 > ma34_p3))
    ma34_slope5 = float(ma34_now / max(ma34_p5, 1e-9) - 1.0)
    bull_align = bool((ma8_now > ma20_now) and (ma20_now > ma34_now))
    is_bull_trend = bool(ma8_up and ma34_up and bull_align and (c[i] >= ma20_now * 0.98))

    v_ratio_15_60 = float(v15_now / max(v60_now, 1e-9))
    hhv_v12 = float(v[i - 11 : i + 1].max())
    min_v2 = float(min(v[i], v[i - 1]))
    vol_shrink_ratio = float(min_v2 / max(hhv_v12, 1e-9))
    vol_ok = bool((v60_now > 0) and (v_ratio_15_60 >= 1.25) and (vol_shrink_ratio < 0.70))

    seg_h15 = h[i - 14 : i + 1]
    hh15 = float(seg_h15.max())
    pk_bar = int(seg_h15[::-1].argmax())
    ll25 = float(l[i - 24 : i + 1].min())
    surge_pct = float(hh15 / max(ll25, 1e-9) - 1.0)
    surge_atr = float((hh15 - ll25) / max(atr14_now, 1e-9))
    max_bias34_12 = float((h[i - 11 : i + 1] / np.maximum(ma34_tail12, 1e-9) - 1.0).max())

    pb_low = float(1.0 - l[i] / max(hh15, 1e-9))
    pb_close = float(1.0 - c[i] / max(hh15, 1e-9))
    down_5 = int(((c[i - 4 : i + 1] < c_prev[i - 4 : i + 1]) | (c[i - 4 : i + 1] < o[i - 4 : i + 1])).sum())

    dist_ma20 = float(c[i] / max(ma20_now, 1e-9) - 1.0)
    candle_pos = float((c[i] - l[i]) / max(h[i] - l[i], 1e-6))
    k_turn = bool((c[i] > o[i]) and (c[i] >= c[i - 1]) and (o[i] < h[i]))
    pct_chg_1d = float(c[i] / max(c[i - 1], 1e-9) - 1.0)
    ret_20d = float(c[i] / max(c[i - 20], 1e-9) - 1.0)

    strict_hit = bool(
        ma8_up
        and ma34_up
        and vol_ok
        and (atr14_now > 0)
        and (surge_atr >= 5.5)
        and (max_bias34_12 >= 0.06)
        and (1 <= pk_bar <= 8)
        and (pb_low >= 0.02)
        and (down_5 >= 1)
        and (-0.005 <= dist_ma20 <= 0.020)
        and k_turn
    )

    balanced_hit = bool(
        ma8_up
        and ma34_up3
        and (ma34_slope5 >= 0.006)
        and bull_align
        and vol_ok
        and (surge_pct >= 0.10)
        and (1 <= pk_bar <= 8)
        and (pb_low >= 0.015)
        and (pb_close <= 0.08)
        and (0.000 <= dist_ma20 <= 0.025)
        and k_turn
    )

    return {
        "valid": True,
        "reason": "ok",
        "trade_date": last_date,
        "close": round(float(c[i]), 4),
        "open": round(float(o[i]), 4),
        "high": round(float(h[i]), 4),
        "low": round(float(l[i]), 4),
        "volume_eval": round(float(v[i]), 2),
        "volume_proj_mult": round(float(vol_mult), 4),
        "ma8": round(float(ma8_now), 4),
        "ma20": round(float(ma20_now), 4),
        "ma34": round(float(ma34_now), 4),
        "ma8_up": ma8_up,
        "ma34_up": ma34_up,
        "ma34_up3": ma34_up3,
        "ma34_slope5": round(ma34_slope5, 5),
        "bull_align": bull_align,
        "is_bull_trend": is_bull_trend,
        "v_ratio_15_60": round(v_ratio_15_60, 4),
        "vol_shrink_ratio": round(vol_shrink_ratio, 4),
        "vol_ok": vol_ok,
        "surge_pct": round(surge_pct, 4),
        "surge_atr": round(surge_atr, 3),
        "max_bias34_12": round(max_bias34_12, 4),
        "pk_bar": pk_bar,
        "pb_low": round(pb_low, 4),
        "pb_close": round(pb_close, 4),
        "down_5": down_5,
        "dist_ma20": round(dist_ma20, 5),
        "candle_pos": round(candle_pos, 4),
        "pct_chg_1d": round(pct_chg_1d, 4),
        "ret_20d": round(ret_20d, 4),
        "k_turn": k_turn,
        "strict_hit": strict_hit,
        "balanced_hit": balanced_hit,
    }

def match_formula_mode(eval_result: Dict[str, Any], formula_mode: str) -> Tuple[bool, str]:

    if not eval_result.get("valid"):
        return False, "invalid"
    s = bool(eval_result.get("strict_hit"))
    b = bool(eval_result.get("balanced_hit"))
    if formula_mode == "strict":
        return s, ("strict" if s else "none")
    if formula_mode == "balanced":
        return b, ("balanced" if b else "none")
    if s and b:
        return True, "strict+balanced"
    if s:
        return True, "strict"
    if b:
        return True, "balanced"
    return False, "none"
