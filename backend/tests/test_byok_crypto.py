import base64

import pytest

from blinklab.core.config import Settings
from blinklab.security import byok_crypto

MASTER = base64.b64encode(b"0123456789abcdef0123456789abcdef").decode()


def _settings(tmp_path, master: str = MASTER) -> Settings:
    return Settings(
        db_path=str(tmp_path / "crypto.db"),
        byok_master_key=master,
        invite_code="invite",
    )


def test_roundtrip(tmp_path):
    settings = _settings(tmp_path)
    nonce, ciphertext = byok_crypto.encrypt_secret("sk-test-123456", 1, settings)
    assert byok_crypto.decrypt_secret(nonce, ciphertext, 1, settings) == "sk-test-123456"


def test_wrong_user_cannot_decrypt(tmp_path):
    settings = _settings(tmp_path)
    nonce, ciphertext = byok_crypto.encrypt_secret("sk-test-123456", 1, settings)
    with pytest.raises(byok_crypto.BYOKKeyError):
        byok_crypto.decrypt_secret(nonce, ciphertext, 2, settings)


def test_tampered_ciphertext_fails(tmp_path):
    settings = _settings(tmp_path)
    nonce, ciphertext = byok_crypto.encrypt_secret("sk-test-123456", 1, settings)
    raw = bytearray(base64.b64decode(ciphertext))
    raw[0] ^= 0xFF
    with pytest.raises(byok_crypto.BYOKKeyError):
        byok_crypto.decrypt_secret(
            nonce, base64.b64encode(bytes(raw)).decode(), 1, settings
        )


def test_missing_master_key_fails(tmp_path):
    settings = _settings(tmp_path, master="")
    with pytest.raises(byok_crypto.BYOKKeyError):
        byok_crypto.encrypt_secret("sk-test", 1, settings)


def test_mask_key():
    assert byok_crypto.mask_key("sk-1234567890") == "sk-1***7890"
    assert byok_crypto.mask_key("short") == "*****"
