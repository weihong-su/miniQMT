# miniQMT 故障现象对照表

先跑 `python skills/miniqmt-toolkit/scripts/mqt.py doctor --sort` 与 `python skills/miniqmt-toolkit/scripts/mqt.py health`，
再按现象查表。项目自身的 FAQ 见 `docs/site/miniqmt/faq.md`。

| 现象 | 先看 | 常见原因 | 处理 |
|---|---|---|---|
| 双击 miniqmt.bat 提示找不到 Python | `mqt python --list` | 未建虚拟环境 / launcher.ini 指向错误 | 技能 `miniqmt-env-setup`；或设置 `MINIQMT_PYTHON_EXE` |
| 菜单 [2] 安装依赖失败 “No module named pip” | — | uv 虚拟环境不带 pip | 用 `mqt deps` |
| 启动后窗口一闪而过 | `logs/account_<账号>.log` 尾部 | 依赖缺失、配置 JSON 错误、通道开关冲突 | `mqt doctor`；`mqt channel status` |
| `/api/connection/status` connected=false | QMT 客户端 | 未登录/非极简模式/夜间断开 | 重新登录客户端；09:25 盘前会自动重连 |
| 系统在跑但不下单 | `mqt autoop status` | 全局自动操作总开关为关（重启后默认关）/ 自动止盈止损关 / 网格暂停 / 非交易时间 / 行情健康门禁拦截 | 逐项检查；`/api/market/health` 看行情评分 |
| 撤单或废单后没有重挂 | 按账号、证券及原委托号查终态和剩余数量 | 总开关已关、行情 `_tradable=false`、健康策略拒绝、网格会话暂停或重挂次数用尽 | 核对 `[REORDER]` 或 `[网格]` 日志和券商回报，确认无在途委托，勿凭同股回报或原信号价直接补单 |
| 持仓数据不更新 | `/api/status` 的 `dataStatus` | QMT 查询超时；`[TIMEOUT_LEAK]` 增长 | 检查客户端；必要时重启客户端与 miniQMT |
| web1.0 401 | — | 设置了 `QMT_API_TOKEN` | 登录框输入 Token（在 `.env` 中） |
| web2.0 无数据 | `xqm-status` | 网关未运行 / 未填 Token / 主程序未运行 | 技能 `miniqmt-web-gateway` |
| 端口冲突 | `netstat -ano | findstr :5000` | 旧进程残留或其他软件 | `mqt launcher stop --force`；或改端口 |
| 优雅停止总是超时 | 日志末尾 | QMT 回调阻塞 | 属已知风险，launcher 会强杀；关注是否频繁 |
| 交割单菜单 [r][s][t] 拒绝执行 | — | 有账号在运行（停机守卫） | 先停机，再执行，且须先 dry-run |
| 计划任务没拉起 | AGENT_HOME `tasks\*.log`、`watchdog.log` | 未登录桌面 / watchdog.enabled=false / 不在窗口 / 冷却中 | `mqt state show`；`mqt watchdog run --dry-run --force` |
| IPC 心跳离线 | `C:\QuantIPC\<账号>\status\heartbeat.json` 时间 | 大QMT 模型交易未运行 / 路径不一致 | 技能 `miniqmt-trade-channel` |
| 升级后菜单项变了 | `mqt probe` | 项目演进 | 以 probe 为准；`mqt selfcheck` 记录漂移 |

## 紧急停止

```powershell
python skills/miniqmt-toolkit/scripts/mqt.py autoop off                 # 先关总开关（进程仍在，可继续监控）
python skills/miniqmt-toolkit/scripts/mqt.py watchdog stop-all          # 优雅停止全部
python skills/miniqmt-toolkit/scripts/mqt.py launcher stop --force      # 仍不退出时强制
python skills/miniqmt-toolkit/scripts/mqt.py state set watchdog.enabled false   # 防止守护再拉起
```

已报未成交的委托不会因为停止 miniQMT 自动撤销，需要用户在券商客户端里确认并处理。
