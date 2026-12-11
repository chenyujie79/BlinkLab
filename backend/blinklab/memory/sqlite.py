"""SQLite 初始化：checkpointer + 长期记忆三表。

DB 文件位置由 Settings.db_abs_path 决定，启动时自动创建目录。
LangGraph 的 SqliteSaver 用同一个 db_path（它会在里面建自己的内部表）。
长期记忆表用 `blinklab_` 前缀，和 checkpointer 内部表隔离。
"""
from __future__ import annotations

import logging
import sqlite3
from pathlib import Path

from blinklab.core.config import Settings, get_settings

logger = logging.getLogger(__name__)

_SCHEMA = """
-- === 长期记忆：用户偏好（常用元件/平台）===
CREATE TABLE IF NOT EXISTS blinklab_user_prefs (
    thread_id   TEXT PRIMARY KEY,
    prefs_json  TEXT NOT NULL DEFAULT '{}',   -- {"preferred_platform": "wokwi", "common_components": ["led", "resistor"], ...}
    updated_at  INTEGER NOT NULL
);

-- === 长期记忆：项目事实 ===
CREATE TABLE IF NOT EXISTS blinklab_project_facts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    thread_id   TEXT NOT NULL,
    fact_key    TEXT NOT NULL,
    fact_value  TEXT NOT NULL,                  -- JSON
    source      TEXT,                           -- 写入来源（analyze/respond/tool）
    created_at  INTEGER NOT NULL,
    ttl_seconds INTEGER                         -- 可选过期秒数，NULL 表示不过期
);
CREATE INDEX IF NOT EXISTS idx_facts_thread_key ON blinklab_project_facts(thread_id, fact_key);

-- === 长期记忆：历史任务压缩摘要 ===
CREATE TABLE IF NOT EXISTS blinklab_episodes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    thread_id   TEXT NOT NULL,
    summary     TEXT NOT NULL,                  -- 任务压缩文本（自然语言）
    prompt      TEXT,                           -- 原始任务
    token_total INTEGER DEFAULT 0,
    cost_est    REAL DEFAULT 0,
    created_at  INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_episodes_thread ON blinklab_episodes(thread_id, created_at DESC);

-- === SaaS 账号：用户 ===
CREATE TABLE IF NOT EXISTS blinklab_users (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    username        TEXT UNIQUE NOT NULL,
    password_hash   TEXT NOT NULL,              -- scrypt 派生结果 hex
    password_salt   TEXT NOT NULL,              -- 16 字节随机盐 hex
    is_active       INTEGER NOT NULL DEFAULT 1,
    created_at      INTEGER NOT NULL
);

-- === 登录会话（只存 token 的 sha256）===
CREATE TABLE IF NOT EXISTS blinklab_sessions (
    token_hash  TEXT PRIMARY KEY,
    user_id     INTEGER NOT NULL,
    created_at  INTEGER NOT NULL,
    expires_at  INTEGER NOT NULL,
    FOREIGN KEY(user_id) REFERENCES blinklab_users(id)
);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON blinklab_sessions(user_id);

-- === 用户模型 Key（AES-256-GCM 密文，按用户 HKDF 派生密钥）===
CREATE TABLE IF NOT EXISTS blinklab_user_llm_keys (
    user_id      INTEGER PRIMARY KEY,
    provider     TEXT NOT NULL,
    base_url     TEXT,
    model        TEXT NOT NULL,
    nonce        TEXT NOT NULL,                 -- 12 字节 nonce，base64
    ciphertext   TEXT NOT NULL,                 -- AES-GCM 密文，base64
    key_version  INTEGER NOT NULL DEFAULT 1,
    updated_at   INTEGER NOT NULL,
    FOREIGN KEY(user_id) REFERENCES blinklab_users(id)
);
"""


_CURRENT_SCHEMA_VERSION = 1


def _apply_migrations(conn: sqlite3.Connection) -> None:
    """极简迁移：用 PRAGMA user_version 记录版本。

    v1 是当前基线（表结构由 _SCHEMA 创建）。以后加字段时，
    在这里追加 `if current < N: ...` 并更新版本号。
    """
    current = int(conn.execute("PRAGMA user_version").fetchone()[0])
    if current < 1:
        conn.execute(f"PRAGMA user_version = {_CURRENT_SCHEMA_VERSION}")
        conn.commit()
        logger.info("数据库迁移: user_version %s → %s", current, _CURRENT_SCHEMA_VERSION)


def init_database(settings: Settings | None = None) -> Path:
    """确保 DB 文件和目录存在，创建长期记忆表。返回 db 绝对路径。"""
    settings = settings or get_settings()
    db_path = settings.db_abs_path

    # 父目录
    db_path.parent.mkdir(parents=True, exist_ok=True)

    # 建表 + 迁移
    with sqlite3.connect(str(db_path)) as conn:
        conn.executescript(_SCHEMA)
        _apply_migrations(conn)
        conn.commit()

    logger.info("SQLite 初始化完成: %s", db_path)
    return db_path
