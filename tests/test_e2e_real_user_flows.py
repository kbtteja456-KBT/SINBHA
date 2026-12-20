"""
End-to-End Real-User Regression Tests for all fixes made during audit:
1. Emergency STOP works immediately even with zero API keys (Rule #11).
2. GROQ_MODEL2 is honored independently of GROQ_MODEL.
3. validate_production_config accepts GEMINI_API_KEY / GROQ_API_KEY2 and rejects missing keys/localhost.
4. is_dev_or_test_env() works without NameError (sys imported).
5. command_schema supports Windows + Android commands (type_text, press_keys, find_installed_app, lock_workstation).
6. /api/devices/command-status preserves client_timestamp sent by Electron & Android.
7. /api/devices/commands/{id}/ack never overwrites 'failed' or 'sent_not_verified' with 'succeeded'.
8. email_service has zero hardcoded SMTP password fallback and supports Resend API.
"""
import asyncio
import os
import json
from unittest.mock import patch, MagicMock

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app import database as db
from app import email_service
from app.command_schema import validate_command_packet, SUPPORTED_COMMAND_TYPES
from app.llm_provider_config import build_ordered_provider_chain, telemetry
from app.security import validate_production_config, is_dev_or_test_env
from app.agent_loop import run_agent_loop


def _make_verified_user_client(email: str):
    """Creates a real verified user through the DB and returns an authenticated TestClient + user id."""
    with db.get_db_session() as s:
        existing = s.query(db.User).filter(db.User.email == email).first()
        existing_id = existing.id if existing else None

    if existing_id is not None:
        user_id = existing_id
    else:
        u = db.create_user(email, "StrongPass123!", is_18=True, agreed_terms=True)
        user_id = u["id"] if isinstance(u, dict) else u
        with db.get_db_session() as s:
            row = s.get(db.User, user_id)
            if row:
                row.is_verified = True
                s.commit()

    client = TestClient(app)
    r = client.post(
        "/api/auth/login",
        json={"email": email, "password": "StrongPass123!"},
        headers={"X-Requested-With": "XMLHttpRequest"},
    )
    assert r.status_code == 200, f"Login failed: {r.status_code} {r.text}"
    return client, user_id


def test_stop_works_without_any_api_keys():
    """Rule #11: STOP must trigger immediately even when NO LLM API keys are configured."""
    mock_db = MagicMock()
    mock_db.get_emergency_stopped.return_value = True
    with patch("app.agent_loop.get_llm_credentials", return_value=None):
        res = asyncio.run(
            run_agent_loop(
                user_id=999,
                user_message="open youtube",
                chat_history=[],
                remembered_facts=[],
                user_devices=[],
                db_module=mock_db,
            )
        )
    assert res.error == "emergency_stopped"
    assert "stopped" in res.reply.lower()


def test_groq_model2_honored_independently():
    """GROQ_API_KEY2 must use GROQ_MODEL2 when configured, not silently reuse GROQ_MODEL."""
    telemetry.lockouts.clear()
    env = {
        "GROQ_API_KEY": "gsk_primary_dummy_1",
        "GROQ_MODEL": "openai/gpt-oss-120b",
        "GROQ_API_KEY2": "gsk_secondary_dummy_2",
        "GROQ_MODEL2": "openai/gpt-oss-20b",
        "GEMINI_API_KEY": "",
        "OPENROUTER_API_KEY": "",
        "DEV_LLM_BASE_URL": "",
    }
    with patch.dict(os.environ, env, clear=False):
        chain = build_ordered_provider_chain(active_pref="auto")
    groq_entries = [c for c in chain if c["provider"] == "groq"]
    assert len(groq_entries) == 2
    assert groq_entries[0]["model"] == "openai/gpt-oss-120b"
    assert groq_entries[1]["model"] == "openai/gpt-oss-20b"


def test_validate_production_config_accepts_gemini_and_groq2():
    """Production validation must accept GEMINI_API_KEY or GROQ_API_KEY2 as valid AI keys."""
    base_env = {
        "ENV": "production",
        "GROQ_API_KEY": "",
        "GROQ_API_KEY2": "",
        "GEMINI_API_KEY": "AIza_dummy_gemini_key",
        "OPENROUTER_API_KEY": "",
        "DATABASE_URL": "postgresql://user:pass@host/db?sslmode=require",
        "DATA_ENCRYPTION_KEY": "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=",
        "APP_URL": "https://sinbha-backend.onrender.com",
    }
    with patch.dict(os.environ, base_env, clear=False):
        validate_production_config()  # Must not raise

    base_env["GEMINI_API_KEY"] = ""
    base_env["GROQ_API_KEY2"] = "gsk_dummy_key_2"
    with patch.dict(os.environ, base_env, clear=False):
        validate_production_config()  # Must not raise

    base_env["GROQ_API_KEY2"] = ""
    with patch.dict(os.environ, base_env, clear=False):
        with pytest.raises(RuntimeError, match="AI API Key is missing"):
            validate_production_config()


def test_is_dev_or_test_env_no_nameerror():
    """Previously crashed with NameError: name 'sys' is not defined when DEV_MODE=false."""
    with patch.dict(os.environ, {"ENV": "production", "DEV_MODE": "false"}, clear=False):
        assert isinstance(is_dev_or_test_env(), bool)


def test_command_schema_cross_platform_parity():
    """All Windows & Android command types handled by clients must pass schema validation."""
    for cmd_type in ("type_text", "press_keys", "find_installed_app", "lock_workstation", "get_device_status", "emergency_stop"):
        assert cmd_type in SUPPORTED_COMMAND_TYPES
    ok, err, norm = validate_command_packet({"type": "type_text", "payload": {"text": "hello world"}})
    assert ok is True, err
    assert norm["command_type"] == "type_text"
    ok2, err2, _ = validate_command_packet({"type": "lock_workstation", "payload": {}})
    assert ok2 is True, err2
    ok3, err3, _ = validate_command_packet({"type": "find_installed_app", "payload": {"query": "notepad"}})
    assert ok3 is True, err3


def test_command_status_preserves_client_timestamp_and_ack_preserves_failure():
    """
    1. /api/devices/command-status must record 'client_timestamp' from Electron/Android.
    2. /api/devices/commands/{id}/ack with status='executed' must NEVER overwrite 'failed'
       or 'sent_not_verified' with 'succeeded'.
    """
    client, user_id = _make_verified_user_client("e2e_cmd_user@sinbha.local")
    headers = {"X-Requested-With": "XMLHttpRequest"}

    # Register a trusted device
    dev_id = "win_e2e_test_device"
    db.create_or_register_device(user_id, dev_id, name="E2E Windows PC", platform="windows")

    # Create a real DB command
    cmd_id = "cmd_e2e_fail_preserve"
    db.create_device_command(
        user_id=user_id,
        cmd_id=cmd_id,
        sender_device="phone_e2e",
        target_device=dev_id,
        cmd_type="open_app",
        payload={"app": "nope"},
    )

    ts = "2026-12-19T17:20:00.000Z"
    r1 = client.post(
        "/api/devices/command-status",
        json={
            "command_id": cmd_id,
            "device_id": dev_id,
            "status": "failed",
            "error": "launch_timeout",
            "client_timestamp": ts,
        },
        headers=headers,
    )
    assert r1.status_code == 200, r1.text

    # Now simulate legacy ack with status='executed'
    r2 = client.post(
        f"/api/devices/commands/{cmd_id}/ack",
        json={"status": "executed", "command_id": cmd_id, "device_id": dev_id},
        headers=headers,
    )
    assert r2.status_code == 200, r2.text

    stored = db.get_device_command(user_id, cmd_id)
    assert stored is not None
    assert stored["status"] == "failed", f"Expected 'failed' to be preserved, got {stored['status']!r}"

    # Also verify /api/devices/command-status passes client_timestamp through to relay_manager
    with patch("app.main.relay_manager.update_command_status", return_value={"status": "started"}) as mock_upd:
        r3 = client.post(
            "/api/devices/command-status",
            json={
                "command_id": cmd_id,
                "device_id": dev_id,
                "status": "started",
                "client_timestamp": ts,
            },
            headers=headers,
        )
        assert r3.status_code == 200, r3.text
        assert mock_upd.called
        assert mock_upd.call_args.kwargs.get("client_timestamp") == ts


def test_email_service_no_hardcoded_secret_and_supports_resend():
    """Verify hardcoded Gmail App Password is gone and Resend API path is used when configured."""
    import inspect
    src = inspect.getsource(email_service.send_email_sync)
    assert "kbtteja456@gmail.com" not in src
    assert "ecfa wjgk" not in src

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    with patch.dict(os.environ, {"BREVO_API_KEY": "", "RESEND_API_KEY": "re_test_dummy_key", "MOCK_EMAIL": "false", "PYTEST_CURRENT_TEST": ""}, clear=False), \
         patch("sys.modules", {k: v for k, v in __import__("sys").modules.items() if k != "pytest"}), \
         patch("httpx.post", return_value=mock_resp) as mock_post:
        ok = email_service.send_email_sync("user@example.com", "Test", "Hello world")
    assert ok is True
    assert mock_post.called
    assert mock_post.call_args[0][0] == "https://api.resend.com/emails"
