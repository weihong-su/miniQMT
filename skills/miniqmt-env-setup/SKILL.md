---
name: miniqmt-env-setup
description: 在 Windows 上为 miniQMT 自动配置环境：安装 git 与 uv、克隆仓库、建 Python 3.9 虚拟环境、装依赖、写 launcher.ini，并用 doctor 验收。
metadata: {"version":"1.0.0","openclaw":{"emoji":"🧰","requires":{"anyBins":["powershell","pwsh","python","python3"]}},"hermes":{"tags":["miniqmt","setup","uv","python","git","windows"],"category":"finance","related_skills":["miniqmt-onboarding","miniqmt-broker-qmt","miniqmt-toolkit"]}}
---

# miniQMT 环境配置

## 何时使用

- 新电脑第一次部署；`mqt doctor` 报 `tool.git` / `python` / `deps.*` 失败。
- 用户重装了 Python、换了目录、依赖损坏，需要重建虚拟环境。

## 先决条件与判断

- 操作系统：**Windows 10/11 x64**（QMT 与仓库内 `xtquant/` 二进制只支持 Windows）。
  非 Windows 环境只能做开发和沙盒测试（见 `miniqmt-toolkit` 的 `sandbox`）。
- Python 版本：以 `scripts/_launcher.py` 中 `SUPPORTED_PYTHON_MIN/MAX` 为准（当前 3.8–3.11，项目锁定文件基于 **3.9**）。
  执行 `mqt probe --json` 查看 `launcher.constants`，**不要凭记忆**。不要用 3.12+。
- 仓库路径建议**不含中文和空格**，默认 `C:\github-repo\miniQMT`（与 `launcher.ini` 的 `WORK_DIR` 一致）。

## 一键脚本（推荐）

在 **PowerShell**（普通用户权限即可）里执行本技能附带的脚本。若仓库尚未克隆，先把脚本内容保存到本地再运行：

```powershell
# 仓库已存在时：
powershell -ExecutionPolicy Bypass -File C:\github-repo\miniQMT\skills\miniqmt-env-setup\scripts\bootstrap.ps1 -Target C:\github-repo\miniQMT
# 国内网络加镜像：
...\bootstrap.ps1 -Target C:\github-repo\miniQMT -IndexUrl https://pypi.tuna.tsinghua.edu.cn/simple
# 只看会做什么：
...\bootstrap.ps1 -Target C:\github-repo\miniQMT -DryRun
```

脚本步骤：检查/安装 git（winget）→ 检查/安装 uv → 克隆或复用仓库 → `uv venv .venv --python 3.9`
→ `uv pip install -r utils/requirements.txt` → 把 `launcher.ini` 设为 `ENV_TYPE=uv`、`WORK_DIR=<实际路径>`
→ `mqt init`（生成 `.env` 安全默认值与空股票池）→ `mqt doctor`。脚本是幂等的，可重复运行。

## 手动步骤（脚本失败或需要逐步讲解时）

1. **git**：`winget install --id Git.Git -e`；没有 winget 时让用户从 git-scm.com 下载安装。装完**重开终端**。
2. **uv**：`powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`
   （备选：`winget install astral-sh.uv`，或已有 Python 时 `pip install uv`）。装完重开终端，`uv --version` 验证。
3. **克隆**：`git clone https://github.com/weihong-su/miniQMT C:\github-repo\miniQMT`，之后**所有命令在该目录执行**。
   GitHub 访问慢时请用户配置代理；不要从来路不明的镜像下载代码。
4. **Python 虚拟环境**：`uv venv .venv --python 3.9`（uv 会自动下载 Python，不需要单独装）。
5. **依赖**：`python skills/miniqmt-toolkit/scripts/mqt.py deps`（内部执行
   `uv pip install -r utils/requirements.txt --python .venv\Scripts\python.exe`；加 `--index-url` 用镜像，加 `--lock` 用精确锁定版本）。
   > ⚠ 已知坑：uv 创建的虚拟环境**默认不带 pip**，因此 `miniqmt.bat` 菜单 [2] / `_launcher.py install-deps`
   > （内部是 `python -m pip`）在 uv 环境里会失败。请改用 `mqt deps`，或先 `uv pip install pip --python .venv\Scripts\python.exe`。
6. **launcher.ini**：`[Environment] ENV_TYPE=uv`、`UV_VENV_DIR=.venv`；`[Project] WORK_DIR=<仓库实际路径>`。
   `miniqmt.bat` 会按 “环境变量 → 预设 Anaconda python39 → launcher.ini → .venv → venv → PATH” 的顺序找 Python，
   `mqt python --list` 可以看到同样的候选顺序与命中结果。
7. **初始化本机文件**：`python skills/miniqmt-toolkit/scripts/mqt.py init --token`
   （非交互调用 `_launcher.py setup-wizard`，生成 `.env`、空 `stock_pool.json`，补 `XQM_HOST=127.0.0.1`，生成随机 Web Token）。
   想让用户看交互式向导时，也可以让用户运行 `miniqmt.bat` → [1] → [0]。

## 验收（门禁）

```powershell
python skills/miniqmt-toolkit/scripts/mqt.py doctor --sort
.venv\Scripts\python.exe scripts/_launcher.py check-env
```

`python`、`deps.core`、`deps.xqm` 必须为 PASS。此时 `xtquant` 可能已 PASS（仓库自带 `xtquant/`），
但**是否能连上券商**要到 `miniqmt-broker-qmt` 阶段验证。`account_config` 的 FAIL 也在下一阶段解决。

完成后记录：`python skills/miniqmt-toolkit/scripts/mqt.py state step env done`

## 常见问题

| 现象 | 处理 |
|---|---|
| `uv` / `git` 命令找不到 | 安装后没重开终端；或 PATH 未刷新，重开 PowerShell |
| `uv venv` 下载 Python 超时 | 设代理；或安装 Anaconda 后 `conda create -n python39 python=3.9`，把 `launcher.ini` 改为 `ENV_TYPE=conda` |
| pandas/numpy 编译失败 | Python 版本过新（≥3.12）。重建 `uv venv .venv --python 3.9 --clear`（旧版 uv 无 `--clear` 时先删 `.venv`） |
| 中文乱码 | 用 `miniqmt.bat`（已 `chcp 65001`），或在终端设置 `PYTHONIOENCODING=utf-8:replace` |
| 执行策略拦截 ps1 | 用 `powershell -ExecutionPolicy Bypass -File ...`，不要永久降低系统执行策略 |
