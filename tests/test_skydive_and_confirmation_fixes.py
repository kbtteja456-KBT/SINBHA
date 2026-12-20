import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from fastapi.testclient import TestClient

from app.agent_loop import run_agent_loop
from app.agent_tools import default_registry
from app.android_screen_agent import _format_interactive_elements, _resolve_android_package, run_android_screen_task
from app.messages_assistant import draft_whatsapp_reply
from app.main import app
from app import database as db


class TestSkydiveAndConfirmationFixes:
    def test_tool_schemas_avoid_union_types_for_gemini_400_compat(self):
        for t in default_registry.openai_tools_list():
            props = t["function"]["parameters"].get("properties", {})
            for pname, pdef in props.items():
                assert isinstance(pdef.get("type"), str), f"{t['function']['name']}.{pname} has non-string type {pdef.get('type')}"

        # Tool.validate_args still accepts null values on optional params cleanly
        create_tool = default_registry.get("create_task")
        assert create_tool.validate_args({"title": "Drink water", "due_date": None, "notes": None}) == []
        comp_tool = default_registry.get("complete_task")
        assert comp_tool.validate_args({"query": "water", "task_id": None}) == []

    def test_frontend_generic_confirm_calls_sendMessage_not_missing_chatForm(self):
        for rel in ("www/script.js", "static/script.js"):
            txt = Path(rel).read_text(encoding="utf-8")
            assert 'document.getElementById("chatForm")' not in txt
            assert "sendMessage();" in txt

    @pytest.mark.asyncio
    async def test_draft_whatsapp_reply_extracts_direct_message(self):
        res = await draft_whatsapp_reply(
            user_id=1,
            contact_name="Sindhuuu",
            instruction="Send 'hii'",
        )
        assert res["success"] is True
        assert res["draft_text"] == "hii"

    def test_android_package_resolution_and_ui_formatting(self):
        assert _resolve_android_package("YouTube") == "com.google.android.youtube"
        assert _resolve_android_package("WhatsApp") == "com.whatsapp"
        formatted = _format_interactive_elements([
            {"text": "", "content_desc": "Search", "is_clickable": True, "is_editable": False, "bounds": {"center_x": 900, "center_y": 140}},
            {"text": "Message", "content_desc": "", "is_clickable": True, "is_editable": True, "bounds": {"center_x": 450, "center_y": 2100}},
        ])
        assert "[CLICK] Search (900,140)" in formatted
        assert "[INPUT] Message (450,2100)" in formatted

    @pytest.mark.asyncio
    async def test_status_400_fails_over_cleanly_to_secondary_provider(self):
        mock_db = MagicMock()
        mock_db.get_emergency_stopped.return_value = False
        mock_db.get_active_ai_provider.return_value = "auto"

        calls = []

        async def fake_post(url, headers=None, json=None):
            calls.append(json.get("model"))
            resp = MagicMock()
            if len(calls) == 1:
                resp.status_code = 400
                resp.json.return_value = {"error": {"code": "tool_use_failed", "message": "bad tool format"}}
                return resp
            resp.status_code = 200
            resp.json.return_value = {
                "choices": [{"message": {"content": "Opening Sindhuuu's chat on WhatsApp!"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 12},
            }
            return resp

        mock_client = MagicMock()
        mock_client.post = AsyncMock(side_effect=fake_post)
        primary = {"provider": "groq", "api_key": "k1", "model": "openai/gpt-oss-20b", "endpoint": "https://api.groq.com/openai/v1/chat/completions"}
        fallback = {"provider": "gemini", "api_key": "k2", "model": "gemini-2.5-flash", "endpoint": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"}

        with patch("app.agent_loop.get_llm_credentials", return_value=primary), \
             patch("app.agent_loop._get_fallback_candidates", return_value=[fallback]), \
             patch("app.agent_loop._get_llm_http_client", return_value=mock_client):
            res = await run_agent_loop(
                user_id=1,
                user_message="In WhatsApp open sindhuuu chat",
                chat_history=[],
                remembered_facts=[],
                user_devices=[],
                db_module=mock_db,
                all_settings={},
            )

        assert calls == ["openai/gpt-oss-20b", "gemini-2.5-flash"]
        assert res.error is None
        assert "Sindhuuu" in res.reply

    def test_end_to_end_confirm_android_screen_task_via_chat(self):
        email = f"skydive_e2e_{int(__import__('time').time()*1000)}@sinbha.local"
        u = db.create_user(email, "hashed_pw_test", "Skydive Tester", "UTC")
        uid = u["id"] if isinstance(u, dict) else u
        vtok = db.create_email_verification_token(uid)
        db.verify_email_with_token(vtok)
        tok = db.create_session(uid)

        client = TestClient(app)
        headers = {"Authorization": f"Bearer {tok}"}

        llm_first = AsyncMock(
            return_value={
                "success": True,
                "message": {
                    "content": "Want me to open YouTube and play the trailer?",
                    "tool_calls": [
                        {
                            "id": "tc_sky_1",
                            "function": {
                                "name": "android_screen_task",
                                "arguments": json.dumps({"goal": "open YouTube app and search for Reality movie trailer and play it", "target_device": "phone"}),
                            },
                        }
                    ],
                },
                "finish_reason": "tool_calls",
                "provider": "groq",
                "model": "openai/gpt-oss-20b",
            }
        )

        mock_skydive_exec = AsyncMock(
            return_value={
                "success": True,
                "status": "succeeded",
                "summary": "Opened YouTube, searched 'Reality movie trailer', and started playing it.",
                "step_log": [{"step": 1, "action": "open_app", "status": "ok", "details": "YouTube"}],
            }
        )

        with patch("app.agent_loop.get_llm_credentials", return_value={"provider": "groq", "api_key": "k1", "model": "openai/gpt-oss-20b", "endpoint": "https://api.groq.com/openai/v1/chat/completions"}), \
             patch("app.agent_loop._call_llm_with_tools", new=llm_first), \
             patch("app.android_screen_agent.run_android_screen_task", new=mock_skydive_exec):
            # Step 1: User requests multi-step phone UI goal -> deferred with confirmation card (NOT executed early!)
            r1 = client.post("/api/chat", json={"message": "open YouTube app and search for Reality movie trailer and play it"}, headers=headers)
            assert r1.status_code == 200
            d1 = r1.json()
            assert d1["proposal"]["type"] == "confirm_android_screen_task"
            assert mock_skydive_exec.call_count == 0

            # Step 2: User taps '✓ Yes, proceed' -> sends 'yes, proceed' -> backend executes Text Skydive!
            r2 = client.post("/api/chat", json={"message": "yes, proceed"}, headers=headers)
            assert r2.status_code == 200
            d2 = r2.json()
            assert mock_skydive_exec.call_count == 1
            assert mock_skydive_exec.call_args.kwargs.get("already_confirmed") is True
            assert "Reality movie trailer" in d2["reply"]
            assert d2["action_receipt"]["status"] == "succeeded"
