---
name: miniqmt-broker-qmt
description: 指导安装券商 QMT 客户端、极简模式登录、定位 userdata_mini、生成 account_config.json，并只读验证 xtquant/xtdata/xttrader 连接。
metadata: {"version":"1.0.0","openclaw":{"emoji":"🏦","requires":{"anyBins":["python","python3","py"]}},"hermes":{"tags":["miniqmt","qmt","xtquant","xtdata","xttrader","broker"],"category":"finance","related_skills":["miniqmt-env-setup","miniqmt-run-control","miniqmt-trade-channel"]}}
---

# 券商 QMT 客户端与 xtquant

## 何时使用

- 阶段 2：环境装好后，第一次对接券商。
- `mqt doctor` 报 `account_config` / `xtquant` / `qmt.client` 问题；启动后 `/api/connection/status` 显示未连接。

## 概念速讲（讲给新手听）

| 名词 | 是什么 |
|---|---|
| QMT（迅投） | 券商提供的量化交易客户端。完整版俗称“大QMT”，带内置 Python 策略编辑器 |
| 极简模式 / miniQMT | 客户端登录时勾选的模式，**只开放行情和交易接口给外部 Python**，miniQMT 就是靠它工作 |
| xtquant | 迅投官方 Python SDK：`xtdata` 读行情，`xttrader` 下单查持仓。**仓库已自带** `xtquant/`（Windows cp36–cp311 二进制） |
| userdata_mini | 客户端安装目录下的数据目录，`account_config.json` 的 `qmt_path` 必须指向它 |

## 用户必须亲自完成的事（智能体只指引、不代办）

1. 向券商**申请开通 QMT / miniQMT 量化交易权限**（各券商门槛与流程不同，通常需要联系客户经理）。
2. 从**券商官方渠道**下载 QMT 客户端并安装（不要用第三方来源的安装包）。
3. 打开客户端，**勾选“极简模式”（部分券商称“独立交易”/“miniQMT”）后用资金账号登录**；验证码、二次认证由用户本人输入。
4. 告诉智能体：资金账号（用于写配置，不要在公开场合发送）和客户端安装位置（不确定也没关系，下面可自动查找）。

## 智能体执行步骤

### 1. 确认客户端在运行

```powershell
python skills/miniqmt-toolkit/scripts/mqt.py doctor     # 看 qmt.client 一项（进程名启发式：XtMiniQmt.exe / XtItClient.exe）
```

未检测到时，请用户截图任务栏/登录窗口确认已登录。进程名因券商而异，WARN 不一定代表没运行。

### 2. 定位 userdata_mini

```powershell
powershell -ExecutionPolicy Bypass -File skills/miniqmt-broker-qmt/scripts/find_userdata_mini.ps1
```

脚本先检查 `_launcher.py` 中的 `QMT_PATH_CANDIDATES`（`mqt probe --json` 可见当前列表），再在各磁盘浅层搜索名为
`userdata_mini` 的目录，并按最近修改时间排序。多个结果时让用户确认是哪一家券商的客户端。

### 3. 写入账号配置

```powershell
python skills/miniqmt-toolkit/scripts/mqt.py account add --id <资金账号> --qmt-path "C:/某券商QMT/userdata_mini"
python skills/miniqmt-toolkit/scripts/mqt.py account add --id <第二个账号> --qmt-path "D:/另一个QMT/userdata_mini"   # 多账号可重复
python scripts/_launcher.py check-config
```

- 单账号写成顶层格式；添加第二个账号时 `mqt` 自动转换为 `accounts` 列表格式（顶层保留第一个账号以兼容旧逻辑）。
- 多账号时每个账号需要**各自独立的 QMT 客户端安装目录**并分别登录；Web 端口按列表顺序从 `WEB_SERVER_PORT` 递增。
- 模板参考：`skills/miniqmt-broker-qmt/templates/` 下的单账号/多账号示例。
- 也可以让用户运行 `miniqmt.bat` → [1] → [0] 首次部署向导交互式填写。

### 4. 只读连通性验证（绝不下单）

```powershell
.venv\Scripts\python.exe qmt-trader/probe_qmt_xttrader.py                 # 读取 account_config.json
.venv\Scripts\python.exe qmt-trader/probe_qmt_xttrader.py --path "C:/某券商QMT/userdata_mini" --account <资金账号>
```

探针会依次验证 `import xtquant.xttrader`、`XtQuantTrader.start/connect`、订阅账号、查询资产/持仓，全程只读。
`mqt probe` 的 `qmt_probes` 字段会列出当前仓库里所有可用的 `probe_*.py`，以实际存在的为准。

行情快速自测：

```powershell
.venv\Scripts\python.exe -c "from xtquant import xtdata; print(xtdata.get_full_tick(['000001.SZ','600036.SH']))"
```

返回带 `lastPrice` 的字典即行情正常；交易时段外也会返回最近一次快照。

### 5. 门禁

- `mqt doctor`：`account_config`、`xtquant` 为 PASS。
- 只读探针 connect 返回 0 且能查询到资产。
- 记录：`python skills/miniqmt-toolkit/scripts/mqt.py state step broker done`

## 故障对照

| 现象 | 可能原因与处理 |
|---|---|
| connect 返回非 0 | 客户端未登录 / 未勾选极简模式 / `qmt_path` 指错（必须是 userdata_mini）/ 同一客户端被另一个 Python 进程占用 |
| `ImportError ... datacenter` 或 DLL 加载失败 | Python 版本不在 cp36–cp311；或 `xtquant/` 目录被杀毒软件删了文件 → `git status xtquant` 检查并 `git checkout -- xtquant` 恢复 |
| 能连上但查询资产失败/订阅失败 | 券商未开通 xttrader 交易权限，或权限被收紧 → 见技能 `miniqmt-trade-channel` 改用大QMT IPC/RPC 通道 |
| 行情为空 | 客户端未下载行情数据或在夜间维护时段；等客户端行情正常后重试 |
| 券商 xtquant 版本与仓库自带版本不匹配 | 先确认客户端已更新到最新；仍不行时，客户端安装目录（如 `bin.x64\Lib\site-packages\xtquant`）里通常有配套版本，可在**虚拟环境**里 `uv pip install` 券商提供的 whl，不要覆盖仓库 `xtquant/` 目录 |

## 无人值守相关提醒

- QMT 客户端需要**一直登录**；很多券商夜间会断开或要求每日重新登录。是否支持“记住密码/自动登录”取决于券商，
  请用户在客户端设置里查找。无法自动登录的券商，只能每天开盘前人工登录一次（`miniqmt-unattended-ops` 会把这一步列进日常清单）。
- miniQMT 每日 09:25 会自动重新初始化 xtquant 连接（`ENABLE_PREMARKET_XTQUANT_REINIT`），客户端只要在此之前登录好即可。
