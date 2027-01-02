"""自动买入常驻服务：单实例、心跳、任务恢复及有限重试。"""
from datetime import datetime, timedelta
import hashlib
import json
import logging
import os
from pathlib import Path
import pickle
import shutil
import subprocess
import sys
import tempfile
import threading
import time

import config
import trade_calendar
from .locking import FileLock, process_token, read_json, write_json
from .pool import normalize_code
from .config import PHASE_LABELS, STATUS_LABELS, TASK_LABELS, DEPENDENCY_MESSAGES, canonical_source

logger = logging.getLogger("autobuy.runtime")
ROOT = Path(__file__).resolve().parents[1]


def completed_day(now):
    from .calendar_cache import bootstrap_calendar
    bootstrap_calendar(now)
    if (trade_calendar.is_trading_day(now)
            and now.strftime("%H:%M:%S") >= config.HISTORY_TODAY_DAILY_AVAILABLE_AFTER):
        return now.strftime("%Y-%m-%d")
    return trade_calendar.previous_trading_day(now).strftime("%Y-%m-%d")


def request_id(account, day, slot, source, code, simulation=False):
    digits = "".join(ch for ch in str(code) if ch.isdigit())
    payload = "|".join((account, day, slot, source, digits, str(bool(simulation))))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def cache_signature(cfg):
    scan = vars(cfg.scan)
    keys = ("kline_count", "allow_main_board", "allow_chinext", "allow_star", "allow_bse", "sector_universe")
    values = {key: scan[key] for key in keys}
    values.update(volume_multiplier=config.SECTOR_AUTOBUY_VOLUME_MULTIPLIER, adjustment="qfq")
    if cfg.scan.strategy_mode == "chan_f6b":
        from .sector.provider import T_PREFIX_TO_880
        values["chan_f6b"] = vars(cfg.chan_f6b).copy()
        values["industry_mapping"] = T_PREFIX_TO_880
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


class JobCancelled(RuntimeError):
    pass


class StatusWriteError(OSError):
    """状态快照暂不可写；保持服务存活并暂停新增任务。"""


class AutoBuyRuntime:
    def __init__(self, cfg, sector_cfg=None, root=None, clock=None, manual=False,
                 store=None, client=None, worker_command=None, recovering=False):
        self.root = Path(root or ROOT)
        self.data_dir = self.root / "data"
        self.status_path = self.data_dir / ".autobuy_status.json"
        self.control_path = self.data_dir / ".autobuy_control.json"
        self.profile_path = self.data_dir / ".autobuy_profile.json"
        self.prewarm_path = self.data_dir / ".autobuy_prewarm.json"
        self.cfg, self.sector_cfg = cfg, sector_cfg
        from .sector.chan import strategy_label
        self.strategy_label = strategy_label(sector_cfg) if sector_cfg is not None else "候选池"
        self.selection_mode = sector_cfg.scan.strategy_mode if sector_cfg is not None else "candidate_pool"
        self.clock = clock or datetime.now
        self.manual = manual
        self.recovering = recovering
        self.store, self.client = store, client
        self.worker_command = worker_command
        self.stop_event = threading.Event()
        self._heartbeat_stop = threading.Event()
        self._lock = threading.RLock()
        self._status_write_failed = False
        self._process = None
        self._worker_progress = None
        self._context = None
        self._last_idle_log = None
        self._last_idle_stamp = None
        self._last_progress_log = None
        self._last_progress_at = None
        self._progress_stamps = {}
        self._progress_stalled = False
        self._last_reconcile = 0.0
        self._next_interval = self.clock() + timedelta(minutes=cfg.interval_minutes)
        self.identity = hashlib.sha256(
            (cfg.base_url + "|" + canonical_source(cfg.strategy) + "|" + str(cfg.simulation_mode)).encode()).hexdigest()[:16]
        previous = read_json(self.profile_path)
        same = (previous.get("base_url") == cfg.base_url
                and canonical_source(previous.get("strategy")) == canonical_source(cfg.strategy)
                and previous.get("simulation_mode") == cfg.simulation_mode)
        self.account = previous.get("account", "") if same else ""
        expected = os.environ.get("QMT_ACCOUNT_ID", "").strip()
        if expected and self.account and expected != self.account:
            raise ValueError("环境目标账号与已保存账号不一致，拒绝恢复")
        if expected:
            self.account = expected
        self.state = {"pid": os.getpid(), "process_token": process_token(os.getpid()),
                      "control_protocol": 1, "manual": self.manual, "base_url": cfg.base_url,
                      "strategy": cfg.strategy, "strategy_label": self.strategy_label,
                      "selection_mode": self.selection_mode,
                      "simulation_mode": cfg.simulation_mode, "account": self.account,
                      "phase": "starting", "status": "starting", "last_run": None,
                      "bought": [], "submitted": [], "simulated": [], "rejected": [], "confirmed": [],
                      "heartbeat_at": None, "last_progress_at": None,
                      "cache": {}, "dependency": "manual" if self.manual else "unverified"}
        self.instance_lock = FileLock(self.data_dir / ".autobuy.lock")
        self._entered = False

    def __enter__(self):
        self.instance_lock.acquire()
        try:
            previous = read_json(self.status_path)
            if (not self.manual and self.account and previous.get("account") == self.account
                    and previous.get("base_url") == self.cfg.base_url
                    and canonical_source(previous.get("strategy")) == canonical_source(self.cfg.strategy)
                    and previous.get("simulation_mode") == self.cfg.simulation_mode):
                for key in ("last_buy_result", "last_buy_at"):
                    if key in previous:
                        self.state[key] = previous[key]
            if self.recovering and not read_json(self.control_path).get("desired_running"):
                raise JobCancelled("人工停止已覆盖本次恢复请求")
            self.ensure_disk()
            from .store import AutoBuyStore
            from .client import WebClient
            self.store = self.store or AutoBuyStore(str(self.data_dir / "autobuy.db"))
            self.store.init_runtime_tables()
            self.store.recover_running_jobs(self.clock().isoformat())
            self.client = self.client or WebClient(self.cfg)
            self.client.runtime = self
            self.client.stop_event = self.stop_event
            self._entered = True
            (self.data_dir / ".autobuy.pid").write_text(str(os.getpid()), encoding="ascii")
            if not self.manual:
                self.save_profile()
                if not self.recovering:
                    write_json(self.control_path, {"desired_running": True})
            self.publish(phase="waiting", status="ready")
            self._heartbeat = threading.Thread(target=self._heartbeat_loop,
                                               name="autobuy-heartbeat", daemon=True)
            self._heartbeat.start()
            self.cache_ready()
            if not self.manual:
                self.refresh_health()
            self.publish(next_task=self.next_task(self.clock()))
            return self
        except BaseException:
            self.instance_lock.release()
            raise

    def save_profile(self):
        values = {key: value for key, value in vars(self.cfg).items() if key != "api_token"}
        profile = {"base_url": self.cfg.base_url, "strategy": self.cfg.strategy,
                   "simulation_mode": self.cfg.simulation_mode, "account": self.account,
                   "config": values, "config_path": getattr(self.cfg, "config_path", ""),
                   "updated_at": self.clock().isoformat()}
        if self.sector_cfg is not None:
            profile["sector_settings"] = self.sector_cfg.as_dict()
        fingerprint = {"config": profile["config"], "sector_settings": profile.get("sector_settings")}
        profile["config_version"] = hashlib.sha256(json.dumps(fingerprint, sort_keys=True).encode()).hexdigest()[:12]
        write_json(self.profile_path, profile)

    def refresh_health(self):
        """盘前也展示接口、账号与缓存状态，不放宽实际交易前的校验。"""
        backend = self.client.get_backend_status()
        dependency = "query_failed"
        if isinstance(backend, dict):
            capabilities = backend.get("capabilities") or {}
            account = backend.get("account") or {}
            if (not isinstance(capabilities, dict)
                    or capabilities.get("autobuy_protocol") != config.AUTOBUY_PROTOCOL_VERSION):
                dependency = "backend_incompatible"
            elif not isinstance(account, dict) or not account.get("id") or account["id"] == "--":
                dependency = "query_failed"
            elif self.account and str(account["id"]) != self.account:
                dependency = "account_mismatch"
            else:
                if not self.account:
                    with self._lock:
                        self.account = str(account["id"])
                    self.save_profile()
                dependency = "ready" if account.get("dataStatus", "fresh") == "fresh" else "account_stale"
        self.cache_ready()
        self.publish(dependency=dependency, dependency_message=DEPENDENCY_MESSAGES[dependency])

    def log_progress(self, progress):
        labels = {"universe": "股票列表", "stocks": "个股补采", "sectors": "板块日线",
                  "benchmarks": "指数行情", "quotes": "实时行情", "analysis": "公式分析",
                  "mappings": "行业映射", "candidate_scan": "候选池检查", "chan": "缠论计算"}
        stamp = (progress.get("phase"), progress.get("completed"), progress.get("total"),
                 progress.get("strategy"))
        now = time.monotonic()
        with self._lock:
            key = (stamp[0], stamp[3])
            previous = self._progress_stamps.get(key)
            if stamp == previous:
                return False
            # 按策略和行情阶段识别首次进度，避免两路交替时绕过节流。
            phase_changed = previous is None
            self._progress_stamps[key] = stamp
            self._last_progress_at = now
            if self._progress_stalled:
                logger.info("行情进度已恢复: %s", labels.get(stamp[0], stamp[0]))
                self._progress_stalled = False
            complete = isinstance(stamp[1], (int, float)) and stamp[1] == stamp[2]
            if (not phase_changed and not complete and self._last_progress_log is not None
                    and now - self._last_progress_log < config.AUTOBUY_PROGRESS_LOG_SECONDS):
                return False
            self._last_progress_log = now
        logger.info("行情进度: %s%s %s/%s", (stamp[3] + "；") if stamp[3] else "",
                    labels.get(stamp[0], stamp[0] or "行情"), stamp[1], stamp[2])
        return True

    def log_heartbeat(self):
        now = time.monotonic()
        with self._lock:
            busy = self._process is not None
            if busy:
                if (self._last_progress_at is not None and not self._progress_stalled
                        and now - self._last_progress_at >= config.AUTOBUY_STALL_WARNING_SECONDS):
                    self._progress_stalled = True
                    logger.warning("行情任务暂无新进展，继续等待至任务截止时间；超时将回收并保留检查点")
                return False
            cache = self.state.get("cache", {})
            dependency = self.state.get("dependency")
            stamp = (self.state.get("next_task", "计算中"), cache.get("asof", "未准备"),
                     bool(cache.get("ready")), dependency)
            if (stamp == self._last_idle_stamp and self._last_idle_log is not None
                    and now - self._last_idle_log < config.AUTOBUY_IDLE_LOG_SECONDS):
                return False
            self._last_idle_log = now
            self._last_idle_stamp = stamp
            issue = DEPENDENCY_MESSAGES.get(dependency, dependency)
            level = logging.INFO if dependency in ("ready", "manual", "unverified") else logging.WARNING
            logger.log(level, "%s服务等待: 下次=%s；缓存=%s %s；交易接口=%s",
                       self.strategy_label, self.state.get("next_task", "计算中"), cache.get("asof", "未准备"),
                       "就绪" if cache.get("ready") else "未就绪",
                       "正常" if dependency == "ready" else issue)
        return True

    def stop_requested(self):
        control = read_json(self.control_path)
        return ((not self.manual and control.get("desired_running") is False)
                or (control.get("stop_pid") == self.state["pid"]
                    and control.get("stop_token") == self.state["process_token"]))

    def ensure_disk(self):
        self.data_dir.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(str(self.data_dir)).free < config.AUTOBUY_DISK_MIN_FREE_BYTES:
            raise OSError("磁盘可用空间低于自动买入安全水位，停止新增任务")

    def publish(self, **values):
        with self._lock:
            previous_phase = self.state.get("phase")
            previous_dependency = self.state.get("dependency")
            if "phase" in values and values["phase"] != previous_phase:
                self.state["last_progress_at"] = self.clock().isoformat()
            self.state.update(values)
            self.state["updated_at"] = self.clock().isoformat()
            self.state["heartbeat_at"] = self.clock().isoformat()
            self.state["account"] = self.account
            try:
                write_json(self.status_path, self.state)
            except OSError as exc:
                if not self._status_write_failed:
                    logger.error("状态文件写入失败，暂停新增任务并等待重试: %s", exc)
                self._status_write_failed = True
                raise StatusWriteError(str(exc)) from exc
            if self._status_write_failed:
                logger.info("状态文件写入已恢复，继续调度并保留防重记录")
                self._status_write_failed = False
            dependency = self.state.get("dependency")
            if dependency != previous_dependency:
                message = DEPENDENCY_MESSAGES.get(dependency, dependency)
                if dependency == "ready":
                    logger.info("接口已恢复并完成账号检查" if previous_dependency not in ("unverified", None)
                                else "接口与账号检查通过")
                elif dependency not in ("manual", "unverified"):
                    logger.warning("接口检查异常: %s；暂停新增交易，稍后自动复查", message)
            if self.state.get("phase") != previous_phase:
                logger.log(logging.DEBUG if self.state["phase"] == "waiting" else logging.INFO,
                           "运行阶段: %s", PHASE_LABELS.get(self.state["phase"], self.state["phase"]))

    def _heartbeat_loop(self):
        last_heartbeat = 0.0
        last_progress = None
        while not self._heartbeat_stop.wait(min(config.AUTOBUY_POLL_SECONDS, config.AUTOBUY_HEARTBEAT_SECONDS)):
            try:
                if self.stop_requested():
                    self.request_stop()
                progress_path = self._worker_progress
                if progress_path:
                    progress = read_json(progress_path)
                    if progress:
                        with self._lock:
                            self.state["progress"] = progress
                            self.state["last_progress_at"] = progress.get("updated_at")
                        stamp = (progress.get("phase"), progress.get("completed"), progress.get("total"),
                                 progress.get("strategy"))
                        if stamp != last_progress:
                            self.log_progress(progress)
                            last_progress = stamp
                if time.monotonic() - last_heartbeat >= config.AUTOBUY_HEARTBEAT_SECONDS:
                    self.publish()
                    self.log_heartbeat()
                    last_heartbeat = time.monotonic()
            except StatusWriteError:
                # 调度及提交前仍须成功发布状态；心跳继续尝试恢复。
                continue
            except OSError as exc:
                logger.error("心跳写入失败，停止新增交易: %s", exc)
                self.request_stop()

    def request_stop(self):
        self.stop_event.set()

    def report_worker_issues(self, path, seen, final=False):
        diagnostic = read_json(path)
        if not isinstance(diagnostic, dict):
            return
        issues = diagnostic.get("issues", [])
        if not isinstance(issues, list):
            return
        for row in issues[:config.AUTOBUY_WORKER_ISSUE_LIMIT]:
            if not isinstance(row, dict):
                continue
            message = str(row.get("message", ""))[:config.AUTOBUY_WORKER_ISSUE_MAX_CHARS]
            key = (row.get("level"), message)
            count = row.get("count", 1)
            if key not in seen or (final and seen[key] != count):
                logger.log(logging.ERROR if row.get("level") in ("ERROR", "CRITICAL") else logging.WARNING,
                           "行情任务提示: %s（累计 %s 次）", message, count)
                seen[key] = count
        omitted = diagnostic.get("omitted_count", 0)
        if omitted and (None not in seen or (final and seen[None] != omitted)):
            logger.warning("行情任务另有 %s 条不同提示，已限制明细数量；请检查数据完整性", omitted)
            seen[None] = omitted
        if issues:
            with self._lock:
                self.state["worker_issues"] = issues[:config.AUTOBUY_WORKER_ISSUE_LIMIT]

    def worker_failure_detail(self, directory, returncode):
        detail = read_json(directory / "error.json")
        message = detail.get("error") if isinstance(detail, dict) else None
        if not message:
            try:
                with (directory / "stdout.log").open("rb") as stream:
                    stream.seek(0, os.SEEK_END)
                    stream.seek(max(0, stream.tell() - config.AUTOBUY_WORKER_ERROR_TAIL_BYTES))
                    message = stream.read().decode("utf-8", errors="replace").strip()
            except OSError:
                message = ""
        message = str(message or "未提供错误详情")
        secrets = [self.cfg.api_token] + [value for key, value in os.environ.items() if
            any(word in key.upper() for word in ("TOKEN", "PASSWORD", "SECRET", "CREDENTIAL"))]
        for secret in secrets:
            if secret:
                message = message.replace(secret, "***")
        return "行情子进程退出码 %s: %s" % (returncode, message[-config.AUTOBUY_WORKER_ISSUE_MAX_CHARS:])

    def _worker_environment(self, kind):
        """只把历史服务读取凭证交给选股进程，集中模式不传上游 Token。"""
        env = {key: value for key, value in os.environ.items()
               if not any(word in key.upper() for word in ("TOKEN", "PASSWORD", "SECRET", "CREDENTIAL", "API_KEY"))}
        env.pop("QMT_ACCOUNT_ID", None)
        if config.AUTOBUY_HISTORY_URL:
            from .market_recovery import access_key
            env.update(AUTOBUY_HISTORY_URL=config.AUTOBUY_HISTORY_URL,
                       AUTOBUY_HISTORY_API_KEY=access_key())
        elif kind in ("calendar", "candidate_scan") and config.TUSHARE_TOKEN:
            env["TUSHARE_TOKEN"] = config.TUSHARE_TOKEN
        env.update(ENABLE_XTQUANT_MANAGER="false", ENABLE_QMT_IPC_FALLBACK="false",
                   ENABLE_QMT_RPC_FALLBACK="false")
        return env

    def worker(self, kind, now=None, timeout=None):
        """仅行情和维护准备进入可回收子进程，交易始终由服务主进程提交。"""
        if self.stop_event.is_set():
            raise JobCancelled("服务正在停止")
        self.ensure_disk()
        now = now or self.clock()
        if timeout is None:
            timeout = (config.AUTOBUY_PREWARM_TIMEOUT_SECONDS if kind == "prewarm" else
                       self.sector_cfg.scan.timeout_seconds if self.sector_cfg else
                       config.AUTOBUY_WORKER_TIMEOUT_SECONDS)
        if timeout <= 0:
            raise TimeoutError("行情任务已超过执行期限")
        directory = Path(tempfile.mkdtemp(prefix="miniqmt-autobuy-job-"))
        issue_seen = {}
        with self._lock:
            self._last_progress_log = None
            self._progress_stamps.clear()
            self._last_progress_at = time.monotonic()
            self._progress_stalled = False
        self.publish(progress={}, worker_issues=[], active_task_kind=kind, status="running")
        try:
            payload = {"kind": kind, "now": now.isoformat(),
                       "result": str(directory / "result.pkl"),
                       "issues": str(directory / "issues.json"),
                       "progress": str(directory / "progress.json"),
                       "timeout_seconds": timeout}
            if kind == "candidate_scan":
                payload["config"] = {key: value for key, value in vars(self.cfg).items() if key != "api_token"}
                state = getattr(self, "latest_state", {})
                excluded = set(state.get("pending", set()))
                if self.cfg.dedup_by_position:
                    excluded.update(state.get("held", set()))
                excluded.update(self.store.recently_bought_codes(self.cfg.dedup_window_days, account=self.account))
                excluded.update(self.store.recent_sector_codes(self.account, now.strftime("%Y-%m-%d"), self.cfg.dedup_window_days))
                payload["excluded"] = sorted(excluded)
                payload["market_db"] = str(self.data_dir / "autobuy_market.db")
            if self.sector_cfg is not None:
                payload["settings"] = self.sector_cfg.as_dict()
            write_json(directory / "request.json", payload)
            env = self._worker_environment(kind)
            env.update(MINIQMT_DISABLE_DOTENV="1", ENABLE_SIMULATION_MODE="true", PYTHONUTF8="1",
                       MINIQMT_LOG_FILE=str(directory / "core.log"),
                       MINIQMT_AUTOBUY_LOG_PATH=str(directory / "worker.log"))
            command = (list(self.worker_command) + [str(directory / "request.json")] if self.worker_command else [
                sys.executable, "-B", "-m", "autobuy.worker", str(directory / "request.json")])
            self.publish(phase={"prewarm": "prewarming", "scan": "scanning",
                                "calendar": "calendar_refresh"}.get(kind, kind),
                         deadline_at=(self.clock() + timedelta(seconds=timeout +
                             config.AUTOBUY_WORKER_GRACE_SECONDS)).isoformat())
            self._worker_progress = directory / "progress.json"
            with (directory / "stdout.log").open("wb") as output:
                process = subprocess.Popen(command, cwd=str(self.root), env=env,
                    stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                with self._lock:
                    self._process = process
                self.publish(worker_pid=process.pid, worker_token=process_token(process.pid))
                deadline = time.monotonic() + timeout
                while process.poll() is None:
                    self.report_worker_issues(directory / "issues.json", issue_seen)
                    if self.stop_event.wait(config.AUTOBUY_WORKER_POLL_SECONDS):
                        raise JobCancelled("已取消行情任务")
                    if time.monotonic() >= deadline:
                        progress = read_json(directory / "progress.json")
                        raise TimeoutError("行情任务超过硬超时，已停止子进程；策略=%s，阶段=%s，进度=%s/%s，预算=%.1fs" % (
                            progress.get("strategy", self.strategy_label), progress.get("phase", "启动"),
                            progress.get("completed", 0), progress.get("total", 0), timeout))
                if process.returncode != 0:
                    raise RuntimeError(self.worker_failure_detail(directory, process.returncode))
            with (directory / "result.pkl").open("rb") as stream:
                result = pickle.load(stream)
            self.report_worker_issues(directory / "issues.json", issue_seen, final=True)
            issues = read_json(directory / "issues.json").get("issues", [])
            if issues:
                if isinstance(result, dict):
                    result["worker_issues"] = issues
                elif hasattr(result, "provider_stats"):
                    result.provider_stats["worker_issues"] = issues
            progress = read_json(directory / "progress.json")
            if isinstance(progress, dict) and progress:
                self.publish(progress=progress, last_progress_at=progress.get("updated_at"))
                self.log_progress(progress)
            return result
        finally:
            with self._lock:
                process, self._process = self._process, None
            if process is not None and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=config.AUTOBUY_WORKER_GRACE_SECONDS)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=config.AUTOBUY_WORKER_GRACE_SECONDS)
            self.report_worker_issues(directory / "issues.json", issue_seen, final=True)
            self._worker_progress = None
            self.publish(worker_pid=None, worker_token=None, deadline_at=None)
            # 临时目录由本调用创建，删除前验证解析路径仍属于系统临时目录。
            directory.resolve().relative_to(Path(tempfile.gettempdir()).resolve())
            for delay in (*config.AUTOBUY_ATOMIC_RETRY_SECONDS, None):
                try:
                    shutil.rmtree(str(directory))
                    break
                except PermissionError:
                    if delay is None:
                        logger.warning("工作目录仍被短暂占用，保留原任务结果并等待系统释放: %s", directory)
                        break
                    time.sleep(delay)

    def _cache_state(self, cfg, now):
        path = Path(cfg.scan.history_cache_path)
        meta = read_json(str(path) + ".meta.json")
        meta = meta if isinstance(meta, dict) else {}
        expected = completed_day(now or self.clock())
        valid = False
        if not path.exists() or not meta:
            reason = "尚无完整缓存，等待预热；已有检查点可继续"
        elif (meta.get("schema_version") != config.AUTOBUY_CACHE_SCHEMA_VERSION
              or meta.get("volume_unit") != "shares"
              or meta.get("data_signature") != cache_signature(cfg)):
            reason = "缓存版本或参数口径不一致，需要重新预热"
        elif not meta.get("ready"):
            reason = "检查点尚未补齐"
        elif meta.get("asof") != expected:
            reason = "缓存日期已过期，等待补齐"
        else:
            try:
                valid = hashlib.sha256(path.read_bytes()).hexdigest() == meta.get("sha256")
                reason = "校验通过" if valid else "缓存校验失败，等待重新预热"
            except OSError:
                reason = "缓存文件暂不可读"
        return dict(meta, ready=valid, reason=reason, expected_asof=expected)

    def cache_ready(self, now=None):
        if self.sector_cfg is None:
            return True
        from .sector.chan import scanner_configs, strategy_label
        parts = {strategy_label(cfg): self._cache_state(cfg, now)
                 for cfg in scanner_configs(self.sector_cfg)}
        selected = list(parts.values())
        cache = dict(selected[0])
        if len(selected) > 1:
            cache.update(parts=parts, ready=all(part["ready"] for part in selected),
                reason="；".join(name + ": " + part["reason"] for name, part in parts.items()),
                ready_stocks=sum(part.get("ready_stocks",0) for part in selected),
                eligible=sum(part.get("eligible",0) for part in selected),
                insufficient_history=sum(part.get("insufficient_history",0) for part in selected),
                missing_stocks=sum(part.get("missing_stocks",0) for part in selected))
            cache['coverage'] = cache['ready_stocks'] / max(1, cache['eligible'] - cache['insufficient_history'])
        with self._lock:
            self.state["cache"] = cache
        return cache["ready"]

    def data_signature(self):
        return cache_signature(self.sector_cfg)

    def key(self, kind, slot, now):
        day = slot if kind == "calendar" else now.strftime("%Y-%m-%d")
        return "|".join((self.identity, kind, day, slot))

    def _finish(self, key, result, retry=False):
        now = self.clock()
        row = self.store.get_job(key)
        next_retry = None
        state = result.get("status", "completed")
        if retry and row and row["attempts"] <= config.AUTOBUY_MAX_RETRIES:
            delay = config.AUTOBUY_RETRY_SECONDS[min(row["attempts"] - 1,
                                                   len(config.AUTOBUY_RETRY_SECONDS) - 1)]
            next_retry = (now + timedelta(seconds=delay)).isoformat()
            state = "retry_wait"
        self.store.finish_job(key, state, now.isoformat(), result, next_retry)
        if row and row['kind'] == 'buy':
            self.publish(last_buy_result=result, last_buy_at=now.isoformat())
        self.log_task_result(row["kind"] if row else "buy", result, next_retry)
        self.publish(status=result.get("status", state), last_result=result,
                     last_task_kind=row["kind"] if row else None, last_task_at=now.isoformat(),
                     phase=state if state in ("retry_wait", "submission_unknown") else "waiting",
                     next_retry_at=next_retry, deadline_at=None, active_task_kind=None,
                     last_error=result.get("error"), next_task=self.next_task(now))

    def log_task_result(self, kind, result, next_retry):
        status = result.get("status", "completed")
        label = TASK_LABELS.get(kind, kind)
        if self.sector_cfg is not None and self.sector_cfg.scan.strategy_mode != "ma20_pullback":
            label = self.strategy_label + label
        if status not in ("completed", "market_gate_blocked"):
            action = ("将在 " + next_retry[11:19] + " 重试") if next_retry else "本轮不再重试"
            reason = result.get("error") or STATUS_LABELS.get(status, status)
            level = logging.ERROR if status == "submission_unknown" else logging.INFO if status == "cancelled" else logging.WARNING
            logger.log(level, "%s结束: %s；%s", label, reason, action)
            return
        if kind == "buy":
            label = self.strategy_label
            gate = result.get("market_gate") or {}
            gate_text = "通过" if gate.get("passed") is True else "未通过" if gate.get("passed") is False else "未提供"
            reasons = {"invalid_market_data": "缺乏有效当日行情，本轮不买入",
                       "no_eligible_signal": "无股票满足全部信号及可买条件",
                       "no_formula_match": "无股票命中公式", "selection_filtered": "候选经持仓/行业/范围等规则过滤",
                       "submission_rejected": "委托被拒绝",
                       "market_gate_blocked": "大盘门禁未通过", "no_executable_selection": "入选股在提交前被保护规则拦截"}
            reason = reasons.get(result.get("empty_reason"), "已有入选结果" if result.get("bought") else "无可执行标的")
            logger.info("%s选股结束: 扫描=%s；公式候选=%s；入选=%s；大盘=%s；%s=%s；原因=%s；耗时=%ss",
                        label, result.get("checked", 0), result.get("candidates", 0), result.get("passed", 0),
                        gate_text, "模拟选中" if self.cfg.simulation_mode else "委托提交",
                        result.get("bought", []), reason, result.get("elapsed_seconds", 0))
            if result.get("rejected"):
                logger.warning("委托拒绝: %s", result["rejected"])
            analysis = (result.get("provider_stats") or {}).get("analysis", {})
            if analysis:
                logger.debug("筛选统计: 无效或过期=%s；公式未命中=%s；涨停过滤=%s；选择过滤=%s",
                            analysis.get("invalid_or_stale", 0), analysis.get("formula_miss", 0),
                            analysis.get("limit_up", 0), result.get("selection_skips", {}))
            stats = result.get("provider_stats") or {}
            if stats.get("strategy") == "both":
                for key, name in (("ma20_pullback", "尾盘板块共振"), ("chan_f6b", "缠论")):
                    part = stats.get(key) or {}
                    counts = part.get("analysis") or {}
                    logger.info("策略分项: %s；扫描=%s；未命中=%s；无效或过期=%s；计算失败=%s；耗时=%ss；未命中原因=%s",
                                name, counts.get("total", part.get("valid_stocks", 0)),
                                counts.get("formula_miss", 0), counts.get("invalid_or_stale", 0),
                                counts.get("calculation_error", 0), part.get("elapsed_seconds", 0),
                                part.get("miss_reasons", {}))
        elif kind == "prewarm":
            cache = self.state.get("cache", {})
            stats = result.get("prewarm") or {}
            if result.get("already_ready"):
                logger.info("%s缓存检查通过: 日期=%s；复用已有完整缓存，未执行预热",
                            self.strategy_label, cache.get("asof", "未提供"))
                return
            if "parts" in stats:
                stats = {key: sum(part.get(key, 0) for part in stats["parts"].values())
                         for key in ("cache_hits", "network_fetches")}
            logger.info("%s预热完成: 日期=%s；就绪=%s/%s；历史不足=%s；缺失=%s；缓存复用=%s，补采=%s",
                        self.strategy_label, cache.get("asof", "未提供"), cache.get("ready_stocks", 0), cache.get("eligible", 0),
                        cache.get("insufficient_history", 0), cache.get("missing_stocks", 0),
                        stats.get("cache_hits", 0), stats.get("network_fetches", 0))
            if cache.get("missing_stocks", 0):
                logger.warning("预热仍有 %s 只未就绪，已排除缺失数据；覆盖率 %.2f%%",
                               cache["missing_stocks"], 100 * cache.get("coverage", 0))
        else:
            logger.info("%s完成", label)

    def prepare_buy(self, trigger):
        now = self.clock()
        from .sector.config import find_slot
        slot = find_slot(now, self.sector_cfg) if self.sector_cfg else "candidate_pool:" + trigger
        if (slot is None or not config.is_market_hours()
                or not trade_calendar.is_trading_day(now)):
            self.publish(status="skipped_off_hours", phase="waiting")
            return None
        key = self.key("buy", slot, now)
        if not self.store.claim_job(key, now.strftime("%Y-%m-%d"), "buy",
                                    now.isoformat(), config.AUTOBUY_MAX_RETRIES + 1):
            return None
        with self._lock:
            self._context = {"job_key": key, "slot": slot, "day": now.strftime("%Y-%m-%d"),
                             "trigger": trigger, "sent": False, "signal_time": now.isoformat()}
        try:
            self.ensure_disk()
            self.publish(phase="checking", status="running", active_task_kind="buy", last_run=now.isoformat(),
                         deadline_at=(now + timedelta(seconds=config.SECTOR_AUTOBUY_SIGNAL_MAX_AGE_SECONDS)).isoformat())
            state = self.client.get_sector_state()
            if state is None:
                reason = getattr(self.client, "last_error", "")
                status = "backend_incompatible" if reason == "backend_incompatible" else "query_failed"
                self.finish_buy({"status": status}, retry=status == "query_failed")
                return None
            if self.account and state["account"] != self.account:
                self.finish_buy({"status": "account_mismatch"})
                return None
            with self._lock:
                self.account = state["account"]
                self.latest_state = state
            if not self.manual:
                self.save_profile()
            self.reconcile()
            with self.store._lock:
                attempts = self.store.conn.execute(
                    "SELECT status,stock_code FROM sector_attempts WHERE account=? AND trade_date=? AND slot=? AND simulation=?",
                    (self.account, self._context["day"], slot, int(self.cfg.simulation_mode))).fetchall()
            if attempts:
                result = "submission_unknown" if any(row[0] == "unknown" for row in attempts) else "completed"
                self.finish_buy({"status": result,
                                 "bought": [code for status, code in attempts if status in ("submitted", "simulated")],
                                 "rejected": [code for status, code in attempts if status == "rejected"]})
                return None
            settings = state["settings"]
            if (settings.get("isMonitoring") is not True or settings.get("allowBuy") is not True
                    or (not self.cfg.simulation_mode and settings.get("simulationMode") is not False)):
                self.finish_buy({"status": "automatic_buy_disabled"})
                return None
            if self.sector_cfg is not None and not self.cache_ready(now):
                self.finish_buy({"status": "cache_not_ready"})
                return None
            self.client.automatic_context = dict(self._context, account=self.account,
                source=canonical_source(self.cfg.strategy), simulation=self.cfg.simulation_mode,
                dedup_by_position=self.cfg.dedup_by_position)
            self.publish(phase="scanning", dependency="ready")
            return state
        except Exception as exc:
            self.finish_buy({"status": "failed", "error": str(exc)}, retry=True)
            return None

    def scan_budget(self, reserve=True):
        if self._context is None:
            return config.AUTOBUY_WORKER_TIMEOUT_SECONDS
        started = datetime.fromisoformat(self._context["signal_time"])
        remaining = config.SECTOR_AUTOBUY_SIGNAL_MAX_AGE_SECONDS - (self.clock() - started).total_seconds()
        return remaining - config.AUTOBUY_SUBMIT_RESERVE_SECONDS if reserve else remaining

    def before_submit(self, code, rid):
        if self.stop_event.is_set() or self.stop_requested():
            self.request_stop()
            raise JobCancelled("停止期间不再提交")
        self.ensure_disk()
        if self._context is None:
            raise RuntimeError("没有活动执行记录，拒绝提交")
        from .sector.config import find_slot
        now = self.clock()
        if (self.scan_budget(reserve=False) <= 0 or not config.is_market_hours()
                or not trade_calendar.is_trading_day(now)
                or (self.sector_cfg and find_slot(now, self.sector_cfg) != self._context["slot"])):
            raise RuntimeError("买入信号已过期或已离开交易窗口")
        with self._lock:
            self.store.record_sector_attempt(self.account, code, self._context["day"],
                self._context["slot"], self.cfg.simulation_mode, "unknown", {"request_id": rid})
            self._context["sent"] = True
        self.publish(phase="submitting")

    def after_submit(self, code, status, result):
        if self._context:
            self.store.record_sector_attempt(self.account, code, self._context["day"],
                self._context["slot"], self.cfg.simulation_mode, status, result)

    def finish_buy(self, result, retry=False):
        if self._context is None:
            return
        with self._lock:
            context, self._context = self._context, None
        result = dict(result, trigger=context["trigger"])
        if context["sent"] and self.store.unresolved_attempts(self.account):
            result["status"] = "submission_unknown"
        retry = retry and not context["sent"]
        if result.get("status") is None:
            result["status"] = "completed"
        bought = result.get("bought", [])
        rejected = result.get("rejected", [])
        if rejected and not bought and result["status"] == "completed":
            result["empty_reason"] = "submission_rejected"
        self.publish(bought=bought, simulated=bought if self.cfg.simulation_mode else [],
                     rejected=[normalize_code(code) for code in rejected],
                     submitted=[] if self.cfg.simulation_mode else bought,
                     candidates=result.get("candidates"), checked=result.get("checked"),
                     passed=result.get("passed"), trigger=context["trigger"])
        self._finish(context["job_key"], result, retry)
        self.client.automatic_context = None

    def reconcile(self):
        if not self.account:
            return
        unresolved = self.store.unresolved_attempts(self.account)
        deadline = time.monotonic() + config.AUTOBUY_RECONCILE_BUDGET_SECONDS
        for row in unresolved:
            if self.stop_event.is_set() or time.monotonic() >= deadline:
                break
            result = json.loads(row["result"])
            rid = result.get("request_id")
            if not rid:
                continue
            record = self.client.get_automatic_request(rid)
            if record and record.get("state") in ("submitted", "rejected"):
                self.store.resolve_attempt(self.account, row["stock_code"], row["trade_date"],
                                           row["slot"], record["state"], record)
        with self.store._lock:
            attempts = self.store.conn.execute(
                "SELECT * FROM sector_attempts WHERE account=? AND simulation=0 "
                "AND status IN ('submitted','rejected') AND trade_date=?",
                (self.account, self.clock().strftime("%Y-%m-%d"))).fetchall()
        rejected = sorted({row["stock_code"] for row in attempts if row["status"] == "rejected"})
        confirmed = []
        for row in attempts:
            if row["status"] != "submitted":
                continue
            if self.stop_event.is_set() or time.monotonic() >= deadline:
                break
            rid = json.loads(row["result"]).get("request_id")
            record = self.client.get_automatic_request(rid) if rid else None
            if record and record.get("fill_state") == "filled":
                confirmed.append(row["stock_code"])
        self.publish(unknown_count=len(self.store.unresolved_attempts(self.account)),
                     rejected=rejected, confirmed=confirmed)

    def run_data_job(self, kind, slot, now=None):
        now = now or self.clock()
        key = self.key(kind, slot, now)
        if not self.store.claim_job(key, now.strftime("%Y-%m-%d"), kind,
                                    now.isoformat(), config.AUTOBUY_PREWARM_MAX_ATTEMPTS):
            return False
        try:
            if kind == "prewarm" and self.cache_ready(now):
                result = {"status": "completed", "already_ready": True}
            elif kind == "maintenance":
                from maintenance import cleanup_autobuy_db
                self.publish(phase="maintenance", deadline_at=(now + timedelta(
                    seconds=config.AUTOBUY_WORKER_TIMEOUT_SECONDS)).isoformat())
                result = {"status": "completed", "maintenance": cleanup_autobuy_db(
                    self.store.db_path, now=now, scheduled=True)}
                if result["maintenance"].get("skipped") == "busy":
                    raise RuntimeError("维护锁正忙，等待有限重试")
                from maintenance import cleanup_autobuy_market_cache
                result["market_cache"] = cleanup_autobuy_market_cache(self.data_dir / "autobuy_market.db")
            else:
                timeout = (config.AUTOBUY_PREWARM_TIMEOUT_SECONDS if kind == "prewarm" else
                           config.AUTOBUY_CALENDAR_TIMEOUT_SECONDS if kind == "calendar" else None)
                if kind == "prewarm" and now.strftime("%H:%M") < config.AUTOBUY_PREWARM_CUTOFF:
                    cutoff = datetime.combine(now.date(), datetime.strptime(
                        config.AUTOBUY_PREWARM_CUTOFF, "%H:%M").time())
                    timeout = min(timeout, (cutoff - now).total_seconds())
                if str(slot).startswith("recovery-"):
                    timeout = min(timeout, self._market_recovery_budget)
                value = self.worker(kind, now, timeout)
                if kind == "calendar":
                    trade_calendar.clear_cache()
                    if value.get("degraded"):
                        raise RuntimeError("交易日历刷新失败，保留原有缓存并展示降级")
                elif not self.cache_ready(now):
                    self.publish(market_data_stats=value)
                    raise RuntimeError("预热未达到就绪条件，保留检查点等待补齐")
                result = {"status": "completed", kind: value}
            self._finish(key, result)
            if kind == "maintenance":
                self.publish(last_maintenance=now.isoformat())
            elif kind == "calendar":
                self.publish(calendar="authoritative")
            return True
        except JobCancelled:
            self._finish(key, {"status": "cancelled"})
        except Exception as exc:
            row = self.store.get_job(key)
            retry = (not str(slot).startswith("recovery-")
                     and row["attempts"] < config.AUTOBUY_PREWARM_MAX_ATTEMPTS)
            self._finish(key, {"status": "failed", "error": str(exc)}, retry=retry)
        return True

    def recover_market_data(self, now):
        """有限快重试耗尽后低频续传，不占用尾盘决策窗口。"""
        current = now.strftime("%H:%M")
        if (self.sector_cfg is None or self.stop_event.is_set()
                or current < config.AUTOBUY_PREWARM_TIMES[0]
                or config.AUTOBUY_PREWARM_CUTOFF <= current < config.AUTOBUY_PREWARM_TIMES[-1]
                or self.cache_ready(now)):
            return False
        bucket = int(now.timestamp()) // config.AUTOBUY_MARKET_RECOVERY_SECONDS
        if getattr(self, "_last_market_recovery", None) == bucket:
            return False
        with self.store._lock:
            attempts = self.store.conn.execute(
                "SELECT COUNT(*) FROM autobuy_jobs WHERE trade_date=? AND kind='prewarm' AND job_key LIKE ?",
                (now.strftime("%Y-%m-%d"), self.identity+"|prewarm|%|recovery-%")).fetchone()[0]
        if attempts >= config.AUTOBUY_MARKET_RECOVERY_DAILY_LIMIT:
            return False
        self._last_market_recovery = bucket
        self.publish(market_recovery_next_at=(now+timedelta(seconds=
            config.AUTOBUY_MARKET_RECOVERY_SECONDS)).isoformat())
        budget = config.AUTOBUY_PREWARM_TIMEOUT_SECONDS
        for slot in self.sector_cfg.schedule.daily_times:
            target = datetime.combine(now.date(), datetime.strptime(slot, "%H:%M").time())
            if target > now:
                budget = min(budget, (target-now).total_seconds()-config.AUTOBUY_SUBMIT_RESERVE_SECONDS)
        if budget <= 0:
            return False
        self._market_recovery_budget = budget
        return self.run_data_job("prewarm", "recovery-"+str(bucket), now)

    def process_prewarm_request(self, now):
        request = read_json(self.prewarm_path)
        if (not self.sector_cfg or not isinstance(request, dict) or not request.get("id")
                or request.get("status") not in ("pending", "running", "retry_wait")):
            return False
        # 预热不占用尾盘决策窗口；盘中截止之后延至收盘再执行。
        if config.is_market_hours() and now.strftime("%H:%M") >= config.AUTOBUY_PREWARM_CUTOFF:
            self.publish(manual_prewarm=dict(request, message="等待交易窗口结束后预热"))
            return False
        slot = "manual:" + str(request["id"])
        key = self.key("prewarm", slot, now)
        with FileLock(self.data_dir / ".autobuy_prewarm.lock"):
            latest = read_json(self.prewarm_path)
            if latest.get("id") != request["id"]:
                return False
            write_json(self.prewarm_path, dict(request, status="running"))
        executed = self.run_data_job("prewarm", slot, now)
        row = self.store.get_job(key)
        if row:
            result = json.loads(row["result"])
            request.update(status=row["status"], next_retry_at=row["next_retry_at"],
                           error=result.get("error"), updated_at=self.clock().isoformat())
            with FileLock(self.data_dir / ".autobuy_prewarm.lock"):
                if read_json(self.prewarm_path).get("id") == request["id"]:
                    write_json(self.prewarm_path, request)
            self.publish(manual_prewarm=request)
        return executed

    def next_trigger(self, now):
        if not config.is_market_hours() or not trade_calendar.is_trading_day(now):
            return None
        from .sector.config import find_slot
        if self.sector_cfg is not None:
            slot = find_slot(now, self.sector_cfg)
            candidates = ["daily-" + slot] if slot else []
        else:
            candidates = []
            if self.cfg.mode in ("daily", "both"):
                candidates.extend("daily-%02d:%02d" % (h, m) for h, m in self.cfg.daily_times
                                  if (now.hour, now.minute) == (h, m))
            if self.cfg.mode in ("interval", "both") and now >= self._next_interval:
                candidates.append("interval-" + now.strftime("%H:%M"))
                self._next_interval = now + timedelta(minutes=self.cfg.interval_minutes)
            with self.store._lock:
                rows = self.store.conn.execute(
                    "SELECT result FROM autobuy_jobs WHERE kind='buy' AND trade_date=? "
                    "AND job_key LIKE ? AND status='retry_wait' AND next_retry_at<=?",
                    (now.strftime("%Y-%m-%d"), self.identity + "|%", now.isoformat())).fetchall()
            candidates.extend(json.loads(row[0]).get("trigger", "") for row in rows)
        for trigger in candidates:
            if not trigger:
                continue
            slot = find_slot(now, self.sector_cfg) if self.sector_cfg else "candidate_pool:" + trigger
            row = self.store.get_job(self.key("buy", slot, now))
            if row is None or (row["status"] == "retry_wait"
                               and row["attempts"] <= config.AUTOBUY_MAX_RETRIES
                               and (row["next_retry_at"] or "") <= now.isoformat()):
                return trigger
        return None

    def _next_prewarm_retry(self, now):
        """只展示当前实例仍可调度的预热重试，避免误报次日任务。"""
        if self.sector_cfg is None or self.store is None:
            return None
        from .sector.config import find_slot
        with self.store._lock:
            rows = self.store.conn.execute(
                "SELECT job_key,next_retry_at FROM autobuy_jobs WHERE kind='prewarm' "
                "AND status='retry_wait' AND trade_date=? AND job_key LIKE ? AND attempts<? "
                "ORDER BY next_retry_at",
                (now.strftime("%Y-%m-%d"), self.identity + "|%",
                 min(config.AUTOBUY_PREWARM_MAX_ATTEMPTS, config.AUTOBUY_MAX_RETRIES + 1))).fetchall()
        for row in rows:
            target = max(now, datetime.fromisoformat(row["next_retry_at"] or now.isoformat()))
            if target.date() != now.date() or find_slot(target, self.sector_cfg):
                continue
            slot = row["job_key"].split("|", 3)[-1]
            current = target.strftime("%H:%M")
            if slot in config.AUTOBUY_PREWARM_TIMES:
                eligible = (slot <= current < config.AUTOBUY_PREWARM_CUTOFF
                            if slot < config.AUTOBUY_PREWARM_CUTOFF else current >= slot)
                if (not eligible or not config.AUTOBUY_ENABLE_AUTOMATIC_PREWARM
                        or not trade_calendar.is_trading_day(target)):
                    continue
            elif not self.manual:
                request = read_json(self.prewarm_path)
                if (slot != "manual:" + str(request.get("id", ""))
                        or request.get("status") not in ("pending", "running", "retry_wait")):
                    continue
            if config.is_market_hours() and current >= config.AUTOBUY_PREWARM_CUTOFF:
                continue
            return target
        return None

    def next_task(self, now):
        events = []
        recovery = self.state.get("market_recovery_next_at")
        if recovery and not self.state.get("cache", {}).get("ready"):
            target = datetime.fromisoformat(recovery)
            if target > now and (target.strftime("%H:%M") < config.AUTOBUY_PREWARM_CUTOFF
                                 or target.strftime("%H:%M") >= config.AUTOBUY_PREWARM_TIMES[-1]):
                events.append((target, "行情恢复检查"))
        retry = self._next_prewarm_retry(now)
        if retry is not None:
            events.append((retry, "缓存预热重试"))
        if self.sector_cfg is not None:
            times = self.sector_cfg.schedule.daily_times
        else:
            times = (["%02d:%02d" % tuple(value) for value in self.cfg.daily_times]
                     if self.cfg.mode in ("daily", "both") else [])
        for offset in range(config.AUTOBUY_NEXT_TASK_LOOKAHEAD_DAYS):
            day = now.date() + timedelta(days=offset)
            if not trade_calendar.is_trading_day(day):
                continue
            for value in times:
                stamp = datetime.combine(day, datetime.strptime(value, "%H:%M").time())
                if stamp > now:
                    events.append((stamp, "选股检查"))
            if self.sector_cfg and config.AUTOBUY_ENABLE_AUTOMATIC_PREWARM:
                for value in config.AUTOBUY_PREWARM_TIMES:
                    stamp = datetime.combine(day, datetime.strptime(value, "%H:%M").time())
                    if stamp > now:
                        events.append((stamp, "缓存检查"))
        if self.sector_cfg is None and self.cfg.mode in ("interval", "both"):
            target = max(now, self._next_interval)
            for offset in range(config.AUTOBUY_NEXT_TASK_LOOKAHEAD_DAYS):
                day = target.date() + timedelta(days=offset)
                if not trade_calendar.is_trading_day(day):
                    continue
                for session in ("morning", "afternoon"):
                    start = datetime.combine(day, datetime.strptime(
                        config.CONTINUOUS_TRADE_TIME[session + "_start"], "%H:%M:%S").time())
                    end = datetime.combine(day, datetime.strptime(
                        config.CONTINUOUS_TRADE_TIME[session + "_end"], "%H:%M:%S").time())
                    stamp = max(start, target)
                    if stamp < end:
                        events.append((stamp, "间隔选股"))
                        break
                else:
                    continue
                break
        if not events:
            return "等待交易日历"
        stamp, label = min(events)
        return stamp.strftime("%m-%d %H:%M:%S" if label == "缓存预热重试" else "%m-%d %H:%M") + " " + label

    def poll(self, buy_callback):
        now = self.clock()
        if self.stop_requested():
            self.request_stop()
            return
        trigger = self.next_trigger(now)
        if trigger:
            buy_callback(trigger)
            return
        if self.stop_event.is_set():
            return
        if time.monotonic() - self._last_reconcile >= config.AUTOBUY_HEARTBEAT_SECONDS:
            self._last_reconcile = time.monotonic()
            self.refresh_health()
            self.reconcile()
        # 交易窗口只运行交易核验，不追赶日历、预热或维护。
        from .sector.config import find_slot
        if self.sector_cfg and find_slot(now, self.sector_cfg):
            return
        if self.process_prewarm_request(now):
            return
        confident = trade_calendar.is_trading_day_confident(now)[1]
        calendar_slot = (now.strftime("%Y-%m-%d") if not confident else
                         str(now.date().toordinal() // config.AUTOBUY_CALENDAR_REFRESH_DAYS))
        self.publish(calendar="authoritative" if confident else "degraded")
        if self.run_data_job("calendar", calendar_slot, now):
            return
        if (self.sector_cfg and config.AUTOBUY_ENABLE_AUTOMATIC_PREWARM
                and trade_calendar.is_trading_day(now)):
            for slot in config.AUTOBUY_PREWARM_TIMES:
                current = now.strftime("%H:%M")
                eligible = (slot <= current < config.AUTOBUY_PREWARM_CUTOFF
                            if slot < config.AUTOBUY_PREWARM_CUTOFF else current >= slot)
                if eligible and self.run_data_job("prewarm", slot, now):
                    return
            if self._next_prewarm_retry(now) is None and self.recover_market_data(now):
                return
        if (config.ENABLE_DB_MAINTENANCE and now.strftime("%H:%M:%S") >= config.DB_MAINTENANCE_TIME
                and not config.is_market_hours()):
            if self.run_data_job("maintenance", "daily", now):
                return
        retry = self._next_prewarm_retry(now)
        self.publish(phase="retry_wait" if retry is not None else "waiting",
                     next_retry_at=retry.isoformat() if retry is not None else None,
                     next_task=self.next_task(now))

    def serve(self, buy_callback):
        while not self.stop_event.is_set():
            try:
                if self._status_write_failed:
                    self.publish()
                self.poll(buy_callback)
            except StatusWriteError:
                if self.stop_requested():
                    self.request_stop()
            except Exception as exc:
                logger.exception("服务调度异常，保留防重状态: %s", exc)
                try:
                    self.publish(status="failed", last_error=str(exc))
                except StatusWriteError:
                    pass
            self.stop_event.wait(config.AUTOBUY_POLL_SECONDS)

    def __exit__(self, exc_type, exc, traceback):
        if not self._entered:
            return
        self._entered = False
        self._heartbeat_stop.set()
        if hasattr(self, "_heartbeat"):
            self._heartbeat.join(timeout=config.AUTOBUY_WORKER_GRACE_SECONDS)
        try:
            if self._context:
                self.finish_buy({"status": "failed", "error": "服务执行中断"}, retry=True)
            normal = exc_type is None or exc_type is KeyboardInterrupt
            if normal and not self.manual:
                write_json(self.control_path, {"desired_running": False})
            self.publish(phase="stopped" if normal else "failed",
                         status="stopped" if normal else "failed")
        except StatusWriteError:
            logger.error("退出状态暂不可写，仍释放数据库和实例锁，保留原始异常")
        finally:
            if self.store is not None:
                self.store.close()
            self.instance_lock.release()
