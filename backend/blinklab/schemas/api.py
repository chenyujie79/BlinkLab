"""API 请求/响应 schema。

所有对外接口都走 Pydantic 校验，长度 / 空值边界在这里收敛，
不把脏数据直接冲进 LangGraph 工作流。
"""
from __future__ import annotations

from typing import Any, Optional
from pydantic import BaseModel, Field


# --------------------------------------------------------------------------- #
# REST /chat 接口
# --------------------------------------------------------------------------- #
class ChatRequest(BaseModel):
    """用户发起一轮对话。"""
    thread_id: str = Field(..., min_length=1, max_length=128, description="会话唯一标识，前端自己生成")
    user_message: str = Field(..., min_length=1, max_length=4000, description="用户输入")
    canvas_state: Optional[dict[str, Any]] = Field(None, description="当前画布 JSON（可选，首次可为空）")
    task_type: str = Field("generic", pattern="^(generic|code|wiring|code_wiring)$")


class ToolCallResult(BaseModel):
    """工具调用的回传结构。"""
    tool_name: str
    args: dict[str, Any]
    status: str = Field(..., pattern="^(ok|error)$")
    canvas_state: Optional[dict[str, Any]] = None
    output: Optional[str] = None
    error: Optional[str] = None


class ChatResponse(BaseModel):
    """LangGraph 跑完一轮后的响应。"""
    reply: str
    step_log: list[dict[str, Any]] = []
    canvas_state: Optional[dict[str, Any]] = None
    fix_rounds: int = 0
    token_usage: dict[str, int] = {}
    cost_estimated: float = 0.0
    checkpoint_id: Optional[str] = None


# --------------------------------------------------------------------------- #
# 账号 / BYOK
# --------------------------------------------------------------------------- #
class RegisterRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=32)
    password: str = Field(..., min_length=8, max_length=128)
    invite_code: str = Field(..., min_length=1, max_length=128)


class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=32)
    password: str = Field(..., min_length=1, max_length=128)


class LLMKeyRequest(BaseModel):
    provider: str = Field(
        "openai_compatible",
        pattern="^(openai|deepseek|openai_compatible|qwen|anthropic)$",
    )
    base_url: str = Field("", max_length=512)
    model: str = Field(..., min_length=1, max_length=128)
    api_key: str = Field(..., min_length=8, max_length=512)


# --------------------------------------------------------------------------- #
# WebSocket 消息协议（JSON over WS）
# --------------------------------------------------------------------------- #
class WSMessage(BaseModel):
    """前后端统一 WS 消息信封。type 字段是事件类型。"""
    type: str = Field(..., description="事件类型: user_message / tool_result / heartbeat / ack / error")
    thread_id: str = Field(..., min_length=1, max_length=128)
    payload: dict[str, Any] = {}


# ---- 事件类型常量 ----
class WSEvent:
    # 前端 → 后端
    USER_MESSAGE = "user_message"     # payload: { text, canvas_state?, task_type? }
    TOOL_RESULT  = "tool_result"      # payload: { tool_name, args, status, canvas_state, output?, error? }
    HEARTBEAT    = "heartbeat"        # payload: {}

    # 后端 → 前端
    AGENT_THINKING = "agent_thinking"   # payload: { node }
    STEP_LOG       = "step_log"         # payload: { step, detail }
    NEED_TOOL      = "need_tool"        # payload: { tool_name, args, tool_id }  ← 后端请求前端执行
    AGENT_DONE     = "agent_done"        # payload: { reply, canvas_state, token_usage, cost }
    AGENT_ERROR    = "agent_error"       # payload: { message }
    HEARTBEAT_ACK  = "heartbeat_ack"     # payload: {}
    ACK            = "ack"               # payload: { received_type }
