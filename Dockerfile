# BlinkLab 生产镜像：FastAPI + LangGraph + 前端静态文件
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# curl 仅用于 HEALTHCHECK
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

# 先装依赖，利用层缓存
COPY backend/requirements.txt /app/backend/requirements.txt
RUN pip install --no-cache-dir -r /app/backend/requirements.txt

# 业务代码 + 前端（后端 /static 挂载需要 /app/frontend）
COPY backend /app/backend
COPY frontend /app/frontend

# 非 root 运行；data / logs 预建并授权
RUN useradd -m -u 10001 blinklab \
    && mkdir -p /app/backend/data /app/logs \
    && chown -R blinklab:blinklab /app

USER blinklab
WORKDIR /app/backend

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/health || exit 1

# SQLite + 进程内 WSBridge：固定单 worker
CMD ["uvicorn", "blinklab.api.main:app", \
     "--host", "0.0.0.0", "--port", "8000", \
     "--workers", "1", "--proxy-headers", "--forwarded-allow-ips", "*"]
