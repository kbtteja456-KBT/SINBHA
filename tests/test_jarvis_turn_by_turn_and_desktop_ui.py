import time
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from app.agent_loop import _select_relevant_tools
from app.agent_tools import default_registry
from app.android_screen_agent import (
    active_screen_sessions,
    get_screen_session,
    run_android_screen_task,
    update_screen_session,
)
from app.command_schema import is_command_supported_by_device, validate_command_packet
from app.screen_agent import run_screen_task_loop, run_windows_ui_relay_loop


class TestJarvisTurnByTurnAndDesktopUI:
    def test_desktop_screen_action_schema_supported(self):
        pkt = {
            "id": "cmd_win_1",
            "sender_device": "phone_1",
            "target_device": "win_1",
            "type": "desktop_screen_action",
            "payload": {"action": "click_element", "target": "Bluetooth"},
        }
        ok, err, norm = validate_command_packet(pkt)
        assert ok is True, f"Expected valid packet, got: {err}"
        assert norm["type"] == "desktop_screen_action"
        assert is_command_supported_by_device("desktop_screen_action", "windows") is True
        assert is_command_supported_by_device("desktop_screen_action", "laptop") is True

    def test_followup_screen_tools_selected_after_open_settings(self):
        allowed = {t.name for t in default_registry.all_tools()}
        tools = _select_relevant_tools(
            allowed_tool_names=allowed,
            registry=default_registry,
            user_message="on bluetooth",
            chat_history=[
                {"role": "user", "content": "open settings on my phone"},
                {"role": "assistant", "content": "Opened Settings."},
            ],
            active_task_history=[{"tool": "open_settings", "args": {"page": "settings"}}],
        )
        names = {t["function"]["name"] for t in tools}
        assert "android_screen_task" in names
        assert "screen_task" in names

    @pytest.mark.asyncio
    async def test_android_turn_by_turn_screen_session_persists(self):
        user_id = 91042
        active_screen_sessions.pop((user_id, "phone"), None)

        mock_db = MagicMock()
        mock_db.get_emergency_stopped.return_value = False

        # Turn 1: inside Settings, search for Bluetooth
        res1 = await run_android_screen_task(
            user_id=user_id,
            goal="search for bluetooth",
            db_module=mock_db,
            mock_tree_provider=lambda step: {
                "package": "com.android.settings",
                "visible_text": "Settings\nSearch settings\nBluetooth",
                "nodes": [
                    {
                        "text": "Bluetooth",
                        "is_clickable": True,
                        "is_editable": False,
                        "bounds": {"center_x": 300, "center_y": 500},
                    }
                ],
            },
            mock_action_executor=lambda step, tree: (
                {"action": "tap_element", "target": "Bluetooth"}
                if step == 1
                else {"action": "finished", "summary": "Searched and found Bluetooth in Settings."}
            ),
            already_confirmed=True,
        )
        assert res1["success"] is True
        sess = get_screen_session(user_id, "phone")
        assert sess is not None
        assert sess["app_or_window"] == "com.android.settings"
        assert "Searched and found Bluetooth" in sess["last_goal"] or sess["last_goal"] == "search for bluetooth"

        # Turn 2: verify prompt passed to action model includes PREVIOUS TURN SCREEN SESSION
        captured_prompts = []

        async def fake_action_model(prompt_text, creds, platform_mode="android"):
            captured_prompts.append(prompt_text)
            return '{"action": "finished", "summary": "Turned Bluetooth ON."}'

        with patch("app.android_screen_agent.call_android_action_model", side_effect=fake_action_model):
            res2 = await run_android_screen_task(
                user_id=user_id,
                goal="on bluetooth",
                db_module=mock_db,
                mock_tree_provider=lambda step: {
                    "package": "com.android.settings",
                    "visible_text": "Bluetooth\nOff",
                    "nodes": [
                        {
                            "text": "Use Bluetooth",
                            "is_clickable": True,
                            "is_editable": False,
                            "bounds": {"center_x": 920, "center_y": 420},
                        }
                    ],
                },
                already_confirmed=True,
            )
        assert res2["success"] is True
        assert len(captured_prompts) == 1
        assert "PREVIOUS TURN SCREEN SESSION" in captured_prompts[0]
        assert "com.android.settings" in captured_prompts[0]
        active_screen_sessions.pop((user_id, "phone"), None)

    @pytest.mark.asyncio
    async def test_windows_ui_relay_loop_executes_and_gates_safely(self):
        user_id = 91043
        active_screen_sessions.pop((user_id, "laptop"), None)

        mock_db = MagicMock()
        mock_db.get_emergency_stopped.return_value = False
        mock_db.get_user_devices.return_value = [
            {"device_id": "win_laptop_1", "platform": "windows", "status": "trusted", "name": "My Laptop"}
        ]

        mock_relay = MagicMock()
        mock_relay.is_device_connected.return_value = True
        mock_relay.notify_screen_agent_state = AsyncMock()
        mock_relay.relay_command = AsyncMock(return_value={"success": True})
        mock_relay.wait_for_command_completion = AsyncMock(
            side_effect=[
                # Step 1 dump_tree
                {
                    "success": True,
                    "result": {
                        "success": True,
                        "window_title": "Settings",
                        "visible_text": "Bluetooth & devices\nOff",
                        "nodes": [
                            {
                                "name": "Bluetooth",
                                "role": "ToggleSwitch",
                                "is_clickable": True,
                                "is_editable": False,
                                "bounds": {"center_x": 620, "center_y": 310},
                            }
                        ],
                    },
                },
                # Step 1 click_element result
                {"success": True, "result": {"success": True, "message": "Clicked 'Bluetooth' in 'Settings'"}},
                # Step 2 dump_tree
                {
                    "success": True,
                    "result": {
                        "success": True,
                        "window_title": "Settings",
                        "visible_text": "Bluetooth & devices\nOn",
                        "nodes": [],
                    },
                },
            ]
        )

        replies = iter([
            '{"action": "click_element", "target": "Bluetooth"}',
            '{"action": "finished", "summary": "Turned Bluetooth ON in Windows Settings."}',
        ])

        with patch("app.screen_agent.db", mock_db), patch(
            "app.android_screen_agent.call_android_action_model",
            new=AsyncMock(side_effect=lambda *a, **kw: next(replies)),
        ):
            res = await run_screen_task_loop(
                user_id=user_id,
                goal="turn on bluetooth in Windows Settings",
                relay_manager=mock_relay,
                max_steps=5,
                already_confirmed=True,
            )

        assert res["success"] is True
        assert res["status"] == "done"
        assert "Bluetooth" in res["message"]
        # Verify relay sent desktop_screen_action commands (not Render Linux capture!)
        assert mock_relay.relay_command.call_count == 3
        first_cmd = mock_relay.relay_command.call_args_list[0].args[1]
        assert first_cmd["type"] == "desktop_screen_action"
        assert first_cmd["target_device"] == "win_laptop_1"

        # Sensitive banking/password window must be blocked cleanly
        blocked_res = await run_windows_ui_relay_loop(
            user_id=user_id,
            goal="click reveal password",
            relay_manager=mock_relay,
            db_module=mock_db,
            mock_tree_provider=lambda s: {"success": True, "window_title": "Bitwarden Vault", "nodes": []},
        )
        assert blocked_res["success"] is False
        assert blocked_res["error"] == "NEVER_TOUCH_WINDOW_BLOCKED"
        active_screen_sessions.pop((user_id, "laptop"), None)

    def test_relative_reminder_after_1min_and_confirm_preserves_suggested_reminders(self):
        import datetime as dt
        from app.ai_brain import parse_relative_datetime
        from app.android_screen_agent import _format_interactive_elements
        from app.agent_loop import _build_agent_system_prompt

        base = dt.datetime(2026, 12, 20, 15, 10)
        for phrase in ("after 1min", "after 1 minute", "1 min", "in 1min"):
            parsed = parse_relative_datetime(phrase, base_dt=base, user_timezone="Asia/Kolkata")
            assert parsed["time_specified"] is True, f"Failed phrase: {phrase} -> {parsed}"
            assert parsed["due_time"] == "15:11", f"Unexpected time for {phrase}: {parsed}"
            assert any(r.get("id") == "exact_due" for r in parsed["suggested_reminders"])

        # Interactive elements formatting must preserve clickable ancestor rows & toggle state
        formatted = _format_interactive_elements([
            {"text": "Search settings", "has_clickable_ancestor": True, "is_clickable": False, "is_editable": False, "bounds": {"center_x": 400, "center_y": 180}},
            {"text": "Use Bluetooth", "is_checkable": True, "is_checked": False, "is_clickable": True, "bounds": {"center_x": 850, "center_y": 320}},
        ])
        assert "[CLICK] Search settings (400,180)" in formatted
        assert "[TOGGLE OFF] Use Bluetooth (850,320)" in formatted

        # ScreenSession injects active device into system prompt
        update_screen_session(91044, "phone", "com.android.settings", "open settings", "opened settings on phone")
        prompt = _build_agent_system_prompt("Asia/Kolkata", [], user_devices=[], active_task_history=[], user_id=91044)
        assert "ACTIVE SCREEN SESSION" in prompt
        assert "phone: current_app=com.android.settings" in prompt
        active_screen_sessions.pop((91044, "phone"), None)

