"""
miniQMT 总控制台后端（被 miniqmt.bat 调用）。

子命令:
  menu                       交互式菜单（分页：首页=日常运行，[1]/[2]/[3] 进二级页）
  list                       列出 account_config.json 中所有账号
  status                     查看每个账号的进程运行状态
  start [--accounts a,b] [--simulation]   启动账号（默认全部）
  stop  [--accounts a,b] [--force] [--timeout N]   停止账号
  setup-wizard              首次部署向导：检查环境并生成本机配置骨架
  check-env                  检查 Python 版本与核心依赖
  install-deps               安装依赖，缺少 pip 时自动使用 uv
  check-config               校验 account_config.json 的合法性与 qmt_path 存在性
  git-pull                   拉取最新代码
  xqm-start                  启动 xtquant_manager 网关
  xqm-stop                   停止 xtquant_manager 网关
  xqm-status                 查看 xtquant_manager 运行状态
  xqm-backend                预览或停机应用账号后端配置
  xqm-ipc-status             只读核对账号 IPC 文件
  xqm-request                按原 request_id 只读查询回执
  xqm-ui                     在浏览器打开 web2.0/1.0 界面
  autobuy-start              启动自动买入服务（实盘）
  autobuy-simulate           启动自动买入服务（模拟，不下单）
  autobuy-stop               停止自动买入服务
  autobuy-status             查看自动买入服务状态
  autobuy-log                查看自动买入服务日志
  autobuy-market-status      只读检查行情冷却及历史服务
  autobuy-market-check       只读验证行情，支持 --gateway / --fail-first-node
  autobuy-history-serve      前台运行本机历史服务（不启动交易）
  settlement-migrate         交割单数据库迁移（建新表 + 扩展 trade_records）※需先停机
  settlement-backfill        历史回填（account/标签/时间来源/手续费）※需先停机
  settlement-import          导入券商对账单，回填真实成交时间 ※需先停机
  settlement-export          导出标准交割单（只读）

进程跟踪:
  main.py 启动时自己把 PID 写到 data_<account_id>/pid.txt；
  本脚本通过该文件定位进程，写 stop_signal 走优雅关闭，超时则 taskkill。
"""

from __future__ import annotations

import argparse
import builtins
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

_BUILTIN_PRINT = builtins.print


def _configure_stdio_encoding() -> None:
    """尽量让旧 Windows 控制台可输出中文；失败时交给安全 print 兜底。"""
    os.environ.setdefault("PYTHONIOENCODING", "utf-8:replace")
    for stream in (sys.stdout, sys.stderr):
        if stream is None:
            continue
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def _safe_console_text(value, encoding: str | None) -> str:
    text = str(value)
    encoding = encoding or "utf-8"
    try:
        return text.encode(encoding, errors="replace").decode(encoding, errors="replace")
    except LookupError:
        return text.encode("utf-8", errors="replace").decode("utf-8", errors="replace")


def print(*args, **kwargs):  # noqa: A001 - 本模块内统一兜底控制台输出
    try:
        _BUILTIN_PRINT(*args, **kwargs)
        return
    except UnicodeError:
        pass
    except (OSError, ValueError):
        return

    file = kwargs.get("file") or sys.stdout
    encoding = getattr(file, "encoding", None)
    safe_args = tuple(_safe_console_text(arg, encoding) for arg in args)
    safe_kwargs = dict(kwargs)
    for key in ("sep", "end"):
        if key in safe_kwargs and safe_kwargs[key] is not None:
            safe_kwargs[key] = _safe_console_text(safe_kwargs[key], encoding)
    try:
        _BUILTIN_PRINT(*safe_args, **safe_kwargs)
    except Exception:
        pass


def input(prompt=""):  # noqa: A001 - 复用安全 print 输出交互提示
    if prompt:
        print(prompt, end="")
    return builtins.input()


_configure_stdio_encoding()

PROJECT_ROOT = Path(__file__).resolve().parent.parent
# 与 main.py 保持相同的导入路径，确保 CLI 能检查仓库自带的 xtquant。
sys.path.insert(0, str(PROJECT_ROOT))
CONFIG_PATH  = PROJECT_ROOT / "account_config.json"
ENV_PATH     = PROJECT_ROOT / ".env"
STOCK_POOL_PATH = PROJECT_ROOT / "stock_pool.json"
XQM_CONFIG_PATH = PROJECT_ROOT / "xtquant_manager_config.json"
MAIN_PY      = PROJECT_ROOT / "main.py"
WEB_MODE_PREF = PROJECT_ROOT / "data" / ".web_mode"

SUPPORTED_PYTHON_MIN = (3, 8)
SUPPORTED_PYTHON_MAX = (3, 11)  # 仓库内 xtquant 二进制当前覆盖到 cp311
FLASK_DEFAULT_PORT = 5000


# ---------------------------------------------------------------------------
# Web 模式偏好（记忆用户最后选择的 web1.0/2.0）
# ---------------------------------------------------------------------------
def _load_web_mode_pref() -> str:
    """读取用户上次选择的 Web 模式，返回 "1" 或 "2"，默认 "1"。"""
    try:
        if WEB_MODE_PREF.exists():
            val = WEB_MODE_PREF.read_text(encoding="ascii").strip()
            if val in ("1", "2"):
                return val
    except Exception:
        pass
    return "1"


def _save_web_mode_pref(web2: bool) -> None:
    """保存用户 Web 模式选择。"""
    data_dir = WEB_MODE_PREF.parent
    if not data_dir.exists():
        data_dir.mkdir(parents=True, exist_ok=True)
    WEB_MODE_PREF.write_text("2" if web2 else "1", encoding="ascii")


# ---------------------------------------------------------------------------
# Account / process helpers
# ---------------------------------------------------------------------------
def load_accounts() -> list[dict]:
    if not CONFIG_PATH.exists():
        print(f"[错误] 找不到配置文件: {CONFIG_PATH}")
        sys.exit(2)
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    accounts = cfg.get("accounts") or []
    if not accounts:
        accounts = [{
            "account_id":   cfg.get("account_id", ""),
            "account_type": cfg.get("account_type", "STOCK"),
            "qmt_path":     cfg.get("qmt_path", ""),
            **{key: cfg[key] for key in ("backend", "ipc_root") if key in cfg},
        }]
    return [a for a in accounts if a.get("account_id")]


def pid_file_for(account_id: str) -> Path:
    return PROJECT_ROOT / f"data_{account_id}" / "pid.txt"


def read_pid(account_id: str) -> int | None:
    p = pid_file_for(account_id)
    if not p.exists():
        return None
    try:
        return int(p.read_text(encoding="ascii").strip())
    except (ValueError, OSError):
        return None


def pid_alive(pid: int) -> bool:
    """Windows 上用 tasklist 判断 PID 是否存活。"""
    if not pid:
        return False
    try:
        r = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            capture_output=True, text=True, timeout=5,
        )
        return str(pid) in r.stdout
    except Exception:
        return False


def _process_command_line(pid: int | str) -> str:
    pid_text = str(pid).strip()
    if not pid_text.isdigit():
        return ""

    try:
        r = subprocess.run(
            ["wmic", "process", "where", f"ProcessId={pid_text}", "get", "CommandLine", "/value"],
            capture_output=True, text=True, timeout=5,
        )
        for line in r.stdout.splitlines():
            line = line.strip()
            if line.startswith("CommandLine="):
                return line.split("=", 1)[1].strip()
    except Exception:
        pass

    if sys.platform == "win32":
        try:
            ps = (
                f"$p = Get-CimInstance Win32_Process -Filter \"ProcessId = {pid_text}\"; "
                "if ($p) { $p.CommandLine }"
            )
            r = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps],
                capture_output=True, text=True, timeout=5,
            )
            return r.stdout.strip()
        except Exception:
            pass
    return ""


def _port_listener_pids(port: int) -> list[int]:
    try:
        r = subprocess.run(
            ["netstat", "-ano"], capture_output=True, text=True, timeout=5
        )
    except Exception:
        return []

    pids: list[int] = []
    for line in r.stdout.splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[0].upper() != "TCP":
            continue
        local_address = parts[1]
        state = parts[-2].upper()
        raw_pid = parts[-1]
        if (
            state != "LISTENING"
            or not local_address.endswith(f":{port}")
            or not raw_pid.isdigit()
        ):
            continue
        pid = int(raw_pid)
        if pid not in pids:
            pids.append(pid)
    return pids


def filter_accounts(accounts: list[dict], selection: str | None) -> list[dict]:
    if not selection:
        return accounts
    wanted = {x.strip() for x in selection.split(",") if x.strip()}
    picked = [a for a in accounts if a["account_id"] in wanted]
    missing = wanted - {a["account_id"] for a in picked}
    if missing:
        print(f"[警告] 未找到账号: {', '.join(missing)}")
    return picked


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------
def cmd_list(_args) -> int:
    accounts = load_accounts()
    if not accounts:
        print("(account_config.json 中没有有效账号)")
        return 0
    print(f"{'#':<3} {'账号 ID':<14} {'Web 端口':<8} {'QMT 路径'}")
    print("-" * 70)
    base_port = _flask_base_port()
    for i, a in enumerate(accounts):
        print(f"{i+1:<3} {a['account_id']:<14} :{base_port + i:<7} {a.get('qmt_path','')}")
    return 0


def _account_flask_port(acc_id: str, all_ids=None) -> int:
    """账号的 Flask 端口。规则与 config._apply_account_overrides 一致：
    WEB_SERVER_PORT + 账号在 account_config.json 中的索引。"""
    base_port = _flask_base_port()
    if all_ids is None:
        all_ids = [a["account_id"] for a in load_accounts()]
    try:
        return base_port + all_ids.index(acc_id)
    except ValueError:
        return base_port


def _is_port_in_use(port: int) -> bool:
    """端口是否已被监听。用 connect 探测而非 netstat —— 更快且不依赖外部命令。"""
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.3)
    try:
        return s.connect_ex(("127.0.0.1", port)) == 0
    except OSError:
        return False
    finally:
        s.close()


def _is_miniqmt_main_process(pid: int | str) -> bool:
    cmdline = _process_command_line(pid).replace("\\", "/").lower()
    if not cmdline:
        return False
    main_path = str(MAIN_PY).replace("\\", "/").lower()
    project_root = str(PROJECT_ROOT).replace("\\", "/").lower()
    return main_path in cmdline or (project_root in cmdline and "main.py" in cmdline)


def _account_pid_from_port(acc_id: str, all_ids=None) -> int | None:
    port = _account_flask_port(acc_id, all_ids)
    pids: list[int] = []
    for pid in _port_listener_pids(port):
        if pid_alive(pid) and _is_miniqmt_main_process(pid) and pid not in pids:
            pids.append(pid)
    if len(pids) == 1:
        return pids[0]
    return None


def _detect_running_web_port() -> tuple[int | None, str]:
    """探测当前在跑的主程序 Flask 端口，供 autobuy 直接对接。

    cfg 里的 base_url 是静态配置(默认 :5000)，而实际端口由 WEB_SERVER_PORT
    环境变量/.env + 账号索引决定(用户环境实测为 50000)，两者常常不一致。
    因此按账号顺序探测真实在监听的端口，避免 autobuy 连到不存在的端口。

    返回 (端口, 说明)；无账号在运行时返回 (None, 原因)。
    """
    try:
        accounts = load_accounts()
    except Exception as e:
        return None, f"读取账号配置失败: {e}"
    if not accounts:
        return None, "account_config.json 中没有账号"

    all_ids = [a["account_id"] for a in accounts]
    for acc_id in all_ids:
        pid, source = _resolve_account_process(acc_id, all_ids)
        if pid is None or source == "stale":
            continue
        port = _account_flask_port(acc_id, all_ids)
        if _is_port_in_use(port):
            return port, f"账号 {acc_id} (PID={pid})"

    # 没有识别到在跑的账号，再退一步直接看基准端口是否被占用
    base = _flask_base_port()
    if _is_port_in_use(base):
        return base, "基准端口正在监听(未匹配到具体账号)"
    return None, "未检测到运行中的主程序"


def _resolve_account_process(acc_id: str, all_ids=None, cleanup_stale: bool = False) -> tuple[int | None, str]:
    pid = read_pid(acc_id)
    if pid is not None:
        if pid_alive(pid):
            return pid, "pid"
        if cleanup_stale:
            pid_file_for(acc_id).unlink(missing_ok=True)
        port_pid = _account_pid_from_port(acc_id, all_ids)
        if port_pid is not None:
            return port_pid, f"port:{_account_flask_port(acc_id, all_ids)}"
        return pid, "stale"

    port_pid = _account_pid_from_port(acc_id, all_ids)
    if port_pid is not None:
        return port_pid, f"port:{_account_flask_port(acc_id, all_ids)}"
    return None, "missing"


def cmd_start(args, web2: bool = False) -> int:
    accounts = filter_accounts(load_accounts(), args.accounts)
    if not accounts:
        print("[错误] 没有可启动的账号")
        return 1

    python_exe = sys.executable
    if not MAIN_PY.exists():
        print(f"[错误] 找不到 main.py: {MAIN_PY}")
        return 1

    all_ids = [a["account_id"] for a in load_accounts()]
    flask_base_port = _flask_base_port()

    started = 0
    for acc in accounts:
        acc_id   = acc["account_id"]
        qmt_path = acc.get("qmt_path", "")

        # 已运行检查
        existing = read_pid(acc_id)
        if existing and pid_alive(existing):
            print(f"  ⊘ 账号 {acc_id} 已在运行 (PID={existing})，跳过")
            continue

        # 准备 data 目录、删旧 pid 文件
        data_dir = PROJECT_ROOT / f"data_{acc_id}"
        data_dir.mkdir(exist_ok=True)
        pf = pid_file_for(acc_id)
        if pf.exists():
            try:
                pf.unlink()
            except OSError:
                pass

        # 用 CREATE_NEW_CONSOLE 在新窗口启动 python.exe；
        # Popen.pid 就是 python 真实 PID（main.py 启动后会用同样的 PID 改写 pid.txt）
        env = os.environ.copy()
        env["QMT_ACCOUNT_ID"] = acc_id
        env["QMT_PATH"]       = qmt_path
        env["WEB_SERVER_PORT"] = str(flask_base_port)
        # 显式锁定模式：菜单 [7] 启动 = 实盘 (false)，菜单 [8] 启动 = 模拟 (true)。
        # 避免 config.py 默认值在两个进程"不一致"——以前曾出现基础端口实盘 /
        # 基础端口+1 模拟混搭的局面。
        env["ENABLE_SIMULATION_MODE"] = "true" if args.simulation else "false"

        flask_note = ""
        if getattr(args, "web2", False):
            # web2.0 模式下仍需要 Flask：网关靠反向调用它读取
            # ENABLE_AUTO_OPERATION 等只存在于主进程内存、不持久化的开关。
            # 端口已被占用说明该账号的 Flask 已在跑（或端口被别的程序占了），
            # 此时跳过启动避免端口冲突。
            port = _account_flask_port(acc_id, all_ids)
            if _is_port_in_use(port):
                env["QMT_NO_FLASK"] = "1"
                flask_note = f"  Flask={port}(已在运行,跳过)"
            else:
                flask_note = f"  Flask={port}(本机)"

        creationflags = 0x00000010  # CREATE_NEW_CONSOLE
        try:
            proc = subprocess.Popen(
                [python_exe, str(MAIN_PY), "--account-id", acc_id],
                cwd=str(PROJECT_ROOT),
                env=env,
                creationflags=creationflags,
                close_fds=True,
            )
        except OSError as e:
            print(f"  ✗ 启动账号 {acc_id} 失败: {e}")
            continue

        # 兜底写入 PID（main.py 启动后会自己再写一次，确保即使早期崩溃也能跟踪）
        try:
            pf.write_text(str(proc.pid), encoding="ascii")
        except OSError:
            pass

        mode = "模拟" if args.simulation else "实盘"
        print(f"  ✓ 已启动 {acc_id}  PID={proc.pid}  模式={mode}  QMT={qmt_path}{flask_note}")
        started += 1
        time.sleep(0.8)  # 错开启动，避免 QMT 客户端初始化竞争

    print(f"\n共启动 {started}/{len(accounts)} 个账号。Web 端口从 {flask_base_port} 开始按账号顺序分配（绑定 127.0.0.1，仅本机访问）。")
    return 0


def _request_graceful_stop(acc_id: str, pid: int) -> bool:
    """请求账号进程优雅退出：写停止信号文件。

    Windows 下 CREATE_NEW_CONSOLE 创建的进程有独立控制台，
    GenerateConsoleCtrlEvent 可能误打到当前 miniqmt.bat 控制台并触发
    "Terminate batch job" 提示。因此这里只使用文件信号：
    写 data_<id>/stop_signal 文件 → main.py 主循环 1 秒内检测到并退出。

    Returns:
        True 表示已写入信号文件。
    """
    # 主路径：写信号文件
    signal_file = PROJECT_ROOT / f"data_{acc_id}" / "stop_signal"
    try:
        signal_file.parent.mkdir(exist_ok=True)
        signal_file.write_text(str(pid), encoding="ascii")
    except OSError:
        return False

    return True


def cmd_stop(args) -> int:
    all_accounts = load_accounts()
    accounts = filter_accounts(all_accounts, args.accounts)
    all_ids = [a["account_id"] for a in all_accounts]

    # ── 阶段 1：收集存活进程 ──
    targets: list[tuple[str, int, str]] = []  # (account_id, pid, source)
    for acc in accounts:
        acc_id = acc["account_id"]
        pid, source = _resolve_account_process(acc_id, all_ids, cleanup_stale=True)
        if pid is None:
            print(f"[{acc_id}] 无 pid.txt，且未发现账号 Web 端口进程，跳过（可能未启动）")
            continue
        if source == "stale":
            print(f"[{acc_id}] PID={pid} 已不存在，已清理 pid.txt")
            continue
        if source.startswith("port:"):
            port = source.split(":", 1)[1]
            print(f"[{acc_id}] 无有效 pid.txt，通过 Web 端口 {port} 找到 PID={pid}")
        targets.append((acc_id, pid, source))

    if not targets:
        print("没有需要停止的账号进程。")
        return 0

    # ── 阶段 2：向所有进程写停止信号（批量，不等待） ──
    # 必须先全部发完再等待退出，避免前一个账号等待超时时后面的账号还未被通知。
    stop_signal_sent: list[tuple[str, int]] = []
    for acc_id, pid, source in targets:
        source_note = "（端口兜底）" if source.startswith("port:") else ""
        print(f"[{acc_id}] 准备停止 PID={pid}{source_note}")
        if not args.force:
            if _request_graceful_stop(acc_id, pid):
                print(f"  ✓ 已发送停止信号")
                stop_signal_sent.append((acc_id, pid))
            else:
                print(f"  ⚠ 停止信号发送失败，稍后强制结束")
        else:
            print(f"  跳过停止信号（--force 模式）")

    # ── 阶段 3：等待已收到停止信号的进程退出 ──
    deadline = time.time() + args.timeout
    exited: set[int] = set()
    while time.time() < deadline and len(exited) < len(stop_signal_sent):
        for acc_id, pid in stop_signal_sent:
            if pid in exited:
                continue
            if not pid_alive(pid):
                exited.add(pid)
                print(f"  ✓ [{acc_id}] PID={pid} 已退出")
        if len(exited) < len(stop_signal_sent):
            time.sleep(1)

    # ── 阶段 4：对未退出的进程强制结束 ──
    stopped = 0
    for acc_id, pid, _source in targets:
        if pid_alive(pid):
            print(f"  → [{acc_id}] PID={pid} 强制结束（taskkill /T /F）")
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                           capture_output=True)
            time.sleep(0.3)
        pid_file_for(acc_id).unlink(missing_ok=True)
        stopped += 1

    print(f"\n共停止 {stopped} 个账号进程。")
    return 0


# ---------------------------------------------------------------------------
# Deployment / environment helpers
# ---------------------------------------------------------------------------
REQUIREMENTS_FILE = PROJECT_ROOT / "utils" / "requirements.txt"

# 核心 PyPI 依赖：pip 能装的（xtquant 是 QMT 客户端附带，单独标注）
CORE_DEPS = [
    "pandas", "numpy", "flask", "flask_cors", "mootdx",
    "marshmallow", "requests", "dotenv", "colorama",
]
XQM_DEPS = [
    "fastapi", "uvicorn", "pydantic",
]
RPC_DEPS = ["redis"]
# 需要特殊处理的依赖：通过 QMT 客户端自带的 SDK 安装
SPECIAL_DEPS = ["xtquant"]

QMT_PATH_CANDIDATES = [
    r"C:/QMT/userdata_mini",
    r"C:/QMT1/userdata_mini",
    r"C:/QMT2/userdata_mini",
    r"C:/光大证券金阳光QMT实盘/userdata_mini",
    r"D:/QMT/userdata_mini",
    r"D:/QMT1/userdata_mini",
    r"D:/QMT2/userdata_mini",
    r"D:/光大证券金阳光QMT实盘/userdata_mini",
]

DEFAULT_ENV_TEXT = """# miniQMT 本机环境配置
# 说明：空值表示未启用或不校验；不要把真实 token 提交到仓库。
QMT_API_TOKEN=
TUSHARE_TOKEN=
ENABLE_TUSHARE_DATA_SOURCE=false
# web1.0 Flask 基础端口，默认 5000；多账号会按账号顺序递增
# WEB_SERVER_PORT=5000
# XtQuantManager HTTP 网关默认仅本机访问；局域网访问前先设置 token
XQM_HOST=127.0.0.1
# XtQuantManager HTTP 服务端口（web2.0 网关），默认 8888
# XQM_PORT=8888
ENABLE_XTQUANT_MANAGER=false
ENABLE_QMT_IPC_FALLBACK=false
ENABLE_QMT_RPC_FALLBACK=false
QMT_RPC_TRANSPORT=redis
QMT_RPC_REDIS_HOST=127.0.0.1
QMT_RPC_REDIS_PORT=6379
QMT_RPC_REDIS_DB=5
QMT_RPC_REDIS_PASSWORD=
QMT_RPC_ALLOW_ORDER=false
"""


def check_python_env() -> dict:
    """返回 Python 版本与核心依赖检查结果。

    Returns:
        {
          "python": "3.9.x",
          "executable": "...",
          "python_supported": True,
          "python_issue": "",
          "missing": ["pandas", ...],          # pip 可装的缺失模块
          "xqm_missing": ["fastapi", ...],      # web2.0 网关依赖
          "rpc_missing": ["redis"],             # 大QMT RPC 依赖
          "special_missing": ["xtquant", ...], # 缺失或原生模块不可用的 SDK
          "special_issues": {"xtquant": "..."}, # 不可用的具体原因
        }
    """
    import importlib
    major_minor = sys.version_info[:2]
    python_supported = SUPPORTED_PYTHON_MIN <= major_minor <= SUPPORTED_PYTHON_MAX
    python_issue = ""
    if major_minor < SUPPORTED_PYTHON_MIN:
        python_issue = (
            f"当前 Python {major_minor[0]}.{major_minor[1]} 低于最低要求 "
            f"{SUPPORTED_PYTHON_MIN[0]}.{SUPPORTED_PYTHON_MIN[1]}"
        )
    elif major_minor > SUPPORTED_PYTHON_MAX:
        python_issue = (
            f"当前 Python {major_minor[0]}.{major_minor[1]} 高于已验证范围 "
            f"{SUPPORTED_PYTHON_MAX[0]}.{SUPPORTED_PYTHON_MAX[1]}"
        )
    info = {
        "python": ".".join(map(str, sys.version_info[:3])),
        "executable": sys.executable,
        "python_supported": python_supported,
        "python_issue": python_issue,
        "missing": [],
        "xqm_missing": [],
        "rpc_missing": [],
        "special_missing": [],
        "special_issues": {},
    }
    for mod in CORE_DEPS:
        try:
            importlib.import_module(mod)
        except Exception:
            info["missing"].append(mod)
    for mod in XQM_DEPS:
        try:
            importlib.import_module(mod)
        except Exception:
            info["xqm_missing"].append(mod)
    for mod in RPC_DEPS:
        try:
            importlib.import_module(mod)
        except Exception:
            info["rpc_missing"].append(mod)
    for mod in SPECIAL_DEPS:
        try:
            if mod == "xtquant":
                if sys.platform != "win32":
                    raise ImportError("xtquant 原生 SDK 仅支持 Windows")
                importlib.import_module("xtquant.xtdata")
                importlib.import_module("xtquant.xttrader")
            else:
                importlib.import_module(mod)
        except Exception as e:
            info["special_missing"].append(mod)
            info["special_issues"][mod] = str(e)
    return info


def discover_qmt_paths(candidates: list[str] | None = None) -> list[str]:
    """在常见安装位置里寻找 QMT 的 userdata_mini 目录。"""
    found: list[str] = []
    seen: set[str] = set()
    for raw_path in candidates or QMT_PATH_CANDIDATES:
        path = Path(os.path.expandvars(raw_path)).expanduser()
        key = str(path).lower()
        if key in seen:
            continue
        seen.add(key)
        if path.exists() and path.is_dir():
            found.append(str(path))
    return found


def build_account_config(
    account_id: str,
    qmt_path: str,
    account_type: str = "STOCK",
) -> dict:
    """构造单账号 account_config.json，保持与项目现有示例兼容。"""
    return {
        "account_id": account_id.strip(),
        "account_type": (account_type.strip() or "STOCK").upper(),
        "qmt_path": qmt_path.strip(),
    }


def ensure_env_file(path: Path | None = None) -> tuple[bool, Path]:
    """确保 .env 存在；存在时不覆盖，避免误改用户 token。"""
    target = path or ENV_PATH
    if target.exists():
        return False, target
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(DEFAULT_ENV_TEXT, encoding="utf-8")
    return True, target


def ensure_stock_pool_file(path: Path | None = None) -> tuple[bool, Path]:
    """确保 stock_pool.json 存在；默认创建空股票池。"""
    target = path or STOCK_POOL_PATH
    if target.exists():
        return False, target
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("[]\n", encoding="utf-8")
    return True, target


def ensure_account_config_file(
    account_id: str,
    qmt_path: str,
    account_type: str = "STOCK",
    path: Path | None = None,
) -> tuple[bool, Path]:
    """确保 account_config.json 存在；存在时不覆盖。"""
    target = path or CONFIG_PATH
    if target.exists():
        return False, target
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = build_account_config(account_id, qmt_path, account_type)
    target.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return True, target


def check_account_config() -> dict:
    """校验 account_config.json：是否存在、JSON 合法、字段齐全、qmt_path 存在。

    Returns:
        {
          "file_exists": bool,
          "json_valid": bool,
          "error": "..." or None,
          "accounts": [
              {"account_id": "xxx", "qmt_path": "...",
               "qmt_path_exists": bool, "issues": [...]},
              ...
          ],
        }
    """
    result = {
        "file_exists": CONFIG_PATH.exists(),
        "json_valid": False,
        "error": None,
        "accounts": [],
    }
    if not result["file_exists"]:
        result["error"] = f"配置文件不存在: {CONFIG_PATH}"
        return result

    try:
        cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        result["json_valid"] = True
    except Exception as e:
        result["error"] = f"JSON 解析失败: {e}"
        return result

    accounts = cfg.get("accounts") or []
    if not accounts:
        # 单账号兼容
        accounts = [{
            "account_id":   cfg.get("account_id", ""),
            "account_type": cfg.get("account_type", "STOCK"),
            "qmt_path":     cfg.get("qmt_path", ""),
            **{key: cfg[key] for key in ("backend", "ipc_root") if key in cfg},
        }]

    seen_ids = set()
    for acc in accounts:
        issues = []
        acc_id   = acc.get("account_id", "")
        qmt_path = acc.get("qmt_path", "")
        if not acc_id:
            issues.append("缺少 account_id")
        elif acc_id in seen_ids:
            issues.append("account_id 重复")
        else:
            seen_ids.add(acc_id)
        backend = acc.get("backend", "xttrader")
        if backend not in ("xttrader", "ipc"):
            issues.append("backend 仅允许 xttrader 或 ipc")
        if backend != "ipc" and not qmt_path:
            issues.append("缺少 qmt_path")
        path_exists = bool(qmt_path) and os.path.exists(qmt_path)
        if backend != "ipc" and qmt_path and not path_exists:
            issues.append("qmt_path 不存在")
        result["accounts"].append({
            "account_id":      acc_id,
            "qmt_path":        qmt_path,
            "qmt_path_exists": path_exists,
            "issues":          issues,
        })
    return result


def cmd_check_env(_args) -> int:
    info = check_python_env()
    print(f"Python 版本 : {info['python']}")
    print(f"解释器路径  : {info['executable']}")
    if info["python_supported"]:
        print(
            f"版本范围    : ✓ 已验证范围 "
            f"{SUPPORTED_PYTHON_MIN[0]}.{SUPPORTED_PYTHON_MIN[1]}-"
            f"{SUPPORTED_PYTHON_MAX[0]}.{SUPPORTED_PYTHON_MAX[1]}"
        )
    else:
        print(f"版本范围    : ✗ {info['python_issue']}")
    print()
    if not info["missing"]:
        print("✓ PyPI 核心依赖全部已安装")
    else:
        print(f"✗ 缺失 {len(info['missing'])} 个 PyPI 依赖:")
        for m in info["missing"]:
            print(f"    - {m}")
        print(f"\n  执行菜单 [2] 自动安装，或手动运行:")
        print("    python scripts/_launcher.py install-deps")
    print()
    if not info["special_missing"]:
        print("✓ QMT SDK 的 xtdata/xttrader 导入检查通过（尚未验证 QMT 连接）")
    else:
        print("✗ QMT SDK 缺失或不可用:")
        for m in info["special_missing"]:
            issue = info.get("special_issues", {}).get(m, "需手动从 QMT 客户端目录安装")
            print(f"    - {m}: {issue}")
        print("    具体方法见 utils/INSTALL.md")
    print()
    if not info["xqm_missing"]:
        print("✓ web2.0 / xtquant_manager 依赖已安装")
    else:
        print("ℹ web2.0 / xtquant_manager 可选依赖未装:")
        for m in info["xqm_missing"]:
            print(f"    - {m}")
    if not info["rpc_missing"]:
        print("✓ 大QMT RPC 可选依赖已安装")
    else:
        print("ℹ 大QMT RPC 可选依赖未装:")
        for m in info["rpc_missing"]:
            print(f"    - {m}")
    return 0 if info["python_supported"] and not info["missing"] and not info["special_missing"] else 1


def cmd_setup_wizard(_args) -> int:
    """首次部署向导：只生成安全默认配置，不自动安装依赖或开启实盘自动交易。"""
    blockers: list[str] = []

    def ask(prompt: str) -> str:
        try:
            return input(prompt).strip()
        except (KeyboardInterrupt, EOFError):
            return ""

    print("=" * 64)
    print("                  miniQMT 首次部署向导")
    print("=" * 64)
    print("本向导只做环境体检和配置骨架生成，不会自动安装依赖、不会启动实盘、不会打开自动交易总开关。")
    print()

    print("—— 1/5 Python 与依赖体检 ——")
    info = check_python_env()
    print(f"Python 版本 : {info['python']}")
    print(f"解释器路径  : {info['executable']}")
    if info["python_supported"]:
        print("版本检查    : ✓ 通过")
    else:
        print(f"版本检查    : ✗ {info['python_issue']}")
        blockers.append(info["python_issue"])

    if info["missing"]:
        print(f"核心依赖    : ✗ 缺失 {', '.join(info['missing'])}")
        blockers.append("安装核心依赖: python scripts/_launcher.py install-deps")
    else:
        print("核心依赖    : ✓ 通过")

    if info["special_missing"]:
        print(f"QMT SDK     : ✗ 缺失或不可用 {', '.join(info['special_missing'])}")
        for issue in info.get("special_issues", {}).values():
            print(f"  {issue}")
        blockers.append("安装 xtquant：请按 utils/INSTALL.md 从 QMT 客户端目录配置")
    else:
        print("QMT SDK     : ✓ 通过")

    if info["xqm_missing"]:
        print(f"web2.0 网关 : ℹ 可选依赖未装 {', '.join(info['xqm_missing'])}")
    else:
        print("web2.0 网关 : ✓ 可用")
    if info["rpc_missing"]:
        print(f"大QMT RPC   : ℹ 可选依赖未装 {', '.join(info['rpc_missing'])}")
    else:
        print("大QMT RPC   : ✓ 可用")
    print()

    print("—— 2/5 本机 .env 安全默认值 ——")
    created, env_path = ensure_env_file()
    if created:
        print(f"✓ 已创建 {env_path}")
    else:
        print(f"✓ 已存在 {env_path}，未覆盖")
    print("  默认关闭 Tushare、IPC、RPC 与 RPC 下单权限；真实 token 后续按需填写。")
    print()

    print("—— 3/5 交易账号配置 ——")
    if CONFIG_PATH.exists():
        print(f"✓ 已存在 {CONFIG_PATH}，未覆盖")
        cfg_status = check_account_config()
        if not cfg_status["json_valid"]:
            blockers.append(f"修正 account_config.json: {cfg_status['error']}")
        else:
            bad_accounts = [
                acc for acc in cfg_status["accounts"]
                if acc["issues"]
            ]
            if bad_accounts:
                blockers.append("修正 account_config.json 中的账号 ID 或 qmt_path")
                for acc in bad_accounts:
                    print(f"  ✗ {acc['account_id'] or '<空账号>'}: {'; '.join(acc['issues'])}")
            else:
                print(f"  ✓ 检测到 {len(cfg_status['accounts'])} 个有效账号")
    else:
        found_paths = discover_qmt_paths()
        if found_paths:
            print("检测到可能的 QMT userdata_mini 目录：")
            for i, path in enumerate(found_paths, 1):
                print(f"  [{i}] {path}")
        else:
            print("未在常见位置自动发现 QMT userdata_mini 目录。")

        account_id = ask("请输入交易账号 ID（留空=暂不创建 account_config.json）: ")
        if account_id:
            account_type = ask("账号类型（默认 STOCK）: ") or "STOCK"
            default_qmt_path = found_paths[0] if found_paths else ""
            if default_qmt_path:
                qmt_path = ask(f"QMT userdata_mini 路径（留空使用 {default_qmt_path}）: ") or default_qmt_path
            else:
                qmt_path = ask("QMT userdata_mini 路径（例如 C:/QMT/userdata_mini，留空=暂不创建）: ")

            if qmt_path:
                ensure_account_config_file(account_id, qmt_path, account_type)
                print(f"✓ 已创建 {CONFIG_PATH}")
                if not Path(qmt_path).exists():
                    print("  ⚠ 当前路径不存在，后续请确认 QMT 安装目录。")
                    blockers.append("确认 account_config.json 中的 qmt_path 是否为真实 userdata_mini 目录")
            else:
                blockers.append("创建 account_config.json：需要交易账号 ID 和 QMT userdata_mini 路径")
                print("已跳过 account_config.json 创建。")
        else:
            blockers.append("创建 account_config.json：需要交易账号 ID 和 QMT userdata_mini 路径")
            print("已跳过 account_config.json 创建。")
    print()

    print("—— 4/5 股票池文件 ——")
    created, stock_pool_path = ensure_stock_pool_file()
    if created:
        print(f"✓ 已创建空股票池 {stock_pool_path}")
    else:
        print(f"✓ 已存在 {stock_pool_path}，未覆盖")
    print("  首次建议先保持空股票池，进入 Web 后再逐步添加。")
    print()

    print("—— 5/5 web2.0 网关配置 ——")
    if XQM_CONFIG_PATH.exists():
        print(f"✓ 已存在 {XQM_CONFIG_PATH}，未覆盖")
    elif CONFIG_PATH.exists():
        confirm = ask("是否生成 xtquant_manager_config.json（默认仅绑定 127.0.0.1）? [Y/n]: ")
        if confirm.lower() != "n":
            out_path = _ensure_xqm_config(host="127.0.0.1")
            if out_path:
                print("  ✓ 已生成本机访问配置；如需局域网访问，请设置 token 后再改 host。")
            else:
                print("  ⚠ 生成失败，请先检查 account_config.json。")
        else:
            print("已跳过 xtquant_manager_config.json 创建。")
    else:
        print("跳过：缺少 account_config.json。")
    print()

    print("=" * 64)
    print("下一步建议")
    print("=" * 64)
    if info["missing"]:
        print("1. 先安装核心依赖：菜单 [2] 或命令 python scripts/_launcher.py install-deps")
    else:
        print("1. 核心依赖已就绪，可跳过安装步骤。")
    print("2. 运行配置检查：菜单 [3] 或命令 python scripts/_launcher.py check-config")
    print("3. 首次启动建议使用模拟模式：菜单 [8]")
    print(f"4. web1.0 默认访问：http://127.0.0.1:{_flask_base_port()}")
    print("5. 确认 QMT 登录和模拟流程无误后，再考虑实盘与自动交易开关。")

    if blockers:
        print()
        print("仍需处理：")
        for item in blockers:
            print(f"  - {item}")
        return 1

    print()
    print("✓ 首次部署基础文件已就绪。")
    return 0


def cmd_install_deps(_args) -> int:
    if not REQUIREMENTS_FILE.exists():
        print(f"[错误] 找不到依赖文件: {REQUIREMENTS_FILE}")
        return 1
    if importlib.util.find_spec("pip") is not None:
        cmd = [sys.executable, "-m", "pip", "install", "-r", str(REQUIREMENTS_FILE)]
    else:
        uv_exe = shutil.which("uv")
        if not uv_exe:
            print("[错误] 当前 Python 没有 pip，且未找到 uv。请先运行:")
            print(f"  {subprocess.list2cmdline([sys.executable, '-m', 'ensurepip', '--upgrade'])}")
            return 1
        cmd = [uv_exe, "pip", "install", "--python", sys.executable,
               "-r", str(REQUIREMENTS_FILE)]
    print(f"将运行: {subprocess.list2cmdline(cmd)}")
    print("(xtquant 需使用与当前 Python 版本匹配的 QMT SDK)")
    print()
    try:
        rc = subprocess.call(cmd, cwd=str(PROJECT_ROOT))
    except OSError as e:
        print(f"[错误] 启动依赖安装器失败: {e}")
        return 1
    print()
    if rc == 0:
        print("✓ 安装完成")
    else:
        print(f"⚠ 依赖安装退出码 = {rc}，请检查安装日志及 QMT SDK 兼容性")
    return rc


def cmd_check_config(_args) -> int:
    r = check_account_config()
    if not r["file_exists"]:
        print(f"✗ {r['error']}")
        return 1
    if not r["json_valid"]:
        print(f"✗ {r['error']}")
        return 1

    print(f"配置文件: {CONFIG_PATH}")
    print(f"账号数量: {len(r['accounts'])}")
    print()
    print(f"{'#':<3} {'账号 ID':<14} {'QMT 路径':<32} {'状态'}")
    print("-" * 72)
    all_ok = True
    for i, acc in enumerate(r["accounts"], 1):
        path_disp = (acc["qmt_path"] or "(空)")[:32]
        if acc["issues"]:
            status = "✗ " + "; ".join(acc["issues"])
            all_ok = False
        else:
            status = "✓ OK"
        print(f"{i:<3} {acc['account_id']:<14} {path_disp:<32} {status}")
    print()
    return 0 if all_ok else 1


def cmd_git_pull(_args) -> int:
    git_dir = PROJECT_ROOT / ".git"
    if not git_dir.exists():
        print(f"[错误] {PROJECT_ROOT} 不是 git 仓库")
        return 1
    try:
        st = subprocess.run(
            ["git", "status", "-sb"], cwd=str(PROJECT_ROOT),
            capture_output=True, text=True, timeout=10,
        )
        print("当前状态:")
        print(st.stdout or "(无)")
    except FileNotFoundError:
        print("[错误] 找不到 git 命令，请确认已安装 Git for Windows")
        return 1
    print("\n执行: git pull")
    print("-" * 60)
    rc = subprocess.call(["git", "pull"], cwd=str(PROJECT_ROOT))
    print("-" * 60)
    if rc == 0:
        print("✓ 更新完成")
    else:
        print(f"✗ git pull 退出码 = {rc}")
    return rc


# ============================================================================
# XtQuantManager 网关管理
# ============================================================================
XQM_DEFAULT_HOST = "127.0.0.1"      # 默认仅绑定本机；局域网访问需显式设置 XQM_HOST
XQM_CLIENT_HOST  = "127.0.0.1"      # 客户端访问地址：本机健康检查/UI 打开（0.0.0.0 不能作客户端目标）
XQM_DEFAULT_PORT = 8888
XQM_MODULE = "xtquant_manager"
XQM_LOG_FILE = os.path.join("logs", "xqm_manager.log")
XQM_START_HEALTH_TIMEOUT = 15
XQM_PORT_RELEASE_TIMEOUT = 5.0
XQM_PORT_RELEASE_POLL_INTERVAL = 0.5


def _strip_env_value(value: str) -> str:
    value = str(value).strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        return value[1:-1]
    return value


def _env_value(key: str, default: str = "") -> str:
    value = os.environ.get(key)
    if value is not None and str(value).strip() != "":
        return _strip_env_value(value)
    return _read_env_key(key) or default


def _env_int(key: str, default: int, min_value=None, max_value=None) -> int:
    raw = _env_value(key)
    if not raw:
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return default
    if min_value is not None and value < min_value:
        return default
    if max_value is not None and value > max_value:
        return default
    return value


def _xqm_host() -> str:
    return _env_value("XQM_HOST", XQM_DEFAULT_HOST)


def _xqm_port() -> int:
    return _env_int("XQM_PORT", XQM_DEFAULT_PORT, 1, 65535)


def _flask_base_port() -> int:
    return _env_int("WEB_SERVER_PORT", FLASK_DEFAULT_PORT, 1, 65535)


def _xqm_log_file_setting() -> str:
    return _env_value("XQM_LOG_FILE", XQM_LOG_FILE)


def _get_lan_ip() -> str:
    """获取本机局域网 IP（用于菜单显示，方便用户从其他设备访问）。
    无网卡或失败时返回空字符串，调用方应做空值兼容。"""
    import socket
    try:
        # 用 UDP 连接外部地址触发路由选择（不真正发包）以获得首选出口 IP
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.2)
        try:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
        finally:
            s.close()
    except Exception:
        return ""


def _xqm_config_path() -> Path:
    local = XQM_CONFIG_PATH
    if local.exists():
        return local
    return PROJECT_ROOT / "xtquant_manager" / "standalone_config.py"


def _ensure_xqm_config(host: str = "0.0.0.0") -> Path | None:
    """从 account_config.json 自动生成 xtquant_manager_config.json。
    账号配置统一保留在 account_config.json，这里只生成网关运行参数。
    """
    config_path = CONFIG_PATH  # account_config.json
    if not config_path.exists():
        return None

    try:
        cfg = json.loads(config_path.read_text(encoding="utf-8"))
    except Exception:
        return None

    accounts = cfg.get("accounts") or []
    if not isinstance(accounts, list):
        accounts = []
    if not accounts:
        # 单账号兼容
        accounts = [cfg] if cfg.get("account_id") else []

    valid_accounts = [
        a for a in accounts
        if isinstance(a, dict) and a.get("account_id") and
           (a.get("backend", "xttrader") == "ipc" or a.get("qmt_path"))
    ]
    if not valid_accounts:
        return None

    # 构建 xtquant_manager 配置
    xqm_cfg = {
        "host": host,
        "port": _xqm_port(),
        "api_token": "",
        "rate_limit": 600,
        "enable_stop_profit": not any(a.get("backend") == "ipc" for a in valid_accounts),
    }

    out_path = XQM_CONFIG_PATH
    out_path.write_text(json.dumps(xqm_cfg, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"  ✓ 已生成 xtquant_manager 网关配置: {out_path}")
    print(f"    账号配置统一读取: {config_path}")
    return out_path


def _xqm_pid_file() -> Path:
    return PROJECT_ROOT / "data" / ".xqm_manager.pid"


def _xqm_read_pid() -> int | None:
    p = _xqm_pid_file()
    if not p.exists():
        return None
    try:
        return int(p.read_text(encoding="ascii").strip())
    except (ValueError, OSError):
        return None


def _xqm_log_file() -> Path:
    p = Path(_xqm_log_file_setting())
    return p if p.is_absolute() else PROJECT_ROOT / p


def _xqm_print_log_tail(line_count: int = 20) -> None:
    """启动失败时直接打印日志尾部，避免用户错过关键错误。"""
    log_file = _xqm_log_file()
    if not log_file.exists():
        print(f"  日志文件不存在: {log_file}")
        return
    try:
        lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
    except Exception as e:
        print(f"  读取日志失败: {e}")
        return

    tail = lines[-line_count:]
    if not tail:
        print(f"  日志文件为空: {log_file}")
        return

    print(f"  最近 {len(tail)} 行日志:")
    print("  " + "-" * 60)
    for line in tail:
        print(f"  {line}")


def _xqm_process_name(pid: str) -> str:
    try:
        import csv
        r = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            capture_output=True, text=True, timeout=5,
        )
        for row in csv.reader(r.stdout.splitlines()):
            if len(row) >= 2 and row[1] == str(pid):
                return row[0]
    except Exception:
        pass
    return ""


def _xqm_list_port_listeners(port: int = XQM_DEFAULT_PORT) -> list[dict]:
    listeners: list[dict] = []
    try:
        r = subprocess.run(
            ["netstat", "-ano"], capture_output=True, text=True, timeout=5
        )
    except Exception:
        return listeners

    seen: set[tuple[str, str]] = set()
    for line in r.stdout.splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[0].upper() != "TCP":
            continue
        local_address = parts[1]
        state = parts[-2].upper()
        pid = parts[-1]
        if state != "LISTENING" or not local_address.endswith(f":{port}"):
            continue
        key = (local_address, pid)
        if key in seen:
            continue
        seen.add(key)
        listeners.append({
            "protocol": parts[0],
            "local_address": local_address,
            "pid": pid,
            "process_name": _xqm_process_name(pid),
        })
    return listeners


def _xqm_is_port_in_use(port: int = XQM_DEFAULT_PORT) -> bool:
    try:
        r = subprocess.run(
            ["netstat", "-ano"], capture_output=True, text=True, timeout=5
        )
        return any(f":{port} " in line and "LISTENING" in line for line in r.stdout.splitlines())
    except Exception:
        return False


def _xqm_wait_port_free(port: int = XQM_DEFAULT_PORT, timeout: float = XQM_PORT_RELEASE_TIMEOUT) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not _xqm_is_port_in_use(port):
            return True
        time.sleep(XQM_PORT_RELEASE_POLL_INTERVAL)
    return not _xqm_is_port_in_use(port)


def _xqm_print_port_conflict(port: int) -> None:
    print(f"  ✗ 端口 {port} 已被占用，xtquant_manager 未启动")
    listeners = _xqm_list_port_listeners(port)
    if listeners:
        print("  占用进程:")
        for item in listeners:
            name = item.get("process_name") or "未知进程"
            print(f"    - PID={item['pid']}  进程={name}  地址={item['local_address']}")
    else:
        print("  未能通过 netstat 获取占用进程详情。")
    print("  处理建议:")
    print("    1. 如果这是旧网关进程，请先用菜单 [e] 停止，或用 [h] 重启")
    print("    2. 如果是其他程序，请关闭占用进程后再用 [d] 启动")
    print("    3. 如需换端口，请修改 .env 中的 XQM_PORT；临时生效可执行: set XQM_PORT=8890")


def _xqm_health_check(host: str = XQM_CLIENT_HOST, port: int = XQM_DEFAULT_PORT) -> bool:
    """对运行中的服务做健康检查。
    注意：host 必须是可作客户端目标的地址（127.0.0.1/本机 IP）；
    0.0.0.0 是绑定地址、不能作客户端目标——若传入 0.0.0.0 自动改用 127.0.0.1。"""
    if host in ("0.0.0.0", "::", ""):
        host = XQM_CLIENT_HOST
    import urllib.request
    try:
        req = urllib.request.Request(f"http://{host}:{port}/api/v1/health", method="GET")
        resp = urllib.request.urlopen(req, timeout=3)
        return resp.status == 200
    except Exception:
        return False


def _xqm_access_urls(bind_host: str, port: int) -> str:
    """构造访问地址显示文本。
    bind_host=0.0.0.0 时同时列出本机和局域网两个 URL，方便用户复制；
    否则按绑定地址显示。"""
    if bind_host in ("0.0.0.0", "::", ""):
        lan_ip = _get_lan_ip()
        local = f"http://{XQM_CLIENT_HOST}:{port}"
        if lan_ip and lan_ip != XQM_CLIENT_HOST:
            return f"{local}  (本机)  |  http://{lan_ip}:{port}  (局域网)"
        return f"{local}  (绑定 0.0.0.0：全部网卡可达)"
    return f"http://{bind_host}:{port}"


def _xqm_accounts(account_id=None):
    accounts = load_accounts()
    if account_id:
        selected = [row for row in accounts if str(row["account_id"]) == str(account_id)]
        if not selected:
            raise ValueError("账号不在本地 account_config.json 中")
        return selected
    return accounts


def _xqm_configuration_blocked(accounts):
    """配置切换前确认服务停止，并保留本地未知请求保护。"""
    if _xqm_is_port_in_use(_xqm_port()):
        print("  ✗ 请先停止网关，再应用后端配置")
        return True
    all_ids = [row["account_id"] for row in load_accounts()]
    import config as settings
    import hashlib
    import sqlite3
    directory = Path(settings.XQM_REQUEST_DATA_DIR)
    if not directory.is_absolute():
        directory = PROJECT_ROOT / directory
    for account in accounts:
        account_id = str(account["account_id"])
        pid, _ = _resolve_account_process(account_id, all_ids, cleanup_stale=False)
        if pid is not None:
            print(f"  ✗ 请先停止账号 {account_id} 的主程序")
            return True
        database = directory / (hashlib.sha256(account_id.encode("utf-8")).hexdigest() + ".db")
        if not database.exists():
            continue
        try:
            from xtquant_manager.request_store import TERMINAL_STATUSES
            connection = sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)
            try:
                placeholders = ",".join("?" for _ in TERMINAL_STATUSES)
                count = connection.execute("SELECT COUNT(*) FROM ipc_requests WHERE status NOT IN (" +
                                           placeholders + ")", TERMINAL_STATUSES).fetchone()[0]
            finally:
                connection.close()
        except Exception:
            print("  ✗ 请求台账不可读，保留配置；请先在原配置下核对")
            return True
        if count:
            print(f"  ✗ 账号 {account_id} 仍有 {count} 个在途/未知请求；请先查询原回执并核对终态")
            return True
    return False


def cmd_xqm_backend(args):
    """预览或停机应用账号后端，不触发下单、自动重启或台账删除。"""
    try:
        original = CONFIG_PATH.read_bytes()
        accounts = _xqm_accounts(getattr(args, "account", None))
        if not getattr(args, "account", None):
            for index, row in enumerate(accounts, 1):
                print(f"  [{index}] {row['account_id']}  backend={row.get('backend', 'xttrader')}")
            selected = input("选择账号序号（回车取消）: ").strip()
            if not selected:
                return 0
            number = int(selected)
            if not 1 <= number <= len(accounts):
                raise ValueError("账号序号超出范围")
            accounts = [accounts[number-1]]
        account = accounts[0]
        backend = getattr(args, "backend", None)
        if backend is None:
            backend = input("后端 [1=IPC, 2=xttrader, 回车取消]: ").strip()
            if not backend:
                return 0
            backend = {"1": "ipc", "2": "xttrader"}.get(backend, backend)
        if backend not in ("ipc", "xttrader"):
            raise ValueError("backend 仅允许 ipc 或 xttrader")
        if backend == "xttrader" and not account.get("qmt_path"):
            raise ValueError("xttrader 后端必须先填写 qmt_path")
        import config as settings
        root = getattr(args, "ipc_root", None) or account.get("ipc_root") or settings.QMT_IPC_ROOT
        if backend == "ipc" and getattr(args, "backend", None) is None:
            root = input(f"IPC 根目录（回车保留 {root}）: ").strip() or root
        if backend == "ipc" and not Path(root).is_absolute():
            raise ValueError("IPC 根目录必须是绝对路径")
        print(f"  账号 {account['account_id']}: {account.get('backend', 'xttrader')} → {backend}")
        if backend == "ipc":
            print(f"  IPC 根目录: {root}")
        apply = bool(getattr(args, "apply", False))
        if getattr(args, "backend", None) is None:
            apply = input("应用上述配置？输入 yes 确认: ").strip().lower() == "yes"
        if not apply:
            print("  仅预览；命令行添加 --apply 后应用")
            return 0
        if _xqm_configuration_blocked(accounts):
            return 1
        document = json.loads(original.decode("utf-8-sig"))
        rows = document.get("accounts") or [document]
        target = next(row for row in rows if str(row.get("account_id")) == str(account["account_id"]))
        target["backend"] = backend
        if backend == "ipc":
            target["ipc_root"] = str(root)
        temporary = CONFIG_PATH.with_name(CONFIG_PATH.name + ".%s.tmp" % os.getpid())
        try:
            with temporary.open("x", encoding="utf-8", newline="\n") as handle:
                handle.write(json.dumps(document, ensure_ascii=False, indent=2) + "\n")
            if CONFIG_PATH.read_bytes() != original:
                raise ValueError("配置已被其他操作修改，请重新预览")
            os.replace(temporary, CONFIG_PATH)
        finally:
            temporary.unlink(missing_ok=True)
        print("  ✓ 后端配置已保存；按 [p] 选择 HTTP 通道，再启动网关和账号")
        return 0
    except (ValueError, IndexError, OSError, KeyError) as error:
        print(f"  ✗ 配置未应用: {error}")
        return 1


def cmd_xqm_ipc_status(args):
    """只读核对本机 IPC 文件，不订阅行情或启动执行器。"""
    try:
        accounts = _xqm_accounts(getattr(args, "account", None))
        import config as settings
        directory = str(PROJECT_ROOT / "qmt-trader")
        if directory not in sys.path:
            sys.path.insert(0, directory)
        from qmt_ipc_data import QmtIpcDataAdapter
        passed, found = True, False
        for account in accounts:
            if account.get("backend", "xttrader") != "ipc":
                print(f"  {account['account_id']}: xttrader（无文件 IPC 诊断）")
                continue
            found = True
            root = account.get("ipc_root") or settings.QMT_IPC_ROOT
            status = QmtIpcDataAdapter(account=account["account_id"], ipc_root=root).get_readiness(stock_list=[])
            print(f"  {account['account_id']}: IPC 根目录={root}")
            for key, label in (("heartbeat", "心跳"), ("account", "账户"), ("quotes", "行情文件")):
                value = status[key]
                print(f"    {label}: {'可用' if value['available'] else '不可用'}  来源={value.get('asof')}")
                if value.get("error"):
                    print(f"      原因: {value['error']}")
            producer = status.get("producer") or {}
            print(f"    执行器版本: {producer.get('version', '未报告')}")
            print("    只读诊断不代表单股报价可交易；自动策略仍核验单股来源时间")
            passed = passed and status["ready"]
        return 0 if found and passed else 1
    except (ValueError, OSError) as error:
        print(f"  ✗ 诊断失败: {error}")
        return 1


def _xqm_get_json(path):
    """仅发送带令牌的 GET，不在输出中暴露凭据。"""
    import urllib.request
    import urllib.error
    import config as settings
    token = (_env_value("XTQUANT_MANAGER_TOKEN") or _env_value("XQM_API_TOKEN") or
             _env_value("QMT_API_TOKEN"))
    if not token and XQM_CONFIG_PATH.exists():
        try:
            token = json.loads(XQM_CONFIG_PATH.read_text(encoding="utf-8")).get("api_token", "")
        except (OSError, ValueError):
            print("  ✗ 网关配置不可读，请先检查配置文件")
            return None
    base = _env_value("XTQUANT_MANAGER_URL", f"http://{XQM_CLIENT_HOST}:{_xqm_port()}").rstrip("/")
    request = urllib.request.Request(base + path, headers={"X-API-Token": token} if token else {}, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=settings.XQM_CONSOLE_HTTP_TIMEOUT) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        print(f"  ✗ 网关返回 HTTP {error.code}，请核对账号、令牌和请求标识")
        return None
    except (OSError, ValueError):
        print("  ✗ 无法读取网关回执")
        return None


def cmd_xqm_request(args):
    account_id = getattr(args, "account", None) or input("账号 ID: ").strip()
    request_id = getattr(args, "request_id", None) or input("原 request_id（只读核对）: ").strip()
    if not account_id or not request_id:
        print("  ✗ 账号和 request_id 均必填")
        return 1
    from urllib.parse import quote
    response = _xqm_get_json("/api/v1/accounts/%s/requests/%s" %
                            (quote(account_id, safe=""), quote(request_id, safe="")))
    if not response or not response.get("success"):
        print("  请求未找到或尚不可核对；保留原标识，不换标识重发")
        return 1
    receipt = response["data"]
    print(f"  账号={account_id}  request_id={request_id}")
    print(f"  委托号={receipt.get('order_id')}  状态={receipt.get('status')}")
    print("  本操作只查询原回执，不提交或重发委托")
    return 0


def cmd_xqm_start(_args) -> int:
    host = _xqm_host()
    port = _xqm_port()

    if _xqm_is_port_in_use(port):
        if _xqm_health_check(XQM_CLIENT_HOST, port):
            print(f"  ✓ xtquant_manager 已在运行: {_xqm_access_urls(host, port)}")
            return 0

        print(f"  ⚠ 端口 {port} 被占用，但健康检查失败。")
        pid = _xqm_read_pid()
        if pid and pid_alive(pid):
            print(f"  检测到已记录的 xtquant_manager PID={pid} 仍存活，尝试停止后重启...")
            subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True)
            _xqm_pid_file().unlink(missing_ok=True)
            if _xqm_wait_port_free(port):
                print("  ✓ 端口已释放，继续启动...")
            else:
                print(f"  ✗ 已停止记录的 PID，但端口 {port} 仍被占用。")
                _xqm_print_port_conflict(port)
                return 1
        else:
            _xqm_print_port_conflict(port)
            return 1

    config_path = _xqm_config_path()

    # 如果配置文件不存在，从 account_config.json 自动生成
    if not config_path.exists() or config_path.name != "xtquant_manager_config.json":
        config_path = _ensure_xqm_config()
        if config_path is None:
            print("  ✗ 无法生成 xtquant_manager 配置: account_config.json 不存在或无有效账号")
            return 1

    config_arg = f"--config {config_path}"

    data_dir = PROJECT_ROOT / "data"
    data_dir.mkdir(exist_ok=True)

    env = os.environ.copy()
    env["MINIQMT_LOG_FILE"] = _xqm_log_file_setting()
    env["XQM_PORT"] = str(port)

    log_file = _xqm_log_file()
    log_file.parent.mkdir(parents=True, exist_ok=True)
    log_handle = None
    creationflags = 0x08000000 if sys.platform == "win32" else 0  # CREATE_NO_WINDOW
    try:
        log_handle = log_file.open("a", encoding="utf-8")
        proc = subprocess.Popen(
            [sys.executable, "-m", XQM_MODULE, "--host", host, "--port", str(port)]
            + (["--config", str(config_path)] if config_arg else []),
            cwd=str(PROJECT_ROOT),
            env=env,
            creationflags=creationflags,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            close_fds=True,
        )
    except OSError as e:
        print(f"  ✗ 启动 xtquant_manager 失败: {e}")
        return 1
    finally:
        if log_handle is not None:
            log_handle.close()

    try:
        _xqm_pid_file().write_text(str(proc.pid), encoding="ascii")
    except OSError:
        pass

    print(f"  启动中 (PID={proc.pid})，等待服务就绪...")
    for _ in range(XQM_START_HEALTH_TIMEOUT):
        time.sleep(1)
        if _xqm_health_check(XQM_CLIENT_HOST, port):
            print(f"  ✓ xtquant_manager 已启动: {_xqm_access_urls(host, port)}")
            return 0

        if proc.poll() is not None:
            _xqm_pid_file().unlink(missing_ok=True)
            print(f"  ✗ xtquant_manager 进程已退出 (退出码={proc.returncode})")
            print(f"  请查看日志: {_xqm_log_file()}")
            _xqm_print_log_tail(20)
            return 1

    print(f"  ⚠ 服务已启动但健康检查超时，稍后请访问 http://{XQM_CLIENT_HOST}:{port}/api/v1/health 确认")
    print(f"  如需排查启动日志，请用菜单 [i] 或查看: {_xqm_log_file()}")
    return 0


def cmd_xqm_stop(_args) -> int:
    host = _xqm_host()
    port = _xqm_port()

    pid = _xqm_read_pid()
    if pid and pid_alive(pid):
        print(f"  停止 xtquant_manager (PID={pid})...")
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True)
        time.sleep(0.5)

    if _xqm_is_port_in_use(port):
        print(f"  清理端口 {port} 上的残留进程...")
        r = subprocess.run(["netstat", "-ano"], capture_output=True, text=True)
        for line in r.stdout.splitlines():
            if f":{port} " in line and "LISTENING" in line:
                parts = line.split()
                if len(parts) >= 5:
                    subprocess.run(["taskkill", "/PID", parts[-1], "/F"], capture_output=True)

    _xqm_pid_file().unlink(missing_ok=True)

    if not _xqm_is_port_in_use(port):
        print("  ✓ xtquant_manager 已停止")
    else:
        print("  ⚠ 停止失败，请手动检查")
    return 0


def cmd_xqm_status(_args) -> int:
    host = _xqm_host()
    port = _xqm_port()

    print("=" * 48)
    print("  XtQuantManager 状态")
    print("=" * 48)
    print()

    pid = _xqm_read_pid()
    port_used = _xqm_is_port_in_use(port)
    healthy = _xqm_health_check(XQM_CLIENT_HOST, port)

    if pid:
        print(f"  PID      : {pid} {'(存活)' if pid_alive(pid) else '(已失效)'}")
    else:
        print("  PID      : (未记录)")
    print(f"  端口     : {port} {'(监听中)' if port_used else '(空闲)'}")
    print(f"  健康检查 : {'✓ 通过' if healthy else ('✗ 失败' if port_used else '—')}")
    print(f"  绑定     : {host}")
    print(f"  访问地址 : {_xqm_access_urls(host, port)}")

    if healthy:
        import urllib.request, json
        try:
            req = urllib.request.Request(f"http://{XQM_CLIENT_HOST}:{port}/api/v1/health")
            data = json.loads(urllib.request.urlopen(req, timeout=3).read())
            acc_info = data.get("data", {})
            total = acc_info.get("total", 0)
            h_count = acc_info.get("healthy", 0)
            print(f"  账号     : {total} 个注册, {h_count} 个健康")
        except Exception:
            pass

    config_path = _xqm_config_path()
    print(f"  配置文件 : {config_path} {'(存在)' if config_path.exists() else '(缺失)'}")
    return 0


def cmd_xqm_ui(_args) -> int:
    import webbrowser

    host = _xqm_host()
    port = _xqm_port()

    # 浏览器无法访问 0.0.0.0；统一用 127.0.0.1 打开（本机浏览器场景）
    if _xqm_health_check(XQM_CLIENT_HOST, port):
        url = f"http://{XQM_CLIENT_HOST}:{port}/"
        print(f"  打开 web2.0: {url}")
        lan_ip = _get_lan_ip()
        if host in ("0.0.0.0", "::") and lan_ip and lan_ip != XQM_CLIENT_HOST:
            print(f"  局域网访问: http://{lan_ip}:{port}/")
        webbrowser.open(url)
        return 0

    # 网关未运行，检查本地文件
    web2_dist = PROJECT_ROOT / "web2.0" / "dist" / "index.html"
    web1_index = PROJECT_ROOT / "web1.0" / "index.html"

    if web2_dist.exists():
        print(f"  xtquant_manager 未运行，打开本地 web2.0 文件")
        print(f"  注意: 本地文件模式下无法调用 API，请先启动 xtquant_manager")
        webbrowser.open(web2_dist.as_uri())
    elif web1_index.exists():
        webbrowser.open(web1_index.as_uri())
    else:
        print("  未找到 web 界面文件。请先: cd web2.0 && npm run build")

    print(f"  提示: 用 miniqmt.bat 菜单 [d] 启动 xtquant_manager 后，访问 http://{XQM_CLIENT_HOST}:{port}/")
    return 0


def cmd_xqm_logs(_args) -> int:
    """查看 xtquant_manager 最近日志（读取 logs/xqm_manager.log 尾部）。"""
    log_file = _xqm_log_file()
    if not log_file.exists():
        print(f"  日志文件不存在: {log_file}")
        print("  启动 xtquant_manager 服务后会自动生成日志")
        return 0
    try:
        lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
        tail = lines[-40:]  # 最后 40 行
        print(f"  日志文件: {log_file}")
        print(f"  共 {len(lines)} 行, 显示最后 {len(tail)} 行")
        print("=" * 64)
        for line in tail:
            print(f"  {line}")
    except Exception as e:
        print(f"  读取日志失败: {e}")
    return 0


# ---------------------------------------------------------------------------
# 自动买入服务 (miniqmt_autobuy) 管理
# ---------------------------------------------------------------------------
AUTOBUY_APP    = PROJECT_ROOT / "autobuy" / "app.py"
AUTOBUY_CFG    = PROJECT_ROOT / "autobuy" / "miniqmt_autobuy.cfg"
AUTOBUY_LOG    = PROJECT_ROOT / "logs" / "miniqmt_autobuy.log"
AUTOBUY_STATUS = PROJECT_ROOT / "data" / ".autobuy_status.json"



def _autobuy_environment():
    """按环境变量优先于项目 .env 的规则构造子进程配置。"""
    import config
    env = os.environ.copy()
    for key in ("MINIQMT_AUTOBUY_STRATEGY", "QMT_API_TOKEN", *config.SECTOR_AUTOBUY_ENV_FIELDS):
        value = _env_value(key)
        if value:
            env[key] = value
        else:
            env.pop(key, None)
    return env


def _sector_config(environ=None, strategy=None):
    import config
    from autobuy.sector.config import AppConfig
    env = _autobuy_environment() if environ is None else environ
    values = config.get_sector_autobuy_config(env)
    if (strategy or env.get("MINIQMT_AUTOBUY_STRATEGY")) == "chan_f6b":
        values["scan"]["strategy_mode"] = "chan_f6b"
    return AppConfig(values)


def _save_sector_config(key, value):
    """先校验整套配置，校验通过后才保存用户输入。"""
    import config
    allowed = {"MINIQMT_AUTOBUY_STRATEGY", *config.SECTOR_AUTOBUY_ENV_FIELDS}
    value = str(value).strip()
    if key not in allowed or not value or "\n" in value or "\r" in value:
        raise ValueError("配置项或输入值无效")
    if key == "MINIQMT_AUTOBUY_STRATEGY":
        value = {"1": "candidate_pool", "2": "sector_pullback", "3": "chan_f6b",
                 "候选池": "candidate_pool", "尾盘共振": "sector_pullback", "缠论": "chan_f6b"}.get(value, value)
    env = _autobuy_environment()
    env[key] = value
    if env.get("MINIQMT_AUTOBUY_STRATEGY", "candidate_pool") not in ("candidate_pool", "sector_pullback", "chan_f6b"):
        raise ValueError("任务必须为 candidate_pool / sector_pullback / chan_f6b（缠论）")
    _sector_config(env)
    _write_env_key(key, value)
    os.environ[key] = value


def cmd_autobuy_config(_args):
    """配置尾盘参数，所有默认值和字段定义均取自根 config.py。"""
    import config
    fields = [
        ("1", "MINIQMT_AUTOBUY_STRATEGY", "无人值守默认任务", "1=候选池 / 2=尾盘共振 / 3=缠论；也可填英文值"),
        ("2", "SECTOR_AUTOBUY_TIME", "触发时间", "14:00~14:59，多时点用逗号分隔"),
        ("3", "SECTOR_AUTOBUY_WINDOW_MINUTES", "窗口分钟", "窗口不能超过 15:00"),
        ("4", "SECTOR_AUTOBUY_TOP_N", "选股数量", "正整数"),
        ("5", "SECTOR_AUTOBUY_MAX_PER_SECTOR", "每轮行业上限", "0=不限制"),
        ("6", "SECTOR_AUTOBUY_MAX_POSITIONS", "账户持仓只数上限", "建议 5；0=不另设上限"),
        ("7", "SECTOR_AUTOBUY_STOCK_FORMULA", "个股公式", "strict / balanced / both"),
        ("8", "SECTOR_AUTOBUY_SECTOR_FORMULA", "板块公式", "strict / balanced / both"),
        ("9", "SECTOR_AUTOBUY_SCOPE", "共振范围", "resonance_first / strict_resonance_only / all_stocks"),
        ("a", "SECTOR_AUTOBUY_MARKET_GATE", "板块共振大盘门禁", "off / miniqmt_ma5 / allA_ma34 / both"),
        ("c", "SECTOR_AUTOBUY_ALLOW_CHINEXT", "允许创业板", "true / false"),
        ("d", "SECTOR_AUTOBUY_ALLOW_STAR", "允许科创板", "true / false"),
        ("e", "SECTOR_AUTOBUY_DEDUP_DAYS", "防重自然日", "-1=永久，0=当天"),
        ("f", "SECTOR_AUTOBUY_WORKERS", "扫描线程", "1~16"),
        ("g", "SECTOR_AUTOBUY_SCAN_TIMEOUT", "扫描超时秒数", "正整数"),
        ("h", "SECTOR_AUTOBUY_STRATEGY_MODE", "尾盘选股方式", "ma20_pullback=板块共振 / chan_f6b=缠论 / both=联合"),
        ("i", "SECTOR_AUTOBUY_CHAN_STRENGTH", "缠论强底分型反弹", "比例，例如 0.06"),
        ("j", "SECTOR_AUTOBUY_CHAN_BARS", "缠论历史根数", "120~800"),
        ("k", "SECTOR_AUTOBUY_CHAN_MARKET_GATE", "缠论大盘门禁", "miniqmt_ma5 / allA_ma34 / both"),
        ("l", "SECTOR_AUTOBUY_MIN_SCORE", "最低入选评分", "0~100，默认 50，0=不限制"),
        ("m", "SECTOR_AUTOBUY_JOINT_GATE_POLICY", "联合模式门禁策略", "independent=独立门禁 / all=同时满足"),
    ]
    while True:
        print("\n  自动筛选与尾盘买入配置")
        print("  写入项目 .env；同名环境变量优先，修改后重启相关服务。")
        for choice, key, label, hint in fields:
            if key == "MINIQMT_AUTOBUY_STRATEGY":
                default = config.AUTOBUY_STRATEGY
            else:
                section, name, kind = config.SECTOR_AUTOBUY_ENV_FIELDS[key]
                default = config.SECTOR_AUTOBUY_CONFIG[section][name]
                default = ",".join(default) if kind == "time" else str(default).lower()
            print(f"  [{choice}] {label}: {_env_value(key, str(default))}")
        print("  [b] 返回")
        choice = input("请选择配置项: ").strip().lower()
        if choice in ("b", "q", ""):
            return 0
        field = next((item for item in fields if item[0] == choice), None)
        if field is None:
            print("无效选择")
            continue
        _, key, label, hint = field
        value = input(f"{label}（{hint}，留空取消）: ").strip()
        if value:
            try:
                _save_sector_config(key, value)
                print("  ✓ 已保存；重启相关服务后生效")
            except (ValueError, OSError) as exc:
                print(f"  配置未保存: {exc}")


def cmd_sector_autobuy_start(args=None):
    return cmd_autobuy_start(args, simulate=bool(getattr(args, "simulate", False)),
                             strategy="sector_pullback")


def cmd_chan_autobuy_start(args=None):
    return cmd_autobuy_start(args, simulate=bool(getattr(args, "simulate", False)),
                             strategy="chan_f6b")


def cmd_chan_autobuy_prewarm(_args):
    return cmd_autobuy_start(simulate=True, strategy="chan_f6b", prewarm=True)


def cmd_sector_autobuy_prewarm(_args):
    return cmd_autobuy_start(simulate=True, strategy="sector_pullback", prewarm=True)


def cmd_sector_autobuy_menu(_args):
    """尾盘入口复用自动买入服务的同一个 PID、状态及日志。"""
    while True:
        print("\n  尾盘选股与买入控制")
        try:
            from autobuy.sector.chan import strategy_label
            print("  当前选股: " + strategy_label(_sector_config()))
        except (ValueError, TypeError) as error:
            print(f"  尾盘配置无效: {error}")
        print("  [1] 功能配置       [2] 缓存预热（仅行情）")
        print("  [3] 尾盘模拟启动   [4] 尾盘实盘启动（会真实下单）")
        print("  [c] 缠论模拟启动   [d] 缠论实盘启动（会真实下单）")
        print("  [e] 缠论缓存预热（仅行情）；恢复任务保存所选任务")
        print("  [5] 停止自动买入   [6] 查看状态   [7] 查看日志")
        print("  [8] 启用无人值守恢复   [9] 停用无人值守恢复   [a] 恢复核验")
        print("  [f] 行情源状态   [g] Mootdx 只读验证   [h] 历史灾备只读验证")
        print("  [b] 返回服务管理")
        choice = input("请选择: ").strip().lower()
        if choice in ("b", "q", ""):
            return 0
        if choice == "1":
            cmd_autobuy_config(None)
        elif choice == "2":
            cmd_sector_autobuy_prewarm(None)
        elif choice in ("3", "4"):
            cmd_sector_autobuy_start(argparse.Namespace(simulate=choice == "3"))
        elif choice in ("c", "d"):
            cmd_chan_autobuy_start(argparse.Namespace(simulate=choice == "c"))
        elif choice == "e":
            cmd_chan_autobuy_prewarm(None)
        elif choice == "5":
            cmd_autobuy_stop(None)
        elif choice == "6":
            cmd_autobuy_status(None)
        elif choice == "7":
            cmd_autobuy_logs(None)
        elif choice in ("8", "9"):
            cmd_autobuy_task(argparse.Namespace(enable=choice == "8"))
        elif choice == "a":
            cmd_autobuy_recover(None)
        elif choice == "f":
            cmd_autobuy_market_status(None)
        elif choice in ("g", "h"):
            cmd_autobuy_market_check(argparse.Namespace(gateway=choice == "h",
                                                       fail_first_node=choice == "g", output=None))
        else:
            print("无效选择")


def _autobuy_pid_file() -> Path:
    return PROJECT_ROOT / "data" / ".autobuy.pid"


def _autobuy_read_pid() -> int | None:
    p = _autobuy_pid_file()
    if not p.exists():
        return None
    try:
        return int(p.read_text(encoding="ascii").strip())
    except (ValueError, OSError):
        return None


def _autobuy_process_alive(pid, state):
    if not pid:
        return False
    if state.get("pid") == pid and state.get("process_token"):
        from autobuy.supervisor import owned_process
        return owned_process(state)
    return pid_alive(pid)


def cmd_autobuy_start(args=None, simulate: bool = False, strategy=None, prewarm=False) -> int:
    """启动自动买入服务。simulate=True 时加 --simulate（不发真实买单）。

    端口: autobuy 默认读 cfg 的 [web] base_url，但实际 Flask 端口由
    WEB_SERVER_PORT(.env/环境变量) + 账号索引决定，两者常不一致。
    因此这里探测真实在跑的端口并通过 MINIQMT_AUTOBUY_BASE_URL 传给子进程。
    """
    from autobuy.locking import read_json
    state = read_json(PROJECT_ROOT / "data" / ".autobuy_status.json")
    pid = _autobuy_read_pid()
    if _autobuy_process_alive(pid, state) and state.get("phase") not in ("stopped", "failed"):
        if prewarm:
            from autobuy.supervisor import request_prewarm
            try:
                request = request_prewarm(PROJECT_ROOT)
                print(f"  已提交在线预热请求 {request['id'][:8]}，由当前服务窗口串行执行。")
                print("  不新增进程，不中断服务；在 [6] 查看结果。")
                return 0
            except (OSError, RuntimeError) as exc:
                print(f"  在线预热未提交: {exc}")
                return 1
        print(f"  ✓ 自动买入服务已在运行 (PID={pid})")
        print("    如需切换 实盘/模拟 模式，请先用 [k] 停止再重新启动")
        return 0
    if not AUTOBUY_APP.exists():
        print(f"  ✗ 未找到 {AUTOBUY_APP}")
        return 1
    if not AUTOBUY_CFG.exists():
        print("  ✗ 未找到配置文件 autobuy/miniqmt_autobuy.cfg，请先创建/检查")
        return 1

    strategy = strategy or _env_value("MINIQMT_AUTOBUY_STRATEGY", "candidate_pool")
    if strategy not in ("candidate_pool", "sector_pullback", "chan_f6b"):
        print("  自动买入策略无效，未启动")
        return 1
    env = _autobuy_environment()
    if strategy in ("sector_pullback", "chan_f6b"):
        try:
            selected_cfg = _sector_config(env, strategy=strategy)
        except (ValueError, TypeError) as exc:
            print(f"  尾盘配置无效，未启动: {exc}")
            return 1
        env["SECTOR_AUTOBUY_SIMULATION_MODE"] = "true" if simulate or prewarm else "false"
    mode_label = "缓存预热（仅行情）" if prewarm else ("模拟运行" if simulate else "实盘")
    from autobuy.sector.chan import strategy_label
    display_strategy = strategy_label(selected_cfg) if strategy in ("sector_pullback", "chan_f6b") else "候选池"
    print(f"  启动模式: {mode_label} 策略={display_strategy}")

    port, port_src = (None, "只读行情任务") if prewarm else _detect_running_web_port()
    if port is not None:
        base_url = f"http://127.0.0.1:{port}"
        env["MINIQMT_AUTOBUY_BASE_URL"] = base_url
        print(f"  目标 web_server: {base_url}  <- {port_src}")
    elif prewarm:
        print("  仅采集行情，无需主程序 Web 接口或交易账号。")
    else:
        print(f"  [警告] {port_src}")
        print("         将回退使用 cfg 中的 [web] base_url；若主程序未运行，")
        print("         autobuy 查询持仓会失败并跳过本轮买入(fail-safe)。")

    (PROJECT_ROOT / "data").mkdir(exist_ok=True)
    cmd = [sys.executable, "-u", "-B", "-m", "autobuy.app", "--strategy", strategy, "--console"]
    if simulate:
        cmd.append("--simulate")
    if prewarm:
        cmd.append("--prewarm")
    creationflags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(PROJECT_ROOT),
            creationflags=creationflags,
            close_fds=True,
            env=env,
        )
    except OSError as e:
        print(f"  ✗ 启动自动买入服务失败: {e}")
        return 1

    try:
        _autobuy_pid_file().write_text(str(proc.pid), encoding="ascii")
    except OSError:
        pass
    print(f"  ✓ 已打开独立运行窗口 (PID={proc.pid}, {mode_label})")
    print("    启动预检、采集进度、心跳和结果将在新窗口实时显示。")
    print(f"    日志: {AUTOBUY_LOG}")
    if prewarm:
        print("    预热超时会保留检查点并有限续跑；结束后窗口保留结果。")
    elif simulate:
        print("    ✓ 模拟模式: 不会发送任何真实买入请求，其余逻辑照常执行")
        print("      决策明细可查 data/autobuy.db 的 decision_log 表")
    else:
        print("    ⚠ 实盘模式: 满足条件将真实下单")
    return 0


def cmd_autobuy_start_simulate(_args) -> int:
    return cmd_autobuy_start(None, simulate=True)


def cmd_autobuy_stop(_args) -> int:
    from autobuy.supervisor import stop
    try:
        print("  正在保存人工停止意图并等待服务退出……")
        print("  " + stop(PROJECT_ROOT))
        return 0
    except (OSError, BlockingIOError, subprocess.SubprocessError) as exc:
        print(f"  停止尚未确认，已禁止自动恢复: {exc}")
        return 1


def cmd_autobuy_recover(_args):
    from autobuy.supervisor import recover
    try:
        print("  " + recover(PROJECT_ROOT))
        return 0
    except (OSError, ValueError, BlockingIOError, subprocess.SubprocessError) as exc:
        print(f"  恢复核验未完成，保留防重记录: {exc}")
        return 1


def cmd_autobuy_task(args):
    from autobuy.supervisor import configure_task
    try:
        enabled = bool(getattr(args, "enable", False))
        result = configure_task(PROJECT_ROOT, enabled)
        method = "当前用户登录启动项与恢复观察器" if result["backend"] == "startup" else "Windows 计划任务"
        print(f"  无人值守恢复{'已配置' if enabled else '已停用'}: {method}")
        if result.get("reason"):
            print("  系统计划任务权限不足，已使用当前用户启动项，无需管理员权限。")
        if enabled:
            print("  当前 Windows 用户登录后每分钟检查；人工停止后不会自动重启。")
        return 0
    except (OSError, RuntimeError) as exc:
        print(f"  无人值守恢复配置未完成: {exc}")
        return 1


def cmd_autobuy_status(_args) -> int:
    from autobuy.locking import read_json
    from autobuy.config import PHASE_LABELS, STATUS_LABELS, TASK_LABELS, DEPENDENCY_MESSAGES
    print("=" * 48)
    print("  自动买入服务 (miniqmt_autobuy) 状态")
    print("=" * 48)
    st = read_json(AUTOBUY_STATUS)
    pid = _autobuy_read_pid()
    alive = _autobuy_process_alive(pid, st)
    terminal = st.get("phase") in ("stopped", "failed")
    print(f"  运行中 (PID={pid})" if alive and not terminal else
          "  服务已停止，结果窗口仍打开" if alive else "  未运行")
    if not st:
        print("  暂无运行记录；新窗口打开后请查看启动预检。")
        return 0
    def display(value, fallback="尚无记录"):
        if value is None or value == "":
            return fallback
        text = str(value)
        return text[:10] + " " + text[11:] if len(text) > 10 and text[10] == "T" and text[:4].isdigit() else text
    print(f"  当前策略 : {display(st.get('strategy'))}")
    if st.get("last_run"):
        print(f"  最近选股 : {display(st['last_run'])} [{display(st.get('trigger'))}]")
        print(f"  候选/通过 : {display(st.get('candidates'), '-')} / {display(st.get('passed'), '-')}")
    else:
        print("  最近选股 : 尚未触发，等待配置时点")
        print("  候选/通过 : 尚无选股结果")
    phase = PHASE_LABELS.get(st.get("phase"), display(st.get("phase")))
    result = STATUS_LABELS.get(st.get("status"), display(st.get("status")))
    print(f"  选股方式 : {st.get('strategy_label') or ('尾盘板块共振' if st.get('strategy') == 'sector_pullback' else '候选池')}")
    print(f"  阶段/结果 : {phase} / {result}")
    task = TASK_LABELS.get(st.get("last_task_kind"), "尚无完成任务")
    print(f"  最近任务 : {task}  {display(st.get('last_task_at'), '')}")
    account = st.get("account") or ("单次任务，尚未交易预检" if st.get("manual") else "尚未绑定，请核对接口检查")
    print(f"  账号/模式 : {account} / {'模拟选股' if st.get('simulation_mode') else '实盘'}")
    print(f"  目标接口 : {display(st.get('base_url'), '按配置文件')}")
    dependency = st.get("dependency", "unverified")
    message = st.get("dependency_message") or DEPENDENCY_MESSAGES.get(dependency, dependency)
    print(f"  接口检查 : {message}")
    print(f"  心跳/进度 : {display(st.get('heartbeat_at'))} / {display(st.get('last_progress_at'))}")
    progress = st.get("progress") or {}
    if progress:
        print(f"  采集进度 : {progress.get('completed', 0)}/{progress.get('total', 0)}")
    print(f"  下次任务 : {display(st.get('next_task'), '计算中')}")
    print(f"  模拟选中 : {st.get('simulated', [])}")
    print(f"  委托提交 : {st.get('submitted', [])}")
    print(f"  委托拒绝 : {st.get('rejected', [])}")
    print(f"  成交确认 : {st.get('confirmed', [])}")
    print(f"  待核对数 : {st.get('unknown_count', 0)}")
    cache = st.get("cache") or {}
    print(f"  缓存日期 : {display(cache.get('asof'), '尚无完整日期')}  {'就绪' if cache.get('ready') else '未就绪'}")
    print(f"  缓存说明 : {display(cache.get('reason'), '尚未检查；预热后复核')}")
    request = st.get("manual_prewarm") or read_json(PROJECT_ROOT / "data" / ".autobuy_prewarm.json")
    if request:
        request_status = STATUS_LABELS.get(request.get("status"), request.get("status", "等待执行"))
        print(f"  手动预热 : {request_status} {request.get('message', '')}")
    print(f"  最近维护 : {display(st.get('last_maintenance'), '尚未执行')}")
    recovery = read_json(PROJECT_ROOT / "data" / ".autobuy_recovery_config.json")
    method = "用户登录启动项" if recovery.get("backend") == "startup" else "Windows 计划任务"
    print("  自动恢复 : " + (method if recovery.get("enabled") else "未启用"))
    error = (st.get("last_result") or {}).get("error") or st.get("last_error")
    if error:
        print(f"  最近任务错误 : {error}")
    print(f"  更新时间 : {display(st.get('updated_at'))}")
    return 0


def cmd_autobuy_market_status(_args) -> int:
    """只读检查行情冷却及历史服务，不把服务存活当作交易就绪。"""
    import urllib.request
    import config
    from autobuy.locking import read_json
    from autobuy.market_recovery import access_key
    print("  自动选股行情：Mootdx 节点恢复 → 单主机 Tushare 历史灾备")
    try:
        path = PROJECT_ROOT / Path(_sector_config().scan.history_cache_path).parent / "market_health.json"
        rows = read_json(path)
        rows = rows if isinstance(rows, dict) else {}
        cooling = sum(1 for row in rows.values() if isinstance(row, dict)
                      and isinstance(row.get("until"), (int, float)) and row["until"] > time.time())
        print(f"  当前冷却记录 : {cooling}；无记录不能证明节点正常")
        if not config.AUTOBUY_HISTORY_URL:
            print("  历史灾备未配置；设置 AUTOBUY_HISTORY_URL 后重启 autobuy")
            return 0
        key = access_key()
        if not key:
            print("  历史服务读取凭证缺失")
            return 1
        request = urllib.request.Request(config.AUTOBUY_HISTORY_URL + "/health",
                                        headers={"X-Autobuy-Data-Token": key})
        with urllib.request.urlopen(request, timeout=config.AUTOBUY_HISTORY_TIMEOUT_SECONDS) as response:
            raw = response.read(config.AUTOBUY_HISTORY_MAX_RESPONSE_BYTES + 1)
        if len(raw) > config.AUTOBUY_HISTORY_MAX_RESPONSE_BYTES:
            raise ValueError("历史健康响应过大")
        value = json.loads(raw)
        if not isinstance(value, dict) or value.get("service") != "autobuy-history":
            raise ValueError("历史服务身份不符")
        print("  历史服务 : 已通过读取凭证鉴权")
        print("  历史服务可访问不代表盘中板块、完整历史或交易已经就绪")
        return 0
    except (OSError, ValueError, TypeError) as exc:
        print(f"  行情状态检查失败 : {type(exc).__name__}；请核对服务、读取凭证及本地诊断")
        return 1


def cmd_autobuy_market_check(args) -> int:
    """复用已有只读探测脚本，保留参数、项目目录及失败退出码。"""
    command = [sys.executable, "-B", str(PROJECT_ROOT / "scripts" / "verify_autobuy_market.py")]
    if getattr(args, "gateway", False):
        command.append("--gateway")
    if getattr(args, "fail_first_node", False):
        command.append("--fail-first-node")
    command.extend(["--output", str(getattr(args, "output", None)
                                    or PROJECT_ROOT / "logs" / "autobuy_market_probe.json")])
    return subprocess.run(command, cwd=str(PROJECT_ROOT)).returncode


def cmd_autobuy_history_serve(_args) -> int:
    """前台启动既有历史服务，沿用回环绑定、指定主机及 Token 独占校验。"""
    return subprocess.run([sys.executable, "-B", "-m", "autobuy.history_gateway"],
                          cwd=str(PROJECT_ROOT)).returncode


def cmd_autobuy_logs(_args) -> int:
    if not AUTOBUY_LOG.exists():
        print("  日志文件不存在: logs/miniqmt_autobuy.log")
        print("  启动自动买入服务后会自动生成日志")
        return 0
    try:
        with AUTOBUY_LOG.open("rb") as stream:
            stream.seek(0, os.SEEK_END)
            stream.seek(max(0, stream.tell() - 64 * 1024))
            tail = stream.read().decode("utf-8", errors="replace").splitlines()[-40:]
        print(f"  日志文件: {AUTOBUY_LOG}")
        print(f"  显示最后 {len(tail)} 行（最多读取末尾 64 KiB）")
        print("=" * 64)
        for line in tail:
            print(f"  {line}")
    except Exception as e:
        print(f"  读取日志失败: {e}")
    return 0


# ---------------------------------------------------------------------------
# 交割单数据管道（迁移 / 历史回填 / 券商对账单导入 / 导出）
# ---------------------------------------------------------------------------
BROKER_DIR_PREF = PROJECT_ROOT / "data" / ".broker_stmt_dir"


def _settlement_running_accounts() -> list[str]:
    """返回当前仍在运行的账号 ID 列表。

    迁移 / 回填 / 导入都会改写 trade_records，运行中的 miniQMT 会与之抢
    WAL 写锁，且正在发生的成交可能落在半迁移状态上。必须先停机。
    """
    try:
        accounts = load_accounts()
    except SystemExit:
        return []
    all_ids = [a["account_id"] for a in accounts]
    running = []
    for acc in accounts:
        pid, source = _resolve_account_process(acc["account_id"], all_ids,
                                               cleanup_stale=False)
        if pid is not None and (source == "pid" or source.startswith("port:")):
            running.append(acc["account_id"])
    return running


def _require_accounts_stopped(action: str) -> bool:
    """写库类操作的前置检查。返回 True 表示可以继续。"""
    running = _settlement_running_accounts()
    if not running:
        return True
    print(f"  [拒绝] {action} 会改写 trade_records，必须先停止所有账号。")
    print(f"  仍在运行: {', '.join(running)}")
    print("  请先用菜单 [a] 停止所有账号，再回来执行本操作。")
    return False


def _run_settlement_script(script_name: str, args: list[str]) -> int:
    """运行 scripts/ 下的数据管道脚本，输出直接透传给终端。"""
    script = PROJECT_ROOT / "scripts" / script_name
    if not script.exists():
        print(f"  [错误] 脚本不存在: {script}")
        return 2
    cmd = [sys.executable, str(script)] + args
    print(f"  $ {' '.join(cmd[1:])}")
    print("-" * 64)
    try:
        return subprocess.run(cmd, cwd=str(PROJECT_ROOT)).returncode
    except KeyboardInterrupt:
        print("\n  已中断")
        return 130
    except Exception as e:
        print(f"  [错误] 执行失败: {e}")
        return 2


def _settlement_ask(prompt: str, default: str = "") -> str:
    try:
        value = input(prompt).strip()
    except (KeyboardInterrupt, EOFError):
        return default
    return value or default


def _run_with_dry_run(title: str, script_name: str, args: list[str]) -> int:
    """先 dry-run 预演，用户确认后再实际执行。

    这几个脚本都会改历史数据，预演是默认动作而不是可选项。
    """
    print(f"  —— {title}：先执行 dry-run 预演 ——")
    print()
    rc = _run_settlement_script(script_name, args + ["--dry-run"])
    print("-" * 64)
    if rc != 0:
        print(f"  预演返回非零退出码 ({rc})，已中止，未做任何写入。")
        return rc
    print()
    answer = _settlement_ask("  预演结果确认无误？输入 yes 正式执行（其它任意键取消）: ")
    if answer.lower() != "yes":
        print("  已取消，未做任何写入。")
        return 0
    print()
    print(f"  —— {title}：正式执行 ——")
    print()
    return _run_settlement_script(script_name, args)


def cmd_settlement_migrate(_args) -> int:
    """交割单 schema 迁移：建新表 + 扩展 trade_records + 清理占位流水 + 建唯一索引。"""
    print("=" * 64)
    print("  交割单数据库迁移")
    print("=" * 64)
    print("  将执行：")
    print("    1. 新建 position_snapshot / account_equity_daily / run_events /")
    print("       trade_records_sim / broker_deals / broker_orders")
    print("    2. trade_records 补齐 17 个归因字段（幂等，已存在的列跳过）")
    print("    3. 回填 account、归档 ORDER_ 占位假成交、标记重复成交行")
    print("    4. 建立唯一索引 ux_trade_records_deal（成交级幂等的基础）")
    print()
    print("  迁移前会自动备份到 data/backup/migrations/。")
    print()
    if not _require_accounts_stopped("数据库迁移"):
        return 1
    return _run_with_dry_run("数据库迁移", "migrate_settlement.py",
                             ["--accounts", "all"])


def cmd_settlement_backfill(_args) -> int:
    """历史回填：补齐改造前存量行的归因字段。"""
    print("=" * 64)
    print("  trade_records 历史回填")
    print("=" * 64)
    print("  将补齐：account / strategy_label / time_source /")
    print("          commission + commission_source / fills / trade_id_source")
    print()
    print("  口径说明：")
    print("    · time_source 一律标 local_fallback —— 历史 trade_time 是本地")
    print("      入库时刻，绝不伪装成交易所成交时间")
    print("    · 手续费按证据判定：可证实是旧版 amount×0.0003 的会用现行税费")
    print("      重算并标 estimated；来源不明的原样保留并标 unknown")
    print("    · 已由券商对账单回填（commission_source=broker）的行不会被覆盖")
    print()
    print("  幂等：可重复执行，不会增删行。")
    print()
    if not _require_accounts_stopped("历史回填"):
        return 1
    return _run_with_dry_run("历史回填", "backfill_trade_records.py",
                             ["--accounts", "all"])


def _load_broker_dir_pref() -> str:
    try:
        if BROKER_DIR_PREF.exists():
            return BROKER_DIR_PREF.read_text(encoding="utf-8").strip()
    except Exception:
        pass
    return ""


def _save_broker_dir_pref(path: str) -> None:
    try:
        BROKER_DIR_PREF.parent.mkdir(parents=True, exist_ok=True)
        BROKER_DIR_PREF.write_text(path, encoding="utf-8")
    except Exception:
        pass


def cmd_settlement_import(_args) -> int:
    """导入券商对账单，回填真实成交时间与手续费。"""
    print("=" * 64)
    print("  券商对账单导入")
    print("=" * 64)
    print("  这是历史成交时间的唯一来源 —— QMT 的 xttrader 没有历史成交查询")
    print("  接口（query_stock_trades 只返回当日）。")
    print()
    print("  目录内应包含 QMT 导出的 <账号>_<序号>_deals.csv 等文件（GBK 编码）。")
    print("  匹配优先级：成交编号 → 订单编号+代码 → 代码/方向/价量+时间邻近。")
    print()

    default_dir = _load_broker_dir_pref()
    hint = f"（回车使用上次：{default_dir}）" if default_dir else ""
    stmt_dir = _settlement_ask(f"  对账单目录{hint}: ", default_dir)
    if not stmt_dir:
        print("  未提供目录，已取消。")
        return 0
    stmt_dir = stmt_dir.strip('"').strip("'")
    if not Path(stmt_dir).is_dir():
        print(f"  [错误] 目录不存在: {stmt_dir}")
        return 2
    _save_broker_dir_pref(stmt_dir)
    print()

    if not _require_accounts_stopped("对账单导入"):
        return 1
    return _run_with_dry_run("对账单导入", "import_broker_statement.py",
                             ["--dir", stmt_dir, "--accounts", "all"])


def cmd_settlement_export(_args) -> int:
    """导出标准交割单（只读，不改任何数据）。"""
    print("=" * 64)
    print("  导出标准交割单")
    print("=" * 64)
    print("  只读操作，不会修改数据库，账号运行中也可以执行。")
    print()
    print("  输出：trading_events_<起>_<止>.csv（14 列）、positions_begin.csv、")
    print("        positions_end.csv、account_daily.csv、cash_flows.csv、")
    print("        export_report.txt（含逐只股数闭合自检）")
    print()
    print("  注意：期初持仓取自 position_snapshot；若区间起点之前没有快照，")
    print("        脚本会报错退出（退出码 2），不会用 0 填充伪造期初空仓。")
    print()

    today = datetime.now()
    default_start = today.replace(day=1).strftime("%Y-%m-%d")
    default_end = today.strftime("%Y-%m-%d")
    start = _settlement_ask(f"  起始日期 YYYY-MM-DD（回车={default_start}）: ",
                            default_start)
    end = _settlement_ask(f"  结束日期 YYYY-MM-DD（回车={default_end}）: ",
                          default_end)
    out_dir = _settlement_ask("  输出目录（回车=export）: ", "export")
    print()

    rc = _run_settlement_script(
        "export_settlement.py",
        ["--start", start, "--end", end, "--accounts", "all", "--out", out_dir])
    print("-" * 64)
    if rc == 2:
        print("  导出已完成文件写出，但**期初快照缺失**（退出码 2）。")
        print("  持仓快照自改造上线后每交易日 09:25 / 15:05 各写一次，")
        print("  请等待至少一个交易日，或缩小区间到已有快照之后。")
    elif rc == 0:
        print(f"  导出完成。请查看 {out_dir}/export_report.txt 中的自检结果，")
        print("  特别是「逐只股数闭合」一节。")
    return rc


# ---------------------------------------------------------------------------
# Tushare 数据源配置
# ---------------------------------------------------------------------------
def _read_env_key(key: str) -> str:
    """从 .env 文件读取指定 key 的值。"""
    if not ENV_PATH.exists():
        return ""
    for raw_line in ENV_PATH.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        if k.strip() == key:
            return _strip_env_value(v)
    return ""

def _write_env_key(key: str, value: str) -> None:
    """在 .env 中设置或更新 KEY=value。"""
    if ENV_PATH.exists():
        lines = ENV_PATH.read_text(encoding="utf-8").splitlines()
    else:
        lines = []
    found = False
    for i, raw_line in enumerate(lines):
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, _ = line.partition("=")
        if k.strip() == key:
            lines[i] = f"{key}={value}"
            found = True
            break
    if not found:
        lines.append(f"{key}={value}")
    ENV_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")

def _mask_token(token: str) -> str:
    """Token 脱敏显示: 空=未配置, 只显示后8位。"""
    if not token:
        return "未配置"
    return "***" + token[-8:]

def cmd_tushare_config(_args) -> int:
    """Tushare 数据源配置子菜单。"""
    import webbrowser

    def _status():
        token = _read_env_key("TUSHARE_TOKEN")
        enabled = _read_env_key("ENABLE_TUSHARE_DATA_SOURCE").lower() in ("true", "1", "yes", "on")
        print("\n" + "=" * 48)
        print("  Tushare Pro 数据源 — 当前状态")
        print("=" * 48)
        print(f"  Token   : {_mask_token(token)}")
        print(f"  总开关  : {'✓ 已启用' if enabled else '✗ 已禁用'}")
        print(f"  说明    : 启用后在标准模式下优先于 Mootdx 获取历史K线和股票名称")
        print("-" * 48)

    while True:
        _status()
        print("  [1] 开启 / 关闭 Tushare 数据源")
        print("  [2] 修改 Tushare Token")
        print("  [3] 测试 Tushare 连通性")
        print("  [4] 打开 Tushare Pro 官网 (注册/获取 Token)")
        print("  [0] 返回主菜单")
        print()
        c = input("请选择 [0-4]: ").strip()

        if c == "0":
            return 0
        elif c == "1":
            current = _read_env_key("ENABLE_TUSHARE_DATA_SOURCE").lower() in ("true", "1", "yes", "on")
            new_val = "false" if current else "true"
            _write_env_key("ENABLE_TUSHARE_DATA_SOURCE", new_val)
            print(f"\n  ✓ ENABLE_TUSHARE_DATA_SOURCE → {new_val}")
            print("  ⚠ 重启 miniQMT 后生效")
            input("\n按回车键继续...")
        elif c == "2":
            print("\n请输入新的 Tushare Token (留空=取消):")
            new_token = input("> ").strip()
            if new_token:
                _write_env_key("TUSHARE_TOKEN", new_token)
                print(f"\n  ✓ TUSHARE_TOKEN → {_mask_token(new_token)}")
                print("  ⚠ 重启 miniQMT 后生效")
            else:
                print("  已取消")
            input("\n按回车键继续...")
        elif c == "3":
            print("\n正在测试 Tushare 连通性...")
            token = _read_env_key("TUSHARE_TOKEN")
            if not token:
                print("  ✗ TUSHARE_TOKEN 未配置，请先设置 Token")
                input("\n按回车键继续...")
                continue
            try:
                import tushare as ts
                ts.set_token(token)
                pro = ts.pro_api()
                df = pro.stock_basic(ts_code='000001.SZ', fields='name')
                if not df.empty:
                    print(f"  ✓ 连通正常！示例: 000001.SZ = {df.iloc[0]['name']}")
                else:
                    print("  ✗ Token 可能无效（返回空数据）")
            except ImportError:
                print("  ✗ tushare 包未安装 (pip install tushare)")
            except Exception as e:
                print(f"  ✗ 连通性测试失败: {e}")
            input("\n按回车键继续...")
        elif c == "4":
            webbrowser.open("https://tushare.pro")
            print("\n  已打开浏览器...")
            time.sleep(1)
        else:
            print(f"\n  无效选择: {c!r}")
            time.sleep(1)


# ---------------------------------------------------------------------------
# 大QMT IPC Trader 配置
# ---------------------------------------------------------------------------
def cmd_qmt_ipc_config(_args) -> int:
    """大QMT文件IPC Trader 配置子菜单。"""
    import webbrowser

    def _heartbeat_status():
        """扫描 IPC_ROOT 下所有账号子目录的心跳文件。"""
        ipc_root = _read_env_key("QMT_IPC_ROOT") or r"C:\QuantIPC"
        if not os.path.isdir(ipc_root):
            return []
        results = []
        for name in sorted(os.listdir(ipc_root)):
            sub = os.path.join(ipc_root, name)
            if not os.path.isdir(sub):
                continue
            hb = os.path.join(sub, "status", "heartbeat.json")
            if os.path.exists(hb):
                try:
                    age = time.time() - os.path.getmtime(hb)
                    alive = age < 10
                    with open(hb, encoding="utf-8") as f:
                        data = json.load(f)
                    acc = data.get("account_id", name)
                except Exception:
                    acc = name
                    alive = False
                    age = -1
                results.append((acc, alive, age))
        return results

    def _status():
        enabled = _read_env_key("ENABLE_QMT_IPC_FALLBACK").lower() in ("true", "1", "yes", "on")
        ipc_root = _read_env_key("QMT_IPC_ROOT") or "C:\\QuantIPC"
        print("\n" + "=" * 48)
        print("  大QMT文件IPC Trader — 当前状态")
        print("=" * 48)
        print(f"  总开关  : {'✓ 已启用' if enabled else '✗ 已禁用（主程序当前通道见 [p]）'}")
        print(f"  IPC目录 : {ipc_root}")
        hb_list = _heartbeat_status()
        if hb_list:
            print(f"  大QMT心跳:")
            for acc, alive, age in hb_list:
                tag = f"在线 ({age:.0f}秒前)" if alive else f"离线 (上次 {age:.0f}秒前)" if age > 0 else "离线"
                print(f"    {acc}: {tag}")
        else:
            print(f"  大QMT心跳: 未检测到 (等待 executor 启动)")
        if enabled:
            print("  提示    : 指令与回报存在轮询延迟，成交以柜台回报为准")
        print("-" * 48)

    while True:
        _status()
        print("  [1] 开启 / 关闭 大QMT IPC Fallback")
        print("  [2] 修改 IPC 文件目录")
        print("  [3] 打开部署操作手册")
        print("  [0] 返回主菜单")
        print()
        c = input("请选择 [0-3]: ").strip()

        if c == "0":
            return 0
        elif c == "1":
            current = _read_env_key("ENABLE_QMT_IPC_FALLBACK").lower() in ("true", "1", "yes", "on")
            new_val = "false" if current else "true"
            _set_trader_channel("ipc" if new_val == "true" else "miniqmt")
            print(f"\n  ✓ ENABLE_QMT_IPC_FALLBACK → {new_val}")
            if new_val == "true":
                print("  ℹ 大QMT模式: 所有交易通过文件IPC路由到 executor 执行")
            else:
                print("  ℹ xttrader 直连模式: 恢复默认行为")
            print("  ⚠ 重启 miniQMT 后生效")
            input("\n按回车键继续...")
        elif c == "2":
            current = _read_env_key("QMT_IPC_ROOT") or "C:\\QuantIPC"
            print(f"\n当前 IPC 目录: {current}")
            print("请输入新路径 (留空=取消):")
            new_path = input("> ").strip()
            if new_path:
                _write_env_key("QMT_IPC_ROOT", new_path)
                print(f"\n  ✓ QMT_IPC_ROOT → {new_path}")
                print("  ⚠ 两端路径必须一致，重启后生效")
            else:
                print("  已取消")
            input("\n按回车键继续...")
        elif c == "3":
            doc_path = PROJECT_ROOT / "qmt-trader" / "部署手册.md"
            if doc_path.exists():
                webbrowser.open(str(doc_path))
                print("\n  已打开部署手册...")
            else:
                print("\n  ✗ 部署手册未找到")
            time.sleep(1)
        else:
            print(f"\n  无效选择: {c!r}")
            time.sleep(1)


def _read_xttrader_status():
    """按环境变量优先级读取四选一通道，冲突配置单独提示。"""
    enabled = [mode for mode, key in (
        ("gateway", "ENABLE_XTQUANT_MANAGER"), ("ipc", "ENABLE_QMT_IPC_FALLBACK"),
        ("rpc", "ENABLE_QMT_RPC_FALLBACK"))
        if _env_value(key).lower() in ("true", "1", "yes", "on")]
    return "conflict" if len(enabled) > 1 else enabled[0] if enabled else "miniqmt"


def _set_trader_channel(mode):
    if mode not in ("miniqmt", "ipc", "rpc", "gateway"):
        raise ValueError("未知交易通道")
    mapping = {"ENABLE_XTQUANT_MANAGER": mode == "gateway",
               "ENABLE_QMT_IPC_FALLBACK": mode == "ipc",
               "ENABLE_QMT_RPC_FALLBACK": mode == "rpc"}
    for key, enabled in mapping.items():
        _write_env_key(key, "true" if enabled else "false")
    overridden = [key for key, enabled in mapping.items() if key in os.environ and
                  (os.environ[key].lower() in ("true", "1", "yes", "on")) != enabled]
    if overridden:
        print("  环境变量优先于 .env，请同步调整后重新打开控制台: " + ", ".join(overridden))


def _get_rpc_display_info():
    """获取 RPC 通道的只读显示信息（不下单、不ping）。"""
    transport = _read_env_key("QMT_RPC_TRANSPORT") or "redis"
    host = _read_env_key("QMT_RPC_REDIS_HOST") or "127.0.0.1"
    port = _read_env_key("QMT_RPC_REDIS_PORT") or "6379"
    db = _read_env_key("QMT_RPC_REDIS_DB") or "5"
    pwd = _read_env_key("QMT_RPC_REDIS_PASSWORD")
    allow_order = _read_env_key("QMT_RPC_ALLOW_ORDER").lower() in ("true", "1", "yes", "on")
    return transport, host, port, db, pwd, allow_order


def _collect_runtime_status() -> list:
    """主菜单底部的账号运行摘要，每账号一行。

    要通过 pid 文件/端口探测进程，比读配置慢，所以调用方应缓存结果，
    只在执行过可能改变运行状态的操作后重新采集。
    """
    try:
        accounts = load_accounts()
    except SystemExit:
        return ["  账号状态: [无法读取 account_config.json或无账号配置]"]
    if not accounts:
        return ["  账号状态: 无已配置账号"]

    all_ids = [a["account_id"] for a in accounts]
    base_port = _flask_base_port()
    running = 0
    rows = []
    for i, acc in enumerate(accounts):
        acc_id = acc["account_id"]
        pid, source = _resolve_account_process(acc_id, all_ids, cleanup_stale=False)
        alive = pid is not None and (source == "pid" or source.startswith("port:"))
        if alive:
            running += 1
        rows.append(f"   {'● 运行中' if alive else '○ 未运行'}  {acc_id:<12}"
                    f":{base_port + i:<6} {acc.get('qmt_path', '')}")
    return [f"  账号状态: {running}/{len(accounts)} 运行中"] + rows


def _print_xttrader_status():
    """在主菜单底部打印当前 xttrader 通道简述。"""
    mode = _read_xttrader_status()
    label = {"miniqmt": "✓ miniQMT (xttrader 直连)", "ipc": "✓ 大QMT 文件IPC",
             "rpc": "✓ 大QMT RPC", "gateway": "✓ XtQuantManager HTTP 网关",
             "conflict": "✗ 多个交易通道同时开启，请修正配置"}[mode]
    print(f"  XtTrader 通道: {label}")
    if mode == "rpc":
        transport, host, port, db, pwd, allow_order = _get_rpc_display_info()
        masked_pwd = ("<%d字符>" % len(pwd)) if pwd else "<空>"
        order_tag = "+下单" if allow_order else "只读"
        print(f"    RPC: {transport}://{host}:{port}/db{db}  密码={masked_pwd}  {order_tag}")
    elif mode == "gateway":
        print("    后端按账号配置；服务管理 [x] 配置，[y] 诊断，[z] 查询原回执")
    elif mode == "ipc":
        ipc_root = _read_env_key("QMT_IPC_ROOT") or "C:\\QuantIPC"
        print(f"    IPC: {ipc_root}")


def cmd_xttrader_config(_args) -> int:
    """XtTrader 通道总控子菜单：miniQMT / IPC-Trader / RPC-Trader 三选一统一管理。"""
    import webbrowser

    def _status():
        mode = _read_xttrader_status()
        print("\n" + "=" * 56)
        print("  XtTrader 交易通道 — 当前配置")
        print("=" * 56)
        for key, desc, mode_key in [
            ("miniqmt", "miniQMT xttrader 直连（默认）", "miniqmt"),
            ("ipc", "大QMT 文件 IPC Trader", "ipc"),
            ("rpc", "大QMT RPC Trader（Redis/ZMQ）", "rpc"),
            ("gateway", "XtQuantManager HTTP（网关账号可选 IPC）", "gateway"),
        ]:
            tag = " <<< 当前使用" if mode == mode_key else ""
            print(f"  {'✓' if mode == mode_key else ' '} {desc}{tag}")
        print("-" * 56)
        if mode == "rpc":
            transport, host, port, db, pwd, allow_order = _get_rpc_display_info()
            masked_pwd = ("<%d字符>" % len(pwd)) if pwd else "<空>"
            order_tag = "+下单" if allow_order else "只读"
            print(f"  RPC 详情: {transport}://{host}:{port}/db{db}")
            print(f"    密码: {masked_pwd}  |  下单: {order_tag}")
            print(f"    部署文档: docs/site/miniqmt/qmt-rpc-redis-setup.md")
        elif mode == "gateway":
            print("  HTTP 网关：服务管理 [x] 选择账号后端，[y] 诊断文件 IPC")
        elif mode == "conflict":
            print("  配置冲突：请通过下面的通道选项统一保存互斥开关")
        elif mode == "ipc":
            ipc_root = _read_env_key("QMT_IPC_ROOT") or "C:\\QuantIPC"
            print(f"  IPC 目录: {ipc_root}")
            print(f"    部署手册: qmt-trader/部署手册.md")
        else:
            print(f"  miniQMT xttrader 直连 (在 xtquant 可用时无需额外配置)")
        print("-" * 56)

    while True:
        _status()
        print("  [1] 切换到 miniQMT xttrader 直连（关闭 IPC 和 RPC）")
        print("  [2] 切换到大QMT 文件 IPC Trader")
        print("  [3] 切换到大QMT RPC Trader")
        print("  [4] RPC 连接配置 (host/port/db/password)")
        print("  [5] RPC 下单开关 (当前只读安全模式, 联调完成后再开)")
        print("  [6] 打开 RPC Redis 部署文档")
        print("  [7] 切换到 XtQuantManager HTTP 网关（后端按账号配置）")
        print("  [0] 返回主菜单")
        print()
        c = input("请选择 [0-7]: ").strip()

        if c == "0":
            return 0

        elif c == "1":
            _set_trader_channel("miniqmt")
            print("\n  ✓ 已切换到 miniQMT xttrader 直连")
            print("  ⚠ 重启 miniQMT 后生效")
            input("\n按回车键继续...")

        elif c == "2":
            # 先关掉 RPC（互斥）
            _set_trader_channel("ipc")
            print("\n  ✓ 已切换到大QMT 文件 IPC Trader")
            print("  ℹ 订单将通过文件 IPC 路由到大QMT executor 执行")
            ipc_root = _read_env_key("QMT_IPC_ROOT") or "C:\\QuantIPC"
            print(f"  ℹ IPC 目录: {ipc_root}")
            print("  ⚠ 重启 miniQMT 后生效")
            input("\n按回车键继续...")

        elif c == "3":
            # 先关掉 IPC（互斥）
            _set_trader_channel("rpc")
            print("\n  ✓ 已切换到大QMT RPC Trader")
            print("  ℹ 订单将通过 Redis RPC 路由到大QMT执行")
            print("  ℹ 默认连接: redis://127.0.0.1:6379/db5")
            print("  ℹ 下单默认关闭 (只读安全), 用菜单 [5] 可开启")
            print("  ⚠ 重启 miniQMT 后生效；无需 xtquant 连接")
            input("\n按回车键继续...")

        elif c == "7":
            _set_trader_channel("gateway")
            print("\n  ✓ 已保存 HTTP 网关通道；在服务管理 [x] 选择账号后端")
            print("  重启主程序后生效；IPC 网关不要同时开启本机 IPC 开关")
            input("\n按回车键继续...")

        elif c == "4":
            print("\n—— RPC Redis 连接配置 ——\n")
            for key, label, default in [
                ("QMT_RPC_REDIS_HOST", "Redis 主机地址", "127.0.0.1"),
                ("QMT_RPC_REDIS_PORT", "Redis 端口", "6379"),
                ("QMT_RPC_REDIS_DB", "Redis 库号", "5"),
            ]:
                current = _read_env_key(key) or default
                val = input(f"  {label} (当前={current}, 留空=不变): ").strip()
                if val:
                    _write_env_key(key, val)
            print("\n  —— Redis 密码 ——")
            current_pwd = _read_env_key("QMT_RPC_REDIS_PASSWORD")
            print(f"  当前密码: {'<空>' if not current_pwd else ('<' + str(len(current_pwd)) + '字符>')}")
            val = input("  新密码 (留空=不变, 输入 - 清空): ").strip()
            if val == "-":
                _write_env_key("QMT_RPC_REDIS_PASSWORD", "")
            elif val:
                _write_env_key("QMT_RPC_REDIS_PASSWORD", val)
            print("\n  ✓ Redis 连接配置已更新")
            print("  ⚠ 重启 miniQMT 后生效")
            input("\n按回车键继续...")

        elif c == "5":
            current = _read_env_key("QMT_RPC_ALLOW_ORDER").lower() in ("true", "1", "yes", "on")
            new_state = not current
            _write_env_key("QMT_RPC_ALLOW_ORDER", "true" if new_state else "false")
            print(f"\n  ✓ QMT_RPC_ALLOW_ORDER → {'true (允许下单)' if new_state else 'false (只读安全)'}")
            if new_state:
                print("  ⚠ 安全提醒:")
                print("     - 确保大QMT端 bigqmt_signal_trader_local_config.py 的")
                print("       rpc_allow_order_methods 也已同步改为 True")
                print("     - 建议先用模拟盘小额验证下单闭环再投入实盘")
            print("  ⚠ 重启 miniQMT 后生效")
            input("\n按回车键继续...")

        elif c == "6":
            doc_path = PROJECT_ROOT / "docs" / "site" / "miniqmt" / "qmt-rpc-redis-setup.md"
            if doc_path.exists():
                webbrowser.open(str(doc_path))
                print("\n  已打开 RPC Redis 部署文档...")
            else:
                print("\n  ✗ 文档未找到")
            time.sleep(1)

        else:
            print(f"\n  无效选择: {c!r}")
            time.sleep(1)


# ---------------------------------------------------------------------------
# 主菜单
# ---------------------------------------------------------------------------
def _console_release_version():
    try:
        release = json.loads((PROJECT_ROOT / "release_version.json").read_text(encoding="utf-8"))
        name = release.get("releaseName", "")
        return release["releaseVersion"] + (f" · {name}" if name else "")
    except (OSError, ValueError, KeyError):
        return "未标记版本"


def cmd_menu(_args) -> int:
    """交互式中文菜单循环（由 miniqmt.bat 启动）。

    所有中文 UI 在 Python 里渲染，console 已经被 miniqmt.bat 切到 UTF-8（chcp 65001）。
    Python 的 sys.stdout 也 reconfigure 为 utf-8，避免乱码。
    """
    SEPARATOR = "=" * 64
    DASH      = "-" * 64

    def pause_return():
        try:
            input("\n按回车键返回菜单...")
        except (KeyboardInterrupt, EOFError):
            pass

    def ask(prompt: str) -> str:
        try:
            return input(prompt).strip()
        except (KeyboardInterrupt, EOFError):
            return ""

    def _start_with_web_mode(simulation: bool, all_accounts: bool):
        """启动账号，先询问 Web 模式（记忆上次选择作为默认）。"""
        mode_label = "实盘" if not simulation else "模拟"
        scope_label = "所有账号" if all_accounts else "指定账号"
        pref = _load_web_mode_pref()
        mode_desc = f"web1.0 (Flask :{_flask_base_port()}起, 仅本机)" if pref == "1" else f"web2.0 (xtquant_manager :{_xqm_port()}, 全网卡)"
        print(f"\n[启动{scope_label} - {mode_label}模式]\n")
        web2 = ask(f"Web 界面 [1=web1.0, 2=web2.0] (默认 {pref}={mode_desc}): ")
        if web2 == "":
            web2 = pref  # 使用记忆偏好
        else:
            web2 = "2" if web2 == "2" else "1"  # 非 2 一律当 1
        _save_web_mode_pref(web2 == "2")
        web2 = web2 == "2"
        print()
        _do_start(None, simulation=simulation, web2=web2)

    def _do_start(accounts_str: str | None, simulation: bool, web2: bool):
        """实际启动逻辑。web2 模式下先启动 xtquant_manager。"""
        if web2:
            xqm_port = _xqm_port()
            xqm_host = _xqm_host()
            print("—— 步骤 1/2: 启动 xtquant_manager (web2.0 界面) ——")
            # 如果已经在运行就跳过启动
            if not _xqm_is_port_in_use(xqm_port):
                cmd_xqm_start(argparse.Namespace())
            else:
                if _xqm_health_check(XQM_CLIENT_HOST, xqm_port):
                    print("  ✓ xtquant_manager 已在运行")
                else:
                    print("  ⚠ xtquant_manager 端口被占用但健康检查失败，尝试重启...")
                    cmd_xqm_stop(argparse.Namespace())
                    time.sleep(1)
                    cmd_xqm_start(argparse.Namespace())
            print()
            print("—— 步骤 2/2: 启动交易策略 (main.py) ——")

        cmd_start(argparse.Namespace(accounts=accounts_str, simulation=simulation, web2=web2))

        if web2:
            print()
            print("=" * 48)
            print(f"  web2.0 访问地址: {_xqm_access_urls(xqm_host, xqm_port)}")
            print(f"  API 文档:        http://{XQM_CLIENT_HOST}:{xqm_port}/docs")
            print("=" * 48)

        pause_return()

    # 分页菜单：首页只放日常运行，其余折叠进二级页，一屏装得下。
    # 各页按键天然不重叠（env 用 0-4 / 首页用 5-9,a-c / services 用 d-m,v /
    # data 用 n-p,r-u），因此下面的分派链无需按页改写，只在入口做按键校验。
    PAGE_TITLES = {
        "env": "环境与部署",
        "services": "服务管理",
        "data": "数据与配置",
    }
    page = "main"
    last_status = None       # 缓存运行状态，避免每次回首页都重新扫进程

    while True:
        os.system("cls" if sys.platform == "win32" else "clear")
        print(SEPARATOR)
        if page == "main":
            print(f"                  miniQMT 总控制台 · {_console_release_version()}")
        else:
            print(f"                  miniQMT 总控制台 · {PAGE_TITLES[page]}")
        print(SEPARATOR)
        print(f"  工作目录 : {PROJECT_ROOT}")
        print(f"  Python   : {sys.executable}")
        print(DASH)

        if page == "main":
            # 日常运行是一屏内最常点的部分，压成三行；其余折叠进二级页
            print("  [日常运行]")
            print("    查看: [5] 账号配置      [6] 运行状态")
            print("    启动: [7] 全部(实盘)    [8] 全部(模拟)    [9] 指定账号")
            print("    停止: [a] 全部(优雅)    [b] 指定账号      [c] 强制全部")
            print("          (启动时可再选 web1.0 / web2.0)")
            print()
            print("  [更多功能]")
            print("   [1] 环境与部署  —  首次向导 / 检查环境 / 装依赖 / 校验配置 / git pull")
            print("   [2] 服务管理    —  XtQuantManager 网关 / 自动买入服务")
            print("   [3] 数据与配置  —  Tushare / IPC / XtTrader 通道 / 交割单数据")
            print()
            if last_status is None:
                last_status = _collect_runtime_status()
            for line in last_status:
                print(line)

        elif page == "env":
            print("  [首次部署 / 环境]")
            print("   [0] 首次部署向导（新电脑推荐先运行）")
            print("   [1] 检查 Python 环境与核心依赖")
            print("   [2] 安装/更新 Python 依赖 (自动选择 pip/uv)")
            print("   [3] 检查配置文件 (account_config.json, qmt_path)")
            print("   [4] 拉取最新代码 (git pull)")

        elif page == "services":
            print("  [XtQuantManager 网关]")
            print("   [d] 启动 xtquant_manager 服务")
            print("   [e] 停止 xtquant_manager 服务")
            print("   [f] 查看 xtquant_manager 状态")
            print("   [g] 打开 web2.0 UI")
            print("   [h] 重启 xtquant_manager 服务")
            print("   [i] 查看 xtquant_manager 实时日志")
            print("   [x] 网关账号后端配置 (预览 / 停机应用)")
            print("   [y] 网关文件 IPC 诊断 (只读)")
            print("   [z] 原 request_id 回执查询 (只读)")
            print()
            print("  [自动买入服务 miniqmt_autobuy]")
            print("   [j] 启动自动买入服务 (实盘，会真实下单)")
            print("   [v] 启动自动买入服务 (模拟，不下单)")
            print("   [k] 停止自动买入服务")
            print("   [l] 查看自动买入状态")
            print("   [m] 查看自动买入日志")
            print("   [w] 尾盘选股与买入控制 (配置 / 预热 / 启停)")

        elif page == "data":
            print("  [数据源 & 交易通道配置]")
            print("   [n] Tushare Pro 数据源配置")
            print("   [o] 大QMT IPC Trader 配置")
            print("   [p] XtTrader 通道总控 (直连 / HTTP 网关 / IPC / RPC)")
            print()
            print("  [交割单数据 (归因/对账)]")
            print("   [r] 数据库迁移 (建新表 + 扩展 trade_records)   ※需先停机")
            print("   [s] 历史回填 (补齐 account/标签/时间来源/手续费)  ※需先停机")
            print("   [t] 导入券商对账单 (回填真实成交时间)          ※需先停机")
            print("   [u] 导出标准交割单 (只读，随时可跑)")

        print()
        _print_xttrader_status()
        print(DASH)
        if page == "main":
            print("   [q] 退出")
            prompt = "请选择 [5-9, a-c, 1-3, q]: "
        else:
            print(f"   [b] 返回主菜单        [q] 退出")
            prompt = "请选择 (回车=返回主菜单): "
        print(SEPARATOR)

        choice = ask(prompt).lower()

        if choice == "q":
            print("\n再见!")
            return 0

        # ---- 分页导航与按键校验（原分派链保持不动）----
        if page != "main" and choice in ("b", ""):
            page = "main"
            continue

        if page == "main":
            if choice == "1":
                page = "env"
                continue
            if choice == "2":
                page = "services"
                continue
            if choice == "3":
                page = "data"
                continue
            if choice not in tuple("56789abc"):
                print(f"\n[警告] 无效选择: {choice!r}")
                time.sleep(1)
                continue
        elif page == "env":
            if choice not in tuple("01234"):
                print(f"\n[警告] 无效选择: {choice!r}")
                time.sleep(1)
                continue
        elif page == "services":
            if choice not in tuple("defghijklmvwxyz"):
                print(f"\n[警告] 无效选择: {choice!r}")
                time.sleep(1)
                continue
        elif page == "data":
            if choice not in tuple("noprstu"):
                print(f"\n[警告] 无效选择: {choice!r}")
                time.sleep(1)
                continue

        # 运行状态可能因上面的操作而变化，回首页时重新采集
        last_status = None

        # ---- 部署 / 环境 ----
        if choice == "0":
            print()
            cmd_setup_wizard(None)
            pause_return()

        elif choice == "1":
            print()
            cmd_check_env(None)
            pause_return()

        elif choice == "2":
            print()
            cmd_install_deps(None)
            pause_return()

        elif choice == "3":
            print()
            cmd_check_config(None)
            pause_return()

        elif choice == "4":
            print()
            cmd_git_pull(None)
            pause_return()

        # ---- 查看 ----
        elif choice == "5":
            print()
            cmd_list(None)
            pause_return()

        elif choice == "6":
            print()
            cmd_status(None)
            pause_return()

        # ---- 启动 ----
        elif choice == "7":
            print()
            _start_with_web_mode(simulation=False, all_accounts=True)

        elif choice == "8":
            print()
            _start_with_web_mode(simulation=True, all_accounts=True)

        elif choice == "9":
            print()
            cmd_list(None)
            print()
            acc = ask("请输入要启动的账号 ID (多个用英文逗号分隔): ")
            if not acc:
                continue
            sim = ask("模式 [1=实盘, 2=模拟] (默认 1): ") == "2"
            pref = _load_web_mode_pref()
            mode_desc = "web1.0 (Flask)" if pref == "1" else f"web2.0 (xtquant_manager :{_xqm_port()})"
            web2_input = ask(f"Web 界面 [1=web1.0, 2=web2.0] (默认 {pref}={mode_desc}): ")
            web2 = (web2_input if web2_input else pref) == "2"
            _save_web_mode_pref(web2)
            print()
            _do_start(acc, simulation=sim, web2=web2)

        # ---- 停止 ----
        elif choice == "a":
            print()
            cmd_stop(argparse.Namespace(accounts=None, force=False, timeout=30))
            pause_return()

        elif choice == "b":
            print()
            cmd_status(None)
            print()
            acc = ask("请输入要停止的账号 ID (多个用英文逗号分隔): ")
            if not acc:
                continue
            print()
            cmd_stop(argparse.Namespace(accounts=acc, force=False, timeout=30))
            pause_return()

        elif choice == "c":
            print("\n[警告] 将强制结束所有账号进程 (含 xtquant_manager 网关)，未保存数据可能丢失！")
            confirm = ask("确认强制停止? [y/N]: ")
            if confirm.lower() == "y":
                print()
                # 先停交易策略 (main.py)，再停网关
                cmd_stop(argparse.Namespace(accounts=None, force=True, timeout=0))
                print()
                if _xqm_is_port_in_use(_xqm_port()):
                    print("停止 xtquant_manager 网关...")
                    cmd_xqm_stop(argparse.Namespace())
            else:
                print("已取消。")
            pause_return()

        # ---- XtQuantManager 网关 ----
        elif choice == "d":
            print()
            cmd_xqm_start(None)
            pause_return()

        elif choice == "e":
            print()
            cmd_xqm_stop(None)
            pause_return()

        elif choice == "f":
            print()
            cmd_xqm_status(None)
            pause_return()

        elif choice == "g":
            print()
            cmd_xqm_ui(None)
            pause_return()

        elif choice == "h":
            print("\n[重启 xtquant_manager]\n")
            cmd_xqm_stop(None)
            # 等待端口完全释放（最多等 5 秒），确保新进程能绑定
            xqm_port = _xqm_port()
            for _ in range(10):
                if not _xqm_is_port_in_use(xqm_port):
                    break
                time.sleep(0.5)
            print()
            cmd_xqm_start(None)
            pause_return()

        elif choice == "i":
            print()
            cmd_xqm_logs(None)
            pause_return()

        elif choice == "x":
            cmd_xqm_backend(None)
            pause_return()

        elif choice == "y":
            cmd_xqm_ipc_status(None)
            pause_return()

        elif choice == "z":
            cmd_xqm_request(None)
            pause_return()

        # ---- 自动买入服务 ----
        elif choice == "j":
            print()
            cmd_autobuy_start(None)
            pause_return()

        elif choice == "v":
            print()
            cmd_autobuy_start_simulate(None)
            pause_return()

        elif choice == "k":
            print()
            cmd_autobuy_stop(None)
            pause_return()

        elif choice == "l":
            print()
            cmd_autobuy_status(None)
            pause_return()

        elif choice == "m":
            print()
            cmd_autobuy_logs(None)
            pause_return()

        elif choice == "w":
            cmd_sector_autobuy_menu(None)

        # ---- 数据源 & 交易通道配置 ----
        elif choice == "n":
            print()
            cmd_tushare_config(None)
            pause_return()

        elif choice == "o":
            print()
            cmd_qmt_ipc_config(None)
            pause_return()

        elif choice == "p":
            print()
            cmd_xttrader_config(None)
            pause_return()

        # ---- 交割单数据管道 ----
        elif choice == "r":
            print()
            cmd_settlement_migrate(None)
            pause_return()

        elif choice == "s":
            print()
            cmd_settlement_backfill(None)
            pause_return()

        elif choice == "t":
            print()
            cmd_settlement_import(None)
            pause_return()

        elif choice == "u":
            print()
            cmd_settlement_export(None)
            pause_return()

        else:
            print(f"\n[警告] 无效选择: {choice!r}")
            time.sleep(1)


def cmd_status(_args) -> int:
    accounts = load_accounts()
    print(f"{'账号 ID':<14} {'PID':<8} {'状态':<10} {'Web':<8} {'QMT 路径'}")
    print("-" * 78)
    base_port = _flask_base_port()
    all_ids = [a["account_id"] for a in accounts]
    for i, acc in enumerate(accounts):
        acc_id = acc["account_id"]
        pid, source = _resolve_account_process(acc_id, all_ids, cleanup_stale=False)
        if pid is None:
            status, pid_str = "未运行", "-"
        elif source == "pid":
            status, pid_str = "运行中", str(pid)
        elif source.startswith("port:"):
            status, pid_str = "运行中(端口)", str(pid)
        else:
            status, pid_str = "PID失效", str(pid)
        print(f"{acc_id:<14} {pid_str:<8} {status:<10} :{base_port+i:<6} {acc.get('qmt_path','')}")
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def main() -> int:
    parser = argparse.ArgumentParser(prog="miniqmt.bat", description="miniQMT 总控制台")
    parser.add_argument("--version", action="version", version=_console_release_version())
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list")

    sp = sub.add_parser("start")
    sp.add_argument("--accounts", help="逗号分隔的账号 ID 列表，不指定则全部")
    sp.add_argument("--simulation", action="store_true",
                    help="强制以模拟模式启动")

    sp = sub.add_parser("stop")
    sp.add_argument("--accounts", help="逗号分隔的账号 ID 列表，不指定则全部")
    sp.add_argument("--force", action="store_true",
                    help="跳过优雅关闭，直接 taskkill")
    sp.add_argument("--timeout", type=int, default=30,
                    help="优雅关闭等待秒数（默认 30）")

    sub.add_parser("status")
    sub.add_parser("menu")
    sub.add_parser("setup-wizard")
    sub.add_parser("check-env")
    sub.add_parser("install-deps")
    sub.add_parser("check-config")
    sub.add_parser("git-pull")
    sub.add_parser("xqm-start")
    sub.add_parser("xqm-stop")
    sub.add_parser("xqm-status")
    sub.add_parser("xqm-ui")
    sub.add_parser("xqm-log")
    sp = sub.add_parser("xqm-backend", help="预览或停机应用本机网关账号后端")
    sp.add_argument("--account", help="账号 ID；省略时交互选择")
    sp.add_argument("--backend", choices=("ipc", "xttrader"))
    sp.add_argument("--ipc-root", help="IPC 共享根目录（绝对路径）")
    sp.add_argument("--apply", action="store_true", help="应用配置；默认仅预览")
    sp = sub.add_parser("xqm-ipc-status", help="只读检查 IPC 心跳、账户及行情文件")
    sp.add_argument("--account", help="省略时检查全部本地 IPC 账号")
    sp = sub.add_parser("xqm-request", help="只读查询原请求回执，不重发委托")
    sp.add_argument("--account", help="网关账号 ID")
    sp.add_argument("--request-id", help="原 request_id")
    sub.add_parser("autobuy-start")
    sub.add_parser("autobuy-simulate")
    sub.add_parser("autobuy-stop")
    sub.add_parser("autobuy-status")
    sub.add_parser("autobuy-market-status", help="只读检查行情冷却和历史服务鉴权")
    sp = sub.add_parser("autobuy-market-check", help="只读验证自动选股行情，不下单")
    sp.add_argument("--gateway", action="store_true", help="验证 Tushare 历史服务")
    sp.add_argument("--fail-first-node", action="store_true", help="临时注入坏首节点")
    sp.add_argument("--output", default=str(PROJECT_ROOT / "logs" / "autobuy_market_probe.json"),
                    help="JSON 验证报告路径；相对路径以项目根目录为准")
    sub.add_parser("autobuy-history-serve", help="前台运行本机只读历史服务；已有恢复任务时不要重复启动")
    sub.add_parser("autobuy-log")
    sub.add_parser("autobuy-logs")
    sub.add_parser("autobuy-config")
    sub.add_parser("autobuy-recover")
    sp = sub.add_parser("autobuy-task")
    sp.add_argument("--enable", action="store_true", help="安装恢复任务；省略时卸载")
    sub.add_parser("sector-autobuy")
    sp = sub.add_parser("sector-autobuy-start")
    sp.add_argument("--simulate", action="store_true", help="模拟运行，不发送买入请求")
    sub.add_parser("sector-autobuy-prewarm")
    sp = sub.add_parser("chan-autobuy-start", help="启动缠论无人值守任务")
    sp.add_argument("--simulate", action="store_true", help="模拟运行，不发送买入请求")
    sub.add_parser("chan-autobuy-prewarm", help="预热缠论缓存，不发送买入请求")

    sub.add_parser("settlement-migrate")
    sub.add_parser("settlement-backfill")
    sub.add_parser("settlement-import")
    sub.add_parser("settlement-export")

    args = parser.parse_args()
    return {
        "list":          cmd_list,
        "start":         cmd_start,
        "stop":          cmd_stop,
        "status":        cmd_status,
        "menu":          cmd_menu,
        "setup-wizard":  cmd_setup_wizard,
        "check-env":     cmd_check_env,
        "install-deps":  cmd_install_deps,
        "check-config":  cmd_check_config,
        "git-pull":      cmd_git_pull,
        "xqm-start":     cmd_xqm_start,
        "xqm-stop":      cmd_xqm_stop,
        "xqm-status":    cmd_xqm_status,
        "xqm-ui":        cmd_xqm_ui,
        "xqm-log":       cmd_xqm_logs,
        "xqm-backend":   cmd_xqm_backend,
        "xqm-ipc-status": cmd_xqm_ipc_status,
        "xqm-request":   cmd_xqm_request,
        "autobuy-start":  cmd_autobuy_start,
        "autobuy-simulate": cmd_autobuy_start_simulate,
        "autobuy-stop":   cmd_autobuy_stop,
        "autobuy-status": cmd_autobuy_status,
        "autobuy-market-status": cmd_autobuy_market_status,
        "autobuy-market-check": cmd_autobuy_market_check,
        "autobuy-history-serve": cmd_autobuy_history_serve,
        "autobuy-log":    cmd_autobuy_logs,
        "autobuy-logs":   cmd_autobuy_logs,
        "autobuy-config": cmd_autobuy_config,
        "autobuy-recover": cmd_autobuy_recover,
        "autobuy-task": cmd_autobuy_task,
        "sector-autobuy": cmd_sector_autobuy_menu,
        "sector-autobuy-start": cmd_sector_autobuy_start,
        "sector-autobuy-prewarm": cmd_sector_autobuy_prewarm,
        "chan-autobuy-start": cmd_chan_autobuy_start,
        "chan-autobuy-prewarm": cmd_chan_autobuy_prewarm,
        "settlement-migrate":  cmd_settlement_migrate,
        "settlement-backfill": cmd_settlement_backfill,
        "settlement-import":   cmd_settlement_import,
        "settlement-export":   cmd_settlement_export,
    }[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main() or 0)
