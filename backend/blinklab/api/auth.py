"""API Key 鉴权 + CORS Origin 校验。

策略：极简 API Key（X-API-Key header 或 WS query api_key），适合单机/内部部署。
开发模式（api_key 为空）自动放行，方便本地联调。
"""
from __future__ import annotations

import logging
from typing import Optional

from fastapi import Header, HTTPException, Request, WebSocket
from fastapi import status

from blinklab.core.config import get_settings

logger = logging.getLogger(__name__)


def extract_bearer(authorization: Optional[str]) -> Optional[str]:
    """从 `Authorization: Bearer <token>` 提取 token。"""
    if not authorization:
        return None
    parts = authorization.split(" ", 1)
    if len(parts) == 2 and parts[0].lower() == "bearer" and parts[1].strip():
        return parts[1].strip()
    return None


def get_ws_session_token(ws: WebSocket) -> Optional[str]:
    """WS 会话 token：优先 ?token=，其次 Authorization Bearer（非全局 API Key 时）。"""
    token = ws.query_params.get("token")
    if token:
        return token
    return extract_bearer(ws.headers.get("authorization") or ws.headers.get("Authorization"))


# --------------------------------------------------------------------------- #
# REST 端点鉴权（FastAPI Depends）
# --------------------------------------------------------------------------- #
async def verify_api_key(
    x_api_key: Optional[str] = Header(None, alias="X-API-Key"),
    authorization: Optional[str] = Header(None),
) -> bool:
    """REST 端点鉴权依赖。返回 True 表示通过。

    放行条件（任一满足）：
      1. 配置里 api_key 为空串（开发模式）→ 全放行
      2. Header X-API-Key == 配置 api_key
      3. Header Authorization: Bearer <api_key>
    """
    settings = get_settings()
    # 开发模式：无 key 配置 → 全放行
    if not settings.api_key:
        return True

    provided = None
    if x_api_key and x_api_key == settings.api_key:
        return True
    if authorization:
        # 支持 "Bearer <key>" 格式
        parts = authorization.split(" ", 1)
        if len(parts) == 2 and parts[0].lower() == "bearer" and parts[1] == settings.api_key:
            return True

    logger.warning("REST 鉴权失败：未提供有效 API Key")
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Missing or invalid API Key",
        headers={"WWW-Authenticate": "ApiKey header='X-API-Key'"},
    )


# --------------------------------------------------------------------------- #
# WebSocket 握手鉴权（WS 不支持 Depends，在 handler 开头手动调）
# --------------------------------------------------------------------------- #
async def verify_ws_auth(ws: WebSocket) -> bool:
    """WS 鉴权（在 accept 之后调用）。返回 True 表示通过。

    失败时主动 close 指定 code（4001 鉴权失败 / 4003 Origin 拒绝），
    前端据此弹出访问令牌输入框。
    """
    settings = get_settings()
    origin = ws.headers.get("origin") or ws.headers.get("Origin")

    # --- Origin 校验 ---
    allowed_origins = settings.cors_origin_list
    if not settings.dev_mode and origin and origin not in allowed_origins:
        logger.warning("WS Origin 拒绝：%s 不在白名单 %s", origin, allowed_origins)
        await ws.close(code=4003, reason="Origin not allowed")
        return False

    # --- API Key 校验 ---
    if settings.api_key:
        # 优先 query 参数（前端容易传），其次 header
        key = ws.query_params.get("api_key") or ws.query_params.get("api-key")
        if not key:
            key = ws.headers.get("x-api-key") or ws.headers.get("X-API-Key")
        if not key:
            # Authorization Bearer
            auth_hdr = ws.headers.get("authorization") or ws.headers.get("Authorization")
            if auth_hdr and auth_hdr.lower().startswith("bearer "):
                key = auth_hdr.split(" ", 1)[1]

        if key != settings.api_key:
            logger.warning("WS 鉴权失败：无效 api_key")
            await ws.close(code=4001, reason="Unauthorized")
            return False

    return True
