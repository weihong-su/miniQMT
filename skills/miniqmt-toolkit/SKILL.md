---
name: miniqmt-toolkit
description: miniQMT 智能体工具 mqt.py 命令参考：运行时发现仓库能力、体检、配置、通道切换、健康检查、守护、备份升级、沙盒冒烟与技能漂移自检。
metadata: {"version":"1.0.0","openclaw":{"emoji":"🛠️","requires":{"anyBins":["python","python3","py"]}},"hermes":{"tags":["miniqmt","toolkit","cli","probe","sandbox"],"category":"finance","related_skills":["miniqmt-onboarding"]}}
---

# mqt.py 工具箱

`skills/miniqmt-toolkit/scripts/mqt.py` 只依赖 Python 标准库（3.8+），在仓库根目录运行：

```powershell
python skills/miniqmt-toolkit/scripts/mqt.py <命令> [参数]
python skills/miniqmt-toolkit/scripts/mqt.py -h            # 全部命令
python skills/miniqmt-toolkit/scripts/mqt.py <命令> -h     # 单个命令参数
```

- 仓库根目录自动发现（脚本所在仓库 → `MINIQMT_HOME` → 当前目录向上查找）；也可 `--root <路径>`（放在命令名之前）。
- 项目 Python 自动解析，顺序与 `miniqmt.bat` 一致；可用 `--python <exe>` 指定（放在子命令之后）。
- 状态/备份/计划任务包装脚本写入仓库外的 AGENT_HOME：Windows `%LOCALAPPDATA%\miniqmt-agent\<仓库名-哈希>\`，
  其他系统 `~/.local/state/miniqmt-agent/...`，可用 `MINIQMT_AGENT_HOME` 覆盖。

## 命令速查

| 命令 | 作用 | 是否改动系统 |
|---|---|---|
| `mqt.py probe [--json]` | 从源码发现：版本、launcher 子命令与参数、菜单按键、配置开关（env/code）、端口、账号、Web 构建状态、可用脚本与文档 | 否（缓存 last_probe.json） |
| `mqt.py doctor [--sort] [--json]` | 分层体检，FAIL/WARN/INFO/PASS + 修复建议，退出码 1 表示有 FAIL | 否 |
| `mqt.py python [--list]` | 打印项目 Python 及候选顺序 | 否 |
| `mqt.py deps [--lock] [--index-url URL] [--dry-run]` | uv 优先安装依赖（规避 uv 环境无 pip 的问题） | 是 |
| `mqt.py init [--token]` | 非交互执行 setup-wizard，补 `XQM_HOST=127.0.0.1`、空股票池、可选随机 Token | 是（不覆盖已有值） |
| `mqt.py account show/add` | 查看/添加资金账号（自动转多账号格式并备份） | 是 |
| `mqt.py launcher <子命令> ...` | 透传 `_launcher.py`，先校验子命令存在；实盘 start 需 `--live-ok` | 视子命令 |
| `mqt.py env list/get/set` | 读写 `.env`，敏感值脱敏；交易相关键需 `--yes`；`--generate` 生成随机 Token | set 是 |
| `mqt.py channel status/set <direct/xqm/ipc/rpc>` | 交易通道；默认预览，`--apply` 执行，源码常量需 `--allow-source-edit` | 是 |
| `mqt.py web status/build/prefer <1/2>` | Web 状态、构建 web2.0、设置菜单默认 Web 模式 | build/prefer 是 |
| `mqt.py health [--xqm] [--json]` | Flask `/api/connection/status` `/api/status` 与网关 `/api/v1/health` | 否 |
| `mqt.py autoop status/on/off` | 全局自动操作总开关（运行时）；on 需 `--yes`，实盘还需 live_confirmed | on/off 是 |
| `mqt.py state show/set/step` | 引导进度、守护配置、实盘授权标记 | 是 |
| `mqt.py watchdog run/stop-all [--dry-run] [--force]` | 守护：窗口内补启缺失进程；日终优雅停止 | 是 |
| `mqt.py schedule show/install/remove [--apply]` | Windows 计划任务（默认预览） | --apply 是 |
| `mqt.py backup [--label X]` | SQLite `backup()` 一致性备份 + 配置文件 | 写 AGENT_HOME |
| `mqt.py upgrade [--apply]` | 停机检查 → 备份 → `git pull --ff-only` → 依赖 → 能力差异 | --apply 是 |
| `mqt.py selfcheck` | 技能漂移自检（frontmatter、引用的子命令/菜单键/开关/文件） | 否 |
| `mqt.py sandbox [--with-xqm] [--embedded-xqm]` | 非 Windows 冒烟：复制仓库、注入桩 xtquant、模拟启动并验证 API/鉴权/网关/中间层/优雅停止 | 仅临时目录 |

## 安全门禁一览

| 动作 | 门禁 |
|---|---|
| 实盘启动 `launcher start`（无 `--simulation`） | 需 `--live-ok` |
| 改 `ENABLE_SIMULATION_MODE` / 通道开关 / `QMT_RPC_ALLOW_ORDER` | `env set ... --yes` |
| 打开总开关 | `autoop on --yes`；实盘账号还需 `state live_confirmed=true` |
| 守护 live 模式 | 先 `state set live_confirmed true --yes` |
| 改受控源码 | `channel set ... --allow-source-edit`（自动备份） |
| 计划任务、升级、通道切换 | 默认预览，`--apply` 才执行 |

## 沙盒（开发者/智能体自测）

在 Linux/macOS 上验证技能包或项目改动（需要一个装好 `utils/requirements.txt` 的 Python 3.9 环境）：

```bash
uv venv /tmp/mq-venv --python 3.9
uv pip install -r utils/requirements.txt --python /tmp/mq-venv/bin/python
python skills/miniqmt-toolkit/scripts/mqt.py sandbox --python /tmp/mq-venv/bin/python --with-xqm
python skills/miniqmt-toolkit/scripts/mqt.py sandbox --python /tmp/mq-venv/bin/python --embedded-xqm
```

桩模块在 `skills/miniqmt-toolkit/sandbox/xtquant_stub/`，只复制进临时目录的仓库副本，**绝不覆盖真实 `xtquant/`**。
沙盒验证不了：真实券商连接、Windows 控制台窗口、tasklist/taskkill、计划任务——这些在 Windows 上用 `--dry-run` 预演后实测。

## 单元测试

```bash
python -m unittest discover -s skills/miniqmt-toolkit/tests -v
```

## 维护者须知

- 修改 `scripts/_launcher.py`（子命令/菜单）、`config.py`（开关）、`.env.example` 后运行 `mqt.py selfcheck`。
- 新增技能时：目录名 = frontmatter `name`；description ≤160 字符；`metadata` 写成**单行 JSON**（OpenClaw 解析要求）。
