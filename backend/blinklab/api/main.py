"""FastAPI 应用主入口。

启动顺序（lifespan）：
  1. 加载 Settings（lru_cache 单例）
  2. init_database() → 创建 SQLite 目录 + 长期记忆表
  3. LLMGateway.from_settings() → 预热主模型 + 可选 fallback
  4. build_graph() → 编译 7 节点 LangGraph
  5. SqliteSaver 绑定同一个 db_path
  6. WSBridge 单例（首次 import 即创建）

请求处理：
  - /health → 存活探针
  - /ready → 就绪探针（真调 LLM）
  - /api/chat → REST 同步端点（LangGraph ainvoke，无 WS）
  - /ws/agent → WebSocket 双向协议（WSBridge + LangGraph observe 节点）
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from contextlib import asynccontextmanager
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from blinklab.api.auth import (
    extract_bearer,
    get_ws_session_token,
    verify_ws_auth,
)
from blinklab.core.config import Settings, get_settings
from blinklab.core.llm_gateway import LLMGateway
from blinklab.graph.state import initial_state
from blinklab.memory.sqlite import init_database
from blinklab.schemas.api import (
    ChatRequest,
    ChatResponse,
    LLMKeyRequest,
    LoginRequest,
    RegisterRequest,
    WSEvent,
    WSMessage,
)
from blinklab.security import byok_crypto
from blinklab.security import users as user_store
from blinklab.security.url_guard import validate_base_url
from blinklab.tools.ws_bridge import WSBridge

logger = logging.getLogger(__name__)


# --------------------------------------------------------------------------- #
# 日志落盘（10MB × 5 轮转），失败不阻断启动
# --------------------------------------------------------------------------- #
def _setup_file_logging() -> None:
    try:
        log_dir = Path(os.getenv("LOG_DIR", "logs")).resolve()
        log_dir.mkdir(parents=True, exist_ok=True)
        logfile = log_dir / "blinklab.log"
        fmt = logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s")
        handler = RotatingFileHandler(
            logfile, maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8"
        )
        handler.setFormatter(fmt)
        handler.setLevel(logging.INFO)
        targets = [logging.getLogger()] + [
            logging.getLogger(n)
            for n in ("uvicorn", "uvicorn.error", "uvicorn.access", "blinklab")
        ]
        for lg in targets:
            if not any(isinstance(h, RotatingFileHandler) for h in lg.handlers):
                lg.addHandler(handler)
        logging.getLogger(__name__).info("日志落盘已启用: %s", logfile)
    except Exception as exc:
        logging.getLogger(__name__).warning("日志落盘初始化失败（不阻断）: %s", exc)


_setup_file_logging()

# --------------------------------------------------------------------------- #
# 启动 / 关闭
# --------------------------------------------------------------------------- #
@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用生命周期。所有重资源预初始化进 app.state。"""
    settings: Settings = get_settings()

    # 1. DB 初始化（checkpointer + 长期记忆三表）
    db_path = init_database(settings)

    # 1b. 知识库种子迁移（元件/开发板/电气规则/代码模板 → kb_* 表）
    try:
        from blinklab.kb.init import run_all_seed
        BASE_DIR = Path(__file__).resolve().parent.parent.parent
        wokwi_candidates = [
            BASE_DIR / ".." / "frontend" / "wokwi-components.json",
            BASE_DIR / "wokwi-components.json",
        ]
        wokwi = next((p for p in wokwi_candidates if p.exists()), None)
        seed_stats = run_all_seed(wokwi_json_path=str(wokwi) if wokwi else None)
        logger.info("知识库种子迁移: %s", seed_stats)
    except Exception as exc:
        logger.warning("知识库种子迁移失败（不阻断启动）: %s", exc)

    # 2. LLM 网关
    gw = LLMGateway.from_settings(settings)

    # 4. SqliteSaver（checkpointer，同 db_path）
    #    整个 lifespan 保持 saver 连接，退出时自动关闭
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
    async with AsyncSqliteSaver.from_conn_string(str(db_path)) as sqlite_saver:
        # 5. 编译 LangGraph（带 checkpointer）
        from blinklab.graph.agent import build_graph
        graph = build_graph(checkpointer=sqlite_saver)

        # ---- 全部挂到 app.state ----
        app.state.settings = settings
        app.state.db_path = db_path
        app.state.llm_gateway = gw
        app.state.graph = graph
        app.state.saver = sqlite_saver

        logger.info(
            "BlinkLab backend ready. model=%s  db=%s  ws=on  cors=%s",
            settings.llm_model, db_path, settings.cors_origin_list,
        )
        yield

    # 关闭：sqlite_saver 的 aexit 会被自动调用；LLM gateway 无显式关闭
    logger.info("BlinkLab backend shutting down")


# --------------------------------------------------------------------------- #
# 应用
# --------------------------------------------------------------------------- #
_settings_app = get_settings()
app = FastAPI(
    title="BlinkLab Backend",
    version="0.1.0",
    description="电路仿真 LangGraph Agent 后端",
    lifespan=lifespan,
    # 生产关闭交互式文档（dev_mode=False 时）
    docs_url="/docs" if _settings_app.dev_mode else None,
    redoc_url="/redoc" if _settings_app.dev_mode else None,
    openapi_url="/openapi.json" if _settings_app.dev_mode else None,
)

# CORS — 仅显式白名单（dev_mode 下加 localhost 方便本机联调）
_cors_origins = list(_settings_app.cors_origin_list)
if _settings_app.dev_mode:
    _cors_origins.extend([
        "http://localhost:5173",
        "http://localhost:3000",
        "http://127.0.0.1:5173",
        "http://127.0.0.1:3000",
    ])
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=False,          # 无 cookie 鉴权，保持 False（避免与 * 组合的危险）
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "X-API-Key", "Authorization"],
)


# --------------------------------------------------------------------------- #
# 安全响应头 middleware（#6）
# --------------------------------------------------------------------------- #
@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["X-XSS-Protection"] = "0"  # 禁用旧浏览器 XSS 过滤器（避免误报）
    if not _settings_app.dev_mode:
        # 生产禁用缓存敏感 API 响应
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
    return response


# --------------------------------------------------------------------------- #
# 前端静态文件挂载（开发时直接从后端打开 http://localhost:8000/）
# --------------------------------------------------------------------------- #
from pathlib import Path as _Path
from fastapi.staticfiles import StaticFiles as _StaticFiles
import logging as _logging
_logger = _logging.getLogger("blinklab.api.main")

# 尝试多个候选路径找前端目录
_candidates = [
    _Path(__file__).resolve().parent.parent.parent / "frontend",           # backend/blinklab/api → backend → project_root/frontend
    _Path(__file__).resolve().parent.parent / "frontend",                  # backend/blinklab → backend/frontend (可能)
    _Path.cwd().parent / "frontend",
]
_frontend_dir = None
for _c in _candidates:
    if _c.is_dir() and (_c / "integrated-source.html").exists():
        _frontend_dir = _c
        break

if _frontend_dir is not None:
    # 挂载到 /static，不占用根路径（避免和 API 路由冲突）
    # 用户用 python -m http.server 起前端（端口 5173）时，WS 会自动走 ws://localhost:8000
    # 这里也提供 FastAPI 内置的静态服务作为备选
    app.mount("/static", _StaticFiles(directory=str(_frontend_dir), html=True), name="frontend")
    _logger.info("前端静态文件已挂载: /static → %s", _frontend_dir)
else:
    _logger.warning("未找到前端目录，不挂载静态文件")


# --------------------------------------------------------------------------- #
# /health
# --------------------------------------------------------------------------- #
@app.get("/health")
async def health() -> dict[str, Any]:
    """存活探针。生产模式只返回 ok（#11 信息泄露修复）。"""
    settings = app.state.settings
    if not settings.dev_mode:
        return {"status": "ok", "service": "blinklab-backend"}

    gw: LLMGateway = app.state.llm_gateway
    return {
        "status": "ok",
        "service": "blinklab-backend",
        "version": "0.1.0",
        "model": gw.model,
        "provider": gw.provider,
        "key_masked": app.state.settings.llm_key_masked(),
        "db": str(app.state.db_path),
        "graph_compiled": app.state.graph is not None,
        "session_stats": gw.session_stats,
    }


# 就绪探针缓存（进程内）
_READY_CACHE: dict[str, Any] = {"ts": 0.0, "payload": None}


@app.get("/ready")
async def ready(fresh: bool = False) -> dict[str, Any]:
    """就绪探针：验证 LLM + DB 都真的能用。

    结果缓存 READY_CACHE_SECONDS（默认 60s），避免 K8s/负载均衡探针
    每几秒真实调用一次 LLM 烧 token。`?fresh=1` 强制刷新。
    """
    now = time.monotonic()
    ttl = float(os.getenv("READY_CACHE_SECONDS", "60"))
    cached = _READY_CACHE.get("payload")
    if not fresh and cached and now - _READY_CACHE.get("ts", 0.0) < ttl:
        return {**cached, "cached": True}

    gw: LLMGateway = app.state.llm_gateway
    if gw.primary is None:
        return {
            "status": "not_ready",
            "db_ok": app.state.db_path.exists(),
            "llm_ok": False,
            "detail": "未配置服务器 LLM Key（BYOK 模式，/ready 不调用模型）",
            "cached": False,
        }
    try:
        from langchain_core.messages import HumanMessage
        result = await gw.ainvoke([HumanMessage(content="ping")], task_type="generic")
        db_ok = app.state.db_path.exists()
        payload: dict[str, Any] = {
            "status": "ready" if db_ok and result.message.content else "degraded",
            "db_ok": db_ok,
            "llm_ok": True,
            "llm_ping_ms": result.latency_ms,
            "cached": False,
        }
        if payload["status"] == "ready":
            _READY_CACHE["ts"] = time.monotonic()
            _READY_CACHE["payload"] = payload
        return payload
    except Exception as exc:
        return {"status": "not_ready", "error": str(exc), "cached": False}


@app.get("/api/llm/status")
async def llm_status() -> dict[str, Any]:
    """LLM 接入状态（前端顶部栏徽章数据源）。
    不鉴权（状态信息无敏感内容），key 永不返回。
    """
    gw: LLMGateway = app.state.llm_gateway
    settings = app.state.settings
    has_key = bool(getattr(settings, "llm_api_key", "") or "")
    provider = getattr(gw, "provider", None) or settings.llm_provider
    model = getattr(gw, "model", None) or settings.llm_model
    return {
        "connected": has_key,
        "provider": provider,
        "model": model,
        "fallback_provider": settings.llm_fallback_provider or None,
    }


# --------------------------------------------------------------------------- #
# 账号 / BYOK
# --------------------------------------------------------------------------- #
async def require_user(authorization: Optional[str] = Header(None)) -> dict:
    """从 Authorization: Bearer <session_token> 解析当前用户。"""
    token = extract_bearer(authorization)
    user = await asyncio.to_thread(user_store.get_session_user, token) if token else None
    if not user:
        raise HTTPException(
            status_code=401,
            detail="未登录或会话已过期",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


def _llm_key_view(user_id: int) -> dict:
    """返回给前端的 Key 状态：只给掩码，绝不给明文。"""
    plain, meta = user_store.load_user_api_key(user_id)
    if not plain or not meta:
        return {
            "configured": False,
            "provider": None,
            "base_url": "",
            "model": None,
            "key_masked": None,
            "updated_at": None,
        }
    return {
        "configured": True,
        "provider": meta["provider"],
        "base_url": meta["base_url"],
        "model": meta["model"],
        "key_masked": byok_crypto.mask_key(plain),
        "updated_at": meta["updated_at"],
    }


# 登录失败限流（进程内，按客户端 IP）
_LOGIN_FAILS: dict[str, list[float]] = {}
_LOGIN_WINDOW = 300.0
_LOGIN_MAX_FAILS = 5


def _client_key(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _check_login_rate(key: str) -> None:
    now = time.time()
    bucket = [t for t in _LOGIN_FAILS.get(key, []) if now - t < _LOGIN_WINDOW]
    _LOGIN_FAILS[key] = bucket
    if len(bucket) >= _LOGIN_MAX_FAILS:
        raise HTTPException(status_code=429, detail="登录尝试过于频繁，请 5 分钟后再试")


# 注册限流（防止邀请码爆破）
_REGISTER_ATTEMPTS: dict[str, list[float]] = {}
_REGISTER_MAX_ATTEMPTS = 10


def _check_register_rate(key: str) -> None:
    now = time.time()
    bucket = [t for t in _REGISTER_ATTEMPTS.get(key, []) if now - t < _LOGIN_WINDOW]
    _REGISTER_ATTEMPTS[key] = bucket
    if len(bucket) >= _REGISTER_MAX_ATTEMPTS:
        raise HTTPException(status_code=429, detail="注册尝试过于频繁，请 5 分钟后再试")


@app.post("/api/auth/register")
async def auth_register(req: RegisterRequest, request: Request) -> dict[str, Any]:
    rl_key = _client_key(request)
    _check_register_rate(rl_key)
    _REGISTER_ATTEMPTS.setdefault(rl_key, []).append(time.time())
    try:
        user = await asyncio.to_thread(
            user_store.register_user, req.username, req.password, req.invite_code
        )
    except user_store.AuthError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message)
    token = await asyncio.to_thread(user_store.create_session, user["id"])
    return {
        "token": token,
        "user": user,
        "expires_in": app.state.settings.session_ttl_hours * 3600,
    }


@app.post("/api/auth/login")
async def auth_login(req: LoginRequest, request: Request) -> dict[str, Any]:
    rl_key = _client_key(request)
    _check_login_rate(rl_key)
    user = await asyncio.to_thread(user_store.authenticate, req.username, req.password)
    if not user:
        _LOGIN_FAILS.setdefault(rl_key, []).append(time.time())
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    _LOGIN_FAILS.pop(rl_key, None)
    token = await asyncio.to_thread(user_store.create_session, user["id"])
    return {
        "token": token,
        "user": user,
        "expires_in": app.state.settings.session_ttl_hours * 3600,
    }


@app.post("/api/auth/logout")
async def auth_logout(authorization: Optional[str] = Header(None)) -> dict[str, bool]:
    token = extract_bearer(authorization)
    if token:
        await asyncio.to_thread(user_store.delete_session, token)
    return {"ok": True}


@app.get("/api/auth/me")
async def auth_me(user: dict = Depends(require_user)) -> dict[str, Any]:
    try:
        key_view = await asyncio.to_thread(_llm_key_view, user["id"])
    except byok_crypto.BYOKKeyError as exc:
        key_view = {"configured": False, "error": str(exc)}
    return {"user": user, "llm_key": key_view}


@app.get("/api/user/llm-key")
async def get_llm_key(user: dict = Depends(require_user)) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(_llm_key_view, user["id"])
    except byok_crypto.BYOKKeyError as exc:
        raise HTTPException(status_code=503, detail=str(exc))


@app.put("/api/user/llm-key")
async def put_llm_key(req: LLMKeyRequest, user: dict = Depends(require_user)) -> dict[str, Any]:
    settings = app.state.settings
    try:
        # 保存时做完整 DNS 校验，阻止指向内网/云元数据的 Base URL（SSRF）
        base_url = await asyncio.to_thread(
            validate_base_url, req.base_url, settings.dev_mode, True
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    try:
        await asyncio.to_thread(
            user_store.save_user_key,
            user["id"],
            req.provider,
            base_url,
            req.model,
            req.api_key,
        )
        return await asyncio.to_thread(_llm_key_view, user["id"])
    except byok_crypto.BYOKKeyError as exc:
        raise HTTPException(status_code=503, detail=str(exc))


@app.delete("/api/user/llm-key")
async def remove_llm_key(user: dict = Depends(require_user)) -> dict[str, Any]:
    await asyncio.to_thread(user_store.delete_user_key, user["id"])
    return {
        "configured": False,
        "provider": None,
        "base_url": "",
        "model": None,
        "key_masked": None,
        "updated_at": None,
    }


# --------------------------------------------------------------------------- #
# /api/chat — REST 同步（已接入 LangGraph + API Key 鉴权 #1）
# --------------------------------------------------------------------------- #
@app.post("/api/chat", response_model=ChatResponse)
async def chat(req: ChatRequest, user: dict = Depends(require_user)) -> ChatResponse:
    settings = app.state.settings
    try:
        api_key, meta = await asyncio.to_thread(user_store.load_user_api_key, user["id"])
    except byok_crypto.BYOKKeyError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    if not api_key or not meta:
        raise HTTPException(status_code=400, detail="请先在设置中配置你的模型 Key")

    try:
        gw: LLMGateway = LLMGateway.from_user_key(
            api_key, meta["provider"], meta["base_url"], meta["model"], settings
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    gw.reset_session_budget(req.task_type)

    if app.state.graph is not None:
        try:
            # LangGraph 工作流跑完一轮（用户 Key 只经 config 注入，不进 state）
            config = {
                "configurable": {"thread_id": req.thread_id, "llm_gateway": gw}
            }
            result = await app.state.graph.ainvoke(
                {
                    "user_message": req.user_message,
                    "canvas_snapshot": req.canvas_state,
                },
                config,
            )
            reply = result.get("reply", "(no reply)")
        except Exception as exc:
            logger.exception("graph invoke failed")
            raise HTTPException(status_code=502, detail=str(exc))
    else:
        reply = "(graph not compiled yet)"

    stats = gw.session_stats
    return ChatResponse(
        reply=reply,
        token_usage={
            "input": stats["input_tokens"],
            "output": stats["output_tokens"],
            "total": stats["total_tokens"],
        },
        cost_estimated=stats["cost_estimated"],
    )


# --------------------------------------------------------------------------- #
# /ws/agent — WebSocket（T9b 已落地：WSBridge + LangGraph 真对接）
# --------------------------------------------------------------------------- #
@app.websocket("/ws/agent")
async def ws_agent(ws: WebSocket) -> None:
    """双向 WS 协议。

    完整事件流：
      前端 connect → 鉴权（Origin + API Key #3）→ 注册到 WSBridge
      前端 send USER_MESSAGE → 后端跑 LangGraph
        graph 内部 act 出 tool_calls_pending
        observe 通过 WSBridge 推 NEED_TOOL（并 await 前端响应）
        前端 canvas-engine 执行 → send TOOL_RESULT（带 correlation_id + canvas_state）
        observe 收到结果 → continue graph flow
        graph 跑完 → send AGENT_DONE
      前端 disconnect → WSBridge.unregister（未完成 pending 强制超时）
    """
    # --- WS 鉴权（先 accept，失败用 4001/4003 close，前端才能识别并弹授权窗）---
    await ws.accept()
    try:
        if not await verify_ws_auth(ws):
            return
    except Exception as exc:
        logger.warning("WS 鉴权异常，拒绝连接: %s", exc)
        return

    logger.info("WS connected: %s", ws.client)

    # --- BYOK 会话用户（?token=<session>） ---
    session_user = await asyncio.to_thread(
        user_store.get_session_user, get_ws_session_token(ws)
    )
    if session_user:
        logger.info("  登录用户: id=%s username=%s", session_user["id"], session_user["username"])

    bridge = WSBridge.instance()
    # 用 WS 对象的 id 作为 thread_id fallback（前端没在 first message 里带的话）
    default_thread_id = f"ws-{id(ws):x}"

    try:
        while True:
            raw = await ws.receive_text()
            try:
                msg = WSMessage.model_validate_json(raw)
            except Exception:
                await ws.send_json({"type": WSEvent.AGENT_ERROR, "payload": {"message": "invalid message format"}})
                continue

            thread_id = msg.thread_id or default_thread_id

            if msg.type == WSEvent.HEARTBEAT:
                await ws.send_json({"type": WSEvent.HEARTBEAT_ACK, "thread_id": thread_id})
                continue

            if msg.type == WSEvent.TOOL_RESULT:
                # 前端回传工具结果
                corr_id = msg.payload.get("correlation_id") or msg.payload.get("correlationId")
                logger.info("WS TOOL_RESULT received: thread_id(msg)=%s thread_id(state)=%s corr=%s",
                            msg.thread_id, thread_id, corr_id)
                if not corr_id:
                    await ws.send_json({"type": WSEvent.AGENT_ERROR, "thread_id": thread_id,
                                        "payload": {"message": "missing correlation_id in TOOL_RESULT"}})
                    continue
                from blinklab.tools.schemas import ToolResult
                try:
                    tr = ToolResult.model_validate(msg.payload)
                except Exception as exc:
                    logger.error("TOOL_RESULT parse error: %s", exc)
                    continue
                bridge.handle_tool_result(thread_id, corr_id, tr)
                continue

            if msg.type == WSEvent.USER_MESSAGE:
                # ---- 注册 WS ----
                bridge.register_ws(thread_id, ws)

                # ---- BYOK 门禁：必须登录 + 已配置个人模型 Key ----
                settings = get_settings()
                task_type = msg.payload.get("task_type", "code")

                if session_user is None:
                    await ws.send_json({
                        "type": WSEvent.AGENT_ERROR, "thread_id": thread_id,
                        "payload": {
                            "code": "AUTH_REQUIRED",
                            "message": "请先登录并配置你的模型 Key（点击右上角 KEY）",
                        },
                    })
                    continue

                try:
                    api_key, key_meta = await asyncio.to_thread(
                        user_store.load_user_api_key, session_user["id"]
                    )
                except byok_crypto.BYOKKeyError as exc:
                    await ws.send_json({
                        "type": WSEvent.AGENT_ERROR, "thread_id": thread_id,
                        "payload": {"code": "LLM_KEY_ERROR", "message": str(exc)},
                    })
                    continue

                if not api_key or not key_meta:
                    await ws.send_json({
                        "type": WSEvent.AGENT_ERROR, "thread_id": thread_id,
                        "payload": {
                            "code": "LLM_KEY_MISSING",
                            "message": "请先在设置里填写你的模型 API Key",
                        },
                    })
                    continue

                # ---- 每用户独立网关：只用本人 Key，不回退服务器额度 ----
                try:
                    gw = LLMGateway.from_user_key(
                        api_key,
                        key_meta["provider"],
                        key_meta["base_url"],
                        key_meta["model"],
                        settings,
                    )
                except Exception as exc:
                    await ws.send_json({
                        "type": WSEvent.AGENT_ERROR, "thread_id": thread_id,
                        "payload": {"code": "LLM_KEY_ERROR", "message": str(exc)},
                    })
                    continue
                gw.reset_session_budget(task_type)

                from blinklab.graph.agent import build_graph
                from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

                user_text = msg.payload.get("text") or msg.payload.get("user_message") or ""
                canvas = msg.payload.get("canvas_state") or msg.payload.get("canvasState")

                state_in = initial_state(
                    thread_id=thread_id,
                    user_message=user_text,
                    task_type=task_type,
                    canvas_snapshot=canvas,
                )
                # Key 只放 config（运行期），不进 AgentState（会被 checkpoint 持久化）
                config = {"configurable": {"thread_id": thread_id, "llm_gateway": gw}}

                async def _run_graph(
                    _gw=gw,
                    _config=config,
                    _state_in=state_in,
                    _canvas=canvas,
                    _thread_id=thread_id,
                ):
                    try:
                        result: dict = {}
                        async with AsyncSqliteSaver.from_conn_string(str(settings.db_abs_path)) as saver:
                            graph = build_graph(checkpointer=saver)
                            # stream_mode="updates"：每个节点完成即产出 → 前端实时看到分析/计划/工具/总结过程
                            async for chunk in graph.astream(
                                _state_in, _config, stream_mode="updates"
                            ):
                                if not isinstance(chunk, dict):
                                    continue
                                for _node, delta in chunk.items():
                                    if not isinstance(delta, dict):
                                        continue
                                    steps = delta.get("step_log") or []
                                    for k, v in delta.items():
                                        if k == "step_log":
                                            continue
                                        result[k] = v
                                    if steps:
                                        result.setdefault("step_log", [])
                                        result["step_log"].extend(steps)
                                        for step in steps:
                                            try:
                                                await ws.send_json({
                                                    "type": WSEvent.STEP_LOG,
                                                    "thread_id": _thread_id,
                                                    "payload": step,
                                                })
                                            except Exception:
                                                pass

                        gw_stats = _gw.session_stats
                        await ws.send_json({
                            "type": WSEvent.AGENT_DONE, "thread_id": _thread_id,
                            "payload": {
                                "reply": result.get("reply", ""),
                                "canvas_state": result.get("canvas_final") or _canvas,
                                "step_log": result.get("step_log", []),
                                "errors": result.get("errors", []),
                                "fix_rounds": result.get("retry_count", 0),
                                "token_usage": {
                                    "input": gw_stats["input_tokens"],
                                    "output": gw_stats["output_tokens"],
                                    "total": gw_stats["total_tokens"],
                                },
                                "cost_estimated": gw_stats["cost_estimated"],
                            },
                        })
                    except Exception as exc:
                        logger.exception("LangGraph WS run error")
                        try:
                            await ws.send_json({
                                "type": WSEvent.AGENT_ERROR, "thread_id": _thread_id,
                                "payload": {"message": str(exc)},
                            })
                        except Exception:
                            pass

                # fire-and-forget，让 WS handler 立即回到 receive_text 循环
                asyncio.create_task(_run_graph())
                # 立即推送 thinking 事件（在 create_task 后立即执行，因为 send_json 本身不被 graph.ainvoke 阻塞）
                try:
                    await ws.send_json({
                        "type": WSEvent.AGENT_THINKING, "thread_id": thread_id,
                        "payload": {"node": "analyze"},
                    })
                except Exception:
                    pass
                continue

            # 未知类型
            await ws.send_json({
                "type": WSEvent.ACK, "thread_id": thread_id,
                "payload": {"received_type": msg.type},
            })

    except WebSocketDisconnect:
        logger.info("WS disconnected: %s", ws.client)
        bridge.unregister_ws(default_thread_id)
        # 尝试把所有可能的 thread_id 都 unregister（前端可能已注册多个）
        for tid in list(bridge._ws_clients.keys()):
            if bridge._ws_clients.get(tid) is ws:
                bridge.unregister_ws(tid)



# --------------------------------------------------------------------------- #
# 启动函数（uvicorn 用 app:app 或 python -m blinklab.api.run）
# --------------------------------------------------------------------------- #
def run() -> None:
    """本地开发启动。reload 由 DEV_MODE 控制（#4）。"""
    import uvicorn
    s = get_settings()
    uvicorn.run(
        "blinklab.api.main:app",
        host=s.host,
        port=s.port,
        reload=s.dev_mode,
        log_level="info",
    )


if __name__ == "__main__":
    run()
