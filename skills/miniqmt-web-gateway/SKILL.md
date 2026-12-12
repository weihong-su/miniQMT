---
name: miniqmt-web-gateway
description: 运行与切换 miniQMT 的 web1.0 操作台和 web2.0 只读监控，构建 web2.0，配置 Token/局域网访问，启停 xtquant_manager 网关并切换中间层模式。
metadata: {"version":"1.0.0","openclaw":{"emoji":"🖥️","requires":{"anyBins":["python","python3","py"]}},"hermes":{"tags":["miniqmt","web1.0","web2.0","xtquant_manager","gateway","vue"],"category":"finance","related_skills":["miniqmt-run-control","miniqmt-trade-channel"]}}
---

# Web 界面与 xtquant_manager 网关

## 先分清三样东西

| 名称 | 是什么 | 端口 | 读/写 |
|---|---|---|---|
| **web1.0** | 每个账号进程自带的 Flask 操作台（`web_server.py` + `web1.0/`），随 `start` 自动启动 | `WEB_SERVER_PORT` 起，按账号递增，**只绑 127.0.0.1** | 读 + 写（下单、开关、网格、配置） |
| **web2.0** | Vue3 + PWA 前端（`web2.0/`），需 `npm run build` 生成 `web2.0/dist/`，由 xtquant_manager 托管 | `XQM_PORT`（默认 8888） | **只读监控**（源码层面只导出 GET） |
| **xtquant_manager（XQM）** | FastAPI 多账号网关（`python -m xtquant_manager`） | `XQM_PORT` | 托管 web2.0 + `/api/v1/*` 多账号 API |

XQM 有两种用法，切勿混淆：

- **A. 独立网关（web2.0 模式，推荐）**：`_launcher.py xqm-start` 单独起一个网关进程，主程序仍用 xttrader 直连。
  菜单启动时选 “2=web2.0” 就是这种：先起网关，再起主程序（主程序的 Flask 仍在本机端口启动，供网关反查运行时开关）。
- **B. 中间层（嵌入模式）**：`ENABLE_XTQUANT_MANAGER=True` 时，`main.py` 在自身进程内启动网关（绑定 127.0.0.1:XQM_PORT），
  并把**所有 xtquant 调用**改走 HTTP（`XtQuantClient` / `XtDataAdapter`）。用于多账号统一接入、分析机/交易机分离。
  已知差异：成交回调不触发（`register_trade_callback` 为 no-op），在途委托约 3 秒后由持仓轮询同步。

## web1.0

```powershell
python skills/miniqmt-toolkit/scripts/mqt.py web status          # 列出每个账号的 web1.0 地址与是否在线
```

- 地址 `http://127.0.0.1:<端口>`；设置 `QMT_API_TOKEN` 后所有 `/api/*`（含 GET、SSE）都要 `X-API-Token`，页面会弹登录框。
- 只允许本机访问。需要远程看盘请用 web2.0；需要远程操作，请用户通过远程桌面操作本机浏览器，**不要**把 Flask 端口映射到公网。
  若确需反向代理，必须同时设置强 Token 与 `WEB_PUBLIC_MODE=true`（Token 为空时 fail-closed）。

## web2.0 生产构建与验收

从仓库根目录执行。首次使用需安装 Node.js 和 npm。前端源码或根目录 `release_version.json` 变化时都要重新构建。仅构建时无需启动网关、账号进程或 QMT。

```powershell
python skills/miniqmt-toolkit/scripts/mqt.py web build
npm.cmd --prefix web2.0 test
```

`web build` 有锁文件时运行 `npm ci`，否则执行 `npm install`，随后运行 `npm run build`。依赖已经就绪时可以直接执行 `npm.cmd --prefix web2.0 run build`。任何一步失败都先排查，避免把上一次留下的 `dist` 当成本次产物。

1. 核对 `web2.0/dist/index.html` 的标题 `MiniQMT Web2 - <releaseVersion>` 与根目录版本文件一致。`web2.0/package.json` 记录前端包版本。
2. 检查首页引用的脚本、样式和图标，核对 `manifest.webmanifest`、`registerSW.js`、`sw.js` 和 Workbox 文件均在产物内。预缓存清单应覆盖当前资源，且同一 URL 只出现一次。
3. `web2.0/dist/` 由 Git 忽略。静态托管时发布该目录的完整内容。仓库自动部署时保留根目录 `vercel.json` 和 `release_version.json`，由构建环境生成产物。已部署时分别用新会话和已安装的 PWA 检查标题及资源更新。

## web2.0 网关启动与访问

1. 启动网关并启动主程序（等价于菜单启动时选 2）：
   ```powershell
   python scripts/_launcher.py xqm-start
   python skills/miniqmt-toolkit/scripts/mqt.py launcher start --simulation
   python scripts/_launcher.py xqm-status
   ```
2. 访问 `http://127.0.0.1:8888/`（端口以 `.env` 的 `XQM_PORT` 为准），API 文档 `http://127.0.0.1:8888/docs`。
   网关首次启动会由 `account_config.json` 自动生成 `xtquant_manager_config.json`（账号统一从 account_config 读取）。
3. 让菜单记住偏好：`python skills/miniqmt-toolkit/scripts/mqt.py web prefer 2`（写 `data/.web_mode`，菜单 [7][8][9] 默认用 web2.0）。

网关模式由轮询刷新数据。Flask 直连可使用同源 `/api/sse`，空闲时按 `WEB_SSE_HEARTBEAT_SECONDS` 发送心跳。排查数据停更时先确认连接模式、账号和最近更新时间。两种模式均只读，操作总开关或修改配置请使用本机 web1.0。

网关管理对照：菜单 [d] 启动 = `xqm-start`，菜单 [e] 停止 = `xqm-stop`，菜单 [f] 状态 = `xqm-status`，
菜单 [g] 打开 UI = `xqm-ui`，菜单 [h] 重启 = 先 `xqm-stop` 再 `xqm-start`，菜单 [i] 日志 = `xqm-log`。

## 局域网 / 手机访问 web2.0

1. 先设 Token（网关 Token 优先级：`XQM_API_TOKEN` > `QMT_API_TOKEN` > 配置文件 `api_token`）：
   ```powershell
   python skills/miniqmt-toolkit/scripts/mqt.py env set XQM_API_TOKEN --generate
   python skills/miniqmt-toolkit/scripts/mqt.py env set XQM_HOST 0.0.0.0
   python scripts/_launcher.py xqm-stop
   python scripts/_launcher.py xqm-start
   ```
   > 注意：`xtquant_manager_config.json` 一旦生成就不会被覆盖。若之前生成时绑定的是 127.0.0.1，`xqm-start` 会以命令行
   > `--host` 为准；必要时让用户确认后删除该文件让其重新生成。
2. Windows 防火墙需允许该端口的入站（请用户本人在“高级安全 Windows Defender 防火墙”中添加规则，或在管理员 PowerShell 执行
   `New-NetFirewallRule -DisplayName miniQMT-XQM -Direction Inbound -Protocol TCP -LocalPort 8888 -Action Allow -Profile Private`）。
3. 手机浏览器打开 `http://<电脑局域网IP>:8888/`，在 ⚙ 连接设置中选择“网关模式”并填入 Token。可“添加到主屏幕”成为 PWA。
4. 公网访问只推荐 Cloudflare Tunnel 等 HTTPS 隧道方案，详见 `web2.0/VERCEL_DEPLOY.md`，必须有强 Token。

## 切换 xtquant_manager 中间层（模式 B）

```powershell
python skills/miniqmt-toolkit/scripts/mqt.py channel status                   # 看当前通道与每个开关由谁控制
python skills/miniqmt-toolkit/scripts/mqt.py channel set xqm                  # 预览
python skills/miniqmt-toolkit/scripts/mqt.py channel set xqm --apply
python skills/miniqmt-toolkit/scripts/mqt.py launcher stop
python skills/miniqmt-toolkit/scripts/mqt.py launcher start --simulation
python skills/miniqmt-toolkit/scripts/mqt.py health --xqm
# 恢复直连：
python skills/miniqmt-toolkit/scripts/mqt.py channel set direct --apply
```

- `ENABLE_XTQUANT_MANAGER` 由环境变量控制。`mqt channel set xqm --apply` 更新 `.env`，重启后生效。若状态与预期不同，用 `mqt env list` 核对系统环境变量是否覆盖同名配置。
- 嵌入网关与独立网关**占用同一个 `XQM_PORT`**：开启中间层后不要再执行 `xqm-start`（菜单 [d]）。
- 三个可选后端（XQM / IPC / RPC）互斥，同时开启会导致主程序启动失败，`mqt channel set` 会自动关闭其余两个。

## 门禁

- web1.0：`mqt health` 返回 0。
- web2.0：`python scripts/_launcher.py xqm-status` 健康检查通过、根路径返回 web2.0 页面（未构建时返回诊断页）。
- 远程访问：`mqt doctor` 的 `security.xqm` 为 PASS。
- 记录：`python skills/miniqmt-toolkit/scripts/mqt.py state step web done`

## 常见问题

| 现象 | 处理 |
|---|---|
| 8888 被占用 | `xqm-status` 查看；旧网关先 `xqm-stop`；或 `.env` 改 `XQM_PORT=8890` |
| web2.0 根路径显示“未构建”诊断页 | 执行 `mqt web build` 后 `xqm-stop` + `xqm-start` |
| 网关能打开但没有数据 / 401 | 远程访问必须填 Token；`/api/v1/health` 免 Token 但只返回计数 |
| web2.0 顶栏开关显示“未知” | 网关反查不到该账号的 Flask（主程序未运行，或 Flask 端口不一致） |
| 想在 web2.0 下单/改配置 | web2.0 是只读监控端，写操作一律在本机 web1.0 完成 |
