"""BYOK 加密：AES-256-GCM + HKDF 按用户派生密钥。

设计：
  - 主密钥来自环境变量 BYOK_MASTER_KEY（32 字节随机数的 base64）
  - 用户密钥 = HKDF-SHA256(master, salt=str(user_id), info="blinklab-byok-v1")
  - 每条记录随机 12 字节 nonce，AAD = str(user_id)
  - 数据库只存 nonce + ciphertext（base64），绝不存明文

注意：明文 Key 只在进程内存中出现，绝不写日志、绝不进 LangGraph state。
"""
from __future__ import annotations

import base64
import logging
import os

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from blinklab.core.config import Settings, get_settings

logger = logging.getLogger(__name__)

_INFO = b"blinklab-byok-v1"


class BYOKKeyError(Exception):
    """主密钥缺失/格式错误，或密文解密失败。"""


def _master_key(settings: Settings | None = None) -> bytes:
    settings = settings or get_settings()
    raw = (getattr(settings, "byok_master_key", "") or "").strip()
    if not raw:
        raise BYOKKeyError("未配置 BYOK_MASTER_KEY，无法加密/解密用户模型 Key")
    try:
        key = base64.b64decode(raw, validate=True)
    except Exception as exc:  # noqa: BLE001 - 统一转成业务异常
        raise BYOKKeyError("BYOK_MASTER_KEY 不是合法的 base64 字符串") from exc
    if len(key) != 32:
        raise BYOKKeyError("BYOK_MASTER_KEY 必须是 32 字节（base64 编码后 44 字符）")
    return key


def _derive_user_key(master: bytes, user_id: int) -> bytes:
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=str(int(user_id)).encode("utf-8"),
        info=_INFO,
    )
    return hkdf.derive(master)


def encrypt_secret(plaintext: str, user_id: int, settings: Settings | None = None) -> tuple[str, str]:
    """加密明文，返回 (nonce_b64, ciphertext_b64)。"""
    if not plaintext:
        raise BYOKKeyError("待加密内容为空")
    master = _master_key(settings)
    key = _derive_user_key(master, user_id)
    nonce = os.urandom(12)
    ct = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), str(int(user_id)).encode("utf-8"))
    return base64.b64encode(nonce).decode("ascii"), base64.b64encode(ct).decode("ascii")


def decrypt_secret(
    nonce_b64: str,
    ciphertext_b64: str,
    user_id: int,
    settings: Settings | None = None,
) -> str:
    """解密。密文被篡改或主密钥不匹配时抛 BYOKKeyError。"""
    master = _master_key(settings)
    key = _derive_user_key(master, user_id)
    try:
        nonce = base64.b64decode(nonce_b64, validate=True)
        ct = base64.b64decode(ciphertext_b64, validate=True)
    except Exception as exc:  # noqa: BLE001
        raise BYOKKeyError("密文格式错误") from exc
    try:
        plain = AESGCM(key).decrypt(nonce, ct, str(int(user_id)).encode("utf-8"))
    except Exception as exc:  # noqa: BLE001 - InvalidTag 等
        raise BYOKKeyError("模型 Key 解密失败（主密钥变更或数据损坏）") from exc
    return plain.decode("utf-8")


def mask_key(key: str) -> str:
    """掩码展示：只保留前 4 + 后 4 位。"""
    if not key:
        return ""
    if len(key) <= 8:
        return "*" * len(key)
    return f"{key[:4]}***{key[-4:]}"
