"""无人值守恢复与人工停止；仅处理出生标识匹配的自有进程。"""
from datetime import datetime
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET

import config
from .locking import FileLock, process_token, read_json, write_json


def owned_process(state):
    token = state.get("process_token")
    return bool(token and process_token(state.get("pid")) == token)


def terminate_owned(state):
    if not owned_process(state):
        return False
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(state["pid"]), "/T", "/F"],
                       capture_output=True, timeout=config.AUTOBUY_STOP_TIMEOUT_SECONDS)
    else:
        import signal
        os.kill(int(state["pid"]), signal.SIGTERM)
    return True


def stop(root, timeout=None):
    root = Path(root)
    directory = root / "data"
    write_json(directory / ".autobuy_control.json", {"desired_running": False})
    state = read_json(directory / ".autobuy_status.json")
    timeout = config.AUTOBUY_STOP_TIMEOUT_SECONDS if timeout is None else timeout
    deadline = time.monotonic() + timeout
    while owned_process(state) and time.monotonic() < deadline:
        time.sleep(min(config.AUTOBUY_WORKER_POLL_SECONDS, max(0, deadline - time.monotonic())))
    if owned_process(state):
        terminate_owned(state)
    # 独占锁释放才算停完，避免误报并与启动/预热互斥。
    with FileLock(directory / ".autobuy.lock", config.AUTOBUY_WORKER_GRACE_SECONDS):
        latest = read_json(directory / ".autobuy_status.json")
        if latest.get("process_token") == state.get("process_token"):
            latest.update(phase="stopped", status="stopped", updated_at=datetime.now().isoformat())
            write_json(directory / ".autobuy_status.json", latest)
        (directory / ".autobuy.pid").unlink(missing_ok=True)
    return "已停止，最后状态和防重记录已保留"


def recover(root, now=None):
    root, now = Path(root), now or datetime.now()
    directory = root / "data"
    with FileLock(directory / ".autobuy_recovery.lock"):
        if not read_json(directory / ".autobuy_control.json").get("desired_running"):
            return "人工停止状态，不自动拉起"
        profile = read_json(directory / ".autobuy_profile.json")
        if not profile.get("config") or not profile.get("account"):
            return "缺少已绑定账号的运行配置，请先手动启动并完成预检"
        state = read_json(directory / ".autobuy_status.json")
        if owned_process(state):
            try:
                heartbeat_age = (now - datetime.fromisoformat(state["heartbeat_at"])).total_seconds()
                deadline = state.get("deadline_at")
                phase_expired = bool(deadline and now > datetime.fromisoformat(deadline))
            except (ValueError, TypeError, KeyError):
                return "运行状态不可验证，保留进程等待检查"
            if heartbeat_age <= config.AUTOBUY_STATUS_STALE_SECONDS and not phase_expired:
                return "服务正常"
            terminate_owned(state)
        worker = {"pid": state.get("worker_pid"), "process_token": state.get("worker_token")}
        if owned_process(worker):
            terminate_owned(worker)
        # 即使 PID 已复用，仍需取得应用锁才能启动；不结束无法确认身份的进程。
        with FileLock(directory / ".autobuy.lock", config.AUTOBUY_WORKER_GRACE_SECONDS):
            history_path = directory / ".autobuy_restarts.json"
            history = read_json(history_path).get("attempts", [])
            recent = [stamp for stamp in history if
                      0 <= now.timestamp() - float(stamp) < config.AUTOBUY_RECOVERY_WINDOW_SECONDS]
            if len(recent) >= config.AUTOBUY_RECOVERY_MAX_STARTS:
                state.update(phase="recovery_blocked", status="recovery_blocked",
                             recovery_message="短时间恢复次数已达上限，请检查后手动启动")
                write_json(directory / ".autobuy_status.json", state)
                return state["recovery_message"]
            recent.append(now.timestamp())
            write_json(history_path, {"attempts": recent})
        if not read_json(directory / ".autobuy_control.json").get("desired_running"):
            return "人工停止状态，不自动拉起"
        env = os.environ.copy()
        env.pop("QMT_ACCOUNT_ID", None)
        subprocess.Popen([sys.executable, "-B", "-m", "autobuy.app", "--resume-profile"],
            cwd=str(root), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return "已按保存的账号、模式和配置发起恢复"


def configure_task(root, enabled):
    """同一用户登录后每分钟核验；不写账号口令或交易 Token。"""
    if os.name != "nt":
        raise RuntimeError("计划任务仅支持 Windows")
    root = Path(root).resolve()
    suffix = hashlib.sha256(str(root).lower().encode()).hexdigest()[:12]
    name = config.AUTOBUY_RECOVERY_TASK_PREFIX + suffix
    if not enabled:
        result = subprocess.run(["schtasks", "/Delete", "/TN", name, "/F"],
                                capture_output=True, text=True)
        if result.returncode:
            raise RuntimeError(result.stderr.strip() or result.stdout.strip())
        return name
    namespace = "http://schemas.microsoft.com/windows/2004/02/mit/task"
    ET.register_namespace("", namespace)
    def child(parent, tag, text=None, **attributes):
        node = ET.SubElement(parent, "{%s}%s" % (namespace, tag), attributes)
        if text is not None:
            node.text = text
        return node
    task = ET.Element("{%s}Task" % namespace, {"version": "1.2"})
    triggers = child(task, "Triggers")
    child(child(triggers, "LogonTrigger"), "Enabled", "true")
    trigger = child(triggers, "TimeTrigger")
    repeat = child(trigger, "Repetition")
    child(repeat, "Interval", "PT1M")
    child(repeat, "StopAtDurationEnd", "false")
    child(trigger, "StartBoundary", datetime.now().replace(microsecond=0).isoformat())
    child(trigger, "Enabled", "true")
    principals = child(task, "Principals")
    principal = child(principals, "Principal", id="Author")
    import getpass
    child(principal, "UserId", getpass.getuser())
    child(principal, "LogonType", "InteractiveToken")
    child(principal, "RunLevel", "LeastPrivilege")
    settings = child(task, "Settings")
    child(settings, "MultipleInstancesPolicy", "IgnoreNew")
    child(settings, "DisallowStartIfOnBatteries", "false")
    child(settings, "StopIfGoingOnBatteries", "false")
    child(settings, "StartWhenAvailable", "true")
    child(settings, "ExecutionTimeLimit", "PT2M")
    action = child(child(task, "Actions", Context="Author"), "Exec")
    child(action, "Command", sys.executable)
    child(action, "Arguments", subprocess.list2cmdline(
        [str(root / "scripts" / "_launcher.py"), "autobuy-recover"]))
    child(action, "WorkingDirectory", str(root))
    with tempfile.TemporaryDirectory(prefix="miniqmt-autobuy-task-") as directory:
        path = Path(directory) / "task.xml"
        ET.ElementTree(task).write(str(path), encoding="utf-16", xml_declaration=True)
        result = subprocess.run(["schtasks", "/Create", "/TN", name, "/XML", str(path), "/F"],
                                capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip())
    return name
