---
name: miniqmt-unattended-ops
description: 把 miniQMT 变成无人值守系统：开机自登录、QMT 常驻、计划任务守护拉起、日终重启、健康巡检、数据维护与日志排障。
metadata: {"version":"1.0.0","openclaw":{"emoji":"🛡️","requires":{"anyBins":["python","python3","py"]}},"hermes":{"tags":["miniqmt","unattended","watchdog","schtasks","ops","monitoring"],"category":"finance","related_skills":["miniqmt-run-control","miniqmt-change-upgrade"]}}
---

# 无人值守运维

## 何时使用

- 阶段 6：模拟（或实盘）已跑通，要做到“开机自启、崩溃自愈、每天自动重启、出问题能发现”。
- 日常巡检、排查“系统看着在跑但不交易”。

## 无人值守的四层结构

| 层 | 谁负责 | 做法 |
|---|---|---|
| L0 主机 | 用户 + 智能体指引 | 不睡眠、不在交易时段自动重启、Windows 自动登录、固定电源 → `references/windows-hardening.md` |
| L1 券商客户端 | 用户 | QMT 开机启动并保持“极简模式”登录（能否自动登录取决于券商） |
| L2 进程守护 | `mqt` + Windows 计划任务 | 交易窗口内每 5 分钟检查，账号进程不在就补启；日终优雅停止；登录时补启 |
| L3 进程内自愈 | miniQMT 自带 | 线程监控 `ENABLE_THREAD_MONITOR`（60 秒巡检自动重启线程）、超时保护、09:25 盘前重连、卖出超时撤单、心跳日志 |

> 为什么要“日终停止 + 次日拉起”：项目文档记录过长时间不重启导致终端内存泄漏、进程无法创建线程的事故，
> 官方建议**每日盘后重启一次进程与终端**（见 `docs/site/miniqmt/unattended.md`）。

## 配置守护

守护配置保存在仓库外的 AGENT_HOME（`mqt state show` 可看路径），字段：

| 字段 | 默认 | 含义 |
|---|---|---|
| `watchdog.enabled` | false | 总开关 |
| `watchdog.mode` | simulation | `simulation` 或 `live`（live 需先 `live_confirmed=true`） |
| `watchdog.web` | 1 | `2` 时同时守护 xtquant_manager 网关（web2.0） |
| `watchdog.accounts` | 空=全部 | 逗号分隔账号 |
| `watchdog.window` | 08:40-15:20 | 守护窗口，窗口内发现进程不在就补启 |
| `watchdog.weekdays_only` | true | 只在周一至周五守护（节假日进程启动后会自行空转） |
| `watchdog.stop_at` | 15:40 | DailyStop 任务时间 |
| `watchdog.restart_cooldown_sec` | 300 | 两次补启最小间隔，防止崩溃循环 |

```powershell
python skills/miniqmt-toolkit/scripts/mqt.py state set watchdog.enabled true
python skills/miniqmt-toolkit/scripts/mqt.py state set watchdog.web 2                 # 需要 web2.0 时
python skills/miniqmt-toolkit/scripts/mqt.py watchdog run --dry-run --force           # 预演：会执行什么
```

切实盘守护（用户书面同意后）：

```powershell
python skills/miniqmt-toolkit/scripts/mqt.py state set live_confirmed true --yes
python skills/miniqmt-toolkit/scripts/mqt.py state set watchdog.mode live
```

## 安装计划任务

```powershell
python skills/miniqmt-toolkit/scripts/mqt.py schedule install           # 预览将创建的任务
python skills/miniqmt-toolkit/scripts/mqt.py schedule install --apply   # 用户同意后创建
python skills/miniqmt-toolkit/scripts/mqt.py schedule show
python skills/miniqmt-toolkit/scripts/mqt.py schedule remove --apply    # 卸载
```

创建在任务计划程序 `\miniQMT\` 文件夹下：

| 任务 | 触发 | 动作 |
|---|---|---|
| `Watchdog` | 每 5 分钟 | `mqt watchdog run`（窗口外直接跳过） |
| `MorningStart` | 工作日窗口开始时间 | `mqt watchdog run` |
| `DailyStop` | 工作日 `stop_at` | `mqt watchdog stop-all`（优雅停止账号 + 停网关） |
| `LogonStart` | 用户登录时 | `mqt watchdog run` |

任务以**当前用户、仅登录时交互运行**（`/IT`），因为 QMT 客户端和 miniQMT 控制台窗口都需要桌面会话；
所以 L0 的“开机自动登录”是无人值守的前提。
`LogonStart`（登录触发）在部分系统上需要管理员权限才能创建；创建失败可忽略，每 5 分钟的 `Watchdog` 同样会在登录后补启。包装脚本与任务日志在 AGENT_HOME 的 `tasks\` 目录。

## 每日开盘后：打开全局自动操作总开关

进程重启后 `ENABLE_AUTO_OPERATION` 一定是关的（不持久化，这是项目刻意的安全设计）。三种做法，由用户选择：

1. **人工**（最稳妥）：每天开盘前用户在 web1.0 顶部打开总开关。
2. **智能体代开**：用户授权后，智能体每天 09:15 左右执行 `mqt health` 确认连接正常，再 `mqt autoop on --yes`。
3. **只监控不交易**：保持关闭，系统只记录信号。

无论哪种，都**不要**修改 `config.py` 把总开关默认改成 True——那会让任何一次意外重启直接进入自动交易。

## 日常巡检清单（建议每个交易日开盘前与收盘后各一次）

```powershell
python skills/miniqmt-toolkit/scripts/mqt.py health --json                        # 进程/连接/数据新鲜度
python skills/miniqmt-toolkit/scripts/mqt.py autoop status                        # 总开关状态
Select-String -Path logs\account_*.log -Pattern '\[E\]' | Select-Object -Last 20  # 最近错误
Select-String -Path logs\account_*.log -Pattern 'TIMEOUT_LEAK|ASSET_CONSISTENCY|心跳' | Select-Object -Last 10
Get-Content "$env:LOCALAPPDATA\miniqmt-agent\*\watchdog.log" -Tail 20 -Encoding UTF8
```

判读要点（来自 `docs/site/miniqmt/unattended.md`）：

- `[TIMEOUT_LEAK]` 计数持续增长 → QMT 底层调用长期卡死，检查客户端（重新登录或重启客户端）。
- 心跳日志里 **OS 线程数 / 句柄数单调上升**、**VMS 持续增长** → 泄漏迹象，安排重启；只有 RSS 波动不算泄漏。
- `[ASSET_CONSISTENCY]` ERROR → 总资产双源核对偏差超阈值，系统会自动标记断连并重连，需关注是否持续。
- `/api/status` 中 `dataStatus` 不是 `fresh` → 账户数据过期，检查 QMT 连接。

## 数据维护

- 主程序每天 00:10 后自动做数据库维护（`ENABLE_DB_MAINTENANCE`），一般无需干预。
- 手动清理运行产物（默认只预览）：
  ```powershell
  .venv\Scripts\python.exe scripts/cleanup_runtime_artifacts.py --report logs/cleanup_preview.json
  # 非交易时段、核对清单后：
  .venv\Scripts\python.exe scripts/cleanup_runtime_artifacts.py --apply --snapshots --maintain-databases --report logs/cleanup_applied.json
  ```
- 每周一次 `python skills/miniqmt-toolkit/scripts/mqt.py backup --label weekly`（一致性备份 SQLite + 本机配置）。
  **不要**手动删除运行库的 `-wal` / `-shm` 文件，也不要直接复制正在使用的 `.db`。

## 门禁

- `mqt schedule show` 能看到 4 个任务；`mqt watchdog run --dry-run --force` 输出符合预期。
- 次日检查 `watchdog.log` 有 MorningStart / DailyStop 记录，`mqt health` 正常。
- 记录：`python skills/miniqmt-toolkit/scripts/mqt.py state step unattended done`
