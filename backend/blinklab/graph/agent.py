"""LangGraph 主图：BlinkLab Circuit Agent.

职责定位（2026-12 改版）：
  - 用户自己放元件、自己接线
  - Agent 只做两件事：**校验接线** + **按现有接线生成代码**
  - 只有用户明确要求"帮我搭电路/放元件/接线"时，才调用自动接线能力（build 意图）

图流程：
    START ──► analyze ──► plan ──► act ──► observe ──► collect_validation ──► respond ──► END
                (🧠)       (📋)     (🔧)     (👁)          (🧾 规则结果收集)          (💬)

意图驱动：
  analyze 输出 intent = {build, validate, code}
    validate=true  → plan 安排 validateWiring（前端规则引擎判定）
    code=true      → plan 安排 generateCode（按画布真实接线生成）
    build=true     → 才允许 addComponent / wireComponents 等改线工具

校验判定：
  - 以前端 validateWiring（constraintJudge）的返回结果为准
  - LLM 只负责把 violations 翻译成中文建议，不自动改线，不再有 repair 循环

持久化：
  - AsyncSqliteSaver checkpointer（= 会话记忆，跨 thread_id 恢复）
  - respond 节点写长期记忆（episodes / project_facts）
  - analyze 节点读长期记忆（按需 1~2 条历史 episodes）
  - kb_* 表：启动时一次性种子迁移（元件/开发板/电气规则/代码模板）
  - prompts/agent.yaml：所有节点 system prompt 外置版本化

预算保护（每层都卡）：
  - LLM Gateway: ainvoke 前硬卡（单轮 8k / 任务累计 / 成本 ¥1.00）
  - 每个节点 step_log 自动带 budget 百分比
  - budget > 80% 时：plan ≤ 3 步，respond 精简（≤ 500 字）
"""
from __future__ import annotations

import json
import logging
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.graph import StateGraph, END

from blinklab.core.llm_gateway import LLMGateway, JSONParseError, LLMKeyMissing
from blinklab.graph.state import AgentState

logger = logging.getLogger(__name__)


# --------------------------------------------------------------------------- #
# 工具函数
# --------------------------------------------------------------------------- #
def _gw_for(config: RunnableConfig | None) -> LLMGateway:
    """从 RunnableConfig 取本次运行注入的用户网关。

    Key 只放在 config（运行期），绝不放进 AgentState（会被 checkpointer 持久化）。
    """
    cfg = (config or {}).get("configurable") or {}
    gw = cfg.get("llm_gateway")
    if gw is None:
        raise LLMKeyMissing("未注入用户模型 Key，拒绝调用模型")
    return gw
def _messages(state: AgentState, system_prompt: str, user_text: str) -> list:
    from langchain_core.messages import SystemMessage, HumanMessage
    history = state.get("messages", [])
    recent = history[-6:] if len(history) > 6 else history
    return [SystemMessage(content=system_prompt), *recent, HumanMessage(content=user_text)]


def _load_prompt(name: str, **placeholders) -> str:
    from blinklab.prompts.loader import load_prompt
    return load_prompt(name, **placeholders)


async def _call_json_node(
    gw: LLMGateway,
    state: AgentState,
    prompt_name: str,
    placeholders: dict[str, Any],
    task_type: str = "code",
) -> tuple[Any, Any]:
    """统一的 JSON 节点调用：加载 prompt → ainvoke_json → JSON retry → fallback。

    返回 (parsed_json_or_fallback_dict, CallResult)。
    """
    system_prompt = _load_prompt(prompt_name, **placeholders)

    # 拼 user_text 模板（placeholders 里的 user_text 会被直接作为最后一段）
    user_text = placeholders.get("_user_text", "")
    if not user_text:
        # 默认：把所有非系统 placeholders 拼起来
        user_text = "\n".join(f"## {k}\n{v}" for k, v in placeholders.items() if not k.startswith("_"))

    messages = _messages(state, system_prompt, user_text)
    try:
        return await gw.ainvoke_json(messages, task_type=task_type)
    except JSONParseError:
        logger.warning("%s JSON retry 仍失败，fallback", prompt_name)
        call_result = await gw.ainvoke(messages, task_type=task_type)
        return {}, call_result


# --------------------------------------------------------------------------- #
# 🧠 analyze：任务分析 + 长期记忆读取
# --------------------------------------------------------------------------- #
async def node_analyze(state: AgentState, config: RunnableConfig) -> dict:
    gw = _gw_for(config)
    user_msg = state.get("user_message", "")
    canvas = state.get("canvas_snapshot") or {}

    # 读长期记忆
    loaded_memories: dict = {}
    try:
        from blinklab.memory.long_term import load_all_memories
        loaded_memories = load_all_memories(state.get("thread_id", ""), recent_episode_count=2)
    except Exception as exc:
        logger.warning("analyze 加载长期记忆失败（跳过）: %s", exc)

    system_prompt = _load_prompt(
        "analyze",
        long_term_memories=json.dumps(loaded_memories, ensure_ascii=False, indent=2)[:500],
        kb_components="（知识库已种子迁移到 SQLite）",
    )
    user_text = (
        f"用户原始请求：{user_msg}\n\n"
        f"当前画布状态（JSON）：\n{json.dumps(canvas, ensure_ascii=False, indent=2)}"
    )

    messages = _messages(state, system_prompt, user_text)
    try:
        analysis, call_result = await gw.ainvoke_json(messages, task_type=state.get("task_type", "code"))
    except Exception as exc:
        logger.warning("analyze JSON retry 仍失败，fallback: %s", exc)
        call_result = await gw.ainvoke(messages, task_type=state.get("task_type", "code"))
        analysis = {"goal": call_result.message.content[:100],
                    "intent": {"build": False, "validate": False, "code": False}}

    # 意图归一化：缺字段一律 False（宁可不做，也不擅自改用户画布）
    intent = analysis.get("intent") or {}
    intent = {
        "build": bool(intent.get("build", False)),
        "validate": bool(intent.get("validate", False)),
        "code": bool(intent.get("code", False)),
    }
    analysis["intent"] = intent

    logger.info("analyze done: goal=%s intent=%s (budget=%.1f%%)",
                analysis.get("goal", "")[:50], intent, call_result.budget_percent)

    return {
        "analysis": analysis,
        "intent": intent,
        "long_term_memories_loaded": loaded_memories,
        "step_log": [{"step": "analyze", "detail": {"goal": analysis.get("goal"), "intent": intent},
                      "budget": call_result.budget_percent}],
        "messages": [call_result.message],
    }


# --------------------------------------------------------------------------- #
# 📋 plan：生成执行计划
# --------------------------------------------------------------------------- #
async def node_plan(state: AgentState, config: RunnableConfig) -> dict:
    gw = _gw_for(config)
    analysis = state.get("analysis", {})

    system_prompt = _load_prompt("plan")
    user_text = (
        f"分析结果：\n{json.dumps(analysis, ensure_ascii=False, indent=2)}\n\n"
        f"当前画布：\n{json.dumps(state.get('canvas_snapshot'), ensure_ascii=False, indent=2)}"
    )

    messages = _messages(state, system_prompt, user_text)
    try:
        plan, call_result = await gw.ainvoke_json(messages, task_type=state.get("task_type", "code"))
    except Exception as exc:
        logger.warning("plan JSON retry 仍失败，fallback: %s", exc)
        call_result = await gw.ainvoke(messages, task_type=state.get("task_type", "code"))
        plan = {"plan_steps": []}

    steps = plan.get("plan_steps", []) or []

    # ---- 意图护栏：非显式 build 请求，禁止任何改线工具 ----
    intent = state.get("intent") or (state.get("analysis", {}) or {}).get("intent") or {}
    if not intent.get("build"):
        blocked = {"addComponent", "wireComponents", "removeComponent", "removeWire", "fixWiring"}
        before = len(steps)
        steps = [s for s in steps if s.get("tool") not in blocked]
        if len(steps) != before:
            logger.warning("非 build 意图，已过滤 %d 个改线步骤", before - len(steps))

    # ---- 意图护栏：用户没要求校验时，不执行 validateWiring ----
    if not intent.get("validate"):
        before = len(steps)
        steps = [s for s in steps if s.get("tool") != "validateWiring"]
        if len(steps) != before:
            logger.info("用户未要求校验，已移除 %d 个 validateWiring 步骤", before - len(steps))

    # ---- 安全兜底：用户要求校验时，确保 validateWiring 一定被执行 ----
    if intent.get("validate") and not any(s.get("tool") == "validateWiring" for s in steps):
        steps.append({"step_id": "auto_validate", "description": "规则引擎校验接线",
                      "tool": "validateWiring", "args": {}})
        logger.info("用户要求校验但计划遗漏，已自动补 validateWiring")

    # ---- 硬上限 6 步，避免计划过长 ----
    if len(steps) > 6:
        logger.warning("plan 步骤 %d 超过上限，截断为 6", len(steps))
        steps = steps[:6]
    plan["plan_steps"] = steps

    # ---- B5：预算告警降级 > 80% → 最多 3 步 ----
    if call_result.budget_warning and len(steps) > 3:
        logger.warning("⚠️ 预算告警 (%.1f%%)，plan 降级 %d → 3 步", call_result.budget_percent, len(steps))
        steps = steps[:3]
        plan["plan_steps"] = steps

    logger.info("plan done: %d steps (budget=%.1f%%)", len(steps), call_result.budget_percent)

    return {
        "plan": plan,
        "step_log": [{"step": "plan", "detail": f"{len(steps)} 步计划", "budget": call_result.budget_percent}],
        "messages": [call_result.message],
    }


# --------------------------------------------------------------------------- #
# 🔧 act：plan → tool_calls_pending（纯状态）
# --------------------------------------------------------------------------- #
async def node_act(state: AgentState) -> dict:
    plan = state.get("plan", {})
    steps = plan.get("plan_steps", []) or []

    if not steps:
        logger.warning("plan 为空，act 不做事")
        return {"tool_calls_pending": [], "is_done": True, "reply": "(plan 为空，跳过)"}

    pending = [
        {"step_id": s.get("step_id"), "tool_name": s.get("tool"), "args": s.get("args", {})}
        for s in steps
    ]

    logger.info("act: 准备 %d 个工具调用 → observe 执行", len(pending))
    return {
        "tool_calls_pending": pending,
        "step_log": [{"step": "act", "detail": f"准备 {len(pending)} 个工具调用"}],
    }


# --------------------------------------------------------------------------- #
# 👁 observe：WSBridge NEED_TOOL → 等前端 TOOL_RESULT
# --------------------------------------------------------------------------- #
async def node_observe(state: AgentState) -> dict:
    from blinklab.tools.ws_bridge import WSBridge

    pending = state.get("tool_calls_pending", []) or []
    thread_id = state.get("thread_id", "")

    if not pending:
        logger.info("observe: 没有 pending 工具调用，跳过")
        canvas = state.get("canvas_final") or state.get("canvas_snapshot") or {}
        return {"tool_results": [], "canvas_final": canvas}

    bridge = WSBridge.instance()
    results = await bridge.submit_and_wait(thread_id, pending)

    canvas_final = state.get("canvas_snapshot") or {}
    for r in results:
        if r.canvas_state is not None:
            canvas_final = r.canvas_state

    ok_count = sum(1 for r in results if r.status == "ok")
    err_count = sum(1 for r in results if r.status == "error")
    partial_count = sum(1 for r in results if r.status == "partial")
    for i, r in enumerate(results):
        logger.info("  observe result[%d]: tool=%s status=%s error=%s", i, r.tool_name, r.status, r.error)
    logger.info("observe: %d total, %d ok, %d partial, %d error", len(results), ok_count, partial_count, err_count)

    return {
        "tool_results": [r.model_dump() for r in results],
        "canvas_final": canvas_final,
        "step_log": [{"step": "observe", "detail": {"total": len(results), "ok": ok_count, "error": err_count}}],
    }


# --------------------------------------------------------------------------- #
# 🧾 collect_validation：收集规则校验结果（不调 LLM）
# --------------------------------------------------------------------------- #
async def node_collect_validation(state: AgentState) -> dict:
    """以前端 validateWiring（constraintJudge）的返回结果为唯一判定依据。

    LLM 不再参与"是否违规"的判断，只由 respond 节点负责翻译成人话。
    """
    results = state.get("tool_results", []) or []
    violations: list[dict] = []
    ran = False
    code_error = None

    for r in results:
        if not isinstance(r, dict):
            continue
        name = r.get("tool_name")
        structured = r.get("structured") or {}
        if name == "validateWiring":
            ran = True
            v = structured.get("violations") or []
            if isinstance(v, list):
                violations.extend(v)
        elif name == "generateCode" and r.get("status") == "error":
            code_error = r.get("error") or "代码生成失败"

    validation_errors: list[dict] = list(violations)
    if code_error:
        validation_errors.append({"code": "CODE_GEN_ERROR", "message": code_error})

    logger.info("collect_validation: ran=%s violations=%d code_error=%s",
                ran, len(violations), code_error)

    return {
        "validation_errors": validation_errors,
        "validation_ran": ran,
        "step_log": [{"step": "validate", "detail": {"ran": ran, "violations": len(violations)}}],
    }


# --------------------------------------------------------------------------- #
# 💬 respond：最终回复 + 写长期记忆 + 预算告警时精简输出
# --------------------------------------------------------------------------- #
async def node_respond(state: AgentState, config: RunnableConfig) -> dict:
    gw = _gw_for(config)

    all_log = state.get("step_log", []) or []
    # step_log 是追加型 reducer，多轮对话会累积；只取最近 12 条，避免旧轮次干扰
    recent_log = all_log[-12:]
    log_summary = "\n".join(
        f"- [{s.get('step')}] {json.dumps(s.get('detail'), ensure_ascii=False)[:120]}"
        for s in recent_log
    )

    validation_errors = state.get("validation_errors")
    if validation_errors is None:
        validation_errors = state.get("errors", []) or []
    canvas = state.get("canvas_final") or state.get("canvas_snapshot") or {}
    intent = state.get("intent") or (state.get("analysis", {}) or {}).get("intent") or {}
    validation_ran = bool(state.get("validation_ran"))

    # 预算告警时让 respond 精简（≤ 500 字），节省最后一轮 token
    budget_hint = ""
    if state.get("_last_budget_warning"):
        budget_hint = (
            "\n\n⚠️ 当前 token 预算已接近上限（> 80%），请**精简输出**：\n"
            "  - 总字数控制在 500 字以内\n"
            "  - 只讲核心结论\n"
            "  - 代码块精简或省略"
        )

    system_prompt = _load_prompt("respond")

    tool_summary = []
    for r in (state.get("tool_results", []) or []):
        if not isinstance(r, dict):
            continue
        tool_summary.append(
            f"- {r.get('tool_name')}: status={r.get('status')}"
            + (f", error={r.get('error')}" if r.get("error") else "")
        )

    user_text = (
        f"用户原始请求：{state.get('user_message')}\n\n"
        f"识别到的意图：{json.dumps(intent, ensure_ascii=False)}\n\n"
        f"执行过程 step_log：\n{log_summary}\n\n"
        f"工具结果：\n" + ("\n".join(tool_summary) if tool_summary else "（无）") + "\n\n"
        f"规则校验是否执行：{validation_ran}\n"
        f"规则校验问题（来自前端 validateWiring，唯一判定依据）：\n"
        f"{json.dumps(validation_errors, ensure_ascii=False, indent=2)}\n\n"
        f"当前画布：{len(canvas.get('components', [])) if isinstance(canvas, dict) else 0} 元件, "
        f"{len(canvas.get('wires', [])) if isinstance(canvas, dict) else 0} 连线"
        f"{budget_hint}"
    )

    call_result = await gw.ainvoke(
        _messages(state, system_prompt, user_text),
        task_type=state.get("task_type", "code"),
    )

    # T8：写长期记忆（失败不阻断）
    try:
        from blinklab.memory.long_term import save_all_memories
        gw_stats = gw.session_stats
        save_all_memories(
            thread_id=state.get("thread_id", ""),
            summary=call_result.message.content[:800],
            prompt=state.get("user_message", ""),
            token_total=gw_stats["total_tokens"],
            cost_est=gw_stats["cost_estimated"],
        )
    except Exception as exc:
        logger.warning("respond 写长期记忆失败（不阻断）: %s", exc)

    gw_stats = gw.session_stats
    reply = call_result.message.content

    logger.info(
        "respond done: %d validation errors, intent=%s, budget=%.1f%%, cost=%.5f",
        len(validation_errors), intent, call_result.budget_percent, gw_stats["cost_estimated"],
    )

    return {
        "reply": reply,
        "tokens_total": gw_stats["total_tokens"],
        "cost_estimated": gw_stats["cost_estimated"],
        "messages": [call_result.message],
        "step_log": [{"step": "respond", "detail": "生成最终答复", "budget": call_result.budget_percent}],
        "is_done": True,
    }


# --------------------------------------------------------------------------- #
# 路由函数
# --------------------------------------------------------------------------- #
def _route_after_act(state: AgentState) -> str:
    return "observe" if state.get("tool_calls_pending") else "respond"


# --------------------------------------------------------------------------- #
# 图构建
# --------------------------------------------------------------------------- #
def build_graph(checkpointer=None):
    g = StateGraph(AgentState)

    g.add_node("analyze", node_analyze)
    g.add_node("plan", node_plan)
    g.add_node("act", node_act)
    g.add_node("observe", node_observe)
    g.add_node("collect_validation", node_collect_validation)
    g.add_node("respond", node_respond)

    g.set_entry_point("analyze")

    g.add_edge("analyze", "plan")
    g.add_edge("plan", "act")
    g.add_conditional_edges("act", _route_after_act, {"observe": "observe", "respond": "respond"})
    g.add_edge("observe", "collect_validation")
    g.add_edge("collect_validation", "respond")
    g.add_edge("respond", END)

    compiled = g.compile(checkpointer=checkpointer)
    logger.info("LangGraph 6 节点编译完成 (checkpointer=%s)", type(checkpointer).__name__ if checkpointer else None)
    return compiled
