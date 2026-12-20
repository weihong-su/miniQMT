# 自动买入优化补丁验收记录（2026-12-20）

补丁来源：用户提供的 `miniqmt_autobuy_opt_patch.zip`（v1.2）。基准提交为 `46382adb2a00a2740e1127dbb9f3e4afb72f99a9`，合入前 `git apply --check` 通过。

首轮补丁合入变更（提交 `d7ebc5e7`）：

- Tushare 日线与买入筛选统一按日期升序处理；个股按复权因子调整开高低收，因子请求失败时保留原价。
- 增加盘中现价均线、换手率和量比上限、涨幅区间、上影线、均线排列与 20 日涨幅筛选。
- 指数门禁支持最少向上指数数目；工作进程与直连入口均支持限定扫描数内评分选股。
- 新增 `miniqmt_autobuy.opta2.cfg` 和 `miniqmt_autobuy.chan_aligned.cfg`，默认配置及原有参数默认值保留。
- 补丁测试接入 `autobuy` 回归组，修正工作进程测试的全局配置恢复；增加真实复权、排序、降级、盘中均线、直连评分及无效参数测试。

验证环境为项目 `.venv`（Python 3.9.23、pandas 1.5.3），使用现有隔离审计入口复制源码，生成虚拟账号，启用模拟交易，禁用本地 `.env`，阻断非回环网络。

缺陷重现：应用补丁前，Tushare 适配器 41 项中新增的排序与复权测试失败，其余 39 项通过；修复后二者均通过。

专项执行：首轮 6 + 41 + 111 = 158 次全部通过；补充后优化测试 10 项、Tushare 适配器 42 项全部通过。专项之间存在重复覆盖，不与完整回归直接累加。

完整分组回归命令：

```powershell
.\.venv\Scripts\python.exe test\run_ipc_audit.py --grouped-regression --output data\autobuy_patch_verify_20261220\full
```

完整回归结果：**40 组、207 次模块执行、4782 次用例执行全部通过（100%）**。失败、错误、跳过、模块加载失败均为 0；40 个分组与当前配置逐组核对一致。

去重覆盖为 **145 个模块、3175 个用例**。执行次数包含跨组及 `fast` 重复，不能与去重数相加。外层耗时 1086.103 秒，分组测试累计耗时 1068.776 秒。

回归完成后核对了全部 **467 个 Python 源码文件**的 SHA-256，与隔离受测副本全部一致；`git diff --check` 通过。

补丁包 SHA-256：`434bca26b9199fb00d0589b799b8624c6a8d7ac604128e485cf6cf694dae636c`。

| 变更源码 | 受测 SHA-256 |
| --- | --- |
| `data_manager.py` | `cb7d120961ce55a61c00dca8fdbdcfc73fc9555e9ce5548d6cc50353ff432fae` |
| `autobuy/app.py` | `bfded3c4b35d3a8f9d61a59792217e235c87b4fed5e8a49d02a930757a8a2a4b` |
| `autobuy/config.py` | `75156e6325c6188a4cb39fa3eb316b84faef869037cb04fcb8c0e9969e28ba91` |
| `autobuy/filter.py` | `0f463ac89e60a55c463b08a64426b095a567950fd8b7793f4fa717bc4eb19850` |
| `autobuy/worker.py` | `c2a5cdf43e6858e71078cb64db1241829278f409366d84a90b3b0ca7d8759ba7` |
| `test/test_autobuy_opt_v1_2.py` | `e7d5bb8ab9b27119c4bafa92e06517200fae9d095c73851a2bc5e09401f1c00d` |
| `test/test_tushare_adapter.py` | `40f5188a016ed630bd9ea91376c6845bab19c3f5ae3b432442a36c291b0b4f81` |

原始完整报告位于本地忽略目录 `data/autobuy_patch_verify_20261220/full/`：`grouped_report.json`、`grouped_report.md`、`summary.json` 与 `__all_with_fast__.log`。

验收范围为软件功能和集成回归，补丁说明中的外部数据集回测收益未在本次复算。

工具调用简报（2026-12-20）：Desktop Commander 审阅、修改源码和验收记录；PowerShell 执行补丁解压、Git、隔离回归及指纹核验。临时目录首次读取被拒绝后，将审阅副本移至项目忽略目录继续完成；未更改工具配置。

## 后续默认配置合并（2026-12-20）

按用户追加要求，将 OptA2 合入 `autobuy/miniqmt_autobuy.cfg`，作为候选池策略的默认配置。原 `[web]`、`[pool]` 和模拟/实盘开关完整保留；`[filter]`、`[risk]`、`[schedule]` 的参数与 OptA2 模板逐项核对一致。默认采用评分选股，最多扫描 50 只，交易日 14:40 执行。

同步更新既有默认配置加载测试中的 MA20 区间、近 N 日量比断言，并确认评分模式及每日调度。专项 111 + 10 = 121 次全部通过。

本轮重新执行完整隔离模拟回归：**40 组、207 次模块执行、4782 次用例执行全部通过（100%）**；唯一覆盖 **145 模块、3175 用例**。失败、错误、跳过、模块加载失败均为 0，分组与当前配置逐组核对一致。外层耗时 1038.964 秒，分组累计耗时 1021.399 秒。

本轮结束后核对 467 个 Python 文件，与受测副本全部一致；默认配置也单独核对受测副本 SHA-256。此次未启动或重启实际自动买入服务，配置在下次正常启动时加载。

| 本轮变更文件 | 受测 SHA-256 |
| --- | --- |
| `autobuy/miniqmt_autobuy.cfg` | `29be066d91f8cd3551d234a5b7283679b0322c73e52b113affacda0570ef0dc8` |
| `test/test_autobuy.py` | `a3f4f3e1c43a7630a3ccdcbc11dba7b889fd07a68f929391677a03d60729397a` |

本轮命令：`.\.venv\Scripts\python.exe test\run_ipc_audit.py --grouped-regression --output data\autobuy_default_verify_20261220\full`。原始报告保留在该本地忽略目录，未将专项重复次数累加到完整回归。

工具调用简报：Desktop Commander 合并默认配置、更新既有断言和验收记录；PowerShell 执行隔离回归、Git 和指纹校验。活动临时日志读取受限后，仅复制本轮测试日志到项目忽略目录，再通过 Desktop Commander 查看进度。
