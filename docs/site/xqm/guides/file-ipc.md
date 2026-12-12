# 通过 XtQuantManager 接入大 QMT 文件 IPC

客户端访问 HTTP 网关，网关按账号选择文件 IPC，大 QMT 模型交易脚本负责实际查询与交易。
可以在同一网关中同时注册 xttrader 和 IPC 账号；省略 backend 的旧账号继续使用 xttrader。

## 配置账号

在网关所在机器的 account_config.json 中配置模拟账号：

```json
{
  "accounts": [
    {
      "account_id": "SIM_ACCOUNT",
      "account_type": "STOCK",
      "backend": "ipc",
      "ipc_root": "C:/QuantIPC"
    }
  ]
}
```

IPC 账号不要求 qmt_path。根目录必须与生产端一致，实际共享目录为 C:/QuantIPC/SIM_ACCOUNT。
网关为不同账号传入各自目录，不会在请求时修改全局环境或配置。

## 启动顺序

1. 两端更新到同一份仓库代码；大 QMT 内加载更新后的 QMT_trade_executor.py，生产端诊断版本为 2026.12.12.1。
2. 网关配置建议使用 rate_limit=600；初次验证设置 enable_stop_profit=false，并通过 XQM_API_TOKEN 环境变量配置令牌。
3. 使用 `python -m xtquant_manager` 启动独立网关。也可在主程序内嵌启动，账号后端字段同样生效。
4. 网关会先创建账号 config.json；即使生产端尚未启动，也能据此发现账号。初次未连接不会被当作空仓。
5. 大 QMT 使用模型交易入口运行脚本；非默认目录需在生产端设置 QMT_IPC_ROOT。
6. 核对 /api/v1/accounts/SIM_ACCOUNT/status 中的 backend、connected、readiness 和 producer 版本，再进行模拟账号交易验证。

主程序访问网关时只开启 HTTP 选项：

```dotenv
ENABLE_XTQUANT_MANAGER=true
ENABLE_QMT_IPC_FALLBACK=false
ENABLE_QMT_RPC_FALLBACK=false
XTQUANT_MANAGER_URL=http://127.0.0.1:8888
```

客户端令牌优先级为 XTQUANT_MANAGER_TOKEN、XQM_API_TOKEN、QMT_API_TOKEN；与网关配置保持一致。
这两个进程的配置层次不同：主程序选择 HTTP，网关通过账号 backend 选择 IPC，不同时开启主程序的两个互斥开关。

## 数据与委托语义

- 连接检查使用心跳和有效账户快照，缺少基准股报价不会导致账号断连。
- 账户不可用返回明确错误；真实的新鲜空仓才返回空持仓。客户端保留上一份有效数据并阻止错误的清仓判断。
- 实时报价保留来源时间、_tradable 和拒绝原因；账户估值价格及盘后参考价不用于网关自动止盈止损。
- 下单返回稳定的 IPC 委托号，表示请求已发布；真实成交以分笔回报为准。柜台编号另在委托/成交查询中返回。
- 撤单返回 0 表示撤单指令已发布，最终已撤或部撤必须等待柜台确认。
- get_instrument_detail 可返回名称和涨跌停价；IPC 不提供原生历史行情与下载，HTTP 对应接口返回 501，主程序继续使用既有历史源。

## 稳定请求与恢复

更新后的 XtQuantClient 会为每次交易生成稳定 request_id；调用方也可显式传入自己的请求标识。
同账号同 request_id、同参数返回同一委托号，参数冲突返回 409。

```python
order_id = client.order_stock(
    stock_code="000001.SZ", order_type=23, order_volume=100,
    price_type=11, price=10.0, request_id="my-stable-request-id")
receipt = client.get_request("my-stable-request-id")
```

HTTP 只读查询为 GET /api/v1/accounts/{account_id}/requests/{request_id}。
提交阶段可能为 reserved、published、unknown，之后由柜台回报更新为 pending、partial 或终态。
响应丢失或结果未知时查询原请求；不要换一个新标识重发。未知买卖不会因冷却时间到期而自动释放保护。

请求台账默认保存在网关本机 data/xqm_requests，通过 config.XQM_REQUEST_DATA_DIR 调整。
台账应放本地磁盘；IPC 共享目录仍可使用已验证的共享路径。保留台账以及 pending/processing/done/done_archive/claims 中的防重证据。
已完成和归档委托重放不会再次执行。存在在途或未知请求时，账号不能切换到另一后端或根目录。

## 策略与退出

内嵌网关由 miniQMT 主程序负责策略，网关自身的自动止盈止损关闭，避免双引擎重复卖出。
独立网关可通过 enable_stop_profit 和相关参数启用自己的监控；这些启动参数会完整传入监控配置。
只让一个策略负责方为同一账号执行自动交易。

注销、重注册或停止服务会停止旧 IPC 轮询；HTTP 客户端关闭时停止回报投递，再释放连接池。
客户端按真实委托号和成交编号投递回报，上层交易流水继续以真实成交身份防止重复记账。

## 隔离验证

```powershell
.\.venv\Scripts\python.exe test\run_ipc_audit.py --output docs\reports\ipc_check
.\.venv\Scripts\python.exe test\run_ipc_audit.py --all-regression --output docs\reports\ipc_full_check
```

运行器使用源码副本、虚拟账号、模拟模式和临时 IPC 目录；网络闭环运行真实 HTTP 服务和独立模拟 QMT 进程。
这些测试验证软件路径；已登录大 QMT 的实际券商时序、网络共享故障及长期运行需单独记录实机结果。


## miniqmt.bat 网关与 IPC 命令（v3.9.9）

主菜单 [2] → 服务管理页新增：

| 菜单 | 命令 | 行为 |
| --- | --- | --- |
| [x] | xqm-backend | 预览账号后端配置；显式应用前检查停机与未知请求 |
| [y] | xqm-ipc-status | 只读核对心跳、账户、行情文件和执行器版本 |
| [z] | xqm-request | 使用原 request_id 查询网关回执，不重发委托 |

```powershell
.\miniqmt.bat xqm-backend --account SIM_ACCOUNT --backend ipc --ipc-root C:\QuantIPC
.\miniqmt.bat xqm-backend --account SIM_ACCOUNT --backend ipc --ipc-root C:\QuantIPC --apply
.\miniqmt.bat xqm-ipc-status --account SIM_ACCOUNT
.\miniqmt.bat xqm-request --account SIM_ACCOUNT --request-id ORIGINAL_REQUEST_ID
```

默认只预览。应用前先在原配置下核对请求终态，再停止网关与目标账号；未知台账或不可读台账都会阻止变更，其他账号与配置字段保留。
通道总控 [p] → [7] 保存 HTTP 网关通道；[x] 的 backend=ipc 是服务端选择。[p] 的四个选项统一保存互斥开关，环境变量仍优先于 .env，覆写冲突会显示提示。
`--help` / `--version` 可在没有账号配置时使用。版本号由统一 release_version.json 读取。
