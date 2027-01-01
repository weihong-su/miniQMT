"""板块与全市场扫描，保留原策略的共振分层。"""

from dataclasses import dataclass, field
from datetime import datetime
import logging
import time
from typing import Any, Dict, List, Optional, Set

import pandas as pd
import config

from .config import AppConfig
from .provider import MootdxProvider, TDX_56_INDUSTRIES
from .indicators import (
    evaluate_pullback_signal,
    is_limit_up_unbuyable,
    match_formula_mode,
    normalize_xt_code,
)

logger = logging.getLogger("autobuy.sector.scanner")

@dataclass
class MarketGateResult:
    passed: bool
    mode: str
    latest_trade_date: str
    details: Dict[str, Any] = field(default_factory=dict)

@dataclass
class SectorSignal:
    sector_code: str
    sector_name: str
    category: str
    is_standard56: bool
    trade_date: str
    close: float
    dist_ma20: float
    surge_atr: float
    surge_pct: float
    v_ratio_15_60: float
    vol_shrink_ratio: float
    rs20_csi: float
    formula_matched: str
    is_triggered: bool
    is_bull_trend: bool
    sector_score: float

@dataclass
class StockCandidate:
    pure_code: str
    xt_code: str
    stock_name: str
    trade_date: str
    close: float
    pct_chg_1d: float
    dist_ma20: float
    surge_atr: float
    surge_pct: float
    v_ratio_15_60: float
    vol_shrink_ratio: float
    candle_pos: float
    formula_matched: str
    industry_code: str
    industry_name: str
    matched_triggered_sectors: List[str] = field(default_factory=list)
    matched_bull_sectors: List[str] = field(default_factory=list)
    best_sector_rs20: float = 0.0
    resonance_tier: int = 3
    total_score: float = 0.0
    details: Dict[str, Any] = field(default_factory=dict)

@dataclass
class ScanReport:
    run_id: str
    started_at: str
    finished_at: str
    elapsed_seconds: float
    trade_date: str
    market_gate: MarketGateResult
    sectors_scanned: int
    triggered_sectors: List[SectorSignal]
    bullish_sectors: List[SectorSignal]
    stocks_scanned: int
    stock_candidates: List[StockCandidate]
    provider_stats: Dict[str, Any] = field(default_factory=dict)

def evaluate_market_gate(
    benchmarks: Dict[str, pd.DataFrame],
    mode: str = "miniqmt_ma5",
    enabled: bool = True,
    expected_trade_date: Optional[str] = None,
) -> MarketGateResult:

    latest_date = ""
    if "000001" in benchmarks and not benchmarks["000001"].empty:
        latest_date = str(benchmarks["000001"]["date"].iloc[-1])
    elif benchmarks:
        first_df = next(iter(benchmarks.values()))
        latest_date = str(first_df["date"].iloc[-1]) if not first_df.empty else ""

    target_date = expected_trade_date or latest_date
    data_issues = {}
    current = {}
    for symbol, frame in benchmarks.items():
        if frame is None or frame.empty or str(frame["date"].iloc[-1]) != target_date:
            data_issues[symbol] = "指数日期不匹配或缺失"
        else:
            current[symbol] = frame
    benchmarks = current
    required = ("000001",) if mode == "off" else ("000001", "399001", "399005") if mode == "miniqmt_ma5" else ("880008",) if mode == "allA_ma34" else ("000001", "399001", "399005", "880008")
    for symbol in required:
        if symbol not in benchmarks:
            data_issues.setdefault(symbol, "指数数据缺失")
    details: Dict[str, Any] = {"data_issues": data_issues}
    ma5_flags = {}
    for sym in ("000001", "399001", "399005"):
        df = benchmarks.get(sym)
        if df is not None and len(df) >= 7:
            ma5 = df["close"].rolling(5).mean()
            up = bool(ma5.iloc[-1] > ma5.iloc[-2])
            ma5_flags[sym] = {
                "close": round(float(df["close"].iloc[-1]), 2),
                "ma5_up": up,
            }
    miniqmt_ma5_ok = any(v["ma5_up"] for v in ma5_flags.values()) if ma5_flags else False
    details["miniqmt_ma5"] = ma5_flags

    allA_ok = False
    df_allA = benchmarks.get("880008")
    if df_allA is not None and len(df_allA) >= 36:
        ma34 = df_allA["close"].rolling(34).mean()
        c_now = float(df_allA["close"].iloc[-1])
        m34_now = float(ma34.iloc[-1])
        m34_prev = float(ma34.iloc[-2])
        within_ma34_tolerance = bool(c_now >= m34_now * config.SECTOR_AUTOBUY_ALLA_MA34_MIN_RATIO)
        allA_ok = bool(within_ma34_tolerance and (m34_now > m34_prev))
        details["allA_ma34"] = {
            "close": round(c_now, 2),
            "ma34": round(m34_now, 2),
            "ma34_up": bool(m34_now > m34_prev),
            "above_ma34": bool(c_now >= m34_now),
            "within_ma34_tolerance": within_ma34_tolerance,
            "min_price_ratio": config.SECTOR_AUTOBUY_ALLA_MA34_MIN_RATIO,
        }

    if not enabled or mode == "off":
        passed = True
        details["gate_disabled"] = True
    elif mode == "miniqmt_ma5":
        passed = miniqmt_ma5_ok
    elif mode == "allA_ma34":
        passed = allA_ok
    elif mode == "both":
        passed = miniqmt_ma5_ok and allA_ok
    else:
        passed = miniqmt_ma5_ok

    return MarketGateResult(passed=passed, mode=mode, latest_trade_date=latest_date, details=details)

def _score_sector(ev: Dict[str, Any], rs20_csi: float, matched: str) -> float:
    score = 0.0
    if matched == "strict+balanced":
        score += 30.0
    elif matched == "strict":
        score += 25.0
    elif matched == "balanced":
        score += 20.0
    elif ev.get("is_bull_trend"):
        score += 10.0

    score += max(0.0, min(20.0, (ev["surge_atr"] - 3.5) * 4.0))
    score += max(0.0, min(15.0, (ev["v_ratio_15_60"] - 1.0) * 20.0))
    score += max(0.0, min(15.0, (0.75 - ev["vol_shrink_ratio"]) * 35.0))
    score += max(0.0, 10.0 - abs(ev["dist_ma20"] - 0.006) * 400.0)
    score += max(0.0, min(10.0, (rs20_csi + 0.02) * 100.0))
    return round(min(100.0, score), 2)

class MarketPullbackScanner:


    def __init__(self, cfg: AppConfig, provider: Optional[MootdxProvider] = None):
        self.cfg = cfg
        self.provider = provider or MootdxProvider(cfg)
        self._owns_provider = provider is None

    def close(self) -> None:
        if self._owns_provider:
            self.provider.close()

    def run_scan(
        self,
        now_dt: Optional[datetime] = None,
        is_live_intraday: bool = True,
        run_id: Optional[str] = None,
    ) -> ScanReport:
        t0 = time.time()
        self.provider.deadline = time.monotonic() + self.cfg.scan.timeout_seconds
        now = now_dt or datetime.now()
        rid = run_id or now.strftime("scan_%Y%m%d_%H%M%S")
        started_str = now.strftime("%Y-%m-%d %H:%M:%S")

        benchmarks = self.provider.fetch_benchmarks()
        gate = evaluate_market_gate(
            benchmarks,
            mode=self.cfg.selection.market_gate_mode,
            enabled=self.cfg.selection.enable_market_gate,
            expected_trade_date=now.strftime("%Y-%m-%d") if is_live_intraday else None,
        )
        trade_date = gate.latest_trade_date
        if not trade_date or (is_live_intraday and trade_date != now.strftime("%Y-%m-%d")):
            raise RuntimeError("基准行情缺失或不是当日数据，停止尾盘扫描")

        csi_ret20 = 0.0
        df_csi = benchmarks.get("000300")
        if (df_csi is not None and len(df_csi) >= 22
                and str(df_csi["date"].iloc[-1]) == trade_date):
            csi_ret20 = float(df_csi["close"].iloc[-1] / df_csi["close"].iloc[-21] - 1.0)

        progress = getattr(self.provider, "progress", lambda *args: None)
        sectors_meta, stock_names = self.provider.discover_universes()
        if is_live_intraday and getattr(self.provider, "_universe_degraded", False) is True:
            raise RuntimeError("通达信板块范围不完整，历史股票列表不能替代盘中选股")
        progress("mappings", 0, 1)
        stock_to_ind, stock_to_concepts = self.provider.load_sector_stock_mappings(sectors_meta)
        progress("mappings", 1, 1)

        sector_dfs = self.provider.fetch_sectors_daily_parallel(sectors_meta)
        triggered_sectors: List[SectorSignal] = []
        bullish_sectors: List[SectorSignal] = []
        sector_by_code: Dict[str, SectorSignal] = {}

        for sm in sectors_meta:
            sc = sm["sector_code"]
            df_s = sector_dfs.get(sc)
            if df_s is None or df_s.empty:
                continue
            ev = evaluate_pullback_signal(
                df_s,
                now_dt=now,
                enable_intraday_volume_projection=self.cfg.scan.enable_intraday_volume_projection,
                is_index=True,
            )
            if not ev.get("valid") or ev.get("trade_date") != trade_date:
                continue
            matched_ok, matched_tag = match_formula_mode(ev, self.cfg.scan.sector_formula_mode)
            rs20 = float(ev["ret_20d"] - csi_ret20)
            s_score = _score_sector(ev, rs20, matched_tag)
            sig = SectorSignal(
                sector_code=sc,
                sector_name=sm["sector_name"],
                category=sm["category"],
                is_standard56=sm["is_standard56"],
                trade_date=ev["trade_date"],
                close=ev["close"],
                dist_ma20=ev["dist_ma20"],
                surge_atr=ev["surge_atr"],
                surge_pct=ev["surge_pct"],
                v_ratio_15_60=ev["v_ratio_15_60"],
                vol_shrink_ratio=ev["vol_shrink_ratio"],
                rs20_csi=round(rs20, 4),
                formula_matched=matched_tag,
                is_triggered=matched_ok,
                is_bull_trend=bool(ev["is_bull_trend"]),
                sector_score=s_score,
            )
            sector_by_code[sc] = sig
            if matched_ok:
                triggered_sectors.append(sig)
            if sig.is_bull_trend:
                bullish_sectors.append(sig)

        triggered_sectors.sort(key=lambda x: (x.is_standard56, x.sector_score), reverse=True)
        bullish_sectors.sort(key=lambda x: (x.is_standard56, x.sector_score), reverse=True)

        triggered_sec_codes: Set[str] = {s.sector_code for s in triggered_sectors}
        bull_sec_codes: Set[str] = {s.sector_code for s in bullish_sectors}

        stock_dfs, provider_stats = self.provider.fetch_stocks_daily_fast(
            stock_names=stock_names,
            latest_bench_date=trade_date,
            now_dt=now,
            is_live_intraday=is_live_intraday,
        )

        if time.monotonic() >= self.provider.deadline:
            raise TimeoutError("尾盘扫描超时，本轮结果不参与买入")
        if not stock_dfs:
            raise RuntimeError("未取得有效个股行情，停止尾盘扫描")
        candidates: List[StockCandidate] = []
        analysis = {"total": len(stock_dfs), "invalid_or_stale": 0, "formula_miss": 0, "limit_up": 0, "candidates": 0}
        provider_stats["invalid_samples"] = []
        progress("analysis", 0, len(stock_dfs))
        for index, (code, df_st) in enumerate(stock_dfs.items(), 1):
            if index % config.AUTOBUY_ANALYSIS_PROGRESS_STOCKS == 0:
                progress("analysis", index, len(stock_dfs))
            name = stock_names.get(code, "")
            ev = evaluate_pullback_signal(
                df_st,
                now_dt=now,
                enable_intraday_volume_projection=self.cfg.scan.enable_intraday_volume_projection,
                is_index=False,
            )
            if not ev.get("valid") or ev.get("trade_date") != trade_date:
                analysis["invalid_or_stale"] += 1
                if len(provider_stats["invalid_samples"]) < config.AUTOBUY_DIAGNOSTIC_SAMPLE_LIMIT:
                    provider_stats["invalid_samples"].append({"code": code, "reason": ev.get("reason"),
                        "trade_date": ev.get("trade_date")})
                continue
            ok, tag = match_formula_mode(ev, self.cfg.scan.stock_formula_mode)
            if not ok:
                analysis["formula_miss"] += 1
                continue

            if self.cfg.scan.skip_limit_up and len(df_st) >= 2:
                prev_c = float(df_st["close"].iloc[-2])
                if is_limit_up_unbuyable(code, ev["close"], prev_c, ev["open"], ev["high"], ask1=None, name=name):
                    analysis["limit_up"] += 1
                    continue

            ind_code = stock_to_ind.get(code, "")
            ind_name = TDX_56_INDUSTRIES.get(ind_code, "未分类")
            all_sec_codes: Set[str] = set(stock_to_concepts.get(code, set()))
            if ind_code:
                all_sec_codes.add(ind_code)

            hit_trig = sorted(all_sec_codes & triggered_sec_codes)
            hit_bull = sorted(all_sec_codes & bull_sec_codes)

            if hit_trig:
                tier = 1
            elif (ind_code in bull_sec_codes) or hit_bull:
                tier = 2
            else:
                tier = 3

            rel_secs = [sector_by_code[sc] for sc in (hit_trig or hit_bull or ([ind_code] if ind_code in sector_by_code else []))]
            best_rs20 = max((s.rs20_csi for s in rel_secs), default=0.0)

            candidates.append(
                StockCandidate(
                    pure_code=code,
                    xt_code=normalize_xt_code(code),
                    stock_name=name,
                    trade_date=ev["trade_date"],
                    close=ev["close"],
                    pct_chg_1d=ev["pct_chg_1d"],
                    dist_ma20=ev["dist_ma20"],
                    surge_atr=ev["surge_atr"],
                    surge_pct=ev["surge_pct"],
                    v_ratio_15_60=ev["v_ratio_15_60"],
                    vol_shrink_ratio=ev["vol_shrink_ratio"],
                    candle_pos=ev["candle_pos"],
                    formula_matched=tag,
                    industry_code=ind_code,
                    industry_name=ind_name,
                    matched_triggered_sectors=[
                        f"{sc}:{sector_by_code[sc].sector_name}" for sc in hit_trig[:5] if sc in sector_by_code
                    ],
                    matched_bull_sectors=[
                        f"{sc}:{sector_by_code[sc].sector_name}" for sc in hit_bull[:5] if sc in sector_by_code
                    ],
                    best_sector_rs20=round(best_rs20, 4),
                    resonance_tier=tier,
                    details=ev,
                )
            )

        analysis["candidates"] = len(candidates)
        provider_stats["analysis"] = analysis
        provider_stats["market_data_issues"] = gate.details.get("data_issues", {})
        if gate.details.get("data_issues"):
            logger.warning("大盘指数存在缺失或过期数据: %s，仅使用当日有效指数", gate.details["data_issues"])
        if analysis["invalid_or_stale"]:
            logger.warning("个股分析跳过无效或非当日行情 %s/%s；示例=%s",
                           analysis["invalid_or_stale"], len(stock_dfs), provider_stats["invalid_samples"])
        progress("analysis", len(stock_dfs), len(stock_dfs))
        if time.monotonic() >= self.provider.deadline:
            raise TimeoutError("尾盘分析超时，本轮结果不参与买入")
        elapsed = round(time.time() - t0, 2)
        provider_stats["elapsed_seconds"] = elapsed
        finished_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        logger.info(
            "Scan %s completed in %.2fs: gate=%s, triggered_sectors=%d, bullish_sectors=%d, stock_candidates=%d",
            rid, elapsed, gate.passed, len(triggered_sectors), len(bullish_sectors), len(candidates),
        )
        return ScanReport(
            run_id=rid,
            started_at=started_str,
            finished_at=finished_str,
            elapsed_seconds=elapsed,
            trade_date=trade_date,
            market_gate=gate,
            sectors_scanned=len(sector_dfs),
            triggered_sectors=triggered_sectors,
            bullish_sectors=bullish_sectors,
            stocks_scanned=len(stock_dfs),
            stock_candidates=candidates,
            provider_stats=provider_stats,
        )
