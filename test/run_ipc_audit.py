"""IPC 专项审计：隔离源码、逐模块子进程执行、保留原始结果与行覆盖记录。"""
import argparse
import dis
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import xml.etree.ElementTree as ET

IPC_MODULES = [
    "test_qmt_ipc_trader", "test_qmt_ipc_executor",
    "test_qmt_ipc_position_manager_integration", "test_ipc_startup_race",
    "test_ipc_full_chain", "test_runtime_ops_20261126",
    "test_runtime_ops_20261127", "test_runtime_ops_20261202",
    "test_snapshot_freshness", "test_sellability",
]
GATEWAY_MODULES = [
    "test_xtquant_manager/" + name for name in (
        "test_account", "test_client", "test_manager_and_health",
        "test_phase1_foundation", "test_security", "test_server",
        "test_standalone", "test_standalone_config", "test_watchdog")
] + ["test_xtquant_manager_integration", "test_xqm_flask_compat",
     "test_xqm_monitor_endpoints"]
TARGETS = (
    "qmt-trader/qmt_ipc_trader.py", "qmt-trader/qmt_ipc_data.py",
    "qmt-trader/QMT_trade_executor.py", "xtquant_manager/ipc_account.py",
    "xtquant_manager/request_store.py", "xtquant_manager/client.py",
    "xtquant_manager/manager.py", "xtquant_manager/server.py",
    "autobuy/sector/chan.py", "autobuy/runtime.py", "autobuy/worker.py",
    "autobuy/sector/config.py", "autobuy/sector/selector.py",
)


def child(module, output, root):
    """只记录目标核心文件；其他文件与依赖不启用逐行跟踪。"""
    import socket
    import ipaddress
    original_connect = socket.socket.connect
    def local_connect(sock, address):
        if isinstance(address, tuple):
            host = address[0]
            try:
                allowed = ipaddress.ip_address(host).is_loopback
            except ValueError:
                allowed = host == "localhost"
            if not allowed:
                raise RuntimeError("专项测试禁止访问外部网络")
        return original_connect(sock, address)
    socket.socket.connect = local_connect
    if module == "__all_with_fast__":
        import runpy
        sys.argv = [str(root / "test" / "run_integration_regression_tests.py"),
                    "--all-with-fast", "--skip-env-prep"]
        try:
            runpy.run_path(sys.argv[0], run_name="__main__")
        finally:
            report_path = root / "test" / "integration_test_report.json"
            if report_path.exists():
                shutil.copy2(report_path, output / "grouped_report.json")
            markdown_path = root / "test" / "integration_test_report.md"
            if markdown_path.exists():
                shutil.copy2(markdown_path, output / "grouped_report.md")
        return 0
    hits = {}
    paths = {str(root / name): name for name in TARGETS}
    def lines(frame, event, arg):
        if event == "line":
            hits.setdefault(paths[frame.f_code.co_filename], set()).add(frame.f_lineno)
        return lines
    def calls(frame, event, arg):
        if event == "call" and frame.f_code.co_filename in paths:
            return lines
    sys.settrace(calls)
    threading.settrace(calls)
    import pytest
    try:
        return pytest.main([str(root / "test" / (module + ".py")),
                            "-q", "--tb=short", "-p", "no:cacheprovider",
                            "--junitxml=" + str(output / (module.replace("/", "_") + ".xml"))])
    finally:
        sys.settrace(None)
        threading.settrace(None)
        (output / (module.replace("/", "_") + ".lines.json")).write_text(
            json.dumps({k: sorted(v) for k, v in hits.items()}), encoding="utf-8")


def snapshot(source, destination):
    """仅复制源码和测试资源，不复制真实账号、凭据、数据库或运行日志。"""
    suffixes = {".py", ".html", ".json", ".bat", ".cmd", ".ps1", ".txt", ".md", ".toml",
                ".js", ".ts", ".vue", ".css", ".yml", ".yaml", ".csv", ".ini", ".cfg"}
    templates = {".gitignore", ".gitattributes", ".env.example"}
    hashes = {}
    for folder in ("", "test", "qmt-trader", "xtquant_manager", "xtquant",
                   "utils", "scripts", "autobuy", "web1.0", "web2.0/src",
                   "client_sdk", "docs/site"):
        base = source / folder
        candidates = base.glob("*") if not folder else base.rglob("*")
        for path in candidates:
            relative = path.relative_to(source)
            if (not path.is_file() or (folder != "xtquant" and path.suffix not in suffixes and path.name not in templates) or
                    any(part in {"__pycache__", "data", "logs", ".pytest_cache",
                                 "node_modules", "dist"} for part in relative.parts) or
                    path.name in {"account_config.json", "xtquant_manager_config.json",
                                  "stock_pool.json"} or
                    ("report" in path.stem and path.suffix != ".py")):
                continue
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)
            if path.suffix == ".py":
                hashes[str(relative)] = hashlib.sha256(path.read_bytes()).hexdigest()
    (destination / "data").mkdir(exist_ok=True)
    sample = {"account_id": "IPC_AUDIT_ONLY", "account_type": "STOCK",
              "qmt_path": str(destination / "NO_REAL_QMT")}
    (destination / "account_config.json").write_text(json.dumps(sample), encoding="utf-8")
    (destination / "stock_pool.json").write_text('["000001.SZ"]', encoding="utf-8")
    return hashes


def executable_lines(code):
    result = {line for _, line in dis.findlinestarts(code)}
    for item in code.co_consts:
        if isinstance(item, types.CodeType):
            result.update(executable_lines(item))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--child")
    parser.add_argument("--modules", nargs="*")
    parser.add_argument("--all-regression", action="store_true", help="展开现有全部回归分组，去重逐模块执行")
    parser.add_argument("--grouped-regression", action="store_true",
                        help="隔离副本运行原回归器 --all-with-fast，保留跨组重复次数")
    args = parser.parse_args()
    source = Path(__file__).resolve().parents[1]
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    if args.child:
        return child(args.child, output, source)
    started = time.time()
    modules = args.modules or IPC_MODULES + GATEWAY_MODULES + [
        "test_ipc_audit_20261212", "test_ipc_process_e2e",
        "test_xqm_ipc_acceptance_20261212", "test_xqm_ipc_backend", "test_xqm_ipc_network"]
    if args.all_regression:
        groups = json.loads((source / "test" / "integration_test_config.json").read_text(encoding="utf-8"))["test_groups"]
        configured = [name.removeprefix("test.").replace(".", "/")
                      for group in groups.values() for name in group["modules"]]
        modules = list(dict.fromkeys(modules + configured))
    if args.grouped_regression:
        modules = ["__all_with_fast__"]
    run = {"python": sys.version, "executable": sys.executable,
           "started_at": time.strftime("%Y-%m-%d %H:%M:%S%z"), "modules": []}
    with tempfile.TemporaryDirectory(prefix="miniqmt_ipc_audit_") as temporary:
        root = Path(temporary)
        run["source_sha256"] = snapshot(source, root)
        environment = {k: v for k, v in os.environ.items()
                       if not k.startswith(("QMT_", "XQM_", "XTQUANT_", "ENABLE_", "TUSHARE_", "PUSHPLUS_"))}
        environment.update(MINIQMT_DISABLE_DOTENV="1", ENABLE_SIMULATION_MODE="true",
                           ENABLE_XTQUANT_MANAGER="false", ENABLE_QMT_IPC_FALLBACK="false",
                           ENABLE_QMT_RPC_FALLBACK="false", QMT_IPC_ROOT=str(root / "ipc"),
                           QMT_IPC_TOP_LEVEL_WORKER="0", PYTHONIOENCODING="utf-8",
                           PYTHONPATH=str(root) + os.pathsep + str(root / "qmt-trader"),
                           PYTEST_DISABLE_PLUGIN_AUTOLOAD="1")
        for module in modules:
            stamp = time.monotonic()
            command = [sys.executable, str(root / "test" / Path(__file__).name),
                       "--child", module, "--output", str(output)]
            try:
                process = subprocess.run(command, cwd=str(root), env=environment,
                                         capture_output=True, timeout=7200 if args.grouped_regression else 300)
                log = process.stdout + process.stderr
                status = process.returncode
            except subprocess.TimeoutExpired as exc:
                log = (exc.stdout or b"") + (exc.stderr or b"")
                status = 124
            key = module.replace("/", "_")
            (output / (key + ".log")).write_bytes(log)
            row = {"module": module, "returncode": status,
                   "seconds": round(time.monotonic() - stamp, 3)}
            xml = output / (key + ".xml")
            if xml.exists():
                suites = ET.parse(xml).getroot()
                row.update({name: sum(int(s.get(name, 0)) for s in suites.iter("testsuite"))
                            for name in ("tests", "failures", "errors", "skipped")})
            if module == "__all_with_fast__" and (output / "grouped_report.json").exists():
                grouped = json.loads((output / "grouped_report.json").read_text(encoding="utf-8"))
                run["grouped_summary"] = grouped["summary"]
                row.update(tests=grouped["summary"]["total_tests"],
                           failures=grouped["summary"]["failed"], errors=grouped["summary"]["errors"],
                           skipped=grouped["summary"]["skipped"])
                if not grouped["summary"].get("all_passed"):
                    row["returncode"] = row["returncode"] or 1
            run["modules"].append(row)
            print(json.dumps(row, ensure_ascii=False), flush=True)
        coverage = {}
        for name in TARGETS:
            all_lines = executable_lines(compile((root / name).read_text(
                encoding="utf-8"), str(root / name), "exec"))
            seen = set()
            for file in output.glob("*.lines.json"):
                seen.update(json.loads(file.read_text(encoding="utf-8")).get(name, []))
            coverage[name] = {"executable": len(all_lines), "covered": len(all_lines & seen),
                              "percent": round(100 * len(all_lines & seen) / len(all_lines), 2),
                              "missing": sorted(all_lines - seen)}
        run["line_coverage"] = coverage
    run["seconds"] = round(time.time() - started, 3)
    (output / "summary.json").write_text(json.dumps(run, ensure_ascii=False, indent=2),
                                        encoding="utf-8")
    return int(any(row["returncode"] for row in run["modules"]))


if __name__ == "__main__":
    sys.exit(main())
