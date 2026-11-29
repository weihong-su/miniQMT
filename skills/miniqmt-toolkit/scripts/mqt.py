#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
mqt.py — miniQMT 智能体工具箱（Agent Toolkit）

设计目标
--------
1. **只用标准库**，Python 3.8+ 即可运行：在项目依赖装好之前就能做环境体检。
2. **运行时发现，而不是硬编码**：子命令、菜单按键、配置开关、端口、Python 版本范围、
   依赖清单等全部在运行时从仓库源码（scripts/_launcher.py、config.py、miniqmt.bat、
   launcher.ini、.env.example …）解析。项目演进后，技能包自动跟随。
3. **安全优先**：任何会改变交易行为的动作（实盘、自动交易总开关、交易通道切换、改源码）
   都需要显式参数，默认只预览（dry-run）。绝不打印完整 token / 密码。
4. **不污染仓库**：状态、备份、计划任务包装脚本都写到仓库之外的 AGENT_HOME
   （Windows: %LOCALAPPDATA%\\miniqmt-agent，其他: ~/.local/state/miniqmt-agent，
   可用 MINIQMT_AGENT_HOME 覆盖）。

常用命令（完整列表: python mqt.py -h）
------------------------------------
  probe        发现仓库能力（版本/子命令/菜单/开关/端口/文档），--json 输出机器可读结果
  doctor       分层体检：git/uv/Python/依赖/xtquant/账号配置/QMT 客户端/端口/通道互斥
  python       解析项目实际使用的 Python（与 miniqmt.bat 的查找顺序一致）
  deps         安装/更新依赖（uv 优先，回退 pip）
  launcher     透传调用 scripts/_launcher.py（先校验子命令是否存在）
  env          读写项目根 .env（与 _launcher.py 相同语义，敏感值脱敏）
  channel      查看/切换交易通道：direct / xqm / ipc / rpc（默认预览）
  web          查看 web1.0/web2.0 状态，构建 web2.0，设置 Web 模式偏好
  health       HTTP 健康检查（Flask / xtquant_manager），退出码反映健康度
  watchdog     无人值守守护（配合计划任务，按交易时段拉起/补启）
  schedule     生成/安装/删除 Windows 计划任务（默认只打印）
  backup       一致性备份 SQLite 数据库与本机配置
  upgrade      安全升级：停机检查→备份→git pull --ff-only→依赖→能力差异
  selfcheck    技能包漂移自检：SKILL.md 中引用的命令/开关/文件是否仍存在
  sandbox      非 Windows 沙盒冒烟：桩 xtquant + 模拟模式启动并验证 Web/API
  state        读写智能体状态（引导进度、守护配置、实盘授权标记）
  autoop       查看/切换全局自动操作总开关（运行时开关，重启后默认关闭）
  init         非交互初始化（.env 安全默认值、空股票池），替代交互式 setup-wizard
  account      查看/添加 account_config.json 中的资金账号
"""

from __future__ import annotations

import argparse
import ast
import configparser
import datetime as _dt
import hashlib
import json
import os
import platform
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

TOOL_VERSION = "1.0.0"
IS_WIN = sys.platform == "win32"
SCRIPT_PATH = Path(__file__).resolve()
SKILLS_DIR = SCRIPT_PATH.parents[2]          # <root>/skills
TOOLKIT_DIR = SCRIPT_PATH.parents[1]         # <root>/skills/miniqmt-toolkit

SECRET_KEY_HINTS = ("TOKEN", "PASSWORD", "SECRET", "API_KEY")
TRUE_SET = {"1", "true", "yes", "on", "y", "t"}

# 交易通道与对应开关（三个可选后端互斥，见 position_manager._create_qmt_trader）
CHANNEL_FLAGS = {
    "xqm": "ENABLE_XTQUANT_MANAGER",
    "ipc": "ENABLE_QMT_IPC_FALLBACK",
    "rpc": "ENABLE_QMT_RPC_FALLBACK",
}

# QMT 客户端常见进程名（启发式，不同券商可能不同）
QMT_PROCESS_NAMES = ["XtMiniQmt.exe", "XtItClient.exe", "XtMiniQMT.exe"]


# ---------------------------------------------------------------------------
# 输出工具
# ---------------------------------------------------------------------------
def _configure_stdout():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def out(msg=""):
    print(msg, flush=True)


def dump(obj):
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str), flush=True)


def mask(value: str, keep: int = 4) -> str:
    if not value:
        return "<空>"
    if len(value) <= keep:
        return "***"
    return "***" + value[-keep:]


def mask_id(value: str) -> str:
    value = str(value or "")
    if len(value) <= 4:
        return value[:1] + "***" if value else ""
    return value[:2] + "***" + value[-2:]


def is_secret_key(key: str) -> bool:
    return any(h in key.upper() for h in SECRET_KEY_HINTS)


def is_placeholder(value: str) -> bool:
    v = (value or "").strip().lower()
    return (not v) or v.startswith("your") or v.endswith("-here") or v.endswith("_here")


# ---------------------------------------------------------------------------
# 仓库根目录与 AGENT_HOME
# ---------------------------------------------------------------------------
def _looks_like_root(p: Path) -> bool:
    return (p / "main.py").is_file() and (p / "scripts" / "_launcher.py").is_file()


def find_root(explicit: str | None = None) -> Path:
    cands = []
    if explicit:
        cands.append(Path(explicit))
    if os.environ.get("MINIQMT_HOME"):
        cands.append(Path(os.environ["MINIQMT_HOME"]))
    cands.append(SKILLS_DIR.parent)
    cwd = Path.cwd()
    cands.extend([cwd] + list(cwd.parents))
    for c in cands:
        try:
            c = c.expanduser().resolve()
        except Exception:
            continue
        if _looks_like_root(c):
            return c
    raise SystemExit(
        "[mqt] 找不到 miniQMT 仓库根目录（需要 main.py 与 scripts/_launcher.py）。\n"
        "      请用 --root <路径> 或设置环境变量 MINIQMT_HOME。"
    )


def agent_home(root: Path) -> Path:
    base = os.environ.get("MINIQMT_AGENT_HOME")
    if base:
        home = Path(base)
    elif IS_WIN:
        home = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "miniqmt-agent"
    else:
        home = Path.home() / ".local" / "state" / "miniqmt-agent"
    tag = hashlib.sha1(str(root).lower().encode("utf-8")).hexdigest()[:8]
    home = home / f"{root.name}-{tag}"
    home.mkdir(parents=True, exist_ok=True)
    return home


# ---------------------------------------------------------------------------
# .env 读写（语义与 scripts/_launcher.py 的 _read_env_key/_write_env_key 保持一致）
# ---------------------------------------------------------------------------
def _strip_quotes(v: str) -> str:
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
        return v[1:-1]
    return v


def read_env_file(path: Path) -> dict:
    data = {}
    if not path.exists():
        return data
    for raw in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        data[k.strip()] = _strip_quotes(v)
    return data


def write_env_key(path: Path, key: str, value: str) -> None:
    lines = path.read_text(encoding="utf-8-sig").splitlines() if path.exists() else []
    found = False
    for i, raw in enumerate(lines):
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, _ = line.partition("=")
        if k.strip() == key:
            lines[i] = f"{key}={value}"
            found = True
            break
    if not found:
        lines.append(f"{key}={value}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def effective_env(root: Path, key: str, default: str = "") -> str:
    """与 config.py 一致：进程/系统环境变量优先，其次 .env。"""
    v = os.environ.get(key)
    if v is not None and str(v).strip() != "":
        return _strip_quotes(v)
    return read_env_file(root / ".env").get(key, default)


def env_bool(root: Path, key: str, default: bool = False) -> bool:
    v = effective_env(root, key, "")
    if v == "":
        return default
    return v.strip().lower() in TRUE_SET


def env_int(root: Path, key: str, default: int) -> int:
    try:
        return int(effective_env(root, key, str(default)))
    except ValueError:
        return default


# ---------------------------------------------------------------------------
# 源码解析（probe 的核心）
# ---------------------------------------------------------------------------
def _parse(path: Path):
    try:
        return ast.parse(path.read_text(encoding="utf-8", errors="replace"), filename=str(path))
    except Exception:
        return None


def _literal(node):
    try:
        return ast.literal_eval(node)
    except Exception:
        return None


def parse_launcher(root: Path) -> dict:
    """解析 scripts/_launcher.py：子命令、参数、菜单按键、依赖清单、版本范围。"""
    path = root / "scripts" / "_launcher.py"
    info = {
        "path": str(path.relative_to(root)),
        "subcommands": {},
        "dispatch": {},
        "menu_only_functions": [],
        "menu": {},
        "constants": {},
    }
    tree = _parse(path)
    if tree is None:
        return info

    funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}

    # 模块级常量（依赖清单、版本范围、默认端口等）
    for n in tree.body:
        if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
            name = n.targets[0].id
            if name in ("CORE_DEPS", "XQM_DEPS", "RPC_DEPS", "SPECIAL_DEPS",
                        "SUPPORTED_PYTHON_MIN", "SUPPORTED_PYTHON_MAX", "FLASK_DEFAULT_PORT",
                        "XQM_DEFAULT_PORT", "XQM_DEFAULT_HOST", "QMT_PATH_CANDIDATES", "XQM_MODULE"):
                val = _literal(n.value)
                if val is not None:
                    info["constants"][name] = list(val) if isinstance(val, tuple) else val

    # 子命令：main() 中 sub.add_parser("x") 与随后 sp.add_argument(...)
    main_fn = funcs.get("main")
    if main_fn is not None:
        var_to_cmd = {}
        for stmt in ast.walk(main_fn):
            if isinstance(stmt, ast.Assign) and isinstance(stmt.value, ast.Call):
                call = stmt.value
                if isinstance(call.func, ast.Attribute) and call.func.attr == "add_parser" and call.args:
                    cmd = _literal(call.args[0])
                    for t in stmt.targets:
                        if isinstance(t, ast.Name):
                            var_to_cmd[t.id] = cmd
        # 按源码顺序扫描，sp 变量会被重复赋值，因此逐条语句处理
        current = {}
        for stmt in main_fn.body:
            for node in ast.walk(stmt):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    if node.func.attr == "add_parser" and node.args:
                        cmd = _literal(node.args[0])
                        if isinstance(cmd, str):
                            info["subcommands"].setdefault(cmd, [])
                    if node.func.attr == "add_argument" and isinstance(node.func.value, ast.Name):
                        var = node.func.value.id
                        cmd = current.get(var)
                        if cmd and node.args:
                            flag = _literal(node.args[0])
                            if isinstance(flag, str):
                                info["subcommands"].setdefault(cmd, []).append(flag)
            if isinstance(stmt, ast.Assign) and isinstance(stmt.value, ast.Call):
                call = stmt.value
                if isinstance(call.func, ast.Attribute) and call.func.attr == "add_parser" and call.args:
                    cmd = _literal(call.args[0])
                    for t in stmt.targets:
                        if isinstance(t, ast.Name):
                            current[t.id] = cmd
        # dispatch 字典：{"list": cmd_list, ...}
        for node in ast.walk(main_fn):
            if isinstance(node, ast.Dict) and node.keys and all(isinstance(k, ast.Constant) for k in node.keys if k):
                mapping = {}
                for k, v in zip(node.keys, node.values):
                    if isinstance(k, ast.Constant) and isinstance(v, ast.Name):
                        mapping[k.value] = v.id
                if len(mapping) >= 3:
                    info["dispatch"] = mapping
    dispatched = set(info["dispatch"].values())
    info["menu_only_functions"] = sorted(
        n for n in funcs if n.startswith("cmd_") and n not in dispatched and n != "cmd_menu"
    )

    # 菜单：cmd_menu 中按 page 分组的 print("[x] 说明")
    menu_fn = funcs.get("cmd_menu")
    if menu_fn is not None:
        key_re = re.compile(r"\[([0-9a-z])\]\s*([^\[\n]+)")

        def collect(nodes, page):
            for node in nodes:
                if isinstance(node, ast.If):
                    t = node.test
                    pg = page
                    if (isinstance(t, ast.Compare) and isinstance(t.left, ast.Name) and t.left.id == "page"
                            and t.comparators and isinstance(t.comparators[0], ast.Constant)):
                        pg = t.comparators[0].value
                    collect(node.body, pg)
                    collect(node.orelse, page)
                    continue
                for sub in ast.walk(node):
                    if (isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name) and sub.func.id == "print"
                            and sub.args):
                        s = _const_str(sub.args[0])
                        if not s:
                            continue
                        for m in key_re.finditer(s):
                            key, label = m.group(1), m.group(2).strip(" -—")
                            label = re.split(r"\s{3,}|\s+—\s+", label)[0].strip()
                            info["menu"].setdefault(page, {}).setdefault(key, label)

        for stmt in menu_fn.body:
            if isinstance(stmt, ast.While):
                collect(stmt.body, "main")
    return info


def _const_str(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        parts = []
        for v in node.values:
            if isinstance(v, ast.Constant):
                parts.append(str(v.value))
            else:
                parts.append("{}")
        return "".join(parts)
    return None


def parse_config(root: Path) -> dict:
    """解析 config.py 中的开关：来源是环境变量（可用 .env 切换）还是源码常量。"""
    path = root / "config.py"
    result = {}
    tree = _parse(path)
    if tree is None:
        return result
    env_funcs = {"_env_bool", "_env_int", "_env_str", "_env_float"}
    for n in tree.body:
        if not (isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name)):
            continue
        name = n.targets[0].id
        if not re.match(r"^[A-Z][A-Z0-9_]+$", name):
            continue
        interesting = (name.startswith("ENABLE_") or name.startswith("WEB_") or name.startswith("XTQUANT_MANAGER")
                       or name.startswith("QMT_IPC_ROOT") or name in ("QMT_RPC_ALLOW_ORDER", "GRID_REQUIRE_PROFIT_TRIGGERED",
                                                                      "MARKET_HEALTH_OBSERVE_ONLY", "DEBUG", "LOG_LEVEL"))
        if not interesting:
            continue
        entry = {"line": n.lineno, "source": "code", "env": None, "default": None}
        v = n.value
        if isinstance(v, ast.Call):
            fname = v.func.id if isinstance(v.func, ast.Name) else (
                v.func.attr if isinstance(v.func, ast.Attribute) else "")
            if fname in env_funcs or fname == "get":
                if v.args:
                    env_name = _literal(v.args[0])
                    if isinstance(env_name, str):
                        entry["source"] = "env"
                        entry["env"] = env_name
                        entry["default"] = _literal(v.args[1]) if len(v.args) > 1 else None
        elif isinstance(v, ast.BoolOp):
            # 形如 os.environ.get("X") or f"..."
            for sub in ast.walk(v):
                if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute) and sub.func.attr == "get" and sub.args:
                    env_name = _literal(sub.args[0])
                    if isinstance(env_name, str):
                        entry["source"] = "env"
                        entry["env"] = env_name
                        break
        else:
            entry["default"] = _literal(v)
        result[name] = entry
    return result


def parse_env_example(root: Path) -> list:
    path = root / ".env.example"
    keys = []
    if path.exists():
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            m = re.match(r"^#?\s*([A-Z][A-Z0-9_]+)=", line.strip())
            if m and m.group(1) not in keys:
                keys.append(m.group(1))
    return keys


def parse_launcher_ini(root: Path) -> dict:
    path = root / "launcher.ini"
    cp = configparser.ConfigParser(interpolation=None)
    try:
        cp.read(path, encoding="utf-8")
    except Exception:
        return {}
    return {s: dict(cp.items(s)) for s in cp.sections()}


def parse_miniqmt_bat(root: Path) -> dict:
    path = root / "miniqmt.bat"
    info = {}
    if path.exists():
        text = path.read_text(encoding="utf-8", errors="replace")
        m = re.search(r'set "PREFERRED_PYTHON_EXE=([^"]*)"', text)
        if m:
            info["preferred_python"] = m.group(1)
        m = re.search(r'set "LAUNCHER=%WORK_DIR%\\([^"]+)"', text)
        if m:
            info["launcher"] = m.group(1).replace("\\", "/")
        m = re.search(r'"%PYTHON_EXE%" "%LAUNCHER%" (\w+)', text)
        if m:
            info["entry_subcommand"] = m.group(1)
    return info


def load_accounts(root: Path) -> tuple:
    path = root / "account_config.json"
    if not path.exists():
        return [], "missing"
    try:
        cfg = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception as e:
        return [], f"invalid: {e}"
    accounts = cfg.get("accounts") or []
    if not accounts:
        accounts = [{
            "account_id": cfg.get("account_id", ""),
            "account_type": cfg.get("account_type", "STOCK"),
            "qmt_path": cfg.get("qmt_path", ""),
        }]
    return [a for a in accounts if a.get("account_id")], "ok"


def probe(root: Path) -> dict:
    launcher = parse_launcher(root)
    cfg = parse_config(root)
    ini = parse_launcher_ini(root)
    accounts, acc_status = load_accounts(root)
    env_local = read_env_file(root / ".env")
    rel = {}
    try:
        rel = json.loads((root / "release_version.json").read_text(encoding="utf-8"))
    except Exception:
        pass
    web2_pkg = {}
    try:
        web2_pkg = json.loads((root / "web2.0" / "package.json").read_text(encoding="utf-8")).get("scripts", {})
    except Exception:
        pass
    base_port = env_int(root, "WEB_SERVER_PORT", launcher["constants"].get("FLASK_DEFAULT_PORT", 5000))
    xqm_port = env_int(root, "XQM_PORT", launcher["constants"].get("XQM_DEFAULT_PORT", 8888))

    scripts = {}
    for p in sorted((root / "scripts").glob("*.py")):
        doc = ""
        tree = _parse(p)
        if tree is not None:
            d = ast.get_docstring(tree) or ""
            doc = d.strip().splitlines()[0] if d.strip() else ""
        scripts[p.name] = doc
    probes = sorted(str(p.relative_to(root)).replace("\\", "/") for p in (root / "qmt-trader").glob("probe_*.py"))

    docs = {}
    for rel_path in [
        "QUICK_START.md", "README.md", "CLAUDE.md", "CHANGELOG.md", "utils/INSTALL.md",
        "docs/site/miniqmt/unattended.md", "docs/site/miniqmt/web-frontend.md",
        "docs/site/miniqmt/configuration.md", "docs/site/miniqmt/qmt-ipc-fallback.md",
        "docs/site/miniqmt/qmt-rpc-redis-setup.md", "docs/site/xqm/guides/miniqmt-integration.md",
        "docs/site/xqm/configuration/unattended.md", "qmt-trader/部署手册.md", "web2.0/VERCEL_DEPLOY.md",
    ]:
        docs[rel_path] = (root / rel_path).exists()

    runtime = {}
    for a in accounts:
        aid = a["account_id"]
        pid_file = root / f"data_{aid}" / "pid.txt"
        runtime[mask_id(aid)] = {
            "pid_file": pid_file.exists(),
            "pid": _read_int(pid_file),
        }

    def _env_view(k, v):
        return mask(v) if is_secret_key(k) else v

    return {
        "tool_version": TOOL_VERSION,
        "root": str(root),
        "os": platform.platform(),
        "is_windows": IS_WIN,
        "release_version": rel.get("releaseVersion"),
        "git": _git_info(root),
        "launcher": launcher,
        "miniqmt_bat": parse_miniqmt_bat(root),
        "launcher_ini": ini,
        "config_switches": cfg,
        "env_example_keys": parse_env_example(root),
        "env_local": {k: _env_view(k, v) for k, v in env_local.items()},
        "ports": {"flask_base": base_port, "xqm": xqm_port,
                  "xqm_host": effective_env(root, "XQM_HOST", launcher["constants"].get("XQM_DEFAULT_HOST", "0.0.0.0"))},
        "accounts": {"status": acc_status, "count": len(accounts),
                     "items": [{"account_id": mask_id(a["account_id"]),
                                "flask_port": base_port + i,
                                "qmt_path": a.get("qmt_path", ""),
                                "qmt_path_exists": bool(a.get("qmt_path")) and Path(a.get("qmt_path", "")).exists()}
                               for i, a in enumerate(accounts)]},
        "files": {
            "account_config.json": (root / "account_config.json").exists(),
            ".env": (root / ".env").exists(),
            "stock_pool.json": (root / "stock_pool.json").exists(),
            "xtquant_manager_config.json": (root / "xtquant_manager_config.json").exists(),
            "requirements": (ini.get("Project", {}).get("requirements_file") or "utils/requirements.txt"),
        },
        "web": {
            "web1_index": (root / "web1.0" / "index.html").exists(),
            "web2_package_scripts": web2_pkg,
            "web2_dist_built": (root / "web2.0" / "dist" / "index.html").exists(),
            "web2_node_modules": (root / "web2.0" / "node_modules").exists(),
            "web_mode_pref": _read_text(root / "data" / ".web_mode"),
        },
        "xqm": {
            "module": (root / "xtquant_manager" / "__main__.py").exists(),
            "manager_bat": (root / "xtquant_manager" / "xqm_manager.bat").exists(),
            "pid": _read_int(root / "data" / ".xqm_manager.pid"),
        },
        "scripts": scripts,
        "qmt_probes": probes,
        "docs": docs,
        "runtime": runtime,
    }


def _read_int(p: Path):
    try:
        return int(p.read_text(encoding="ascii").strip())
    except Exception:
        return None


def _read_text(p: Path):
    try:
        return p.read_text(encoding="utf-8").strip()
    except Exception:
        return None


def _git_info(root: Path) -> dict:
    if not (root / ".git").exists():
        return {"is_repo": False}
    def g(*args):
        try:
            r = subprocess.run(["git", *args], cwd=str(root), capture_output=True, text=True, timeout=10)
            return r.stdout.strip() if r.returncode == 0 else None
        except Exception:
            return None
    dirty = g("status", "--porcelain", "--untracked-files=no")
    return {
        "is_repo": True,
        "branch": g("rev-parse", "--abbrev-ref", "HEAD"),
        "commit": g("rev-parse", "--short", "HEAD"),
        "remote": g("config", "--get", "remote.origin.url"),
        "tracked_changes": [l[3:] for l in (dirty or "").splitlines() if l.strip()],
    }


# ---------------------------------------------------------------------------
# Python 解析（镜像 miniqmt.bat 的查找顺序）
# ---------------------------------------------------------------------------
def _py_version(exe: str):
    try:
        r = subprocess.run([exe, "-c", "import sys;print('%d.%d.%d'%sys.version_info[:3])"],
                           capture_output=True, text=True, timeout=20)
        if r.returncode == 0:
            return tuple(int(x) for x in r.stdout.strip().split("."))
    except Exception:
        pass
    return None


def python_candidates(root: Path) -> list:
    ini = parse_launcher_ini(root).get("Environment", {})
    env_type = (ini.get("env_type") or "").lower()
    venv_dir = ini.get("uv_venv_dir") or ".venv"
    conda_env = ini.get("conda_env") or "python39"
    bin_rel = ("Scripts", "python.exe") if IS_WIN else ("bin", "python")
    cands = []
    for k in ("MINIQMT_PYTHON_EXE", "PYTHON_EXE"):
        if os.environ.get(k):
            cands.append((os.environ[k], f"环境变量 {k}"))
    pref = parse_miniqmt_bat(root).get("preferred_python")
    if pref and IS_WIN:
        cands.append((pref, "miniqmt.bat PREFERRED_PYTHON_EXE"))
    if env_type == "uv":
        cands.append((str(root / venv_dir / bin_rel[0] / bin_rel[1]), "launcher.ini UV_VENV_DIR"))
    cands.append((str(root / ".venv" / bin_rel[0] / bin_rel[1]), "项目 .venv"))
    cands.append((str(root / "venv" / bin_rel[0] / bin_rel[1]), "项目 venv"))
    conda_roots = [os.environ.get("CONDA_PREFIX", "")]
    home = Path.home()
    for r in (home / "anaconda3", home / "miniconda3", Path("C:/ProgramData/Anaconda3"),
              Path("C:/ProgramData/Miniconda3"), Path("C:/Anaconda3"), Path("C:/Miniconda3")):
        conda_roots.append(str(r))
    for r in conda_roots:
        if not r:
            continue
        exe = Path(r) / "envs" / conda_env / ("python.exe" if IS_WIN else "bin/python")
        cands.append((str(exe), f"conda 环境 {conda_env}"))
    for name in ("python", "python3"):
        w = shutil.which(name)
        if w:
            cands.append((w, "PATH"))
    return cands


def resolve_python(root: Path, explicit: str | None = None) -> tuple:
    if explicit:
        v = _py_version(explicit)
        return (explicit, "命令行 --python", v) if v else (None, "命令行 --python 无效", None)
    for exe, src in python_candidates(root):
        if exe and Path(exe).exists():
            v = _py_version(exe)
            if v and v >= (3, 8):
                return exe, src, v
    return None, "未找到", None


def supported_range(root: Path) -> tuple:
    c = parse_launcher(root)["constants"]
    lo = tuple(c.get("SUPPORTED_PYTHON_MIN") or (3, 8))
    hi = tuple(c.get("SUPPORTED_PYTHON_MAX") or (3, 11))
    return lo, hi


# ---------------------------------------------------------------------------
# 进程 / 端口
# ---------------------------------------------------------------------------
def pid_alive(pid) -> bool:
    if not pid:
        return False
    if IS_WIN:
        try:
            r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True, timeout=5)
            return str(pid) in r.stdout
        except Exception:
            return False
    try:
        os.kill(int(pid), 0)
        return True
    except Exception:
        return False


def port_open(port: int, host: str = "127.0.0.1") -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.5)
    try:
        return s.connect_ex((host, int(port))) == 0
    except OSError:
        return False
    finally:
        s.close()


def windows_processes() -> list:
    if not IS_WIN:
        return []
    try:
        r = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, timeout=10)
        names = []
        for line in r.stdout.splitlines():
            if line.startswith('"'):
                names.append(line.split('","')[0].strip('"'))
        return names
    except Exception:
        return []


def account_running(root: Path, account_id: str, index: int, base_port: int) -> dict:
    pid = _read_int(root / f"data_{account_id}" / "pid.txt")
    alive = pid_alive(pid)
    port = base_port + index
    return {"pid": pid, "pid_alive": alive, "port": port, "port_open": port_open(port),
            "running": alive or port_open(port)}


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------
def http_get(url: str, token: str = "", timeout: float = 5.0, headers: dict | None = None):
    req = urllib.request.Request(url, method="GET")
    if token:
        req.add_header("X-API-Token", token)
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            try:
                return resp.status, json.loads(body)
            except Exception:
                return resp.status, body[:300]
    except urllib.error.HTTPError as e:
        return e.code, None
    except Exception as e:
        return None, str(e)


# ---------------------------------------------------------------------------
# 命令：probe / python
# ---------------------------------------------------------------------------
def cmd_probe(args, root):
    data = probe(root)
    home = agent_home(root)
    (home / "last_probe.json").write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    if args.json:
        dump(data)
        return 0
    out(f"miniQMT 仓库: {data['root']}  版本: {data['release_version']}  "
        f"git: {data['git'].get('branch')}@{data['git'].get('commit')}")
    out(f"系统: {data['os']}")
    out("")
    out("[launcher 子命令]  python scripts/_launcher.py <子命令>")
    for k, flags in data["launcher"]["subcommands"].items():
        out(f"  - {k} {' '.join(flags)}".rstrip())
    if data["launcher"]["menu_only_functions"]:
        out("  仅菜单可用（无 CLI 子命令）: " + ", ".join(data["launcher"]["menu_only_functions"]))
    out("")
    out("[miniqmt.bat 菜单按键]")
    for page, items in data["launcher"]["menu"].items():
        out(f"  页面 {page}: " + "  ".join(f"[{k}]{v}" for k, v in items.items()))
    out("")
    out("[关键开关]  source=env 表示可通过 .env/环境变量切换；code 表示需改 config.py")
    for k in ("ENABLE_SIMULATION_MODE", "ENABLE_AUTO_OPERATION", "ENABLE_AUTO_TRADING", "ENABLE_XTQUANT_MANAGER",
              "ENABLE_QMT_IPC_FALLBACK", "ENABLE_QMT_RPC_FALLBACK", "ENABLE_THREAD_MONITOR", "ENABLE_GRID_TRADING"):
        e = data["config_switches"].get(k)
        if e:
            out(f"  {k:<28} source={e['source']:<4} env={e['env'] or '-':<26} default={e['default']}  (config.py:{e['line']})")
    out("")
    out(f"[端口] Flask 基础端口={data['ports']['flask_base']}  xtquant_manager={data['ports']['xqm_host']}:{data['ports']['xqm']}")
    out(f"[账号] 状态={data['accounts']['status']} 数量={data['accounts']['count']}")
    for a in data["accounts"]["items"]:
        out(f"  - {a['account_id']}  Flask:{a['flask_port']}  qmt_path={a['qmt_path']}  存在={a['qmt_path_exists']}")
    out(f"[Web] web1.0={'有' if data['web']['web1_index'] else '无'}  web2.0 已构建={data['web']['web2_dist_built']}  "
        f"偏好={data['web']['web_mode_pref'] or '未设置(默认1)'}")
    out(f"[文件] " + "  ".join(f"{k}={'✓' if v is True else ('✗' if v is False else v)}" for k, v in data["files"].items()))
    missing_docs = [k for k, v in data["docs"].items() if not v]
    if missing_docs:
        out("[注意] 以下文档已不存在（项目可能重构过，请以新文档为准）: " + ", ".join(missing_docs))
    out(f"\n完整结果: python {SCRIPT_PATH.name} probe --json   （已缓存到 {home / 'last_probe.json'}）")
    return 0


def cmd_python(args, root):
    exe, src, ver = resolve_python(root, args.python)
    lo, hi = supported_range(root)
    if args.list:
        for c, s in python_candidates(root):
            out(f"  {'✓' if Path(c).exists() else '·'} {c}   ({s})")
    if not exe:
        out("✗ 未找到可用的 Python 3.8+。请先执行技能 miniqmt-env-setup（uv venv --python 3.9）。")
        return 1
    ok = lo <= ver[:2] <= hi
    out(exe)
    if not args.quiet:
        out(f"  来源={src}  版本={'.'.join(map(str, ver))}  "
            f"{'✓ 在已验证范围' if ok else '✗ 不在已验证范围'} {lo[0]}.{lo[1]}-{hi[0]}.{hi[1]}")
    return 0 if ok else 2


# ---------------------------------------------------------------------------
# 命令：doctor
# ---------------------------------------------------------------------------
def cmd_doctor(args, root):
    checks = []

    def add(cid, level, msg, fix=""):
        checks.append({"id": cid, "level": level, "msg": msg, "fix": fix})

    p = probe(root)
    lo, hi = supported_range(root)

    # 1. 基础工具
    add("os", "PASS" if IS_WIN else "WARN", p["os"],
        "" if IS_WIN else "QMT/xtquant 仅支持 Windows；非 Windows 只能做 sandbox 冒烟测试")
    for tool, fix in (("git", "winget install --id Git.Git -e  或 https://git-scm.com/download/win"),
                      ("uv", 'powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"')):
        w = shutil.which(tool)
        add(f"tool.{tool}", "PASS" if w else ("FAIL" if tool == "git" else "WARN"), f"{tool}: {w or '未安装'}", "" if w else fix)
    node = shutil.which("node")
    add("tool.node", "PASS" if node else "INFO", f"node: {node or '未安装（仅构建 web2.0 时需要）'}",
        "" if node else "winget install OpenJS.NodeJS.LTS")

    # 2. Python
    exe, src, ver = resolve_python(root, getattr(args, "python", None))
    if not exe:
        add("python", "FAIL", "未找到项目 Python 3.8+", f"uv venv .venv --python 3.9 （已验证范围 {lo}-{hi}）")
    else:
        ok = lo <= ver[:2] <= hi
        add("python", "PASS" if ok else "FAIL", f"{exe} ({src}) = {'.'.join(map(str, ver))}",
            "" if ok else f"xtquant 二进制覆盖 {lo}-{hi}，请用 uv venv .venv --python 3.9 重建")

    # 3. 依赖（用项目 Python 执行；清单来自 _launcher.py 的 CORE_DEPS 等常量）
    c = p["launcher"]["constants"]
    groups = {"core": c.get("CORE_DEPS", []), "xqm": c.get("XQM_DEPS", []), "rpc": c.get("RPC_DEPS", [])}
    if exe:
        code = ("import importlib,json,sys\n"
                "groups=json.loads(sys.argv[1]);res={}\n"
                "for g,mods in groups.items():\n"
                "  miss=[]\n"
                "  for m in mods:\n"
                "    try: importlib.import_module(m)\n"
                "    except Exception: miss.append(m)\n"
                "  res[g]=miss\n"
                "try:\n"
                "  from xtquant import xtdata, xttrader\n"
                "  res['xtquant']=['STUB'] if getattr(xtdata,'SANDBOX_STUB',False) else []\n"
                "except Exception as e: res['xtquant']=[type(e).__name__+': '+str(e)[:120]]\n"
                "print(json.dumps(res))\n")
        try:
            r = subprocess.run([exe, "-c", code, json.dumps(groups)], cwd=str(root), capture_output=True,
                               text=True, timeout=120)
            res = json.loads(r.stdout.strip().splitlines()[-1])
        except Exception as e:
            res = None
            add("deps", "FAIL", f"依赖检查执行失败: {e}", "python mqt.py deps")
        if res is not None:
            add("deps.core", "PASS" if not res["core"] else "FAIL",
                "核心依赖齐全" if not res["core"] else f"缺失: {', '.join(res['core'])}",
                "" if not res["core"] else f"python {SCRIPT_PATH.name} deps")
            add("deps.xqm", "PASS" if not res["xqm"] else "WARN",
                "web2.0/xtquant_manager 依赖齐全" if not res["xqm"] else f"缺失: {', '.join(res['xqm'])}",
                "" if not res["xqm"] else f"python {SCRIPT_PATH.name} deps")
            add("deps.rpc", "PASS" if not res["rpc"] else "INFO",
                "RPC 可选依赖齐全" if not res["rpc"] else f"未装（仅 RPC 通道需要）: {', '.join(res['rpc'])}")
            xt = res.get("xtquant", [])
            if not xt:
                add("xtquant", "PASS", "from xtquant import xtdata, xttrader 成功")
            elif xt == ["STUB"]:
                add("xtquant", "WARN", "当前加载的是沙盒桩 xtquant（非真实券商 SDK）", "仅沙盒可用；生产环境请恢复仓库 xtquant/")
            else:
                add("xtquant", "FAIL" if IS_WIN else "WARN", f"xtquant 导入失败: {xt[0]}",
                    "Windows 上确认 Python 版本在 cp36-cp311 之间、仓库 xtquant/ 目录完整；见技能 miniqmt-broker-qmt")

    # 4. 本机配置
    acc = p["accounts"]
    if acc["status"] == "missing":
        add("account_config", "FAIL", "account_config.json 不存在",
            "python scripts/_launcher.py setup-wizard  或按技能 miniqmt-broker-qmt 生成")
    elif acc["status"] != "ok":
        add("account_config", "FAIL", f"account_config.json 无法解析: {acc['status']}", "修正 JSON 格式（UTF-8 编码）")
    else:
        bad = [a for a in acc["items"] if not a["qmt_path_exists"]]
        add("account_config", "PASS" if not bad else ("FAIL" if IS_WIN else "WARN"),
            f"{acc['count']} 个账号；qmt_path 不存在: {[a['account_id'] for a in bad]}" if bad else f"{acc['count']} 个账号，qmt_path 均存在",
            "" if not bad else "qmt_path 必须指向券商 QMT 安装目录下的 userdata_mini")
    add(".env", "PASS" if p["files"][".env"] else "WARN", ".env 存在" if p["files"][".env"] else ".env 不存在",
        "" if p["files"][".env"] else "python scripts/_launcher.py setup-wizard（会生成安全默认值）")
    add("stock_pool", "PASS" if p["files"]["stock_pool.json"] else "INFO",
        "stock_pool.json 存在" if p["files"]["stock_pool.json"] else "stock_pool.json 不存在（setup-wizard 会建空池）")

    # 5. 通道互斥
    enabled = []
    for ch, flag in CHANNEL_FLAGS.items():
        e = p["config_switches"].get(flag, {})
        if e.get("source") == "env":
            if env_bool(root, e["env"], bool(e.get("default"))):
                enabled.append(flag)
        elif e.get("default"):
            enabled.append(flag)
    add("channel", "PASS" if len(enabled) <= 1 else "FAIL",
        f"交易通道: {enabled[0] if enabled else 'xttrader 直连（默认）'}" if len(enabled) <= 1 else f"互斥开关同时开启: {enabled}",
        "" if len(enabled) <= 1 else f"python {SCRIPT_PATH.name} channel set direct --apply")

    # 6. 安全
    xqm_host = p["ports"]["xqm_host"]
    tok = effective_env(root, "XQM_API_TOKEN") or effective_env(root, "QMT_API_TOKEN")
    if xqm_host in ("0.0.0.0", "::") and is_placeholder(tok):
        add("security.xqm", "WARN", f"xtquant_manager 绑定 {xqm_host} 但未设置有效 Token",
            f"python {SCRIPT_PATH.name} env set QMT_API_TOKEN --generate   或把 XQM_HOST 改为 127.0.0.1")
    else:
        add("security.xqm", "PASS", f"xtquant_manager 绑定 {xqm_host}，Token={'已设置' if not is_placeholder(tok) else '未设置(仅本机)'}")
    qtok = effective_env(root, "QMT_API_TOKEN")
    if env_bool(root, "WEB_PUBLIC_MODE") and is_placeholder(qtok):
        add("security.flask", "WARN", "WEB_PUBLIC_MODE=true 但 QMT_API_TOKEN 未设置，所有 /api/* 将被拒绝",
            f"python {SCRIPT_PATH.name} env set QMT_API_TOKEN --generate")
    if not is_placeholder(qtok) and qtok == "your-QMT-secret-token-here":
        add("security.placeholder", "WARN", "QMT_API_TOKEN 仍是示例占位值", "请替换为强随机值")

    # 7. QMT 客户端
    if IS_WIN:
        procs = windows_processes()
        hit = [n for n in QMT_PROCESS_NAMES if n in procs]
        add("qmt.client", "PASS" if hit else "WARN",
            f"检测到 QMT 进程: {hit}" if hit else "未检测到 QMT 客户端进程（进程名为启发式匹配）",
            "" if hit else "启动券商 QMT，勾选『极简模式/独立交易』登录；见技能 miniqmt-broker-qmt")

    # 8. Web
    add("web2.dist", "PASS" if p["web"]["web2_dist_built"] else "INFO",
        "web2.0 已构建" if p["web"]["web2_dist_built"] else "web2.0 未构建（仅 web2.0 需要）",
        "" if p["web"]["web2_dist_built"] else f"python {SCRIPT_PATH.name} web build")

    # 9. git
    g = p["git"]
    if g.get("is_repo"):
        tc = g.get("tracked_changes") or []
        add("git", "PASS" if not tc else "WARN", f"{g.get('branch')}@{g.get('commit')}" + (f"；已修改的受控文件: {tc}" if tc else ""),
            "" if not tc else "升级前请确认这些本地修改（例如 config.py 被切换过开关）")
    else:
        add("git", "WARN", "不是 git 仓库，无法 git pull 升级", "git clone https://github.com/weihong-su/miniQMT")

    order = {"FAIL": 0, "WARN": 1, "INFO": 2, "PASS": 3}
    if args.json:
        dump({"checks": checks})
    else:
        icon = {"PASS": "✓", "WARN": "⚠", "FAIL": "✗", "INFO": "ℹ"}
        for ck in sorted(checks, key=lambda x: order[x["level"]]) if args.sort else checks:
            out(f"{icon[ck['level']]} [{ck['level']}] {ck['id']:<16} {ck['msg']}")
            if ck["fix"]:
                out(f"      → {ck['fix']}")
        fails = sum(1 for x in checks if x["level"] == "FAIL")
        warns = sum(1 for x in checks if x["level"] == "WARN")
        out(f"\n合计: FAIL={fails} WARN={warns}  （FAIL 必须先修复；WARN 视场景处理）")
    return 1 if any(x["level"] == "FAIL" for x in checks) else 0


# ---------------------------------------------------------------------------
# 命令：deps / launcher
# ---------------------------------------------------------------------------
def cmd_deps(args, root):
    exe, src, ver = resolve_python(root, args.python)
    if not exe:
        out("✗ 未找到项目 Python，先执行: uv venv .venv --python 3.9")
        return 1
    req = root / (parse_launcher_ini(root).get("Project", {}).get("requirements_file") or "utils/requirements.txt")
    if args.lock and (root / "utils" / "requirements-lock.txt").exists():
        req = root / "utils" / "requirements-lock.txt"
    mirror = ["-i", args.index_url] if args.index_url else []
    uv = shutil.which("uv")
    if uv:
        cmd = [uv, "pip", "install", "-r", str(req), "--python", exe] + mirror
    else:
        cmd = [exe, "-m", "pip", "install", "-r", str(req)] + mirror
    out(("[预览] " if args.dry_run else "[执行] ") + " ".join(cmd))
    if args.dry_run:
        return 0
    rc = subprocess.call(cmd, cwd=str(root))
    if rc != 0:
        out(f"⚠ 安装退出码 {rc}。国内网络可加 --index-url https://pypi.tuna.tsinghua.edu.cn/simple 重试。")
    return rc


def launcher_cmd(root: Path, exe: str, sub: str, extra: list) -> list:
    return [exe, str(root / "scripts" / "_launcher.py"), sub] + list(extra)


def cmd_launcher(args, root):
    info = parse_launcher(root)
    sub = args.sub
    if sub not in info["subcommands"]:
        out(f"✗ 当前版本的 _launcher.py 没有子命令 '{sub}'。可用: {', '.join(info['subcommands'])}")
        if info["menu_only_functions"]:
            out("  以下功能只能通过 miniqmt.bat 交互菜单使用: " + ", ".join(info["menu_only_functions"]))
        return 2
    exe, _src, _v = resolve_python(root, args.python)
    if not exe:
        out("✗ 未找到项目 Python")
        return 1
    if sub == "start" and "--simulation" not in args.rest and not args.live_ok:
        out("✗ 安全拦截：未带 --simulation 的 start 会以【实盘】模式启动。")
        out("  若用户已明确同意实盘，请加 --live-ok；否则请加 --simulation。")
        return 3
    if sub in ("start", "stop", "xqm-start", "xqm-stop") and not IS_WIN:
        out("⚠ 非 Windows：_launcher.py 的启停依赖 tasklist/taskkill/CREATE_NEW_CONSOLE，请改用 sandbox 命令测试。")
        return 4
    cmd = launcher_cmd(root, exe, sub, args.rest)
    out("[执行] " + " ".join(cmd))
    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8:replace")
    return subprocess.call(cmd, cwd=str(root), env=env)


# ---------------------------------------------------------------------------
# 命令：env
# ---------------------------------------------------------------------------
def cmd_env(args, root):
    path = root / ".env"
    if args.action == "list":
        data = read_env_file(path)
        if not data:
            out(".env 不存在或为空。可先运行: python scripts/_launcher.py setup-wizard")
        for k, v in data.items():
            shown = mask(v) if is_secret_key(k) else v
            sys_v = os.environ.get(k)
            note = "  (被系统环境变量覆盖!)" if sys_v not in (None, "") and sys_v != v else ""
            out(f"{k}={shown}{note}")
        return 0
    if args.action == "get":
        v = effective_env(root, args.key)
        out(mask(v) if is_secret_key(args.key) and not args.reveal else v)
        return 0
    if args.action == "set":
        known = set(parse_env_example(root))
        known |= {e["env"] for e in parse_config(root).values() if e.get("env")}
        if args.key not in known and not args.force:
            out(f"✗ {args.key} 不在 .env.example 或 config.py 的环境变量列表中（可能拼写错误）。确认无误请加 --force。")
            return 2
        value = args.value
        if args.generate:
            import secrets
            value = secrets.token_hex(24)
        if value is None:
            out("✗ 需要提供值，或使用 --generate 生成随机 Token")
            return 2
        sensitive = {"ENABLE_SIMULATION_MODE", "QMT_RPC_ALLOW_ORDER"} | set(CHANNEL_FLAGS.values())
        if args.key in sensitive and not args.yes:
            out(f"✗ {args.key} 会改变交易行为。请先向用户说明影响并获得同意，再加 --yes。")
            return 3
        old = read_env_file(path).get(args.key)
        write_env_key(path, args.key, value)
        shown_new = mask(value) if is_secret_key(args.key) else value
        shown_old = mask(old or "") if is_secret_key(args.key) else old
        out(f"✓ .env: {args.key}: {shown_old} → {shown_new}  （重启 miniQMT 后生效）")
        if os.environ.get(args.key) not in (None, ""):
            out(f"⚠ 系统环境变量中也有 {args.key}，它优先于 .env；必要时用 setx 或在系统设置里同步修改。")
        if args.generate:
            out("  Token 已写入 .env。需要告知用户时，请让用户自行打开 .env 查看，不要在聊天中回显完整值。")
        return 0
    return 1


# ---------------------------------------------------------------------------
# 命令：init / account（非交互地完成 setup-wizard 能做的事）
# ---------------------------------------------------------------------------
def cmd_init(args, root):
    """非交互初始化：调用 setup-wizard（stdin 置空 → 跳过账号输入），再补安全默认值。"""
    exe, _s, _v = resolve_python(root, getattr(args, "python", None))
    if not exe:
        out("✗ 未找到项目 Python，先执行 miniqmt-env-setup")
        return 1
    if "setup-wizard" in parse_launcher(root)["subcommands"]:
        out("[执行] _launcher.py setup-wizard（非交互，账号步骤留给 mqt account add）")
        subprocess.run([exe, str(root / "scripts" / "_launcher.py"), "setup-wizard"], cwd=str(root),
                       stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120,
                       env={**os.environ, "PYTHONIOENCODING": "utf-8:replace"})
    envp = root / ".env"
    if not envp.exists():
        envp.write_text("", encoding="utf-8")
    cur = read_env_file(envp)
    defaults = {"XQM_HOST": "127.0.0.1"}     # 未设置时 _launcher.py 会绑定 0.0.0.0，新手默认只开放本机
    for k, v in defaults.items():
        if k not in cur and not os.environ.get(k):
            write_env_key(envp, k, v)
            out(f"✓ .env 补充安全默认值 {k}={v}")
    if is_placeholder(cur.get("QMT_API_TOKEN", "")) and args.token:
        import secrets
        write_env_key(envp, "QMT_API_TOKEN", secrets.token_hex(24))
        out("✓ 已生成随机 QMT_API_TOKEN（web1.0/网关登录时需要；让用户自行打开 .env 查看）")
    sp = root / "stock_pool.json"
    if not sp.exists():
        sp.write_text("[]\n", encoding="utf-8")
        out("✓ 已创建空股票池 stock_pool.json")
    out("下一步: mqt account add --id <资金账号> --qmt-path <...\\userdata_mini>")
    return 0


def cmd_account(args, root):
    path = root / "account_config.json"
    accounts, st = load_accounts(root)
    if args.action == "show":
        out(f"account_config.json 状态={st}，账号 {len(accounts)} 个")
        base = env_int(root, "WEB_SERVER_PORT", 5000)
        for i, a in enumerate(accounts):
            qp = a.get("qmt_path", "")
            out(f"  [{i}] {mask_id(a['account_id']) if not args.reveal else a['account_id']}  类型={a.get('account_type', 'STOCK')}"
                f"  Web=:{base + i}  qmt_path={qp}  存在={Path(qp).exists() if qp else False}")
        return 0 if st == "ok" else 1
    if args.action == "add":
        if not args.id or not args.qmt_path:
            out("✗ 需要 --id 与 --qmt-path")
            return 2
        qp = args.qmt_path.replace("\\", "/")
        if not Path(qp).exists():
            out(f"⚠ qmt_path 不存在: {qp}（应为券商 QMT 安装目录下的 userdata_mini）。仍会写入，请稍后核对。")
        entry = {"account_id": args.id.strip(), "account_type": (args.type or "STOCK").upper(), "qmt_path": qp}
        if st == "missing":
            data = entry
        else:
            if st != "ok":
                out(f"✗ 现有 account_config.json 无法解析（{st}），请先人工修复。")
                return 1
            if any(a["account_id"] == entry["account_id"] for a in accounts):
                out("✓ 该账号已存在，未修改。")
                return 0
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
            shutil.copy2(path, agent_home(root) / f"account_config.{_dt.datetime.now():%Y%m%d-%H%M%S}.bak.json")
            lst = raw.get("accounts") or [
                {k: raw.get(k) for k in ("account_id", "account_type", "qmt_path") if raw.get(k) is not None}]
            lst.append(entry)
            data = {k: v for k, v in lst[0].items()}
            data["accounts"] = lst
            out("ℹ 已转换为多账号格式：顶层保留第 1 个账号（兼容旧逻辑），accounts 列表按顺序分配 Web 端口。")
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        out(f"✓ 已写入 {path.name}（账号 {mask_id(entry['account_id'])}）。该文件含敏感信息，已被 .gitignore 忽略。")
        out("下一步: python scripts/_launcher.py check-config")
        return 0
    return 1


# ---------------------------------------------------------------------------
# 命令：channel
# ---------------------------------------------------------------------------
def channel_state(root: Path) -> dict:
    cfg = parse_config(root)
    state = {}
    for ch, flag in CHANNEL_FLAGS.items():
        e = cfg.get(flag, {})
        if e.get("source") == "env":
            val = env_bool(root, e["env"], bool(e.get("default")))
            how = f".env/环境变量 {e['env']}"
        else:
            val = bool(e.get("default"))
            how = f"config.py 第 {e.get('line')} 行（源码常量）"
        state[ch] = {"flag": flag, "enabled": val, "controlled_by": how, "source": e.get("source")}
    return state


def cmd_channel(args, root):
    st = channel_state(root)
    if args.action == "status":
        active = [k for k, v in st.items() if v["enabled"]]
        out(f"当前交易通道: {active[0] if len(active) == 1 else ('direct（xttrader 直连）' if not active else '冲突 ' + str(active))}")
        for k, v in st.items():
            out(f"  {k:<4} {v['flag']:<26} {'开' if v['enabled'] else '关'}   由 {v['controlled_by']} 控制")
        if st["rpc"]["enabled"]:
            out(f"  RPC 下单开关 QMT_RPC_ALLOW_ORDER = {env_bool(root, 'QMT_RPC_ALLOW_ORDER')}")
        if st["ipc"]["enabled"]:
            ipc_root = effective_env(root, "QMT_IPC_ROOT", "C:\\QuantIPC")
            out(f"  IPC 目录 QMT_IPC_ROOT = {ipc_root}")
        return 0 if len(active) <= 1 else 1

    target = args.target
    plan = []  # (kind, key, value)
    for ch, v in st.items():
        want = (ch == target)
        if v["enabled"] == want:
            continue
        if v["source"] == "env":
            plan.append(("env", v["flag"], "true" if want else "false"))
        else:
            plan.append(("code", v["flag"], want))
    out(f"目标通道: {target}")
    if not plan:
        out("✓ 已经是目标通道，无需修改。")
        return 0
    for kind, key, val in plan:
        if kind == "env":
            out(f"  - 写 .env: {key}={val}")
        else:
            out(f"  - 改源码 config.py: {key} = {val}  （该开关不读环境变量）")
    if any(k == "code" for k, _, _ in plan) and not args.allow_source_edit:
        out("\n⚠ 需要修改受 git 管理的 config.py。这会让 git pull 时可能产生冲突。")
        out("  若用户同意，请加 --allow-source-edit（会先备份）；或改用 standalone 网关 + web2.0 模式（无需改源码）。")
        if not args.apply:
            return 0
        return 3
    if not args.apply:
        out("\n[预览] 未修改任何文件。确认用户同意后加 --apply 执行。")
        return 0
    running = any_account_running(root)
    if running:
        out(f"⚠ 检测到账号仍在运行: {running}。通道切换需重启 miniQMT 后生效。")
    for kind, key, val in plan:
        if kind == "env":
            write_env_key(root / ".env", key, val)
        else:
            _patch_config_constant(root, key, val)
    out("✓ 已切换。下一步: 停止并重新启动账号（先模拟模式验证），再用 health 检查连接状态。")
    if target == "ipc":
        out("  IPC 还需在大QMT内置编辑器运行 qmt-trader/QMT_trade_executor.py，见技能 miniqmt-trade-channel。")
    if target == "rpc":
        out("  RPC 默认只读（QMT_RPC_ALLOW_ORDER=false），联调通过后再在两端同时开启下单。")
    if target == "xqm":
        out("  嵌入式网关会由 main.py 在 127.0.0.1:XQM_PORT 启动；不要同时用菜单 [d] 再起一个独立网关。")
    return 0


def _patch_config_constant(root: Path, key: str, value: bool):
    path = root / "config.py"
    text = path.read_text(encoding="utf-8")
    pat = re.compile(rf"^(\s*{re.escape(key)}\s*=\s*)(True|False)(.*)$", re.M)
    if not pat.search(text):
        raise SystemExit(f"✗ 在 config.py 中找不到 `{key} = True/False` 赋值，项目结构可能已变化，请人工处理。")
    bdir = agent_home(root) / "backups" / ("config-" + _dt.datetime.now().strftime("%Y%m%d-%H%M%S"))
    bdir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, bdir / "config.py")
    text = pat.sub(lambda m: f"{m.group(1)}{value}{m.group(3)}", text, count=1)
    path.write_text(text, encoding="utf-8")
    out(f"  ✓ config.py: {key} = {value}（原文件已备份到 {bdir}）")


def any_account_running(root: Path) -> list:
    accounts, _ = load_accounts(root)
    base = env_int(root, "WEB_SERVER_PORT", 5000)
    res = []
    for i, a in enumerate(accounts):
        if account_running(root, a["account_id"], i, base)["running"]:
            res.append(mask_id(a["account_id"]))
    return res


# ---------------------------------------------------------------------------
# 命令：web
# ---------------------------------------------------------------------------
def cmd_web(args, root):
    p = probe(root)
    if args.action == "status":
        out(f"web1.0: Flask 每账号一个端口，从 {p['ports']['flask_base']} 起，仅绑定 127.0.0.1（完整读写操作台）")
        for a in p["accounts"]["items"]:
            out(f"   http://127.0.0.1:{a['flask_port']}   账号 {a['account_id']}   在线={port_open(a['flask_port'])}")
        out(f"web2.0: 只读监控端，由 xtquant_manager 托管 http://127.0.0.1:{p['ports']['xqm']}/ "
            f"在线={port_open(p['ports']['xqm'])}  已构建={p['web']['web2_dist_built']}")
        out(f"启动偏好 data/.web_mode = {p['web']['web_mode_pref'] or '未设置(默认 1)'}")
        return 0
    if args.action == "prefer":
        f = root / "data" / ".web_mode"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(args.mode, encoding="ascii")
        out(f"✓ 已设置 miniqmt.bat 启动时默认 Web 模式 = web{args.mode}.0")
        return 0
    if args.action == "build":
        npm = shutil.which("npm")
        if not npm:
            out("✗ 未找到 npm。Windows: winget install OpenJS.NodeJS.LTS 后重开终端。")
            return 1
        wdir = root / "web2.0"
        steps = [[npm, "ci" if (wdir / "package-lock.json").exists() else "install"], [npm, "run", "build"]]
        if args.registry:
            steps[0] += ["--registry", args.registry]
        for s in steps:
            out("[执行] " + " ".join(s) + f"   (cwd={wdir})")
            if args.dry_run:
                continue
            rc = subprocess.call(s, cwd=str(wdir), shell=IS_WIN)
            if rc != 0:
                out(f"✗ 失败，退出码 {rc}。国内网络可加 --registry https://registry.npmmirror.com")
                return rc
        if not args.dry_run:
            ok = (wdir / "dist" / "index.html").exists()
            out("✓ web2.0 构建完成，重启 xtquant_manager 后在根路径可访问" if ok else "✗ 未找到 dist/index.html")
            return 0 if ok else 1
        return 0
    return 1


# ---------------------------------------------------------------------------
# 命令：health
# ---------------------------------------------------------------------------
def cmd_health(args, root):
    accounts, st = load_accounts(root)
    base = env_int(root, "WEB_SERVER_PORT", 5000)
    xqm_port = env_int(root, "XQM_PORT", 8888)
    tok = effective_env(root, "QMT_API_TOKEN")
    tok = "" if is_placeholder(tok) else tok
    xtok = effective_env(root, "XQM_API_TOKEN") or tok
    xtok = "" if is_placeholder(xtok) else xtok
    report = {"time": _dt.datetime.now().isoformat(timespec="seconds"), "accounts": [], "xqm": None}
    unhealthy = 0
    for i, a in enumerate(accounts):
        if args.account and a["account_id"] != args.account:
            continue
        port = base + i
        r = account_running(root, a["account_id"], i, base)
        item = {"account": mask_id(a["account_id"]), "port": port, "process": r}
        if r["port_open"]:
            code, body = http_get(f"http://127.0.0.1:{port}/api/connection/status", tok)
            item["connection"] = {"http": code, "body": body if isinstance(body, dict) else str(body)[:200]}
            code2, body2 = http_get(f"http://127.0.0.1:{port}/api/status", tok)
            if isinstance(body2, dict):
                acc = body2.get("account", {}) or {}
                item["status"] = {"http": code2, "isMonitoring": body2.get("isMonitoring"),
                                  "dataStatus": acc.get("dataStatus"), "quoteMode": acc.get("quoteMode"),
                                  "settings": {k: v for k, v in (body2.get("settings") or {}).items()
                                               if isinstance(v, (bool, int, float, str))}}
            else:
                item["status"] = {"http": code2}
            if code in (401, 403):
                item["hint"] = "需要 X-API-Token：确认 .env 中 QMT_API_TOKEN 与运行中进程一致"
            conn_ok = isinstance(body, dict) and body.get("connected") is True
            item["healthy"] = code == 200 and conn_ok
        else:
            item["healthy"] = False
        if not item["healthy"]:
            unhealthy += 1
        report["accounts"].append(item)
    if args.xqm or port_open(xqm_port):
        code, body = http_get(f"http://127.0.0.1:{xqm_port}/api/v1/health", xtok)
        report["xqm"] = {"port": xqm_port, "http": code,
                         "data": (body or {}).get("data") if isinstance(body, dict) else str(body)[:200]}
        if args.xqm and code != 200:
            unhealthy += 1
    if args.json:
        dump(report)
    else:
        for it in report["accounts"]:
            flag = "✓" if it["healthy"] else "✗"
            conn = it.get("connection", {}).get("body")
            out(f"{flag} 账号 {it['account']} :{it['port']}  进程={'运行' if it['process']['running'] else '未运行'}  "
                f"connection={json.dumps(conn, ensure_ascii=False)[:160] if conn else '-'}")
            if it.get("status"):
                out(f"    status: {json.dumps(it['status'], ensure_ascii=False)[:300]}")
            if it.get("hint"):
                out(f"    → {it['hint']}")
        if report["xqm"]:
            x = report["xqm"]
            out(f"{'✓' if x['http'] == 200 else '✗'} xtquant_manager :{x['port']} http={x['http']} {json.dumps(x['data'], ensure_ascii=False)[:200]}")
        if not report["accounts"]:
            out(f"(没有账号可检查: account_config.json 状态={st})")
    return 0 if unhealthy == 0 and report["accounts"] else 1


# ---------------------------------------------------------------------------
# 命令：autoop（全局自动操作总开关，运行时开关、不持久化，每次重启后默认关闭）
# ---------------------------------------------------------------------------
def http_post_json(url: str, payload: dict, token: str = "", timeout: float = 8.0):
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST", headers={"Content-Type": "application/json"})
    if token:
        req.add_header("X-API-Token", token)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            try:
                return resp.status, json.loads(body)
            except Exception:
                return resp.status, body[:300]
    except urllib.error.HTTPError as e:
        return e.code, None
    except Exception as e:
        return None, str(e)


def cmd_autoop(args, root):
    accounts, st = load_accounts(root)
    base = env_int(root, "WEB_SERVER_PORT", 5000)
    tok = effective_env(root, "QMT_API_TOKEN")
    tok = "" if is_placeholder(tok) else tok
    state = load_state(root)
    rc = 0
    for i, a in enumerate(accounts):
        if args.account and a["account_id"] != args.account:
            continue
        port = base + i
        code, body = http_get(f"http://127.0.0.1:{port}/api/config", tok)
        if code != 200 or not isinstance(body, dict):
            out(f"✗ 账号 {mask_id(a['account_id'])} :{port} 无法读取 /api/config（http={code}），进程是否在运行？")
            rc = 1
            continue
        data = body.get("data", body)
        sim = data.get("simulationMode")
        cur = data.get("globalAutoOperation")
        if args.action == "status":
            out(f"账号 {mask_id(a['account_id'])} :{port}  模拟={sim}  全局自动操作总开关={cur}  "
                f"自动止盈止损={data.get('globalAllowBuySell')}")
            continue
        want = args.action == "on"
        if want and not sim:
            if not state.get("live_confirmed"):
                out(f"✗ 账号 {mask_id(a['account_id'])} 处于【实盘】，未获实盘授权（state live_confirmed=false），拒绝打开总开关。")
                rc = 3
                continue
        if want and not args.yes:
            out("✗ 打开总开关后策略会自动产生委托。请先向用户确认，再加 --yes。")
            return 3
        code, resp = http_post_json(f"http://127.0.0.1:{port}/api/config/save", {"globalAutoOperation": want}, tok)
        ok = code == 200 and isinstance(resp, dict) and resp.get("status") == "success"
        out(f"{'✓' if ok else '✗'} 账号 {mask_id(a['account_id'])} :{port} 全局自动操作总开关 {cur} → {want}  (http={code})")
        if not ok:
            rc = 1
    if not accounts:
        out(f"(没有账号: account_config.json 状态={st})")
        return 1
    return rc


# ---------------------------------------------------------------------------
# 状态文件
# ---------------------------------------------------------------------------
DEFAULT_STATE = {
    "onboarding": {},
    "watchdog": {
        "enabled": False,
        "mode": "simulation",          # simulation | live
        "web": "1",                    # 1=web1.0, 2=web2.0（额外拉起 xtquant_manager）
        "accounts": "",                # 逗号分隔；空=全部
        "window": "08:40-15:20",       # 守护窗口：窗口内发现进程不在就补启
        "weekdays_only": True,
        "stop_at": "15:40",            # 日终优雅停止（配合计划任务 DailyStop）
        "restart_cooldown_sec": 300,
    },
    "live_confirmed": False,           # 用户明确授权实盘无人值守后才可置 true
    "live_confirmed_at": None,
}


def load_state(root: Path) -> dict:
    p = agent_home(root) / "state.json"
    st = json.loads(json.dumps(DEFAULT_STATE))
    if p.exists():
        try:
            saved = json.loads(p.read_text(encoding="utf-8"))
            for k, v in saved.items():
                if isinstance(v, dict) and isinstance(st.get(k), dict):
                    st[k].update(v)
                else:
                    st[k] = v
        except Exception:
            pass
    return st


def save_state(root: Path, st: dict):
    p = agent_home(root) / "state.json"
    p.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")


def _coerce(v: str):
    lv = v.lower()
    if lv in ("true", "false"):
        return lv == "true"
    if re.fullmatch(r"-?\d+", v):
        return int(v)
    return v


def cmd_state(args, root):
    st = load_state(root)
    if args.action == "show":
        dump(st)
        out(f"(文件: {agent_home(root) / 'state.json'})")
        return 0
    if args.action == "set":
        key = args.key
        val = _coerce(args.value)
        if key == "live_confirmed" and val is True and not args.yes:
            out("✗ live_confirmed=true 表示用户已书面同意【实盘无人值守】。必须先向用户逐条确认风险，再加 --yes。")
            return 3
        if key == "watchdog.mode" and val == "live" and not st.get("live_confirmed"):
            out("✗ 请先设置 live_confirmed=true（需用户明确授权）后再把守护模式改为 live。")
            return 3
        cur = st
        parts = key.split(".")
        for pk in parts[:-1]:
            cur = cur.setdefault(pk, {})
        cur[parts[-1]] = val
        if key == "live_confirmed":
            st["live_confirmed_at"] = _dt.datetime.now().isoformat(timespec="seconds") if val else None
        save_state(root, st)
        out(f"✓ state.{key} = {val}")
        return 0
    if args.action == "step":
        st["onboarding"][args.key] = {"status": args.value, "at": _dt.datetime.now().isoformat(timespec="seconds")}
        save_state(root, st)
        out(f"✓ onboarding.{args.key} = {args.value}")
        return 0
    return 1


# ---------------------------------------------------------------------------
# 命令：watchdog
# ---------------------------------------------------------------------------
def _in_window(now: _dt.datetime, window: str, weekdays_only: bool) -> bool:
    if weekdays_only and now.weekday() >= 5:
        return False
    try:
        a, b = window.split("-")
        t0 = _dt.datetime.strptime(a.strip(), "%H:%M").time()
        t1 = _dt.datetime.strptime(b.strip(), "%H:%M").time()
    except Exception:
        return True
    return t0 <= now.time() <= t1


def _wlog(root: Path, msg: str):
    line = f"{_dt.datetime.now().isoformat(timespec='seconds')} {msg}"
    out(line)
    logf = agent_home(root) / "watchdog.log"
    try:
        if logf.exists() and logf.stat().st_size > 2 * 1024 * 1024:
            logf.replace(logf.with_suffix(".log.1"))
        with logf.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def cmd_watchdog(args, root):
    st = load_state(root)
    wd = st["watchdog"]
    if args.action == "stop-all":
        return _stop_all(root, args)
    if not wd.get("enabled") and not args.force:
        _wlog(root, "watchdog 未启用（state watchdog.enabled=false），跳过。")
        return 0
    now = _dt.datetime.now()
    if not _in_window(now, wd.get("window", "08:40-15:20"), wd.get("weekdays_only", True)) and not args.force:
        _wlog(root, f"不在守护窗口 {wd.get('window')}，跳过。")
        return 0
    mode = wd.get("mode", "simulation")
    if mode == "live" and not st.get("live_confirmed"):
        _wlog(root, "✗ 守护模式为 live 但未获实盘授权（live_confirmed=false），拒绝启动。")
        return 3
    accounts, status = load_accounts(root)
    if status != "ok" or not accounts:
        _wlog(root, f"✗ 账号配置不可用: {status}")
        return 1
    wanted = {x.strip() for x in (wd.get("accounts") or "").split(",") if x.strip()}
    base = env_int(root, "WEB_SERVER_PORT", 5000)
    to_start = []
    for i, a in enumerate(accounts):
        if wanted and a["account_id"] not in wanted:
            continue
        r = account_running(root, a["account_id"], i, base)
        if not r["running"]:
            to_start.append(a["account_id"])
    exe, _src, _v = resolve_python(root, getattr(args, "python", None))
    if not exe:
        _wlog(root, "✗ 未找到项目 Python")
        return 1
    # 冷却：避免反复拉起崩溃的进程
    last = st.get("_last_restart_ts", 0)
    cooldown = int(wd.get("restart_cooldown_sec", 300))
    actions = []
    if wd.get("web") == "2":
        xport = env_int(root, "XQM_PORT", 8888)
        code, _ = http_get(f"http://127.0.0.1:{xport}/api/v1/health", timeout=3)
        if code != 200:
            actions.append(launcher_cmd(root, exe, "xqm-start", []))
    if to_start:
        extra = ["--accounts", ",".join(to_start)]
        if mode != "live":
            extra.append("--simulation")
        actions.append(launcher_cmd(root, exe, "start", extra))
    if not actions:
        _wlog(root, "✓ 所有目标进程在运行，无需动作。")
        return 0
    if time.time() - last < cooldown and not args.force:
        _wlog(root, f"⚠ 需要补启 {[mask_id(x) for x in to_start]}，但处于冷却期（{cooldown}s），本轮跳过。")
        return 0
    for cmd in actions:
        shown = []
        for c in cmd:
            for acc in to_start:
                c = c.replace(acc, mask_id(acc))
            shown.append(c)
        if args.dry_run or not IS_WIN:
            _wlog(root, "[预览] " + " ".join(shown) + ("" if IS_WIN else "  (非 Windows 不执行)"))
            continue
        _wlog(root, "[执行] " + " ".join(shown))
        env = os.environ.copy()
        env.setdefault("PYTHONIOENCODING", "utf-8:replace")
        r = subprocess.run(cmd, cwd=str(root), env=env, capture_output=True, text=True, timeout=180)
        _wlog(root, f"  退出码={r.returncode} {r.stdout.strip()[-300:]}")
    if not args.dry_run and IS_WIN:
        st["_last_restart_ts"] = time.time()
        save_state(root, st)
    return 0


def _stop_all(root: Path, args):
    exe, _s, _v = resolve_python(root, getattr(args, "python", None))
    if not exe:
        _wlog(root, "✗ 未找到项目 Python")
        return 1
    cmds = [launcher_cmd(root, exe, "stop", ["--timeout", "60"])]
    if port_open(env_int(root, "XQM_PORT", 8888)):
        cmds.append(launcher_cmd(root, exe, "xqm-stop", []))
    for cmd in cmds:
        if args.dry_run or not IS_WIN:
            _wlog(root, "[预览] " + " ".join(cmd))
            continue
        _wlog(root, "[执行] " + " ".join(cmd))
        r = subprocess.run(cmd, cwd=str(root), capture_output=True, text=True, timeout=300)
        _wlog(root, f"  退出码={r.returncode} {r.stdout.strip()[-300:]}")
    return 0


# ---------------------------------------------------------------------------
# 命令：schedule（Windows 计划任务）
# ---------------------------------------------------------------------------
TASK_FOLDER = "miniQMT"


def _task_defs(root: Path, exe: str, st: dict) -> list:
    home = agent_home(root)
    me = str(SCRIPT_PATH)
    wd = st["watchdog"]
    start_time = (wd.get("window") or "08:40-15:20").split("-")[0].strip()
    stop_time = wd.get("stop_at") or "15:40"
    defs = []
    for name, sub, sched in (
        ("Watchdog", "watchdog run", ["/SC", "MINUTE", "/MO", "5"]),
        ("MorningStart", "watchdog run", ["/SC", "WEEKLY", "/D", "MON,TUE,WED,THU,FRI", "/ST", start_time]),
        ("DailyStop", "watchdog stop-all", ["/SC", "WEEKLY", "/D", "MON,TUE,WED,THU,FRI", "/ST", stop_time]),
        ("LogonStart", "watchdog run", ["/SC", "ONLOGON"]),
    ):
        wrapper = home / "tasks" / f"{name}.cmd"
        body = (
            "@echo off\r\n"
            "chcp 65001 >nul\r\n"
            f'cd /d "{root}"\r\n'
            "set PYTHONIOENCODING=utf-8:replace\r\n"
            f'"{exe}" "{me}" --root "{root}" {sub} >> "{home / "tasks" / (name + ".log")}" 2>&1\r\n'
        )
        defs.append({"name": f"{TASK_FOLDER}\\{name}", "wrapper": wrapper, "body": body,
                     "create": ["schtasks", "/Create", "/F", "/TN", f"{TASK_FOLDER}\\{name}",
                                "/TR", f'"{wrapper}"', "/RL", "LIMITED", "/IT"] + sched})
    return defs


def cmd_schedule(args, root):
    st = load_state(root)
    exe, _s, _v = resolve_python(root, getattr(args, "python", None))
    if not exe:
        out("✗ 未找到项目 Python")
        return 1
    defs = _task_defs(root, exe, st)
    if args.action == "show":
        if IS_WIN:
            r = subprocess.run(["schtasks", "/Query", "/FO", "LIST", "/TN", f"\\{TASK_FOLDER}\\"],
                               capture_output=True, text=True)
            out(r.stdout or r.stderr or "(无)")
        for d in defs:
            out(f"- {d['name']}: {' '.join(d['create'])}")
        return 0
    if args.action == "install":
        out("将创建以下计划任务（/IT = 仅在用户登录后交互运行，QMT 客户端也需要登录的桌面会话）：")
        for d in defs:
            out(f"  {d['name']}")
            out(f"    包装脚本: {d['wrapper']}")
            out(f"    命令: {' '.join(d['create'])}")
        if not st["watchdog"].get("enabled"):
            out("⚠ state watchdog.enabled=false：任务会运行但不会拉起进程。确认后执行: mqt.py state set watchdog.enabled true")
        if not args.apply:
            out("\n[预览] 未创建任务。确认用户同意后加 --apply。")
            return 0
        if not IS_WIN:
            out("✗ 只能在 Windows 上安装计划任务。")
            return 4
        for d in defs:
            d["wrapper"].parent.mkdir(parents=True, exist_ok=True)
            d["wrapper"].write_text(d["body"], encoding="utf-8")
            r = subprocess.run(d["create"], capture_output=True, text=True)
            out(f"  {'✓' if r.returncode == 0 else '✗'} {d['name']} {r.stdout.strip() or r.stderr.strip()}")
        return 0
    if args.action == "remove":
        for d in defs:
            cmd = ["schtasks", "/Delete", "/F", "/TN", d["name"]]
            if args.apply and IS_WIN:
                r = subprocess.run(cmd, capture_output=True, text=True)
                out(f"  {'✓' if r.returncode == 0 else '·'} {d['name']} {r.stdout.strip() or r.stderr.strip()}")
            else:
                out("[预览] " + " ".join(cmd))
        return 0
    return 1


# ---------------------------------------------------------------------------
# 命令：backup
# ---------------------------------------------------------------------------
def do_backup(root: Path, label: str = "manual") -> Path:
    dest = agent_home(root) / "backups" / f"{_dt.datetime.now().strftime('%Y%m%d-%H%M%S')}-{label}"
    dest.mkdir(parents=True, exist_ok=True)
    manifest = {"root": str(root), "files": [], "databases": []}
    for name in ("account_config.json", ".env", "stock_pool.json", "xtquant_manager_config.json",
                 "launcher.ini", "autobuy/miniqmt_autobuy.cfg", "data/.web_mode"):
        src = root / name
        if src.exists():
            tgt = dest / "files" / name
            tgt.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, tgt)
            manifest["files"].append(name)
    dbs = []
    for d in [root / "data"] + sorted(root.glob("data_*")):
        if d.is_dir():
            dbs.extend(sorted(d.glob("*.db")))
    for db in dbs:
        rel = db.relative_to(root)
        tgt = dest / "db" / rel
        tgt.parent.mkdir(parents=True, exist_ok=True)
        try:
            src_conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=10)
            dst_conn = sqlite3.connect(str(tgt))
            with dst_conn:
                src_conn.backup(dst_conn)   # 与项目一致：Connection.backup() 包含 WAL 中已提交数据
            src_conn.close()
            dst_conn.close()
            manifest["databases"].append({"path": str(rel), "ok": True})
        except Exception as e:
            manifest["databases"].append({"path": str(rel), "ok": False, "error": str(e)})
    (dest / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return dest


def cmd_backup(args, root):
    dest = do_backup(root, args.label)
    m = json.loads((dest / "manifest.json").read_text(encoding="utf-8"))
    out(f"✓ 备份完成: {dest}")
    out(f"  配置文件 {len(m['files'])} 个；数据库 {len(m['databases'])} 个，失败 "
        f"{sum(1 for d in m['databases'] if not d['ok'])} 个")
    out("  （备份含账号与 Token，属敏感数据，请勿上传或提交到 git）")
    return 0


# ---------------------------------------------------------------------------
# 命令：upgrade
# ---------------------------------------------------------------------------
def _file_hash(p: Path):
    try:
        return hashlib.sha256(p.read_bytes()).hexdigest()
    except Exception:
        return None


def cmd_upgrade(args, root):
    g = _git_info(root)
    if not g.get("is_repo"):
        out("✗ 不是 git 仓库。")
        return 1
    def git(*a, check=False):
        r = subprocess.run(["git", *a], cwd=str(root), capture_output=True, text=True, timeout=300)
        if check and r.returncode != 0:
            raise SystemExit(f"✗ git {' '.join(a)} 失败: {r.stderr.strip()}")
        return r
    out(f"当前: {g['branch']}@{g['commit']}  remote={g['remote']}")
    r = git("fetch", "--quiet")
    if r.returncode != 0:
        out(f"✗ git fetch 失败: {r.stderr.strip()}（网络问题可配置代理或镜像）")
        return 1
    up = git("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    if up.returncode != 0:
        out("✗ 当前分支没有上游分支，无法自动升级。")
        return 1
    upstream = up.stdout.strip()
    log = git("log", "--oneline", f"HEAD..{upstream}").stdout.strip()
    if not log:
        out("✓ 已是最新版本。")
        return 0
    out(f"待升级提交（{len(log.splitlines())} 个）:")
    for line in log.splitlines()[:30]:
        out("  " + line)
    changed = git("diff", "--name-only", f"HEAD..{upstream}").stdout.split()
    risky = [f for f in changed if f in ("config.py", "utils/requirements.txt", "launcher.ini", "miniqmt.bat",
                                           "scripts/_launcher.py") or f.startswith("web2.0/") or f.startswith("skills/")]
    if risky:
        out("影响部署的文件: " + ", ".join(sorted(set(risky))[:20]))
    if g.get("tracked_changes"):
        out(f"⚠ 本地修改了受控文件: {g['tracked_changes']}。--ff-only 可能失败；请先与用户确认如何处理（git stash 或放弃）。")
    if not args.apply:
        out("\n[预览] 未做任何修改。流程: 停机 → 备份 → git pull --ff-only → 依赖 → web2.0 重建(如需) → probe/selfcheck → 模拟启动验证。")
        out("确认用户同意后执行: mqt.py upgrade --apply")
        return 0
    running = any_account_running(root)
    if running:
        out(f"✗ 账号仍在运行: {running}。请先在非交易时段停止: mqt.py watchdog stop-all")
        return 3
    before_req = _file_hash(root / "utils" / "requirements.txt")
    before_probe = probe(root)
    bdir = do_backup(root, "pre-upgrade")
    out(f"✓ 已备份: {bdir}")
    r = git("pull", "--ff-only")
    out(r.stdout.strip() or r.stderr.strip())
    if r.returncode != 0:
        out("✗ git pull --ff-only 失败，未改动依赖。请人工处理冲突后重试。")
        return 1
    after_probe = probe(root)
    if _file_hash(root / "utils" / "requirements.txt") != before_req:
        out("依赖清单有变化，执行依赖安装…")
        ns = argparse.Namespace(python=None, lock=False, index_url=args.index_url, dry_run=False)
        cmd_deps(ns, root)
    if any(f.startswith("web2.0/") for f in changed) and before_probe["web"]["web2_dist_built"]:
        out("⚠ web2.0 源码有变化，建议重新构建: mqt.py web build")
    _print_capability_diff(before_probe, after_probe)
    out("\n下一步: mqt.py selfcheck → mqt.py doctor → 以模拟模式启动验证 → 再恢复原运行模式。")
    return 0


def _print_capability_diff(a: dict, b: dict):
    def keys(d, path):
        cur = d
        for p in path:
            cur = cur.get(p, {}) if isinstance(cur, dict) else {}
        return set(cur.keys()) if isinstance(cur, dict) else set()
    out("\n能力差异（升级前 → 升级后）:")
    any_diff = False
    for label, path in (("launcher 子命令", ["launcher", "subcommands"]), ("config 开关", ["config_switches"])):
        added = keys(b, path) - keys(a, path)
        removed = keys(a, path) - keys(b, path)
        if added or removed:
            any_diff = True
            out(f"  {label}: 新增 {sorted(added) or '-'}  移除 {sorted(removed) or '-'}")
    am = {f"{pg}:{k}" for pg, items in a["launcher"]["menu"].items() for k in items}
    bm = {f"{pg}:{k}" for pg, items in b["launcher"]["menu"].items() for k in items}
    if am != bm:
        any_diff = True
        out(f"  菜单按键: 新增 {sorted(bm - am) or '-'}  移除 {sorted(am - bm) or '-'}")
    for k, e in b["config_switches"].items():
        ea = a["config_switches"].get(k)
        if ea and ea.get("source") != e.get("source"):
            any_diff = True
            out(f"  {k}: 控制方式 {ea.get('source')} → {e.get('source')}")
    if not any_diff:
        out("  无（技能包无需调整）")
    else:
        out("  → 请阅读 CHANGELOG.md 最新条目，并运行 mqt.py selfcheck 确认技能文档仍然准确。")


# ---------------------------------------------------------------------------
# 命令：selfcheck（技能包漂移检测）
# ---------------------------------------------------------------------------
def _frontmatter(text: str):
    if not text.startswith("---"):
        return None, "缺少 YAML frontmatter"
    end = text.find("\n---", 3)
    if end < 0:
        return None, "frontmatter 未闭合"
    fm = {}
    for line in text[3:end].strip().splitlines():
        if ":" in line and not line.startswith(" "):
            k, _, v = line.partition(":")
            fm[k.strip()] = v.strip()
    return fm, None


def mqt_commands() -> set:
    return {"probe", "doctor", "python", "deps", "launcher", "env", "channel", "web", "health",
            "watchdog", "schedule", "backup", "upgrade", "selfcheck", "sandbox", "state", "autoop", "init", "account"}


def cmd_selfcheck(args, root):
    p = probe(root)
    subs = set(p["launcher"]["subcommands"])
    menu_keys = {k for items in p["launcher"]["menu"].values() for k in items}
    known_names = set(p["config_switches"]) | set(p["env_example_keys"])
    known_names |= {e["env"] for e in p["config_switches"].values() if e.get("env")}
    known_names |= set(p["launcher"]["constants"])
    # config.py 中其它大写常量（ENABLE_* 之外，例如 ENABLE_DB_MAINTENANCE 在 parse_config 已覆盖）
    cfg_text = (root / "config.py").read_text(encoding="utf-8", errors="replace")
    issues, warns = [], []
    skills = sorted(d for d in SKILLS_DIR.iterdir() if d.is_dir() and (d / "SKILL.md").exists())
    for d in skills:
        text = (d / "SKILL.md").read_text(encoding="utf-8")
        fm, err = _frontmatter(text)
        if err:
            issues.append(f"{d.name}: {err}")
            continue
        if fm.get("name") != d.name:
            issues.append(f"{d.name}: frontmatter name={fm.get('name')} 与目录名不一致")
        desc = fm.get("description", "")
        if not desc:
            issues.append(f"{d.name}: 缺少 description")
        elif len(desc) > 160:
            warns.append(f"{d.name}: description {len(desc)} 字符 > 160（OpenClaw 建议上限）")
        if "metadata" in fm:
            try:
                json.loads(fm["metadata"])
            except Exception as e:
                issues.append(f"{d.name}: metadata 不是单行合法 JSON: {e}")
    md_files = sorted(SKILLS_DIR.rglob("*.md"))
    for md in md_files:
        rel = md.relative_to(SKILLS_DIR)
        text = md.read_text(encoding="utf-8")
        for m in re.finditer(r"_launcher\.py\s+([a-z][a-z0-9-]+)", text):
            if m.group(1) not in subs:
                issues.append(f"{rel}: 引用的 launcher 子命令 `{m.group(1)}` 已不存在")
        for m in re.finditer(r"mqt\.py\s+([a-z][a-z-]+)", text):
            if m.group(1) not in mqt_commands():
                issues.append(f"{rel}: 引用的 mqt 子命令 `{m.group(1)}` 不存在")
        for m in re.finditer(r"菜单\s*\[([0-9a-z])\]", text):
            if m.group(1) not in menu_keys:
                issues.append(f"{rel}: 引用的菜单按键 [{m.group(1)}] 已不存在")
        for m in re.finditer(r"\b((?:ENABLE|QMT|XQM|WEB|TUSHARE)_[A-Z0-9_]+)\b", text):
            name = m.group(1)
            if name not in known_names and not re.search(rf"\b{name}\b", cfg_text):
                warns.append(f"{rel}: 名称 {name} 在 config.py/.env.example 中找不到")
        for m in re.finditer(r"`((?:docs|qmt-trader|scripts|utils|web1\.0|web2\.0|xtquant_manager|test)/[^`\s]+?\.(?:md|py|bat|json|txt))`", text):
            if not (root / m.group(1)).exists():
                issues.append(f"{rel}: 引用的文件 {m.group(1)} 已不存在")
    issues = sorted(set(issues))
    warns = sorted(set(warns))
    for i in issues:
        out(f"✗ {i}")
    for w in warns:
        out(f"⚠ {w}")
    out(f"\n技能 {len(skills)} 个，Markdown {len(md_files)} 个；问题 {len(issues)}，提示 {len(warns)}。")
    if issues:
        out("→ 项目已演进而技能文档未同步：以 mqt.py probe 的实际结果为准执行，并修订对应 SKILL.md。")
    return 1 if issues else 0


# ---------------------------------------------------------------------------
# 命令：sandbox（非 Windows 冒烟测试）
# ---------------------------------------------------------------------------
_SANDBOX_IGNORE_NAMES = {".git", ".venv", "venv", "node_modules", "logs", "__pycache__",
                         "account_config.json", ".env", "xtquant_manager_config.json"}


def SANDBOX_IGNORE(dirpath, names):
    """复制仓库到沙盒时跳过：版本库/虚拟环境/日志/本机敏感配置/运行数据库/账号数据目录。"""
    skipped = []
    for n in names:
        full = os.path.join(dirpath, n)
        if n in _SANDBOX_IGNORE_NAMES:
            skipped.append(n)
        elif n.startswith("data_") and os.path.isdir(full):     # 账号数据目录 data_<id>/（不是 data_manager.py）
            skipped.append(n)
        elif n.endswith((".db", ".db-wal", ".db-shm")):
            skipped.append(n)
    return skipped


def _free_port(start: int) -> int:
    for p in range(start, start + 200):
        if not port_open(p):
            return p
    return start


def cmd_sandbox(args, root):
    exe, src, ver = resolve_python(root, args.python)
    if not exe:
        out("✗ 未找到可用 Python（需已安装项目依赖）。")
        return 1
    work = Path(args.workdir) if args.workdir else Path(tempfile.mkdtemp(prefix="miniqmt-sandbox-"))
    repo = work / "repo"
    report = {"workdir": str(work), "python": exe, "steps": []}

    def step(name, ok, detail=""):
        report["steps"].append({"step": name, "ok": bool(ok), "detail": detail})
        out(f"{'✓' if ok else '✗'} {name} {detail}")

    if repo.exists():
        shutil.rmtree(repo)
    shutil.copytree(root, repo, ignore=SANDBOX_IGNORE)
    stub = TOOLKIT_DIR / "sandbox" / "xtquant_stub"
    for f in stub.glob("*.py"):
        shutil.copy2(f, repo / "xtquant" / f.name)
    acc_id = "SANDBOX01"
    fake_qmt = work / "fake_qmt" / "userdata_mini"
    fake_qmt.mkdir(parents=True, exist_ok=True)
    (repo / "account_config.json").write_text(json.dumps(
        {"account_id": acc_id, "account_type": "STOCK", "qmt_path": str(fake_qmt)}, ensure_ascii=False), encoding="utf-8")
    if not (repo / "stock_pool.json").exists():
        (repo / "stock_pool.json").write_text("[]\n", encoding="utf-8")
    step("复制仓库并注入桩 xtquant", True, str(repo))

    port = _free_port(args.port)
    xport = _free_port(args.xqm_port)
    token = "sandbox-" + hashlib.sha1(str(time.time()).encode()).hexdigest()[:16]
    (repo / ".env").write_text(
        f"WEB_SERVER_PORT={port}\nXQM_PORT={xport}\nXQM_HOST=127.0.0.1\nQMT_API_TOKEN={token}\n"
        "ENABLE_QMT_IPC_FALLBACK=false\nENABLE_QMT_RPC_FALLBACK=false\nENABLE_TUSHARE_DATA_SOURCE=false\n",
        encoding="utf-8")

    if args.embedded_xqm:
        _patch_config_constant(repo, "ENABLE_XTQUANT_MANAGER", True)
        step("沙盒内切换中间层 ENABLE_XTQUANT_MANAGER=True", True)

    def run_launcher(sub, extra=()):
        r = subprocess.run([exe, str(repo / "scripts" / "_launcher.py"), sub, *extra], cwd=str(repo),
                           capture_output=True, text=True, timeout=120,
                           env={**os.environ, "PYTHONIOENCODING": "utf-8:replace"})
        return r.returncode, (r.stdout + r.stderr)

    rc, o = run_launcher("check-env")
    step("launcher check-env", rc == 0, f"rc={rc}")
    rc, o = run_launcher("check-config")
    step("launcher check-config", rc == 0, f"rc={rc}")
    rc, o = run_launcher("list")
    step("launcher list", rc == 0 and acc_id in o, f"rc={rc}")

    env = {**os.environ, "ENABLE_SIMULATION_MODE": "true", "QMT_ACCOUNT_ID": acc_id, "QMT_PATH": str(fake_qmt),
           "WEB_SERVER_PORT": str(port), "PYTHONIOENCODING": "utf-8:replace"}
    log_path = work / "main.log"
    logf = log_path.open("w", encoding="utf-8")
    proc = subprocess.Popen([exe, "main.py", "--account-id", acc_id], cwd=str(repo), env=env,
                            stdout=logf, stderr=subprocess.STDOUT)
    ok = False
    deadline = time.time() + args.timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            break
        code, body = http_get(f"http://127.0.0.1:{port}/api/status", token, timeout=3)
        if code == 200:
            ok = True
            break
        time.sleep(2)
    step("模拟模式启动 main.py 并响应 /api/status", ok, f"port={port} 日志={log_path}")
    if ok:
        code, _ = http_get(f"http://127.0.0.1:{port}/api/status", "", timeout=3)
        step("未带 Token 的 /api/* 被拒绝（鉴权生效）", code in (401, 403), f"http={code}")
        code, body = http_get(f"http://127.0.0.1:{port}/api/connection/status", token, timeout=5)
        step("/api/connection/status", code == 200, json.dumps(body, ensure_ascii=False)[:160])
        code, body = http_get(f"http://127.0.0.1:{port}/api/config", token, timeout=5)
        sim = None
        if isinstance(body, dict):
            data = body.get("data", body)
            sim = data.get("simulationMode") if isinstance(data, dict) else None
        step("/api/config 返回模拟模式", code == 200 and sim in (True, None), f"http={code} simulationMode={sim}")
        code, _ = http_get(f"http://127.0.0.1:{port}/", "", timeout=5)
        step("web1.0 首页可访问", code == 200, f"http={code}")
        hargs = argparse.Namespace(account=None, xqm=False, json=False)
        old = os.environ.get("QMT_API_TOKEN")
        os.environ["QMT_API_TOKEN"] = token
        try:
            hrc = cmd_health(hargs, repo)
            step("mqt health（针对沙盒仓库）", hrc == 0, f"rc={hrc}")
            arc = cmd_autoop(argparse.Namespace(action="on", account=None, yes=True), repo)
            c2, b2 = http_get(f"http://127.0.0.1:{port}/api/config", token, timeout=5)
            on = isinstance(b2, dict) and (b2.get("data", b2) or {}).get("globalAutoOperation") is True
            step("mqt autoop on（模拟模式）后 globalAutoOperation=true", arc == 0 and on, f"rc={arc}")
            arc = cmd_autoop(argparse.Namespace(action="off", account=None, yes=False), repo)
            step("mqt autoop off", arc == 0, f"rc={arc}")
        finally:
            if old is None:
                os.environ.pop("QMT_API_TOKEN", None)
            else:
                os.environ["QMT_API_TOKEN"] = old

    if ok and args.embedded_xqm:
        code, body = http_get(f"http://127.0.0.1:{xport}/api/v1/health", timeout=5)
        step("嵌入式 xtquant_manager（main.py 内启动）/api/v1/health", code == 200,
             f"port={xport} {json.dumps(body, ensure_ascii=False)[:160]}")
        code, body = http_get(f"http://127.0.0.1:{port}/api/connection/status", token, timeout=5)
        step("中间层模式下 Flask 仍可用", code == 200, json.dumps(body, ensure_ascii=False)[:120])

    xproc = None
    if args.with_xqm and not args.embedded_xqm:
        xlog = (work / "xqm.log").open("w", encoding="utf-8")
        cfgp = repo / "xtquant_manager_config.json"
        cfgp.write_text(json.dumps({"host": "127.0.0.1", "port": xport, "api_token": token, "rate_limit": 600}),
                        encoding="utf-8")
        xproc = subprocess.Popen([exe, "-m", "xtquant_manager", "--host", "127.0.0.1", "--port", str(xport),
                                  "--config", str(cfgp)], cwd=str(repo), env=env, stdout=xlog, stderr=subprocess.STDOUT)
        xok = False
        for _ in range(int(args.timeout / 2)):
            if xproc.poll() is not None:
                break
            code, body = http_get(f"http://127.0.0.1:{xport}/api/v1/health", timeout=3)
            if code == 200:
                xok = True
                break
            time.sleep(2)
        step("xtquant_manager 独立网关 /api/v1/health", xok, f"port={xport} 日志={work / 'xqm.log'}")
        if xok:
            code, body = http_get(f"http://127.0.0.1:{xport}/", "", timeout=5)
            built = (repo / "web2.0" / "dist" / "index.html").exists()
            step("网关根路径（web2.0 或未构建诊断页）", code == 200, f"http={code} web2.0已构建={built}")
            code, _ = http_get(f"http://127.0.0.1:{xport}/api/v1/accounts", "", timeout=5,
                               headers={"X-Forwarded-For": "8.8.8.8"})
            step("网关数据端点无 Token 时拒绝（已配置 api_token）", code in (401, 403), f"http={code}")

    # 优雅停止：与 _launcher.py 相同的 stop_signal 机制
    sig = repo / f"data_{acc_id}" / "stop_signal"
    if proc.poll() is None:
        sig.parent.mkdir(exist_ok=True)
        sig.write_text(str(proc.pid), encoding="ascii")
        try:
            proc.wait(timeout=40)
            step("stop_signal 优雅停止", True, f"退出码={proc.returncode}")
        except subprocess.TimeoutExpired:
            proc.kill()
            step("stop_signal 优雅停止", False, "40s 未退出，已强杀")
    else:
        step("进程提前退出", False, f"退出码={proc.returncode}，请查看 {log_path}")
    logf.close()
    if xproc is not None and xproc.poll() is None:
        xproc.terminate()
        try:
            xproc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            xproc.kill()
    tail = log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-8:]
    report["main_log_tail"] = [re.sub(r"[|/\\-]\s", "", t)[:200] for t in tail]
    report["passed"] = all(s["ok"] for s in report["steps"])
    (work / "sandbox_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    out(f"\n沙盒结果: {'全部通过' if report['passed'] else '存在失败项'}   报告: {work / 'sandbox_report.json'}")
    if not args.keep:
        shutil.rmtree(repo, ignore_errors=True)
    return 0 if report["passed"] else 1


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def build_parser():
    ap = argparse.ArgumentParser(prog="mqt.py", description="miniQMT 智能体工具箱（stdlib only）")
    ap.add_argument("--root", help="miniQMT 仓库根目录（默认自动发现）")
    ap.add_argument("--version", action="version", version=TOOL_VERSION)
    sub = ap.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("probe", help="发现仓库能力")
    sp.add_argument("--json", action="store_true")

    sp = sub.add_parser("doctor", help="分层体检")
    sp.add_argument("--json", action="store_true")
    sp.add_argument("--sort", action="store_true", help="按严重程度排序")
    sp.add_argument("--python")

    sp = sub.add_parser("python", help="解析项目 Python")
    sp.add_argument("--python")
    sp.add_argument("--list", action="store_true")
    sp.add_argument("--quiet", action="store_true")

    sp = sub.add_parser("deps", help="安装/更新依赖")
    sp.add_argument("--python")
    sp.add_argument("--lock", action="store_true", help="使用 utils/requirements-lock.txt 精确版本")
    sp.add_argument("--index-url", help="PyPI 镜像，如 https://pypi.tuna.tsinghua.edu.cn/simple")
    sp.add_argument("--dry-run", action="store_true")

    sp = sub.add_parser("launcher", help="透传 scripts/_launcher.py")
    sp.add_argument("--python")
    sp.add_argument("--live-ok", action="store_true", help="用户已明确同意实盘启动")
    sp.add_argument("sub")
    sp.add_argument("rest", nargs=argparse.REMAINDER)

    sp = sub.add_parser("env", help="读写 .env")
    sp.add_argument("action", choices=["list", "get", "set"])
    sp.add_argument("key", nargs="?")
    sp.add_argument("value", nargs="?")
    sp.add_argument("--generate", action="store_true", help="生成随机 Token 作为值")
    sp.add_argument("--force", action="store_true")
    sp.add_argument("--yes", action="store_true", help="用户已同意修改交易相关开关")
    sp.add_argument("--reveal", action="store_true")

    sp = sub.add_parser("channel", help="交易通道")
    sp.add_argument("action", choices=["status", "set"])
    sp.add_argument("target", nargs="?", choices=["direct", "xqm", "ipc", "rpc"])
    sp.add_argument("--apply", action="store_true")
    sp.add_argument("--allow-source-edit", action="store_true")

    sp = sub.add_parser("web", help="web1.0 / web2.0")
    sp.add_argument("action", choices=["status", "build", "prefer"])
    sp.add_argument("mode", nargs="?", choices=["1", "2"])
    sp.add_argument("--registry")
    sp.add_argument("--dry-run", action="store_true")

    sp = sub.add_parser("health", help="HTTP 健康检查")
    sp.add_argument("--account")
    sp.add_argument("--xqm", action="store_true", help="网关不健康也计为失败")
    sp.add_argument("--json", action="store_true")

    sp = sub.add_parser("watchdog", help="无人值守守护")
    sp.add_argument("action", choices=["run", "stop-all"])
    sp.add_argument("--dry-run", action="store_true")
    sp.add_argument("--force", action="store_true", help="忽略启用状态/时间窗口/冷却")
    sp.add_argument("--python")

    sp = sub.add_parser("schedule", help="Windows 计划任务")
    sp.add_argument("action", choices=["show", "install", "remove"])
    sp.add_argument("--apply", action="store_true")
    sp.add_argument("--python")

    sp = sub.add_parser("backup", help="备份数据库与配置")
    sp.add_argument("--label", default="manual")

    sp = sub.add_parser("upgrade", help="安全升级")
    sp.add_argument("--apply", action="store_true")
    sp.add_argument("--index-url")

    sub.add_parser("selfcheck", help="技能包漂移自检")

    sp = sub.add_parser("init", help="非交互初始化 .env / stock_pool（调用 setup-wizard）")
    sp.add_argument("--python")
    sp.add_argument("--token", action="store_true", help="同时生成随机 QMT_API_TOKEN")

    sp = sub.add_parser("account", help="查看/添加 account_config.json 账号")
    sp.add_argument("action", choices=["show", "add"])
    sp.add_argument("--id")
    sp.add_argument("--qmt-path")
    sp.add_argument("--type", default="STOCK")
    sp.add_argument("--reveal", action="store_true")

    sp = sub.add_parser("autoop", help="全局自动操作总开关（运行时、重启后默认关闭）")
    sp.add_argument("action", choices=["status", "on", "off"])
    sp.add_argument("--account")
    sp.add_argument("--yes", action="store_true")

    sp = sub.add_parser("sandbox", help="非 Windows 沙盒冒烟测试")
    sp.add_argument("--python")
    sp.add_argument("--port", type=int, default=15000)
    sp.add_argument("--xqm-port", type=int, default=18888)
    sp.add_argument("--timeout", type=int, default=90)
    sp.add_argument("--with-xqm", action="store_true", help="额外启动独立 xtquant_manager 网关（web2.0 模式）")
    sp.add_argument("--embedded-xqm", action="store_true", help="在沙盒中切换 ENABLE_XTQUANT_MANAGER=True 中间层")
    sp.add_argument("--workdir")
    sp.add_argument("--keep", action="store_true")

    sp = sub.add_parser("state", help="智能体状态")
    sp.add_argument("action", choices=["show", "set", "step"])
    sp.add_argument("key", nargs="?")
    sp.add_argument("value", nargs="?")
    sp.add_argument("--yes", action="store_true")
    return ap


def main(argv=None) -> int:
    _configure_stdout()
    args = build_parser().parse_args(argv)
    root = find_root(args.root)
    handler = {
        "probe": cmd_probe, "doctor": cmd_doctor, "python": cmd_python, "deps": cmd_deps,
        "launcher": cmd_launcher, "env": cmd_env, "channel": cmd_channel, "web": cmd_web,
        "health": cmd_health, "watchdog": cmd_watchdog, "schedule": cmd_schedule, "backup": cmd_backup,
        "upgrade": cmd_upgrade, "selfcheck": cmd_selfcheck, "sandbox": cmd_sandbox, "state": cmd_state,
        "autoop": cmd_autoop, "init": cmd_init, "account": cmd_account,
    }[args.cmd]
    if args.cmd == "channel" and args.action == "set" and not args.target:
        out("✗ 需要目标通道: direct / xqm / ipc / rpc")
        return 2
    if args.cmd == "web" and args.action == "prefer" and not args.mode:
        out("✗ 需要模式: 1 或 2")
        return 2
    if args.cmd in ("env",) and args.action in ("get", "set") and not args.key:
        out("✗ 需要 KEY")
        return 2
    if args.cmd == "state" and args.action in ("set", "step") and (not args.key or args.value is None):
        out("✗ 需要 KEY VALUE")
        return 2
    return handler(args, root) or 0


if __name__ == "__main__":
    sys.exit(main())
