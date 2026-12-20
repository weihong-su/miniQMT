# 尾盘自动买入优化补丁验收记录（2026-12-20）

来源：用户提供的 `miniqmt_sector_autobuy_opt_patch.zip`（v1.3）。补丁声明基准为 `d7ebc5e77166fed5f920011c083ccbccfe1c20dc`，实际合入基准为 `37640006ccf0f7a09af7593c784cdfd58adda0ba`；`git apply --check` 通过。

补丁包 SHA-256：`c707b1b7e76180eae233959aaa083e2aef8dd9a3b6e07e85798348ee2d7876d1`。

变更范围：

- 缠论支持独立大盘门禁；联合模式支持 `independent` 与 `all`，独立模式剔除被阻断策略的候选。
- 新增最低评分过滤，默认 50；统一行业触发回踩或双买点共振的一级共振语义。
- 尾盘默认采用全 A MA34 门禁，持仓只数上限为 5，默认不扫描科创板；参数集中在根 `config.py`。
- 控制台增加缠论门禁、最低评分及联合门禁策略配置；新增三份 `presets/env.sector_*.example` 环境预设。
- 按用户明确选择，尾盘默认选股仍为 `ma20_pullback`；候选池 OptA2 默认及现有 `.env` 保留，示例预设未自动启用。

补丁测试修正：控制台夹具与调用统一使用同一启动器模块，避免绕过临时 `.env`；通过模块引用复用夹具，避免加载器重复执行导入的旧测试类。新增专项实际为 12 项，包含评分边界、关闭门禁后的基准缺失和个股过期保护。

缺陷与新行为基线：合入源码前运行原 9 项专项，7 项失败、2 项通过，失败覆盖旧门禁、评分、默认值及新控制台参数。合入后新增 12 项全部通过。

首轮七模块专项共 119 次执行，118 通过、1 失败：原公式至模拟执行用例未提供新默认门禁所需的 `880008` 指数。补齐该指数样本后，该模块 39 项全部通过，保留原完整链路断言。专项存在重复覆盖，不与后续完整回归直接相加。

三份环境预设已通过 `AppConfig` 配置校验。软件回归使用既有隔离入口、虚拟账号、模拟交易、禁用 `.env` 和非回环网络访问。

最终有效专项结果：**17 个模块、423 次执行全部通过**。初次失败模块以补齐样本后的 39 项通过结果替换，未将重跑次数冒充唯一覆盖。

完整分组回归命令：
```powershell
.\.venv\Scripts\python.exe test\run_ipc_audit.py --grouped-regression --output data\sector_patch_verify_20261220\full
```

完整回归结果：**40 组、208 次模块执行、4794 次用例执行全部通过（100%）**。失败、错误、跳过、模块加载失败均为 0；与当前配置逐组核对一致，无遗漏或零用例分组。

去重覆盖为 **146 个模块、3187 个用例**。执行次数包含跨组及 `fast` 重复；专项与完整回归存在重叠，不直接相加。外层耗时 1224.573 秒，分组累计耗时 1197.179 秒。

验收结束后，**468 个 Python 文件**的 SHA-256 与受测副本全部一致；候选池默认配置指纹仍为 `29be066d91f8cd3551d234a5b7283679b0322c73e52b113affacda0570ef0dc8`，此前 OptA2 默认配置保留。`git diff --check` 通过。

| 变更源码 | 受测 SHA-256 |
| --- | --- |
| `config.py` | `9454355e553489c68399b78c9b3992dbf01428e28932839f6e8495d469f8d3e6` |
| `autobuy/sector/config.py` | `5dd66d89d1d6957f43e085d4b64e0d8a49af307c94b147f28cbf6d855012684b` |
| `autobuy/sector/chan.py` | `f3328cdf21c70c956a344124bd53cb4bae12b658057e0691599257223edd119b` |
| `autobuy/sector/scanner.py` | `c7ece6c48dbb908ba418b63812116a1fd898ad09bbbc95d4e113a9f8e095e89f` |
| `autobuy/sector/selector.py` | `0226d3e8e08a1f2acf068e1760b51622efedeef6b900bbae2d2223e0dddc5a18` |
| `scripts/_launcher.py` | `fa6856d0d7ad774a7e55f3aa80ef71eaf21d93a9019fd3c82dfd77ae785545c5` |
| `test/test_sector_opt_v1_3.py` | `cdc27c5be592f0470d8a9d22b1a736efce0cbd559713e213569423c9aa7ac0ca` |
| `test/test_sector_autobuy.py` | `a85f687ef2c2104d69a1f3bafbfdd8d981dea93763ed955a4293add749d7fdf0` |

原始报告保存在本地忽略目录 `data/sector_patch_verify_20261220/full/`，包括 `grouped_report.json`、`grouped_report.md`、`summary.json` 与 `__all_with_fast__.log`。

本次验收证明软件功能及集成回归；未复算补丁说明中的外部数据集收益，也未重启实际自动买入服务。

工具调用简报（2026-12-20）：Desktop Commander 审阅、合并和修改文件；PowerShell 执行解压、预设校验、隔离回归、指纹核对及 Git。预设校验编排中的一次变量作用域错误修正后重跑；活动临时日志通过项目内副本查看，最终结果依据持久化完整报告。
