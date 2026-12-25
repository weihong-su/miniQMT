# miniQMT 文档站

基于迅投 QMT API 的**无人值守量化交易系统**。

当前发布版本：**v2027.1 · 圣诞版（2026-12-25）**。本版发布自动买入独立额度、OptA2默认配置、缠论独立门禁、联合扫描优化及状态文件故障恢复，详见[变更日志](changelog.md)。

发布验收：40组、210次模块执行、4836次用例执行全部通过；唯一覆盖148模块、3226用例，失败/错误/跳过/加载失败均为0。配置和升级生效边界见[自动买入](miniqmt/autobuy.md#joint-scan-timeout)。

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
