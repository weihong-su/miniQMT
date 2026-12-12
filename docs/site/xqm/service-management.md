# 服务管理脚本

[`xtquant_manager/xqm_manager.bat`](https://github.com/weihong-su/miniQMT/blob/main/xtquant_manager/xqm_manager.bat) — Windows 批处理管理工具，支持交互式菜单和命令行两种模式。

## 命令行模式

```bat
xqm_manager.bat start    # 启动服务（轮询就绪，最多等待 15s）
xqm_manager.bat stop     # 停止服务
xqm_manager.bat restart  # 重启服务
xqm_manager.bat status   # 显示状态 + 健康检查 + 最近 10 行日志
xqm_manager.bat ui       # 浏览器打开 test_ui_a.html
xqm_manager.bat logs     # 实时追踪日志（PowerShell tail，Ctrl+C 退出）
```

## 交互式菜单

双击 `xqm_manager.bat` 进入菜单界面，支持 1-7 功能选项。

## 启动流程

```
xqm_manager.bat start
    ↓
检查端口 8888 是否占用
    ↓ 已占用
    检查健康接口 → 健康：跳过启动（服务已运行）
                → 不健康：KillByPort，继续启动
    ↓ 未占用
启动后台窗口（最小化），重定向日志到 logs/xqm_manager.log
    ↓
每秒轮询 /api/v1/health，最多等待 15s
    ↓ 健康
读取 PID，保存到 .xqm_manager.pid
输出 [OK] 信息
```

## 测试界面

位于 `xtquant_manager/test_ui/`：

| 文件 | 风格 | 特色功能 |
|------|------|---------|
| `test_ui_a.html` | 终端/功能 | JSON 高亮、历史记录 50 条、cURL 导出 |
| `test_ui_b.html` | 可视化 | 持仓表格、资产卡片、指标进度条、自动刷新 |

!!! note "Git Bash 兼容性"
    `xqm_manager.bat` 请在 `cmd.exe` 或 PowerShell 中运行。在 Git Bash 中 `timeout` 命令语法不同，会报错，但服务本身功能不受影响。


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
