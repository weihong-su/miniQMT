"""自动选股专用的节点/能力熔断；保留跨行情子进程的冷却状态。"""
from pathlib import Path
import threading
import time

import config
from .locking import read_json, write_json

_instances = {}
_instances_lock = threading.Lock()


def shared_state(path):
    key = str(Path(path).resolve())
    with _instances_lock:
        if key not in _instances:
            _instances[key] = RecoveryState(key)
        return _instances[key]


class RecoveryState:
    def __init__(self, path):
        self.path = str(path)
        self._lock = threading.RLock()
        value = read_json(path)
        self._values = value if isinstance(value, dict) else {}

    def available(self, purpose, node):
        with self._lock:
            row = self._values.get(purpose+"|"+node, {})
            return time.time() >= row.get("until", 0)

    def failure(self, purpose, node, code, stage, error):
        with self._lock:
            key = purpose+"|"+node
            row = self._values.setdefault(key, {"codes": [], "until": 0})
            if code not in row["codes"]:
                row["codes"].append(str(code))
            row["codes"] = row["codes"][-config.AUTOBUY_DIAGNOSTIC_SAMPLE_LIMIT:]
            detail = str(error)
            for secret in (config.TUSHARE_TOKEN, access_key()):
                if secret:
                    detail = detail.replace(secret, "***")
            row.update(stage=stage, error_type=type(error).__name__,
                       detail=detail[:config.AUTOBUY_WORKER_ISSUE_MAX_CHARS], updated_at=time.time())
            row["failures"] = row.get("failures", 0)+1
            failures = len(row["codes"]) if node in ("all", "local") else row["failures"]
            if failures >= config.AUTOBUY_MARKET_FAILURE_LIMIT:
                if row["until"] <= time.time():
                    row["cooldowns"] = row.get("cooldowns", 0)+1
                delay = min(config.AUTOBUY_MARKET_MAX_COOLDOWN_SECONDS,
                            config.AUTOBUY_MARKET_COOLDOWN_SECONDS*2**min(row.get("cooldowns", 1)-1, 8))
                row["until"] = time.time()+delay
            write_json(self.path, self._values)

    def success(self, purpose, node):
        with self._lock:
            if self._values.pop(purpose+"|"+node, None) is not None:
                write_json(self.path, self._values)

    def snapshot(self):
        with self._lock:
            return {key: dict(row) for key, row in self._values.items()}


def node_name(adapter):
    server = getattr(adapter, "server", None)
    return "%s:%s" % tuple(server) if isinstance(server, (tuple, list)) and len(server)==2 else "unknown"


def access_key():
    if config.AUTOBUY_HISTORY_API_KEY:
        return config.AUTOBUY_HISTORY_API_KEY
    try:
        return Path(config.AUTOBUY_HISTORY_KEY_FILE).read_text(encoding="ascii").strip()
    except OSError:
        return ""
