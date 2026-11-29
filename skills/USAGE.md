# miniQMT 智能体技能包 · 使用说明

本说明写给两类读者：**使用者**（想让 OpenClaw / Hermes 帮自己搭建 miniQMT 的新手）和 **维护者**（维护 miniQMT 项目的开发者）。

---

## 一、使用者：5 步让智能体帮你跑起来

### 1. 准备

- 一台 Windows 10/11 电脑（建议能长期开机）。
- 一个支持 QMT 的券商账户，并**已向券商申请开通 QMT/miniQMT 量化权限**（这一步只能你本人办理）。
- 一个已安装好的智能体：OpenClaw 或 Hermes Agent，并允许它在这台电脑上执行命令。

### 2. 把技能交给智能体

**方式 A（推荐）：先克隆仓库，再加载技能**

```powershell
winget install --id Git.Git -e
git clone https://github.com/weihong-su/miniQMT C:\github-repo\miniQMT
```

- OpenClaw：
  ```powershell
  New-Item -ItemType Junction -Path "$HOME\.openclaw\workspace\skills\miniqmt" -Target "C:\github-repo\miniQMT\skills"
  ```
- Hermes Agent：`hermes skills tap add weihong-su/miniQMT`，或在 `~/.hermes/config.yaml` 的 `skills.external_dirs` 中加入 `C:\github-repo\miniQMT\skills`。

**方式 B：直接把仓库地址告诉智能体**，让它使用 `miniqmt-env-setup` 技能自己克隆。

### 3. 对智能体说

> 我是新手，请用 miniqmt-onboarding 技能帮我从零搭建 miniQMT 无人值守系统。我的券商是 XX，已经开通了 QMT 权限。

智能体会按“环境 → 券商客户端 → 模拟运行 → Web → （通道）→ 无人值守 → （实盘）→ 交付”的顺序推进，
每一步做完会做门禁检查并记录进度。中途离开也没关系，下次说“继续搭建 miniQMT”即可从断点继续。

### 4. 你需要亲自做的事

| 时机 | 你要做什么 |
|---|---|
| 阶段 2 | 安装券商 QMT 客户端，勾选“极简模式”登录；把资金账号告诉智能体 |
| 阶段 3 | 在浏览器打开 `http://127.0.0.1:5000`，看看界面；需要 Token 时自己打开 `.env` 复制 |
| 阶段 6 | 同意（或拒绝）电源、自动登录、计划任务等系统设置 |
| 阶段 7 | **明确告诉智能体是否切实盘**；不说“同意”，智能体不会切实盘、不会打开自动交易总开关 |
| 每个交易日 | QMT 客户端保持登录；按你选择的方式确认“全局自动操作总开关”已打开 |

### 5. 日常常用口令（对智能体说）

- “检查一下 miniQMT 状态” → `mqt health` + `mqt autoop status` + 最近错误日志
- “停掉 miniQMT” / “紧急停止” → `mqt autoop off` + `mqt watchdog stop-all`
- “升级 miniQMT 到最新版” → 收盘后执行 `miniqmt-change-upgrade` 流程
- “我想用手机看持仓” → `miniqmt-web-gateway` 的 web2.0 + 局域网访问
- “券商不让 miniQMT 下单了” → `miniqmt-trade-channel` 改用大QMT IPC/RPC

你也可以自己用菜单：双击仓库里的 `miniqmt.bat`。

---

## 二、技能清单

| 技能 | 一句话 |
|---|---|
| `miniqmt-onboarding` | 总入口：0→1 路线图、门禁、进度 |
| `miniqmt-env-setup` | git / uv / Python 3.9 / 依赖 / launcher.ini（含 `scripts/bootstrap.ps1`） |
| `miniqmt-broker-qmt` | 券商客户端、极简模式、userdata_mini、account_config、xtquant 只读验证（含 `scripts/find_userdata_mini.ps1`） |
| `miniqmt-run-control` | 菜单 ↔ CLI 对照、模拟/实盘、启停、日志、总开关 |
| `miniqmt-web-gateway` | web1.0 / web2.0 / xtquant_manager 网关 / 中间层切换 / 远程访问 |
| `miniqmt-trade-channel` | 直连 / XQM / 文件 IPC / RPC 切换与大QMT 端部署 |
| `miniqmt-unattended-ops` | 守护、计划任务、日终重启、巡检、数据维护、主机加固 |
| `miniqmt-change-upgrade` | 升级、回滚、配置变更、回归测试、故障对照、紧急停止 |
| `miniqmt-toolkit` | `mqt.py` 命令参考、沙盒、单元测试 |

---

## 三、维护者：让技能包跟随项目演进

1. **改了启动器 / 配置开关 / .env 示例之后**：
   ```bash
   python skills/miniqmt-toolkit/scripts/mqt.py selfcheck
   python -m unittest discover -s skills/miniqmt-toolkit/tests -v
   ```
   selfcheck 会指出哪些 SKILL.md 引用了已不存在的子命令、菜单按键、开关或文件。
2. **大多数演进无需改技能**：子命令、菜单、开关来源、端口、Python 版本范围、依赖清单都是运行时解析的。
   只有“概念变化”（例如新增第五种交易通道、web2.0 改为可写）才需要更新对应 SKILL.md 的说明文字。
3. **建议在 CI 中加入**（可选）：
   ```yaml
   - run: python skills/miniqmt-toolkit/scripts/mqt.py selfcheck
   - run: python -m unittest discover -s skills/miniqmt-toolkit/tests
   ```
4. **新增技能规范**：目录名与 frontmatter `name` 一致；`description` ≤160 字符；`metadata` 为单行 JSON，
   同时包含 `openclaw` 与 `hermes` 两个键；所有命令以仓库根目录为工作目录；涉及交易行为的动作必须有显式确认参数。
5. **沙盒冒烟**（Linux/macOS 开发机）：
   ```bash
   python skills/miniqmt-toolkit/scripts/mqt.py sandbox --python <装好依赖的 py3.9> --with-xqm
   python skills/miniqmt-toolkit/scripts/mqt.py sandbox --python <装好依赖的 py3.9> --embedded-xqm
   ```
