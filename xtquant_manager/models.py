"""
Pydantic 请求/响应模型
"""
import re
from typing import Any, Dict, List, Optional, Literal
from pydantic import BaseModel, Field, conint, root_validator


# ---------------------------------------------------------------------------
# 通用响应
# ---------------------------------------------------------------------------

class ApiResponse(BaseModel):
    success: bool
    data: Optional[Any] = None
    error: Optional[str] = None
    error_code: Optional[str] = None
    meta: Optional[Dict[str, Any]] = None


# ---------------------------------------------------------------------------
# 账号管理
# ---------------------------------------------------------------------------

class RegisterAccountRequest(BaseModel):
    account_id: str = Field(..., description="交易账号 ID")
    qmt_path: str = Field("", description="原生后端的 QMT 路径")
    backend: Literal["xttrader", "ipc"] = "xttrader"
    ipc_root: Optional[str] = None
    account_type: str = Field("STOCK", description="账户类型")
    session_id: Optional[int] = Field(None, description="会话编号，None=随机生成")
    call_timeout: float = Field(3.0, description="API 调用超时（秒）")
    reconnect_interval: float = Field(300.0, description="重连间隔（秒）")
    max_reconnect_attempts: int = Field(5, description="最大重连次数")


    @root_validator(skip_on_failure=True)
    def validate_backend(cls, values):
        if values.get("backend") == "xttrader" and not values.get("qmt_path"):
            raise ValueError("xttrader 账号必须提供 qmt_path")
        if values.get("backend") == "ipc" and not re.fullmatch(
                r"[A-Za-z0-9_-]{1,64}", values.get("account_id", "")):
            raise ValueError("IPC 账号格式无效")
        return values


class AccountStatusResponse(BaseModel):
    account_id: str
    connected: bool
    reconnecting: bool
    reconnect_attempts: int
    last_ping_ok_time: Optional[float]
    connected_at: Optional[float]
    xtdata_available: bool
    xttrader_available: bool


# ---------------------------------------------------------------------------
# 交易操作
# ---------------------------------------------------------------------------

class OrderRequest(BaseModel):
    stock_code: str = Field(..., description="证券代码，如 000001.SZ")
    order_type: Literal[23, 24] = Field(..., description="委托类型：23=买入，24=卖出")
    order_volume: conint(strict=True, gt=0) = Field(..., description="委托数量（股）")
    price_type: conint(strict=True) = Field(11, description="报价类型：11=限价")
    price: float = Field(..., ge=0, allow_inf_nan=False, description="委托价格")
    strategy_name: str = Field("", description="策略名称")
    order_remark: str = Field("", description="备注")
    request_id: Optional[str] = Field(None, max_length=128)

    @root_validator(skip_on_failure=True)
    def validate_order(cls, values):
        if values.get("price_type") == 11 and values.get("price", 0) <= 0:
            raise ValueError("限价委托价格必须大于零")
        request_id = values.get("request_id")
        if request_id is not None and not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", request_id):
            raise ValueError("request_id 格式无效")
        return values


class OrderResponse(BaseModel):
    order_id: int


class CancelOrderResponse(BaseModel):
    result: int  # 0=成功，非0=失败


# ---------------------------------------------------------------------------
# 行情操作
# ---------------------------------------------------------------------------

class DownloadHistoryRequest(BaseModel):
    account_id: str
    stock_code: str
    period: str = Field("1d", description="周期：1d, 1h, 30m 等")
    start_time: str = Field("20200101", description="开始时间 YYYYMMDD")
    end_time: str = Field("", description="结束时间 YYYYMMDD，空=今天")


# ---------------------------------------------------------------------------
# 指标
# ---------------------------------------------------------------------------

class MetricsResponse(BaseModel):
    total_calls: int
    success_calls: int
    error_calls: int
    timeout_calls: int
    error_rate: float
    avg_latency_ms: float
    p50_latency_ms: float
    p95_latency_ms: float
    last_error_time: Optional[float]
    last_error_msg: str
    uptime_seconds: float
    ops: Dict[str, Dict[str, int]]


# ---------------------------------------------------------------------------
# 健康检查
# ---------------------------------------------------------------------------

class HealthResponse(BaseModel):
    monitor_running: bool
    accounts: Dict[str, AccountStatusResponse]
