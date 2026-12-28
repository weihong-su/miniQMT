"""缠论 F6b：保留原包的双快照确认、强底分型过滤及评分公式。"""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime
import logging
import time
from typing import Any, Dict, List, Tuple
import numpy as np
import pandas as pd

from .config import AppConfig
from .indicators import (
    clean_kline_df,
    evaluate_pullback_signal,
    is_limit_up_unbuyable,
    match_formula_mode,
    normalize_xt_code,
)
from .provider import MootdxProvider, TDX_56_INDUSTRIES
from .scanner import MarketPullbackScanner, StockCandidate, ScanReport, evaluate_market_gate
from .vendor.chan_py.Common.ChanException import CChanException

logger = logging.getLogger("autobuy.sector.chan")
INDUSTRY_WINRATE_PRIOR = dict(zip(
    ("银行", "商贸代理", "交通设施", "水务", "保险", "食品饮料", "运输服务", "船舶"),
    (10.0, 9.5, 9.5, 8.5, 8.5, 8.5, 7.5, 7.0)))


def strategy_label(cfg):
    return {"ma20_pullback": "尾盘板块共振", "chan_f6b": "缠论",
            "both": "尾盘板块共振＋缠论（联合）"}[cfg.scan.strategy_mode]


def resolve_allowed_industry_codes(values):
    names = {value: key for key, value in TDX_56_INDUSTRIES.items()}
    return {value if value in TDX_56_INDUSTRIES else names[value]
            for value in values if value in TDX_56_INDUSTRIES or value in names}


def scanner_configs(cfg):
    raw = cfg.as_dict()
    configs = []
    if cfg.scan.strategy_mode in ("ma20_pullback", "both"):
        first = deepcopy(raw)
        first["scan"]["strategy_mode"] = "ma20_pullback"
        configs.append(AppConfig(first))
    if cfg.scan.strategy_mode in ("chan_f6b", "both"):
        second = deepcopy(raw)
        second["scan"].update(strategy_mode="chan_f6b",
            kline_count=cfg.chan_f6b.chan_kline_count,
            minimum_cache_bars=cfg.chan_f6b.minimum_bars,
            history_cache_path=cfg.chan_f6b.history_cache_path,
            enable_block_concept_mapping=False)
        configs.append(AppConfig(second))
    return configs


def _df_to_klu_list(df: pd.DataFrame, kl_type: Any) -> List[Any]:
    from autobuy.sector.vendor.chan_py.Common.CEnum import DATA_FIELD
    from autobuy.sector.vendor.chan_py.Common.CTime import CTime
    from autobuy.sector.vendor.chan_py.KLine.KLine_Unit import CKLine_Unit

    dates = df["date"].values
    opens = df["open"].values.astype(np.float64)
    highs = df["high"].values.astype(np.float64)
    lows = df["low"].values.astype(np.float64)
    closes = df["close"].values.astype(np.float64)
    vols = df["volume"].values.astype(np.float64)
    amts = df["amount"].values.astype(np.float64) if "amount" in df.columns else np.zeros(len(df), dtype=np.float64)

    klus: List[Any] = []
    for i in range(len(df)):
        ds = str(dates[i])
        o, h, l, c = float(opens[i]), float(highs[i]), float(lows[i]), float(closes[i])
        h = max(h, o, c)
        l = min(l, o, c)
        item = {
            DATA_FIELD.FIELD_TIME: CTime(int(ds[0:4]), int(ds[5:7]), int(ds[8:10]), 0, 0, auto=True),
            DATA_FIELD.FIELD_OPEN: o,
            DATA_FIELD.FIELD_HIGH: h,
            DATA_FIELD.FIELD_LOW: l,
            DATA_FIELD.FIELD_CLOSE: c,
            DATA_FIELD.FIELD_VOLUME: float(vols[i]),
            DATA_FIELD.FIELD_TURNOVER: float(amts[i]),
        }
        klu = CKLine_Unit(item, autofix=True)
        klu.kl_type = kl_type
        klus.append(klu)
    return klus


def _collect_confirmed_bottom_bsps(
    cur_lv: Any,
    max_bi_gap: int,
    max_seg_gap: int,
    include_seg: bool,
) -> Dict[Tuple[int, bool], Dict[str, Any]]:
    """读取已确认底分型对应的有效买点。"""
    from autobuy.sector.vendor.chan_py.Common.CEnum import FX_TYPE

    out: Dict[Tuple[int, bool], Dict[str, Any]] = {}
    if len(cur_lv) < 3:
        return out
    cur_klc_idx = cur_lv[-1].idx
    sources = [(False, cur_lv.bs_point_lst.get_latest_bsp(number=3), max_bi_gap)]
    if include_seg:
        sources.append((True, cur_lv.seg_bs_point_lst.get_latest_bsp(number=2), max_seg_gap))

    for is_seg, bsp_list, max_gap in sources:
        if not bsp_list:
            continue
        for bsp in bsp_list:
            if not bsp.is_buy:
                continue
            pivot_klu = bsp.klu
            pivot_klc = pivot_klu.klc
            klc_gap = cur_klc_idx - pivot_klc.idx
            if klc_gap < 1 or klc_gap > max_gap:
                continue
            if pivot_klc.fx != FX_TYPE.BOTTOM:
                continue
            key = (int(pivot_klu.idx), is_seg)
            types_list = sorted(set(t.value for t in bsp.type))
            out[key] = {
                "pivot_idx": int(pivot_klu.idx),
                "is_seg_bsp": is_seg,
                "klc_gap": int(klc_gap),
                "types": types_list,
                "bi_amp": float(bsp.bi.amp()) if hasattr(bsp.bi, "amp") else 0.0,
            }
    return out


def evaluate_chan_f6b_today(
    code: str,
    df: pd.DataFrame,
    f6b_cfg: Any,
    industry_name: str = "",
    sector_is_bull: bool = False,
) -> Dict[str, Any]:
    """分别计算截至昨日与当前的独立快照，只采用当日新确认买点。"""
    clean = clean_kline_df(df, is_index=False, _copy_result=False)
    if not clean.empty:
        values = clean[["open","high","low","close","volume"]].to_numpy(dtype=float)
        if (not np.isfinite(values).all() or
                str(clean["date"].iloc[-1]) != str(df["date"].iloc[-1])[:10]):
            return {"hit":False,"reason":"invalid_latest_bar"}
    n = len(clean)
    if n < 60:
        return {"hit": False, "reason": f"insufficient_bars({n}<60)"}

    o = clean["open"].values.astype(np.float64)
    h = clean["high"].values.astype(np.float64)
    l = clean["low"].values.astype(np.float64)
    c = clean["close"].values.astype(np.float64)
    v = clean["volume"].values.astype(np.float64)
    dates = clean["date"].values

    i = n - 1
    confirm_is_yang = bool((c[i] > o[i]) and (c[i] >= c[i - 1]) and (o[i] < h[i]))
    if f6b_cfg.require_confirm_yang and not confirm_is_yang:
        return {"hit": False, "reason": "not_confirm_yang"}

    from autobuy.sector.vendor.chan_py.Chan import CChan
    from autobuy.sector.vendor.chan_py.ChanConfig import CChanConfig
    from autobuy.sector.vendor.chan_py.Common.CEnum import AUTYPE, DATA_SRC, KL_TYPE
    from autobuy.sector.vendor.chan_py.Math.BOLL import BollModel

    cfg_dict = {
        "trigger_step": True,
        "bi_strict": bool(f6b_cfg.bi_strict),
        "divergence_rate": float(f6b_cfg.divergence_rate),
        "min_zs_cnt": int(f6b_cfg.min_zs_cnt),
        "zs_combine": bool(f6b_cfg.zs_combine),
        "macd_algo": str(f6b_cfg.macd_algo),
        "bs_type": "1,1p,2,2s,3a,3b",
        "cal_demark": False,
        "cal_rsi": False,
        "cal_kdj": False,
        "print_warning": False,
        "print_err_time": False,
    }
    def _run_batch_snapshot(sub_klus: List[Any]) -> Dict[Tuple[int, bool], Dict[str, Any]]:
        ch = CChan(
            code=str(code),
            begin_time=None,
            end_time=None,
            data_src=DATA_SRC.BAO_STOCK,
            lv_list=[KL_TYPE.K_DAY],
            config=CChanConfig(dict(cfg_dict)),
            autype=AUTYPE.QFQ,
        )
        ch.conf.trigger_step = False
        for kl_list in ch.kl_datas.values():
            kl_list.step_calculation = False
            # F6b 的买点和评分不读取布林带，保留其余指标及独立快照。
            kl_list.metric_model_lst = [model for model in kl_list.metric_model_lst
                                        if not isinstance(model, BollModel)]
        ch.trigger_load({KL_TYPE.K_DAY: sub_klus})
        return _collect_confirmed_bottom_bsps(
            ch[0],
            max_bi_gap=f6b_cfg.max_bi_klc_gap,
            max_seg_gap=f6b_cfg.max_seg_klc_gap,
            include_seg=f6b_cfg.include_seg_bsp,
        )

    prev_bsps = _run_batch_snapshot(_df_to_klu_list(clean.iloc[:-1], KL_TYPE.K_DAY))
    now_bsps = _run_batch_snapshot(_df_to_klu_list(clean, KL_TYPE.K_DAY))

    matched_hits: List[Dict[str, Any]] = []
    for key, info in now_bsps.items():
        if key in prev_bsps:
            continue
        is_seg = info["is_seg_bsp"]
        types_set = set(info["types"])
        qualifies = False
        tag_parts: List[str] = []
        if is_seg and f6b_cfg.include_seg_bsp:
            qualifies = True
            tag_parts.append("seg")
        elif not is_seg:
            if f6b_cfg.include_t1p and ("1p" in types_set):
                qualifies = True
                tag_parts.append("t1p")
            if f6b_cfg.include_t1 and ("1" in types_set):
                qualifies = True
                tag_parts.append("t1")
        if not qualifies:
            continue

        p_idx = info["pivot_idx"]
        piv_low = float(l[p_idx])
        prem = float(c[i] / max(piv_low, 1e-9) - 1.0)
        if prem < float(f6b_cfg.min_strong_fx_ratio):
            continue

        matched_hits.append({
            **info,
            "pivot_date": str(dates[p_idx]),
            "pivot_low": piv_low,
            "confirm_lag_bars": int(i - p_idx),
            "premium_over_pivot": prem,
            "tag_parts": tag_parts,
        })

    if not matched_hits:
        return {"hit": False, "reason": "no_new_f6b_signal_today"}

    has_seg = any(m["is_seg_bsp"] for m in matched_hits)
    has_t1p = any((not m["is_seg_bsp"]) and ("1p" in m["types"]) for m in matched_hits)
    has_t1 = any((not m["is_seg_bsp"]) and ("1" in m["types"]) for m in matched_hits)

    matched_hits.sort(key=lambda m: (m["is_seg_bsp"], "1p" in m["types"], m["premium_over_pivot"]), reverse=True)
    best = matched_hits[0]

    if has_seg and has_t1p:
        formula_tag = "缠论:类一买+线段买点"
        tier_pts = 35.0
    elif has_seg:
        formula_tag = "缠论:线段买点"
        tier_pts = 32.0
    elif has_t1p:
        formula_tag = "缠论:类一买"
        tier_pts = 28.0
    else:
        formula_tag = "缠论:一买"
        tier_pts = 25.0

    ma20 = float(np.mean(c[i - 19 : i + 1]))
    dist_ma20 = float(c[i] / max(ma20, 1e-9) - 1.0)
    c_prev = np.roll(c, 1)
    c_prev[0] = c[0]
    tr14 = np.maximum(
        np.maximum(h[i - 13 : i + 1] - l[i - 13 : i + 1], np.abs(c_prev[i - 13 : i + 1] - h[i - 13 : i + 1])),
        np.abs(c_prev[i - 13 : i + 1] - l[i - 13 : i + 1]),
    )
    atr14 = float(np.mean(tr14))
    atr14_pct = float(atr14 / max(c[i], 1e-9))
    v15 = float(np.mean(v[i - 14 : i + 1]))
    v60 = float(np.mean(v[i - 59 : i + 1]))
    v_ratio = float(v15 / max(v60, 1e-9))
    candle_pos = float((c[i] - l[i]) / max(h[i] - l[i], 1e-6))
    pct_chg_1d = float(c[i] / max(c[i - 1], 1e-9) - 1.0)

    prem = best["premium_over_pivot"]
    fx_pts = 12.0 + max(0.0, min(13.0, (prem - 0.06) / 0.06 * 13.0))
    if prem > 0.18:
        fx_pts = max(10.0, fx_pts - (prem - 0.18) * 40.0)
    sec_pts = (10.0 if sector_is_bull else 0.0) + INDUSTRY_WINRATE_PRIOR.get(industry_name, 6.0)
    candle_pts = max(0.0, min(10.0, candle_pos * 10.0))
    atr_pts = max(0.0, min(10.0, (atr14_pct - 0.015) / 0.035 * 10.0)) if atr14_pct <= 0.075 else 6.0
    total_score = round(min(100.0, max(0.0, tier_pts + fx_pts + sec_pts + candle_pts + atr_pts)), 2)

    return {
        "hit": True,
        "trade_date": str(dates[i]),
        "close": round(float(c[i]), 4),
        "open": round(float(o[i]), 4),
        "high": round(float(h[i]), 4),
        "low": round(float(l[i]), 4),
        "pct_chg_1d": round(pct_chg_1d, 4),
        "dist_ma20": round(dist_ma20, 5),
        "v_ratio_15_60": round(v_ratio, 4),
        "candle_pos": round(candle_pos, 4),
        "atr14_pct": round(atr14_pct, 4),
        "formula_matched": formula_tag,
        "has_seg_bsp": has_seg,
        "has_t1p": has_t1p,
        "has_t1": has_t1,
        "pivot_date": best["pivot_date"],
        "pivot_low": round(best["pivot_low"], 4),
        "confirm_lag_bars": best["confirm_lag_bars"],
        "klc_gap": best["klc_gap"],
        "premium_over_pivot": round(prem, 4),
        "bsp_types": sorted(set(t for m in matched_hits for t in m["types"])),
        "total_score": total_score,
    }


class ChanProvider(MootdxProvider):
    """共用行情采集和缓存保护，只缩小缠论行业范围。"""
    def discover_universes(self):
        sectors, names = super().discover_universes()
        mapping = self._load_industry_map()
        allowed = resolve_allowed_industry_codes(self.cfg.chan_f6b.allowed_industries)
        names = {code: name for code, name in names.items() if mapping.get(code) in allowed}
        sectors = [sector for sector in sectors if sector["sector_code"] in allowed]
        if not names:
            raise RuntimeError("缠论行业白名单没有可用股票，停止本轮")
        return sectors, names


class ChanScanner:
    def __init__(self, cfg, provider=None):
        self.cfg = scanner_configs(cfg)[-1]
        self.provider = provider or ChanProvider(self.cfg)
        self._owns_provider = provider is None

    def close(self):
        if self._owns_provider:
            self.provider.close()

    def run_scan(self, now_dt=None, is_live_intraday=True, run_id=None):
        started = time.monotonic()
        now = now_dt or datetime.now()
        self.provider.deadline = started + self.cfg.scan.timeout_seconds
        benchmarks = self.provider.fetch_benchmarks()
        day = now.strftime("%Y-%m-%d")
        chan_gate_mode = getattr(self.cfg.chan_f6b, "market_gate_mode", "miniqmt_ma5")
        gate = evaluate_market_gate(
            benchmarks,
            mode=chan_gate_mode,
            enabled=bool(self.cfg.selection.enable_market_gate),
            expected_trade_date=day if is_live_intraday else None,
        )
        if not gate.latest_trade_date or (is_live_intraday and gate.latest_trade_date != day):
            raise RuntimeError("缠论基准行情缺失或不是当日数据，停止选股")
        sectors, names = self.provider.discover_universes()
        mapping, _ = self.provider.load_sector_stock_mappings(sectors)
        allowed = resolve_allowed_industry_codes(self.cfg.chan_f6b.allowed_industries)
        names = {code: name for code, name in names.items() if mapping.get(code) in allowed}
        if not names:
            raise RuntimeError("缠论没有可用的白名单股票")
        sector_frames = self.provider.fetch_sectors_daily_parallel(sectors)
        triggered = set()
        bullish = set()
        for code, bars in sector_frames.items():
            if not bars.empty and str(bars["date"].iloc[-1]) == gate.latest_trade_date:
                value = evaluate_pullback_signal(bars, now_dt=now, is_index=True)
                if value.get("valid"):
                    matched_ok, _ = match_formula_mode(value, self.cfg.scan.sector_formula_mode)
                    if matched_ok:
                        triggered.add(code)
                    if value.get("is_bull_trend"):
                        bullish.add(code)
        frames, stats = self.provider.fetch_stocks_daily_fast(
            names, gate.latest_trade_date, now, is_live_intraday)
        if not frames:
            raise RuntimeError("缠论未取得有效个股行情，停止本轮")
        candidates = []
        counts = {"total": len(frames), "invalid_or_stale": 0, "formula_miss": 0,
                  "limit_up": 0, "calculation_error": 0, "candidates": 0}
        miss_reasons = {}
        self.provider.progress("chan", 0, len(frames))
        logger.info("缠论开始选股: 行业=%s 股票=%s 历史根数=%s",
                    len(allowed), len(names), self.cfg.scan.kline_count)
        for index, (code, bars) in enumerate(frames.items(), 1):
            if code not in names:
                counts["invalid_or_stale"] += 1
                continue
            if time.monotonic() >= self.provider.deadline:
                raise TimeoutError("缠论选股达到时限，停止本轮")
            if (bars.empty or len(bars) < self.cfg.chan_f6b.minimum_bars
                    or str(bars["date"].iloc[-1]) != gate.latest_trade_date):
                counts["invalid_or_stale"] += 1
                continue
            industry = mapping[code]
            try:
                value = evaluate_chan_f6b_today(code, bars, self.cfg.chan_f6b,
                    TDX_56_INDUSTRIES[industry], industry in bullish)
            except (CChanException, ValueError, ArithmeticError, RuntimeError) as error:
                counts["calculation_error"] += 1
                logger.warning("缠论个股计算失败: 股票=%s 原因=%s", code, error)
                continue
            self.provider.progress("chan", index, len(frames))
            if value.get("hit") and value.get("trade_date") != gate.latest_trade_date:
                counts["invalid_or_stale"] += 1
                continue
            if not value["hit"]:
                counts["formula_miss"] += 1
                reason = value.get("reason", "unspecified")
                miss_reasons[reason] = miss_reasons.get(reason, 0) + 1
                continue
            if self.cfg.scan.skip_limit_up and is_limit_up_unbuyable(
                    code, value["close"], float(bars["close"].iloc[-2]),
                    value["open"], value["high"], ask1=None, name=names[code]):
                counts["limit_up"] += 1
                continue
            candidates.append(StockCandidate(
                pure_code=code, xt_code=normalize_xt_code(code), stock_name=names[code],
                trade_date=value["trade_date"], close=value["close"], pct_chg_1d=value["pct_chg_1d"],
                dist_ma20=value["dist_ma20"], surge_atr=0, surge_pct=value["premium_over_pivot"],
                v_ratio_15_60=value["v_ratio_15_60"], vol_shrink_ratio=0,
                candle_pos=value["candle_pos"], formula_matched=value["formula_matched"],
                industry_code=industry, industry_name=TDX_56_INDUSTRIES[industry],
                resonance_tier=1 if (industry in triggered) or (value["has_seg_bsp"] and value["has_t1p"]) else 2,
                total_score=value["total_score"], details=dict(value, strategy="chan_f6b",
                                                               precomputed_score=value["total_score"])))
        if counts["calculation_error"] and counts["calculation_error"] == len(frames):
            raise RuntimeError("缠论全部个股计算失败，保留错误并等待核对")
        if time.monotonic() >= self.provider.deadline:
            raise TimeoutError("缠论分析超时，本轮结果不参与买入")
        self.provider.progress("chan", len(frames), len(frames))
        counts["candidates"] = len(candidates)
        elapsed = round(time.monotonic() - started, 2)
        stats.update(strategy="chan_f6b", strategy_label="缠论", analysis=counts,
                     miss_reasons=miss_reasons, elapsed_seconds=elapsed)
        logger.info("缠论选股结束: 扫描=%s 候选=%s 无效或过期=%s 计算失败=%s",
                    len(frames), len(candidates), counts["invalid_or_stale"], counts["calculation_error"])
        return ScanReport(run_id or now.strftime("chan_%Y%m%d_%H%M%S"), now.isoformat(),
            datetime.now().isoformat(), elapsed, gate.latest_trade_date,
            gate, len(sector_frames), [], [], len(frames), candidates, stats)


class CombinedScanner:
    def __init__(self, cfg, scanners=None):
        self.cfg = cfg
        self.scanners = scanners or [MarketPullbackScanner(scanner_configs(cfg)[0]), ChanScanner(cfg)]

    def close(self):
        for scanner in self.scanners:
            scanner.close()

    def run_scan(self, now_dt=None, is_live_intraday=True, run_id=None):
        started = time.monotonic()
        with ThreadPoolExecutor(max_workers=len(self.scanners)) as pool:
            futures = [pool.submit(scanner.run_scan, now_dt=now_dt,
                       is_live_intraday=is_live_intraday, run_id=run_id) for scanner in self.scanners]
            first, second = [future.result() for future in futures]
        if first.trade_date != second.trade_date:
            raise RuntimeError("联合选股两种策略数据日期不一致")
        from .selector import score_stock_candidate
        policy = getattr(self.cfg.selection, "joint_gate_policy", "independent")
        gates = {'ma20_pullback': bool(first.market_gate.passed), 'chan_f6b': bool(second.market_gate.passed)}
        enable_gate = bool(getattr(self.cfg.selection, "enable_market_gate", True))
        if policy == "independent":
            first_cands = first.stock_candidates if (not enable_gate or gates["ma20_pullback"]) else []
            second_cands = second.stock_candidates if (not enable_gate or gates["chan_f6b"]) else []
        else:
            first_cands = first.stock_candidates
            second_cands = second.stock_candidates
        merged = {candidate.xt_code: candidate for candidate in first_cands}
        for candidate in second_cands:
            previous = merged.get(candidate.xt_code)
            if previous is not None:
                score = min(100, max(score_stock_candidate(previous), score_stock_candidate(candidate))
                            + self.cfg.chan_f6b.combined_bonus)
                candidate.details["precomputed_score"] = score
                candidate.details["combined_signals"] = [previous.formula_matched, candidate.formula_matched]
                candidate.formula_matched += "+" + previous.formula_matched
                candidate.resonance_tier, candidate.total_score = 1, score
            merged[candidate.xt_code] = candidate
        counts = {}
        for result in (first, second):
            for key, value in result.provider_stats.get("analysis", {}).items():
                counts[key] = counts.get(key, 0) + value
        counts["total"] = first.stocks_scanned + second.stocks_scanned
        first.stock_candidates = list(merged.values())
        first.stocks_scanned += second.stocks_scanned
        first.elapsed_seconds = round(time.monotonic() - started, 2)
        first.finished_at = datetime.now().isoformat()
        first.market_gate.passed = any(gates.values()) if policy == "independent" else all(gates.values())
        first.market_gate.details['strategy_gates'] = gates
        first.market_gate.details['joint_gate_policy'] = policy
        first.market_gate.details['blocked_strategies'] = [k for k, v in gates.items() if not v]
        first.provider_stats = {"strategy":"both", "strategy_label":strategy_label(self.cfg),
            "ma20_pullback":first.provider_stats, "chan_f6b":second.provider_stats, "analysis":counts}
        return first


def create_scanner(cfg):
    if cfg.scan.strategy_mode == "chan_f6b":
        return ChanScanner(cfg)
    if cfg.scan.strategy_mode == "both":
        return CombinedScanner(cfg)
    return MarketPullbackScanner(cfg)
