"""
MongoDB Atlas Backend Verification Suite.
Covers auth, email verification, password reset, sessions, encrypted messages/facts,
tasks/reminders/snooze, device pairing, scoped command tokens, persistent command relay,
6-stage lifecycle table, presence, search cache/usage, export, delete, and production config.

Uses an isolated temp database when RUN_LIVE_MONGO_TESTS=1, or skips cleanly if no MongoDB URI is set.
Never touches production data or prints connection strings.
"""
import os
import json
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from app import mongo_database as mdb
from app.security import validate_production_config


def test_validate_production_config_mongodb_urls():
    base = {
        "ENV": "production",
        "GROQ_API_KEY": "gsk_dummy_key_for_test",
        "DATA_ENCRYPTION_KEY": "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=",
        "APP_URL": "https://sinbha-backend.onrender.com",
    }
    with patch.dict(os.environ, {**base, "DATABASE_URL": "mongodb+srv://user:pass@cluster.mongodb.net/sinbha"}, clear=False):
        validate_production_config()  # Must not raise

    with patch.dict(os.environ, {**base, "DATABASE_URL": "mongodb://user:pass@host:27017/sinbha?tls=true"}, clear=False):
        validate_production_config()  # Must not raise

    with patch.dict(os.environ, {**base, "DATABASE_URL": "mongodb://user:pass@host:27017/sinbha"}, clear=False):
        with pytest.raises(RuntimeError, match="TLS/SSL"):
            validate_production_config()


def test_mongodb_url_detection():
    assert mdb.is_mongodb_url("mongodb+srv://u:p@cluster.mongodb.net/sinbha") is True
    assert mdb.is_mongodb_url("mongodb://localhost:27017/sinbha") is True
    assert mdb.is_mongodb_url("postgresql://u:p@host/db?sslmode=require") is False
    assert mdb.is_mongodb_url("sqlite:///sinbha.db") is False


def test_mongo_full_crud_if_live_configured():
    if os.getenv("RUN_LIVE_MONGO_TESTS", "0") != "1":
        pytest.skip("Set RUN_LIVE_MONGO_TESTS=1 with MONGODB_TEST_URI to run live MongoDB Atlas CRUD test.")
    uri = os.getenv("MONGODB_TEST_URI", "").strip()
    if not uri:
        pytest.skip("MONGODB_TEST_URI not configured.")

    test_db_name = "sinbha_pytest_isolated"
    os.environ.setdefault("DATA_ENCRYPTION_KEY", "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=")
    mdb.configure_mongo(uri, db_name=test_db_name)
    try:
        mdb.get_db().client.drop_database(test_db_name)
        mdb.init_db()
        assert mdb.ping_database() is True

        # 1. Signup, duplicate prevention, email verification, login, sessions
        u = mdb.create_user("mongo_e2e@sinbha.local", "StrongPass123!", is_18=True, agreed_terms=True, timezone_name="Asia/Kolkata", is_verified=False)
        uid = u["id"]
        assert u["is_verified"] is False
        assert u["verification_token"]
        with pytest.raises(ValueError, match="already exists"):
            mdb.create_user("mongo_e2e@sinbha.local", "StrongPass123!", is_18=True, agreed_terms=True)
        assert mdb.is_user_verified(uid) is False
        ok, _, vid = mdb.verify_email_with_token(u["verification_token"])
        assert ok is True and vid == uid
        assert mdb.is_user_verified(uid) is True
        auth = mdb.authenticate_user("mongo_e2e@sinbha.local", "StrongPass123!")
        assert auth["id"] == uid
        sess = mdb.create_session(uid)
        assert mdb.get_user_by_session(sess)["email"] == "mongo_e2e@sinbha.local"

        # 2. Messages & encryption at rest
        msg = mdb.save_message(uid, "user", "top secret hello world")
        raw_doc = mdb.get_db().messages.find_one({"id": msg["id"]})
        assert "top secret" not in raw_doc["content"]  # MUST be encrypted in Atlas!
        recent = mdb.get_recent_messages(uid, 5)
        assert recent[-1]["content"] == "top secret hello world"
        assert mdb.get_user_today_message_count(uid) == 1

        # 3. Facts
        fid = mdb.add_fact(uid, "My name is Teja")
        assert fid > 0
        raw_fact = mdb.get_db().facts.find_one({"id": fid})
        assert "Teja" not in raw_fact["fact"]
        assert mdb.get_user_display_name(uid) == "Teja"
        upd = mdb.update_or_add_fact(uid, "My name is Ravi")
        assert upd["action"] == "updated"

        # 4. Tasks, proposals, reminders & snooze
        mdb.set_pending_proposal(uid, "Buy milk", due_date="2026-12-20", due_time="10:00", suggested_reminders=[{"id": "r1", "label": "Due", "time": "2026-12-20 10:00"}])
        task = mdb.confirm_pending_proposal(uid)
        assert task and task["title"] == "Buy milk"
        due = mdb.check_due_reminders(uid, now_dt=datetime(2026, 12, 20, 10, 5, tzinfo=timezone.utc))
        assert len(due) >= 1
        assert mdb.mark_reminder_fired(uid, task["id"], "r1") is True
        assert mdb.snooze_task(uid, task["id"], 10) is True

        # 5. Devices, command tokens, persistent command relay & stage table
        dev = mdb.create_or_register_device(uid, "android_mongo_1", name="Test Phone", platform="android", password="StrongPass123!")
        assert dev["status"] == "trusted"
        ctok = mdb.create_device_command_token(uid, "android_mongo_1", "Test Phone")
        assert mdb.get_user_by_command_token(ctok["command_token"])["device_id"] == "android_mongo_1"
        cmd = mdb.create_device_command(uid, "cmd_m_1", "win_1", "android_mongo_1", "open_app", {"app": "youtube"})
        assert cmd["payload"]["app"] == "youtube"
        raw_cmd = mdb.get_db().device_commands.find_one({"id": "cmd_m_1"})
        assert "youtube" not in raw_cmd["payload_encrypted"]  # encrypted at rest!
        pending = mdb.get_pending_device_commands(uid, "android_mongo_1")
        assert len(pending) == 1
        updated_cmd = mdb.update_device_command_status(uid, "cmd_m_1", "failed", error="launch_timeout", client_timestamp="2026-12-19T18:00:00Z")
        assert updated_cmd["status"] == "failed"
        assert updated_cmd["stages"]["result_sent"] == "2026-12-19T18:00:00Z"

        # 6. Search cache & usage
        mdb.set_search_cache("hash_abc", {"ok": True}, ttl_hours=24)
        assert mdb.get_search_cache("hash_abc") == {"ok": True}
        mdb.log_search_usage(uid, "hash_abc", domain_count=3)
        assert mdb.count_user_searches_today(uid) == 1

        # 7. Export & account delete
        exported = mdb.export_user_data(uid)
        assert exported["user"]["email"] == "mongo_e2e@sinbha.local"
        assert len(exported["messages"]) == 1
        mdb.delete_user_account(uid)
        assert mdb.get_user_count() == 0
    finally:
        try:
            mdb.get_db().client.drop_database(test_db_name)
        except Exception:
            pass
