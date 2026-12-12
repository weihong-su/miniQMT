# v3.9.9 发布验证报告

> 本文保留开发阶段验证记录。完整原口径回归、缠论直接任务与正式标签发布见[重新发布报告](release_v3.9.9_republish_report_20261212.md)。

日期：2026-12-12（北京时间）。目标分支：main，目标远端：origin。
版本由 release_version.json 统一声明为 v3.9.9，随代码、项目文档和在线文档源码一起提交。

## 变更范围

- 发布 XtQuantManager 大 QMT 文件 IPC 后端、请求防重、未知结果只读核对、HTTP 回报及主程序记账闭环。
- miniqmt.bat / scripts/_launcher.py 服务管理页增加 [x] 账号后端配置、[y] IPC 只读诊断、[z] 原请求查询。
- xqm-backend 默认预览，显式 --apply 后检查网关和主程序停机、在途/未知台账，再原子保存；保留其他账号及未知配置字段。
- 通道总控提供直连/HTTP 网关/IPC/RPC 四选一，[7] 选择网关；切换统一保存互斥开关，并提示环境变量覆写。
- --help / --version 不因缺失账号配置暂停，空格路径的 Windows 批处理调用已验证；miniqmt.bat 保持 ASCII/CRLF。
- 同步 README、QUICK_START、CHANGELOG、架构/项目指引、文档站首页、配置、服务管理和 API 手册。

## 最终验证

| 检查项 | 结果 |
| --- | --- |
| 配置分组覆盖 | **40 个分组，140 个唯一模块全部完成** |
| 用例 | **3072 / 3072 通过（100%）** |
| 失败 / 错误 / 跳过 / 加载失败 | **0 / 0 / 0 / 0** |
| 整轮耗时 | 1537.617 秒 |
| Web 文档 | MkDocs 严格构建通过 |
| 变更格式 | git diff --check 与暂存区检查通过 |
| 批处理 | ASCII + CRLF，帮助/版本/子命令在无账号与空格路径下通过 |

本轮起始时间：2026-12-12 14:20:51+0800。

本轮在同一份源码隔离副本上展开全部配置分组，按唯一模块执行；没有合并历史运行来替换本轮的失败项。
未跳过失败断言或使用 expectedFailure。交易测试使用模拟模式、虚拟账号、临时目录和模拟柜台，未进行实际证券委托。
回归源配置为 test/integration_test_config.json，控制台新增测试纳入 launcher_deployment 与 fast 分组。

## 验证命令

```powershell
.\.venv\Scripts\python.exe test\run_ipc_audit.py --all-regression --output docs\reports\release_399\full
.\.venv\Scripts\python.exe -m mkdocs build --strict --site-dir docs\reports\release_399\site
git diff --check
```

MkDocs 使用 utils/requirements-docs.txt 声明的依赖。输出站点和原始日志在现有忽略目录中保留，不提交构建产物。
本地严格构建通过；push 到 main 后，仓库 Deploy Docs to GitHub Pages 工作流会处理在线部署，实际远端状态另行核对。

## 入口速查

```powershell
.\miniqmt.bat --version
.\miniqmt.bat xqm-backend --account SIM_ACCOUNT --backend ipc --ipc-root C:\QuantIPC
.\miniqmt.bat xqm-backend --account SIM_ACCOUNT --backend ipc --ipc-root C:\QuantIPC --apply
.\miniqmt.bat xqm-ipc-status --account SIM_ACCOUNT
.\miniqmt.bat xqm-request --account SIM_ACCOUNT --request-id ORIGINAL_REQUEST_ID
```

应用配置前在原配置下核对请求终态，再停止网关和目标账号。
涉及 IPC 功能升级时，同步部署 QMT_trade_executor.py（2026.12.12.1）；原生/IPC 后端默认与能力边界见[接入指南](../site/xqm/guides/file-ipc.md)。

## 证据

- [本轮汇总 JSON](release_v3.9.9_results_20261212.json)
- [原始完整汇总](../reports/release_399/full/summary.json)
- [功能实现验收报告](xtquant_manager_ipc_implementation_report_20261212.md)

原始 JUnit XML、逐模块日志和源码 SHA-256 位于 docs/reports/release_399/full/。
实际券商联调、共享盘异常和长期运行不计为本次软件验收通过项。

## 工具调用简报

Desktop Commander 负责文件读写和本地检索；PowerShell 执行隔离回归、文档构建和 Git 发布操作。
未改写本机真实账号配置或 .env；发布仅包含相关源码、测试、项目文档及在线文档源码。
