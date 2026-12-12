# v3.9.9 重新发布：回归口径、GitHub 发布与缠论任务验收

日期：2026-12-12（北京时间）。

## 1. 用例数变化的原因与修正

v3.9.8 文档记录的是 **39 分组、180 次模块执行、4188 次用例执行**，包含 fast 和跨分组重复覆盖。
此前约 3000 的报告采用隔离副本中的模块去重执行，且包含部分网关补充模块，统计口径与旧版不同。
直接把这个数字当作新版完整执行次数展示，容易被误解为删掉测试；本次修正为两套统计同时显示。

已从 v3.9.8 标签导出历史配置核验：121 个唯一配置模块；当前配置保留全部历史模块，无删除历史测试模块的变更。
本次发布主验证在隔离源码副本中实际运行原回归器：

```powershell
python test/run_integration_regression_tests.py --all-with-fast --skip-env-prep
```

外层入口为 `test/run_ipc_audit.py --grouped-regression`，只负责隔离真实配置与数据，不去重或跳过分组。
原回归器新增真实用例身份与模块身份记录，报告执行次数和唯一数量；零用例、失败、错误、跳过、模块加载失败均不能显示全部通过。

| 口径 | 分组 | 模块执行次数 | 用例执行次数 | 结果 |
| --- | ---: | ---: | ---: | --- |
| v3.9.8 历史完整口径（含 fast） | 39 | 180 | 4188 | 历史记录：全部通过 |
| 本次完整口径（含 fast） | **40** | **197** | **4513** | **全部通过（100%）** |
| 本次唯一配置覆盖 | — | 136 个唯一模块 | 2971 个唯一用例 | 用于解释重复，不替代执行次数 |
| 额外网关基础专项 | — | 7 | 140 | 全部通过，不计入上行主统计 |
| 合并后全部唯一覆盖 | — | 143 个唯一模块 | 3111 个唯一用例 | 含未配置到分组的网关基础专项 |

本次比历史完整口径增加 **325 次执行**。完整回归失败、错误、跳过、模块加载失败全部为 0。
完整源码隔离执行耗时 961.255 秒，原回归器累计用例耗时 945.381 秒。
本次同时完成 97 项针对性验证，包含缠论直接任务 9 项、缠论原专项 26 项、回归判定 3 项、原无人值守 46 项与控制台 13 项；与完整分组重叠的部分不再累加。

两种口径不能相加。历史 4188 与本次完整分组执行次数直接比较；唯一数量只用于识别重复覆盖，不当作执行次数。
本次没有靠增加空测试或无意义重复把数字凑大，仍按仓库既有分组及 fast 配置实际执行。

## 2. GitHub 版本显示问题

本次核验时，远端存在 v3.9.8 Git 标签，但 GitHub Latest Release 仍是 v3.9.7。
此前推送的 main 虽含 release_version.json=v3.9.9，却没有创建 v3.9.9 标签和 GitHub Release，属于发布步骤漏项。

本次在全部验证通过后，按以下步骤补齐：

1. 提交最新缠论、无人值守、回归统计及文档代码。
2. 创建指向该提交的 v3.9.9 注释标签。
3. 推送 main 和标签。
4. 创建正式 GitHub Release（非草稿、非预发布），明确设为 Latest。
5. 核对远端标签、Release 目标和文档工作流。

发布地址固定为 https://github.com/weihong-su/miniQMT/releases/tag/v3.9.9 。
没有移动或删除既有 v3.9.7 / v3.9.8 标签。

## 3. 缠论成为直接无人值守任务

此前缠论作为尾盘任务的内部 selection 选项；本次补齐直接任务身份：

| task strategy | 用户显示 | 无人值守行为 |
| --- | --- | --- |
| candidate_pool | 候选池 | 原候选池调度 |
| sector_pullback | 尾盘共振 / 联合 | 原尾盘任务及其算法模式 |
| chan_f6b | 缠论 | 直接启动、保存任务、恢复与在线预热 |

入口：

- [2] → [w] → [1] → [1] 无人值守默认任务，输入 3 或 chan_f6b。
- 尾盘控制页 [c] 缠论模拟启动、[d] 缠论实盘启动、[e] 缠论缓存预热。
- CLI：

```powershell
.\miniqmt.bat chan-autobuy-prewarm
.\miniqmt.bat chan-autobuy-start --simulate
python -m autobuy.app --strategy chan_f6b --simulate
```

缠论任务固定使用缠论扫描，恢复保留 strategy=chan_f6b、账号和模式。
服务端来源协议与时点防重身份归一为 sector_pullback，切换直接任务或旧嵌套选项都不能绕过未知委托保护。
原 sector_pullback + selection=chan_f6b 配置继续兼容，联合模式仍可选。

## 4. 其他验证与修正

- 缠论真实计算、缓存、合并、失效保护和中文提示专项通过。
- 新直接任务的配置、命令、实际应用路由、恢复、来源协议和在线预热专项通过。
- 发现 Windows 硬超时后临时日志短暂占用会掩盖原超时异常，增加有限退避清理及实际子进程验证。
- 发现隔离复制规则会把名称含 reporting 的 Python 测试当作报告排除，修正为仅排除生成报告，不排除测试源码。
- Web 文档严格构建与 git diff --check 通过，批处理保持 ASCII/CRLF。

交易测试使用虚拟账号、临时目录、模拟行情/柜台，未发送真实证券委托。
本次软件验收不代表实盘长期运行或收益验证。

## 5. 证据与复现

- [重新发布汇总 JSON](release_v3.9.9_republish_results_20261212.json)
- [完整原分组报告](../reports/release_399_republish/full_grouped/grouped_report.json)
- [完整原分组 Markdown](../reports/release_399_republish/full_grouped/grouped_report.md)
- [运行器与源码指纹](../reports/release_399_republish/full_grouped/summary.json)
- [缠论直接任务测试](../../test/test_chan_unattended_option.py)
- [统计与失败判定测试](../../test/test_regression_reporting.py)

```powershell
.\.venv\Scripts\python.exe test\run_ipc_audit.py --grouped-regression --output docs\reports\release_verify
```

原始报告目录受现有 Git 忽略规则保护；本报告、精简 JSON 与测试源码进入版本管理。

## 工具调用简报

Desktop Commander 负责代码与文档审阅修改；PowerShell 执行隔离测试、只读历史配置导出和 Git 发布操作。
当前工具不能直接读取活动临时目录日志，先只读复制到本次报告目录后再由 Desktop Commander 审阅。
GitHub API 使用现有 Git 凭据核验与发布，凭据未输出或保存到项目文件。
