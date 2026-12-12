"""从项目版本文件读取文档版本，避免维护重复版本号。"""

import json
from pathlib import Path


def on_config(config):
    root = Path(config.config_file_path).resolve().parent
    release = json.loads((root / "release_version.json").read_text(encoding="utf-8"))
    config.extra["release_version"] = release["releaseVersion"]
    return config
