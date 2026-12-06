"""用户 / 会话 / 用户模型 Key 的存储层（SQLite）。

安全要点：
  - 密码用 scrypt(n=2^14, r=8, p=1) 加盐哈希，存 hex
  - 会话 token 只存 sha256，明文 token 只返回给客户端一次
  - 模型 Key 加密后存 blinklab_user_llm_keys，绝不明文落库
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
import sqlite3
import time
from typing import Optional

from blinklab.core.config import Settings, get_settings
from blinklab.security import byok_crypto

logger = logging.getLogger(__name__)

_USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,32}$")

_SCRYPT_N = 2 ** 14
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32


class AuthError(Exception):
    """认证/注册业务错误。status 用于 REST 响应。"""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


# --------------------------------------------------------------------------- #
# 基础
# --------------------------------------------------------------------------- #
def _connect(settings: Settings | None = None) -> sqlite3.Connection:
    settings = settings or get_settings()
    path = settings.db_abs_path
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _hash_password(password: str, salt: bytes) -> str:
    dk = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_SCRYPT_DKLEN,
    )
    return dk.hex()


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- #
# 用户
# --------------------------------------------------------------------------- #
def register_user(
    username: str,
    password: str,
    invite_code: str,
    settings: Settings | None = None,
) -> dict:
    settings = settings or get_settings()
    if not settings.invite_code:
        raise AuthError("注册未开放（未配置邀请码）", 403)
    if not hmac.compare_digest((invite_code or "").strip(), settings.invite_code):
        raise AuthError("邀请码错误", 403)
    username = (username or "").strip()
    if not _USERNAME_RE.match(username):
        raise AuthError("用户名需为 3-32 位的字母、数字、下划线、点或连字符")
    if len(password or "") < 8:
        raise AuthError("密码至少 8 位")

    salt = secrets.token_bytes(16)
    pw_hash = _hash_password(password, salt)
    now = int(time.time())

    conn = _connect(settings)
    try:
        cur = conn.execute(
            "INSERT INTO blinklab_users(username, password_hash, password_salt, is_active, created_at) "
            "VALUES (?, ?, ?, 1, ?)",
            (username, pw_hash, salt.hex(), now),
        )
        conn.commit()
        user_id = int(cur.lastrowid)
    except sqlite3.IntegrityError:
        raise AuthError("用户名已存在", 409)
    finally:
        conn.close()

    logger.info("新用户注册: id=%s username=%s", user_id, username)
    return {"id": user_id, "username": username}


def authenticate(
    username: str,
    password: str,
    settings: Settings | None = None,
) -> Optional[dict]:
    settings = settings or get_settings()
    username = (username or "").strip()
    conn = _connect(settings)
    try:
        row = conn.execute(
            "SELECT id, username, password_hash, password_salt, is_active "
            "FROM blinklab_users WHERE username = ?",
            (username,),
        ).fetchone()
    finally:
        conn.close()

    if row is None or not row["is_active"]:
        # 不区分“用户不存在”和“密码错误”，避免用户名枚举
        return None
    try:
        salt = bytes.fromhex(row["password_salt"])
    except ValueError:
        return None
    candidate = _hash_password(password or "", salt)
    if not hmac.compare_digest(candidate, row["password_hash"]):
        return None
    return {"id": int(row["id"]), "username": row["username"]}


def get_user_by_id(user_id: int, settings: Settings | None = None) -> Optional[dict]:
    settings = settings or get_settings()
    conn = _connect(settings)
    try:
        row = conn.execute(
            "SELECT id, username, is_active FROM blinklab_users WHERE id = ?",
            (int(user_id),),
        ).fetchone()
    finally:
        conn.close()
    if row is None or not row["is_active"]:
        return None
    return {"id": int(row["id"]), "username": row["username"]}


# --------------------------------------------------------------------------- #
# 会话
# --------------------------------------------------------------------------- #
def create_session(user_id: int, settings: Settings | None = None) -> str:
    settings = settings or get_settings()
    token = secrets.token_urlsafe(32)
    token_hash = _hash_token(token)
    now = int(time.time())
    expires_at = now + int(settings.session_ttl_hours) * 3600

    conn = _connect(settings)
    try:
        conn.execute(
            "INSERT INTO blinklab_sessions(token_hash, user_id, created_at, expires_at) "
            "VALUES (?, ?, ?, ?)",
            (token_hash, int(user_id), now, expires_at),
        )
        # 顺手清理该用户的过期会话
        conn.execute(
            "DELETE FROM blinklab_sessions WHERE user_id = ? AND expires_at < ?",
            (int(user_id), now),
        )
        conn.commit()
    finally:
        conn.close()
    return token


def get_session_user(token: str, settings: Settings | None = None) -> Optional[dict]:
    if not token:
        return None
    settings = settings or get_settings()
    token_hash = _hash_token(token)
    now = int(time.time())

    conn = _connect(settings)
    try:
        row = conn.execute(
            "SELECT u.id, u.username, u.is_active, s.expires_at "
            "FROM blinklab_sessions s JOIN blinklab_users u ON u.id = s.user_id "
            "WHERE s.token_hash = ?",
            (token_hash,),
        ).fetchone()
        if row is None:
            return None
        if int(row["expires_at"]) < now or not row["is_active"]:
            conn.execute("DELETE FROM blinklab_sessions WHERE token_hash = ?", (token_hash,))
            conn.commit()
            return None
    finally:
        conn.close()
    return {"id": int(row["id"]), "username": row["username"]}


def delete_session(token: str, settings: Settings | None = None) -> None:
    if not token:
        return
    settings = settings or get_settings()
    conn = _connect(settings)
    try:
        conn.execute("DELETE FROM blinklab_sessions WHERE token_hash = ?", (_hash_token(token),))
        conn.commit()
    finally:
        conn.close()


# --------------------------------------------------------------------------- #
# 用户模型 Key
# --------------------------------------------------------------------------- #
def save_user_key(
    user_id: int,
    provider: str,
    base_url: str,
    model: str,
    api_key: str,
    settings: Settings | None = None,
) -> None:
    settings = settings or get_settings()
    nonce_b64, ct_b64 = byok_crypto.encrypt_secret(api_key, user_id, settings)
    now = int(time.time())
    conn = _connect(settings)
    try:
        conn.execute(
            "INSERT INTO blinklab_user_llm_keys"
            "(user_id, provider, base_url, model, nonce, ciphertext, key_version, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, 1, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET "
            "provider=excluded.provider, base_url=excluded.base_url, model=excluded.model, "
            "nonce=excluded.nonce, ciphertext=excluded.ciphertext, "
            "key_version=excluded.key_version, updated_at=excluded.updated_at",
            (int(user_id), provider, base_url or "", model, nonce_b64, ct_b64, now),
        )
        conn.commit()
    finally:
        conn.close()
    logger.info("用户 %s 更新模型 Key（provider=%s model=%s）", user_id, provider, model)


def get_user_key_meta(user_id: int, settings: Settings | None = None) -> Optional[dict]:
    """只返回非敏感元信息（provider/base_url/model/updated_at）。"""
    settings = settings or get_settings()
    conn = _connect(settings)
    try:
        row = conn.execute(
            "SELECT provider, base_url, model, updated_at FROM blinklab_user_llm_keys WHERE user_id = ?",
            (int(user_id),),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    return {
        "provider": row["provider"],
        "base_url": row["base_url"] or "",
        "model": row["model"],
        "updated_at": int(row["updated_at"]),
    }


def load_user_api_key(
    user_id: int,
    settings: Settings | None = None,
) -> tuple[Optional[str], Optional[dict]]:
    """解密并返回 (明文 key, 元信息)。没有记录返回 (None, None)。"""
    settings = settings or get_settings()
    conn = _connect(settings)
    try:
        row = conn.execute(
            "SELECT provider, base_url, model, nonce, ciphertext, updated_at "
            "FROM blinklab_user_llm_keys WHERE user_id = ?",
            (int(user_id),),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return None, None
    plain = byok_crypto.decrypt_secret(row["nonce"], row["ciphertext"], user_id, settings)
    meta = {
        "provider": row["provider"],
        "base_url": row["base_url"] or "",
        "model": row["model"],
        "updated_at": int(row["updated_at"]),
    }
    return plain, meta


def delete_user_key(user_id: int, settings: Settings | None = None) -> None:
    settings = settings or get_settings()
    conn = _connect(settings)
    try:
        conn.execute("DELETE FROM blinklab_user_llm_keys WHERE user_id = ?", (int(user_id),))
        conn.commit()
    finally:
        conn.close()
