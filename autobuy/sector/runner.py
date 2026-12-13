"""复用自动买入进程的尾盘调度、选股、防重和审计流程。"""
from dataclasses import asdict
from datetime import datetime
import os

import config
import trade_calendar
from ..config import get_autobuy_logger
from ..pool import normalize_code
from .config import AppConfig, find_slot
from .selector import select_top_n_candidates
from .chan import create_scanner, strategy_label

logger = get_autobuy_logger("autobuy.sector")


class SectorAutoBuy:
    def __init__(self, web_cfg, store, client, cfg=None, scanner=None, clock=None, runtime=None):
        self.cfg = cfg or AppConfig()
        if getattr(web_cfg, "strategy", None) == "chan_f6b" and self.cfg.scan.strategy_mode != "chan_f6b":
            self.cfg = AppConfig(self.cfg.as_dict())
            self.cfg.scan.strategy_mode = "chan_f6b"
        self.simulation = bool(web_cfg.simulation_mode or self.cfg.autobuy.simulation_mode)
        self.store, self.client = store, client
        self.scanner = scanner
        self.runtime = runtime
        self.clock = clock or (runtime.clock if runtime is not None else datetime.now)
        self.store.init_sector_tables()
        self._seen = set()

    def tick(self, now=None):
        now = now or self.clock()
        slot = find_slot(now, self.cfg)
        key = (now.date(), slot)
        if slot is None or key in self._seen or not trade_calendar.is_trading_day(now):
            return None
        self._seen = {key}
        return self.run("daily-" + slot)

    def run(self, trigger, initial_state=None):
        now = self.clock()
        day = now.strftime("%Y-%m-%d")
        slot = find_slot(now, self.cfg)
        summary = {"strategy": "sector_pullback", "strategy_label": strategy_label(self.cfg),
                   "selection_mode": self.cfg.scan.strategy_mode, "last_run": now.isoformat(),
                   "trigger": trigger, "simulation_mode": self.simulation,
                   "candidates": 0, "checked": 0, "passed": 0, "bought": [], "rejected": [],
                   "selected_stocks": [], "status": "skipped_off_hours"}
        if slot is None or not trade_calendar.is_trading_day(now):
            return summary
        state = initial_state if initial_state is not None else self.client.get_sector_state()
        if state is None:
            summary["status"] = "query_failed"
            return summary
        account = state["account"]
        expected = os.environ.get("QMT_ACCOUNT_ID", "").strip()
        if expected and account != expected:
            summary["status"] = "account_mismatch"
            return summary
        settings = state["settings"]
        if settings.get("isMonitoring") is not True or settings.get("allowBuy") is not True:
            summary["status"] = "automatic_buy_disabled"
            return summary
        if not self.simulation and settings.get("simulationMode") is not False:
            summary["status"] = "target_mode_mismatch"
            return summary
        if not self.store.claim_sector_run(account, day, slot, self.simulation, retry=self.runtime is not None):
            summary["status"] = "duplicate_slot"
            return summary
        scanner = self.scanner or (create_scanner(self.cfg) if self.runtime is None else None)
        try:
            if self.runtime is not None:
                report = self.runtime.worker("scan", now=now, timeout=self.runtime.scan_budget())
            else:
                report = scanner.run_scan(now_dt=now, is_live_intraday=True)
            summary.update(candidates=len(report.stock_candidates), checked=report.stocks_scanned,
                           elapsed_seconds=report.elapsed_seconds, account=account,
                           provider_stats=report.provider_stats,
                           market_gate=asdict(report.market_gate),
                           sectors_scanned=report.sectors_scanned,
                           triggered_sectors=len(report.triggered_sectors),
                           bullish_sectors=len(report.bullish_sectors))
            if report.trade_date != day:
                summary["status"] = "stale_market_data"
                return summary
            if self.cfg.selection.enable_market_gate and not report.market_gate.passed:
                summary["status"] = "market_gate_blocked"
                summary["empty_reason"] = "market_gate_blocked"
                return summary
            recent = self.store.recent_sector_codes(
                account, day, self.cfg.autobuy.dedup_window_days)
            selected = select_top_n_candidates(
                report.stock_candidates, self.cfg, state["held"], state["pending"], recent)
            summary["selected_stocks"] = [
                {"code": c.xt_code, "name": c.stock_name, "score": c.total_score,
                 "industry": c.industry_name, "tier": c.resonance_tier}
                for c in selected.selected]
            summary["passed"] = len(selected.selected)
            summary["selection_skips"] = selected.skipped_counts
            if not report.stock_candidates:
                analysis = report.provider_stats.get("analysis", {})
                summary["empty_reason"] = ("invalid_market_data" if analysis.get("invalid_or_stale") == report.stocks_scanned and report.stocks_scanned
                                           else "no_eligible_signal" if analysis.get("invalid_or_stale", 0) or analysis.get("limit_up", 0)
                                           else "no_formula_match")
            elif not selected.selected:
                summary["empty_reason"] = "selection_filtered"
            for decision in selected.decisions:
                detail = asdict(decision)
                detail.update(account=account, strategy="sector_pullback", slot=slot)
                self.store.record_decision(
                    now.isoformat(), decision.xt_code, decision.decision == "selected", detail)
            summary["status"] = "completed"
            for cand in selected.selected:
                current = self.clock()
                if (current.date() != now.date() or find_slot(current, self.cfg) != slot
                        or not 0 <= (current - now).total_seconds() <= config.SECTOR_AUTOBUY_SIGNAL_MAX_AGE_SECONDS):
                    summary["status"] = "signal_expired"
                    break
                fresh = self.client.get_sector_state()
                if fresh is None or fresh["account"] != account:
                    summary["status"] = "query_failed"
                    break
                fresh_settings = fresh["settings"]
                if (fresh_settings.get("isMonitoring") is not True
                        or fresh_settings.get("allowBuy") is not True
                        or (not self.simulation and fresh_settings.get("simulationMode") is not False)):
                    summary["status"] = "automatic_buy_disabled"
                    break
                code = normalize_code(cand.xt_code)
                if code in fresh["held"] or code in fresh["pending"]:
                    continue
                limit = self.cfg.autobuy.max_total_positions
                if limit and len(fresh["held"] | fresh["pending"] | {
                        normalize_code(c) for c in summary["bought"]}) >= limit:
                    break
                if self.simulation:
                    status, result = "simulated", {"simulated": True}
                else:
                    if self.runtime is None:
                        self.store.record_sector_attempt(
                            account, code, day, slot, False, "unknown", {})
                    ok, http, result = self.client.buy_sector(cand.xt_code, now.isoformat(), account)
                    status = "submitted" if ok else ("unknown" if result.get("unknown") else "rejected")
                    result = dict(result, http_status=http)
                self.store.record_sector_attempt(
                    account, code, day, slot, self.simulation, status, result)
                if status in ("submitted", "simulated"):
                    summary["bought"].append(cand.xt_code)
                elif status == "rejected":
                    summary["rejected"].append(cand.xt_code)
                if status == "unknown":
                    summary["status"] = "submission_unknown"
                    break
            if selected.selected and not summary["bought"] and "empty_reason" not in summary:
                summary["empty_reason"] = ("submission_rejected" if summary["rejected"]
                                           and summary["status"] == "completed" else "no_executable_selection")
            return summary
        except Exception as exc:
            logger.exception("%s扫描或买入失败: %s", strategy_label(self.cfg), exc)
            summary["status"], summary["error"] = "failed", str(exc)
            return summary
        finally:
            self.store.finish_sector_run(account, day, slot, self.simulation, summary)
            if self.scanner is None and scanner is not None:
                scanner.close()
            if self.runtime is None:
                logger.info("%s结果: 状态=%s 入选=%s 结果列表=%s 模拟=%s 原因=%s",
                            strategy_label(self.cfg), summary["status"], summary["passed"], summary["bought"], self.simulation,
                            summary.get("empty_reason", "已有入选结果" if summary["bought"] else summary["status"]))
