"""WebSocket 桥接层：后端 LangGraph 工具调用 ↔ 前端 canvas-engine 执行。

架构：
  LangGraph act 节点
      │
      ▼
  WSBridge.submit_tool_calls(thread_id, tool_calls)
      │
      ▼  NEED_TOOL 事件推送到前端
      │
      ▼
  前端 canvas-engine.js 执行（addComponent / wireComponents / ...）
      │
      ▼  TOOL_RESULT 回传（带 canvas_state）
      │
      ▼
  WSBridge 唤醒对应 thread_id 的 asyncio.Event
      │
      ▼
  LangGraph observe 节点 await bridge.wait_for_results(thread_id) ← 被唤醒继续

关键数据结构：
  _pending: dict[thread_id, dict[correlation_id, asyncio.Event]]  — 等待中
  _results: dict[thread_id, dict[correlation_id, ToolResult]]     — 已完成
  _ws_clients: dict[thread_id, WebSocket]                          — 连接中的前端

correlation_id = f"{step_id or tool_name}:{hash(args) & 0xffff}"  （一条调用唯一标识）
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Optional

from blinklab.schemas.api import WSEvent, WSMessage
from blinklab.tools.schemas import ToolResult, CanvasState

logger = logging.getLogger(__name__)

# 默认超时（前端应在 15s 内响应单个工具调用；若超时说明画布引擎卡住）
DEFAULT_TOOL_TIMEOUT = 30.0


class WSBridge:
    """单例 WS 桥。每个 thread_id 维护独立的 WS 连接和等待事件。

    用法：
      bridge = WSBridge()

      # 1) 前端连上 → 注册
      bridge.register_ws(thread_id, ws)

      # 2) LangGraph act 节点 → 推送工具调用，await 前端完成
      results = await bridge.submit_and_wait(thread_id, tool_calls, timeout=30.0)

      # 3) 前端执行完 → 回调
      bridge.handle_tool_result(thread_id, correlation_id, ToolResult(...))

      # 4) 前端断开 → 清理
      bridge.unregister_ws(thread_id)
    """

    _instance: Optional["WSBridge"] = None

    def __init__(self) -> None:
        # thread_id → WebSocket
        self._ws_clients: dict[str, Any] = {}
        # thread_id → { correlation_id: asyncio.Event }
        self._pending: dict[str, dict[str, asyncio.Event]] = {}
        # thread_id → { correlation_id: ToolResult }
        self._results: dict[str, dict[str, ToolResult]] = {}
        # thread_id → { correlation_id: created_timestamp } （用于超时）
        self._timestamps: dict[str, dict[str, float]] = {}
        # thread_id → asyncio.Lock （保护 _pending / _results 并发写）
        self._locks: dict[str, asyncio.Lock] = {}

    @classmethod
    def instance(cls) -> "WSBridge":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    # ------------------------------------------------------------------ #
    # WS 客户端注册 / 注销（前端 connect / disconnect 时调用）
    # ------------------------------------------------------------------ #
    def register_ws(self, thread_id: str, ws: Any) -> None:
        self._ws_clients[thread_id] = ws
        self._pending.setdefault(thread_id, {})
        self._results.setdefault(thread_id, {})
        self._timestamps.setdefault(thread_id, {})
        self._locks.setdefault(thread_id, asyncio.Lock())
        logger.info("WSBridge: thread %s registered (%d total)", thread_id, len(self._ws_clients))

    def unregister_ws(self, thread_id: str) -> None:
        self._ws_clients.pop(thread_id, None)
        # 未完成的 pending 全部触发超时
        pending = self._pending.pop(thread_id, {})
        results = self._results.pop(thread_id, {})
        timestamps = self._timestamps.pop(thread_id, {})
        for corr_id, ev in pending.items():
            results[corr_id] = ToolResult(
                tool_name="unknown",
                args={},
                status="error",
                error="frontend disconnected",
            )
            # set 不抛异常（event 多次 set 安全）
            try: ev.set()
            except: pass
        logger.info("WSBridge: thread %s unregistered (%d forced-fail)", thread_id, len(pending))

    # ------------------------------------------------------------------ #
    # LangGraph 调用：提交 + 等待
    # ------------------------------------------------------------------ #
    async def submit_and_wait(
        self,
        thread_id: str,
        tool_calls: list[dict],
        timeout: float = DEFAULT_TOOL_TIMEOUT,
    ) -> list[ToolResult]:
        """推送一批工具调用给前端，等所有结果回来。

        tool_calls: [{"step_id": "s1", "tool_name": "addComponent", "args": {...}}, ...]
        返回：按输入顺序排列的 ToolResult 列表。
        """
        ws = self._ws_clients.get(thread_id)
        if ws is None:
            logger.error("WSBridge: thread %s 没有活跃的 WS 连接 (total registered: %s)",
                         thread_id, list(self._ws_clients.keys()))
            return [ToolResult(
                tool_name=tc.get("tool_name", "unknown"),
                args=tc.get("args", {}),
                status="error",
                error="no frontend connected (WS disconnected)",
            ) for tc in tool_calls]

        logger.info("WSBridge.submit_and_wait: thread=%s tools=%d  current_pending_keys=%s",
                     thread_id, len(tool_calls), list(self._pending.get(thread_id, {}).keys()))

        # 为每条调用生成 correlation_id + Event
        correlation_ids: list[str] = []
        events: list[asyncio.Event] = []

        async with self._locks[thread_id]:
            for tc in tool_calls:
                corr = self._make_correlation_id(tc)
                correlation_ids.append(corr)

                ev = asyncio.Event()
                self._pending[thread_id][corr] = ev
                self._timestamps[thread_id][corr] = time.time()
                self._results[thread_id].setdefault(corr,
                    ToolResult(tool_name=tc["tool_name"], args=tc.get("args", {}), status="error", error="timeout")
                )
                events.append(ev)

        logger.info("WSBridge.submit_and_wait: created %d pending for thread=%s keys=%s",
                     len(correlation_ids), thread_id, correlation_ids)

        # ===== 批量推送优化：一条 WS 消息带所有 steps =====
        # 之前是逐条 await ws.send_text() → N 次 round-trip
        # 现在合并成一次 send_text(BATCH_NEED_TOOL) → 1 次 round-trip
        # 前端收到后按顺序串行执行（保证 addComponent → wireComponents 依赖正确）
        # 但 TOOL_RESULT 还是逐条回传（各自 correlation_id）

        batch_payload = {
            "type": "batch_need_tool",
            "thread_id": thread_id,
            "payload": {
                "steps": [
                    {
                        "tool_name": tc["tool_name"],
                        "args": tc.get("args", {}),
                        "correlation_id": corr,
                        "step_id": tc.get("step_id"),
                    }
                    for tc, corr in zip(tool_calls, correlation_ids)
                ],
                "total": len(tool_calls),
            },
        }

        try:
            await ws.send_text(json.dumps(batch_payload))
            logger.info("WSBridge: BATCH_NEED_TOOL pushed -> %d tools (1 round-trip)", len(tool_calls))
        except Exception as exc:
            logger.error("WSBridge: send BATCH_NEED_TOOL failed: %s", exc)
            # 全部标 error
            async with self._locks[thread_id]:
                for tc, corr in zip(tool_calls, correlation_ids):
                    self._results[thread_id][corr] = ToolResult(
                        tool_name=tc["tool_name"], args=tc.get("args", {}),
                        status="error", error=f"send failed: {exc}",
                    )
                    try: self._pending[thread_id].pop(corr).set()
                    except: pass

        # 全部 await（任一超时则全部继续走，结果里 status=error）
        try:
            await asyncio.wait_for(
                asyncio.gather(*(asyncio.create_task(self._wait_or_timeout(ev, timeout)) for ev in events)),
                timeout=timeout + 2.0,  # 给 gather 本身留 2s 余量
            )
        except asyncio.TimeoutError:
            logger.warning("WSBridge: 等待前端响应超时（thread=%s）", thread_id)

        # 收集结果
        results: list[ToolResult] = []
        async with self._locks[thread_id]:
            for corr in correlation_ids:
                r = self._results[thread_id].pop(corr, None)
                if r is None:
                    tc = tool_calls[correlation_ids.index(corr)]
                    r = ToolResult(
                        tool_name=tc["tool_name"], args=tc.get("args", {}),
                        status="error", error="no result from frontend",
                    )
                    logger.warning("WSBridge: no result for corr=%s tool=%s (status=error)", corr[:20], tc["tool_name"])
                else:
                    logger.info("WSBridge: collected corr=%s tool=%s status=%s", corr[:20], r.tool_name, r.status)
                results.append(r)
                self._timestamps[thread_id].pop(corr, None)
                self._pending[thread_id].pop(corr, None)

        return results

    async def _wait_or_timeout(self, event: asyncio.Event, timeout: float) -> None:
        try:
            await asyncio.wait_for(event.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            # 不抛，让 gather 继续；submit_and_wait 会返回默认 error result
            pass

    # ------------------------------------------------------------------ #
    # 前端回调解码：由 FastAPI /ws/agent handler 调用
    # ------------------------------------------------------------------ #
    def handle_tool_result(self, thread_id: str, correlation_id: str, result: ToolResult) -> None:
        """前端发来一条 TOOL_RESULT（在 WS receive handler 里同步调用）。"""
        # Python GIL + 单线程 asyncio 保证这里和 submit_and_wait 的并发冲突极低，不用加锁
        self._results.setdefault(thread_id, {})[correlation_id] = result
        ev = self._pending.get(thread_id, {}).pop(correlation_id, None)
        if ev is not None:
            ev.set()
            logger.info("WSBridge: tool result collected -> corr=%s tool=%s status=%s",
                        correlation_id[:20], result.tool_name, result.status)
        else:
            logger.warning("WSBridge: TOOL_RESULT for unknown corr %s (pending keys=%s)",
                           correlation_id[:20], list(self._pending.get(thread_id, {}).keys()))

    # ------------------------------------------------------------------ #
    # 前端帮助：从 correlation_id 反推 tool_call 详情（可选）
    # ------------------------------------------------------------------ #
    def get_pending_for_frontend(self, thread_id: str) -> list[dict]:
        """前端需要知道自己还有哪些工具没处理时调用。"""
        return [{"correlation_id": k} for k in self._pending.get(thread_id, {}).keys()]

    # ------------------------------------------------------------------ #
    # util
    # ------------------------------------------------------------------ #
    @staticmethod
    def _make_correlation_id(tool_call: dict) -> str:
        step = tool_call.get("step_id") or tool_call.get("tool_name") or "unknown"
        args_str = json.dumps(tool_call.get("args", {}), sort_keys=True, default=str)
        import hashlib
        h = hashlib.md5(f"{step}:{args_str}".encode()).hexdigest()[:10]
        return f"{step}:{h}"
