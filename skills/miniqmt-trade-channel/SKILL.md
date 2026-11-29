---
name: miniqmt-trade-channel
description: 在 xttrader 直连、XtQuantManager、大QMT 文件 IPC、大QMT RPC 四种交易通道间安全切换，并部署大QMT 端 IPC 执行脚本与心跳核对。
version: 1.0.0
metadata: {"openclaw":{"emoji":"🔀","requires":{"anyBins":["python","python3","py"]}},"hermes":{"tags":["miniqmt","xttrader","ipc","rpc","redis","bigqmt"],"category":"finance","related_skills":["miniqmt-broker-qmt","miniqmt-web-gateway","miniqmt-run-control"]}}
---

# 交易通道切换与大QMT IPC/RPC 部署

## 何时使用

- 券商收紧了 miniQMT 的 xttrader 权限（只读探针能连行情但查资产/下单失败）。
- 用户想用“大QMT 内置 Python”代为下单（文件 IPC 或 Redis RPC）。
- 用户要启用 / 关闭 XtQuantManager 中间层（细节见 `miniqmt-web-gateway`）。

## 四种通道

| 通道 | `mqt channel set` 目标 | 开关 | 适用 |
|---|---|---|---|
| xttrader 直连（默认） | `direct` | 三个开关全关 | 券商开通了 miniQMT 交易权限 |
| XtQuantManager 中间层 | `xqm` | `ENABLE_XTQUANT_MANAGER`（当前为 config.py 源码常量） | 多账号统一接入、机器分离 |
| 大QMT 文件 IPC | `ipc` | `ENABLE_QMT_IPC_FALLBACK`（.env） | xttrader 受限；中低频（下单 1–2 秒） |
| 大QMT RPC | `rpc` | `ENABLE_QMT_RPC_FALLBACK`（.env），下单另需 `QMT_RPC_ALLOW_ORDER` | xttrader 受限；毫秒级、可跨机，需 Redis/Memurai |

三个可选后端**互斥**，同时开启会让主程序启动时报错。用户也可在菜单 [p]（XtTrader 通道总控）、菜单 [o]（IPC 配置）里交互切换；
这几项只有菜单入口、没有 CLI 子命令，智能体请用 `mqt channel` / `mqt env` 完成同样的事。

```powershell
python skills/miniqmt-toolkit/scripts/mqt.py channel status          # 当前通道、每个开关由 .env 还是源码控制
python skills/miniqmt-toolkit/scripts/mqt.py channel set ipc         # 预览将修改什么
python skills/miniqmt-toolkit/scripts/mqt.py channel set ipc --apply # 用户同意后执行（自动关闭其余两个）
```

切换后都要：停止 → **模拟模式**启动 → `mqt health` 核对 → 再按用户意愿恢复实盘。

## 文件 IPC 部署（“在大QMT里运行 IPC 代码”）

前提：用户有**完整版大QMT**并能登录交易，策略编辑器可用。

1. **策略端（miniQMT）**：
   ```powershell
   python skills/miniqmt-toolkit/scripts/mqt.py channel set ipc --apply
   python skills/miniqmt-toolkit/scripts/mqt.py env set QMT_IPC_ROOT C:\QuantIPC
   python skills/miniqmt-toolkit/scripts/mqt.py env set QMT_IPC_SECRET --generate      # 可选，跨机共享目录时强烈建议
   ```
2. **大QMT 端（用户在客户端里操作，智能体逐步指引）**：
   - 把 `qmt-trader/QMT_trade_executor.py` 复制到大QMT 策略目录（如 `user_define/`）。
   - QMT → 策略交易 → Python 策略 → 新建「**模型交易**」→ 选择该脚本 → 实盘运行。
   - **不要**勾选“启动本地 python”（否则拿不到 QMT 注入的交易接口）。
   - IPC 目录非默认时，修改脚本顶部 `IPC_ROOT`，并保证两端一致；设置了密钥时两端也必须一致。
3. **核对**（miniQMT 以模拟模式启动后）：
   ```powershell
   Get-Item C:\QuantIPC\*\status\heartbeat.json | Select-Object FullName, LastWriteTime   # 应每 ~2 秒刷新
   Get-Content C:\QuantIPC\<账号>\status\producer.json -Encoding UTF8
   python skills/miniqmt-toolkit/scripts/mqt.py health                                    # 看 connection.ipc.ready
   ```
   `ipc.ready=true` 表示链路就绪；午休/收盘时 `trading_ready=false` 属正常。大QMT 端日志在 `C:\QuantIPC\qmt_log\`。
4. 多账号拓扑、目录结构、快照口径：`qmt-trader/部署手册.md` 与 `docs/site/miniqmt/qmt-ipc-fallback.md`。
5. 更新代码后重启对应进程，并核对启动日志里的 `code_id`；**不要用手写 IPC 订单验证安装**。

## RPC 部署（Redis / Memurai）

1. 用户安装 Memurai（Windows 版 Redis）并设置密码；验证 `memurai-cli -a <密码> ping` 返回 PONG。
2. 策略端：
   ```powershell
   python skills/miniqmt-toolkit/scripts/mqt.py channel set rpc --apply
   python skills/miniqmt-toolkit/scripts/mqt.py env set QMT_RPC_REDIS_HOST 127.0.0.1
   python skills/miniqmt-toolkit/scripts/mqt.py env set QMT_RPC_REDIS_PASSWORD <用户提供>
   ```
   默认 `QMT_RPC_ALLOW_ORDER=false`（只读联调）。依赖 `redis` 包已在 requirements 中（`mqt doctor` 的 `deps.rpc`）。
3. 大QMT 端服务脚本配置见 `docs/site/miniqmt/qmt-rpc-redis-setup.md` 第 5 步；只读链路验证通过后，
   **两端同时**开启下单：`mqt env set QMT_RPC_ALLOW_ORDER true --yes`（需用户明确同意），并同步修改大QMT 端
   `rpc_allow_order_methods`。

## 恢复默认

```powershell
python skills/miniqmt-toolkit/scripts/mqt.py channel set direct --apply      # 若 xqm 为源码常量，还需 --allow-source-edit
```

## 门禁

- `mqt channel status` 退出码 0（无冲突）。
- IPC：心跳在线、`ipc.ready=true`；RPC：只读查询资产成功。
- 记录：`python skills/miniqmt-toolkit/scripts/mqt.py state step channel done`
