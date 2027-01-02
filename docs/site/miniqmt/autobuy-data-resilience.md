# 自动选股行情容错与单 Token 部署

本功能只用于 autobuy 自动选股的行情采集，覆盖候选池、尾盘板块共振、缠论及联合扫描。主程序 DataManager、持仓监控、止盈止损和下单通道不使用本服务。

Mootdx 请求失败后会丢弃坏连接、尝试其他节点，并按能力保存冷却状态。个股历史不可用时，向指定主采集机的 Tushare 历史服务请求完整窗口。历史灾备提供已完成日线、标准指数历史、股票列表和交易日历；不会将盘后数据冒充当日行情。

```mermaid
flowchart LR
    A[autobuy 行情 worker] --> B[Mootdx 健康节点]
    B -->|失败后有限切换| C[其它节点与能力冷却]
    A -->|完整历史降级| D[本机只读历史服务]
    D --> E[SQLite 缓存]
    D -->|统一限流| F[Tushare]
```

盘中报价、通达信板块等必要数据仍须满足原策略完整性；上述历史路径成功不能代替交易就绪判断。

## 单 Token 多机方式

当前部署先实现本机自洽：HOME-M10 上只启动一个历史采集服务，监听 127.0.0.1:18089，本机 autobuy 经回环地址读取。autobuy 的 Tushare 上游请求集中在本机历史服务执行，行情 worker 仅接收独立读取凭证；读取密钥与上游 Token 相互独立。其它公网 IP 的实例暂不接入，不开放网络端口。

本服务的机器名校验和本机 Token 单实例锁，约束的是本服务。仓库外程序、其它电脑仍在运行的旧版脚本，以及主程序原有 Tushare 调用不在本次改动范围内；它们仍需遵守单 Token 授权限制，不能因接入本服务就认为旧直连已经自动迁移。

主采集机根目录的 .env 配置：

```dotenv
AUTOBUY_HISTORY_COLLECTOR_HOST=HOME-M10
AUTOBUY_HISTORY_URL=http://127.0.0.1:18089
AUTOBUY_HISTORY_AUTO_PREWARM=true
```

原 TUSHARE_TOKEN 只留在主采集机已有配置，不放入客户端包、命令行、状态快照或日志。首次启动生成 data/.autobuy_history_key；该文件作为只读客户端凭证，按私密配置传给获准的内网客户端。不要把它当作交易 Token。

启动主采集服务：

```powershell
# 使用已安装 tushare、pandas 的 Python；本机为 Anaconda python39。
& 'C:\Users\PC\Anaconda3\envs\python39\python.exe' -B -m autobuy.history_gateway --bind 127.0.0.1 --port 18089
```

本次仅监听本机，不添加防火墙或公网映射。本机已注册 Windows 计划任务 miniQMT-AutoBuy-History-HOME-M10，每分钟触发、忽略已运行实例，使用当前用户交互令牌及最小权限；用户登录后运行。已验证服务进程退出后约 56 秒自动拉起并恢复历史读取。

## 未来其它电脑接入

该部分仅为后续选项，本轮没有部署远端。其它机器可能位于公网独立 IP，必须先确定受控访问方式；不把本机端口直接暴露公网，不将同一个 Token 配到各公网机器。

未来建立受信任网络入口后，更新本轮 autobuy 代码及根 config.py，在客户端根目录 .env 中配置：

```dotenv
AUTOBUY_HISTORY_URL=https://<受控的历史服务地址>
AUTOBUY_HISTORY_COLLECTOR_HOST=HOME-M10
```

将主采集机 data/.autobuy_history_key 安全复制到客户端相同相对位置，或通过 AUTOBUY_HISTORY_API_KEY 环境变量传入。客户端不启动 history_gateway，也不需要安装 tushare。启动新 autobuy 父进程后，其 worker 只接收独立读取凭证，不接收 TUSHARE_TOKEN 或交易 Token。

更新父进程应正常停止后恢复已保存账号和模式，保留 data/autobuy.db、防重记录、在途未知委托及全部完整缓存。不要用 --once 补跑已经结束的交易时点。

## Mootdx 0.11.7 的本地复权异常

若日志为 `stage=reversion`、`ValueError: The truth value of a DataFrame is ambiguous`，应检查代码与 SDK 的接口兼容。0.11.7 的公开 reversion 增加首位 symbol 参数；旧调用会把 DataFrame 当成代码。新版公开入口还会请求新浪复权因子，本项目已改用同一 SDK 的本地除权算法，维持原 Mootdx 口径。

更新代码后运行 `miniqmt.bat autobuy-market-check --fail-first-node --output logs/mootdx_verify.json`，检查两只样本的实际来源为 Mootdx、日期有效且 passed=true。坏首节点的 connect 诊断可以保留；本地 reversion 异常应消失。不要以删除完整历史缓存或交易防重记录处理该兼容问题。

已验证 0.10.0 与 0.11.7；后续 SDK 升级仍需先做只读验证。只有已接入主采集服务的实例才使用 --gateway 验证历史灾备；其它公网机器不复制上游 Token。详细证据见仓库 docs/plans/autobuy_mootdx_compat_report_20270102.md。

## 独立机器在元旦校验失败

若 2027-01-02 的样本已有 85 根日线，最新日期为 2026-12-31，却显示 expected_date=2027-01-01，则是冷机器缺少权威交易日历，按工作日退化误判元旦。该错误与本地复权异常不同，无需据此更换行情节点。

autobuy 随代码携带由主采集机 Tushare SSE 日历缓存导出的无凭证快照，覆盖 2026-09-03 至 2027-12-31，共 485 个连续自然日。首次计算完成日时补齐本地统一日历缓存；只替换缺失或非权威日期，已有 Tushare 记录优先，临时休市等更新不会被旧快照覆盖。无 Token 的日历工作进程也使用该快照，不导入 Tushare、不请求上游。

第三台电脑在项目目录执行：

```powershell
git pull --ff-only
miniqmt.bat autobuy-market-check --fail-first-node --output logs/mootdx_verify.json
```

2027-01-02 的报告应为 expected_date=2026-12-31、calendar.confident=true，两只样本 valid=true、passed=true。人为注入的 127.0.0.1:1 连接失败仍可出现在 recovery 中。报告中的 calendar.start/end 表示随代码快照的覆盖范围；calendar.source=local_cache 表示日期已从本地缓存读取。

本修复无需在独立电脑安装 Tushare 或复制主采集机 Token。控制台沿用原命令与菜单；常驻 autobuy 须正常停止后按保存的账号和模式恢复，保留完整缓存、买入数据库和未知委托记录，不使用 --once 补跑。

快照不是永久日历：主采集机继续刷新权威数据，独立机器应在覆盖期结束前更新快照或接入受控历史服务。校验器要求期望完成日至当前日之间每天均有权威日历；缺少权威日历（例如空缓存且快照损坏）或行情过期时，保持 passed=false，不能通过采信实际行情日期或工作日猜测放行。此处未改变全仓库统一日历在未知范围内的原有降级政策。验收依据见仓库 docs/plans/autobuy_calendar_report_20270102.md。

## 缓存与恢复

- 服务端串行访问 Tushare，默认间隔 1.3 秒；按完整请求窗口缓存并合并同一窗口的并发读取。
- 开启自动批量预热时，短窗口冷请求触发按交易日取全市场 daily 与 adj_factor，再服务各机器；支持分页，不能把截断响应视为完整。
- 全市场批量缓存以完整交易日为检查点；单轮受 600 秒预算约束，可继续补齐。14:20 至 15:40 的交易保护时段停止批量取数。
- 长窗口由单股请求补齐；当前要求请求根数完整，缺失/停牌/新股可能暂不可用，不用不完整数据放行。
- 响应统一成交量为股、成交额为元，因子缺失时拒用；切源替换完整计算窗口。候选池适配器再转换到旧筛选量单位。
- 主采集服务的窗口缓存默认保留 7 天，并按 AUTOBUY_MARKET_CACHE_MAX_BYTES 限制载荷总量；SQLite 释放页由数据库复用，文件物理大小可能保留峰值。
- 节点状态保存在历史缓存目录的 market_health.json。上游失败的本地脱敏诊断在 tushare_history.error.json，HTTP 不返回上游凭证或错误堆栈。
- 正常预热的快速重试耗尽后，每 300 秒安排受限恢复任务，每日最多 24 个；交易保护时段及人工停止优先。
- 历史恢复不会恢复缺失的通达信盘中板块数据，不绕过联合策略的行情完整性、交易窗口、120 秒信号及 20 秒提交预留。

## 控制台命令与只读验收

菜单入口：**[2] 服务管理 → [w] 尾盘选股与买入控制**。

| 入口 | 命令 | 含义 |
| --- | --- | --- |
| [f] | `miniqmt.bat autobuy-market-status` | 读取配置缓存目录中的冷却记录，使用读取密钥检查历史服务；不请求上游数据 |
| [g] | `miniqmt.bat autobuy-market-check --fail-first-node` | 在临时配置注入坏首节点，只读验证行情及有效截止日 |
| [h] | `miniqmt.bat autobuy-market-check --gateway` | 经历史服务只读查询两只样本，检查实际来源和有效截止日 |
| 显式前台运行 | `miniqmt.bat autobuy-history-serve` | 运行既有历史服务，默认只绑定回环；Ctrl+C 退出，不注册恢复任务 |

验证报告默认写入 `logs/autobuy_market_probe.json`，可用 `--output` 分别保存两路结果；相对路径按项目根目录解释。探测失败保留非零退出码。Mootdx 探测可能触发历史降级，必须检查样本 `source`；`passed=true` 不单独证明 Mootdx 已恢复。

已有历史服务恢复任务时不要再运行前台服务；如需停用，在 Windows 任务计划程序禁用并结束对应历史服务任务，避免只结束进程后被自动拉起。autobuy 父进程恢复任务与历史服务任务相互独立。

原始脚本入口仍可使用：

```powershell
python scripts/verify_autobuy_market.py --fail-first-node --output logs/verify_mootdx.json
python scripts/verify_autobuy_market.py --gateway --output logs/verify_history.json
python test/run_ipc_audit.py --modules test_autobuy_market_resilience_20270101 --output logs/verify_resilience
python test/run_ipc_audit.py --grouped-regression --output logs/verify_full_regression
```

前两条只读命令不会导入交易执行器。专项和完整回归在隔离模拟副本运行，禁止外部网络。不得把模拟回归通过解释为已完成其它电脑的网络验收。

计划任务运行时，使用独立的 /health 存活检查和实际历史样本检查。/health 成功证明服务可访问，不能证明 Tushare 权限、数据发布时间、完整股票池或全部策略依赖可用。未经授权请求返回 401。

## 回滚

先停止本轮 history_gateway 计划任务，再清除新增 AUTOBUY_HISTORY_* 配置并正常重启 autobuy。按备份恢复本轮源码即可回到旧行为；历史服务 SQLite 独立于交易数据库，回滚不删除买入防重或完整选股缓存。恢复已有旧版实例时仍需注意 Token 的多机直连限制。
