# -*- coding: utf-8 -*-
"""沙盒用 xtquant.xttrader 桩模块：永远“连接失败”，迫使 miniQMT 走模拟交易路径。

仅供 mqt.py sandbox 使用；绝不要复制回项目根目录的 xtquant/ 中。
"""
SANDBOX_STUB = True


class XtQuantTraderCallback(object):
    pass


class XtQuantTrader(object):
    def __init__(self, path=None, session=None, *_a, **_k):
        self.path = path
        self.session = session

    def start(self):
        return None

    def stop(self):
        return None

    def connect(self):
        return -1  # 非 0 = 连接失败

    def is_connected(self):
        return False

    def register_callback(self, *_a, **_k):
        return None

    def subscribe(self, *_a, **_k):
        return -1

    def set_relaxed_response_order_enabled(self, *_a, **_k):
        return None

    def __getattr__(self, name):
        def _noop(*_a, **_k):
            if name.startswith("query_"):
                return []
            return -1
        return _noop
