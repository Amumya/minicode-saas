import time

import pytest

from minicode_saas.db import Database
from minicode_saas.security import hash_password, token_hash


def make_db(tmp_path):
    db = Database(tmp_path / "saas.db")
    db.initialize()
    return db


def test_user_and_session_roundtrip(tmp_path):
    db = make_db(tmp_path)
    user = db.create_user("A@Example.com", hash_password("password123"))
    assert user.email == "a@example.com"
    assert db.get_user_by_email("a@example.com").id == user.id

    db.create_session(user.id, token_hash("raw"), int(time.time()) + 60)
    assert db.get_session_user(token_hash("raw")).id == user.id
    assert db.get_session_user(token_hash("wrong")) is None


def test_expired_session_is_rejected(tmp_path):
    db = make_db(tmp_path)
    user = db.create_user("a@example.com", hash_password("password123"))
    db.create_session(user.id, token_hash("raw"), int(time.time()) - 1)
    assert db.get_session_user(token_hash("raw")) is None


def test_duplicate_email_is_rejected(tmp_path):
    db = make_db(tmp_path)
    db.create_user("a@example.com", hash_password("password123"))
    with pytest.raises(ValueError):
        db.create_user("A@example.com", hash_password("password123"))


def test_tenant_touch_and_admin_rows(tmp_path):
    db = make_db(tmp_path)
    user_a = db.create_user("a@example.com", hash_password("password123"))
    user_b = db.create_user("b@example.com", hash_password("password123"))
    tenant_a = db.create_tenant(user_a.id, "tenant-a", "ws-a", "token-a")
    tenant_b = db.create_tenant(user_b.id, "tenant-b", "ws-b", "token-b")
    assert tenant_a.user_id == user_a.id
    assert tenant_b.redis_db != tenant_a.redis_db

    old = int(time.time()) - 100
    db.touch_tenant(user_a.id, old)
    assert db.get_tenant(user_a.id).last_active_at == old

    rows = db.list_tenant_rows()
    assert [row.email for row in rows] == ["a@example.com", "b@example.com"]
    assert rows[0].last_active_at == old
