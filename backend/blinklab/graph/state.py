"""LangGraph State 定义。

⚠️ reducer 语义必须显式标注：
  - Annotated[list, operator.add] = 追加（并行结果 / 审计日志）
  - 无 reducer = 覆盖（快照 / 决策驱动字段，不能累加）
  - Annotated[dict, ...] = 合并（字典字段增量合并）

参考 ExperienceRecall 教训：
  - stepLog 是审计流 → 追加
  - canvas_snapshot / plan / reply / tool_results / errors 是状态快照 → 覆盖
  - 覆盖型字段避免多轮对话串上一轮的数据
"""
from __future__ import annotations

import operator
from typing import Any, Annotated, Optional

from langchain_core.messages import BaseMessage
from langgraph.graph.message import add_messages
from typing_extensions import TypedDict


def _merge_dicts(a: dict, b: dict) -> dict:
    """字典增量合并 reducer：b 覆盖 a 的同名 key，a 中独有 key 保留。"""
    out = dict(a)
    out.update(b)
    return out


# --------------------------------------------------------------------------- #
# 主 State：整个图的工作记忆（随图流转，不持久化）
# --------------------------------------------------------------------------- #
class AgentState(TypedDict, total=False):
    """LangGraph 单图 State。所有字段可选（partial=True，graph 可按需写入）。

    字段来源标注：
      📥 输入（来自 user / 前端）
      🧠 analyze 节点生成
      📋 plan 节点生成
      🔧 act 节点生成（工具调用）
      👁 observe 节点写入（工具执行结果）
      ✅ collect_validation 节点生成
      💬 respond 节点生成（最终回复 + 写入长期记忆）
    """

    # ====== 📥 输入 ======
    thread_id: str                    # 会话 id（checkpointer 用）
    task_type: str                    # code / wiring / code_wiring / generic
    user_message: str                 # 用户原始输入
    canvas_snapshot: Optional[dict]   # 前端传来的画布 JSON（首次可为空）

    # ====== 🔄 LangGraph 标准消息流（自动 reducer = add_messages）======
    messages: Annotated[list[BaseMessage], add_messages]

    # ====== 🧠 analyze 节点产出 ======
    analysis: dict                    # 任务分析 JSON（意图 flags、目标、约束）
    intent: dict                      # 意图：{build, validate, code} 三个布尔
    long_term_memories_loaded: dict   # 从 user_prefs + project_facts + episodes 读回来的合并 dict

    # ====== 📋 plan 节点产出 ======
    plan: dict                        # 执行计划 JSON（步骤数组，每步一个 tool_call）

    # ====== 🔧 act / 👁 observe / ✅ validate ======
    tool_calls_pending: list[dict]    # act 生成的待执行工具调用（覆盖：一批一批）
    tool_results: list[dict]          # 👁 observe 写入本轮工具结果（覆盖，避免跨轮串数据）
    errors: list[dict]                # ✅ 规则校验发现的问题（覆盖）
    validation_errors: list[dict]     # 覆盖：本轮规则校验结果（避免跨轮累加）
    validation_ran: bool              # 本轮是否真正执行了 validateWiring

    # ====== 🛠 repair / 💬 respond ======
    canvas_final: Optional[dict]      # 覆盖：最终画布快照（observe / repair 写入）
    reply: str                        # 覆盖：最终给用户的回答
    step_log: Annotated[list[dict], operator.add]  # 💬 respond 汇总 stepLog（追加）

    # ====== 📊 Token / 成本 ======
    tokens_total: int                 # 覆盖：本任务已用 token 总数（LLM Gateway 维护）
    cost_estimated: float             # 覆盖：估算成本（LLM Gateway 维护）

    # ====== 🔁 路由控制 ======
    retry_count: int                  # 覆盖：当前 repair 轮数（<= 3 才继续）
    is_done: bool                     # 覆盖：图是否可以走 END


# --------------------------------------------------------------------------- #
# 辅助：State 初始化工具
# --------------------------------------------------------------------------- #
def empty_state() -> AgentState:
    """构造一个干净的初始 State（用于新会话）。"""
    return AgentState(
        retry_count=0,
        is_done=False,
    )


def initial_state(thread_id: str, user_message: str, task_type: str = "generic",
                  canvas_snapshot: Optional[dict] = None) -> AgentState:
    """带输入的初始化。"""
    s = empty_state()
    s.update({
        "thread_id": thread_id,
        "user_message": user_message,
        "task_type": task_type,
        "canvas_snapshot": canvas_snapshot,
    })
    return s
