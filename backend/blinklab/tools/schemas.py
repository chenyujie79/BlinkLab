"""工具 JSON Schema 定义（前端 agent-runner.js 同步移植到后端）。

LangGraph plan 节点生成的 tool_call 必须符合这些 schema；
WebSocket 前端回传的 tool_result 也必须符合 ToolResult schema。
"""
from __future__ import annotations

from typing import Any, Literal, Optional
from pydantic import BaseModel, Field, ConfigDict


# --------------------------------------------------------------------------- #
# 公共：工具调用信封
# --------------------------------------------------------------------------- #
class ToolCall(BaseModel):
    """一个工具调用（从 plan.plan_steps 里出来的单条）。"""
    step_id: Optional[str] = None
    tool_name: str
    args: dict[str, Any] = {}


class WireSpec(BaseModel):
    from_pin: str = Field(..., description='起始引脚，如 "mcu.d13" 或 "led_1.anode"')
    to_pin: str = Field(..., description='目标引脚')
    label: Optional[str] = None


class ComponentRef(BaseModel):
    """元件引用：{component_id, pin_id} 别名字符串也可接受，服务端不校验——前端 canvas-engine 自己解析。"""
    component_id: Optional[str] = None
    pin_id: Optional[str] = None
    alias: Optional[str] = None     # 如 "mcu" / "VCC" / "GND"


# --------------------------------------------------------------------------- #
# 1. addComponent
# --------------------------------------------------------------------------- #
class AddComponentArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    componentType: str = Field(..., description='元件类型标识，必须在元件目录中存在')
    allowDuplicate: bool = Field(False, description='同类型已存在时是否再放一个（默认复用）')
    position: Optional[dict[str, float]] = Field(None, description='画布坐标 {x, y}；不填则自动布局')


class AddComponentResult(BaseModel):
    status: Literal["ok", "error"]
    id: Optional[str] = None
    name: Optional[str] = None
    pins: Optional[list[dict]] = None
    message: Optional[str] = None


# --------------------------------------------------------------------------- #
# 2. wireComponents
# --------------------------------------------------------------------------- #
class WireSpecFull(BaseModel):
    # 接受两种命名风格：from_pin (snake_case) 或 fromPin (camelCase)
    from_pin: str = Field(..., validation_alias="from_pin")
    to_pin: str = Field(..., validation_alias="to_pin")
    label: Optional[str] = None
    model_config = ConfigDict(populate_by_name=True)


class WireComponentsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    wires: list[WireSpecFull] = Field(..., min_length=1, description='一次接多条线')


class WireComponentsResult(BaseModel):
    status: Literal["ok", "error", "partial"]
    created: list[str] = []    # 新建连线 id 列表
    errors: list[str] = []


# --------------------------------------------------------------------------- #
# 3. validateWiring
# --------------------------------------------------------------------------- #
class ValidateWiringArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ValidateWiringResult(BaseModel):
    status: Literal["ok", "error"]
    ok: bool = True
    errors: list[dict] = []      # {code, message, wire_id?}
    warnings: list[dict] = []


# --------------------------------------------------------------------------- #
# 4. removeWire
# --------------------------------------------------------------------------- #
class RemoveWireArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    wireIds: list[str] = Field(..., min_length=1)


class RemoveWireResult(BaseModel):
    status: Literal["ok", "error"]
    removed: list[str] = []


# --------------------------------------------------------------------------- #
# 5. fixWiring
# --------------------------------------------------------------------------- #
class FixAction(BaseModel):
    action: Literal["remove", "rewire", "add_component", "remove_component"]
    target: Optional[str] = None
    params: Optional[dict[str, Any]] = None


class FixWiringArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    actions: list[FixAction] = Field(..., min_length=1)


class FixWiringResult(BaseModel):
    status: Literal["ok", "error", "partial"]
    applied: int = 0
    failed: list[dict] = []


# --------------------------------------------------------------------------- #
# 6. removeComponent（工具层自用，前端 canvas-engine 原生支持）
# --------------------------------------------------------------------------- #
class RemoveComponentArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    componentId: str


class RemoveComponentResult(BaseModel):
    status: Literal["ok", "error"]


# --------------------------------------------------------------------------- #
# 7. generateCode
# --------------------------------------------------------------------------- #
class GenerateCodeArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: Optional[str] = None          # 完整代码全文（前端据此写入代码框）
    requirement: Optional[str] = None
    platform: Optional[str] = None


class GenerateCodeResult(BaseModel):
    status: Literal["ok", "error"]
    code: Optional[str] = None
    language: Optional[str] = None


# --------------------------------------------------------------------------- #
# 最终回传统一信封
# --------------------------------------------------------------------------- #
class ToolResult(BaseModel):
    """前端执行工具后的统一回传格式。"""
    tool_name: str
    args: dict[str, Any] = {}
    status: Literal["ok", "error", "partial"]
    canvas_state: Optional[dict[str, Any]] = None  # 执行后完整画布快照
    output: Optional[str] = None                    # 工具输出（如 generateCode 的代码）
    error: Optional[str] = None
    # 可选：结构化结果（每个工具自己的 typed result 也可以塞这里）
    structured: Optional[dict[str, Any]] = None


# --------------------------------------------------------------------------- #
# canvas_state 完整结构（给前端/后端共享的"画布快照"schema）
# --------------------------------------------------------------------------- #
class CanvasComponent(BaseModel):
    id: str
    type: str
    name: str
    x: float = 0
    y: float = 0
    width: float = 60
    height: float = 60
    pins: list[dict[str, Any]] = []
    params: dict[str, Any] = {}


class CanvasWire(BaseModel):
    id: str
    from_pin: str        # "mcu.d13" 或 "led_1.anode"
    to_pin: str
    label: Optional[str] = None
    color: Optional[str] = None


class CanvasState(BaseModel):
    components: list[CanvasComponent] = []
    wires: list[CanvasWire] = []
    board: Optional[dict[str, Any]] = None           # 当前开发板
    selected_component_ids: list[str] = []


# --------------------------------------------------------------------------- #
# 8. getCanvasState（查询工具，不修改画布）
# --------------------------------------------------------------------------- #
class GetCanvasStateArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class GetCanvasStateResult(BaseModel):
    status: Literal["ok", "error"]
    components: list[dict] = []
    wires: list[dict] = []
    board: Optional[dict[str, Any]] = None


# --------------------------------------------------------------------------- #
# 注册表：工具名 → (ArgsSchema, ResultSchema)
# --------------------------------------------------------------------------- #
TOOL_REGISTRY: dict[str, tuple[type[BaseModel], type[BaseModel]]] = {
    "addComponent":   (AddComponentArgs,   AddComponentResult),
    "wireComponents": (WireComponentsArgs,  WireComponentsResult),
    "validateWiring":(ValidateWiringArgs,  ValidateWiringResult),
    "removeWire":     (RemoveWireArgs,     RemoveWireResult),
    "fixWiring":      (FixWiringArgs,      FixWiringResult),
    "removeComponent":(RemoveComponentArgs, RemoveComponentResult),
    "generateCode":   (GenerateCodeArgs,   GenerateCodeResult),
    "getCanvasState": (GetCanvasStateArgs, GetCanvasStateResult),
}


def validate_tool_call(tool_name: str, args: dict[str, Any]) -> Optional[dict]:
    """校验某个 tool_call 的 args 是否符合 schema。

    返回 None = 通过；返回 dict = 错误描述。
    """
    pair = TOOL_REGISTRY.get(tool_name)
    if pair is None:
        return {"error": f"unknown tool: {tool_name}", "known": list(TOOL_REGISTRY.keys())}
    args_schema, _ = pair
    try:
        args_schema.model_validate(args)
        return None
    except Exception as exc:
        return {"error": str(exc)}
