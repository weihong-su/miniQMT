"""无人值守恢复与人工停止；仅处理出生标识匹配的自有进程。"""
from datetime import datetime
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import threading
import uuid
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
    state = read_json(directory / ".autobuy_status.json")
    write_json(directory / ".autobuy_control.json", {"desired_running": False,
               "stop_pid": state.get("pid"), "stop_token": state.get("process_token")})
    timeout = config.AUTOBUY_STOP_TIMEOUT_SECONDS if timeout is None else timeout
    deadline = time.monotonic() + timeout
    while (state.get("phase") not in ("stopped", "failed") and owned_process(state)
           and time.monotonic() < deadline):
        time.sleep(min(config.AUTOBUY_WORKER_POLL_SECONDS, max(0, deadline - time.monotonic())))
    if state.get("phase") not in ("stopped", "failed") and owned_process(state):
        terminate_owned(state)
    # 独占锁释放才算停完，避免误报并与启动/预热互斥。
    with FileLock(directory / ".autobuy.lock", config.AUTOBUY_WORKER_GRACE_SECONDS):
        latest = read_json(directory / ".autobuy_status.json")
        if latest.get("process_token") == state.get("process_token"):
            latest.update(phase="stopped", status="stopped", updated_at=datetime.now().isoformat(),
                          worker_pid=None, worker_token=None, deadline_at=None)
            write_json(directory / ".autobuy_status.json", latest)
        (directory / ".autobuy.pid").unlink(missing_ok=True)
    return "已停止，最后状态和防重记录已保留"


def recover(root, now=None):
    root, now = Path(root), now or datetime.now()
    directory = root / "data"
    with FileLock(directory / ".autobuy_recovery.lock"):
        if read_json(directory / ".autobuy_recovery_config.json").get("enabled") is False:
            return "无人值守恢复已停用"
        if not read_json(directory / ".autobuy_control.json").get("desired_running"):
            return "人工停止状态，不自动拉起"
        profile = read_json(directory / ".autobuy_profile.json")
        if not profile.get("config") or not profile.get("account"):
            return "缺少已绑定账号的运行配置，请先手动启动并完成预检"
        state = read_json(directory / ".autobuy_status.json")
        if owned_process(state) and state.get("phase") not in ("stopped", "failed"):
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
        env.update(PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8:replace")
        subprocess.Popen([console_python(), "-u", "-B", "-m", "autobuy.app",
                          "--resume-profile", "--console"], cwd=str(root), env=env,
            creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
        return "已按保存的账号、模式和配置发起恢复"


def configure_task(root, enabled):
    """同一用户登录后每分钟核验；不写账号口令或交易 Token。"""
    if os.name != "nt":
        raise RuntimeError("计划任务仅支持 Windows")
    root = Path(root).resolve()
    suffix = hashlib.sha256(str(root).lower().encode()).hexdigest()[:12]
    name = config.AUTOBUY_RECOVERY_TASK_PREFIX + suffix
    marker = root / "data" / ".autobuy_recovery_config.json"
    previous_setting = read_json(marker)
    if not enabled:
        previous = read_json(marker)
        write_json(marker, dict(previous, enabled=False))
        if previous.get("backend") == "startup":
            shortcut = startup_directory() / (name + ".lnk")
            shortcut.resolve().relative_to(startup_directory().resolve())
            shortcut.unlink(missing_ok=True)
            return {"name": name, "backend": "startup", "enabled": False}
        result = subprocess.run(["schtasks", "/Delete", "/TN", name, "/F"],
                                capture_output=True, text=True)
        if result.returncode:
            raise RuntimeError(result.stderr.strip() or result.stdout.strip())
        return {"name": name, "backend": "scheduler", "enabled": False}
    identity = current_user_identity()
    namespace = "http://schemas.microsoft.com/windows/2004/02/mit/task"
    ET.register_namespace("", namespace)
    def child(parent, tag, text=None, **attributes):
        node = ET.SubElement(parent, "{%s}%s" % (namespace, tag), attributes)
        if text is not None:
            node.text = text
        return node
    task = ET.Element("{%s}Task" % namespace, {"version": "1.2"})
    triggers = child(task, "Triggers")
    logon = child(triggers, "LogonTrigger")
    child(logon, "Enabled", "true")
    child(logon, "UserId", identity)
    trigger = child(triggers, "TimeTrigger")
    repeat = child(trigger, "Repetition")
    child(repeat, "Interval", "PT1M")
    child(repeat, "StopAtDurationEnd", "false")
    child(trigger, "StartBoundary", datetime.now().replace(microsecond=0).isoformat())
    child(trigger, "Enabled", "true")
    principals = child(task, "Principals")
    principal = child(principals, "Principal", id="Author")
    child(principal, "UserId", identity)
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
        message = result.stderr.strip() or result.stdout.strip()
        if "access is denied" in message.lower() or "拒绝访问" in message:
            return _install_startup_watchdog(root, name, message)
        raise RuntimeError(message)
    result = {"name": name, "backend": "scheduler", "enabled": True}
    write_json(marker, result)
    if previous_setting.get("backend") == "startup":
        shortcut = startup_directory() / (name + ".lnk")
        shortcut.resolve().relative_to(startup_directory().resolve())
        shortcut.unlink(missing_ok=True)
    return result


def console_python():
    """恢复检查可能由 pythonw 启动，业务窗口始终使用控制台解释器。"""
    executable = Path(sys.executable)
    return str(executable.with_name("python.exe")) if executable.name.lower() == "pythonw.exe" else str(executable)


def current_user_identity():
    """取得当前访问令牌的域账号，避免裸用户名歧义。"""
    import ctypes
    from ctypes import wintypes
    security = ctypes.WinDLL("secur32", use_last_error=True)
    function = security.GetUserNameExW
    function.argtypes = (wintypes.ULONG, wintypes.LPWSTR, ctypes.POINTER(wintypes.ULONG))
    size = wintypes.ULONG()
    function(2, None, ctypes.byref(size))
    if not size.value:
        raise ctypes.WinError(ctypes.get_last_error())
    buffer = ctypes.create_unicode_buffer(size.value)
    if not function(2, buffer, ctypes.byref(size)):
        raise ctypes.WinError(ctypes.get_last_error())
    return buffer.value


def startup_directory():
    return Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def _install_startup_watchdog(root, name, reason):
    """任务计划权限不足时，仅安装当前用户的登录启动项，不提升权限。"""
    directory = startup_directory()
    directory.mkdir(parents=True, exist_ok=True)
    shortcut = directory / (name + ".lnk")
    executable = Path(console_python())
    hidden = executable.with_name("pythonw.exe")
    target = str(hidden if hidden.is_file() else executable)
    arguments = subprocess.list2cmdline(["-B", "-m", "autobuy.supervisor", "--watch", str(root)])
    def literal(value):
        return "'" + str(value).replace("'", "''") + "'"
    script = (
        "$link=(New-Object -ComObject WScript.Shell).CreateShortcut(" + literal(shortcut) + ");"
        "$link.TargetPath=" + literal(target) + ";$link.Arguments=" + literal(arguments) + ";"
        "$link.WorkingDirectory=" + literal(root) + ";$link.WindowStyle=7;$link.Save()")
    result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                            capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError("计划任务权限不足，当前用户启动项也未安装成功: " +
                           (result.stderr.strip() or result.stdout.strip()))
    marker = root / "data" / ".autobuy_recovery_config.json"
    previous = read_json(marker)
    setting = {"name": name, "backend": "startup", "enabled": True, "reason": reason}
    write_json(marker, setting)
    watcher = read_json(root / "data" / ".autobuy_watchdog.json")
    if not owned_process(watcher):
        env = os.environ.copy()
        try:
            subprocess.Popen([console_python(), "-B", "-m", "autobuy.supervisor", "--watch", str(root)],
                cwd=str(root), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError:
            write_json(marker, dict(previous, enabled=False))
            shortcut.unlink(missing_ok=True)
            raise
    return setting


def watch(root):
    """当前用户登录后串行核验，停用恢复后自动退出。"""
    import logging
    from logging.handlers import RotatingFileHandler
    root = Path(root)
    marker = root / "data" / ".autobuy_recovery_config.json"
    try:
        with FileLock(root / "data" / ".autobuy_watchdog.lock"):
            path = root / "logs" / "miniqmt_autobuy_recovery.log"
            path.parent.mkdir(parents=True, exist_ok=True)
            logger = logging.getLogger("miniqmt_autobuy_recovery")
            handler = RotatingFileHandler(str(path), maxBytes=config.AUTOBUY_LOG_MAX_BYTES,
                                          backupCount=config.AUTOBUY_LOG_BACKUP_COUNT, encoding="utf-8")
            handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
            logger.addHandler(handler)
            logger.setLevel(logging.INFO)
            logger.propagate = False
            write_json(root / "data" / ".autobuy_watchdog.json",
                       {"pid": os.getpid(), "process_token": process_token(os.getpid())})
            previous = None
            try:
                while (read_json(marker).get("enabled")
                       and read_json(marker).get("backend") == "startup"):
                    try:
                        message = recover(root)
                    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
                        message = "恢复检查暂未完成: " + str(exc)
                    if message != previous:
                        logger.info(message)
                        previous = message
                    threading.Event().wait(config.AUTOBUY_RECOVERY_CHECK_SECONDS)
            finally:
                logger.removeHandler(handler)
                handler.close()
        return 0
    except BlockingIOError:
        return 0


def request_prewarm(root):
    """只提交行情请求，当前服务在安全时段串行处理。"""
    root = Path(root)
    state = read_json(root / "data" / ".autobuy_status.json")
    if (not owned_process(state) or state.get("strategy") not in ("sector_pullback", "chan_f6b")
            or state.get("manual") or state.get("control_protocol") != 1
            or state.get("phase") in ("stopped", "failed")
            or read_json(root / "data" / ".autobuy_control.json").get("desired_running") is False):
        raise RuntimeError("当前服务不支持在线尾盘预热，请停止并重新启动尾盘服务")
    path = root / "data" / ".autobuy_prewarm.json"
    with FileLock(root / "data" / ".autobuy_prewarm.lock"):
        request = read_json(path)
        if request.get("status") not in ("pending", "running", "retry_wait"):
            request = {"id": uuid.uuid4().hex, "status": "pending",
                       "created_at": datetime.now().isoformat()}
            write_json(path, request)
    return request


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] != "--watch":
        raise SystemExit("用法: python -m autobuy.supervisor --watch 项目目录")
    raise SystemExit(watch(sys.argv[2]))
