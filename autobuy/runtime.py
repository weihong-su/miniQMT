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
from .config import PHASE_LABELS, STATUS_LABELS, TASK_LABELS, DEPENDENCY_MESSAGES

logger = logging.getLogger("autobuy.runtime")
ROOT = Path(__file__).resolve().parents[1]


def completed_day(now):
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
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


class JobCancelled(RuntimeError):
    pass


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
        self.clock = clock or datetime.now
        self.manual = manual
        self.recovering = recovering
        self.store, self.client = store, client
        self.worker_command = worker_command
        self.stop_event = threading.Event()
        self._heartbeat_stop = threading.Event()
        self._lock = threading.RLock()
        self._process = None
        self._worker_progress = None
        self._context = None
        self._last_summary = 0.0
        self._last_reconcile = 0.0
        self._next_interval = self.clock() + timedelta(minutes=cfg.interval_minutes)
        self.identity = hashlib.sha256(
            (cfg.base_url + "|" + cfg.strategy + "|" + str(cfg.simulation_mode)).encode()).hexdigest()[:16]
        previous = read_json(self.profile_path)
        same = (previous.get("base_url") == cfg.base_url
                and previous.get("strategy") == cfg.strategy
                and previous.get("simulation_mode") == cfg.simulation_mode)
        self.account = previous.get("account", "") if same else ""
        expected = os.environ.get("QMT_ACCOUNT_ID", "").strip()
        if expected and self.account and expected != self.account:
            raise ValueError("环境目标账号与已保存账号不一致，拒绝恢复")
        if expected:
            self.account = expected
        self.state = {"pid": os.getpid(), "process_token": process_token(os.getpid()),
                      "control_protocol": 1, "manual": self.manual, "base_url": cfg.base_url,
                      "strategy": cfg.strategy,
                      "simulation_mode": cfg.simulation_mode, "account": self.account,
                      "phase": "starting", "status": "starting", "last_run": None,
                      "bought": [], "submitted": [], "simulated": [], "confirmed": [],
                      "heartbeat_at": None, "last_progress_at": None,
                      "cache": {}, "dependency": "manual" if self.manual else "unverified"}
        self.instance_lock = FileLock(self.data_dir / ".autobuy.lock")
        self._entered = False

    def __enter__(self):
        self.instance_lock.acquire()
        try:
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
            profile["sector_settings"] = {key: vars(getattr(self.sector_cfg, key)).copy()
                                          for key in ("schedule", "scan", "selection", "autobuy")}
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
        labels = {"universe": "股票列表", "stocks": "个股日线", "sectors": "板块日线",
                  "benchmarks": "指数行情", "candidate_scan": "候选池检查"}
        phase = labels.get(progress.get("phase"), progress.get("phase", "行情"))
        logger.info("行情预热/扫描进度: %s %s/%s", phase,
                    progress.get("completed", 0), progress.get("total", 0))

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
            changed = any(key in values and values[key] != self.state.get(key)
                          for key in ("phase", "status", "dependency"))
            if "phase" in values and values["phase"] != self.state.get("phase"):
                self.state["last_progress_at"] = self.clock().isoformat()
            self.state.update(values)
            self.state["updated_at"] = self.clock().isoformat()
            self.state["heartbeat_at"] = self.clock().isoformat()
            self.state["account"] = self.account
            write_json(self.status_path, self.state)
            if changed:
                logger.info("运行阶段: %s；任务结果: %s；接口: %s；下次: %s",
                    PHASE_LABELS.get(self.state["phase"], self.state["phase"]),
                    STATUS_LABELS.get(self.state["status"], self.state["status"]),
                    DEPENDENCY_MESSAGES.get(self.state["dependency"], self.state["dependency"]),
                    self.state.get("next_task", "计算中"))
            if time.monotonic() - self._last_summary >= config.AUTOBUY_SUMMARY_SECONDS:
                self._last_summary = time.monotonic()
                logger.info("服务摘要: 阶段=%s 策略=%s 模拟=%s 下次任务=%s",
                            self.state["phase"], self.cfg.strategy,
                            self.cfg.simulation_mode, self.state.get("next_task", "计算中"))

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
                        stamp = (progress.get("phase"), progress.get("completed"), progress.get("total"))
                        if stamp != last_progress:
                            self.log_progress(progress)
                            last_progress = stamp
                if time.monotonic() - last_heartbeat >= config.AUTOBUY_HEARTBEAT_SECONDS:
                    self.publish()
                    logger.info("服务心跳: %s；下次任务=%s；账号=%s",
                                PHASE_LABELS.get(self.state["phase"], self.state["phase"]),
                                self.state.get("next_task", "计算中"),
                                self.account or ("无需交易账号" if self.manual else "等待接口预检"))
                    last_heartbeat = time.monotonic()
            except OSError as exc:
                logger.error("心跳写入失败，停止新增交易: %s", exc)
                self.request_stop()

    def request_stop(self):
        self.stop_event.set()

    def worker(self, kind, now=None, timeout=None):
        """仅行情和维护准备进入可回收子进程，交易始终由服务主进程提交。"""
        if self.stop_event.is_set():
            raise JobCancelled("服务正在停止")
        self.ensure_disk()
        now = now or self.clock()
        timeout = (self.sector_cfg.scan.timeout_seconds if self.sector_cfg else
                   config.AUTOBUY_WORKER_TIMEOUT_SECONDS) if timeout is None else timeout
        if timeout <= 0:
            raise TimeoutError("行情任务已超过执行期限")
        directory = Path(tempfile.mkdtemp(prefix="miniqmt-autobuy-job-"))
        try:
            payload = {"kind": kind, "now": now.isoformat(),
                       "result": str(directory / "result.pkl"),
                       "progress": str(directory / "progress.json")}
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
                payload["settings"] = {key: vars(getattr(self.sector_cfg, key)).copy()
                                       for key in ("schedule", "scan", "selection", "autobuy")}
            write_json(directory / "request.json", payload)
            env = {key: value for key, value in os.environ.items()
                   if not any(word in key.upper() for word in ("TOKEN", "PASSWORD", "SECRET", "CREDENTIAL"))}
            env.pop("QMT_ACCOUNT_ID", None)
            if kind in ("calendar", "candidate_scan") and config.TUSHARE_TOKEN:
                env["TUSHARE_TOKEN"] = config.TUSHARE_TOKEN
            env.update(ENABLE_XTQUANT_MANAGER="false", ENABLE_QMT_IPC_FALLBACK="false", ENABLE_QMT_RPC_FALLBACK="false")
            env.update(MINIQMT_DISABLE_DOTENV="1", ENABLE_SIMULATION_MODE="true",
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
                    if self.stop_event.wait(config.AUTOBUY_WORKER_POLL_SECONDS):
                        raise JobCancelled("已取消行情任务")
                    if time.monotonic() >= deadline:
                        raise TimeoutError("行情任务超过硬超时，已停止子进程")
                if process.returncode != 0:
                    detail = read_json(directory / "error.json").get("error", "行情子进程异常退出")
                    raise RuntimeError(detail)
            with (directory / "result.pkl").open("rb") as stream:
                result = pickle.load(stream)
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
            self._worker_progress = None
            self.publish(worker_pid=None, worker_token=None, deadline_at=None)
            # 临时目录由本调用创建，删除前验证解析路径仍属于系统临时目录。
            directory.resolve().relative_to(Path(tempfile.gettempdir()).resolve())
            shutil.rmtree(str(directory))

    def cache_ready(self, now=None):
        if self.sector_cfg is None:
            return True
        path = Path(self.sector_cfg.scan.history_cache_path)
        meta = read_json(str(path) + ".meta.json")
        meta = meta if isinstance(meta, dict) else {}
        expected = completed_day(now or self.clock())
        valid = False
        if not path.exists() or not meta:
            reason = "尚无完整缓存，等待预热；已有检查点可继续"
        elif (meta.get("schema_version") != config.AUTOBUY_CACHE_SCHEMA_VERSION
              or meta.get("volume_unit") != "shares"
              or meta.get("data_signature") != self.data_signature()):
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
        with self._lock:
            self.state["cache"] = dict(meta, ready=valid, reason=reason, expected_asof=expected)
        return valid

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
        self.publish(status=result.get("status", state), last_result=result,
                     last_task_kind=row["kind"] if row else None, last_task_at=now.isoformat(),
                     phase=state if state in ("retry_wait", "submission_unknown") else "waiting",
                     next_retry_at=next_retry, deadline_at=None, next_task=self.next_task(now))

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
            self.publish(phase="checking", last_run=now.isoformat(),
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
                    "SELECT status FROM sector_attempts WHERE account=? AND trade_date=? AND slot=? AND simulation=?",
                    (self.account, self._context["day"], slot, int(self.cfg.simulation_mode))).fetchall()
            if attempts:
                result = "submission_unknown" if any(row[0] == "unknown" for row in attempts) else "completed"
                self.finish_buy({"status": result})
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
                source=self.cfg.strategy, simulation=self.cfg.simulation_mode,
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
        self.publish(bought=bought, simulated=bought if self.cfg.simulation_mode else [],
                     submitted=[] if self.cfg.simulation_mode else bought,
                     candidates=result.get("candidates"), checked=result.get("checked"),
                     passed=result.get("passed"), trigger=context["trigger"])
        logger.info("%s=%s 执行结果=%s", "模拟选中" if self.cfg.simulation_mode else "委托提交",
                    bought, result["status"])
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
            submitted = self.store.conn.execute(
                "SELECT * FROM sector_attempts WHERE account=? AND simulation=0 AND status='submitted' AND trade_date=?",
                (self.account, self.clock().strftime("%Y-%m-%d"))).fetchall()
        confirmed = []
        for row in submitted:
            if self.stop_event.is_set() or time.monotonic() >= deadline:
                break
            rid = json.loads(row["result"]).get("request_id")
            record = self.client.get_automatic_request(rid) if rid else None
            if record and record.get("fill_state") == "filled":
                confirmed.append(row["stock_code"])
        self.publish(unknown_count=len(self.store.unresolved_attempts(self.account)), confirmed=confirmed)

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
                timeout = config.AUTOBUY_CALENDAR_TIMEOUT_SECONDS if kind == "calendar" else None
                if kind == "prewarm" and now.strftime("%H:%M") < config.AUTOBUY_PREWARM_CUTOFF:
                    cutoff = datetime.combine(now.date(), datetime.strptime(
                        config.AUTOBUY_PREWARM_CUTOFF, "%H:%M").time())
                    timeout = min(self.sector_cfg.scan.timeout_seconds, (cutoff - now).total_seconds())
                value = self.worker(kind, now, timeout)
                if kind == "calendar":
                    trade_calendar.clear_cache()
                    if value.get("degraded"):
                        raise RuntimeError("交易日历刷新失败，保留原有缓存并展示降级")
                elif not self.cache_ready(now):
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
            retry = row["attempts"] < config.AUTOBUY_PREWARM_MAX_ATTEMPTS
            self._finish(key, {"status": "failed", "error": str(exc)}, retry=retry)
            logger.warning("%s 任务失败，已保留已有数据: %s", kind, exc)
        return True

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

    def next_task(self, now):
        events = []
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
        return min(events)[0].strftime("%m-%d %H:%M") + " " + min(events)[1] if events else "等待交易日历"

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
        if (config.ENABLE_DB_MAINTENANCE and now.strftime("%H:%M:%S") >= config.DB_MAINTENANCE_TIME
                and not config.is_market_hours()):
            if self.run_data_job("maintenance", "daily", now):
                return
        self.publish(phase="waiting", next_task=self.next_task(now))

    def serve(self, buy_callback):
        while not self.stop_event.is_set():
            try:
                self.poll(buy_callback)
            except Exception as exc:
                logger.exception("服务调度异常，保留防重状态: %s", exc)
                self.publish(status="failed", last_error=str(exc))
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
        finally:
            if self.store is not None:
                self.store.close()
            self.instance_lock.release()
