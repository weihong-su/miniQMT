"""原压缩包的公式与选股样本，保留原始输入和断言。"""
import unittest
from datetime import datetime
import numpy as np
import pandas as pd

from autobuy.sector.config import AppConfig
from autobuy.sector.indicators import (
    clean_kline_df,
    evaluate_pullback_signal,
    get_intraday_volume_multiplier,
    is_board_allowed,
    is_limit_up_unbuyable,
    is_st_name,
    normalize_xt_code,
    project_intraday_volume,
    to_pure_code,
)
from autobuy.sector.scanner import StockCandidate
from autobuy.sector.selector import select_top_n_candidates

def _make_pullback_df(
    n_days: int = 80,
    pullback_dist_ma20: float = 0.008,
    final_is_yang: bool = True,
    shrink_pullback_vol: bool = True,
    peak_today: bool = False,
) -> pd.DataFrame:

    dates = pd.bdate_range("2026-08-01", periods=n_days).strftime("%Y-%m-%d").tolist()
    closes = np.full(n_days, 10.0, dtype=np.float64)
    vols = np.full(n_days, 1_000_000.0, dtype=np.float64)

    for k in range(46, 72):
        closes[k] = 10.0 + (k - 46) * 0.04
        vols[k] = 1_300_000.0
    closes[72] = 11.30; vols[72] = 2_400_000.0
    closes[73] = 11.65; vols[73] = 2_600_000.0
    closes[74] = 11.82; vols[74] = 2_800_000.0
    closes[75] = 11.95; vols[75] = 3_200_000.0

    closes[76] = 11.75
    closes[77] = 11.55
    closes[78] = 11.25
    if shrink_pullback_vol:
        vols[76] = 1_600_000.0
        vols[77] = 1_250_000.0
        vols[78] = 1_050_000.0
    else:
        vols[76] = 2_900_000.0
        vols[77] = 3_000_000.0
        vols[78] = 3_100_000.0

    sum_prev19 = float(np.sum(closes[60:79]))
    r = 1.0 + pullback_dist_ma20
    c79 = (r * sum_prev19 / 20.0) / (1.0 - r / 20.0)
    if peak_today:
        c79 = 13.80
    closes[79] = c79
    vols[79] = 1_400_000.0 if shrink_pullback_vol else 3_100_000.0

    opens = closes * 0.995
    highs = closes * 1.008
    lows = closes * 0.990
    highs[75] = 12.00
    if peak_today:
        highs[79] = 14.00
    for d in (76, 77, 78):
        opens[d] = closes[d] * 1.015
        highs[d] = opens[d] * 1.005
        lows[d] = closes[d] * 0.990

    if final_is_yang:
        closes[78] = min(closes[78], c79 * 0.992)
        opens[79] = c79 * 0.988
        lows[79] = c79 * 0.980
        highs[79] = c79 * 1.012
    else:
        opens[79] = c79 * 1.020
        highs[79] = opens[79] * 1.005
        lows[79] = c79 * 0.990

    return pd.DataFrame({
        "date": dates,
        "open": opens,
        "high": highs,
        "low": lows,
        "close": closes,
        "volume": vols,
        "amount": closes * vols,
    })

def test_code_normalization_and_board_filters():
    assert normalize_xt_code("600036") == "600036.SH"
    assert normalize_xt_code("sh.600519") == "600519.SH"
    assert normalize_xt_code("sz.000001") == "000001.SZ"
    assert normalize_xt_code("300750") == "300750.SZ"
    assert normalize_xt_code("920118") == "920118.BJ"
    assert to_pure_code("600036.SH") == "600036"

    assert is_board_allowed("600519", allow_main=True, allow_chinext=False, allow_star=False, allow_bse=False)
    assert not is_board_allowed("688981", allow_main=True, allow_chinext=True, allow_star=False, allow_bse=False)
    assert not is_board_allowed("920118", allow_main=True, allow_chinext=True, allow_star=True, allow_bse=False)
    assert is_st_name("*ST广田") and is_st_name("ST宁科") and is_st_name("退市商城")
    assert not is_st_name("贵州茅台")

    assert is_limit_up_unbuyable("600036", price=11.00, last_close=10.00, ask1=0.0)
    assert not is_limit_up_unbuyable("300750", price=11.00, last_close=10.00, open_price=10.2, high_price=11.1, ask1=11.01)
    assert is_limit_up_unbuyable("300750", price=12.00, last_close=10.00, ask1=0.0)

def test_clean_kline_strips_premarket_subnormal_dummy_bar():
    df = _make_pullback_df(80)
    dummy = pd.DataFrame([{
        "date": "2026-12-09",
        "open": 1502.0,
        "high": 1502.0,
        "low": 1502.0,
        "close": 1502.0,
        "volume": 5.8774717541114375e-37,
        "amount": 5.877471754111438e-39,
    }])
    dirty = pd.concat([df, dummy], ignore_index=True)
    cleaned = clean_kline_df(dirty, is_index=False)
    assert len(cleaned) == len(df)
    assert "2026-12-09" not in cleaned["date"].values

def test_intraday_volume_projection_at_1430():
    dt_1430 = datetime(2026, 12, 9, 14, 30, 0)
    mult = get_intraday_volume_multiplier(dt_1430)
    assert abs(mult - (240.0 / 210.0)) < 1e-6

    assert get_intraday_volume_multiplier(datetime(2026, 12, 9, 15, 5, 0)) == 1.0
    assert get_intraday_volume_multiplier(datetime(2026, 12, 9, 9, 10, 0)) == 1.0

    df = _make_pullback_df(80)
    df.loc[df.index[-1], "date"] = "2026-12-09"
    orig_last = float(df["volume"].iloc[-1])
    proj_v, applied = project_intraday_volume(df, now_dt=dt_1430, enable_projection=True)
    assert abs(applied - (240.0 / 210.0)) < 1e-6
    assert abs(proj_v[-1] - orig_last * (240.0 / 210.0)) < 1e-3

def test_evaluate_pullback_signal_positive_and_negative_cases():
    df_good = _make_pullback_df(80, pullback_dist_ma20=0.008, final_is_yang=True, shrink_pullback_vol=True)
    res_good = evaluate_pullback_signal(df_good, enable_intraday_volume_projection=False)
    assert res_good["valid"] is True
    assert res_good["ma8_up"] is True
    assert res_good["ma34_up"] is True
    assert res_good["vol_ok"] is True
    assert res_good["k_turn"] is True
    assert res_good["strict_hit"] is True
    assert res_good["balanced_hit"] is True

    df_bear = _make_pullback_df(80, pullback_dist_ma20=0.008, final_is_yang=False, shrink_pullback_vol=True)
    res_bear = evaluate_pullback_signal(df_bear, enable_intraday_volume_projection=False)
    assert res_bear["strict_hit"] is False and res_bear["balanced_hit"] is False

    df_heavy = _make_pullback_df(80, pullback_dist_ma20=0.008, final_is_yang=True, shrink_pullback_vol=False)
    res_heavy = evaluate_pullback_signal(df_heavy, enable_intraday_volume_projection=False)
    assert res_heavy["vol_ok"] is False
    assert res_heavy["strict_hit"] is False and res_heavy["balanced_hit"] is False

    df_chase = _make_pullback_df(80, peak_today=True)
    res_chase = evaluate_pullback_signal(df_chase, enable_intraday_volume_projection=False)
    assert res_chase["pk_bar"] == 0
    assert res_chase["strict_hit"] is False and res_chase["balanced_hit"] is False

def _make_cand(code: str, name: str, ind_code: str, ind_name: str, tier: int, atr: float, formula: str = "strict+balanced") -> StockCandidate:
    return StockCandidate(
        pure_code=code,
        xt_code=normalize_xt_code(code),
        stock_name=name,
        trade_date="2026-12-09",
        close=20.0,
        pct_chg_1d=0.025,
        dist_ma20=0.006,
        surge_atr=atr,
        surge_pct=0.14,
        v_ratio_15_60=1.55,
        vol_shrink_ratio=0.48,
        candle_pos=0.85,
        formula_matched=formula,
        industry_code=ind_code,
        industry_name=ind_name,
        best_sector_rs20=0.05,
        resonance_tier=tier,
    )

def test_selector_top_n_diversification_and_dedup():
    cfg = AppConfig()
    cfg.selection.top_n = 3
    cfg.selection.max_per_sector = 1
    cfg.selection.stock_pool_scope = "resonance_first"
    cfg.selection.min_total_score = 0.0

    cands = [
        _make_cand("688981", "中芯国际", "880491", "半导体", tier=1, atr=7.5),
        _make_cand("002371", "北方华创", "880491", "半导体", tier=1, atr=7.2),
        _make_cand("688041", "海光信息", "880491", "半导体", tier=1, atr=6.9),
        _make_cand("600036", "招商银行", "880471", "银行", tier=2, atr=6.4),
        _make_cand("601857", "中国石油", "880310", "石油", tier=2, atr=6.3),
        _make_cand("000333", "美的集团", "880387", "家用电器", tier=2, atr=6.1),
        _make_cand("600150", "中国船舶", "880431", "船舶", tier=3, atr=6.0),
        _make_cand("600900", "长江电力", "880305", "电力", tier=3, atr=5.8),
    ]

    sel = select_top_n_candidates(
        candidates=cands,
        cfg=cfg,
        held_codes={"688981.SH"},
        pending_buy_codes={"600036.SH"},
        recent_bought_codes={"601857.SH"},
    )
    assert [c.xt_code for c in sel.selected] == ["002371.SZ", "000333.SZ", "600150.SH"]
    assert sel.skipped_counts["already_held"] == 1
    assert sel.skipped_counts["pending_buy_order"] == 1
    assert sel.skipped_counts["recent_buy_cooldown"] == 1
    assert any(k.startswith("sector_cap_reached") for k in sel.skipped_counts)

    cfg.selection.stock_pool_scope = "strict_resonance_only"
    sel_strict = select_top_n_candidates(
        candidates=cands,
        cfg=cfg,
        held_codes={"688981.SH"},
        pending_buy_codes={"600036.SH"},
        recent_bought_codes={"601857.SH"},
    )
    assert [c.xt_code for c in sel_strict.selected] == ["002371.SZ", "000333.SZ"]

    cfg.selection.stock_pool_scope = "resonance_first"
    cfg.autobuy.max_total_positions = 2
    sel_cap = select_top_n_candidates(
        candidates=cands,
        cfg=cfg,
        held_codes={"688981.SH"},
        pending_buy_codes=set(),
        recent_bought_codes=set(),
    )
    assert sel_cap.effective_top_n == 1
    assert len(sel_cap.selected) == 1


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(unittest.FunctionTestCase(fn) for name, fn in
                              sorted(globals().items()) if name.startswith("test_"))
