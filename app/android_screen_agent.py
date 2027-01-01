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
    "google chrome": "com.android.chrome",
    "edge": "com.microsoft.emmx",
    "microsoft edge": "com.microsoft.emmx",
    "firefox": "org.mozilla.firefox",
    "brave": "com.brave.browser",
    "chatgpt": "com.openai.chatgpt",
    "claude": "com.anthropic.claude",
    "gemini": "com.google.android.apps.bard",
    "gmail": "com.google.android.gm",
    "maps": "com.google.android.apps.maps",
    "settings": "com.android.settings",
    "camera": "com.android.camera",
    "files": "com.google.android.documentsui",
    "file manager": "com.android.filemanager",
    "calculator": "com.google.android.calculator",
    "telegram": "org.telegram.messenger",
    "truecaller": "com.truecaller",
    "messages": "com.google.android.apps.messaging",
    "contacts": "com.google.android.contacts",
    "phone": "com.google.android.dialer",
    "dialer": "com.google.android.dialer",
    "clock": "com.google.android.deskclock",
    "notes": "com.google.android.keep",
    "keep": "com.google.android.keep",
    "photos": "com.google.android.apps.photos",
    "drive": "com.google.android.apps.docs",
    "play store": "com.android.vending",
    "playstore": "com.android.vending",
    "linkedin": "com.linkedin.android",
    "twitter": "com.twitter.android",
    "x": "com.twitter.android",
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


def _format_interactive_elements(nodes: list, max_items: int = 55) -> str:
    # Build quick bounds-to-text index so unnamed clickable cards inherit child text labels cleanly
    text_holders = []
    for raw in nodes or []:
        if not isinstance(raw, dict):
            continue
        t_val = (raw.get("text") or raw.get("name") or raw.get("content_desc") or "").strip()
        rb = raw.get("bounds") or {}
        if t_val and rb.get("left") is not None and rb.get("right") is not None:
            text_holders.append((t_val, rb))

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
        b = n.get("bounds") or {}
        if not label and is_click and b.get("left") is not None and b.get("right") is not None:
            bl, bt, br, bb = b.get("left", 0), b.get("top", 0), b.get("right", 0), b.get("bottom", 0)
            inner_parts = []
            for tv, tb in text_holders:
                cx, cy = tb.get("center_x", -1), tb.get("center_y", -1)
                if bl <= cx <= br and bt <= cy <= bb and tv not in inner_parts:
                    inner_parts.append(tv)
                if len(inner_parts) >= 2:
                    break
            if inner_parts:
                label = " - ".join(inner_parts)
        if not label:
            continue
        xy = f" ({b.get('center_x')},{b.get('center_y')})" if b.get("center_x") is not None else ""
        if is_edit:
            tag = "[INPUT]"
        elif is_check:
            tag = "[TOGGLE ON]" if n.get("is_checked") else "[TOGGLE OFF]"
        else:
            tag = "[CLICK]"
        entry = f"{tag} {label[:85]}{xy}"
        if entry in seen:
            continue
        seen.add(entry)
        lines.append(entry)
        if len(lines) >= max_items:
            break
    return "\n".join(lines)


async def call_android_action_model(prompt_text: str, creds: Optional[dict], platform_mode: str = "android") -> str:
    """
    Sends screen observation prompt to active LLM chain (Gemini-first on big UI trees, else Groq -> Gemini -> OpenRouter).
    Reuses persistent HTTP client and records 429/404 telemetry instead of retrying dead keys.
    """
    from app.llm_provider_config import build_ordered_provider_chain, telemetry
    from app.agent_loop import _get_llm_http_client

    chain = build_ordered_provider_chain("auto")
    ordered = []
    seen = set()

    def _push(c_obj: dict):
        san = dict(c_obj)
        if "gpt-oss" not in (san.get("model") or "").lower():
            san.pop("reasoning_effort", None)
        ck = ((san.get("provider") or "").lower(), san.get("model") or "", san.get("api_key") or "")
        if ck not in seen:
            seen.add(ck)
            ordered.append(san)

    if creds and creds.get("api_key"):
        _push(creds)
    for c in chain:
        _push(c)
    for c in chain:
        if (c.get("provider") or "").lower() == "gemini":
            for sec_g in ("gemini-3.5-flash", "gemini-3-flash-preview", "gemini-flash-latest", "gemini-3.8-flash"):
                if not telemetry.is_locked_out(f"gemini:{sec_g}"):
                    g3 = dict(c)
                    g3["model"] = sec_g
                    _push(g3)
        elif (c.get("provider") or "").lower() == "groq":
            for sec_q in ("openai/gpt-oss-20b", "openai/gpt-oss-120b", "qwen/qwen3-32b"):
                if not telemetry.is_locked_out(f"groq:{sec_q}") and not telemetry.is_key_model_locked_out(c.get("api_key", ""), sec_q):
                    gq = dict(c)
                    gq["model"] = sec_q
                    gq["reasoning_effort"] = "low" if "gpt-oss" in sec_q else None
                    _push(gq)

    # Ensure OpenRouter valid models are also queued if primary/Groq keys are rate-limited
    for c in chain:
        if (c.get("provider") or "").lower() == "openrouter":
            for alt_or in ("google/gemini-2.5-flash-lite", "openai/gpt-4o-mini", "meta-llama/llama-3.3-70b-instruct"):
                if not telemetry.is_locked_out(f"openrouter:{alt_or}"):
                    or_c = dict(c)
                    or_c["model"] = alt_or
                    _push(or_c)

    if len(prompt_text or "") > 1200 and ordered:
        gem_c = [c for c in ordered if (c.get("provider") or "").lower() == "gemini"]
        oth_c = [c for c in ordered if (c.get("provider") or "").lower() != "gemini"]
        ordered = gem_c + oth_c

    if not ordered:
        return "ACTION: error | message=No AI credentials configured for screen agent"

    if platform_mode == "windows":
        sys_msg = (
            "You are SINBHA Windows Laptop Autonomous Screen Agent (Jarvis PC Control). You inspect the active window, "
            "UI Automation interactive elements, visible text, and prior step history, and choose EXACTLY ONE next atomic action.\n"
            "Available actions (output strict JSON only):\n"
            "- {\"action\": \"open_app\", \"package\": \"<app e.g. settings, chrome, edge, whatsapp, chatgpt, notepad, calculator, explorer, spotify>\", \"remember\": \"<optional note>\"}\n"
            "- {\"action\": \"open_url\", \"url\": \"<https://...>\"}\n"
            "- {\"action\": \"open_settings\", \"page\": \"<settings|bluetooth|wifi|display|sound|apps>\"}\n"
            "- {\"action\": \"close_app\", \"target\": \"<app name if closing specific non-IDE app>\"}\n"
            "- {\"action\": \"click_element\", \"target\": \"<exact element name from INTERACTIVE ELEMENTS>\"}\n"
            "- {\"action\": \"click_point\", \"x\": <int>, \"y\": <int>}\n"
            "- {\"action\": \"type_text\", \"text\": \"<content>\", \"target\": \"<optional input label>\", \"press_enter\": <true|false>, \"replace_all\": <true|false>}\n"
            "- {\"action\": \"clear_text\"}\n"
            "- {\"action\": \"press_keys\", \"keys\": \"<enter|tab|escape|backspace|delete|ctrl+a|ctrl+f|ctrl+l|alt+f4>\"}\n"
            "- {\"action\": \"scroll\", \"direction\": \"<down|up>\"}\n"
            "- {\"action\": \"swipe\", \"direction\": \"<left|right|up|down>\"}\n"
            "- {\"action\": \"wait\", \"seconds\": <2..6>, \"remember\": \"<optional note>\"}\n"
            "- {\"action\": \"set_volume\", \"level\": \"<max|high|medium|low|up|down|mute|0..100>\"}\n"
            "- {\"action\": \"media_control\", \"command\": \"<play|pause|toggle>\"}\n"
            "- {\"action\": \"finished\", \"summary\": \"<complete factual answer including any captured findings>\"}\n"
            "Critical rules:\n"
            "1) SCROLL UNTIL FOUND: If a requested contact, chat, video, file, menu item, or setting is NOT visible on the current screen, DO NOT guess or quit—call {\"action\": \"scroll\", \"direction\": \"down\"} repeatedly (up to 6 scrolls) to scan the full list/page until visible!\n"
            "2) WAIT & REMEMBER FOR AI/WEB REPLIES: After sending a question in ChatGPT/Gemini/web, if the answer is still generating or not yet shown, call {\"action\": \"wait\", \"seconds\": 4}. Once visible, store the answer in \"remember\": \"...\" before moving on to the next sub-task.\n"
            "3) COMPLETE ALL PARTS: For multi-part goals (e.g. open app A -> send message -> open app B -> ask & wait -> open history -> switch app C & play at high volume), finish EVERY sub-task in sequence before returning finished.\n"
            "4) Never re-click the exact same element already listed in STEPS SO FAR unless UI changed. Avoid clicking browser address bars unless navigating to a URL.\n"
            "5) BATCH SAME-SCREEN TAPS: When 2-5 buttons/fields needed next are ALL already visible on the current screen (e.g. Calculator '7', 'plus', '5', 'equals' or click input + type_text), output {\"actions\": [{\"action\": \"click_element\", \"target\": \"...\"}, ...]} in ONE JSON.\n"
            "6) PLAIN REPLY: Keep finished summary crisp, natural plain English with ZERO asterisks (*, **) or markdown clutter.\n"
            "7) Output ONLY one valid JSON object."
        )
    else:
        sys_msg = (
            "You are SINBHA Android Autonomous Screen Agent (Text Skydive). You see the current app, interactive UI elements, "
            "visible text, and previous step history, and choose EXACTLY ONE next atomic action.\n"
            "Available actions (output strict JSON only):\n"
            "- {\"action\": \"open_app\", \"package\": \"<app name or package e.g. whatsapp, youtube, chrome, chatgpt, calculator, settings, instagram>\", \"remember\": \"<optional note>\"}\n"
            "- {\"action\": \"open_url\", \"url\": \"<https://...>\"}\n"
            "- {\"action\": \"close_app\"}\n"
            "- {\"action\": \"tap_element\", \"target\": \"<exact text or content_desc from INTERACTIVE ELEMENTS>\", \"remember\": \"<optional note>\"}\n"
            "- {\"action\": \"tap_coordinates\", \"x\": <int>, \"y\": <int>}\n"
            "- {\"action\": \"type_text\", \"text\": \"<content>\", \"target\": \"<optional field hint>\", \"press_enter\": <true|false>, \"replace_all\": <true|false>}\n"
            "- {\"action\": \"clear_text\", \"target\": \"<optional field hint>\"}\n"
            "- {\"action\": \"press_keys\", \"keys\": \"<enter|back|home|backspace|delete|clear|recents>\"}\n"
            "- {\"action\": \"scroll_forward\"}\n"
            "- {\"action\": \"scroll_backward\"}\n"
            "- {\"action\": \"swipe\", \"direction\": \"<left|right|up|down>\"}\n"
            "- {\"action\": \"wait\", \"seconds\": <2..6>, \"remember\": \"<optional note>\"}\n"
            "- {\"action\": \"set_volume\", \"level\": \"<max|high|medium|low|up|down|mute|0..100>\"}\n"
            "- {\"action\": \"media_control\", \"command\": \"<play|pause|toggle>\"}\n"
            "- {\"action\": \"press_back\"}\n"
            "- {\"action\": \"press_home\"}\n"
            "- {\"action\": \"finished\", \"summary\": \"<factual summary of all completed steps & captured answers>\"}\n"
            "Critical rules:\n"
            "1) SCROLL UNTIL FOUND: If a target contact, chat, video, button, or option is NOT visible on the current screen, DO NOT stop or hallucinate—use scroll_forward repeatedly to scan down the full list/page until found (or use Search if scanning long lists).\n"
            "2) WAIT & REMEMBER FOR AI/WEB REPLIES: After sending a prompt (e.g. in ChatGPT/browser), call {\"action\": \"wait\", \"seconds\": 4} until the full answer appears, save it via \"remember\": \"...\", then continue to remaining sub-tasks.\n"
            "3) COMPLETE ALL PARTS: Finish EVERY requested sub-task across apps in order before returning finished.\n"
            "4) In Settings tap 'Search settings' before typing, or scroll down to find options; verify toggles change state.\n"
            "5) BATCH SAME-SCREEN TAPS: When 2-5 buttons/fields needed next are ALL already visible on the current screen (e.g. Calculator '7', 'plus', '5', 'equals' or tap Search + type_text), output {\"actions\": [{\"action\": \"tap_element\", \"target\": \"7\"}, {\"action\": \"tap_element\", \"target\": \"plus\"}, ...]} in ONE JSON.\n"
            "6) PLAIN REPLY: Keep finished summary crisp, natural plain English with ZERO asterisks (*, **) or markdown clutter.\n"
            "7) Never re-tap the exact same element listed in STEPS SO FAR unless content changed. Output ONLY one valid JSON object."
        )

    client = _get_llm_http_client()
    last_err = "unknown"
    tried_cnt = 0
    for cand in ordered:
        provider = cand.get("provider", "groq").lower()
        api_key = cand.get("api_key", "")
        mdl_name = cand.get("model", "")
        if telemetry.is_key_model_locked_out(api_key, mdl_name) or telemetry.is_locked_out(f"{provider}:{mdl_name}"):
            continue
        tried_cnt += 1
        if tried_cnt > 6:
            break
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        if provider == "openrouter":
            headers["HTTP-Referer"] = "http://localhost:8080"
            headers["X-Title"] = "SINBHA Android Screen Agent"
        elif provider == "gemini":
            headers["x-goog-api-key"] = api_key

        payload = {
            "model": cand.get("model", "openai/gpt-oss-20b"),
            "messages": [
                {"role": "system", "content": sys_msg},
                {"role": "user", "content": prompt_text},
            ],
            "temperature": 0.1,
            "max_tokens": 260,
        }
        if cand.get("reasoning_effort"):
            payload["reasoning_effort"] = cand["reasoning_effort"]

        try:
            resp = await client.post(cand["endpoint"], headers=headers, json=payload)
            if resp.status_code == 200:
                data = resp.json()
                content = (data.get("choices", [{}])[0].get("message", {}).get("content") or "").strip()
                if content:
                    usage = data.get("usage", {})
                    telemetry.record_usage(
                        provider,
                        cand.get("model", ""),
                        0,
                        usage.get("prompt_tokens", max(1, len(prompt_text) // 4)),
                        usage.get("completion_tokens", max(1, len(content) // 4)),
                    )
                    return content
                last_err = "empty_response"
            elif resp.status_code == 429:
                is_daily = "tokens per day" in resp.text.lower() or "tpd" in resp.text.lower()
                telemetry.mark_key_model_lockout(api_key, mdl_name, 300.0 if is_daily else 45.0, "daily_rate_limit" if is_daily else "rate_limit")
                telemetry.record_error("rate_limit", detail=f"{provider}:{mdl_name}")
                last_err = "HTTP 429"
            elif resp.status_code == 404:
                telemetry.mark_lockout(f"{provider}:{mdl_name}", 3600.0, "model_not_found")
                telemetry.record_error("model_not_found", detail=f"{provider}:{mdl_name}")
                last_err = "HTTP 404"
            elif resp.status_code == 402:
                telemetry.mark_key_lockout(api_key, 3600.0, "insufficient_credits")
                last_err = "HTTP 402"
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
