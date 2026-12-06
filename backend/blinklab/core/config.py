"""集中式配置加载。pydantic-settings 自动从 .env 和环境变量合并。"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Optional

from pydantic_settings import BaseSettings, SettingsConfigDict

# 项目根（backend/）：基于 __file__ 向上推两级
BASE_DIR = Path(__file__).resolve().parent.parent.parent


class Settings(BaseSettings):
    """全部运行时配置。字段名与 .env key 一一对应（大小写不敏感）。"""

    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ---- LLM ----
    llm_provider: str = "deepseek"
    llm_base_url: str = "https://api.deepseek.com/v1"
    llm_model: str = "deepseek-chat"
    llm_api_key: str = ""

    # 可选 fallback
    llm_fallback_provider: Optional[str] = None
    llm_fallback_base_url: Optional[str] = None
    llm_fallback_model: Optional[str] = None
    llm_fallback_api_key: Optional[str] = None

    # ---- LangGraph 安全加固 ----
    langgraph_strict_msgpack: bool = True

    # ---- 数据 ----
    db_path: str = "./data/blinklab.db"

    # ---- Token 预算（单轮 + 任务累计）----
    token_budget_per_turn: int = 8000
    token_budget_task_code: int = 45000
    token_budget_task_wiring: int = 90000
    token_budget_task_code_wiring: int = 135000

    # ---- 服务 ----
    port: int = 8000
    host: str = "0.0.0.0"
    cors_origins: str = "http://localhost:3000,http://localhost:5173"

    # ---- 鉴权 ----
    # 简单 API Key 模式：前端 HTTP header `X-API-Key` 或 WS query `?api_key=xxx`
    # 开发期可留空表示"开发模式放行"；生产必须设值
    api_key: str = ""

    # ---- 部署模式 ----
    # dev_mode=True → 开启 reload / /docs / /openapi.json / CORS 更宽松
    # dev_mode=False → 生产安全加固
    dev_mode: bool = True

    # ---- BYOK（用户自带模型 Key）----
    # 主密钥：32 字节随机数的 base64 编码（44 字符）。缺失时用户 Key 功能不可用。
    byok_master_key: str = ""
    # 邀请码：注册时必须匹配；留空表示关闭注册
    invite_code: str = ""
    # 登录会话有效期（小时）
    session_ttl_hours: int = 168

    # ---- 成本护栏 ----
    cost_limit_per_task: float = 1.00

    # ---- 工具：把相对 db_path 解析成绝对 Path ----
    @property
    def db_abs_path(self) -> Path:
        p = Path(self.db_path)
        return p if p.is_absolute() else BASE_DIR / p

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    def llm_key_masked(self) -> str:
        """日志脱敏：保留前 4 + 后 4 位。"""
        k = self.llm_api_key
        if not k:
            return "(empty)"
        if len(k) <= 8:
            return "*" * len(k)
        return f"{k[:4]}***{k[-4:]}"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """单例配置实例。lru_cache 保证整个进程共享。"""
    return Settings()
