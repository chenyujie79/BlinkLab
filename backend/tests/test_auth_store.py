import base64

import pytest

from blinklab.core.config import Settings
from blinklab.memory.sqlite import init_database
from blinklab.security import users

MASTER = base64.b64encode(b"0123456789abcdef0123456789abcdef").decode()


@pytest.fixture()
def settings(tmp_path):
    value = Settings(
        db_path=str(tmp_path / "auth.db"),
        byok_master_key=MASTER,
        invite_code="invite-123",
        session_ttl_hours=1,
    )
    init_database(value)
    return value


def test_register_login_session(settings):
    user = users.register_user("alice", "password123", "invite-123", settings)
    assert user["username"] == "alice"
    assert users.authenticate("alice", "password123", settings)["id"] == user["id"]
    assert users.authenticate("alice", "wrong-password", settings) is None

    token = users.create_session(user["id"], settings)
    assert users.get_session_user(token, settings)["username"] == "alice"
    users.delete_session(token, settings)
    assert users.get_session_user(token, settings) is None


def test_register_requires_invite(settings):
    with pytest.raises(users.AuthError):
        users.register_user("bob", "password123", "wrong", settings)


def test_duplicate_username(settings):
    users.register_user("carol", "password123", "invite-123", settings)
    with pytest.raises(users.AuthError):
        users.register_user("carol", "password123", "invite-123", settings)


def test_user_key_roundtrip(settings):
    user = users.register_user("dave", "password123", "invite-123", settings)
    users.save_user_key(
        user["id"],
        "openai_compatible",
        "https://api.deepseek.com/v1",
        "deepseek-chat",
        "sk-test-123456",
        settings,
    )
    plain, meta = users.load_user_api_key(user["id"], settings)
    assert plain == "sk-test-123456"
    assert meta["model"] == "deepseek-chat"

    users.delete_user_key(user["id"], settings)
    assert users.load_user_api_key(user["id"], settings) == (None, None)
