"""
XtQuantManager 自定义异常类
"""


class XtQuantManagerError(Exception):
    """基类"""


class XtQuantTimeoutError(XtQuantManagerError):
    """API 调用超时"""


class XtQuantCallError(XtQuantManagerError):
    """API 调用失败（非超时）"""


class XtQuantConnectionError(XtQuantManagerError):
    """连接失败"""


class AccountNotFoundError(XtQuantManagerError):
    """账号不存在"""


class AccountAlreadyExistsError(XtQuantManagerError):
    """账号已注册"""


class XtQuantDataUnavailableError(XtQuantManagerError, RuntimeError):
    """账号来源数据不可用，不能解释为空仓或零资产。"""


class XtQuantOrderUnknownError(XtQuantManagerError, RuntimeError):
    """请求可能已提交，只能凭原请求标识核对。"""
    def __init__(self, request_id, order_id=None):
        self.request_id = request_id
        self.order_id = order_id
        super().__init__("委托结果未知，请使用原 request_id 只读核对")
