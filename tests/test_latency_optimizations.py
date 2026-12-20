import json
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from app.agent_loop import _build_agent_system_prompt, _select_relevant_tools, run_agent_loop
from app.agent_tools import default_registry


class TestLatencyOptimizations:
    def test_tool_scoping_reduces_payload_for_everyday_chat_and_reminders(self):
        all_tools = default_registry.openai_tools_list()
        all_names = {t["function"]["name"] for t in all_tools}

        greeting_tools = _select_relevant_tools(all_names, default_registry, "hi bro", [], [])
        greeting_names = {t["function"]["name"] for t in greeting_tools}
        assert greeting_names == {
            "create_task", "complete_task", "delete_task",
            "remember_fact", "forget_fact",
            "search_web", "fetch_page",
            "list_devices", "open_app", "open_url", "open_settings",
        }

        reminder_tools = _select_relevant_tools(all_names, default_registry, "nannu 5min lo remind cheyyi", [], [])
        assert len(reminder_tools) == 11

        # Specialized intents dynamically attach their relevant tool groups
        wa_names = {t["function"]["name"] for t in _select_relevant_tools(all_names, default_registry, "read whatsapp from Mom", [], [])}
        assert {"read_whatsapp_messages", "draft_whatsapp_reply", "get_inbox_notifications"}.issubset(wa_names)

        gmail_names = {t["function"]["name"] for t in _select_relevant_tools(all_names, default_registry, "check my gmail inbox", [], [])}
        assert {"read_gmail_messages", "draft_gmail_message", "get_youtube_channel_stats", "get_google_testing_info"}.issubset(gmail_names)

        browser_names = {t["function"]["name"] for t in _select_relevant_tools(all_names, default_registry, "check price on amazon.in", [], [])}
        assert {"browser_task", "clear_browser_data"}.issubset(browser_names)

        followup_names = {
            t["function"]["name"]
            for t in _select_relevant_tools(
                all_names,
                default_registry,
                "yes send it now",
                [],
                [{"tool": "send_note", "timestamp": 9e9, "args": {}, "result_summary": "ok"}],
            )
        }
        assert "send_note" in followup_names

    @pytest.mark.asyncio
    async def test_fast_failover_skips_429_sleep_when_fallback_exists(self):
        mock_db = MagicMock()
        mock_db.get_emergency_stopped.return_value = False
        mock_db.get_active_ai_provider.return_value = "auto"

        call_log = []

        async def fake_post(url, headers=None, json=None):
            call_log.append(json.get("model"))
            resp = MagicMock()
            if len(call_log) == 1:
                resp.status_code = 429
                resp.text = "rate limit"
                return resp
            resp.status_code = 200
            resp.json.return_value = {
                "choices": [{"message": {"content": "Hey! Here right away 🐘"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 10},
            }
            return resp

        mock_client = MagicMock()
        mock_client.post = AsyncMock(side_effect=fake_post)

        primary = {"provider": "groq", "api_key": "k1", "model": "openai/gpt-oss-120b", "endpoint": "https://api.groq.com/openai/v1/chat/completions"}
        fallback = {"provider": "groq", "api_key": "k2", "model": "openai/gpt-oss-20b", "endpoint": "https://api.groq.com/openai/v1/chat/completions"}

        with patch("app.agent_loop.get_llm_credentials", return_value=primary), \
             patch("app.agent_loop._get_fallback_candidates", return_value=[fallback]), \
             patch("app.agent_loop._get_llm_http_client", return_value=mock_client), \
             patch("app.agent_loop.asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
            res = await run_agent_loop(
                user_id=1,
                user_message="hi",
                chat_history=[],
                remembered_facts=[],
                user_devices=[],
                db_module=mock_db,
                all_settings={"reminder_sound_mode": "alarm_tone"},
            )

        assert res.reply == "Hey! Here right away 🐘"
        assert call_log == ["openai/gpt-oss-120b", "openai/gpt-oss-20b"]
        assert mock_sleep.call_count == 0

    @pytest.mark.asyncio
    async def test_preloaded_device_tools_and_settings_avoid_redundant_db_calls(self):
        mock_db = MagicMock()
        mock_db.get_emergency_stopped.return_value = False
        mock_db.set_pending_proposal.return_value = 77

        mock_relay = MagicMock()
        mock_relay.get_device_supported_tools = MagicMock(side_effect=AssertionError("Should not query DB when preloaded"))

        step_calls = [
            {
                "success": True,
                "message": {
                    "content": "Got it!",
                    "tool_calls": [
                        {
                            "id": "tc_1",
                            "function": {
                                "name": "create_task",
                                "arguments": json.dumps({"title": "Drink water", "due_date": "in 10 minutes"}),
                            },
                        }
                    ],
                },
                "finish_reason": "tool_calls",
                "provider": "groq",
                "model": "openai/gpt-oss-20b",
            }
        ]

        devices = [
            {
                "device_id": "phone_1",
                "name": "Phone",
                "platform": "android",
                "status": "trusted",
                "is_online": True,
                "supported_tools": ["open_app", "ring_phone", "send_note"],
            }
        ]

        with patch("app.agent_loop.get_llm_credentials", return_value={"provider": "groq", "api_key": "k", "model": "openai/gpt-oss-20b", "endpoint": "https://api.groq.com/openai/v1/chat/completions"}), \
             patch("app.agent_loop._get_fallback_candidates", return_value=[]), \
             patch("app.agent_loop._call_llm_with_tools", new=AsyncMock(side_effect=step_calls)):
            res = await run_agent_loop(
                user_id=1,
                user_message="remind me in 10 minutes to drink water",
                chat_history=[],
                remembered_facts=[],
                user_devices=devices,
                user_timezone="Asia/Kolkata",
                db_module=mock_db,
                relay_manager=mock_relay,
                active_provider="auto",
                all_settings={"reminder_sound_mode": "voice"},
            )

        assert res.proposal is not None
        assert res.proposal["sound_mode"] == "voice"
        assert mock_relay.get_device_supported_tools.call_count == 0
        assert mock_db.get_setting.call_count == 0

    @pytest.mark.asyncio
    async def test_open_app_fast_path_skips_redundant_db_and_second_llm_round(self):
        mock_db = MagicMock()
        mock_db.get_emergency_stopped.return_value = False
        mock_db.get_setting.side_effect = AssertionError("Should use preloaded user_settings")
        mock_db.get_user_devices.side_effect = AssertionError("Should use preloaded raw_user_devices")

        raw_dev = {
            "device_id": "phone_1",
            "name": "Phone",
            "platform": "android",
            "status": "trusted",
            "is_online": True,
            "supported_tools": ["open_app", "open_url", "send_note", "ring_phone"],
            "installed_apps": [{"name": "WhatsApp", "package": "com.whatsapp"}],
        }

        mock_relay = MagicMock()
        mock_relay.is_device_connected.return_value = True
        mock_relay.resolve_installed_apps_candidates.return_value = [{"name": "WhatsApp", "package": "com.whatsapp", "score": 1.0}]
        mock_relay.get_device_supported_tools.side_effect = AssertionError("Should use preloaded supported_tools")
        mock_relay.relay_command = AsyncMock(return_value={"success": True, "result": "relayed"})
        mock_relay.wait_for_command_completion = AsyncMock(
            return_value={"status": "succeeded", "result": {"package": "com.whatsapp"}}
        )

        llm_mock = AsyncMock(
            return_value={
                "success": True,
                "message": {
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "tc_open",
                            "function": {
                                "name": "open_app",
                                "arguments": json.dumps({"name": "whatsapp", "target_device": "phone"}),
                            },
                        }
                    ],
                },
                "finish_reason": "tool_calls",
                "provider": "groq",
                "model": "openai/gpt-oss-20b",
            }
        )

        with patch("app.agent_loop.get_llm_credentials", return_value={"provider": "groq", "api_key": "k", "model": "openai/gpt-oss-20b", "endpoint": "https://api.groq.com/openai/v1/chat/completions"}), \
             patch("app.agent_loop._get_fallback_candidates", return_value=[]), \
             patch("app.agent_loop._call_llm_with_tools", new=llm_mock):
            res = await run_agent_loop(
                user_id=1,
                user_message="open whatsapp on my phone",
                chat_history=[],
                remembered_facts=[],
                user_devices=[raw_dev],
                db_module=mock_db,
                relay_manager=mock_relay,
                active_provider="auto",
                all_settings={"preferred_browser": "chrome"},
                raw_user_devices=[raw_dev],
            )

        assert res.confirmation_card is None
        assert "Opened WhatsApp on Phone" in res.reply
        assert llm_mock.call_count == 1

