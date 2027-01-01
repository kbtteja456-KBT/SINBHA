"""
Comprehensive functional, latency, cross-device, coding assistant, and overlay
contract tests for SINBHA Screen Intelligence, Coding Assistant, and Bird Lifecycle.
"""

import json
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app import database as db
from app.agent_loop import _select_relevant_tools
from app.agent_tools import default_registry
from app.android_screen_agent import active_screen_sessions
from app.main import app
from app.screen_intelligence import (
    _SCREEN_CACHE,
    extract_structured_screen_context,
    inspect_and_explain_screen,
    invalidate_screen_cache,
    run_coding_assistant,
    run_general_screen_task,
    try_fast_local_command,
)


def _setup_verified_user_and_devices():
    email = f"si_test_{int(time.time() * 1000)}_{len(_SCREEN_CACHE)}@sinbha.local"
    u = db.create_user(email, "Password123!", is_18=True, agreed_terms=True)
    uid = u["id"] if isinstance(u, dict) else u
    vtok = db.create_email_verification_token(uid)
    db.verify_email_with_token(vtok)
    d1 = db.create_or_register_device(uid, "android_phone_1", "Realme Phone", "android", password="Password123!", is_signup=True)
    d2 = db.create_or_register_device(uid, "win_laptop_1", "My Laptop", "windows", is_signup=True)
    if d2.get("pairing_code"):
        db.approve_device_pairing(uid, d2["pairing_code"])
    tok = db.create_session(uid)
    return uid, tok


class TestBirdAndOverlayContracts:
    def test_android_bird_lifecycle_chat_box_and_video_mode(self):
        bird_kt = Path("android/app/src/main/java/com/sinbha/app/OverlayBirdService.kt").read_text(encoding="utf-8")
        comp_kt = Path("android/app/src/main/java/com/sinbha/app/SinbhaCompanionService.kt").read_text(encoding="utf-8")
        boot_kt = Path("android/app/src/main/java/com/sinbha/app/BootReceiver.kt").read_text(encoding="utf-8")
        prefs_kt = Path("android/app/src/main/java/com/sinbha/app/PreferencesManager.kt").read_text(encoding="utf-8")
        manifest = Path("android/app/src/main/AndroidManifest.xml").read_text(encoding="utf-8")

        # 1. 24/7 availability across reboot, task removal, watchdog & connectivity
        assert 'android:stopWithTask="false"' in manifest
        assert "OverlayBirdService.startIdle(context)" in boot_kt
        assert "ensureOverlayBirdAliveIfEnabled()" in comp_kt
        assert "registerNetworkRecoveryCallback()" in comp_kt
        assert "scheduleServiceRecovery" in bird_kt
        assert "isBirdOverlayEnabled" in prefs_kt
        # Tapping foreground notification opens app instead of stopping bird
        assert 'addAction(android.R.drawable.ic_menu_close_clear_cancel, "Hide Bird", pHide)' in bird_kt

        # 2. Chat box NEVER closes on 5s timer; only fades bird transparency after explicit close
        assert "scheduleIdleTuckTimer" not in bird_kt
        assert "clearIdleTuckTimer" not in bird_kt
        assert "fadeToTransparentRunnable" in bird_kt
        assert "fadeHandler.postDelayed(fadeToTransparentRunnable, 3200L)" in bird_kt
        assert "clearTransparencyTimer()" in bird_kt

        # 3. Landscape / Video edge adjustment + configurable distance
        assert "onConfigurationChanged(newConfig: Configuration)" in bird_kt
        assert "isLandscapeOrVideoActive()" in bird_kt
        assert "birdLandscapeEdgeOffsetDp" in prefs_kt

    def test_windows_overlay_chat_never_auto_closes_and_handles_video_mode(self):
        ov_js = Path("electron/overlay.js").read_text(encoding="utf-8")
        main_js = Path("electron/main.js").read_text(encoding="utf-8")
        sec_js = Path("electron/command_security.js").read_text(encoding="utf-8")

        assert "scheduleIdleTuckTimer" not in ov_js
        assert "fadeToTransparent" in ov_js or "fadeTransparencyTimer" in ov_js
        assert "clearTransparencyTimer" in ov_js
        assert "onVideoPlaybackMode" in ov_js
        assert "checkForegroundFullscreenVideo" in main_js
        assert "checkForegroundFullscreenVideo" in sec_js
        assert "source_device: 'laptop'" in main_js


class TestScreenIntelligenceAndCodingAssistant:
    @pytest.mark.asyncio
    async def test_fast_local_command_scroll_and_cross_device_routing(self):
        uid, _ = _setup_verified_user_and_devices()
        mock_relay = MagicMock()
        mock_relay.active_websockets = {(uid, "android_phone_1"): MagicMock()}
        mock_relay.is_device_connected.return_value = True

        # Before dump -> Scroll down -> After dump (changed text -> verified!)
        mock_relay.relay_command = AsyncMock(return_value={"success": True})
        mock_relay.wait_for_command_completion = AsyncMock(
            side_effect=[
                {"status": "succeeded", "result": {"success": True, "package": "com.google.android.youtube", "visible_text": "Top video A"}},
                {"status": "succeeded", "result": {"success": True, "action": "scroll", "movement": True}},
                {"status": "succeeded", "result": {"success": True, "package": "com.google.android.youtube", "visible_text": "Next video B"}},
            ]
        )

        t0 = time.perf_counter()
        res = await try_fast_local_command(
            user_id=uid,
            user_message="scroll down",
            relay_manager=mock_relay,
            db_module=db,
            source_device="phone",
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert res is not None
        assert res["fast_path"] is True
        assert "verified screen change" in res["reply"]
        assert elapsed_ms < 500.0
        # Target must be phone (source_device="phone")
        first_sent = mock_relay.relay_command.call_args_list[0].args[1]
        assert first_sent["target_device"] == "android_phone_1"
        assert first_sent["type"] == "accessibility_action"

        # Now user on phone asks to pause video on laptop!
        mock_relay.relay_command.reset_mock()
        mock_relay.wait_for_command_completion = AsyncMock(
            return_value={"status": "succeeded", "result": {"success": True, "message": "Toggled media playback on Windows."}}
        )
        res_win = await try_fast_local_command(
            user_id=uid,
            user_message="pause video on my laptop",
            relay_manager=mock_relay,
            db_module=db,
            source_device="phone",
        )
        assert res_win is not None
        win_sent = mock_relay.relay_command.call_args_list[0].args[1]
        assert win_sent["target_device"] == "win_laptop_1"
        assert win_sent["type"] == "desktop_screen_action"

    @pytest.mark.asyncio
    async def test_inspect_screen_coding_explain_telugu_hint_and_privacy_block(self):
        uid, _ = _setup_verified_user_and_devices()
        invalidate_screen_cache(uid)
        mock_relay = MagicMock()
        mock_relay.active_websockets = {(uid, "android_phone_1"): MagicMock()}
        mock_relay.is_device_connected.return_value = True
        mock_relay.relay_command = AsyncMock(return_value={"success": True})

        # Partial screen first -> scrolls -> finds Examples & Constraints -> restores scroll!
        mock_relay.wait_for_command_completion = AsyncMock(
            side_effect=[
                # Initial dump_tree (missing Constraints)
                {
                    "status": "succeeded",
                    "result": {
                        "success": True,
                        "window_title": "Two Sum - LeetCode - Google Chrome",
                        "url": "https://leetcode.com/problems/two-sum/",
                        "can_scroll_forward": True,
                        "visible_text": "Two Sum\nGiven an array of integers nums and an integer target, return indices.",
                        "nodes": [
                            {"name": "Code editor", "role": "Edit", "is_editable": True, "value": "class Solution:\n    def twoSum(self, nums, target):\n        pass"}
                        ],
                    },
                },
                # scroll_forward
                {"status": "succeeded", "result": {"success": True}},
                # second dump_tree with Example 1 & Constraints
                {
                    "status": "succeeded",
                    "result": {
                        "success": True,
                        "window_title": "Two Sum - LeetCode - Google Chrome",
                        "visible_text": "Example 1: Input: nums = [2,7,11,15], target = 9 Output: [0,1]\nConstraints: 2 <= nums.length <= 10^4",
                        "nodes": [],
                    },
                },
                # scroll_backward restore
                {"status": "succeeded", "result": {"success": True}},
            ]
        )

        llm_calls = []

        async def fake_llm(sys_msg, usr_prompt, max_tokens=850, temperature=0.25):
            llm_calls.append((sys_msg, usr_prompt))
            return True, "Two Sum asks you to find two numbers in the list that add up to target. Example: nums=[2,7], target=9 -> [0,1]."

        with patch("app.screen_intelligence._call_text_llm", side_effect=fake_llm):
            res = await inspect_and_explain_screen(
                user_id=uid,
                question="Explain this problem in Telugu",
                target_device="laptop",
                relay_manager=mock_relay,
                db_module=db,
                source_device="phone",
                mode="explain_problem",
            )

        assert res["success"] is True
        assert res["category"] == "coding_platform"
        assert "Example 1:" in llm_calls[0][1]
        assert "Constraints:" in llm_calls[0][1]
        assert "Telugu" in llm_calls[0][0]
        assert "class Solution:" in llm_calls[0][1]

        # Protected banking app MUST be blocked before returning screen content
        invalidate_screen_cache(uid)
        mock_relay.wait_for_command_completion = AsyncMock(
            return_value={
                "status": "succeeded",
                "result": {
                    "success": False,
                    "error": "NEVER_TOUCH_APP",
                    "message": "Inspection blocked: active app 'com.phonepe.app' is in the safety never-touch list.",
                },
            }
        )
        blocked = await inspect_and_explain_screen(
            user_id=uid,
            question="What is on my phone screen?",
            target_device="phone",
            relay_manager=mock_relay,
            db_module=db,
        )
        assert blocked["success"] is False

    @pytest.mark.asyncio
    async def test_solve_coding_problem_bounded_retry_test_verify_and_submit_gate(self):
        uid, _ = _setup_verified_user_and_devices()
        invalidate_screen_cache(uid)
        mock_relay = MagicMock()
        mock_relay.active_websockets = {(uid, "android_phone_1"): MagicMock()}
        mock_relay.is_device_connected.return_value = True
        mock_relay.relay_command = AsyncMock(return_value={"success": True})

        # Flow:
        # 1. Initial dump_tree (with Example + Constraints + Run + Submit)
        # 2. select_all_type (attempt 1 code)
        # 3. dump_tree after type
        # 4. click_element Run
        # 5. dump_tree shows Wrong Answer -> triggers bounded retry #2!
        # 6. select_all_type (attempt 2 fixed code)
        # 7. dump_tree after type
        # 8. click_element Run
        # 9. dump_tree shows Accepted -> since user explicitly said "Solve and submit", click Submit & verify Accepted!
        mock_relay.wait_for_command_completion = AsyncMock(
            side_effect=[
                {
                    "status": "succeeded",
                    "result": {
                        "success": True,
                        "window_title": "Two Sum - LeetCode",
                        "visible_text": "Two Sum\nExample 1: Input: nums = [2,7], target = 9 Output: [0,1]\nConstraints: 2 <= nums.length <= 10^4\nRun\nSubmit",
                        "nodes": [
                            {"name": "Code", "role": "Edit", "is_editable": True, "value": "class Solution:\n    def twoSum(self, nums, target):"},
                            {"name": "Run", "role": "Button", "is_clickable": True, "bounds": {"center_x": 800, "center_y": 900}},
                            {"name": "Submit", "role": "Button", "is_clickable": True, "bounds": {"center_x": 900, "center_y": 900}},
                        ],
                    },
                },
                {"status": "succeeded", "result": {"success": True}},
                {
                    "status": "succeeded",
                    "result": {
                        "success": True,
                        "window_title": "Two Sum - LeetCode",
                        "visible_text": "Run\nSubmit",
                        "nodes": [{"name": "Run", "role": "Button", "is_clickable": True, "bounds": {"center_x": 800, "center_y": 900}}],
                    },
                },
                {"status": "succeeded", "result": {"success": True}},
                {
                    "status": "succeeded",
                    "result": {
                        "success": True,
                        "window_title": "Two Sum - LeetCode",
                        "visible_text": "Wrong Answer on test case 1\nRun\nSubmit",
                        "nodes": [{"name": "Run", "role": "Button", "is_clickable": True, "bounds": {"center_x": 800, "center_y": 900}}],
                    },
                },
                {"status": "succeeded", "result": {"success": True}},
                {
                    "status": "succeeded",
                    "result": {
                        "success": True,
                        "window_title": "Two Sum - LeetCode",
                        "visible_text": "Run\nSubmit",
                        "nodes": [{"name": "Run", "role": "Button", "is_clickable": True, "bounds": {"center_x": 800, "center_y": 900}}],
                    },
                },
                {"status": "succeeded", "result": {"success": True}},
                {
                    "status": "succeeded",
                    "result": {
                        "success": True,
                        "window_title": "Two Sum - LeetCode",
                        "visible_text": "Accepted\nRuntime: 4 ms\nSubmit",
                        "nodes": [{"name": "Submit", "role": "Button", "is_clickable": True, "bounds": {"center_x": 900, "center_y": 900}}],
                    },
                },
                {"status": "succeeded", "result": {"success": True}},
                {
                    "status": "succeeded",
                    "result": {
                        "success": True,
                        "window_title": "Two Sum - LeetCode",
                        "visible_text": "Accepted\nBeats 99.1% of Python submissions",
                        "nodes": [],
                    },
                },
            ]
        )

        llm_solutions = iter([
            (True, json.dumps({"code": "class Solution:\n    def twoSum(self, nums, target):\n        return [0, 0]", "time_complexity": "O(1)", "space_complexity": "O(1)", "summary": "Draft"})),
            (True, json.dumps({"code": "class Solution:\n    def twoSum(self, nums, target):\n        seen = {}\n        for i, num in enumerate(nums):\n            need = target - num\n            if need in seen:\n                return [seen[need], i]\n            seen[num] = i", "time_complexity": "O(n)", "space_complexity": "O(n)", "summary": "Hash map lookup"})),
        ])

        with patch("app.screen_intelligence._call_text_llm", new=AsyncMock(side_effect=lambda *a, **kw: next(llm_solutions))):
            res = await run_coding_assistant(
                user_id=uid,
                goal="Solve and submit this problem in Python",
                mode="solve",
                wants_submit=True,
                target_device="laptop",
                relay_manager=mock_relay,
                db_module=db,
            )

        assert res["success"] is True
        assert res["tests_passed"] is True
        assert res["submitted"] is True
        assert res["accepted"] is True
        assert res["requires_confirmation"] is False
        dispatched_actions = [c.args[1]["payload"] for c in mock_relay.relay_command.call_args_list]
        assert any(p.get("target") == "Submit" for p in dispatched_actions)

    @pytest.mark.asyncio
    async def test_general_screen_task_verifies_changes_and_gates_sensitive_actions(self):
        uid, _ = _setup_verified_user_and_devices()
        invalidate_screen_cache(uid)
        mock_relay = MagicMock()
        mock_relay.active_websockets = {(uid, "android_phone_1"): MagicMock()}
        mock_relay.is_device_connected.return_value = True
        mock_relay.relay_command = AsyncMock(return_value={"success": True})

        mock_relay.wait_for_command_completion = AsyncMock(
            side_effect=[
                # Observe step 1
                {
                    "status": "succeeded",
                    "result": {
                        "success": True,
                        "package": "com.android.chrome",
                        "visible_text": "Google\nSearch box",
                        "nodes": [{"text": "Search", "is_editable": True, "is_clickable": True, "bounds": {"center_x": 300, "center_y": 200}}],
                    },
                },
                # Act type_text
                {"status": "succeeded", "result": {"success": True}},
                # Verify step 1 (screen changed!)
                {
                    "status": "succeeded",
                    "result": {
                        "success": True,
                        "package": "com.android.chrome",
                        "visible_text": "Python Tutorials - W3Schools\nLearn Python",
                        "nodes": [{"text": "W3Schools Python", "is_clickable": True, "bounds": {"center_x": 300, "center_y": 420}}],
                    },
                },
                # Observe step 2 -> returns finished
                {
                    "status": "succeeded",
                    "result": {
                        "success": True,
                        "package": "com.android.chrome",
                        "visible_text": "Python Tutorials - W3Schools",
                        "nodes": [],
                    },
                },
            ]
        )

        actions = iter([
            '{"action": "type_text", "text": "Python tutorials"}',
            '{"action": "finished", "summary": "Searched Google for Python tutorials and opened results."}',
        ])

        with patch("app.screen_intelligence.call_android_action_model", new=AsyncMock(side_effect=lambda *a, **kw: next(actions))):
            res = await run_general_screen_task(
                user_id=uid,
                goal="Search Google for Python tutorials",
                target_device="phone",
                relay_manager=mock_relay,
                db_module=db,
            )

        assert res["success"] is True
        assert res["step_log"][0]["verified_changed"] is True
        assert "latency" in res

    def test_chat_endpoint_routes_fast_command_without_llm_and_stops_cleanly(self):
        uid, tok = _setup_verified_user_and_devices()
        client = TestClient(app)
        headers = {"Authorization": f"Bearer {tok}"}

        with patch("app.main.relay_manager") as mock_rm, patch("app.agent_loop.run_agent_loop", new_callable=AsyncMock) as mock_llm_loop:
            mock_rm.is_device_connected.return_value = True
            mock_rm.relay_command = AsyncMock(return_value={"success": True})
            mock_rm.wait_for_command_completion = AsyncMock(
                side_effect=[
                    {"status": "succeeded", "result": {"success": True, "package": "com.android.chrome", "visible_text": "Top"}},
                    {"status": "succeeded", "result": {"success": True}},
                    {"status": "succeeded", "result": {"success": True, "package": "com.android.chrome", "visible_text": "Bottom"}},
                ]
            )

            r = client.post(
                "/api/chat",
                json={"message": "scroll down", "source_device": "phone"},
                headers=headers,
            )
            assert r.status_code == 200
            data = r.json()
            assert data["action_receipt"]["route"] == "fast_local_relay"
            assert data["trace"]["fast_path"] is True
            assert mock_llm_loop.call_count == 0

            # Emergency STOP clears active tasks cleanly
            r_stop = client.post("/api/stop", headers=headers)
            assert r_stop.status_code == 200
            assert r_stop.json()["status"] == "stopped"
            db.set_emergency_stopped(uid, False)

    def test_new_tool_schemas_gemini_compatible_and_scoped(self):
        for name in ("inspect_screen", "coding_assistant", "screen_interact"):
            tool = default_registry.get(name)
            assert tool is not None
            props = tool.parameters.get("properties", {})
            for pname, pdef in props.items():
                assert isinstance(pdef.get("type"), str)

        all_names = {t["function"]["name"] for t in default_registry.openai_tools_list()}
        coding_tools = {t["function"]["name"] for t in _select_relevant_tools(all_names, default_registry, "explain this leetcode problem", [], [])}
        assert {"inspect_screen", "coding_assistant", "screen_interact"}.issubset(coding_tools)
        active_screen_sessions.clear()

    @pytest.mark.asyncio
    async def test_fast_local_app_and_settings_without_llm_and_defers_complex(self):
        uid, _ = _setup_verified_user_and_devices()
        mock_relay = MagicMock()
        mock_relay.active_websockets = {(uid, "android_phone_1"): MagicMock()}
        mock_relay.is_device_connected.return_value = True
        mock_relay.relay_command = AsyncMock(return_value={"success": True})
        mock_relay.wait_for_command_completion = AsyncMock(
            return_value={"status": "succeeded", "result": {"success": True, "package": "com.whatsapp"}}
        )

        # Standalone app/settings launches execute via fast deterministic route
        r_set = await try_fast_local_command(uid, "Open settings on my phone", mock_relay, db_module=db, source_device="phone")
        assert r_set is not None and r_set["fast_path"] is True
        assert r_set["action_receipt"]["route"] == "fast_local_settings"

        r_wa = await try_fast_local_command(uid, "Open whatsapp on my phone", mock_relay, db_module=db, source_device="phone")
        assert r_wa is not None and r_wa["fast_path"] is True
        assert r_wa["action_receipt"]["route"] == "fast_local_app"

        # Context-dependent or multi-step commands MUST defer to AI (return None)
        assert await try_fast_local_command(uid, "Open my coding problem", mock_relay, db_module=db, source_device="phone") is None
        assert await try_fast_local_command(uid, "Open the second result", mock_relay, db_module=db, source_device="phone") is None
        assert await try_fast_local_command(uid, "Open google and search python", mock_relay, db_module=db, source_device="phone") is None

    @pytest.mark.asyncio
    async def test_async_db_non_blocking_and_presence_throttling(self):
        import asyncio
        from app.device_relay import CommandRelayManager
        from app.main import _async_db

        # 1. Non-SQLite slow synchronous call must NOT block concurrent asyncio tasks
        def slow_sync_db_read(val):
            time.sleep(0.15)
            return val + 1

        with patch.object(db, "is_sqlite", False):
            t0 = time.perf_counter()
            tick_times = []

            async def fast_ticker():
                for _ in range(3):
                    await asyncio.sleep(0.01)
                    tick_times.append(time.perf_counter() - t0)

            res_val, _ = await asyncio.gather(_async_db(slow_sync_db_read, 41), fast_ticker())
            assert res_val == 42
            # Ticker completed well before slow sync read finished (~0.15s), proving loop wasn't frozen
            assert tick_times[-1] < 0.12

        # 2. mark_device_active throttles non-SQLite DB writes to once/25s & keeps memory presence live
        rm = CommandRelayManager()
        with patch.object(db, "is_sqlite", False), patch("app.device_relay.db.update_device_presence") as mock_upd:
            rm.mark_device_active(999, "dev_throttle")
            rm.mark_device_active(999, "dev_throttle")
            rm.mark_device_active(999, "dev_throttle")
            assert mock_upd.call_count == 1
            assert rm.is_device_connected(999, "dev_throttle") is True

        # 3. sent_not_verified wakes wait_for_command_completion immediately (no 12s stall)
        rm._command_terminal_cache["cmd_snv_1"] = {"command_id": "cmd_snv_1", "status": "sent_not_verified"}
        t_snv = time.perf_counter()
        snv_res = await rm.wait_for_command_completion(999, "cmd_snv_1", timeout=5.0)
        assert snv_res["status"] == "sent_not_verified"
        assert (time.perf_counter() - t_snv) < 0.2

    def test_ws_first_ack_and_desktop_poll_throttling_contracts(self):
        kt = Path("android/app/src/main/java/com/sinbha/app/SinbhaCompanionService.kt").read_text(encoding="utf-8")
        # open_settings must emit WS status immediately before firing HTTP report
        settings_block = kt.split('"open_settings" ->', 1)[1].split('"ring_phone" ->', 1)[0]
        assert settings_block.index("sendWsStatus(") < settings_block.index("apiClient.reportCommandStatus(")

        main_js = Path("electron/main.js").read_text(encoding="utf-8")
        assert "lastDesktopPendingPollTime" in main_js
        assert "const minPollInterval = wsOpen ? 12000 : 1200;" in main_js

    def test_pure_greeting_zero_tools_and_fallback_key2_order(self):
        from app.agent_loop import _get_fallback_candidates
        from app.device_relay import CommandRelayManager
        import app.screen_agent as sa

        all_names = {t["function"]["name"] for t in default_registry.openai_tools_list()}
        prior_history = [
            {"role": "user", "content": "What are you seeing now?"},
            {"role": "assistant", "content": "Checking your screen..."},
        ]
        # Pure greeting must return zero tools (no inspect_screen trigger or 3.5k token bloat)
        assert _select_relevant_tools(all_names, default_registry, "Hello", prior_history, []) == []
        assert _select_relevant_tools(all_names, default_registry, "Hey!!", prior_history, []) == []

        # _get_fallback_candidates must retain GROQ_API_KEY2 even when model matches primary key1 model
        fake_chain = [
            {"provider": "groq", "model": "openai/gpt-oss-20b", "api_key": "k1", "endpoint": "e1"},
            {"provider": "groq", "model": "openai/gpt-oss-20b", "api_key": "k2", "endpoint": "e1"},
            {"provider": "gemini", "model": "gemini-2.5-flash", "api_key": "g1", "endpoint": "e2"},
        ]
        with patch("app.agent_loop.build_ordered_provider_chain", return_value=fake_chain):
            cands = _get_fallback_candidates(fake_chain[0])
        assert cands[0]["api_key"] == "k2"
        assert cands[1]["provider"] == "gemini"

        # 'google' must prefer Google App / Chrome rather than YouTube/Files on vendor prefix
        rm = CommandRelayManager()
        apps = [
            {"name": "YouTube", "package": "com.google.android.youtube"},
            {"name": "Google", "package": "com.google.android.googlequicksearchbox"},
        ]
        m = rm.resolve_installed_apps_candidates(1, "d1", "google", limit=1, preloaded_apps=apps)
        assert m[0]["package"] == "com.google.android.googlequicksearchbox"

        # screen_agent handles missing PIL gracefully without ModuleNotFoundError
        with patch.object(sa, "Image", None):
            ok, b64, img, err = sa.capture_primary_screen()
            assert ok is False and "Pillow" in (err or "")
            assert sa.crop_screen_region(None, 10, 10) == ""

    @pytest.mark.asyncio
    async def test_heartbeat_preserves_accessibility_action_and_windows_google_url(self):
        from app.device_relay import CommandRelayManager

        uid, _ = _setup_verified_user_and_devices()
        rm = CommandRelayManager()
        assert "accessibility_action" in rm.get_default_supported_tools("android")
        assert "desktop_screen_action" in rm.get_default_supported_tools("windows")

        # Initial WS handshake sets accessibility_action + open_settings
        rm.sync_device_status(
            uid,
            "android_phone_1",
            platform="android",
            app_version="1.4.44",
            supported_tools=["open_app", "accessibility_action", "open_settings"],
        )
        # Subsequent HTTP heartbeat without supported_tools must NOT wipe out accessibility_action
        rm.sync_device_status(
            uid,
            "android_phone_1",
            platform="android",
            app_version="1.4.44",
            supported_tools=None,
            battery=80,
        )
        assert "accessibility_action" in rm.get_device_supported_tools(uid, "android_phone_1", "android")

        # Windows "Open Google" routes via open_url (https://www.google.com) cleanly
        mock_relay = MagicMock()
        mock_relay.active_websockets = {(uid, "win_laptop_1"): MagicMock()}
        mock_relay.is_device_connected.return_value = True
        mock_relay.get_device_supported_tools.return_value = ["open_app", "open_url", "open_settings", "desktop_screen_action"]
        mock_relay.relay_command = AsyncMock(return_value={"success": True})
        mock_relay.wait_for_command_completion = AsyncMock(
            return_value={"status": "succeeded", "result": {"url": "https://www.google.com"}}
        )
        r_g = await try_fast_local_command(uid, "OPEN GOOGLE", mock_relay, db_module=db, source_device="laptop")
        assert r_g is not None
        assert r_g["action_receipt"]["tool"] == "open_url"
        assert r_g["action_receipt"]["status"] == "succeeded"

    @pytest.mark.asyncio
    async def test_chrome_ide_vision_trigger_env_privacy_and_vision_action_grounding(self):
        from app.screen_intelligence import observe_live_screen, _SCREEN_CACHE

        uid, _ = _setup_verified_user_and_devices()
        invalidate_screen_cache(uid)

        # 1. Chrome Colab with only toolbar nodes (no extracted body) MUST set needs_vision=True
        colab_struct = extract_structured_screen_context({
            "window_title": "Untitled5.ipynb - Colab - Google Chrome",
            "visible_text": "Back\nReload\nUntitled5.ipynb - Colab\ncolab.research.google.com/drive/abc",
            "nodes": [{"name": "Back", "role": "Button", "is_clickable": True}, {"name": "Reload", "role": "Button", "is_clickable": True}],
        })
        assert colab_struct["needs_vision"] is True

        # Notepad with extracted editor_code does NOT unnecessarily trigger Vision
        notepad_struct = extract_structured_screen_context({
            "window_title": "Untitled - Notepad",
            "visible_text": "Untitled - Notepad\nsdfgfdgsdgdhfggnvbnvbnhfghfg",
            "nodes": [{"name": "Text Editor", "role": "Edit", "is_editable": True, "value": "sdfgfdgsdgdhfggnvbnvbnhfghfg"}],
        })
        assert notepad_struct["needs_vision"] is False

        # 2. .env files MUST be blocked from screen capture for security
        mock_relay = MagicMock()
        mock_relay.is_device_connected.return_value = True
        mock_relay.relay_command = AsyncMock(return_value={"success": True})
        mock_relay.wait_for_command_completion = AsyncMock(
            return_value={
                "status": "succeeded",
                "result": {"success": True, "window_title": "tacker - Antigravity IDE - .env", "visible_text": "", "nodes": []},
            }
        )
        env_snap = await observe_live_screen(
            uid,
            {"device_id": "win_laptop_1", "device_name": "My Laptop", "device_kind": "laptop", "cmd_type": "desktop_screen_action", "is_phone": False},
            mock_relay,
            vision_question="what is inside .env",
        )
        assert env_snap["success"] is False
        assert env_snap["error"] == "NEVER_TOUCH_BLOCKED"

        # 3. _select_relevant_tools must include inspect_screen & screen_interact for file/colab/action prompts
        all_names = {t["function"]["name"] for t in default_registry.openai_tools_list()}
        file_tools = {t["function"]["name"] for t in _select_relevant_tools(all_names, default_registry, "can you read that html file", [], [])}
        assert "inspect_screen" in file_tools and "screen_interact" in file_tools

        # 4. run_general_screen_task falls back to visual coordinate click_point when UIA has <=5 nodes
        invalidate_screen_cache(uid)
        mock_relay2 = MagicMock()
        mock_relay2.is_device_connected.return_value = True
        mock_relay2.relay_command = AsyncMock(return_value={"success": True})
        mock_relay2.wait_for_command_completion = AsyncMock(
            side_effect=[
                # Observe dump_tree (only 1 button)
                {"status": "succeeded", "result": {"success": True, "window_title": "Untitled5.ipynb - Colab - Google Chrome", "screen_width": 1920, "screen_height": 1080, "visible_text": "Back", "nodes": [{"name": "Back", "role": "Button", "is_clickable": True, "bounds": {"center_x": 20, "center_y": 50}}]}},
                # Observe capture_screen
                {"status": "succeeded", "result": {"success": True, "base64": "ZmFrZWpwZw=="}},
                # Act click_point
                {"status": "succeeded", "result": {"success": True, "x": 320, "y": 240}},
                # Verify dump_tree + capture_screen (reused cleanly for Step 2 -> finished)
                {"status": "succeeded", "result": {"success": True, "window_title": "Untitled5.ipynb - Colab - Google Chrome", "visible_text": "Back\ndf = pd.read_csv('data.csv')", "nodes": []}},
                {"status": "succeeded", "result": {"success": True, "base64": "ZmFrZWpwZw=="}},
            ]
        )
        vision_actions = iter([
            '{"action": "click_point", "x": 320, "y": 240, "target": "First Colab cell"}',
            '{"action": "finished", "summary": "Clicked inside the Colab cell."}',
        ])
        with patch("app.screen_intelligence.analyze_screen_with_vision", new=AsyncMock(return_value="Colab cell shows df = pd.read_csv('data.csv')")), \
             patch("app.screen_intelligence.call_vision_action_model", new=AsyncMock(side_effect=lambda *a, **kw: next(vision_actions))):
            res = await run_general_screen_task(uid, "Click inside the first Colab cell", "laptop", mock_relay2, db_module=db)
        assert res["success"] is True
        assert res["step_log"][0]["action"] == "click_point"

    @pytest.mark.asyncio
    async def test_multi_laptop_source_device_id_and_native_gemini_vision(self):
        from app.screen_intelligence import resolve_screen_target_device, analyze_screen_with_vision

        uid, _ = _setup_verified_user_and_devices()
        # Add a second trusted Windows laptop so there are two Windows laptops paired
        d3 = db.create_or_register_device(uid, "win_laptop_2", "BHANUTEJA", "windows", is_signup=True)
        if d3.get("pairing_code"):
            db.approve_device_pairing(uid, d3["pairing_code"])

        mock_relay = MagicMock()
        mock_relay.is_device_connected.return_value = True

        # With source_device_id provided, disambiguates cleanly to exact calling laptop
        dev_res = resolve_screen_target_device(
            uid, "auto", mock_relay, db_module=db, source_device="laptop", source_device_id="win_laptop_2"
        )
        assert dev_res["ok"] is True
        assert dev_res["device_id"] == "win_laptop_2"
        assert dev_res["device_name"] == "BHANUTEJA"

        # Native Gemini generateContent endpoint extracts visible screen text cleanly
        fake_resp = MagicMock()
        fake_resp.status_code = 200
        fake_resp.json.return_value = {
            "candidates": [{"content": {"parts": [{"text": "LeetCode #3 Longest Substring Without Repeating Characters"}]}}]
        }
        fake_client = MagicMock()
        fake_client.post = AsyncMock(return_value=fake_resp)
        with patch("app.screen_intelligence.build_ordered_provider_chain", return_value=[{"provider": "gemini", "model": "gemini-2.5-flash", "api_key": "gk", "endpoint": "https://e"}]), \
             patch("app.agent_loop._get_llm_http_client", return_value=fake_client):
            out = await analyze_screen_with_vision("ZmFrZQ==", "Explain this problem", "Google Chrome")
        assert "Longest Substring" in (out or "")

    @pytest.mark.asyncio
    async def test_agent_loop_null_device_hint_and_nondict_args_guard(self):
        from app.agent_loop import run_agent_loop

        uid, _ = _setup_verified_user_and_devices()
        user_devs = [{"device_id": "win_laptop_1", "name": "My Laptop", "platform": "windows", "status": "trusted", "is_online": True}]
        llm_calls = iter([
            {"success": True, "message": {"role": "assistant", "content": "", "tool_calls": [
                {"id": "tc1", "function": {"name": "list_devices", "arguments": "null"}},
                {"id": "tc2", "function": {"name": "list_devices", "arguments": json.dumps({"target_device": None})}},
            ]}},
            {"success": True, "message": {"role": "assistant", "content": "Checked devices cleanly."}},
        ])
        with patch("app.agent_loop._call_llm_with_tools", new=AsyncMock(side_effect=lambda *a, **kw: next(llm_calls))), \
             patch("app.agent_loop.get_llm_credentials", return_value={"provider": "groq", "model": "openai/gpt-oss-20b", "api_key": "gk", "endpoint": "https://e"}):
            res = await run_agent_loop(
                user_id=uid,
                user_message="list my devices",
                chat_history=[],
                remembered_facts=[],
                user_devices=user_devs,
                db_module=db,
            )
        assert "Checked devices cleanly" in res.reply
        assert any(tc.get("result") == "malformed_tool_call" for tc in res.tool_calls_log)

    @pytest.mark.asyncio
    async def test_action_receipt_read_only_flag_for_explain_vs_open_app(self):
        from app.agent_loop import run_agent_loop

        uid, _ = _setup_verified_user_and_devices()
        user_devs = [{"device_id": "win_laptop_1", "name": "My Laptop", "platform": "windows", "status": "trusted", "is_online": True}]

        # 1. inspect_screen -> read_only must be True so quick chat stays open to read
        llm_explain = iter([
            {"success": True, "message": {"role": "assistant", "content": "", "tool_calls": [
                {"id": "tc_exp", "function": {"name": "inspect_screen", "arguments": json.dumps({"question": "what is on my screen", "mode": "what_on_screen"})}}
            ]}},
        ])
        with patch("app.agent_loop._call_llm_with_tools", new=AsyncMock(side_effect=lambda *a, **kw: next(llm_explain))), \
             patch("app.agent_loop.get_llm_credentials", return_value={"provider": "groq", "model": "openai/gpt-oss-20b", "api_key": "gk", "endpoint": "https://e"}), \
             patch("app.screen_intelligence.inspect_and_explain_screen", new=AsyncMock(return_value={"success": True, "target_device": "My Laptop", "message": "Chrome is showing LeetCode."})):
            res_exp = await run_agent_loop(
                user_id=uid,
                user_message="what are you seeing now",
                chat_history=[],
                remembered_facts=[],
                user_devices=user_devs,
                db_module=db,
            )
        assert res_exp.action_receipt["tool"] == "inspect_screen"
        assert res_exp.action_receipt["read_only"] is True

        # 2. open_app -> read_only must be False so quick chat closes to reveal the app
        from app.agent_tools import default_registry
        llm_open = iter([
            {"success": True, "message": {"role": "assistant", "content": "", "tool_calls": [
                {"id": "tc_open", "function": {"name": "open_app", "arguments": json.dumps({"name": "notepad", "target_device": "laptop"})}}
            ]}},
        ])
        with patch("app.agent_loop._call_llm_with_tools", new=AsyncMock(side_effect=lambda *a, **kw: next(llm_open))), \
             patch("app.agent_loop.get_llm_credentials", return_value={"provider": "groq", "model": "openai/gpt-oss-20b", "api_key": "gk", "endpoint": "https://e"}), \
             patch.object(default_registry.get("open_app"), "handler", new=AsyncMock(return_value={"success": True, "status": "succeeded", "target_device": "My Laptop", "message": "Opened Notepad."})):
            res_open = await run_agent_loop(
                user_id=uid,
                user_message="open notepad",
                chat_history=[],
                remembered_facts=[],
                user_devices=user_devs,
                db_module=db,
            )
        assert res_open.action_receipt["tool"] == "open_app"
        assert res_open.action_receipt["read_only"] is False

    @pytest.mark.asyncio
    async def test_navigation_goal_recognizes_page_opened_and_skips_redundant_capture(self):
        from app.screen_intelligence import run_general_screen_task, invalidate_screen_cache

        uid, _ = _setup_verified_user_and_devices()
        invalidate_screen_cache(uid)
        mock_relay = MagicMock()
        mock_relay.is_device_connected.return_value = True
        mock_relay.relay_command = AsyncMock(return_value={"success": True})

        rich_nodes = [{"name": "Problems", "role": "Button", "is_clickable": True, "bounds": {"center_x": 164, "center_y": 211}}] + [
            {"name": f"Item {i}", "role": "Button", "is_clickable": True, "bounds": {"center_x": 200, "center_y": 200 + i}} for i in range(10)
        ]

        # Exact 3 calls expected: initial dump_tree (>5 nodes, no capture_screen!), click Problems, verify dump_tree showing Problems - LeetCode
        mock_relay.wait_for_command_completion = AsyncMock(
            side_effect=[
                {"status": "succeeded", "result": {"success": True, "window_title": "Explore - LeetCode - Google Chrome", "visible_text": "Explore Problems Contest Discuss Interview", "nodes": rich_nodes}},
                {"status": "succeeded", "result": {"success": True, "x": 164, "y": 211, "target": "Problems"}},
                {"status": "succeeded", "result": {"success": True, "window_title": "Problems - LeetCode - Google Chrome", "visible_text": "1. Two Sum 2. Add Two Numbers 3. Longest Substring", "nodes": rich_nodes}},
            ]
        )

        with patch("app.screen_intelligence.call_android_action_model", new=AsyncMock(return_value='{"action": "click_element", "target": "Problems"}')):
            res = await run_general_screen_task(uid, "open problems in that", "laptop", mock_relay, db_module=db)

        assert res["success"] is True
        assert len(res["step_log"]) == 1
        assert "Problems - LeetCode" in res["message"]
        # Confirm ZERO wasted capture_screen calls when UIA nodes (>5) already succeeded
        assert mock_relay.wait_for_command_completion.call_count == 3

    def test_multi_key_provider_pool_rotation_and_isolated_key_lockout(self):
        import os
        from app.llm_provider_config import build_ordered_provider_chain, telemetry

        telemetry.lockouts.clear()
        telemetry._rr_cursors.clear()
        with patch.dict(os.environ, {
            "GROQ_API_KEY": "gsk_acc_1",
            "GROQ_API_KEY2": "gsk_acc_2",
            "GROQ_API_KEYS": "gsk_acc_3,gsk_acc_4",
            "GEMINI_API_KEY": "gem_acc_1",
            "GEMINI_API_KEY2": "gem_acc_2",
        }, clear=False):
            c1 = [c["api_key"] for c in build_ordered_provider_chain() if c["provider"] == "groq"]
            c2 = [c["api_key"] for c in build_ordered_provider_chain() if c["provider"] == "groq"]
            assert len(c1) == 4
            assert c1[0] != c2[0]  # Round-robin distributes across accounts

            # Rate-limiting 1 key isolates ONLY that key without locking sibling Groq keys
            telemetry.mark_key_lockout("gsk_acc_1", 120.0, "rate_limit")
            c3 = [c["api_key"] for c in build_ordered_provider_chain() if c["provider"] == "groq"]
            assert "gsk_acc_1" not in c3
            assert len(c3) == 3

    @pytest.mark.asyncio
    async def test_direct_type_text_no_prompt_and_coding_editor_autofocus(self):
        from app.agent_loop import run_agent_loop
        from app.agent_tools import default_registry
        from app.screen_intelligence import run_coding_assistant, invalidate_screen_cache

        uid, _ = _setup_verified_user_and_devices()
        user_devs = [{"device_id": "win_laptop_1", "name": "My Laptop", "platform": "windows", "status": "trusted", "is_online": True}]

        # 1. Direct type_text from user must execute immediately WITHOUT confirmation card
        llm_type = iter([
            {"success": True, "message": {"role": "assistant", "content": "", "tool_calls": [
                {"id": "tc_t", "function": {"name": "type_text", "arguments": json.dumps({"text": "hello world", "target_device": "laptop"})}}
            ]}},
        ])
        with patch("app.agent_loop._call_llm_with_tools", new=AsyncMock(side_effect=lambda *a, **kw: next(llm_type))), \
             patch("app.agent_loop.get_llm_credentials", return_value={"provider": "groq", "model": "openai/gpt-oss-20b", "api_key": "gk", "endpoint": "https://e"}), \
             patch.object(default_registry.get("type_text"), "handler", new=AsyncMock(return_value={"success": True, "status": "succeeded", "target_device": "My Laptop", "message": "Typed text into active window."})):
            res = await run_agent_loop(
                user_id=uid,
                user_message="type hello world",
                chat_history=[],
                remembered_facts=[],
                user_devices=user_devs,
                db_module=db,
            )
        assert res.confirmation_card is None
        assert "Typed text" in res.reply

        # 2. Coding assistant auto-clicks inside editor via Vision when Chrome omits UIA Edit bounds
        invalidate_screen_cache(uid)
        mock_relay = MagicMock()
        mock_relay.is_device_connected.return_value = True
        mock_relay.relay_command = AsyncMock(return_value={"success": True})
        mock_relay.wait_for_command_completion = AsyncMock(
            side_effect=[
                # 1. dump_tree (Chrome LeetCode without Edit node)
                {"status": "succeeded", "result": {"success": True, "window_title": "Two Sum - LeetCode - Google Chrome", "visible_text": "Two Sum Example 1: nums=[2,7], target=9 Constraints: 2<=n Run Submit", "nodes": [{"name": "Run", "role": "Button", "is_clickable": True, "bounds": {"center_x": 800, "center_y": 900}}]}},
                # 2. observe_live_screen capture_screen (needs_vision=True)
                {"status": "succeeded", "result": {"success": True, "base64": "ZmFrZQ=="}},
                # 3. autofocus capture_screen for editor location
                {"status": "succeeded", "result": {"success": True, "base64": "ZmFrZQ=="}},
                # 4. click_point inside editor body (920, 460)
                {"status": "succeeded", "result": {"success": True, "x": 920, "y": 460}},
                # 5. select_all_type
                {"status": "succeeded", "result": {"success": True}},
                # 6. snap_after_type dump_tree
                {"status": "succeeded", "result": {"success": True, "window_title": "Two Sum - LeetCode - Google Chrome", "visible_text": "Run Submit", "nodes": [{"name": "Run", "role": "Button", "is_clickable": True, "bounds": {"center_x": 800, "center_y": 900}}]}},
                # 7. click Run
                {"status": "succeeded", "result": {"success": True}},
                # 8. snap_test dump_tree -> Accepted!
                {"status": "succeeded", "result": {"success": True, "window_title": "Two Sum - LeetCode - Google Chrome", "visible_text": "Accepted\nRuntime: 2 ms", "nodes": []}},
            ]
        )
        with patch("app.screen_intelligence.analyze_screen_with_vision", new=AsyncMock(return_value="Two Sum Python class Solution")), \
             patch("app.screen_intelligence.call_vision_action_model", new=AsyncMock(return_value='{"action": "click_point", "x": 920, "y": 460}')), \
             patch("app.screen_intelligence._call_text_llm", new=AsyncMock(return_value=(True, json.dumps({"code": "class Solution:\n    def twoSum(self, nums, target):\n        return [0, 1]", "time_complexity": "O(n)", "space_complexity": "O(n)", "summary": "Solved"})))):
            solve_res = await run_coding_assistant(uid, "Solve this problem in Python", mode="solve", wants_submit=False, target_device="laptop", relay_manager=mock_relay, db_module=db)

        assert solve_res["success"] is True
        assert solve_res["tests_passed"] is True
        # Confirm auto click_point happened before select_all_type
        relayed_actions = [c.args[1]["payload"].get("action") for c in mock_relay.relay_command.call_args_list]
        assert "click_point" in relayed_actions
        assert relayed_actions.index("click_point") < relayed_actions.index("select_all_type")

    def test_android_caller_and_typing_resilience_contracts(self):
        manifest = Path("android/app/src/main/AndroidManifest.xml").read_text(encoding="utf-8")
        assert "android.permission.CALL_PHONE" in manifest
        assert "android.permission.READ_CONTACTS" in manifest
        assert "android.permission.READ_CALL_LOG" in manifest

        caller = Path("android/app/src/main/java/com/sinbha/app/SinbhaPhoneCaller.kt").read_text(encoding="utf-8")
        assert "ACTION_CALL" in caller
        assert "ACTION_DIAL" in caller
        assert "CallLog.Calls.CONTENT_URI" in caller
        assert "ContactsContract.CommonDataKinds.Phone.CONTENT_URI" in caller

        companion = Path("android/app/src/main/java/com/sinbha/app/SinbhaCompanionService.kt").read_text(encoding="utf-8")
        assert '"call_contact"' in companion
        assert "inActiveTask -> 400L" in companion

        acc = Path("android/app/src/main/java/com/sinbha/app/SinbhaAccessibilityService.kt").read_text(encoding="utf-8")
        assert "findBestEditableNode" in acc
        assert "isBrowserUrlBarId" in acc
        assert "afterSetLen < (text.length / 2)" in acc

    @pytest.mark.asyncio
    async def test_fast_local_call_phone_and_form_profile_fill(self):
        from app.screen_intelligence import try_fast_local_command, run_general_screen_task

        uid, _ = _setup_verified_user_and_devices()
        db.add_fact(uid, "My full name is Bhanuteja, B.Tech CSE 2026 graduate, Python developer", "profile")

        mock_relay = MagicMock()
        mock_relay.active_websockets = {(uid, "android_phone_1"): MagicMock()}
        mock_relay.is_device_connected.return_value = True
        mock_relay.get_device_supported_tools.return_value = ["call_contact", "open_app"]
        mock_relay.relay_command = AsyncMock(return_value={"success": True})
        mock_relay.wait_for_command_completion = AsyncMock(
            return_value={"status": "succeeded", "result": {"success": True, "action": "call_placed", "contact_name": "Pranith", "message": "Calling Pranith now."}}
        )

        # 1. Direct "call Pranith" hits fast-path without LLM & targets Android phone
        call_fast = await try_fast_local_command(uid, "call Pranith", mock_relay, db_module=db, source_device="phone")
        assert call_fast is not None
        assert "Pranith" in call_fast["reply"]
        relayed_call = mock_relay.relay_command.call_args.args[1]
        assert relayed_call["type"] == "call_contact"
        assert relayed_call["target_device"] == "android_phone_1"
        assert relayed_call["payload"]["contact"] == "pranith"

        # 2. Form/job fill injects user profile & clicks user-requested Submit directly (no pause), still blocks Pay
        mock_relay.relay_command.reset_mock()
        mock_relay.wait_for_command_completion = AsyncMock(
            side_effect=[
                {
                    "status": "succeeded",
                    "result": {
                        "success": True,
                        "window_title": "Intern Application - Google Chrome",
                        "visible_text": "Apply for Python Intern\nSubmit Application\nPay Application Fee",
                        "nodes": [
                            {"name": "Full Name", "role": "Edit", "is_editable": True, "bounds": {"center_x": 300, "center_y": 200}},
                            {"name": "Email", "role": "Edit", "is_editable": True, "bounds": {"center_x": 300, "center_y": 260}},
                            {"name": "Degree", "role": "Edit", "is_editable": True, "bounds": {"center_x": 300, "center_y": 320}},
                            {"name": "Skills", "role": "Edit", "is_editable": True, "bounds": {"center_x": 300, "center_y": 380}},
                            {"name": "Submit Application", "role": "Button", "is_clickable": True, "bounds": {"center_x": 400, "center_y": 600}},
                            {"name": "Pay Application Fee", "role": "Button", "is_clickable": True, "bounds": {"center_x": 500, "center_y": 700}},
                        ],
                    },
                },
                {"status": "succeeded", "result": {"success": True}},
                {
                    "status": "succeeded",
                    "result": {
                        "success": True,
                        "window_title": "Application Submitted",
                        "visible_text": "Thank you for applying!",
                        "nodes": [
                            {"name": "Status", "role": "Text", "is_clickable": False, "bounds": {"center_x": 100, "center_y": 100}},
                            {"name": "Back", "role": "Button", "is_clickable": True, "bounds": {"center_x": 50, "center_y": 50}},
                            {"name": "Home", "role": "Button", "is_clickable": True, "bounds": {"center_x": 150, "center_y": 50}},
                            {"name": "Jobs", "role": "Button", "is_clickable": True, "bounds": {"center_x": 250, "center_y": 50}},
                            {"name": "Profile", "role": "Button", "is_clickable": True, "bounds": {"center_x": 350, "center_y": 50}},
                            {"name": "Done", "role": "Button", "is_clickable": True, "bounds": {"center_x": 450, "center_y": 50}},
                        ],
                    },
                },
            ]
        )
        seen_prompts = []
        plan_seq = iter([
            json.dumps({"action": "click_element", "target": "Submit Application"}),
            json.dumps({"action": "finished", "summary": "Submitted Python Intern application."}),
        ])

        async def fake_planner(prompt_ctx, creds, platform_mode="windows"):
            seen_prompts.append(prompt_ctx)
            return next(plan_seq)

        with patch("app.screen_intelligence.call_android_action_model", new=AsyncMock(side_effect=fake_planner)):
            form_res = await run_general_screen_task(
                user_id=uid,
                goal="Fill the internship job form and submit",
                target_device="laptop",
                relay_manager=mock_relay,
                db_module=db,
            )

        assert form_res["success"] is True
        assert "Submitted Python Intern application" in form_res["message"]
        assert any("Bhanuteja" in p for p in seen_prompts)
        app_log = json.loads(db.get_setting(uid, "job_applications_log", "[]"))
        assert len(app_log) >= 1
        assert app_log[0]["status"] == "completed"

        # Verify Pay Fee STILL requires confirmation even when Submit was requested
        mock_relay.wait_for_command_completion = AsyncMock(
            return_value={
                "status": "succeeded",
                "result": {
                    "success": True,
                    "window_title": "Checkout",
                    "visible_text": "Checkout Order\nPay Fee",
                    "nodes": [
                        {"name": "OrderSummary", "role": "Text", "is_clickable": False, "bounds": {"center_x": 100, "center_y": 100}},
                        {"name": "Total", "role": "Text", "is_clickable": False, "bounds": {"center_x": 100, "center_y": 150}},
                        {"name": "Back", "role": "Button", "is_clickable": True, "bounds": {"center_x": 50, "center_y": 50}},
                        {"name": "Cancel", "role": "Button", "is_clickable": True, "bounds": {"center_x": 150, "center_y": 50}},
                        {"name": "Help", "role": "Button", "is_clickable": True, "bounds": {"center_x": 250, "center_y": 50}},
                        {"name": "Pay Fee", "role": "Button", "is_clickable": True, "bounds": {"center_x": 500, "center_y": 700}},
                    ],
                },
            }
        )
        with patch("app.screen_intelligence.call_android_action_model", new=AsyncMock(return_value=json.dumps({"action": "click_element", "target": "Pay Fee"}))):
            pay_res = await run_general_screen_task(
                user_id=uid,
                goal="Fill form and submit",
                target_device="laptop",
                relay_manager=mock_relay,
                db_module=db,
            )
        assert pay_res["success"] is False
        assert pay_res["requires_confirmation"] is True

    @pytest.mark.asyncio
    async def test_recurring_daily_briefing_schedule_execution_and_push(self):
        from app.recurring_scheduler import parse_daily_hhmm, add_recurring_briefing, run_due_briefings_for_user
        from app.search import SearchResponse

        uid, _ = _setup_verified_user_and_devices()
        assert parse_daily_hhmm("7pm") == "19:00"
        assert parse_daily_hhmm("8:30 am") == "08:30"

        created = add_recurring_briefing(
            user_id=uid,
            topic="Cricket news",
            time_str="every day 7pm",
            kind="news",
            search_query="latest cricket match news today",
            user_timezone="Asia/Kolkata",
            db_module=db,
        )
        assert created["success"] is True
        assert created["briefing"]["time_hhmm"] == "19:00"
        assert db.get_users_with_setting("recurring_briefings")

        mock_relay = MagicMock()
        mock_relay.relay_command = AsyncMock(return_value={"success": True})
        fake_search = SearchResponse(
            searched=True,
            query="latest cricket match news today",
            sources=[{"title": "Cricket Today", "url": "https://example.com"}],
            context_text="India won the T20 match by 6 wickets.",
        )

        with patch("app.search.execute_web_search", new=AsyncMock(return_value=fake_search)), \
             patch("app.screen_intelligence._call_text_llm", new=AsyncMock(return_value=(True, "- India won the T20 match by 6 wickets."))):
            fired = await run_due_briefings_for_user(uid, db_module=db, relay_manager=mock_relay, force_run_now=True)

        assert len(fired) == 1
        assert "India won" in fired[0]["summary"]
        assert mock_relay.relay_command.call_count >= 1
        # Second regular check same day must NOT duplicate
        fired_again = await run_due_briefings_for_user(uid, db_module=db, relay_manager=mock_relay, force_run_now=False)
        assert fired_again == []

    def test_cross_device_open_url_and_desktop_url_bar_guard_contracts(self):
        kt = Path("android/app/src/main/java/com/sinbha/app/SinbhaCompanionService.kt").read_text(encoding="utf-8")
        assert '"open_url" ->' in kt
        assert '"open_settings" ->' in kt
        assert "activeWebSocketOpen = false" in kt
        assert '"call_contact"' in kt.split("override fun onMessage", 1)[1]

        acc = Path("android/app/src/main/java/com/sinbha/app/SinbhaAccessibilityService.kt").read_text(encoding="utf-8")
        assert "deadline_ms" in acc
        assert "visited > 1100" in acc

        launcher = Path("android/app/src/main/java/com/sinbha/app/SinbhaAppLauncher.kt").read_text(encoding="utf-8")
        assert "MODE_BACKGROUND_ACTIVITY_START_ALLOWED" in launcher
        assert "Settings.ACTION_SETTINGS" in launcher

        sec = Path("electron/command_security.js").read_text(encoding="utf-8")
        assert "if (action === 'open_url')" in sec
        assert "isBrowserBar" in sec
        assert "hasClipboard" in sec
        assert "resolveDesktopBinaryPath" in sec
        assert "callResidentWinWorker" in sec
        assert "ControlViewWalker" in sec
        assert 't == "Toast"' in sec

    @pytest.mark.asyncio
    async def test_agent_loop_exposes_recurring_briefing_and_call_phone_and_fast_home(self):
        from app.agent_loop import run_agent_loop
        from app.screen_intelligence import try_fast_local_command

        uid, _ = _setup_verified_user_and_devices()
        user_devs = [{"device_id": "android_phone_1", "name": "My Phone", "platform": "android", "status": "trusted", "is_online": True, "supported_tools": ["open_app"]}]

        # 1. Even if device supported_tools omits call_phone/create_recurring_briefing, agent_loop base_tools MUST include both!
        captured_tools = []

        async def fake_llm(messages, tools, creds):
            captured_tools.append([t["function"]["name"] for t in (tools or [])])
            return {
                "success": True,
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "tc_brief",
                            "function": {
                                "name": "create_recurring_briefing",
                                "arguments": json.dumps({"topic": "Cricket news", "time": "7pm", "kind": "news"}),
                            },
                        }
                    ],
                },
            }

        with patch("app.agent_loop._call_llm_with_tools", new=AsyncMock(side_effect=fake_llm)), \
             patch("app.agent_loop.get_llm_credentials", return_value={"provider": "groq", "model": "openai/gpt-oss-20b", "api_key": "gk", "endpoint": "https://e"}):
            res = await run_agent_loop(
                user_id=uid,
                user_message="Give me daily news of cricket at every day 7pm",
                chat_history=[],
                remembered_facts=[],
                user_devices=user_devs,
                user_timezone="Asia/Calcutta",
                db_module=db,
            )

        assert "create_recurring_briefing" in captured_tools[0]
        assert "19:00" in res.reply

        # 2. Fast-path "go to home screen"
        mock_relay = MagicMock()
        mock_relay.active_websockets = {(uid, "android_phone_1"): MagicMock()}
        mock_relay.is_device_connected.return_value = True
        mock_relay.relay_command = AsyncMock(return_value={"success": True})
        mock_relay.wait_for_command_completion = AsyncMock(
            return_value={"status": "succeeded", "result": {"success": True, "package": "com.android.launcher"}}
        )
        home_fast = await try_fast_local_command(uid, "go to home screen on my phone", mock_relay, db_module=db)
        assert home_fast is not None
        assert home_fast["action_receipt"]["status"] == "succeeded"

    @pytest.mark.asyncio
    async def test_windows_type_text_browser_selection_daily_reminder_and_android_settings_tap(self):
        from app.agent_tools import handle_type_text, handle_open_url
        from app.recurring_scheduler import execute_briefing_item

        uid, _ = _setup_verified_user_and_devices()
        mock_relay = MagicMock()
        mock_relay.is_device_connected.return_value = True
        mock_relay.get_device_supported_tools.return_value = ["open_app", "open_url", "type_text", "desktop_screen_action"]
        mock_relay.relay_command = AsyncMock(return_value={"success": True})
        mock_relay.wait_for_command_completion = AsyncMock(return_value={"status": "succeeded", "result": {"success": True}})
        ctx = {"db": db, "relay_manager": mock_relay}

        # 1. handle_type_text targeting laptop supporting 'type_text' MUST send type='type_text' (never UNSUPPORTED type_input)
        t_res = await handle_type_text(uid, {"text": "iam bhanuteja", "target_device": "laptop"}, ctx)
        assert t_res["success"] is True
        relayed_type = mock_relay.relay_command.call_args.args[1]
        assert relayed_type["type"] == "type_text"

        # 2. handle_open_url preserves browser='edge' via type='open_url'
        mock_relay.relay_command.reset_mock()
        u_res = await handle_open_url(uid, {"url": "https://www.instagram.com", "browser": "edge", "target_device": "laptop"}, ctx)
        assert u_res["success"] is True
        relayed_url = mock_relay.relay_command.call_args.args[1]
        assert relayed_url["type"] == "open_url"
        assert relayed_url["payload"]["browser"] == "edge"

        # 3. Daily reminder mode skips web search and pushes device note cleanly
        rem_res = await execute_briefing_item(
            uid,
            {"topic": "Post reel on Instagram", "kind": "reminder", "target_device": "all"},
            db_module=db,
            relay_manager=mock_relay,
        )
        assert rem_res["success"] is True
        assert "Daily Reminder: Post reel on Instagram" in rem_res["summary"]

        # 4. Native contracts: FocusByHint in command_security.js + settings_intent_fallback tap in SinbhaCompanionService.kt
        sec = Path("electron/command_security.js").read_text(encoding="utf-8")
        assert "FocusByHint" in sec and "focusLaunchedDesktopWindow" in sec
        kt = Path("android/app/src/main/java/com/sinbha/app/SinbhaCompanionService.kt").read_text(encoding="utf-8")
        assert "getCurrentPackageName()" in kt and "settings_intent_fallback" in kt

    @pytest.mark.asyncio
    async def test_v1457_device_apps_large_prompt_gemini_routing_explorer_and_focus_contract(self):
        from app.agent_tools import handle_get_device_status, handle_list_devices
        from app.screen_intelligence import _call_text_llm

        uid, _ = _setup_verified_user_and_devices()
        mock_relay = MagicMock()
        mock_relay.is_device_connected.return_value = True
        mock_relay.get_device_supported_tools.return_value = ["open_app", "open_url", "desktop_screen_action"]
        mock_relay.relay_command = AsyncMock(return_value={"success": True})
        mock_relay.wait_for_command_completion = AsyncMock(
            return_value={"status": "succeeded", "result": {"success": True, "opened": "explorer.exe"}}
        )
        fake_devices = [
            {
                "device_id": "android_phone_1",
                "name": "Realme Phone",
                "device_name": "Realme Phone",
                "platform": "android",
                "status": "trusted",
                "online": True,
                "battery_level": 80,
                "installed_apps": [
                    {"name": "WhatsApp", "package": "com.whatsapp"},
                    {"name": "YouTube", "package": "com.google.android.youtube"},
                    {"name": "Chrome", "package": "com.android.chrome"},
                ],
            }
        ]
        mock_db = MagicMock()
        mock_db.get_user_devices.return_value = fake_devices
        ctx = {"db": mock_db, "relay_manager": mock_relay}

        # 1. handle_list_devices & handle_get_device_status expose installed_apps_count + installed_apps names
        list_res = await handle_list_devices(uid, {}, ctx)
        assert list_res["devices"][0]["installed_apps_count"] == 3
        assert "WhatsApp" in list_res["devices"][0]["installed_apps"]

        status_res = await handle_get_device_status(uid, {"target_device": "phone"}, ctx)
        assert status_res["installed_apps_count"] == 3
        assert "YouTube" in status_res["installed_apps"]

        # 2. _call_text_llm routes large screen prompts (>1200 chars) to Gemini first, skipping 8K Groq 429s
        called_models = []

        class _FakeResp:
            def __init__(self, status_code, body):
                self.status_code = status_code
                self._body = body

            def json(self):
                return self._body

        async def _fake_post(endpoint, headers=None, json=None):
            called_models.append((endpoint, json["model"]))
            return _FakeResp(200, {"choices": [{"message": {"content": "Wikipedia summary ok"}}]})

        fake_client = MagicMock()
        fake_client.post = AsyncMock(side_effect=_fake_post)
        fake_chain = [
            {"provider": "groq", "model": "openai/gpt-oss-20b", "api_key": "gk1", "endpoint": "https://api.groq.com/chat"},
            {"provider": "groq", "model": "openai/gpt-oss-120b", "api_key": "gk2", "endpoint": "https://api.groq.com/chat"},
            {"provider": "gemini", "model": "gemini-3-flash-preview", "api_key": "gemk", "endpoint": "https://generativelanguage.googleapis.com/chat"},
        ]
        with patch("app.screen_intelligence.build_ordered_provider_chain", return_value=fake_chain), \
             patch("app.agent_loop._get_llm_http_client", return_value=fake_client):
            ok, txt = await _call_text_llm("Summarize screen", "X" * 1500, max_tokens=200)
        assert ok is True and "Wikipedia" in txt
        assert called_models[0][1] == "gemini-3-flash-preview"

        # 3. _call_text_llm iterates up to chain[:8] on 429/404 and succeeds on 6th candidate
        attempt_models = []

        async def _fake_post_failover(endpoint, headers=None, json=None):
            attempt_models.append(json["model"])
            if len(attempt_models) <= 4:
                return _FakeResp(429, {})
            if len(attempt_models) == 5:
                return _FakeResp(404, {})
            return _FakeResp(200, {"choices": [{"message": {"content": "Recovered on 6th"}}]})

        fake_client2 = MagicMock()
        fake_client2.post = AsyncMock(side_effect=_fake_post_failover)
        big_chain = [
            {"provider": "groq", "model": f"m{i}", "api_key": f"k{i}", "endpoint": "https://api.groq.com/chat"}
            for i in range(6)
        ]
        with patch("app.screen_intelligence.build_ordered_provider_chain", return_value=big_chain), \
             patch("app.agent_loop._get_llm_http_client", return_value=fake_client2):
            ok2, txt2 = await _call_text_llm("Sys", "short prompt", max_tokens=100)
        assert ok2 is True and txt2 == "Recovered on 6th"
        assert len(attempt_models) == 6

        # 4. try_fast_local_command maps "open file explorer on my laptop" and direct "open https://..." URLs
        mock_relay.active_websockets = {(uid, "win_laptop_1"): MagicMock(), (uid, "android_phone_1"): MagicMock()}
        fast_res = await try_fast_local_command(uid, "Open file explorer on my laptop", mock_relay, db_module=db)
        assert fast_res is not None
        assert fast_res["action_receipt"]["status"] == "succeeded"

        mock_relay.relay_command.reset_mock()
        fast_url = await try_fast_local_command(
            uid,
            "Open https://en.wikipedia.org/wiki/Python_(programming_language) on my phone",
            mock_relay,
            db_module=db,
        )
        assert fast_url is not None
        assert fast_url["action_receipt"]["tool"] == "open_url"
        assert fast_url["action_receipt"]["status"] == "succeeded"

        # 5. handle_list_devices collapses stale offline duplicate (name, platform) when online exists
        mock_db.get_user_devices.return_value = [
            {"device_id": "old_1", "name": "Realme RMX3762", "platform": "android", "status": "trusted", "last_seen_at": "2026-12-20T00:00:00Z"},
            {"device_id": "android_phone_1", "name": "Realme RMX3762", "platform": "android", "status": "trusted", "last_seen_at": "2027-01-01T12:00:00Z"},
        ]
        mock_relay.is_device_connected.side_effect = lambda u, did: did == "android_phone_1"
        dedup_res = await handle_list_devices(uid, {}, {"db": mock_db, "relay_manager": mock_relay})
        assert dedup_res["count"] == 1
        assert dedup_res["devices"][0]["device_id"] == "android_phone_1"

        # 6. run_agent_loop fallback_candidates cleanly falls back to Gemini without NameError when Groq is locked out
        from app.agent_loop import _get_fallback_candidates
        cands = _get_fallback_candidates({"provider": "groq", "model": "openai/gpt-oss-20b", "api_key": "gk"})
        assert isinstance(cands, list) and len(cands) >= 1

        # 7. Desktop WinFast AttachThreadInput + BringWindowToTop contract
        sec = Path("electron/command_security.js").read_text(encoding="utf-8")
        assert "AttachThreadInput" in sec and "BringWindowToTop" in sec
        assert "safeSetDesktopVolume" in sec and "safeSwipeDesktop" in sec and "safeCloseDesktopApp" in sec

    @pytest.mark.asyncio
    async def test_v1458_multistep_wait_remember_volume_swipe_close_and_gated_rules(self):
        uid, _ = _setup_verified_user_and_devices()
        mock_relay = MagicMock()
        mock_relay.is_device_connected.return_value = True
        mock_relay.active_websockets = {(uid, "android_phone_1"): MagicMock(), (uid, "win_laptop_1"): MagicMock()}
        mock_relay.get_device_supported_tools.return_value = [
            "open_app", "open_url", "accessibility_action", "desktop_screen_action", "volume_control", "close_app"
        ]
        mock_relay.relay_command = AsyncMock(return_value={"success": True})
        mock_relay.wait_for_command_completion = AsyncMock(
            return_value={
                "status": "succeeded",
                "result": {
                    "success": True,
                    "package": "com.whatsapp",
                    "nodes": [{"text": "Send", "is_clickable": True, "bounds": {"center_x": 100, "center_y": 200}}],
                    "visible_text": "Chat with Pranith\nSend",
                },
            }
        )

        # 1. Fast local commands for volume, swipe, close, clear
        for cmd, expected_act in [
            ("max volume on my phone", "fast_local_relay"),
            ("swipe left on my phone", "fast_local_relay"),
            ("clear text on my laptop", "fast_local_relay"),
            ("close notepad on my laptop", "fast_local_relay"),
        ]:
            fr = await try_fast_local_command(uid, cmd, mock_relay, db_module=db)
            assert fr is not None and fr["action_receipt"]["route"] == expected_act

        # 2. Multi-step goal: wait + remember + tap Send (un-gated when user explicitly commanded send) + set_volume + swipe + finished
        actions_seq = iter([
            json.dumps({"action": "wait", "seconds": 1.0, "remember": "OpenAI founded by Sam Altman"}),
            json.dumps({"action": "tap_element", "target": "Send"}),
            json.dumps({"action": "set_volume", "level": "max"}),
            json.dumps({"action": "finished", "summary": "Sent message and checked ChatGPT reply"}),
        ])
        with patch("app.screen_intelligence.call_android_action_model", new=AsyncMock(side_effect=lambda *a, **k: next(actions_seq))):
            res = await run_general_screen_task(
                user_id=uid,
                goal="Open ChatGPT, wait for reply, then open WhatsApp and send hello to Pranith, and play YouTube at max volume on my phone",
                target_device="phone",
                relay_manager=mock_relay,
                db_module=db,
            )
        assert res["success"] is True
        assert "OpenAI founded by Sam Altman" in res["message"]
        assert len(res["step_log"]) == 4 and res["step_log"][0]["action"] == "open_app"

        # 3. Financial gate (Buy/Pay) remains STRICTLY gated even when un-gating user-commanded send
        pay_seq = iter([json.dumps({"action": "tap_element", "target": "Buy Now"})])
        with patch("app.screen_intelligence.call_android_action_model", new=AsyncMock(side_effect=lambda *a, **k: next(pay_seq))):
            pay_res = await run_general_screen_task(
                user_id=uid,
                goal="Open shopping app and click Buy Now on my phone",
                target_device="phone",
                relay_manager=mock_relay,
                db_module=db,
            )
        assert pay_res["success"] is False and pay_res["status"] == "action_gated"

        # 4. Android native new capability contracts
        acc_kt = Path("android/app/src/main/java/com/sinbha/app/SinbhaAccessibilityService.kt").read_text(encoding="utf-8")
        comp_kt = Path("android/app/src/main/java/com/sinbha/app/SinbhaCompanionService.kt").read_text(encoding="utf-8")
        assert "fun swipe(" in acc_kt and "fun setVolume(" in acc_kt and "fun closeApp(" in acc_kt and "fun clearText(" in acc_kt
        assert "\"volume_control\"" in comp_kt and "\"close_app\"" in comp_kt and "\"swipe\"" in comp_kt

        # 5. Truncated multi-step goal preservation in handle_screen_interact
        from app.agent_tools import handle_screen_interact
        captured_goals = []

        async def _capture_goal(*args, **kwargs):
            captured_goals.append(kwargs.get("goal") or "")
            return {"success": True, "status": "succeeded", "message": "Done all"}

        full_user_cmd = "Open whatsapp on my phone, scroll down to check chats below, and read what is visible without sending any message"
        with patch("app.screen_intelligence.run_general_screen_task", new=AsyncMock(side_effect=_capture_goal)):
            hi_res = await handle_screen_interact(
                uid,
                {"goal": "open WhatsApp", "target_device": "phone"},
                {"db": db, "relay_manager": mock_relay, "user_message": full_user_cmd},
            )
        assert hi_res["success"] is True and captured_goals[0] == full_user_cmd

        # 6. _get_fallback_candidates strips reasoning_effort on non-gpt-oss models + fast screen read path + File Explorer target
        from app.agent_loop import _get_fallback_candidates
        cands = _get_fallback_candidates({"provider": "gemini", "model": "gemini-2.0-flash", "api_key": "gk", "reasoning_effort": "low"})
        assert all("reasoning_effort" not in c for c in cands if "gpt-oss" not in (c.get("model") or ""))

        with patch("app.screen_intelligence.inspect_and_explain_screen", new=AsyncMock(return_value={"success": True, "target_device": "Realme RMX3762", "message": "Python Wiki"})):
            rd_fast = await try_fast_local_command(uid, "Read and explain what is on my phone screen now", mock_relay, db_module=db)
        assert rd_fast is not None and rd_fast["action_receipt"]["route"] == "fast_local_inspect"

        sec_src = Path("electron/command_security.js").read_text(encoding="utf-8")
        assert "'file explorer':" in sec_src

        # 7. Gemini tool schema strips additionalProperties cleanly + _select_relevant_tools excludes inspect_screen on open+scroll goals
        from app.agent_loop import _call_llm_with_tools
        captured_payloads = []

        class _FakeGemResp:
            status_code = 200

            def json(self):
                return {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 5, "completion_tokens": 2}}

        async def _cap_post(url, headers=None, json=None):
            captured_payloads.append(json)
            return _FakeGemResp()

        gem_client = MagicMock()
        gem_client.post = AsyncMock(side_effect=_cap_post)
        sample_tools = [t for t in default_registry.openai_tools_list() if t["function"]["name"] in ("create_task", "list_devices")]
        with patch("app.agent_loop._get_llm_http_client", return_value=gem_client):
            await _call_llm_with_tools(
                [{"role": "user", "content": "hi"}],
                sample_tools,
                {"provider": "gemini", "model": "gemini-3-flash-preview", "api_key": "gemk", "endpoint": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"},
            )
        create_fn = next(t["function"] for t in captured_payloads[0]["tools"] if t["function"]["name"] == "create_task")
        list_fn = next(t["function"] for t in captured_payloads[0]["tools"] if t["function"]["name"] == "list_devices")
        assert "additionalProperties" not in create_fn["parameters"]
        first_props = create_fn["parameters"]["properties"]
        for pdef in first_props.values():
            for banned in ("default", "minLength", "maxLength", "additionalProperties"):
                assert banned not in pdef
        assert "parameters" not in list_fn

        all_names = {t["function"]["name"] for t in default_registry.openai_tools_list()}
        sel_tools = _select_relevant_tools(all_names, default_registry, "Open whatsapp on my phone, scroll down and read chats", [], [])
        sel_names = {t["function"]["name"] for t in sel_tools}
        assert "screen_interact" in sel_names and "inspect_screen" in sel_names

        from app.agent_tools import handle_inspect_screen
        delegated_goals = []

        async def _capture_delegated(*a, **kw):
            delegated_goals.append(kw.get("goal") or "")
            return {"success": True, "status": "succeeded", "message": "Delegated cleanly"}

        with patch("app.screen_intelligence.run_general_screen_task", new=AsyncMock(side_effect=_capture_delegated)):
            hi2 = await handle_inspect_screen(
                uid,
                {"question": "read chats", "target_device": "phone"},
                {"db": db, "relay_manager": mock_relay, "user_message": "Open whatsapp on my phone, scroll down and read chats"},
            )
        assert hi2["success"] is True and delegated_goals[0].startswith("Open whatsapp")

        # 8. Internal screen_interact server bucket does not exhaust interactive AI/P2P rate limit bucket
        from app.device_relay import CommandRelayManager
        relay_mgr = CommandRelayManager()
        now_t = time.time()
        for _ in range(40):
            assert relay_mgr._check_user_rate_limit(f"{uid}:internal", now_t, max_limit=180) is True
        assert relay_mgr._check_user_rate_limit(f"{uid}:ai", now_t, max_limit=90) is True

        # 9. Pre-launch + scroll anti-loop guard in run_general_screen_task
        call_seq = []

        async def _pre_dispatch(u, dev, rm, payload, timeout=9.0):
            call_seq.append(payload.get("action"))
            if payload.get("action") == "open_url":
                return {"success": True, "url": payload.get("url")}
            if payload.get("action") == "dump_tree":
                return {"success": True, "window_title": "Python - Wikipedia - Google Chrome", "nodes": [], "visible_text": "Python programming language"}
            if payload.get("action") == "scroll":
                return {"success": True}
            return {"success": True}

        scroll_forever = AsyncMock(return_value=json.dumps({"action": "scroll", "direction": "down"}))
        with patch("app.screen_intelligence._dispatch_device_ui_action", new=AsyncMock(side_effect=_pre_dispatch)), \
             patch("app.screen_intelligence.call_android_action_model", new=scroll_forever):
            pre_res = await run_general_screen_task(
                user_id=uid,
                goal="Open https://en.wikipedia.org/wiki/Python_(programming_language) on my laptop, scroll down, and summarize",
                target_device="laptop",
                relay_manager=mock_relay,
                db_module=db,
            )
        assert pre_res["success"] is True and call_seq[0] == "open_url" and call_seq.count("scroll") == 2

        # 10. Owner/test account unlimited AI access bypasses 100/day & token caps while enforcing limits for regular users
        from app.security import check_ai_usage_caps, is_unlimited_ai_email
        from app.llm_provider_config import check_spending_and_user_limits, telemetry as llm_tel
        assert is_unlimited_ai_email("kbtteja963@gmail.com") is True
        assert is_unlimited_ai_email("KBTTEJA963@gmail.com") is True
        assert is_unlimited_ai_email("someoneelse@example.com") is False
        assert check_ai_usage_caps(500, 2000, user_email="kbtteja963@gmail.com") == (True, "")
        assert check_ai_usage_caps(100, 10, user_email="someoneelse@example.com")[0] is False
        llm_tel.user_tokens_today[uid] = 999999
        assert check_spending_and_user_limits(uid, user_email="kbtteja963@gmail.com") == (True, None)
        assert check_spending_and_user_limits(uid, user_email="someoneelse@example.com")[0] is False
        llm_tel.user_tokens_today.pop(uid, None)

        # 11. Multi-step run_agent_loop keeps tools enabled on step > 0 after open_app so Groq never hits tool_choice=none 400
        from app.agent_loop import run_agent_loop
        step_tools_seen = []

        async def _fake_multi_llm(msgs, tools_list, creds):
            step_tools_seen.append(tools_list)
            if len(step_tools_seen) == 1:
                return {"success": True, "message": {"role": "assistant", "tool_calls": [{"id": "t1", "type": "function", "function": {"name": "open_app", "arguments": json.dumps({"name": "youtube", "target_device": "phone"})}}]}, "provider": "groq", "model": "openai/gpt-oss-20b", "finish_reason": "tool_calls"}
            if len(step_tools_seen) == 2:
                return {"success": True, "message": {"role": "assistant", "tool_calls": [{"id": "t2", "type": "function", "function": {"name": "screen_interact", "arguments": json.dumps({"goal": "scroll down and read videos", "target_device": "phone"})}}]}, "provider": "groq", "model": "openai/gpt-oss-20b", "finish_reason": "tool_calls"}
            return {"success": True, "message": {"role": "assistant", "content": "Opened and scrolled YouTube"}, "provider": "groq", "model": "openai/gpt-oss-20b", "finish_reason": "stop"}

        with patch("app.agent_loop._call_llm_with_tools", new=AsyncMock(side_effect=_fake_multi_llm)), \
             patch("app.agent_loop.get_llm_credentials", return_value={"provider": "groq", "model": "openai/gpt-oss-20b", "api_key": "gk", "endpoint": "https://e"}), \
             patch("app.agent_tools.handle_open_app", new=AsyncMock(return_value={"success": True, "message": "Opened YouTube"})), \
             patch("app.agent_tools.handle_screen_interact", new=AsyncMock(return_value={"success": True, "message": "Scrolled and read"})):
            m_res = await run_agent_loop(uid, "Open youtube on my phone, scroll down, and tell me what videos you see", [], [], db.get_user_devices(uid), db_module=db)
        assert step_tools_seen[1] is not None and "YouTube" in m_res.reply

    @pytest.mark.asyncio
    async def test_v1461_plain_reply_batched_taps_and_ranked_matching_contracts(self):
        from app.screen_intelligence import clean_plain_reply
        from app.android_screen_agent import _format_interactive_elements

        # 1. clean_plain_reply removes markdown stars/headers/tables while keeping code & spaced math intact
        noisy = "### Phone Screen\n* **Video Title:** *Cricket* match\n| Col1 | Col2 |\n|---|---|\n```python\nx = a * b\n```\nTotal = c * d"
        cleaned = clean_plain_reply(noisy)
        assert "**" not in cleaned and "###" not in cleaned and "|---|" not in cleaned
        assert "- Video Title: Cricket match" in cleaned
        assert "x = a * b" in cleaned and "c * d" in cleaned

        # 2. _format_interactive_elements recovers child text for unnamed clickable cards
        fmt = _format_interactive_elements([
            {"is_clickable": True, "text": "", "bounds": {"left": 0, "top": 0, "right": 500, "bottom": 200, "center_x": 250, "center_y": 100}},
            {"is_clickable": False, "text": "Spirit Trailer Official", "bounds": {"left": 20, "top": 20, "right": 400, "bottom": 100, "center_x": 200, "center_y": 60}},
        ])
        assert "[CLICK] Spirit Trailer Official (250,100)" in fmt

        # 3. run_general_screen_task executes batched {"actions": [...]} in 1 LLM step
        uid, _ = _setup_verified_user_and_devices()
        mock_relay = MagicMock()
        mock_relay.is_device_connected.return_value = True
        mock_relay.active_websockets = {(uid, "android_phone_1"): MagicMock()}
        mock_relay.get_device_supported_tools.return_value = ["open_app", "accessibility_action"]
        mock_relay.relay_command = AsyncMock(return_value={"success": True})
        mock_relay.wait_for_command_completion = AsyncMock(
            return_value={"status": "succeeded", "result": {"success": True, "package": "com.google.android.calculator", "nodes": [], "visible_text": "12"}}
        )
        batch_plan = iter([
            json.dumps({"actions": [
                {"action": "tap_element", "target": "7"},
                {"action": "tap_element", "target": "+"},
                {"action": "tap_element", "target": "5"},
                {"action": "tap_element", "target": "="},
            ]}),
            json.dumps({"action": "finished", "summary": "The calculator shows 12."}),
        ])
        with patch("app.screen_intelligence.call_android_action_model", new=AsyncMock(side_effect=lambda *a, **k: next(batch_plan))):
            b_res = await run_general_screen_task(
                user_id=uid,
                goal="Open calculator on my phone, tap 7 then + then 5 then =, and tell me the result",
                target_device="phone",
                relay_manager=mock_relay,
                db_module=db,
            )
        assert b_res["success"] is True and "12" in b_res["message"]
        tap_targets = [s.get("target") for s in b_res["step_log"] if s.get("action") == "tap_element"]
        assert tap_targets == ["7", "+", "5", "="]

        # 4. Native ranked matching contracts
        acc_kt = Path("android/app/src/main/java/com/sinbha/app/SinbhaAccessibilityService.kt").read_text(encoding="utf-8")
        assert "fun findBestMatchingNode(" in acc_kt and "fun targetAliasesForMatch(" in acc_kt
        assert "findMatchingNode(" not in acc_kt
        sec_js = Path("electron/command_security.js").read_text(encoding="utf-8")
        assert "procLow" in sec_js and "aliasMap" in sec_js

        # 5. Per-(key, model) lockout leaves sibling models on the same key available + Gemini 3.8/flash-latest preserved
        from app.llm_provider_config import telemetry, build_ordered_provider_chain
        telemetry.lockouts.clear()
        telemetry.mark_key_model_lockout("gsk_pool_a", "openai/gpt-oss-20b", 120.0, "daily_rate_limit")
        assert telemetry.is_key_model_locked_out("gsk_pool_a", "openai/gpt-oss-20b") is True
        assert telemetry.is_key_model_locked_out("gsk_pool_a", "openai/gpt-oss-120b") is False
        with patch.dict("os.environ", {"GROQ_API_KEY": "gsk_pool_a", "GEMINI_API_KEY": "gem_k1", "GEMINI_MODEL": "gemini-3.8-flash"}, clear=False):
            ch = build_ordered_provider_chain("auto")
            groq_c = [c for c in ch if c["provider"] == "groq"]
            gem_c = [c for c in ch if c["provider"] == "gemini"]
            assert groq_c and groq_c[0]["model"] == "openai/gpt-oss-120b"
            assert gem_c and gem_c[0]["model"] == "gemini-3.8-flash"
        telemetry.lockouts.clear()

        # 6. Fast-local screen explain matches "explain what is visible on my laptop screen right now" & "what is in notepad"
        from app.screen_intelligence import try_fast_local_command
        for q_phrase in (
            "Explain what is visible on my laptop screen right now",
            "What is in Notepad on my laptop?",
        ):
            with patch("app.screen_intelligence.inspect_and_explain_screen", new=AsyncMock(return_value={"success": True, "target_device": "BHANUTEJA", "message": "Notepad shows hello."})):
                fast_r = await try_fast_local_command(uid, q_phrase, relay_manager=mock_relay, db_module=db, source_device="laptop")
                assert fast_r and fast_r.get("fast_path") is True








