"""长期记忆读写层。

三张表：
  blinklab_user_prefs   ← 每个 thread_id 一行，json 字段存用户偏好
  blinklab_project_facts ← 项目事实（多 key-value）
  blinklab_episodes     ← 历史任务摘要（压缩版）

写入触发：respond 节点跑完一个任务后
读取触发：analyze 节点新任务开始时（1~2 条足够）

TTL 清理：项目事实可选过期（如临时约束只在本轮有效）
"""
from __future__ import annotations

import json
import logging
import sqlite3
import time
from pathlib import Path
from typing import Any, Optional

from blinklab.core.config import Settings, get_settings

logger = logging.getLogger(__name__)


def _db_conn() -> sqlite3.Connection:
    """取一个连接（用 Settings.db_abs_path，和 SqliteSaver 共享 db 文件）。"""
    s = get_settings()
    conn = sqlite3.connect(str(s.db_abs_path))
    conn.row_factory = sqlite3.Row
    return conn


def _now() -> int:
    return int(time.time())


# ======================================================================
# user_prefs（用户偏好）
# ======================================================================
def get_user_prefs(thread_id: str) -> dict[str, Any]:
    conn = _db_conn()
    try:
        row = conn.execute(
            "SELECT prefs_json FROM blinklab_user_prefs WHERE thread_id=?", (thread_id,)
        ).fetchone()
        if row is None:
            return {}
        return json.loads(row["prefs_json"])
    finally:
        conn.close()


def set_user_prefs(thread_id: str, prefs_update: dict[str, Any]) -> None:
    """增量合并：不覆盖已存在字段，只更新传入的 key。"""
    conn = _db_conn()
    try:
        existing = get_user_prefs(thread_id)
        merged = {**existing, **prefs_update}
        updated_at = _now()
        conn.execute(
            """INSERT INTO blinklab_user_prefs(thread_id, prefs_json, updated_at)
               VALUES (?, ?, ?)
               ON CONFLICT(thread_id) DO UPDATE SET prefs_json=excluded.prefs_json, updated_at=excluded.updated_at""",
            (thread_id, json.dumps(merged, ensure_ascii=False), updated_at),
        )
        conn.commit()
        logger.info("user_prefs saved for %s (keys=%s)", thread_id, list(prefs_update.keys()))
    finally:
        conn.close()


# ======================================================================
# project_facts（项目事实）
# ======================================================================
def write_fact(thread_id: str, fact_key: str, fact_value: Any, source: str = "unknown",
               ttl_seconds: Optional[int] = None) -> None:
    conn = _db_conn()
    try:
        conn.execute(
            """INSERT INTO blinklab_project_facts
               (thread_id, fact_key, fact_value, source, created_at, ttl_seconds)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (thread_id, fact_key, json.dumps(fact_value, ensure_ascii=False), source, _now(), ttl_seconds),
        )
        conn.commit()
    finally:
        conn.close()


def read_facts(thread_id: str, limit: int = 10) -> list[dict[str, Any]]:
    """读项目事实（自动过滤过期条目）。"""
    now = _now()
    conn = _db_conn()
    try:
        rows = conn.execute(
            """SELECT fact_key, fact_value, source, created_at, ttl_seconds
               FROM blinklab_project_facts
               WHERE thread_id=? AND (ttl_seconds IS NULL OR created_at + ttl_seconds > ?)
               ORDER BY created_at DESC LIMIT ?""",
            (thread_id, now, limit),
        ).fetchall()
        return [
            {
                "fact_key": r["fact_key"],
                "fact_value": json.loads(r["fact_value"]),
                "source": r["source"],
                "created_at": r["created_at"],
                "ttl_seconds": r["ttl_seconds"],
            }
            for r in rows
        ]
    finally:
        conn.close()


def cleanup_expired_facts() -> int:
    """清理过期 project_facts，返回删除条数。"""
    now = _now()
    conn = _db_conn()
    try:
        cur = conn.execute(
            "DELETE FROM blinklab_project_facts WHERE ttl_seconds IS NOT NULL AND created_at + ttl_seconds <= ?",
            (now,),
        )
        conn.commit()
        if cur.rowcount:
            logger.info("cleanup_expired_facts: 删除 %d 条过期事实", cur.rowcount)
        return cur.rowcount
    finally:
        conn.close()


# ======================================================================
# episodes（历史任务压缩摘要）
# ======================================================================
def write_episode(thread_id: str, summary: str, prompt: str,
                  token_total: int = 0, cost_est: float = 0.0) -> int:
    """写入一个 episode，返回 id。"""
    conn = _db_conn()
    try:
        cur = conn.execute(
            """INSERT INTO blinklab_episodes
               (thread_id, summary, prompt, token_total, cost_est, created_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (thread_id, summary, prompt, token_total, cost_est, _now()),
        )
        conn.commit()
        logger.info("episode saved for %s (tokens=%d, cost=%.5f)", thread_id, token_total, cost_est)
        return cur.lastrowid
    finally:
        conn.close()


def read_recent_episodes(thread_id: str, limit: int = 2) -> list[dict[str, Any]]:
    """读最近的历史任务摘要（analyze 节点读 1~2 条足够）。"""
    conn = _db_conn()
    try:
        rows = conn.execute(
            """SELECT summary, prompt, token_total, cost_est, created_at
               FROM blinklab_episodes
               WHERE thread_id=?
               ORDER BY created_at DESC LIMIT ?""",
            (thread_id, limit),
        ).fetchall()
        return [
            {
                "summary": r["summary"],
                "prompt": r["prompt"],
                "token_total": r["token_total"],
                "cost_est": r["cost_est"],
                "created_at": r["created_at"],
            }
            for r in rows
        ]
    finally:
        conn.close()


# ======================================================================
# 一键打包：analyze 节点调用这个就够了
# ======================================================================
def load_all_memories(thread_id: str, recent_episode_count: int = 2) -> dict[str, Any]:
    """analyze 节点的一站式记忆加载。"""
    return {
        "user_prefs": get_user_prefs(thread_id),
        "project_facts": read_facts(thread_id),
        "recent_episodes": read_recent_episodes(thread_id, recent_episode_count),
    }


# ======================================================================
# respond 节点调用这个就够了
# ======================================================================
def save_all_memories(thread_id: str, *, summary: str, prompt: str,
                      prefs_update: Optional[dict] = None,
                      facts: Optional[list[tuple[str, Any]]] = None,
                      token_total: int = 0, cost_est: float = 0.0) -> None:
    """respond 节点的一站式记忆写入。"""
    write_episode(thread_id, summary, prompt, token_total, cost_est)
    if prefs_update:
        set_user_prefs(thread_id, prefs_update)
    if facts:
        for fk, fv in facts:
            write_fact(thread_id, fk, fv, source="respond")
    # 顺手清一次过期
    cleanup_expired_facts()
