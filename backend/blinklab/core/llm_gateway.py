"""LLM 统一网关。
- 直接实例化各 provider 的 LangChain chat model（langchain-openai / langchain-anthropic）
- async + 指数退避重试（最多 2 次）
- 每次调用提取 usage（input_tokens / output_tokens / cost 估算）
- 成本护栏 + Token 预算（单轮 + 任务累计）
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Any, Optional

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import BaseMessage

from .config import Settings, get_settings
from blinklab.security.url_guard import validate_base_url

logger = logging.getLogger(__name__)


# --------------------------------------------------------------------------- #
# Provider → LangChain ChatModel 构造器映射
# --------------------------------------------------------------------------- #
def _build_model(
    provider: str,
    model: str,
    api_key: str,
    base_url: str,
    timeout: float = 30.0,
    temperature: float = 0.1,
) -> BaseChatModel:
    """构造一个 LangChain chat model。"""
    p = provider.lower()

    if p in ("openai", "deepseek", "openai_compatible", "qwen"):
        # OpenAI 协议兼容（deepseek / 通义 / 本地 Ollama 等）
        from langchain_openai import ChatOpenAI

        kwargs: dict[str, Any] = dict(
            model=model,
            api_key=api_key,
            temperature=temperature,
            timeout=timeout,
        )
        if base_url:
            kwargs["base_url"] = base_url.rstrip("/")
        return ChatOpenAI(**kwargs)

    if p == "anthropic":
        from langchain_anthropic import ChatAnthropic

        kwargs = dict(
            model=model,
            api_key=api_key,
            temperature=temperature,
            timeout=timeout,
        )
        if base_url:
            kwargs["base_url"] = base_url.rstrip("/")
        return ChatAnthropic(**kwargs)

    raise ValueError(f"未支持的 LLM provider: {provider}")


# --------------------------------------------------------------------------- #
# Token 近似估算器（不依赖 tiktoken，避免额外重依赖）
# --------------------------------------------------------------------------- #
def _approx_token_count(text: str) -> int:
    """粗略估算 token 数。英文字符 ≈ 4 char/token，中文 ≈ 1.5 char/token。"""
    if not text:
        return 0
    chinese = sum(1 for c in text if "\u4e00" <= c <= "\u9fff")
    english = len(text) - chinese
    return int(chinese / 1.5 + english / 4) + 1  # +1 给边界误差


def _messages_token_estimate(messages: list[BaseMessage]) -> int:
    """累计所有 message 的近似 token。"""
    total = 0
    for m in messages:
        content = m.content if isinstance(m.content, str) else str(m.content)
        total += _approx_token_count(content) + 4  # 每条 role header + 换行 ≈ 4 token
    return total


# --------------------------------------------------------------------------- #
# 每次调用的详细日志结构
# --------------------------------------------------------------------------- #
@dataclass
class CallResult:
    """一次 LLM 调用的完整结果 + 统计 + 预算状态。"""
    message: BaseMessage
    input_tokens: int
    output_tokens: int
    total_tokens: int
    latency_ms: float
    cost_estimated: float  # 按 provider 单价的粗略估算，主要用于护栏
    provider: str
    model: str
    retries: int = 0
    # ---- 新增：预算状态 ----
    budget_used: int = 0          # 任务累计已用 token（本任务范围内）
    budget_remaining: int = 0     # 任务剩余预算
    budget_percent: float = 0.0   # 已用百分比 0~100
    cost_limit: float = 0.0
    cost_used: float = 0.0

    @property
    def budget_warning(self) -> bool:
        """已用 > 80% 预算 → 需要节点降级（plan 限步数、respond 精简）。"""
        return self.budget_percent >= 80.0

    def to_dict(self) -> dict:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "total_tokens": self.total_tokens,
            "latency_ms": round(self.latency_ms, 1),
            "cost_estimated": round(self.cost_estimated, 5),
            "provider": self.provider,
            "model": self.model,
            "retries": self.retries,
            # 预算信息
            "budget": {
                "used": self.budget_used,
                "remaining": self.budget_remaining,
                "percent": round(self.budget_percent, 1),
                "warning": self.budget_warning,
            },
            "cost": {
                "used": round(self.cost_used, 5),
                "limit": self.cost_limit,
            },
        }


# --------------------------------------------------------------------------- #
# 网关实例（单例）
# --------------------------------------------------------------------------- #
class LLMGateway:
    """封装主模型 + fallback，提供带重试/预算/成本护栏的调用方法。

    用法：
        gw = LLMGateway.from_settings()
        result = await gw.ainvoke(messages)
        print(result.total_tokens, result.latency_ms)
    """

    _instance: Optional["LLMGateway"] = None

    def __init__(
        self,
        primary: Optional[BaseChatModel],
        settings: Settings,
        fallback: Optional[BaseChatModel] = None,
    ) -> None:
        self.primary = primary
        self.fallback = fallback
        self.settings = settings

        # provider 名称（从 settings 取，给日志用）
        self.provider = settings.llm_provider
        self.model = settings.llm_model

        # ---- 会话级累计（成本护栏 + token 预算）----
        self._session_input_tokens = 0
        self._session_output_tokens = 0
        self._session_cost = 0.0
        self._session_task_type: str = "generic"

        # ---- 单价估算（USD，一期粗估，够护栏用）----
        # deepseek-chat: 输入 $0.27/M, 输出 $1.10/M (2026 价)
        # 换算成人民币 ≈ *7.2，但护栏用元，所以我们自己估
        self._price_per_m_input = 1.944   # 元/M input
        self._price_per_m_output = 7.92   # 元/M output

        # 最近一次调用失败的真实异常（用于把厂商错误透传给前端）
        self._last_call_error: Optional[Exception] = None

    @classmethod
    def from_settings(cls, settings: Optional[Settings] = None) -> "LLMGateway":
        """工厂：从 Settings 构造网关。全局单例。"""
        settings = settings or get_settings()
        # BYOK 部署可以完全不配置服务器 Key；此时全局网关只保留配置信息，
        # /ready 会返回 not_ready，但用户自己的 Key 仍然可以正常调用。
        primary = None
        if (settings.llm_api_key or "").strip():
            primary = _build_model(
                provider=settings.llm_provider,
                model=settings.llm_model,
                api_key=settings.llm_api_key,
                base_url=settings.llm_base_url,
            )
        fallback = None
        if settings.llm_fallback_provider and settings.llm_fallback_api_key:
            fallback = _build_model(
                provider=settings.llm_fallback_provider,
                model=settings.llm_fallback_model or settings.llm_model,
                api_key=settings.llm_fallback_api_key,
                base_url=settings.llm_fallback_base_url or settings.llm_base_url,
            )
        inst = cls(primary, settings, fallback)
        cls._instance = inst
        return inst

    @classmethod
    def instance(cls) -> "LLMGateway":
        """获取或懒创建全局实例。"""
        if cls._instance is None:
            cls._instance = cls.from_settings()
        return cls._instance

    @classmethod
    def from_user_key(
        cls,
        api_key: str,
        provider: str,
        base_url: str | None,
        model: str,
        settings: Optional[Settings] = None,
    ) -> "LLMGateway":
        """BYOK：用某个用户自己的 Key 构造一次性网关。

        - 不注册为全局单例，避免串到其他用户
        - 不使用 fallback（绝不回退到服务器额度）
        - 每次运行前调用 reset_session_budget() 独立计费
        """
        settings = settings or get_settings()
        provider = (provider or settings.llm_provider or "openai_compatible").strip()
        model = (model or "").strip()
        if not api_key:
            raise ValueError("用户模型 Key 为空")
        if not model:
            raise ValueError("用户未指定模型名")

        # 运行期只做字面 IP 校验（不做 DNS，避免阻塞事件循环）；
        # 保存时已经在 REST 端点做过完整 DNS 校验。
        safe_base_url = validate_base_url(
            base_url or "",
            allow_private=settings.dev_mode,
            resolve=False,
        )

        primary = _build_model(
            provider=provider,
            model=model,
            api_key=api_key,
            base_url=safe_base_url,
        )
        inst = cls(primary, settings, fallback=None)
        inst.provider = provider
        inst.model = model
        return inst

    # ---- 预算 / 成本 检查 ----
    def _check_budget(self, estimated_input: int, task_type: str) -> None:
        """在调用前检查单轮 + 任务累计预算是否足够。"""
        if estimated_input > self.settings.token_budget_per_turn:
            raise BudgetExceeded(
                f"输入 {estimated_input} token 超过单轮预算 {self.settings.token_budget_per_turn}"
            )

        budget_map = {
            "code": self.settings.token_budget_task_code,
            "wiring": self.settings.token_budget_task_wiring,
            "code_wiring": self.settings.token_budget_task_code_wiring,
        }
        remaining = budget_map.get(task_type, 600000) - self._session_input_tokens - self._session_output_tokens
        if estimated_input > remaining:
            raise BudgetExceeded(
                f"剩余任务预算 {remaining} token 不足以容纳本次输入 {estimated_input}"
            )

        if self._session_cost > self.settings.cost_limit_per_task:
            raise CostExceeded(
                f"本任务已花费 {self._session_cost:.4f} 元，超过护栏上限 {self.settings.cost_limit_per_task}"
            )

    def reset_session_budget(self, task_type: str = "generic") -> None:
        """每个新任务开始前调用，重置累计。"""
        self._session_input_tokens = 0
        self._session_output_tokens = 0
        self._session_cost = 0.0
        self._session_task_type = task_type

    # ---- 核心调用：带重试 ----
    async def ainvoke(
        self,
        messages: list[BaseMessage],
        task_type: str = "generic",
        temperature: float = 0.1,
        **kwargs: Any,
    ) -> CallResult:
        """异步调用 LLM，自动重试 + 预算检查 + fallback。"""
        if self.primary is None:
            raise LLMKeyMissing(
                "未配置服务器 LLM Key（BYOK 模式下仅使用用户自己的 Key）"
            )
        estimated_input = _messages_token_estimate(messages)
        self._check_budget(estimated_input, task_type)

        # ---- 主模型 ----
        self._last_call_error = None
        result = await self._call_with_retry(
            self.primary, messages, temperature, **kwargs
        )
        if result is not None:
            result.provider = self.provider
            result.model = self.model

        # ---- 若主模型失败且有 fallback ----
        if result is None and self.fallback is not None:
            logger.warning("主模型失败，尝试 fallback")
            result = await self._call_with_retry(
                self.fallback, messages, temperature, **kwargs
            )
            if result is not None:
                result.provider = f"{self.provider}→fallback"
                result.model = self.settings.llm_fallback_model or self.model

        if result is None:
            reason = f"：{self._last_call_error}" if self._last_call_error else ""
            raise LLMCallError(f"主模型 + fallback 均失败{reason}")

        # ---- 更新累计 ----
        self._session_input_tokens += result.input_tokens
        self._session_output_tokens += result.output_tokens
        self._session_cost += result.cost_estimated

        # ---- 填充预算状态 ----
        budget_map = {
            "code": self.settings.token_budget_task_code,
            "wiring": self.settings.token_budget_task_wiring,
            "code_wiring": self.settings.token_budget_task_code_wiring,
        }
        total_budget = budget_map.get(task_type, 600000)
        used = self._session_input_tokens + self._session_output_tokens
        result.budget_used = used
        result.budget_remaining = max(0, total_budget - used)
        result.budget_percent = (used / total_budget * 100) if total_budget > 0 else 0.0
        result.cost_limit = self.settings.cost_limit_per_task
        result.cost_used = self._session_cost

        # ---- 预算告警（> 80%）----
        if result.budget_percent >= 80.0:
            logger.warning(
                "⚠️ 预算告警: 已用 %d/%d (%.1f%%)，节点应降级",
                used, total_budget, result.budget_percent,
            )

        logger.info(
            "LLM call done: model=%s total=%d latency=%.0fms cost=%.5f retries=%d budget=%.1f%%",
            result.model, result.total_tokens, result.latency_ms,
            result.cost_estimated, result.retries, result.budget_percent,
        )
        return result

    # ------------------------------------------------------------------ #
    # JSON 结构化输出（带自动 retry）
    # ------------------------------------------------------------------ #
    async def ainvoke_json(
        self,
        messages: list[BaseMessage],
        task_type: str = "generic",
        max_json_retries: int = 1,
        temperature: float = 0.1,
        strip_code_fence: bool = True,
    ) -> tuple[dict[str, Any] | list[Any], CallResult]:
        """调用 LLM 并解析 JSON 输出。如果返回的不是合法 JSON，自动带修正 prompt 重试。

        返回 (parsed_json, call_result)。
        超过 max_json_retries 次仍失败时，抛出 JSONParseError。
        """
        import json as _json
        from langchain_core.messages import HumanMessage, SystemMessage

        call_result: Optional[CallResult] = None
        last_exception: Optional[Exception] = None

        attempt = 0
        while attempt <= max_json_retries:
            call_result = await self.ainvoke(messages, task_type=task_type, temperature=temperature)
            raw = call_result.message.content.strip()

            # 剥离 ```json ... ``` 包裹
            if strip_code_fence and raw.startswith("```"):
                parts = raw.split("```")
                if len(parts) >= 2:
                    raw = parts[1]
                    if raw.startswith("json") or raw.startswith("JSON"):
                        raw = raw[4:]
                    raw = raw.strip()

            try:
                parsed = _json.loads(raw)
                logger.debug("JSON 解析成功 (尝试 %d)", attempt + 1)
                return parsed, call_result
            except _json.JSONDecodeError as exc:
                last_exception = exc
                logger.warning(
                    "JSON 解析失败 (尝试 %d/%d): %s  output片段: %s",
                    attempt + 1, max_json_retries + 1, exc, raw[:80],
                )

            # 构造修正 prompt：把"上次输出 + 错误"丢回去，要求严格 JSON
            correction_msg = HumanMessage(content=(
                f"⚠️ 上一次输出不是合法 JSON：\n\n"
                f"你的上次输出：\n{raw[:500]}\n\n"
                f"解析错误：{exc}\n\n"
                f"请**只**输出一个合法的 JSON 对象（不要 markdown、不要解释文字、不要 ``` 包裹）。"
            ))

            # 重新构造 messages：原来的 + 修正提示
            new_messages = list(messages) + [correction_msg]
            messages = new_messages
            attempt += 1

        # 全部重试用尽
        assert last_exception is not None
        assert call_result is not None
        raise JSONParseError(
            f"JSON 解析失败（已重试 {max_json_retries + 1} 次）: {last_exception}\n"
            f"最终输出片段: {call_result.message.content[:200]}"
        )

    # ------------------------------------------------------------------ #
    # 内部：带退避重试的原子调用
    # ------------------------------------------------------------------ #
    async def _call_with_retry(
        self,
        model: BaseChatModel,
        messages: list[BaseMessage],
        temperature: float,
        max_retries: int = 2,
        **kwargs: Any,
    ) -> Optional[CallResult]:
        """指数退避重试。首次失败等 1s，第二次等 2s。"""
        last_exc: Optional[Exception] = None
        for attempt in range(max_retries + 1):
            start = time.perf_counter()
            try:
                msg = await model.ainvoke(messages, temperature=temperature, **kwargs)
                latency_ms = (time.perf_counter() - start) * 1000

                # ---- 提取 usage ----
                usage = getattr(msg, "usage_metadata", None) or {}
                input_tokens = usage.get("input_tokens", 0)
                output_tokens = usage.get("output_tokens", 0)
                if not input_tokens:
                    input_tokens = _messages_token_estimate(messages)

                cost = (
                    input_tokens / 1_000_000 * self._price_per_m_input
                    + output_tokens / 1_000_000 * self._price_per_m_output
                )

                return CallResult(
                    message=msg,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    total_tokens=input_tokens + output_tokens,
                    latency_ms=latency_ms,
                    cost_estimated=cost,
                    provider=self.provider,
                    model=self.model,
                    retries=attempt,
                )
            except Exception as exc:
                last_exc = exc
                # 4xx 是客户端错误（Key 无效 / 模型名不支持 / 无权限 / 余额不足），
                # 重试无意义，立即返回真实错误，避免前端长时间“没反应”。
                status = getattr(exc, "status_code", None)
                if status in (400, 401, 402, 403, 404, 422):
                    logger.warning("LLM call failed (non-retryable %s): %s", status, exc)
                    break
                wait = 1.0 * (2 ** attempt)
                logger.warning(
                    "LLM call attempt %d failed: %s (retrying in %.1fs)",
                    attempt + 1, exc, wait,
                )
                await asyncio.sleep(wait)

        self._last_call_error = last_exc
        logger.error("LLM call exhausted all retries: %s", last_exc)
        return None

    @property
    def session_stats(self) -> dict:
        return {
            "input_tokens": self._session_input_tokens,
            "output_tokens": self._session_output_tokens,
            "total_tokens": self._session_input_tokens + self._session_output_tokens,
            "cost_estimated": round(self._session_cost, 6),
            "task_type": self._session_task_type,
            "cost_limit": self.settings.cost_limit_per_task,
        }


# --------------------------------------------------------------------------- #
# 自定义异常
# --------------------------------------------------------------------------- #
class LLMCallError(Exception): """LLM 调用彻底失败。"""
class BudgetExceeded(Exception): """Token 预算超了。"""
class CostExceeded(Exception): """成本护栏超了。"""
class JSONParseError(Exception): """LLM 输出不是合法 JSON（带 retry 后仍失败）。"""
class LLMKeyMissing(Exception): """本次运行未注入用户模型 Key。"""
