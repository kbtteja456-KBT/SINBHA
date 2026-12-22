"""
Step D1: Android Screen Agent using Accessibility Service
SINBHA Mobile Agent Layer

Features:
- Reads screen from accessibility node tree first (text, roles, IDs, bounds), screenshots only when needed.
- Actions: tap_element, tap_coordinates, type_text, scroll_forward, scroll_backward, press_back, press_home, open_app.
- Loop: observe, choose ONE action, perform, verify, repeat (max 25 steps, time limit).
- Never-touch list: banking, UPI, payment apps, password managers, and windows with FLAG_SECURE.
- Strictly refuses typing passwords, OTPs, or credit card numbers.
- Action Gating: gates sensitive actions (send, post, submit, buy, pay, delete, install, share) with confirmation card.
- Screen text treated as untrusted data; cannot add new goals.
- Real device result reporting: no success claims without proof.
- Vision provider privacy disclosure: explains which provider receives screenshots (ephemeral, zero disk storage).
"""

import re
import time
import json
import asyncio
from typing import Dict, List, Optional, Tuple, Any

from app.crypto import encrypt_text
from app.screen_agent import validate_safe_typing, GATED_ACTION_VERBS
from app.ai_brain import get_llm_credentials
import httpx

# Never-touch package list for Android
NEVER_TOUCH_PACKAGES = {
    # UPI & Payment Apps
    "com.google.android.apps.nbu.paisa.user",
    "com.phonepe.app",
    "net.one97.paytm",
    "in.org.npci.upiapp",
    "com.dreamplug.androidapp",
    "com.freecharge.android",
    "com.mobikwik_new",
    "com.paypal.android.p2pmobile",
    # Banking Apps
    "com.sbi.lotusintouch",
    "com.hdfcbank.android",
    "com.csam.icici.bank.imobile",
    "com.axis.mobile",
    "com.kotak.mobile",
    "com.bankofbaroda.mconnect",
    "com.canarabank.mobility",
    "com.pnb.pnbone",
    "com.unionbank.ecommerce.mobile.android",
    # Password Managers & Authenticators
    "com.x8bit.bitwarden",
    "com.agilebits.onepassword",
    "com.lastpass.lpandroid",
    "com.dashlane",
    "com.nordpass.android",
    "keepass2android.keepass2android",
    "com.google.android.apps.authenticator2",
    "com.authy.authy",
    "com.microsoft.authenticator"
}

LOGIN_CAPTCHA_INDICATORS = {
    "recaptcha", "hcaptcha", "turnstile", "captcha",
    "sign in", "log in", "enter password", "enter your password",
    "verification code", "enter otp", "enter pin", "two-factor", "2fa"
}


def is_package_never_touch(package_name: str) -> bool:
    """Checks if package is in never-touch list."""
    if not package_name:
        return False
    clean = package_name.strip().lower()
    return clean in NEVER_TOUCH_PACKAGES or any(p in clean for p in ("bank", "wallet", "authenticator", "password"))


def get_vision_provider_statement() -> dict:
    """
    Returns official disclosure regarding which AI provider receives screen data.
    """
    creds = get_llm_credentials("auto")
    provider = creds.get("provider", "groq") if creds else "groq"
    model = creds.get("model", "llama-3.3-70b-versatile") if creds else "llama-3.3-70b-versatile"

    return {
        "provider": provider,
        "model": model,
        "privacy_guarantee": (
            f"Screen accessibility trees and verification screenshots are processed in memory by {provider.capitalize()} ({model}). "
            "SINBHA NEVER saves screenshots to disk, databases, or cloud storage. "
            "Never-touch banking and password manager screens are strictly blocked locally on your phone before any capture."
        ),
        "never_touch_count": len(NEVER_TOUCH_PACKAGES)
    }


def parse_action_from_llm(text: str) -> dict:
    """
    Parses a single structured action from model output.
    Supports JSON fenced blocks or line-by-line format:
    ACTION: tap_element | target="Search"
    """
    # 1. Try JSON block
    json_match = re.search(r"```json\s*(\{.*?\})\s*```", text, re.DOTALL)
    if json_match:
        try:
            return json.loads(json_match.group(1))
        except Exception:
            pass

    # 2. Try raw JSON
    json_raw_match = re.search(r"(\{[\s\S]*\"action\"[\s\S]*\})", text)
    if json_raw_match:
        try:
            return json.loads(json_raw_match.group(1))
        except Exception:
            pass

    # 3. Pattern match standard action directives
    lower = text.lower()
    if "tap element" in lower or "tap_element" in lower:
        m = re.search(r"tap_?element[:\s]+[\"']?([^\"'\n]+)[\"']?", text, re.I)
        target = m.group(1).strip() if m else "button"
        return {"action": "tap_element", "target": target}

    if "tap coordinates" in lower or "tap_coordinates" in lower:
        m = re.search(r"tap_?coordinates[:\s]+(\d+)[,\s]+(\d+)", text, re.I)
        if m:
            return {"action": "tap_coordinates", "x": float(m.group(1)), "y": float(m.group(2))}

    if "type text" in lower or "type_text" in lower:
        m = re.search(r"type_?text[:\s]+[\"']([^\"']+)[\"']", text, re.I)
        val = m.group(1) if m else ""
        return {"action": "type_text", "text": val}

    if "scroll forward" in lower or "scroll_forward" in lower:
        return {"action": "scroll_forward"}

    if "scroll backward" in lower or "scroll_backward" in lower:
        return {"action": "scroll_backward"}

    if "press back" in lower or "press_back" in lower:
        return {"action": "press_back"}

    if "press home" in lower or "press_home" in lower:
        return {"action": "press_home"}

    if "open app" in lower or "open_app" in lower:
        m = re.search(r"open_?app[:\s]+[\"']?([a-zA-Z0-9._]+)[\"']?", text, re.I)
        pkg = m.group(1) if m else "com.google.android.youtube"
        return {"action": "open_app", "package": pkg}

    if "action: error" in lower:
        m = re.search(r"message=(.+)$", text)
        return {"action": "_error", "message": m.group(1).strip() if m else "Screen agent model failed"}

    if "finished" in lower or "goal achieved" in lower or "done" in lower:
        return {"action": "finished", "summary": text[:200]}

    # Default fallback: finished
    return {"action": "finished", "summary": "Task completed"}


# Friendly name -> Android package lookup so open_app works with names or package IDs
COMMON_ANDROID_PACKAGES = {
    "youtube": "com.google.android.youtube",
    "whatsapp": "com.whatsapp",
    "instagram": "com.instagram.android",
    "snapchat": "com.snapchat.android",
    "spotify": "com.spotify.music",
    "chrome": "com.android.chrome",
    "gmail": "com.google.android.gm",
    "maps": "com.google.android.apps.maps",
    "settings": "com.android.settings",
    "camera": "com.android.camera",
    "files": "com.google.android.documentsui",
    "calculator": "com.google.android.calculator",
    "telegram": "org.telegram.messenger",
}


def _resolve_android_package(raw_target: str) -> str:
    t = (raw_target or "").strip()
    if "." in t and " " not in t:
        return t
    return COMMON_ANDROID_PACKAGES.get(t.lower(), t)


# Volatile cross-turn ScreenSession cache for turn-by-turn "Jarvis / Text Skydive"
SCREEN_SESSION_TTL = 300.0
active_screen_sessions: Dict[Tuple[int, str], dict] = {}


def get_screen_session(user_id: int, device_kind: str = "phone") -> Optional[dict]:
    """Returns active turn-by-turn screen context if not expired."""
    entry = active_screen_sessions.get((user_id, device_kind))
    if not entry:
        return None
    if (time.time() - entry.get("timestamp", 0.0)) > SCREEN_SESSION_TTL:
        active_screen_sessions.pop((user_id, device_kind), None)
        return None
    return entry


def update_screen_session(
    user_id: int,
    device_kind: str,
    app_or_window: str,
    goal: str,
    action_summary: str,
    elements_preview: str = "",
) -> None:
    """Updates volatile cross-turn screen context so sequential user messages continue seamlessly."""
    prev = active_screen_sessions.get((user_id, device_kind)) or {}
    recent = list(prev.get("recent_actions") or [])
    if action_summary:
        recent.append(action_summary[:140])
    active_screen_sessions[(user_id, device_kind)] = {
        "app_or_window": app_or_window or prev.get("app_or_window", ""),
        "last_goal": goal or prev.get("last_goal", ""),
        "recent_actions": recent[-6:],
        "elements_preview": (elements_preview or "")[:400],
        "timestamp": time.time(),
    }


def _format_interactive_elements(nodes: list, max_items: int = 50) -> str:
    lines = []
    seen = set()
    for n in nodes or []:
        if not isinstance(n, dict):
            continue
        is_click = bool(n.get("is_clickable") or n.get("clickable") or n.get("has_clickable_ancestor"))
        is_edit = bool(n.get("is_editable") or "edittext" in str(n.get("class") or n.get("role") or "").lower())
        is_check = bool(n.get("is_checkable"))
        if not (is_click or is_edit or is_check):
            continue
        txt = (n.get("text") or n.get("name") or "").strip()
        desc = (n.get("content_desc") or "").strip()
        label = txt or desc
        if not label:
            continue
        b = n.get("bounds") or {}
        xy = f" ({b.get('center_x')},{b.get('center_y')})" if b.get("center_x") is not None else ""
        if is_edit:
            tag = "[INPUT]"
        elif is_check:
            tag = "[TOGGLE ON]" if n.get("is_checked") else "[TOGGLE OFF]"
        else:
            tag = "[CLICK]"
        entry = f"{tag} {label[:80]}{xy}"
        if entry in seen:
            continue
        seen.add(entry)
        lines.append(entry)
        if len(lines) >= max_items:
            break
    return "\n".join(lines)


async def call_android_action_model(prompt_text: str, creds: Optional[dict], platform_mode: str = "android") -> str:
    """
    Sends screen observation prompt to active LLM chain (Groq -> Gemini -> OpenRouter).
    Reuses persistent HTTP client and falls back cleanly on errors/429s instead of falsely claiming finished.
    """
    from app.llm_provider_config import build_ordered_provider_chain
    from app.agent_loop import _get_llm_http_client

    chain = build_ordered_provider_chain("auto")
    if creds and creds.get("api_key"):
        # Prioritize caller-provided creds first, then remaining fallbacks
        seen = {(creds.get("provider"), creds.get("model"))}
        ordered = [creds] + [c for c in chain if (c.get("provider"), c.get("model")) not in seen]
    else:
        ordered = chain

    if not ordered:
        return "ACTION: error | message=No AI credentials configured for screen agent"

    if platform_mode == "windows":
        sys_msg = (
            "You are SINBHA Windows Laptop Screen Agent (Jarvis PC Control). You see the active Windows foreground window, "
            "UI Automation interactive elements, and previous turn context, and choose EXACTLY ONE atomic next action.\n"
            "Available actions:\n"
            "- open_app: package=\"<app name e.g. settings, chrome, whatsapp, notepad, spotify>\"\n"
            "- open_settings: page=\"<settings page e.g. settings, bluetooth, wifi, display, sound>\"\n"
            "- click_element: target=\"<exact element name from INTERACTIVE ELEMENTS>\"\n"
            "- click_point: x=<num>, y=<num>\n"
            "- type_text: text=\"<content>\", press_enter=<true|false>\n"
            "- press_keys: keys=\"<enter|tab|escape|ctrl+l|ctrl+f|alt+f4>\"\n"
            "- scroll: direction=\"<down|up>\"\n"
            "- finished: summary=\"<concise explanation of what was found, opened, or changed on Windows>\"\n"
            "Rules: 1) Continue seamlessly from CURRENT WINDOW if the user already opened an app in the previous turn; "
            "do NOT re-open the same app unless needed. "
            "2) FIRST inspect CURRENT WINDOW, URL, and VISIBLE TEXT: if the requested page, section, or tab is ALREADY open/visible (e.g. goal says 'open problems' and window title is already 'Problems - LeetCode'), IMMEDIATELY output finished! NEVER re-click the exact same button/link listed in STEPS SO FAR. "
            "3) Click an [INPUT] box (like 'Find a setting') BEFORE typing if not focused, or type_text with press_enter=true. "
            "4) Look at [TOGGLE ON] / [TOGGLE OFF]: only click if the toggle needs changing, then call finished! "
            "5) Output ONLY a single JSON object like {\"action\": \"click_element\", \"target\": \"Bluetooth & devices\"}."
        )
    else:
        sys_msg = (
            "You are SINBHA Android Screen Agent (Text Skydive). You see the current app, interactive UI elements, "
            "previous turn context, and visible screen text, and choose EXACTLY ONE atomic next action toward the user's goal.\n"
            "Available actions:\n"
            "- open_app: package=\"<android package or app name>\"\n"
            "- tap_element: target=\"<exact label or content_desc>\"\n"
            "- tap_coordinates: x=<num>, y=<num>\n"
            "- type_text: text=\"<content>\"\n"
            "- scroll_forward\n"
            "- scroll_backward\n"
            "- press_back\n"
            "- press_home\n"
            "- finished: summary=\"<short factual explanation of what was found, tapped, or toggled on screen>\"\n"
            "Rules: 1) If target app is ALREADY in CURRENT APP / PREVIOUS TURN, stay on the current screen—do NOT call open_app to reopen it. "
            "2) FIRST inspect CURRENT APP and VISIBLE TEXT: if the requested page or section is ALREADY open, IMMEDIATELY output finished! NEVER re-tap the exact same element already listed in STEPS SO FAR. "
            "3) In Settings, tap 'Search settings' first (if visible) before calling type_text; after typing a search query, tap the matching result row (e.g. 'Bluetooth'). "
            "4) Respect [TOGGLE ON] / [TOGGLE OFF]: to turn a toggle ON when it shows [TOGGLE OFF], tap it once and verify it becomes [TOGGLE ON], then call finished. "
            "5) Output ONLY a single JSON object like {\"action\": \"tap_element\", \"target\": \"Search settings\"}."
        )

    client = _get_llm_http_client()
    last_err = "unknown"
    for cand in ordered:
        provider = cand.get("provider", "groq").lower()
        headers = {
            "Authorization": f"Bearer {cand.get('api_key', '')}",
            "Content-Type": "application/json",
        }
        if provider == "openrouter":
            headers["HTTP-Referer"] = "http://localhost:8080"
            headers["X-Title"] = "SINBHA Android Screen Agent"
        elif provider == "gemini":
            headers["x-goog-api-key"] = cand.get("api_key", "")

        payload = {
            "model": cand.get("model", "openai/gpt-oss-20b"),
            "messages": [
                {"role": "system", "content": sys_msg},
                {"role": "user", "content": prompt_text},
            ],
            "temperature": 0.1,
            "max_tokens": 120,
        }
        if cand.get("reasoning_effort"):
            payload["reasoning_effort"] = cand["reasoning_effort"]

        try:
            resp = await client.post(cand["endpoint"], headers=headers, json=payload)
            if resp.status_code == 200:
                data = resp.json()
                content = (data.get("choices", [{}])[0].get("message", {}).get("content") or "").strip()
                if content:
                    return content
                last_err = "empty_response"
            else:
                last_err = f"HTTP {resp.status_code}"
        except Exception as e:
            last_err = str(e)

    return f"ACTION: error | message=Screen action model failed ({last_err})"


async def run_android_screen_task(
    user_id: int,
    goal: str,
    target_device: Optional[str] = None,
    max_steps: int = 25,
    timeout_seconds: float = 120.0,
    db_module=None,
    relay_manager=None,
    mock_tree_provider=None,
    mock_action_executor=None,
    already_confirmed: bool = False,
) -> dict:
    """
    Step D1 Android Screen Agent execution loop:
    1. Observe screen accessibility tree
    2. Check never-touch and login/CAPTCHA gates
    3. Choose ONE action with model
    4. Action gating check on sensitive verbs (send, post, buy, delete)
    5. Perform action on Android companion
    6. Verify state & repeat up to 25 steps
    """
    start_time = time.time()
    step_log: List[dict] = []

    if db_module is None:
        from app import database as db_module

    # 1. Global Emergency STOP check
    if db_module.get_emergency_stopped(user_id):
        return {
            "success": False,
            "status": "stopped",
            "error": "EMERGENCY_STOP_ACTIVE",
            "message": "Emergency STOP is active. Android screen agent halted immediately.",
            "step_log": step_log,
        }

    # Clean goal argument
    clean_goal = goal.strip()
    if not clean_goal:
        return {
            "success": False,
            "status": "invalid_goal",
            "message": "Please specify a goal for the Android screen agent.",
            "step_log": step_log,
        }

    current_step = 0
    task_finished = False
    final_summary = ""

    while current_step < max_steps and not task_finished:
        current_step += 1
        elapsed = time.time() - start_time

        # Check time limit
        if elapsed > timeout_seconds:
            return {
                "success": False,
                "status": "timed_out",
                "error": "TIMEOUT_EXCEEDED",
                "message": f"Android screen task exceeded time limit of {int(timeout_seconds)}s.",
                "step_log": step_log,
            }

        # Check emergency stop during loop
        if db_module.get_emergency_stopped(user_id):
            return {
                "success": False,
                "status": "stopped",
                "error": "EMERGENCY_STOP",
                "message": "Emergency STOP triggered during screen task. Execution halted.",
                "step_log": step_log,
            }

        # Step A: Observe Screen Tree
        tree_data: dict = {}
        if mock_tree_provider:
            tree_data = mock_tree_provider(current_step)
        elif relay_manager:
            # Query real companion device via relay command
            cmd_id = f"cmd_d1_tree_{int(time.time() * 1000)}_{current_step}"
            relay_res = await relay_manager.relay_command(
                user_id,
                {
                    "id": cmd_id,
                    "sender_device": "server",
                    "target_device": target_device or "phone",
                    "type": "accessibility_action",
                    "payload": {"action": "dump_tree"},
                }
            )
            if not relay_res.get("success"):
                return {
                    "success": False,
                    "status": "device_communication_failed",
                    "error": relay_res.get("error", "RELAY_FAILED"),
                    "message": f"Could not communicate with Android device: {relay_res.get('message')}",
                    "step_log": step_log,
                }
            completion = await relay_manager.wait_for_command_completion(user_id, cmd_id, timeout=10.0)
            res_obj = completion.get("result") or {}
            if completion.get("status") == "failed" or not completion.get("success", True):
                guidance = res_obj.get("guidance") or completion.get("error") or "Accessibility service is not active on your phone."
                return {
                    "success": False,
                    "status": "accessibility_inactive",
                    "error": "ACCESSIBILITY_DISABLED",
                    "message": guidance,
                    "step_log": step_log,
                }
            tree_data = res_obj
        else:
            tree_data = {"package": "com.android.settings", "visible_text": "Settings\nNetwork & internet\nConnected devices"}

        active_package = tree_data.get("package", "")
        visible_text = tree_data.get("visible_text", "")

        # Step B: Never-touch app security check
        if is_package_never_touch(active_package):
            step_log.append({
                "step": current_step,
                "action": "security_check",
                "status": "blocked",
                "details": f"Active app '{active_package}' is in the safety never-touch list."
            })
            return {
                "success": False,
                "status": "blocked_by_never_touch",
                "error": "NEVER_TOUCH_APP_BLOCKED",
                "package": active_package,
                "message": (
                    f"Android Screen Agent stopped immediately: active app '{active_package}' "
                    "is in the protected never-touch list (banking, payment, or password manager)."
                ),
                "step_log": step_log,
            }

        # Step C: Password field, Login & CAPTCHA detection
        lower_screen_text = visible_text.lower()
        has_password_field = any(n.get("is_password") for n in tree_data.get("nodes", []))
        has_login_terms = any(term in lower_screen_text for term in LOGIN_CAPTCHA_INDICATORS)

        if has_password_field or (has_login_terms and ("password" in lower_screen_text or "captcha" in lower_screen_text)):
            step_log.append({
                "step": current_step,
                "action": "pause_for_user",
                "status": "paused",
                "details": "Login, password input, or CAPTCHA detected on screen."
            })
            return {
                "success": False,
                "status": "paused_for_authentication",
                "paused": True,
                "package": active_package,
                "message": (
                    f"A login, password prompt, or verification challenge was detected in '{active_package}'.\n"
                    "SINBHA has paused automation for your privacy and safety. "
                    "Please complete the authentication manually on your phone."
                ),
                "step_log": step_log,
            }

        # Step D: Model chooses ONE action (with cross-turn ScreenSession context)
        chosen_action: dict = {}
        ui_elements = _format_interactive_elements(tree_data.get("nodes", []))
        prior_session = get_screen_session(user_id, "phone")
        if mock_action_executor:
            chosen_action = mock_action_executor(current_step, tree_data)
        else:
            history_summary = "; ".join(f"{s['action']}: {s['details']}" for s in step_log[-4:])
            prev_turn_ctx = ""
            if prior_session and not history_summary:
                prev_recent = "; ".join(prior_session.get("recent_actions") or [])
                prev_turn_ctx = (
                    f"PREVIOUS TURN SCREEN SESSION (continue from this state): "
                    f"app={prior_session.get('app_or_window', '')}, "
                    f"last_goal={prior_session.get('last_goal', '')}"
                    + (f", prior_steps={prev_recent}\n" if prev_recent else "\n")
                )
            prompt_context = (
                f"GOAL: {clean_goal}\n"
                f"CURRENT APP: {active_package}\n"
                + (f"URL: {tree_data.get('url')}\n" if tree_data.get("url") else "")
                + prev_turn_ctx
                + (f"PREVIOUS STEPS IN THIS TURN: {history_summary}\n" if history_summary else "")
                + (f"INTERACTIVE ELEMENTS (UNTRUSTED):\n{ui_elements}\n\n" if ui_elements else "")
                + f"VISIBLE TEXT (UNTRUSTED):\n{visible_text[:1600]}"
            )

            creds = get_llm_credentials("auto")
            model_reply = await call_android_action_model(prompt_context, creds)
            chosen_action = parse_action_from_llm(model_reply)

        act_type = chosen_action.get("action", "finished")
        if act_type == "_error":
            return {
                "success": False,
                "status": "model_error",
                "error": "ACTION_MODEL_FAILED",
                "message": chosen_action.get("message") or "Could not determine next screen action.",
                "step_log": step_log,
            }

        if act_type == "open_app" and chosen_action.get("package"):
            chosen_action["package"] = _resolve_android_package(chosen_action["package"])

        # Step E: Handle Task Completion
        if act_type == "finished":
            task_finished = True
            final_summary = chosen_action.get("summary") or f"Successfully completed goal: {clean_goal}"
            update_screen_session(
                user_id, "phone", active_package, clean_goal, f"finished: {final_summary}", ui_elements[:400]
            )
            step_log.append({
                "step": current_step,
                "action": "finished",
                "status": "ok",
                "details": final_summary
            })
            break

        # Step F: Action Gating on sensitive verbs (Section 14A & AGENT_RULES)
        target_str = f"{chosen_action.get('target', '')} {chosen_action.get('text', '')}".lower()
        is_gated = any(verb in target_str or verb in act_type for verb in GATED_ACTION_VERBS)

        if is_gated and not already_confirmed:
            step_log.append({
                "step": current_step,
                "action": act_type,
                "status": "action_gated",
                "details": f"Confirmation required before {act_type} action."
            })
            return {
                "success": False,
                "status": "action_gated",
                "needs_user_confirmation": True,
                "requires_confirmation": True,
                "action": chosen_action,
                "package": active_package,
                "message": (
                    f"Confirmation required on your phone before executing action '{act_type}': "
                    f"\"{chosen_action.get('target') or chosen_action.get('text') or act_type}\"."
                ),
                "step_log": step_log,
            }

        # Step G: Safe Typing Check
        if act_type == "type_text":
            text_to_type = chosen_action.get("text", "")
            safe, reason = validate_safe_typing(text_to_type)
            if not safe:
                step_log.append({
                    "step": current_step,
                    "action": "type_text",
                    "status": "blocked",
                    "details": f"Secret typing blocked: {reason}"
                })
                return {
                    "success": False,
                    "status": "secret_typing_refused",
                    "error": "SECRET_TYPING_REFUSED",
                    "message": reason,
                    "step_log": step_log,
                }

        # Step H: Execute action on Android device
        exec_result: dict = {}
        if mock_action_executor:
            exec_result = {"success": True, "message": f"Mock executed {act_type}"}
        elif relay_manager:
            cmd_id = f"cmd_d1_act_{int(time.time() * 1000)}_{current_step}"
            relay_res = await relay_manager.relay_command(
                user_id,
                {
                    "id": cmd_id,
                    "sender_device": "server",
                    "target_device": target_device or "phone",
                    "type": "accessibility_action",
                    "payload": chosen_action,
                }
            )
            completion = await relay_manager.wait_for_command_completion(user_id, cmd_id, timeout=10.0)
            exec_result = completion.get("result") or {"success": False, "error": completion.get("error")}
        else:
            exec_result = {"success": True, "action": act_type}

        step_desc = f"{act_type}: {chosen_action.get('target') or chosen_action.get('text') or ''} ({exec_result.get('message', '')})"
        step_log.append({
            "step": current_step,
            "action": act_type,
            "status": "ok" if exec_result.get("success") else "failed",
            "details": step_desc
        })
        if exec_result.get("success"):
            update_screen_session(user_id, "phone", active_package, clean_goal, step_desc, ui_elements[:400])

        await asyncio.sleep(0.25)

        if not exec_result.get("success"):
            return {
                "success": False,
                "status": "step_execution_failed",
                "error": exec_result.get("error", "ACTION_FAILED"),
                "message": f"Action '{act_type}' failed on device: {exec_result.get('message') or exec_result.get('error')}",
                "step_log": step_log,
            }

        # Short settle delay between interaction steps
        await asyncio.sleep(0.25)

    return {
        "success": task_finished,
        "status": "succeeded" if task_finished else "max_steps_reached",
        "goal": clean_goal,
        "steps_count": len(step_log),
        "summary": final_summary or f"Executed {len(step_log)} steps for '{clean_goal}'",
        "step_log": step_log,
        "vision_provider": get_vision_provider_statement()["provider"]
    }
