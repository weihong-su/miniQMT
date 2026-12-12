# 撤单匹配修复与 Web 推送优化验收报告

2026 年 12 月 12 日，基于 `f896a3f6` 工作区，在 Windows、Python 3.9.23 隔离模拟环境完成验证。全部 40 个集成分组通过，含 `fast` 共执行 4,521 次，覆盖 2,975 个唯一用例。失败、错误、跳过、加载失败均为 0。

## 撤单匹配的测试驱动修复

先在 `test/test_trader_callback.py:549` 增加 3 条测试，逐步复现回调、迟到回报和查询结果错误匹配，再修改 `position_manager.py`。修改前 3 条测试均失败，修改后全部通过。

| 输入 | 修改前复现 | 修改后验证 |
|---|---|---|
| 同股其他委托的部撤或已撤回报 | 触发原委托的重挂线程 | 保留原委托和累计成交量。缺号、空号、同号异股也不得触发重挂 |
| 旧委托回报晚于新委托的撤单请求 | 将旧回报认作当前委托已撤 | 忽略旧回报。当前委托 1,000 股、已成交 200 股时只重挂 800 股，重复回报不再重挂 |
| 单笔查询返回其他委托的已撤状态和成交量 | 错误扣除 300 股后尝试重挂 700 股 | 返回未知状态，保留跟踪，不更新原委托成交量 |

`position_manager.py:5640` 校验非空委托号，并拒绝明确冲突的证券代码。`position_manager.py:5811` 移除只按证券查找待撤单的兜底。缺号回报留给原有状态查询确认。`position_manager.py:6192` 在使用单笔查询返回的状态和数量前核对返回身份。保留数字与字符串委托号兼容、证券后缀归一化及原有余量计算。

## Web 推送优化

本次先优化独立于交易调度的 SSE 发送逻辑。`test/test_web_api_complete.py:470` 新增虚拟时钟测试，修改前期望第 5 秒收到空闲心跳，实际第 1 秒就收到重复帧。修改后覆盖首帧、空闲心跳、账户和开关变化、持仓版本上升及回退。

`web_server.py:1868` 仅比较账户、监控状态和持仓版本，发出消息时再写发送时间和本次变化标记。保留账户时间戳、每秒检查和消息结构，使用单调时钟判断心跳间隔。原有 5 秒间隔集中到 `config.py:782`。未改变策略、交易线程、委托调度和前端重连阈值。

对修改前后的 SSE 生成器输入相同的账户快照和固定持仓版本，虚拟时钟从第 0 秒走到第 60 秒，含首尾。每个保留时点的消息字段和值均与原结果一致。

| 输入场景 | 原发送帧数 | 优化后帧数 | 最大间隔 |
|---|---:|---:|---:|
| 业务数据不变 | 61 | 13 | 5 秒 |
| 账户快照时间戳每 5 秒变化 | 61 | 13 | 5 秒 |
| 账户快照时间戳每秒变化 | 61 | 61 | 1 秒 |

空闲场景推送帧数减少 78.7%。该指标只反映模拟回放的发送次数，未测量生产环境 CPU、网络带宽或券商延迟。

## 回归证据

主回归于北京时间 21:18:31 启动，21:34:24 生成分组报告。隔离运行器耗时约 954 秒，回归器累计用例耗时约 941 秒。运行器使用临时源码副本、虚拟账号及模拟模式，禁用真实通道配置及外部网络连接。未发送真实交易委托。

| 范围 | 模块 | 执行结果 | 统计说明 |
|---|---:|---:|---|
| 撤单、回调、拒单专项 | 3 | 136/136 | 已包含在集成覆盖中 |
| Web API 与数据刷新专项 | 2 | 92/92 | 82 项 Web API 已包含在集成覆盖中，10 项数据刷新在分组外 |
| 完整集成回归含 fast | 197 次模块执行 | 4,521/4,521 | 40 组，100% 通过 |
| 完整集成回归去重 | 136 | 2,975/2,975 | 按测试身份去重 |
| 分组外网关专项 | 7 | 140/140 | 单独核对配置模块集合 |
| 合并唯一覆盖 | 144 | 3,125/3,125 | 集成去重 2,975 项，加上网关 140 项和数据刷新 10 项 |

已逐组核对配置与报告一致。新增 4 条测试各在所属组和 `fast` 中执行一次，共增加 8 次执行。已核验修改的 5 个源码及测试文件的 SHA-256 与集成副本一致。`git diff --check` 通过。

### 复跑与本地证据

```powershell
$env:ENABLE_SIMULATION_MODE = 'true'
$env:MINIQMT_DISABLE_DOTENV = '1'
.\.venv\Scripts\python.exe -B -X utf8 test\run_ipc_audit.py --grouped-regression --output docs\reports\cancel_sse_rerun\integration
.\.venv\Scripts\python.exe -B -X utf8 test\run_ipc_audit.py --modules test_web_api_complete test_web_data_refresh --output docs\reports\cancel_sse_rerun\sse_green
.\.venv\Scripts\python.exe -B -X utf8 test\run_ipc_audit.py --modules test_xtquant_manager/test_manager_and_health test_xtquant_manager/test_phase1_foundation test_xtquant_manager/test_security test_xtquant_manager/test_server test_xtquant_manager/test_standalone test_xtquant_manager/test_standalone_config test_xtquant_manager/test_watchdog --output docs\reports\cancel_sse_rerun\gateway
```

本次运行产物保存在本机 `docs/reports/cancel_sse_20261212/`。`cancel_red_all/` 和 `sse_red/` 保存修改前的失败记录，`cancel_green/` 和 `sse_green/` 保存专项通过记录。`integration/grouped_report.json` 包含逐组用例身份，`integration/summary.json` 包含源码指纹，`gateway/summary.json` 包含网关专项结果。

本次修复的范围是撤单身份匹配。此前审查发现的自动重挂前总开关复核、报价可交易性复核仍待处理。上述回归结果仅覆盖已执行的场景。
