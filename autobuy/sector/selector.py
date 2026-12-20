"""按板块共振、评分及行业上限选取 Top-N。"""

from dataclasses import dataclass, field
from typing import Dict, List, Set

from .config import AppConfig
from .indicators import normalize_xt_code
from .scanner import StockCandidate

@dataclass
class DecisionRecord:
    xt_code: str
    stock_name: str
    industry_name: str
    resonance_tier: int
    total_score: float
    formula_matched: str
    decision: str
    reason: str
    details: Dict[str, object] = field(default_factory=dict)

@dataclass
class SelectionResult:
    selected: List[StockCandidate]
    decisions: List[DecisionRecord]
    effective_top_n: int
    skipped_counts: Dict[str, int]

def score_stock_candidate(cand: StockCandidate) -> float:
    if cand.details.get('strategy') == 'chan_f6b':
        import math
        score = float(cand.details['precomputed_score'])
        if not math.isfinite(score):
            raise ValueError('缠论候选分数必须是有限数值')
        return round(max(0, min(100, score)), 2)

    score = 0.0

    if cand.resonance_tier == 1:
        score += 35.0
    elif cand.resonance_tier == 2:
        score += 22.0

    if "strict" in cand.formula_matched:
        score += 10.0
    else:
        score += 5.0
    score += max(0.0, min(15.0, (cand.surge_atr - 4.0) * 3.75))

    act_pts = max(0.0, min(7.5, (cand.v_ratio_15_60 - 1.20) * 12.5))
    shk_pts = max(0.0, min(7.5, (0.70 - cand.vol_shrink_ratio) / 0.35 * 7.5))
    score += act_pts + shk_pts

    dist_penalty = abs(cand.dist_ma20 - 0.006) * 600.0
    score += max(0.0, 15.0 - dist_penalty)

    score += max(0.0, min(5.0, cand.candle_pos * 5.0))
    score += max(0.0, min(5.0, (cand.best_sector_rs20 + 0.02) * 50.0))

    return round(min(100.0, max(0.0, score)), 2)

def select_top_n_candidates(
    candidates: List[StockCandidate],
    cfg: AppConfig,
    held_codes: Set[str],
    pending_buy_codes: Set[str],
    recent_bought_codes: Set[str],
) -> SelectionResult:

    held_norm = {normalize_xt_code(c) for c in held_codes if c}
    pending_norm = {normalize_xt_code(c) for c in pending_buy_codes if c}
    recent_norm = {normalize_xt_code(c) for c in recent_bought_codes if c}

    top_n = max(1, int(cfg.selection.top_n))
    if cfg.autobuy.max_total_positions > 0:
        slots_left = max(0, int(cfg.autobuy.max_total_positions) - len(held_norm | pending_norm))
        effective_n = min(top_n, slots_left)
    else:
        effective_n = top_n

    scored: List[StockCandidate] = []
    for cand in candidates:
        cand.total_score = score_stock_candidate(cand)
        scored.append(cand)

    scope = cfg.selection.stock_pool_scope
    if scope == "all_stocks":
        scored.sort(key=lambda c: (-c.total_score, c.resonance_tier, c.xt_code))
    else:
        scored.sort(key=lambda c: (c.resonance_tier, -c.total_score, c.xt_code))

    selected: List[StockCandidate] = []
    decisions: List[DecisionRecord] = []
    skipped_counts: Dict[str, int] = {}
    sector_counter: Dict[str, int] = {}
    max_per_sec = int(cfg.selection.max_per_sector)
    min_score = float(getattr(cfg.selection, "min_total_score", 0.0) or 0.0)

    def _record_skip(c: StockCandidate, reason: str) -> None:
        skipped_counts[reason] = skipped_counts.get(reason, 0) + 1
        decisions.append(
            DecisionRecord(
                xt_code=c.xt_code,
                stock_name=c.stock_name,
                industry_name=c.industry_name,
                resonance_tier=c.resonance_tier,
                total_score=c.total_score,
                formula_matched=c.formula_matched,
                decision="skipped",
                reason=reason,
                details={
                    "dist_ma20": c.dist_ma20,
                    "surge_atr": c.surge_atr,
                    "v_ratio_15_60": c.v_ratio_15_60,
                    "vol_shrink_ratio": c.vol_shrink_ratio,
                    "triggered_sectors": c.matched_triggered_sectors,
                },
            )
        )

    for cand in scored:
        if scope == "strict_resonance_only" and cand.resonance_tier >= 3:
            _record_skip(cand, "no_sector_resonance")
            continue
        if min_score > 0.0 and cand.total_score < min_score:
            _record_skip(cand, f"below_min_score({min_score:g})")
            continue
        if cfg.autobuy.dedup_by_position and cand.xt_code in held_norm:
            _record_skip(cand, "already_held")
            continue
        if cfg.autobuy.dedup_by_pending_orders and cand.xt_code in pending_norm:
            _record_skip(cand, "pending_buy_order")
            continue
        if cand.xt_code in recent_norm:
            _record_skip(cand, "recent_buy_cooldown")
            continue
        if max_per_sec > 0 and not cand.industry_code:
            _record_skip(cand, "industry_unknown")
            continue
        if len(selected) >= effective_n:
            _record_skip(cand, f"exceeds_top_n({effective_n})")
            continue
        if max_per_sec > 0 and cand.industry_code:
            cur_sec_cnt = sector_counter.get(cand.industry_code, 0)
            if cur_sec_cnt >= max_per_sec:
                _record_skip(cand, f"sector_cap_reached({cand.industry_name}:{max_per_sec})")
                continue
            sector_counter[cand.industry_code] = cur_sec_cnt + 1

        selected.append(cand)
        decisions.append(
            DecisionRecord(
                xt_code=cand.xt_code,
                stock_name=cand.stock_name,
                industry_name=cand.industry_name,
                resonance_tier=cand.resonance_tier,
                total_score=cand.total_score,
                formula_matched=cand.formula_matched,
                decision="selected",
                reason=f"top_{len(selected)}_tier{cand.resonance_tier}",
                details={
                    "close": cand.close,
                    "dist_ma20": cand.dist_ma20,
                    "surge_atr": cand.surge_atr,
                    "v_ratio_15_60": cand.v_ratio_15_60,
                    "vol_shrink_ratio": cand.vol_shrink_ratio,
                    "triggered_sectors": cand.matched_triggered_sectors,
                    "bull_sectors": cand.matched_bull_sectors,
                },
            )
        )

    return SelectionResult(
        selected=selected,
        decisions=decisions,
        effective_top_n=effective_n,
        skipped_counts=skipped_counts,
    )
