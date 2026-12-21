# miniQMT 文档站

基于迅投 QMT API 的**无人值守量化交易系统**。

当前发布版本：**v3.9.9（2026-12-12）**。本版增加 XtQuantManager 文件 IPC 后端、持久防重、HTTP 回报及控制台配置/诊断/回执入口，详见[变更日志](changelog.md)和[网关 IPC 指南](xqm/guides/file-ipc.md)。

主分支更新（2026-12-21，Unreleased）：自动买入支持 `.env` 独立单笔额度，留空时沿用 miniQMT 当前配额；保留 OptA2 默认和缠论 MA5 门禁。40 组、4809 次完整软件回归全部通过。配置与边界见[自动买入](miniqmt/autobuy.md#autobuy-position-unit)。

<div class="grid cards" markdown>

-   :material-robot: **miniQMT 核心系统**

    ---

    自动化交易策略执行、智能止盈止损、网格交易、自动买入、线程自愈、Web 监控界面。

    [快速开始 :octicons-arrow-right-24:](miniqmt/index.md)

-   :material-api: **XtQuantManager**

    ---

    xtquant 多账号 HTTP 网关，RESTful API 封装，支持局域网远程调用。

    [快速开始 :octicons-arrow-right-24:](xqm/index.md)

</div>

---

## 功能概览

| 组件 | 端口 | 说明 |
|------|------|------|
| miniQMT 主程序 | 5000 | 交易策略引擎 + Web 监控 |
| XtQuantManager | 8888 | 多账号 HTTP 网关（可选） |
| miniqmt_autobuy | 无固定端口 | 候选池 OptA2、尾盘共振/缠论/联合选股，预热和恢复控制，复用账号 Flask 自动买入协议 |

## 许可证

**Business Source License 1.1** — 个人/非商业免费使用，商业用途需获授权。详见[许可证](license.md)。
