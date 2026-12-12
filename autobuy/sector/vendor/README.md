# 缠论计算核心来源

本目录的 chan_py 来自用户提供的 miniqmt_autobuy_v1_1_chan_f6b.zip。
原包 SHA-256：69263559a7c45c5691166fd04c945377e36a03cd4371034e7537b8bc6161a0fa。
上游标识：Vespa314/chan.py；保留原 MIT LICENSE。

本项目仅调整内部导入到 autobuy.sector.vendor.chan_py 命名空间，使用 typing_extensions.Self 以及延迟注解兼容 Python 3.9。
计算核心不主动获取本项目行情；仅由缠论扫描器传入已校验的日线。
原包提及的收益/胜率及外部 D 盘历史案例未作为本项目已验证结论。
