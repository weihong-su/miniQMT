# miniQMT 智能体技能包（Agent Skills）

这套技能面向 **OpenClaw**、**Hermes Agent** 以及任何兼容 [AgentSkills](https://agentskills.io) `SKILL.md` 格式的智能体。
智能体学习后，可以带一位**完全没接触过 miniQMT 的新手**，从一台干净的 Windows 电脑出发，一步步把 miniQMT
无人值守交易系统**搭建、配置、运行、运维、升级**起来。

> 技能包本身随 miniQMT 仓库一起发布（`skills/` 目录），`git pull` 升级项目时技能包同步升级；
> 所有可执行动作都通过 `skills/miniqmt-toolkit/scripts/mqt.py` 在**运行时读取仓库源码**获得命令、菜单、开关和端口，
> 而不是把它们写死在文档里，所以项目演进后技能能自动适配。

## 技能地图

| 阶段 | 技能 | 负责什么 |
|---|---|---|
| 总入口 | [`miniqmt-onboarding`](miniqmt-onboarding/SKILL.md) | 0→1 路线图、阶段门禁、进度记录；不知道从哪开始就用它 |
| 1 环境 | [`miniqmt-env-setup`](miniqmt-env-setup/SKILL.md) | git / uv / Python 3.9 虚拟环境 / 依赖 / 克隆仓库 / launcher.ini |
| 2 券商 | [`miniqmt-broker-qmt`](miniqmt-broker-qmt/SKILL.md) | 券商 QMT 客户端、极简模式登录、xtquant/xtdata/xttrader 验证、account_config.json |
| 3 运行 | [`miniqmt-run-control`](miniqmt-run-control/SKILL.md) | miniqmt.bat 菜单与等价 CLI、模拟→实盘、启停、日志、总开关 |
| 4 界面 | [`miniqmt-web-gateway`](miniqmt-web-gateway/SKILL.md) | web1.0 操作台、web2.0 只读监控、生产构建与 PWA 验收、Token 和网关切换 |
| 5 通道 | [`miniqmt-trade-channel`](miniqmt-trade-channel/SKILL.md) | xttrader 直连 / XtQuantManager / 大QMT 文件 IPC / 大QMT RPC 切换与部署 |
| 6 值守 | [`miniqmt-unattended-ops`](miniqmt-unattended-ops/SKILL.md) | 计划任务、守护进程、日终重启、健康巡检、数据维护、日志排障 |
| 7 变更 | [`miniqmt-change-upgrade`](miniqmt-change-upgrade/SKILL.md) | 安全升级、配置变更、回滚、回归测试、常见故障 |
| 工具 | [`miniqmt-toolkit`](miniqmt-toolkit/SKILL.md) | `mqt.py` 命令参考、沙盒冒烟、技能漂移自检 |

依赖关系：`onboarding → env-setup → broker-qmt → run-control → web-gateway / trade-channel → unattended-ops → change-upgrade`，
所有技能都调用 `miniqmt-toolkit`。

## 安装到智能体

技能需要和 miniQMT 仓库放在一起（工具脚本会读取仓库源码）。推荐先克隆仓库，再让智能体加载 `skills/`：

```powershell
git clone https://github.com/weihong-su/miniQMT C:\github-repo\miniQMT
```

**OpenClaw**：把 `C:\github-repo\miniQMT\skills` 下的各技能目录复制（或建立目录联接）到工作区技能目录
`~/.openclaw/workspace/skills/`，或在 OpenClaw 配置里把该目录加入额外技能目录；新会话即可识别。

```powershell
New-Item -ItemType Junction -Path "$HOME\.openclaw\workspace\skills\miniqmt" -Target "C:\github-repo\miniQMT\skills"
```

**Hermes Agent**：任选其一

```bash
hermes skills tap add weihong-su/miniQMT          # 以仓库为技能源（默认扫描 skills/ 路径）
hermes skills install weihong-su/miniQMT/skills/miniqmt-onboarding
# 或在 ~/.hermes/config.yaml 的 skills.external_dirs 中加入 C:\github-repo\miniQMT\skills
```

> 如果智能体只拿到了单个技能目录（没有完整仓库），先执行 `miniqmt-env-setup` 克隆仓库，
> 之后所有命令都以仓库根目录为工作目录运行。

## 统一约定

- **工作目录**：所有命令都在 miniQMT 仓库根目录执行（含 `main.py` 的目录，下文记作 `<MQ>`）。
- **工具入口**：`python skills/miniqmt-toolkit/scripts/mqt.py <命令>`，下文简写为 `mqt <命令>`。
  `mqt` 只依赖标准库，装依赖之前也能用；它会自动用与 `miniqmt.bat` 相同的顺序找到项目 Python。
- **先发现，后执行**：任何会话开始先跑 `mqt probe`（看能力）和 `mqt doctor`（看问题）。
  文档与 `probe` 结果不一致时，**以 `probe` 为准**，并运行 `mqt selfcheck` 记录漂移。
- **状态与备份**存放在仓库之外（`%LOCALAPPDATA%\miniqmt-agent\`），不会污染 git，也不会被运行数据清理误删。

## 安全红线（所有技能共同遵守）

1. **模拟优先**：首次启动、每次升级/切换通道后，都先用模拟模式（菜单 [8] 或 `_launcher.py start --simulation`）验证。
2. **实盘需用户明确同意**：以实盘启动、打开全局自动操作总开关、开启 RPC 下单、把守护模式设为 live，
   都必须先向用户说明风险并得到明确同意；`mqt` 对这些动作有 `--yes` / `--live-ok` / `live_confirmed` 三重门禁。
3. **不泄露凭据**：资金账号、`QMT_API_TOKEN`、Redis 密码等不回显到聊天，不写入 git。`account_config.json`、`.env`、
   `xtquant_manager_config.json` 已在 `.gitignore` 中，绝不要 `git add -f`。
4. **不替用户输入券商密码**：券商客户端登录、验证码、开通权限由用户本人完成，智能体只做指引与核验。
5. **改动可回滚**：改受 git 管理的文件（如 `config.py`）前先备份（`mqt` 会自动做），升级前 `mqt backup`。
6. **交易时段不做破坏性操作**：升级、数据库迁移、交割单回填（菜单 [r][s][t]）只在停机、非交易时段执行。

## 自适应机制（为什么项目演进后技能还能用）

| 机制 | 说明 |
|---|---|
| 运行时发现 | `mqt probe` 用 AST 解析 `scripts/_launcher.py`（子命令/参数/菜单按键/依赖清单/Python 版本范围）、`config.py`（每个开关是读环境变量还是源码常量）、`.env.example`、`launcher.ini`、`miniqmt.bat`（Python 查找顺序） |
| 行为跟随源码 | `mqt channel set xqm` 预览 `ENABLE_XTQUANT_MANAGER` 的配置来源，当前版本用 `--apply` 更新 `.env` |
| 漂移自检 | `mqt selfcheck` 扫描所有 SKILL.md，核对其中引用的 `_launcher.py` 子命令、菜单按键（形如“菜单 + 方括号键”）、开关名、文件路径是否仍存在 |
| 升级差异 | `mqt upgrade --apply` 前后各做一次 probe，打印“新增/移除的子命令、菜单项、开关、控制方式变化” |
| 版本同仓 | 技能包在仓库 `skills/` 下，与代码同一个提交，同步演进；维护者修改启动器时顺手跑一次 `mqt selfcheck` |

## 验证

技能版本保存在各 `SKILL.md` 的 `metadata.version`，与 `openclaw`、`hermes` 配置一起保留为单行 JSON。应用发布版本取自仓库根目录 `release_version.json`。

```bash
python skills/miniqmt-toolkit/scripts/mqt.py selfcheck          # 技能文档与当前代码是否一致
python -m unittest discover -s skills/miniqmt-toolkit/tests -v   # 工具箱单元测试（任意系统）
python skills/miniqmt-toolkit/scripts/mqt.py sandbox --with-xqm  # 非 Windows 沙盒冒烟（需已装依赖）
```
