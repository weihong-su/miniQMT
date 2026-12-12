---
name: miniqmt-run-control
description: 用 miniqmt.bat 菜单或等价 CLI 启停 miniQMT：模拟/实盘、指定账号、优雅/强制停止、状态与日志、全局自动操作总开关，含实盘门禁。
metadata: {"version":"1.0.0","openclaw":{"emoji":"▶️","requires":{"anyBins":["python","python3","py"]}},"hermes":{"tags":["miniqmt","launcher","miniqmt.bat","start","stop","simulation"],"category":"finance","related_skills":["miniqmt-web-gateway","miniqmt-unattended-ops"]}}
---

# miniQMT 启停与运行控制

## 何时使用

- 阶段 3（模拟跑通）与阶段 7（切实盘）。
- 用户要“启动 / 停止 / 重启 / 看状态 / 看日志 / 打开或关闭自动交易”。

## 两种操作方式

| 方式 | 适合谁 | 说明 |
|---|---|---|
| `miniqmt.bat` 交互菜单 | 用户本人 | 双击打开，中文菜单；智能体负责告诉用户按哪个键 |
| `python scripts/_launcher.py <子命令>` | 智能体 | 与菜单同一套后端，非交互、可脚本化；由 `mqt launcher` 透传时自动选对 Python 并做安全拦截 |

**菜单按键与子命令会随版本变化**。每次会话先执行 `python skills/miniqmt-toolkit/scripts/mqt.py probe`，
它会打印当前版本的“launcher 子命令”和“miniqmt.bat 菜单按键”两张清单；以它为准。下表是 v3.9.x 的对照，供理解用：

| 菜单 | 等价命令（在仓库根目录执行） | 说明 |
|---|---|---|
| 菜单 [5] | `python scripts/_launcher.py list` | 账号与端口 |
| 菜单 [6] | `python scripts/_launcher.py status` | 进程状态（pid.txt + 端口兜底） |
| 菜单 [8] | `python scripts/_launcher.py start --simulation` | 全部账号模拟启动 |
| 菜单 [7] | `python scripts/_launcher.py start` | 全部账号**实盘**启动 ⚠ |
| 菜单 [9] | `python scripts/_launcher.py start --accounts A,B [--simulation]` | 指定账号 |
| 菜单 [a] | `python scripts/_launcher.py stop --timeout 30` | 优雅停止（写 `data_<账号>/stop_signal`，超时才强杀） |
| 菜单 [b] | `python scripts/_launcher.py stop --accounts A` | 停指定账号 |
| 菜单 [c] | `python scripts/_launcher.py stop --force` 再 `python scripts/_launcher.py xqm-stop` | 紧急强制停止全部（含网关） |

> 启动时菜单会再问 web1.0 / web2.0；CLI 的 `start` 只启动主程序与 web1.0。要 web2.0 时先
> `python scripts/_launcher.py xqm-start` 再 `start`，详见 `miniqmt-web-gateway`。

推荐智能体统一用 `mqt launcher`（自动解析项目 Python，非 Windows 时拒绝执行启停，**未带 `--simulation` 的 start 会被拦截**）：

```powershell
python skills/miniqmt-toolkit/scripts/mqt.py launcher status
python skills/miniqmt-toolkit/scripts/mqt.py launcher start --simulation
python skills/miniqmt-toolkit/scripts/mqt.py launcher stop --timeout 30
```

## 阶段 3：模拟跑通（门禁前必做）

1. `mqt doctor` 无 FAIL。
2. `python skills/miniqmt-toolkit/scripts/mqt.py launcher start --simulation` —— 每个账号会弹出一个新控制台窗口。
3. 等 20–40 秒后：`python skills/miniqmt-toolkit/scripts/mqt.py health`（检查进程、`/api/connection/status`、`/api/status`）。
4. 请用户打开 `http://127.0.0.1:5000`（多账号为 5001、5002…；以 `mqt web status` 输出为准）。
   设置了 `QMT_API_TOKEN` 时页面会要求输入 Token，请用户自己打开 `.env` 复制，智能体不在聊天中回显。
5. 带用户认识页面：顶部控制条（模拟/实盘、全局自动操作总开关、自动止盈止损开关）、持仓表、委托与成交、网格。
6. 停止：`mqt launcher stop`，确认控制台窗口自行关闭（优雅退出）。
7. 记录：`python skills/miniqmt-toolkit/scripts/mqt.py state step sim_run done`

## 三级开关（必须讲清楚）

| 开关 | 作用 | 持久化 | 怎么改 |
|---|---|---|---|
| `ENABLE_SIMULATION_MODE` | 模拟/实盘 | 由启动方式决定：`start --simulation` 注入 true，`start` 注入 false | 重新以对应模式启动 |
| `ENABLE_AUTO_OPERATION` 全局自动操作总开关 | 关闭时**所有自动策略不产生新委托** | **不持久化，每次重启后为关** | web1.0 顶部开关，或 `mqt autoop on --yes` |
| `ENABLE_AUTO_TRADING` 自动止盈止损 | 非网格策略是否执行信号 | 持久化到数据库 | web1.0 开关 |
| 网格会话自动/暂停 | 单个网格是否发单 | 持久化 | web1.0 网格详情 |

关闭总开关后，普通卖出和网格买卖会停止自动重挂及后续提交重试，旧单回报和对账仍会继续。已送达券商的委托可能继续成交。按账号、证券和委托号核对终态，不能仅凭总开关已关就认定委托已撤。行情明确不可交易或健康策略拒绝时，重挂也会停止。

> 无人值守的关键事实：**进程每次重启后总开关都是关的**。日终重启 + 早上守护拉起后，需要有人（或经授权的智能体）
> 重新打开总开关，系统才会自动交易。见 `miniqmt-unattended-ops`。

```powershell
python skills/miniqmt-toolkit/scripts/mqt.py autoop status
python skills/miniqmt-toolkit/scripts/mqt.py autoop on --yes      # 模拟模式可直接打开；实盘需 live_confirmed
python skills/miniqmt-toolkit/scripts/mqt.py autoop off
```

## 阶段 7：切换实盘（必须逐条确认）

向用户逐条确认并得到明确“同意”后才执行：

1. 已在模拟模式完整观察过至少一个交易日，理解每条策略会做什么。
2. 股票池、单笔金额 `POSITION_UNIT`、单股上限 `MAX_POSITION_VALUE` 符合预期（`config.py` 或 web1.0 配置页）。
3. 知道紧急停止方法：菜单 [c]，或 `python skills/miniqmt-toolkit/scripts/mqt.py watchdog stop-all`。
4. 若用 RPC 通道，明确是否允许下单（`QMT_RPC_ALLOW_ORDER`）。

然后：

```powershell
python skills/miniqmt-toolkit/scripts/mqt.py state set live_confirmed true --yes   # 记录授权时间
python skills/miniqmt-toolkit/scripts/mqt.py launcher stop
python skills/miniqmt-toolkit/scripts/mqt.py launcher --live-ok start              # 实盘启动
python skills/miniqmt-toolkit/scripts/mqt.py health
python skills/miniqmt-toolkit/scripts/mqt.py autoop on --yes                       # 用户确认后再打开总开关
```

## 日志

| 文件 | 内容 |
|---|---|
| `logs/account_<账号>.log` | 每个账号主程序日志（启动器启动时） |
| `logs/qmt_trading.log` | 直接 `python main.py` 启动时的主日志 |
| `logs/xqm_manager.log` | xtquant_manager 网关 |
| `logs/miniqmt_autobuy.log` | 自动买入服务 |

```powershell
Get-Content logs\account_<账号>.log -Wait -Tail 50 -Encoding UTF8
Select-String -Path logs\account_*.log -Pattern '\[E\]' | Select-Object -Last 20      # 只看错误
```

日志格式 `时间 [级别] miniQMT.<模块别名> - 消息`，别名对照见 `docs/site/miniqmt/unattended.md`。

## 常见问题

| 现象 | 处理 |
|---|---|
| status 显示“PID失效” | 进程已退出但 pid.txt 残留；`stop` 会自动清理，再重新 start |
| 端口被占用启动失败 | 已有实例在跑或其他程序占用；`mqt health` 看是谁；或在 `.env` 改 `WEB_SERVER_PORT` |
| 页面 401 | 设置了 `QMT_API_TOKEN`；在登录框输入 Token |
| 优雅停止超时被强杀 | 通常是 QMT 调用卡住；查看日志中的 `[TIMEOUT_LEAK]`，检查客户端状态 |
| 菜单乱码 | 用 `miniqmt.bat` 启动（自动 chcp 65001） |
