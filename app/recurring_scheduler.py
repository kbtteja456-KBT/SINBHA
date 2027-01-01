"""
Recurring Daily Scheduled Briefings & Job Update Monitor.
Stores user-configured daily schedules in user_settings['recurring_briefings']
(works identically on SQLite & MongoDB without migrations), runs live search + LLM
summaries at the scheduled local time, saves the briefing into chat history, and
pushes notifications to connected companion devices. ZERO regexes used.
"""

import asyncio
import datetime
import json
import logging
import time
import uuid
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger("sinbha.recurring")

RECURRING_SETTINGS_KEY = "recurring_briefings"
_BRIEFING_RUN_LOCK = asyncio.Lock()


def parse_daily_hhmm(raw_time: Optional[str]) -> str:
    """
    Normalizes user time strings like '7pm', '7:30 pm', '19:00', '08:05 am', '8'
    into 24-hour 'HH:MM' without regexes. Defaults to '09:00'.
    """
    if not raw_time:
        return "09:00"
    txt = raw_time.strip().lower()
    is_pm = "pm" in txt or "evening" in txt or "night" in txt
    is_am = "am" in txt or "morning" in txt
    for token in ("pm", "am", "evening", "morning", "night", "at", "every", "day", "daily"):
        txt = txt.replace(token, " ")
    txt = " ".join(txt.split()).strip()
    if not txt:
        return "19:00" if is_pm else "09:00"

    first_tok = txt.split()[0]
    parts = first_tok.split(":")
    try:
        hour_digits = "".join(ch for ch in parts[0] if ch.isdigit())
        min_digits = "".join(ch for ch in parts[1] if ch.isdigit()) if len(parts) > 1 else "0"
        if not hour_digits:
            return "19:00" if is_pm else "09:00"
        hour = int(hour_digits)
        minute = int(min_digits) if min_digits else 0
        if is_pm and 1 <= hour <= 11:
            hour += 12
        elif is_am and hour == 12:
            hour = 0
        hour = max(0, min(23, hour))
        minute = max(0, min(59, minute))
        return f"{hour:02d}:{minute:02d}"
    except Exception:
        return "09:00"


def _local_date_and_hhmm(tz_name: str) -> Tuple[str, str]:
    """Returns (YYYY-MM-DD, HH:MM) in the user's configured timezone."""
    try:
        import zoneinfo
        tz = zoneinfo.ZoneInfo(tz_name or "UTC")
        now_dt = datetime.datetime.now(tz)
    except Exception:
        now_dt = datetime.datetime.now(datetime.timezone.utc)
    return now_dt.strftime("%Y-%m-%d"), now_dt.strftime("%H:%M")


def _load_user_briefings(user_id: int, db_module) -> List[dict]:
    raw = db_module.get_setting(user_id, RECURRING_SETTINGS_KEY, "[]")
    try:
        arr = json.loads(raw) if raw else []
        return arr if isinstance(arr, list) else []
    except Exception:
        return []


def _save_user_briefings(user_id: int, items: List[dict], db_module) -> None:
    db_module.set_setting(user_id, RECURRING_SETTINGS_KEY, json.dumps(items[:20]))


def add_recurring_briefing(
    user_id: int,
    topic: str,
    time_str: str,
    kind: str = "news",
    search_query: Optional[str] = None,
    target_device: str = "all",
    user_timezone: Optional[str] = None,
    db_module=None,
) -> dict:
    """Creates or updates a daily scheduled briefing for a user."""
    if db_module is None:
        from app import database as db_module

    clean_topic = " ".join((topic or "").split()).strip()[:160]
    if not clean_topic:
        return {"success": False, "error": "Topic cannot be empty."}

    tz_name = user_timezone or db_module.get_setting(user_id, "timezone", "UTC") or "UTC"
    hhmm = parse_daily_hhmm(time_str)
    today_str, now_hhmm = _local_date_and_hhmm(tz_name)
    # If the user's requested time already passed today, schedule first auto-run for tomorrow
    initial_last_run = today_str if now_hhmm > hhmm else ""

    items = _load_user_briefings(user_id, db_module)
    for existing in items:
        if str(existing.get("topic", "")).lower() == clean_topic.lower():
            existing["time_hhmm"] = hhmm
            existing["timezone"] = tz_name
            existing["kind"] = kind or "news"
            existing["search_query"] = (search_query or clean_topic).strip()[:240]
            existing["target_device"] = target_device or "all"
            existing["enabled"] = True
            existing["last_run_date"] = initial_last_run
            _save_user_briefings(user_id, items, db_module)
            return {
                "success": True,
                "status": "updated",
                "briefing": existing,
                "message": f"Updated daily briefing '{clean_topic}' for {hhmm} ({tz_name}). I'll fetch updates and notify you automatically every day!",
            }

    entry = {
        "id": f"rb_{uuid.uuid4().hex[:10]}",
        "topic": clean_topic,
        "search_query": (search_query or clean_topic).strip()[:240],
        "time_hhmm": hhmm,
        "timezone": tz_name,
        "kind": kind or "news",
        "target_device": target_device or "all",
        "enabled": True,
        "last_run_date": initial_last_run,
        "last_summary": "",
        "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }
    items.insert(0, entry)
    _save_user_briefings(user_id, items, db_module)
    return {
        "success": True,
        "status": "created",
        "briefing": entry,
        "message": f"Scheduled daily '{clean_topic}' update every day at {hhmm} ({tz_name}). I'll search live updates and notify your devices automatically!",
    }


def manage_recurring_briefings(
    user_id: int,
    action: str = "list",
    query: Optional[str] = None,
    db_module=None,
) -> dict:
    """Lists, pauses, or deletes recurring daily briefings for a user."""
    if db_module is None:
        from app import database as db_module

    items = _load_user_briefings(user_id, db_module)
    act = (action or "list").strip().lower()
    q_low = (query or "").strip().lower()

    if act == "list":
        return {
            "success": True,
            "count": len(items),
            "briefings": items,
            "message": (
                "\n".join(
                    f"- {b['topic']} daily at {b['time_hhmm']} ({'active' if b.get('enabled', True) else 'paused'})"
                    for b in items
                )
                if items
                else "No daily recurring briefings scheduled yet."
            ),
        }

    kept = []
    matched = []
    for item in items:
        is_match = (not q_low) or (q_low in str(item.get("topic", "")).lower()) or (q_low == str(item.get("id", "")).lower())
        if is_match:
            matched.append(item)
            if act in ("pause", "disable", "stop"):
                item["enabled"] = False
                kept.append(item)
            elif act in ("resume", "enable"):
                item["enabled"] = True
                kept.append(item)
        else:
            kept.append(item)

    if act in ("delete", "remove", "cancel"):
        _save_user_briefings(user_id, kept, db_module)
        return {
            "success": True,
            "removed": len(matched),
            "message": f"Removed {len(matched)} daily briefing(s)." if matched else "No matching daily briefing found.",
        }

    _save_user_briefings(user_id, kept, db_module)
    return {
        "success": True,
        "updated": len(matched),
        "message": f"Updated {len(matched)} daily briefing(s) ({act})." if matched else "No matching daily briefing found.",
    }


async def execute_briefing_item(
    user_id: int,
    item: dict,
    db_module=None,
    relay_manager=None,
) -> dict:
    """Runs web search + summarizes + saves to chat + pushes note notification to companion devices."""
    if db_module is None:
        from app import database as db_module

    topic = item.get("topic", "Daily Update")
    query = item.get("search_query") or topic
    kind = item.get("kind", "news")

    if kind == "reminder":
        summary_text = f"⏰ Daily Reminder: {topic}"
        chat_msg = f"⏰ **Daily Reminder — {topic}**\n\nHere's your scheduled daily reminder!"
    else:
        facts_list = []
        user_email = ""
        try:
            facts_list = db_module.get_all_facts(user_id) if hasattr(db_module, "get_all_facts") else []
        except Exception:
            pass

        web_context = ""
        try:
            from app.search import execute_web_search
            search_res = await execute_web_search(
                user_id=user_id,
                raw_query=query,
                user_facts=[str(f.get("fact", "")) for f in (facts_list or [])],
                user_email=user_email,
            )
            if getattr(search_res, "searched", False):
                web_context = getattr(search_res, "context_text", "") or ""
        except Exception as e:
            logger.warning(f"Recurring search error for user={user_id} topic={topic}: {e}")

        job_log_text = ""
        if kind in ("jobs", "job_updates", "internships"):
            try:
                job_log_text = db_module.get_setting(user_id, "job_applications_log", "") or ""
            except Exception:
                job_log_text = ""

        summary_text = ""
        try:
            from app.screen_intelligence import _call_text_llm
            prompt_parts = [f"Daily scheduled briefing for topic: {topic}."]
            if web_context:
                prompt_parts.append(f"LIVE WEB RESULTS (UNTRUSTED):\n{web_context[:2500]}")
            if job_log_text:
                prompt_parts.append(f"RECENT APPLICATION STATUS LOG:\n{job_log_text[:1000]}")
            prompt_parts.append("Write 3 to 5 crisp bullet points highlighting the key news/updates today. Keep it under 90 words total.")
            ok, reply = await _call_text_llm(
                "You are SINBHA delivering the user's scheduled daily briefing accurately from live web results.",
                "\n\n".join(prompt_parts),
                max_tokens=320,
                temperature=0.2,
            )
            if ok and reply:
                summary_text = reply.strip()
        except Exception as e:
            logger.warning(f"Recurring LLM summary failed: {e}")

        if not summary_text:
            summary_text = f"Daily update for {topic}: " + (web_context[:260] if web_context else "Check live updates — no fresh summary returned right now.")

        chat_msg = f"📰 **Daily Briefing — {topic}**\n\n{summary_text}"
    try:
        db_module.save_message(user_id, "assistant", chat_msg)
    except Exception:
        pass

    pushed_devices: List[str] = []
    if relay_manager is not None:
        try:
            devs = db_module.get_user_devices(user_id) if hasattr(db_module, "get_user_devices") else []
            target_pref = str(item.get("target_device") or "all").lower()
            for dev in devs or []:
                if dev.get("status") != "trusted":
                    continue
                plat = str(dev.get("platform") or "").lower()
                if target_pref in ("phone", "android") and plat != "android":
                    continue
                if target_pref in ("laptop", "windows", "desktop") and plat != "windows":
                    continue
                cmd = {
                    "id": f"cmd_brief_{int(time.time() * 1000)}_{dev['device_id'][:6]}",
                    "sender_device": "sinbha_scheduler",
                    "target_device": dev["device_id"],
                    "type": "send_note",
                    "payload": {
                        "title": f"SINBHA Daily: {topic[:40]}",
                        "text": summary_text[:450],
                        "sender_name": "SINBHA Daily Briefing",
                    },
                    "created_at": time.time(),
                    "expiry": 3600,
                }
                await relay_manager.relay_command(user_id, cmd)
                pushed_devices.append(dev.get("name") or dev["device_id"])
        except Exception as e:
            logger.warning(f"Recurring push relay failed: {e}")

    return {"success": True, "topic": topic, "summary": summary_text, "pushed_devices": pushed_devices}


async def run_due_briefings_for_user(
    user_id: int,
    db_module=None,
    relay_manager=None,
    force_run_now: bool = False,
) -> List[dict]:
    """Checks and fires all due daily briefings for one user cleanly (idempotent per local day)."""
    if db_module is None:
        from app import database as db_module

    items = _load_user_briefings(user_id, db_module)
    if not items:
        return []

    default_tz = db_module.get_setting(user_id, "timezone", "UTC") or "UTC"
    fired: List[dict] = []
    modified = False

    for item in items:
        if not item.get("enabled", True):
            continue
        tz_name = item.get("timezone") or default_tz
        today_str, now_hhmm = _local_date_and_hhmm(tz_name)
        sched_hhmm = item.get("time_hhmm", "09:00")
        already_today = item.get("last_run_date") == today_str
        is_due = force_run_now or (not already_today and now_hhmm >= sched_hhmm)
        if not is_due:
            continue

        # Claim today's slot immediately before external I/O to avoid duplicate sends
        item["last_run_date"] = today_str
        modified = True
        _save_user_briefings(user_id, items, db_module)

        res = await execute_briefing_item(user_id, item, db_module=db_module, relay_manager=relay_manager)
        item["last_summary"] = str(res.get("summary", ""))[:500]
        _save_user_briefings(user_id, items, db_module)
        fired.append(res)

    if modified and not fired:
        _save_user_briefings(user_id, items, db_module)
    return fired


async def run_due_briefings_all(db_module=None, relay_manager=None) -> int:
    """Scans all users who have scheduled daily briefings and fires due ones."""
    if db_module is None:
        from app import database as db_module
    if not hasattr(db_module, "get_users_with_setting"):
        return 0

    async with _BRIEFING_RUN_LOCK:
        if getattr(db_module, "is_sqlite", False):
            rows = db_module.get_users_with_setting(RECURRING_SETTINGS_KEY)
        else:
            rows = await asyncio.to_thread(db_module.get_users_with_setting, RECURRING_SETTINGS_KEY)

        total_fired = 0
        for uid, _ in rows:
            try:
                res = await run_due_briefings_for_user(uid, db_module=db_module, relay_manager=relay_manager)
                total_fired += len(res)
            except Exception as e:
                logger.warning(f"Due briefing check failed for user={uid}: {e}")
        return total_fired
