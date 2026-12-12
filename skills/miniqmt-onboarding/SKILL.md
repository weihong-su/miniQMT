---
name: miniqmt-onboarding
description: miniQMT 新手 0→1 总入口：按阶段门禁带用户从空白 Windows 电脑到无人值守运行，并记录进度。不知道从哪开始时先用它。
metadata: {"version":"1.0.0","openclaw":{"emoji":"🧭","requires":{"anyBins":["python","python3","py"]}},"hermes":{"tags":["miniqmt","qmt","quant","onboarding","windows"],"category":"finance","related_skills":["miniqmt-env-setup","miniqmt-broker-qmt","miniqmt-run-control","miniqmt-unattended-ops"]}}
---

# miniQMT 新手引导（总入口）

## 何时使用

- 用户说“帮我把 miniQMT 跑起来 / 我是新手 / 从零开始 / 搭一个无人值守的量化系统”。
- 用户中途回来继续（读取进度后从断点接着做）。
- 不确定该用哪个 miniQMT 技能时。

## 你要向用户先讲清楚的三件事（用大白话）

1. **miniQMT 是什么**：一个跑在 Windows 上的 Python 程序，通过券商提供的 QMT 客户端（迅投）读行情、下单，
   自带止盈止损、网格交易、Web 操作台，可以 7×24 无人值守。
2. **它依赖券商**：必须有一家支持 QMT/miniQMT 的券商账户，并由用户本人向券商**申请开通 QMT 量化权限**，
   电脑上装券商的 QMT 客户端并用“极简模式”登录。这一步智能体无法替用户完成。
3. **默认是安全的**：程序默认模拟交易、全局自动操作总开关默认关闭。我们会先在模拟模式跑通，
   用户确认后才考虑实盘。

## 路线图与门禁

每一阶段完成“门禁检查”才进入下一阶段。每完成一步执行
`python skills/miniqmt-toolkit/scripts/mqt.py state step <阶段> done` 记录进度；
会话开始先执行 `python skills/miniqmt-toolkit/scripts/mqt.py state show` 看用户做到了哪。

| # | 阶段 key | 做什么 | 使用技能 | 门禁（必须满足） |
|---|---|---|---|---|
| 0 | `intake` | 了解用户：券商名、是否已开通 QMT 权限、Windows 版本、是否有固定开机的电脑、想用 web1.0 还是手机看 web2.0、单账号还是多账号 | 本技能 | 记录在对话中；缺 QMT 权限则先让用户去券商申请，同时可以继续阶段 1 |
| 1 | `env` | 安装 git、uv，克隆仓库，建 Python 3.9 虚拟环境，装依赖 | `miniqmt-env-setup` | `mqt doctor` 中 python / deps.core 为 PASS |
| 2 | `broker` | 安装券商 QMT，极简模式登录，生成 `account_config.json`，验证 xtquant 连接 | `miniqmt-broker-qmt` | `mqt doctor` 中 account_config / xtquant 为 PASS；只读探针成功 |
| 3 | `sim_run` | 模拟模式启动，打开 web1.0，看懂界面，正常停止 | `miniqmt-run-control` | `mqt health` 返回 0；用户能在浏览器看到页面 |
| 4 | `web` | （可选）构建并启动 web2.0 只读监控；设置 Token；（可选）局域网/手机访问 | `miniqmt-web-gateway` | 网关 `/api/v1/health` 200；远程访问必须已设 Token |
| 5 | `channel` | （仅当券商限制 xttrader 时）切换到大QMT IPC/RPC 通道 | `miniqmt-trade-channel` | `mqt channel status` 无冲突；IPC 心跳在线 |
| 6 | `unattended` | 自动登录、计划任务、守护、日终重启、巡检 | `miniqmt-unattended-ops` | `mqt schedule show` 能看到任务；守护日志正常 |
| 7 | `live` | 用户明确同意后切实盘：实盘启动、打开总开关 | `miniqmt-run-control` | 用户书面确认；`mqt state set live_confirmed true --yes` 已记录 |
| 8 | `handover` | 交付：告诉用户每天看什么、出问题找谁、如何升级 | `miniqmt-change-upgrade` | 用户知道 web1.0 地址、日志位置、紧急停止方法 |

## 标准开场动作

```bash
# 1) 若仓库还不存在 → 先执行 miniqmt-env-setup（会克隆仓库）
# 2) 仓库存在后，在仓库根目录：
python skills/miniqmt-toolkit/scripts/mqt.py state show     # 看进度
python skills/miniqmt-toolkit/scripts/mqt.py probe          # 看当前版本的命令/菜单/开关
python skills/miniqmt-toolkit/scripts/mqt.py doctor --sort  # 看还差什么
```

根据 `doctor` 结果，把 **FAIL** 项映射到对应阶段逐个解决；**WARN** 项向用户解释后由用户决定。

## 和新手沟通的方式

- 一次只让用户做一件需要他亲自动手的事（例如“请打开券商 QMT，勾选极简模式后登录，好了告诉我”）。
- 用户需要操作图形界面时，说清楚**按钮名称**和**预期看到什么**；拿不准时请用户截图。
- 每个阶段结束用一句话总结“现在系统能做什么、还不能做什么”。
- 涉及资金风险的步骤（阶段 7）要逐条确认：模拟验证是否充分、股票池是否正确、单笔金额 `POSITION_UNIT`、
  是否知道紧急停止方法（菜单 [c] 或 `mqt watchdog stop-all`）。

## 断点续做

`mqt state show` 里 `onboarding` 记录了已完成的阶段；对未完成的第一个阶段重新跑门禁检查，
因为用户可能在离线期间改动了环境（例如重装了 Python）。

## 安全红线

见 `skills/README.md` 的“安全红线”。特别注意：**任何时候都不要在没有用户明确同意的情况下进入阶段 7**。
