"""
miniqmt_autobuy 独立进程入口与调度。

由 miniqmt.bat 菜单 [j] 启动。调度循环每 30s tick，支持两种触发模式:
  daily    — 命中 cfg.daily_times 的时刻 (当日去重)
  interval — 距上次触发 >= cfg.interval_minutes (仅交易时段)
  both     — 两者都启用

单轮流程: 拉候选池 → 大盘指数门禁 → 防重过滤 → 洗牌后惰性条件检查(记决策日志) → HTTP下单(复用web买入API) → 记买入历史。
下单后止盈止损由主程序 position_manager 自动接管。
"""
from __future__ import annotations

import argparse
import configparser
import json
import logging
import os
import random
import signal
import sys
import uuid
import threading
from datetime import date, datetime

import config
if __name__ == "__main__":
    os.environ["MINIQMT_LOG_FILE"] = os.environ.get(
        "MINIQMT_AUTOBUY_CORE_LOG_PATH", os.path.join(os.path.dirname(
            os.path.dirname(os.path.abspath(__file__))), "logs", "miniqmt_autobuy_core.log"))
    os.environ["MINIQMT_AUTOBUY_DEFER_LOG"] = "1"
    config.LOG_MAX_SIZE = config.AUTOBUY_LOG_MAX_BYTES
    config.LOG_BACKUP_COUNT = config.AUTOBUY_LOG_BACKUP_COUNT
import trade_calendar
from .config import DEFAULT_CFG_PATH, PROJECT_ROOT, get_autobuy_logger, load_config
from .pool import normalize_code, read_candidates
from .store import AutoBuyStore
from .client import WebClient
from .filter import BuyConditionFilter, MarketIndexFilter

logger = get_autobuy_logger("autobuy")

STATUS_FILE = os.path.join(PROJECT_ROOT, "data", ".autobuy_status.json")
TICK_SECONDS = 30


class AutoBuyApp:
    def __init__(self, cfg, runtime=None):
        self.cfg = cfg
        self.runtime = runtime
        self.stop_event = runtime.stop_event if runtime else threading.Event()
        self.store = runtime.store if runtime else AutoBuyStore()
        self.client = runtime.client if runtime else WebClient(cfg)

        self.sector = None
        if getattr(cfg, "strategy", "candidate_pool") in ("sector_pullback", "chan_f6b"):
            from .sector.runner import SectorAutoBuy
            self.sector = SectorAutoBuy(cfg, self.store, self.client,
                                        cfg=runtime.sector_cfg if runtime else None, runtime=runtime)
            return
        if runtime is not None:
            self.dm = None
            return

        # data_manager 用于取行情/历史/标的明细 (独立进程内自取，下单才走 HTTP)
        from data_manager import get_data_manager
        self.dm = get_data_manager()
        self.filter = BuyConditionFilter(cfg, self.dm)
        self.market_filter = MarketIndexFilter(
            self.dm, min_up_count=getattr(cfg, "min_index_ma5_up_count", 1)
        )

        # 调度状态
        self._fired_daily = set()        # 当日已触发的 (h, m)
        self._fired_daily_date = None
        self._last_interval_run = datetime.now()  # 启动后等一个间隔再触发 interval
        self._calendar_fallback_warned = None     # 交易日历降级告警的当日去重

    # ------------------------------------------------------------------
    # 单轮执行
    # ------------------------------------------------------------------
    def run_once(self, trigger: str) -> None:
        runtime = getattr(self, "runtime", None)
        if runtime is None:
            return self._run_candidate_once(trigger)
        state = runtime.prepare_buy(trigger)
        if state is None:
            return
        try:
            if self.sector is not None:
                result = self.sector.run(trigger, initial_state=state)
            else:
                result = self._candidate_worker_once(trigger)
            retry = result.get("status") in ("failed", "query_failed", "stale_market_data", "signal_expired")
            runtime.finish_buy(result, retry=retry)
        except Exception as exc:
            logger.warning("自动买入执行中断: %s", exc)
            runtime.finish_buy({"status": "failed", "error": str(exc)}, retry=True)

    def _candidate_worker_once(self, trigger):
        runtime = self.runtime
        result = runtime.worker("candidate_scan", timeout=runtime.scan_budget())
        status = dict(result)
        chosen = status.pop("chosen", [])
        decisions = status.pop("decisions", [])
        status.update(trigger=trigger, simulation_mode=self.cfg.simulation_mode,
                      strategy="candidate_pool", bought=[], rejected=[])
        for code, ok, reason in decisions:
            self.store.record_decision(runtime.clock().isoformat(), code, ok,
                                       dict(reason, account=runtime.account))
        for code in chosen:
            if runtime.stop_event.is_set() or runtime.scan_budget(reserve=False) <= 0:
                status["status"] = "signal_expired"
                break
            if self.cfg.simulation_mode:
                success, http, response = True, None, {"simulated": True}
            else:
                success, http, response = self.client.buy(code)
            self.store.record_buy(code, trigger, success, http, response,
                                  is_simulation=self.cfg.simulation_mode, account=runtime.account)
            if success:
                status["bought"].append(code)
            if response.get("unknown"):
                status["status"] = "submission_unknown"
                break
            if not success:
                status["rejected"].append(code)
        return status

    def _run_candidate_once(self, trigger: str) -> None:
        if getattr(self, "sector", None) is not None:
            status = self.sector.run(trigger)
            logger.info("%s执行状态=%s", status.get("strategy_label", "尾盘"), status["status"])
            self._write_status(status)
            return
        run_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        mode_tag = " [模拟运行]" if self.cfg.simulation_mode else ""
        logger.info(f"===== 触发自动买入 [{trigger}]{mode_tag} {run_time} =====")

        codes = read_candidates(self.cfg)
        status = {
            "last_run": run_time, "trigger": trigger,
            "simulation_mode": self.cfg.simulation_mode,
            "candidates": len(codes), "checked": 0, "passed": 0, "bought": [],
        }
        if not codes:
            logger.info("候选池为空，结束本轮")
            self._write_status(status)
            return

        market_ok, market_reason = self.market_filter.check()
        status["market_filter"] = market_reason
        if not market_ok:
            logger.info(f"大盘门禁未通过，本轮不买入: {market_reason.get('failed', market_reason)}")
            self._write_status(status)
            return
        idx = market_reason.get("passed_index")
        idx_detail = (market_reason.get("details") or {}).get(idx, {})
        if "ma5" in idx_detail:
            logger.info(
                f"大盘门禁通过: 指数 {idx} MA5 {idx_detail['ma5_prev']}→{idx_detail['ma5']} 向上"
            )
        else:
            logger.info(f"大盘门禁通过: 指数 {idx} MA5 向上")

        # 防重过滤前置: 先剔除已持仓/窗口内已买，避免对不可买标的做昂贵的条件检查
        eligible = self._dedup_filter(codes)
        if not eligible:
            logger.info("候选池经防重过滤后无可买标的，结束本轮")
            self._write_status(status)
            return

        # 洗牌 + 惰性条件检查: 收集到 max_buys_per_run 只通过即停。
        # 对均匀洗牌后的列表取"前 k 个通过项"，等价于在全部通过标的中均匀随机选 k 只，
        # 且无需检查整个候选池(可能数百只)。
        random.shuffle(eligible)
        need = self.cfg.max_buys_per_run
        use_score = getattr(self.cfg, "selection_mode", "random") == "score"
        scan_pool = (
            eligible[:max(1, int(getattr(self.cfg, "score_scan_limit", 50)))]
            if use_score
            else eligible
        )
        chosen = []
        scored_hits = []
        checked = 0
        failures = []  # (code, 原因) 供"本轮无标的通过"时给日志留样本
        for code in scan_pool:
            if not use_score and len(chosen) >= need:
                break
            checked += 1
            try:
                ok, reason = self.filter.check(code)
            except Exception as e:
                ok, reason = False, {"code": code, "failed": [f"检查异常: {e}"]}
                logger.error(f"{code} 条件检查异常: {e}")
            self.store.record_decision(run_time, code, ok, reason)
            if ok:
                sc = float(reason.get("score", 0.0))
                if use_score:
                    scored_hits.append((sc, code))
                    logger.info(f"  ✓ {code} 通过条件检查 (score={sc:.2f})")
                else:
                    chosen.append(code)
                    logger.info(f"  ✓ {code} 通过条件检查")
            else:
                failed = reason.get("failed") or []
                failures.append((code, "/".join(failed) or "未通过"))
                logger.debug(f"  ✗ {code} 未通过: {failed}")
        if use_score and scored_hits:
            scored_hits.sort(key=lambda item: (-item[0], item[1]))
            chosen = [code for _, code in scored_hits[:need]]
        status["checked"] = checked
        status["passed"] = len(scored_hits) if use_score else len(chosen)
        logger.info(
            f"惰性检查: 合格标的 {len(eligible)} 只，检查 {checked} 只，"
            f"命中 {len(chosen)}/{need} 只: {chosen}"
        )
        if not chosen:
            # 条件明细此前只有 DEBUG(文件日志记 INFO) + 落库 decision_log，
            # 排查"为什么不买"必须开 DEBUG 或查库；此处补一条带样本的 INFO。
            logger.info(
                f"检查完毕无标的通过条件，结束本轮(共检查 {checked} 只)"
                + (f"；示例 {self._failure_samples(failures)}" if failures else "")
            )
            self._write_status(status)
            return

        # 下单 (复用 web 买入 API; 模拟运行时跳过真实请求)
        simulated = self.cfg.simulation_mode
        for code in chosen:
            if simulated:
                success, http_status, result = True, None, {"simulated": True}
                logger.info(f"  [模拟] 应买入 {code}，未发送真实下单请求")
            else:
                success, http_status, result = self.client.buy(code)
            self.store.record_buy(
                code, trigger, success, http_status, result,
                amount=None, is_simulation=simulated,
            )
            if success:
                status["bought"].append(code)
                if not simulated:
                    logger.info(f"  下单成功: {code} (后续止盈止损交由主程序)")
            else:
                logger.warning(f"  下单失败: {code} -> {result}")

        self._write_status(status)

    @staticmethod
    def _failure_samples(failures: list, limit: int = 3) -> str:
        """把未通过原因压成简短样本，避免大候选池把日志刷爆。"""
        parts = [f"{code}: {why}" for code, why in failures[:limit]]
        if len(failures) > limit:
            parts.append(f"...另 {len(failures) - limit} 只")
        return "；".join(parts)

    def _dedup_filter(self, codes: list) -> list:
        """过滤掉已持仓 / 防重窗口内已买过的股票。"""
        cfg = self.cfg
        held = None
        if cfg.dedup_by_position:
            held = self.client.get_held_codes()
            if held is None:
                # 持仓查询失败：安全优先，跳过本轮买入，避免重复买入
                logger.warning("持仓查询失败，为避免重复买入，本轮不下单")
                return []
        recent = self.store.recently_bought_codes(cfg.dedup_window_days)

        eligible = []
        for code in codes:
            key = normalize_code(code)
            if held is not None and key in held:
                logger.info(f"  防重跳过 {code}: 已持仓")
                continue
            if key in recent:
                logger.info(f"  防重跳过 {code}: {cfg.dedup_window_days}日内已买过")
                continue
            eligible.append(code)
        return eligible

    # ------------------------------------------------------------------
    # 调度循环
    # ------------------------------------------------------------------
    def _non_trade_reason(self):
        """返回本轮不可交易的原因；None 表示可以交易。

        时段与节假日分开判定: 原实现只查 config.is_market_hours()(周一至周五 +
        09:30~15:00)，法定节假日会被当成交易日全天误触发。交易日历拿不到当日权威
        数据时按"可交易"处理并告警 —— 宁可多跑一轮完整筛选，也不能因为日历缺失漏买。
        """
        if not self.cfg.only_trade_time:
            return None
        if not config.is_market_hours():
            return "非交易时段"
        is_open_today, confident = trade_calendar.is_trading_day_confident(date.today())
        if not confident:
            self._warn_calendar_fallback()
            return None
        if not is_open_today:
            return "今日休市(交易日历)"
        return None

    def _warn_calendar_fallback(self) -> None:
        """交易日历降级为"周一至周五"时告警，每日一次。"""
        today = date.today()
        if self._calendar_fallback_warned == today:
            return
        self._calendar_fallback_warned = today
        logger.warning(
            "交易日历无当日权威数据，已退化为周一至周五口径"
            " —— 法定节假日可能被误判为交易日"
        )

    def _tick(self) -> None:
        if getattr(self, "sector", None) is not None:
            status = self.sector.tick()
            if status is not None:
                logger.info("%s执行状态=%s", status.get("strategy_label", "尾盘"), status["status"])
                self._write_status(status)
            return
        now = datetime.now()
        mode = self.cfg.mode

        # 重置当日 daily 去重
        if self._fired_daily_date != now.date():
            self._fired_daily.clear()
            self._fired_daily_date = now.date()

        # 每 tick 只判定一次，daily/interval 共用同一结论
        skip_reason = self._non_trade_reason()

        # daily 触发
        if mode in ("daily", "both"):
            for (h, m) in self.cfg.daily_times:
                if now.hour == h and now.minute == m and (h, m) not in self._fired_daily:
                    self._fired_daily.add((h, m))
                    if skip_reason:
                        logger.info(f"daily {h:02d}:{m:02d} 命中但{skip_reason}，跳过")
                    else:
                        self._safe_run(f"daily-{h:02d}:{m:02d}")

        # interval 触发: 仅在交易时段计时与触发。非交易时段完全静默，且不消费
        # 计时器，使开盘后能尽快触发首轮（而非从盘前的残留计时起算）。
        if mode in ("interval", "both") and skip_reason is None:
            elapsed = (now - self._last_interval_run).total_seconds()
            if elapsed >= self.cfg.interval_minutes * 60:
                self._last_interval_run = now
                self._safe_run(f"interval-{self.cfg.interval_minutes}m")

    def _safe_run(self, trigger: str) -> None:
        try:
            self.run_once(trigger)
        except Exception as e:
            logger.error(f"本轮执行异常 [{trigger}]: {e}", exc_info=True)

    def run_loop(self) -> None:
        if getattr(self, 'runtime', None) is not None:
            return self.runtime.serve(self.run_once)
        if self.cfg.simulation_mode:
            logger.info("⚠️  模拟运行模式: 不会发送真实买入请求，其余逻辑照常执行")
        logger.info(
            f"自动买入调度启动: mode={self.cfg.mode} "
            f"daily={self.cfg.daily_times} interval={self.cfg.interval_minutes}min "
            f"only_trade_time={self.cfg.only_trade_time}"
        )
        while not self.stop_event.is_set():
            try:
                self._tick()
            except Exception as e:
                logger.error(f"调度 tick 异常: {e}", exc_info=True)
            self.stop_event.wait(TICK_SECONDS)
        logger.info("调度循环已退出")

    def shutdown(self) -> None:
        self.stop_event.set()

    # ------------------------------------------------------------------
    def _write_status(self, status: dict) -> None:
        status["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            os.makedirs(os.path.dirname(STATUS_FILE), exist_ok=True)
            tmp = STATUS_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(status, f, ensure_ascii=False, indent=2)
            os.replace(tmp, STATUS_FILE)
        except OSError as e:
            logger.debug(f"写状态文件失败: {e}")

    def close(self) -> None:
        if getattr(self, 'runtime', None) is not None:
            return
        self.store.close()
        try:
            if os.path.exists(STATUS_FILE):
                os.remove(STATUS_FILE)
        except OSError:
            pass


def _log_startup_banner(cfg, sector_cfg=None) -> None:
    """记录本次启动的生效配置，复盘时不必再从 cfg 文件反推当时参数。"""
    logger.info(
        f"进程 PID={os.getpid()} 运行方式="
        f"{'模拟(不下单)' if cfg.simulation_mode else '实盘(会真实下单)'}"
    )
    if getattr(cfg, "strategy", "candidate_pool") in ("sector_pullback", "chan_f6b"):
        from .sector.chan import strategy_label
        from .sector.config import AppConfig
        logger.info("策略=%s 调度=%s 模拟=%s", strategy_label(sector_cfg or AppConfig()), cfg.daily_times, cfg.simulation_mode)
        return
    logger.info(
        f"候选池: {cfg.db_path} 表={','.join(cfg.tables)} "
        f"取运行日前 {cfg.latest_n_dates} 个交易日"
    )
    logger.info(
        f"调度: mode={cfg.mode} daily={cfg.daily_times} "
        f"interval={cfg.interval_minutes}min only_trade_time={cfg.only_trade_time}"
    )
    logger.info(
        f"风控: 单轮最多买 {cfg.max_buys_per_run} 只，"
        f"持仓防重={cfg.dedup_by_position}，历史防重窗口={cfg.dedup_window_days} 天"
    )


def _refresh_calendar_at_startup() -> None:
    """启动时无条件刷新交易日历缓存。

    进程可能连续运行数周，长假(国庆/春节)前必须拿到新日历；否则只剩
    config.is_market_hours() 的周一至周五口径，会把整个长假当成交易日，
    全天每 30 分钟空跑一轮完整筛选(2026-10-01 实测如此)。刷新失败只告警，
    不阻断启动。
    """
    result = trade_calendar.refresh()
    if result["degraded"]:
        logger.warning(
            "交易日历刷新失败，已退化为周一至周五口径(法定节假日会被误判为交易日): "
            f"覆盖 {result['start']} ~ {result['end']} 共 {result['count']} 天"
        )
    else:
        logger.info(
            f"交易日历已刷新: source={result['source']} "
            f"覆盖 {result['start']} ~ {result['end']} 共 {result['count']} 天"
        )


def main() -> int:
    parser = argparse.ArgumentParser(description="miniQMT 自动买入服务")
    parser.add_argument("--config", default=DEFAULT_CFG_PATH, help="配置文件路径")
    parser.add_argument("--once", action="store_true", help="立即执行一轮后退出(用于测试/手动触发)")
    parser.add_argument(
        "--simulate", action="store_true",
        help="模拟运行: 不发送真实买入请求，其余逻辑照常(覆盖配置 risk.simulation_mode)",
    )
    parser.add_argument("--strategy", choices=("candidate_pool", "sector_pullback", "chan_f6b"),
                        default=config.AUTOBUY_STRATEGY, help="无人值守任务：候选池 / 尾盘共振 / 缠论")
    parser.add_argument("--selection", choices=("ma20_pullback", "chan_f6b", "both"),
                        help="尾盘选股：板块共振 / 缠论 / 联合；不改变恢复配置")
    parser.add_argument("--prewarm", action="store_true", help="预热尾盘策略前复权历史缓存")
    parser.add_argument("--console", action="store_true", help="独立窗口显示实时信息，退出后保留结果")
    parser.add_argument("--resume-profile", action="store_true", help="按已保存的账号与模式恢复常驻服务")
    args = parser.parse_args()

    from .runtime import AutoBuyRuntime, JobCancelled
    from .locking import read_json
    sector_cfg = None
    try:
        if args.resume_profile:
            if not read_json(os.path.join(PROJECT_ROOT, "data", ".autobuy_control.json")).get("desired_running"):
                print("服务已被人工停止，不执行自动恢复")
                return 0
            from .config import AutoBuyConfig
            saved = read_json(os.path.join(PROJECT_ROOT, "data", ".autobuy_profile.json"))
            if not saved.get("account") or not saved.get("config"):
                raise ValueError("缺少已绑定账号的运行配置")
            cfg = AutoBuyConfig()
            for key, value in saved["config"].items():
                if key != "api_token":
                    setattr(cfg, key, value)
            cfg.daily_times = [tuple(value) for value in cfg.daily_times]
            credentials = configparser.ConfigParser(inline_comment_prefixes=(";", "#"))
            credentials.read(saved.get("config_path") or args.config, encoding="utf-8")
            cfg.api_token = credentials.get("web", "api_token", fallback="").strip() or os.environ.get("QMT_API_TOKEN", "")
            cfg.validate()
            if cfg.strategy in ("sector_pullback", "chan_f6b"):
                from .sector.config import AppConfig
                sector_cfg = AppConfig(saved["sector_settings"])
        else:
            cfg = load_config(args.config)
            cfg.strategy = args.strategy if args.strategy == "chan_f6b" else ("sector_pullback" if args.prewarm else args.strategy)
            if cfg.strategy in ("sector_pullback", "chan_f6b"):
                from .sector.config import AppConfig
                sector_cfg = AppConfig()
                if cfg.strategy == "chan_f6b" and args.selection not in (None, "chan_f6b"):
                    raise ValueError("缠论任务固定使用缠论；联合选股请使用尾盘任务")
                if cfg.strategy == "chan_f6b" or args.selection:
                    sector_cfg.scan.strategy_mode = "chan_f6b" if cfg.strategy == "chan_f6b" else args.selection
                    sector_cfg.validate()
                cfg.simulation_mode = sector_cfg.autobuy.simulation_mode
                cfg.mode = "daily"
                cfg.daily_times = [tuple(map(int, s.split(":"))) for s in sector_cfg.schedule.daily_times]
                cfg.max_buys_per_run = sector_cfg.selection.top_n
            if args.simulate:
                cfg.simulation_mode = True
            cfg.config_path = os.path.abspath(args.config)
    except (OSError, ValueError, KeyError, configparser.Error) as exc:
        print(f"加载自动买入配置失败: {exc}")
        return 1
    active_sector = sector_cfg
    if args.console and os.name == "nt":
        import ctypes
        from .sector.chan import strategy_label
        label = ((strategy_label(active_sector) + ("缓存预热" if args.prewarm else "自动买入"))
                 if active_sector is not None else "自动买入")
        ctypes.windll.kernel32.SetConsoleTitleW("miniQMT " + label + (" · 模拟" if cfg.simulation_mode else " · 实盘"))
    try:
        with AutoBuyRuntime(cfg, active_sector, manual=args.once or args.prewarm,
                            recovering=args.resume_profile) as runtime:
            _log_startup_banner(cfg, active_sector)
            logger.info("独立服务运行中；按 Ctrl+C 或控制台停止入口安全退出。状态心跳持续更新，日志按需输出。")
            if not args.resume_profile and not args.once and not args.prewarm:
                from .locking import write_json
                write_json(runtime.data_dir / ".autobuy_restarts.json", {"attempts": []})
            def handle_signal(signum, frame):
                logger.info("收到停止信号，停止新任务并保存状态")
                runtime.request_stop()
            for sig in (signal.SIGINT, getattr(signal, "SIGTERM", signal.SIGINT)):
                try:
                    signal.signal(sig, handle_signal)
                except (ValueError, OSError):
                    pass
            if args.prewarm:
                slot = "manual:" + uuid.uuid4().hex
                while not runtime.stop_event.is_set():
                    runtime.run_data_job("prewarm", slot)
                    row = runtime.store.get_job(runtime.key("prewarm", slot, runtime.clock()))
                    if not row or row["status"] != "retry_wait":
                        break
                    delay = max(0, (datetime.fromisoformat(row["next_retry_at"]) - runtime.clock()).total_seconds())
                    logger.warning("预热尚未完成，检查点已保留，%.0f 秒后自动续跑；Ctrl+C 可停止。", delay)
                    if runtime.stop_event.wait(delay):
                        break
                return 0 if runtime.cache_ready() else 1
            app = AutoBuyApp(cfg, runtime=runtime)
            try:
                if args.once:
                    app.run_once("manual-once")
                else:
                    app.run_loop()
            finally:
                app.close()
    except JobCancelled:
        print("人工停止已覆盖本次恢复请求")
        return 0
    except BlockingIOError:
        print("已有自动买入或预热任务运行，本次不重复启动")
        return 2
    except KeyboardInterrupt:
        return 0
    except Exception as exc:
        logger.exception("自动买入服务异常退出: %s", exc)
        return 1
    return 0

if __name__ == "__main__":
    exit_code = main()
    logging.shutdown()  # 结果窗口等待期间释放日志句柄，允许下一实例正常轮转。
    if ("--console" in sys.argv and "--resume-profile" not in sys.argv
            and sys.stdin is not None and sys.stdin.isatty()):
        try:
            input("\n运行已结束（退出码 %s），按回车关闭窗口……" % exit_code)
        except (EOFError, KeyboardInterrupt):
            pass
    raise SystemExit(exit_code)
