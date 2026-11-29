---
name: miniqmt-change-upgrade
description: miniQMT 变更与升级：停机备份后 git pull、依赖与 web2.0 重建、能力差异与技能自检、配置变更、回归测试、回滚与故障排查。
version: 1.0.0
metadata: {"openclaw":{"emoji":"🔄","requires":{"bins":["git"],"anyBins":["python","python3","py"]}},"hermes":{"tags":["miniqmt","upgrade","git","backup","rollback","troubleshooting"],"category":"finance","related_skills":["miniqmt-unattended-ops","miniqmt-toolkit"]}}
---

# 变更、升级与排障

## 何时使用

- 用户要“更新到最新版 / 改某个参数 / 加股票 / 加账号 / 换端口 / 出了问题”。
- 计划任务或巡检发现异常。

## 升级（推荐流程）

只在**非交易时段**进行（工作日 15:40 之后或周末）。

```powershell
python skills/miniqmt-toolkit/scripts/mqt.py upgrade                 # 预览：待升级提交、影响部署的文件、本地修改
python skills/miniqmt-toolkit/scripts/mqt.py watchdog stop-all       # 停止账号与网关
python skills/miniqmt-toolkit/scripts/mqt.py upgrade --apply         # 备份 → git pull --ff-only → 依赖有变则重装 → 打印能力差异
python skills/miniqmt-toolkit/scripts/mqt.py selfcheck               # 技能文档是否仍与代码一致
python skills/miniqmt-toolkit/scripts/mqt.py doctor --sort
python skills/miniqmt-toolkit/scripts/mqt.py web build               # 仅当提示 web2.0 源码有变化且在用 web2.0
python skills/miniqmt-toolkit/scripts/mqt.py launcher start --simulation   # 先模拟验证
python skills/miniqmt-toolkit/scripts/mqt.py health
```

验证无误后按原模式恢复（实盘需用户确认）。用户也可以用菜单 [4]（git pull），但它不会备份、不检查运行状态。

**读懂“能力差异”**：`upgrade --apply` 前后各做一次 probe，打印新增/移除的 launcher 子命令、菜单按键、配置开关，
以及开关控制方式的变化（例如某开关从 `code` 变为 `env`）。有差异时：

1. 阅读 `CHANGELOG.md` 顶部对应版本条目。
2. `mqt selfcheck` 若报告技能引用失效，按 `probe` 的新结果执行，并在对话结束时提醒用户/维护者更新 `skills/`。
3. 新增的开关默认值以 `config.py` 为准，不要擅自打开。

**本地改过受控文件**（例如通过 `mqt channel set xqm --allow-source-edit` 改了 `config.py`）时 `--ff-only` 可能失败：
向用户说明后，选择 `git stash` → 升级 → `git stash pop`（冲突时人工合并），或先 `mqt channel set direct` 还原再升级。

## 回滚

```powershell
git log --oneline -5                       # 找到升级前的提交（upgrade 预览里也打印过）
git checkout <升级前提交> -- .              # 或 git reset --hard <提交>（会丢弃本地修改，需用户确认）
```

数据与配置从 AGENT_HOME `backups\<时间>-pre-upgrade\` 恢复：`files\` 下是配置，`db\` 下是一致性备份的数据库。
恢复数据库前**必须停机**，并先把当前库另存一份。

## 常见变更

| 需求 | 做法 |
|---|---|
| 改端口 | `mqt env set WEB_SERVER_PORT 5100` / `mqt env set XQM_PORT 8890`，重启生效 |
| 加账号 | `mqt account add --id ... --qmt-path ...`，再 `python scripts/_launcher.py check-config`，重启 |
| 股票池 | web1.0 中添加；或编辑 `stock_pool.json`（多账号时为 `data_<账号>/stock_pool.json`，以启动日志 `STOCK_POOL=` 为准） |
| 策略参数（止盈止损、网格、仓位） | 优先在 web1.0 配置页修改（持久化到数据库、立即生效）；需要改 `config.py` 默认值时先说明影响并备份 |
| Tushare 数据源 | 菜单 [n]，或 `mqt env set TUSHARE_TOKEN <token>` 与 `mqt env set ENABLE_TUSHARE_DATA_SOURCE true`（需 `uv pip install tushare`） |
| 切换交易通道 | 技能 `miniqmt-trade-channel` |
| 自动买入服务 | 菜单 [v] 模拟 / 菜单 [j] 实盘；等价 `python scripts/_launcher.py autobuy-simulate`，详见 `docs/site/miniqmt/autobuy.md` |

`.env` 与系统环境变量同名时**系统环境变量优先**（`mqt env list` 会标出被覆盖的键）。

## 回归测试（改过代码或升级后，非交易时段）

```powershell
.venv\Scripts\python.exe test/run_integration_regression_tests.py --fast           # 约 5 分钟
.venv\Scripts\python.exe test/run_integration_regression_tests.py --list-groups
.venv\Scripts\python.exe test/run_integration_regression_tests.py --all            # 全量，耗时较长
```

回归运行器会先备份生产数据库；测试报告生成在 test 目录下的 integration_test_report.md。

## 故障排查

先 `mqt doctor --sort` 与 `mqt health`，再查 `references/troubleshooting.md` 的现象对照表。
