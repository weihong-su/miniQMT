# miniQMT 文档站

基于迅投 QMT API 的**无人值守量化交易系统**。

当前发布版本：**v3.9.8（2026-12-03）**。本版完善网格 LIFO 资金占用一致性、大 QMT 执行器退避、IPC 单股停顿健康隔离与心跳独立展示、盘前快照等待及 Agent 技能集，详见[变更日志](changelog.md)。部署见 [IPC 指南](miniqmt/qmt-ipc-fallback.md)，界面含义见 [Web 前端](miniqmt/web-frontend.md)。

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
| miniqmt_autobuy | 无固定端口 | 候选池/尾盘共振、预热和恢复控制，复用账号 Flask 自动买入协议 |

## 许可证

**Business Source License 1.1** — 个人/非商业免费使用，商业用途需获授权。详见[许可证](license.md)。
