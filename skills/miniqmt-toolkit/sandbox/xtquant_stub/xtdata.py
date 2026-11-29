# -*- coding: utf-8 -*-
"""沙盒用 xtquant.xtdata 桩模块（仅供 mqt.py sandbox 在非 Windows / 无券商客户端环境冒烟测试）。

真实 xtdata 依赖 Windows .pyd 与已登录的 QMT 客户端；这里所有接口都返回“空数据”，
让 miniQMT 在 ENABLE_SIMULATION_MODE=true 下完成导入、初始化与 Web 服务启动。
绝不要把本文件复制回项目根目录的 xtquant/ 中。
"""
SANDBOX_STUB = True
data_dir = ""


def connect(*_a, **_k):
    return None


def reconnect(*_a, **_k):
    return None


def get_full_tick(code_list=None, *_a, **_k):
    return {}


def get_market_data(*_a, **_k):
    return {}


def get_market_data_ex(*_a, **_k):
    return {}


def get_local_data(*_a, **_k):
    return {}


def get_instrument_detail(*_a, **_k):
    return None


def get_stock_list_in_sector(*_a, **_k):
    return []


def get_trading_dates(*_a, **_k):
    return []


def download_history_data(*_a, **_k):
    return None


def download_history_data2(*_a, **_k):
    return None


def subscribe_quote(*_a, **_k):
    return -1


def subscribe_whole_quote(*_a, **_k):
    return -1


def unsubscribe_quote(*_a, **_k):
    return None


def run(*_a, **_k):
    return None


def __getattr__(name):  # PEP 562：未列出的接口一律返回空实现
    def _noop(*_a, **_k):
        return None
    return _noop
