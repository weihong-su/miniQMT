# 自动选股行情容错文档、控制台与推送验收

任务日期：2027-01-01。范围：此前行情容错实现的项目/Web 文档、控制台诊断入口及 Git 提交推送；不新增交易能力或远端部署。

## 本轮变更

- 同步项目首页、快速入门、架构、环境示例、变更日志、开发约束和在线文档导航。
- 更新 Web1.0 与网站 Web 前端说明，区分交易服务、选股行情和独立历史服务，说明三类凭证与本机部署边界。
- 增加 autobuy-market-status、autobuy-market-check 和 autobuy-history-serve；尾盘菜单 [f/g/h] 对应状态及两路只读验证。
- 复用已验收 Provider、只读脚本和历史服务，不修改交易执行或恢复配置。已有 autobuy 进程与本机历史服务保持运行。

## TDD 与验证

- console_red：原 24 项通过，新增 8 项失败，先复现缺失命令和菜单分发。
- console_green：控制台 32 项、菜单 19 项、尾盘启动器 13 项、部署检查 71 项，共 135 项通过。
- 新用例验证：未配置不外呼、独立读取凭证、缺少密钥不发送请求、异常不泄露 Token、参数和失败退出码、CLI 分发、前台服务委派及菜单路由。
- 实际 bat 命令通过：autobuy-market-status 成功鉴权；--gateway 两只样本各 85 根，来源 Tushare；--fail-first-node 自动绕过坏首节点，两只样本各 85 根，来源 Mootdx；截止日均为 2026-12-31，未导入交易执行模块。
- 文档 mkdocs build --strict 通过，新页面已进入导航；bat 的 ASCII/CRLF 及 git diff --check 通过。
- 最终 full_regression_console_publish：**40 组、218 次模块执行、5,039 次用例执行全部通过；去重 153 个模块、3,354 个测试 ID，失败、错误、跳过及加载失败均为 0**；总耗时 1,296.207 秒。
- 482 个 Python 文件与最终受测副本逐一核对 SHA256 一致，6 个主程序核心文件与本轮修改前 HEAD 一致。测试执行次数包含跨组及 fast 重复，专项不相加，不等同源码覆盖率。
- 完整回归使用隔离源码、模拟账号及禁止外部网络的环境；证据为 logs/autobuy_market_resilience_20270101/full_regression_console_publish/summary.json 和 grouped_report.json。

## 范围及后续

本机历史服务只监听 127.0.0.1；单 Token 的其它旧程序直连、其它公网实例和实际交易日连续运行不属于本轮已完成验收。历史灾备不替代必要盘中板块数据。
工作区既有 external_operations_optimization_plan_20261230.md 不属于本次提交，.env、读取密钥、账号配置及运行数据库不提交。
