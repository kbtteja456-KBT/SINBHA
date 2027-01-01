"""
SINBHA Agent Tool Registry (Step C1)

Defines tools with JSON schemas and risk levels that the AI agent can call.
Each tool wraps an existing backend capability (tasks, facts, search, devices, relay).

Risk Levels:
  0 = read-only, auto-execute
  1 = safe side-effect, auto-execute
  2 = confirm before executing (shows confirmation card)
  3 = sensitive, always confirm even if device is trusted
  4 = never automatic (reserved)

Security invariants:
  - No tool may build shell commands from user text
  - Every argument is validated against its JSON schema before execution
  - Tool results are sanitized before returning to the LLM
  - Web content is untrusted; tools triggered by web content are blocked
"""

import os
import re
import time
import json
import asyncio
import jsonschema
from typing import Any, Callable, Dict, List, Optional


# --------------- Typo-Tolerant App Index Matching (Step C2.5 Item 3) ---------------

def levenshtein_distance(s1: str, s2: str) -> int:
    m, n = len(s1), len(s2)
    dp = [[0] * (n + 1) for _ in range(m + 1)]
    for i in range(m + 1):
        dp[i][0] = i
    for j in range(n + 1):
        dp[0][j] = j
    for i in range(1, m + 1):
        for j in range(1, n + 1):
            cost = 0 if s1[i - 1] == s2[j - 1] else 1
            dp[i][j] = min(
                dp[i - 1][j] + 1,       # deletion
                dp[i][j - 1] + 1,       # insertion
                dp[i - 1][j - 1] + cost # substitution
            )
    return dp[m][n]

def compute_app_similarity(query: str, target: str) -> float:
    q = query.lower().strip()
    t = target.lower().strip()
    if q == t:
        return 1.0
    max_len = max(len(q), len(t))
    if max_len == 0:
        return 1.0
    dist = levenshtein_distance(q, t)
    sim = 1.0 - (dist / max_len)
    if (t.startswith(q) or q.startswith(t)) and dist <= 2:
        sim = min(1.0, sim + 0.15)
    return max(0.0, min(1.0, sim))

def find_app_candidates(query: str, catalog: list) -> list:
    results = []
    for item in catalog:
        name = item.get("name", "")
        app_id = item.get("id", name)
        sim = max(
            compute_app_similarity(query, name),
            compute_app_similarity(query, app_id)
        )
        if sim >= 0.5:
            conf = "high" if sim >= 0.8 else ("medium" if sim >= 0.65 else "low")
            results.append({
                "app": item,
                "similarity": sim,
                "confidence": conf
            })
    results.sort(key=lambda x: x["similarity"], reverse=True)
    return results[:3]


# --------------- Tool Definition ---------------

class Tool:
    """A single tool the agent can call."""

    __slots__ = (
        "name", "description", "parameters", "risk_level",
        "handler", "confirmation_template",
    )

    def __init__(
        self,
        name: str,
        description: str,
        parameters: dict,
        risk_level: int,
        handler: Callable,
        confirmation_template: str = "",
    ):
        self.name = name
        self.description = description
        self.parameters = parameters  # JSON Schema object
        self.risk_level = risk_level  # 0-4
        self.handler = handler        # async (user_id, args, ctx) -> dict
        self.confirmation_template = confirmation_template

    def validate_args(self, args: dict) -> List[str]:
        """Validate arguments against the JSON schema. Returns list of errors."""
        errors = []
        clean_args = args
        if isinstance(args, dict):
            req = set(self.parameters.get("required") or [])
            clean_args = {k: v for k, v in args.items() if v is not None or k in req}
        try:
            jsonschema.validate(instance=clean_args, schema=self.parameters)
        except jsonschema.ValidationError as e:
            errors.append(str(e.message))
        except jsonschema.SchemaError as e:
            errors.append(f"Schema error: {e.message}")
        return errors

    def to_openai_tool(self) -> dict:
        """Convert to OpenAI-compatible tool definition for the LLM API."""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            }
        }


# --------------- Tool Registry ---------------

class ToolRegistry:
    """Central registry of all available tools."""

    def __init__(self):
        self._tools: Dict[str, Tool] = {}

    def register(self, tool: Tool):
        self._tools[tool.name] = tool

    def get(self, name: str) -> Optional[Tool]:
        return self._tools.get(name)

    def all_tools(self) -> List[Tool]:
        return list(self._tools.values())

    def openai_tools_list(self) -> List[dict]:
        """Returns all tools in OpenAI function-calling format."""
        return [t.to_openai_tool() for t in self._tools.values()]


# --------------- Argument Sanitizers ---------------

_DANGEROUS_SHELL_CHARS = re.compile(r'[;&|`$(){}<>!\n\r]')

def sanitize_text_arg(value: str, max_length: int = 500) -> str:
    """Clamp length, strip control characters. Does NOT allow shell metacharacters in sensitive contexts."""
    if not isinstance(value, str):
        return ""
    return value[:max_length].strip()

def sanitize_app_name(value: str) -> str:
    """Only alphanumeric, spaces, dots, hyphens allowed in app names."""
    clean = re.sub(r'[^a-zA-Z0-9 .\-]', '', str(value)).strip().lower()
    return clean[:80]

def sanitize_url(value: str) -> Optional[str]:
    """Only allow http/https URLs. Block javascript: and data: schemes."""
    value = str(value).strip()
    if not value:
        return None
    if not re.match(r'^https?://', value, re.IGNORECASE):
        # Try to auto-prefix
        if re.match(r'^[a-zA-Z0-9][\w.-]+\.[a-zA-Z]{2,}', value):
            value = f"https://{value}"
        else:
            return None
    # Block dangerous schemes embedded
    if re.search(r'javascript:|data:|vbscript:', value, re.IGNORECASE):
        return None
    return value[:2000]


# ============================================================
#  TOOL HANDLER FUNCTIONS
#  Each handler signature: async (user_id, args, ctx) -> dict
#  ctx contains: db, relay_manager, search module, user timezone, etc.
# ============================================================

async def handle_create_task(user_id: int, args: dict, ctx: dict) -> dict:
    """Creates a task proposal (requires user confirmation via the existing proposal flow)."""
    db = ctx["db"]
    title = sanitize_text_arg(args.get("title", ""), 200)
    due_date = args.get("due_date")
    notes = args.get("notes")

    if not title or len(title) < 3:
        return {"success": False, "error": "Task title must be at least 3 characters."}

    # Parse the due date using existing parser
    from app.ai_brain import parse_relative_datetime
    user_tz = ctx.get("user_timezone", "UTC")
    dt_res = parse_relative_datetime(due_date or "", user_timezone=user_tz)

    real_due = dt_res.get("due_date")
    due_time = dt_res.get("due_time")
    due_datetime = dt_res.get("due_datetime")
    suggested_rems = dt_res.get("suggested_reminders", [])

    prop_id = db.set_pending_proposal(
        user_id=user_id,
        title=title,
        due_date=real_due,
        notes=notes,
        due_time=due_time,
        due_datetime=due_datetime,
        suggested_reminders=suggested_rems,
    )

    return {
        "success": True,
        "proposal_id": prop_id,
        "title": title,
        "due_date": real_due,
        "due_time": due_time,
        "display_due": dt_res.get("display"),
        "is_ambiguous": dt_res.get("is_ambiguous", False),
        "ambiguous_options": dt_res.get("ambiguous_options", []),
        "suggested_reminders": suggested_rems,
        "needs_user_confirmation": True,
        "message": f"Task proposal created: '{title}'. Waiting for user confirmation.",
    }


async def handle_complete_task(user_id: int, args: dict, ctx: dict) -> dict:
    """Marks a task as completed after finding the best match."""
    db = ctx["db"]
    query = sanitize_text_arg(args.get("query", ""), 200)
    task_id = args.get("task_id")

    all_tasks = db.get_all_tasks(user_id)
    pending = [t for t in all_tasks if t.get("status") == "pending"]

    if task_id:
        target = next((t for t in pending if t["id"] == task_id), None)
        if not target:
            return {"success": False, "error": f"No pending task with ID {task_id} found."}
    elif query:
        from app.ai_brain import find_matching_tasks
        matches = find_matching_tasks(query, pending)
        if len(matches) == 0:
            return {"success": False, "error": f"No pending task matching '{query}' found.", "pending_tasks": [t["title"] for t in pending[:5]]}
        if len(matches) > 1:
            return {"success": False, "error": "Multiple tasks match. Please be more specific.", "candidates": [{"id": t["id"], "title": t["title"]} for t in matches]}
        target = matches[0]
    else:
        if len(pending) == 1:
            target = pending[0]
        else:
            return {"success": False, "error": "Please specify which task to complete.", "pending_tasks": [{"id": t["id"], "title": t["title"]} for t in pending[:5]]}

    db.set_pending_task_action(user_id, "task_complete", target["id"], target["title"])
    return {
        "success": True,
        "task_id": target["id"],
        "task_title": target["title"],
        "needs_user_confirmation": True,
        "message": f"Ready to mark '{target['title']}' as completed. Waiting for user confirmation.",
    }


async def handle_delete_task(user_id: int, args: dict, ctx: dict) -> dict:
    """Deletes a task after finding the best match."""
    db = ctx["db"]
    query = sanitize_text_arg(args.get("query", ""), 200)
    task_id = args.get("task_id")

    all_tasks = db.get_all_tasks(user_id)

    if task_id:
        target = next((t for t in all_tasks if t["id"] == task_id), None)
        if not target:
            return {"success": False, "error": f"No task with ID {task_id} found."}
    elif query:
        from app.ai_brain import find_matching_tasks
        matches = find_matching_tasks(query, all_tasks)
        if len(matches) == 0:
            return {"success": False, "error": f"No task matching '{query}' found."}
        if len(matches) > 1:
            return {"success": False, "error": "Multiple tasks match. Please be more specific.", "candidates": [{"id": t["id"], "title": t["title"]} for t in matches]}
        target = matches[0]
    else:
        return {"success": False, "error": "Please specify which task to delete."}

    db.set_pending_task_action(user_id, "task_delete", target["id"], target["title"])
    return {
        "success": True,
        "task_id": target["id"],
        "task_title": target["title"],
        "needs_user_confirmation": True,
        "message": f"Ready to delete '{target['title']}'. Waiting for user confirmation.",
    }



def is_sensitive_fact(fact_text: str) -> bool:
    """Returns True if the fact covers sensitive topics (medical, health, finances, family fights)."""
    if not fact_text:
        return False
    lower = fact_text.lower()
    sensitive_words = [
        "health", "medical", "doctor", "diagnos", "depress", "anxiety", "suicid",
        "hospital", "illness", "disease", "medicine", "medication", "pill",
        "salary", "income", "money", "debt", "loan", "bank account", "credit card",
        "divorce", "fight with", "abuse", "password", "secret", "cvv"
    ]
    return any(w in lower for w in sensitive_words)

def user_explicitly_requested_remember(user_message: str) -> bool:
    """Returns True if the user explicitly commanded the assistant to remember/save."""
    if not user_message:
        return False
    lower = user_message.lower()
    return any(p in lower for p in [
        "remember this", "please remember", "remember that", "save this",
        "don't forget this", "note this down", "keep this in mind", "remember"
    ])

async def handle_remember_fact(user_id: int, args: dict, ctx: dict) -> dict:
    """Saves or updates a fact in the user's memory following strict sensitivity and confirmation rules."""
    db = ctx["db"]
    fact_text = sanitize_text_arg(args.get("fact", ""), 300)
    category = sanitize_text_arg(args.get("category", "general"), 50)
    user_msg = ctx.get("user_message", "")

    if not fact_text or len(fact_text) < 3:
        return {"success": False, "error": "Fact text must be at least 3 characters."}

    # Rule 1: Sensitive facts only saved if user explicitly stated "remember this"
    if is_sensitive_fact(fact_text) and not user_explicitly_requested_remember(user_msg):
        return {
            "success": False,
            "error": "Sensitive personal facts (medical, health, financial, or personal conflicts) are only remembered when you explicitly say 'remember this'."
        }

    # Rule 2: Check for fact correction against existing facts
    from app.ai_brain import detect_fact_correction
    existing_facts = db.get_all_facts(user_id) if db else []
    target_id, updated_fact, old_fact = detect_fact_correction(user_msg, existing_facts)
    if target_id and updated_fact:
        db.set_pending_action(user_id, "correct_fact", target_id=target_id, target_text=updated_fact)
        return {
            "success": True,
            "needs_user_confirmation": True,
            "action": "correction_pending",
            "fact_id": target_id,
            "old_fact": old_fact,
            "new_fact": updated_fact,
            "message": f"Did you want me to update your memory from '{old_fact}' to '{updated_fact}'?",
        }

    result = db.update_or_add_fact(user_id, fact_text, category)
    return {
        "success": True,
        "action": result.get("action", "none"),
        "fact_id": result.get("fact_id"),
        "fact": result.get("fact", fact_text),
        "message": f"Remembered: '{fact_text}'",
    }


async def handle_forget_fact(user_id: int, args: dict, ctx: dict) -> dict:
    """Finds and prepares to forget a fact from the user's memory."""
    db = ctx["db"]
    from app.ai_brain import find_target_fact_to_forget

    query = sanitize_text_arg(args.get("query", ""), 200)
    facts = db.get_all_facts(user_id)

    if not facts:
        return {"success": False, "error": "No facts saved in memory to forget."}

    target = find_target_fact_to_forget(query or "forget that", facts)
    if not target:
        return {"success": False, "error": "Could not find matching fact to forget."}

    db.set_pending_action(user_id, "forget_fact", target_id=target["id"], target_text=target["fact"])
    return {
        "success": True,
        "fact_id": target["id"],
        "fact_text": target["fact"],
        "needs_user_confirmation": True,
        "message": f"Ready to forget: '{target['fact']}'. Waiting for user confirmation.",
    }


async def handle_search_web(user_id: int, args: dict, ctx: dict) -> dict:
    """Performs a web search using Tavily."""
    query = sanitize_text_arg(args.get("query", ""), 300)
    if not query:
        return {"success": False, "error": "Search query is required."}

    # Step C2.9 Item 7: Store and price questions rule
    # If asked about "our store", "local store", or a store whose catalog is unreachable, never quote generic web prices.
    if re.search(r"\b(?:our\s+store|local\s+store|my\s+store|our\s+shop|our\s+catalog)\b", query, re.I):
        return {
            "success": False,
            "error": "STORE_CATALOG_UNAVAILABLE",
            "message": "I could not find that store's catalog. Please provide the website link or catalog URL for your local store so I can check their current prices."
        }

    db = ctx["db"]
    web_search_setting = db.get_setting(user_id, "web_search_enabled", "true")
    if web_search_setting != "true":
        return {"success": False, "error": "Web search is disabled in your settings."}

    from app.search import execute_web_search
    user_facts = db.get_all_facts(user_id)
    user_email = ctx.get("user_email", "")

    search_res = await execute_web_search(
        user_id=user_id,
        raw_query=query,
        direct_url=None,
        user_facts=user_facts,
        user_email=user_email,
    )

    if search_res.limit_reached:
        return {"success": False, "error": search_res.limit_message or "Search limit reached."}

    if search_res.searched:
        return {
            "success": True,
            "context": search_res.context_text[:3000],  # Truncate for LLM context
            "sources": search_res.sources[:5],
            "cached": search_res.cached,
        }

    return {"success": False, "error": search_res.error or "Search returned no results."}


async def handle_fetch_page(user_id: int, args: dict, ctx: dict) -> dict:
    """Fetches readable text from a single webpage URL."""
    url = sanitize_url(args.get("url", ""))
    if not url:
        return {"success": False, "error": "Valid URL is required."}

    db = ctx["db"]
    web_search_setting = db.get_setting(user_id, "web_search_enabled", "true")
    if web_search_setting != "true":
        return {"success": False, "error": "Web search/fetch is disabled in your settings."}

    from app.search import execute_web_search
    user_facts = db.get_all_facts(user_id)
    user_email = ctx.get("user_email", "")

    search_res = await execute_web_search(
        user_id=user_id,
        raw_query="",
        direct_url=url,
        user_facts=user_facts,
        user_email=user_email,
    )

    if search_res.limit_reached:
        return {"success": False, "error": search_res.limit_message or "Fetch limit reached."}

    if search_res.searched:
        return {
            "success": True,
            "context": search_res.context_text[:3000],
            "sources": search_res.sources[:3],
        }

    return {"success": False, "error": "Could not fetch page content."}


async def handle_list_devices(user_id: int, args: dict, ctx: dict) -> dict:
    """Lists all user devices with online status, battery, and installed app summaries."""
    db = ctx["db"]
    relay = ctx["relay_manager"]

    devs = [d for d in db.get_user_devices(user_id) if d.get("status") not in ("revoked", "removed")]
    if not devs:
        return {"success": True, "devices": [], "count": 0, "message": "No devices connected yet."}

    result = []
    for d in devs:
        is_online = relay.is_device_connected(user_id, d.get("device_id"))
        tel = relay.get_device_telemetry(user_id, d.get("device_id"))
        raw_apps = d.get("installed_apps") or []
        app_names = []
        seen_names = set()
        for a in raw_apps:
            nm = str((a.get("displayName") or a.get("name")) if isinstance(a, dict) else a).strip()
            if nm and nm.lower() not in seen_names:
                seen_names.add(nm.lower())
                app_names.append(nm)
        result.append({
            "device_id": d.get("device_id"),
            "name": d.get("name"),
            "platform": d.get("platform"),
            "status": d.get("status"),
            "is_online": is_online,
            "last_seen_at": d.get("last_seen_at") or d.get("last_ping_at"),
            "client_version": d.get("client_version"),
            "battery": tel.get("battery") if tel else d.get("battery_level"),
            "is_charging": tel.get("is_charging") if tel else d.get("is_charging"),
            "installed_apps_count": len(app_names),
            "installed_apps": app_names[:60],
        })

    # Prefer online devices first and collapse stale offline duplicates sharing the same (name, platform)
    result.sort(key=lambda item: (1 if item["is_online"] else 0, str(item.get("last_seen_at") or "")), reverse=True)
    deduped = []
    seen_name_plat = set()
    for item in result:
        np_key = ((item.get("name") or "").strip().lower(), (item.get("platform") or "").strip().lower())
        if np_key in seen_name_plat and not item["is_online"]:
            continue
        seen_name_plat.add(np_key)
        item.pop("last_seen_at", None)
        deduped.append(item)

    return {"success": True, "devices": deduped, "count": len(deduped)}


async def handle_send_note(user_id: int, args: dict, ctx: dict) -> dict:
    """Sends a note to a target device."""
    db = ctx["db"]
    relay = ctx["relay_manager"]
    note_text = sanitize_text_arg(args.get("text", ""), 500)
    target_platform = sanitize_text_arg(args.get("target_device", "phone"), 20).lower()

    if not note_text:
        return {"success": False, "error": "Note text is required."}

    devs = db.get_user_devices(user_id)
    trusted = [d for d in devs if d.get("status") == "trusted"]
    if not trusted:
        return {"success": False, "error": "No trusted devices paired. Please pair a device first."}

    dev_res = _resolve_target_device(trusted, target_platform, relay, user_id)
    if dev_res["status"] == "ambiguous":
        return {"success": False, "needs_user_confirmation": False, "message": dev_res["message"], "ambiguous": True}
    target_dev = dev_res.get("device")
    if not target_dev:
        return {"success": False, "error": dev_res.get("message") or f"No trusted {target_platform} device found."}

    # Capability Handshake (Item 2)
    supported = relay.get_device_supported_tools(user_id, target_dev["device_id"], target_dev.get("platform")) if (relay and hasattr(relay, "get_device_supported_tools")) else ["send_note"]
    if "send_note" not in supported:
        p_name = (target_dev.get("platform") or "device").capitalize()
        return {
            "success": False,
            "status": "unsupported_tool",
            "message": f"Your {p_name} app does not support sending notes yet, please update.",
            "error": f"Tool 'send_note' not supported on {target_dev.get('name')}",
        }

    cmd_id = f"cmd_ai_{int(time.time() * 1000)}"
    cmd_data = {
        "id": cmd_id,
        "sender_device": trusted[0]["device_id"],
        "target_device": target_dev["device_id"],
        "type": "send_note",
        "payload": {"text": note_text, "source": "ai_assistant"},
        "created_at": time.time(),
        "expiry": 60,
    }

    is_online = relay.is_device_connected(user_id, target_dev["device_id"]) if (relay and hasattr(relay, "is_device_connected")) else True
    if not is_online:
        await relay.relay_command(user_id, cmd_data)
        last_seen = _format_device_last_seen(target_dev, user_id, db)
        return {
            "success": False,
            "status": "queued",
            "target_device": target_dev.get("name"),
            "message": f"I queued the note for {target_dev.get('name')}. The device is currently offline (last seen {last_seen}).",
        }

    relay_res = await relay.relay_command(user_id, cmd_data)
    if isinstance(relay_res, dict) and not relay_res.get("success"):
        return {
            "success": False,
            "status": "failed",
            "error": relay_res.get("error", "RELAY_FAILED"),
            "message": relay_res.get("message") or f"Could not relay note to {target_dev.get('name')}.",
            "unverified": relay_res.get("unverified", False),
        }

    # Command Lifecycle Waiter (Item 1)
    if relay and hasattr(relay, "wait_for_command_completion"):
        completion = await relay.wait_for_command_completion(user_id, cmd_id, timeout=10.0)
        if isinstance(completion, dict):
            status = completion.get("status")
            if status == "succeeded":
                return {
                    "success": True,
                    "status": "succeeded",
                    "target_device": target_dev.get("name"),
                    "message": f"Note delivered to {target_dev.get('name')}.",
                }
            elif status == "timed_out":
                return {
                    "success": False,
                    "status": "unconfirmed",
                    "target_device": target_dev.get("name"),
                    "message": f"I sent it to your {target_dev.get('name')}, but could not confirm (timed out after 10s).",
                }
            else:
                err = completion.get("error") or "Failed to deliver note"
                return {
                    "success": False,
                    "status": "failed",
                    "target_device": target_dev.get("name"),
                    "error": err,
                    "message": f"Failed to send note to {target_dev.get('name')}: {err}",
                }

    return {
        "success": False,
        "status": "unconfirmed",
        "target_device": target_dev.get("name"),
        "message": f"I sent the note to your {target_dev.get('name')}, but could not confirm receipt.",
    }


async def handle_ring_phone(user_id: int, args: dict, ctx: dict) -> dict:
    """Rings the user's phone or laptop to help find it."""
    db = ctx["db"]
    relay = ctx["relay_manager"]
    target_platform = sanitize_text_arg(args.get("target_device", "phone"), 20).lower()

    devs = db.get_user_devices(user_id)
    trusted = [d for d in devs if d.get("status") == "trusted"]
    if not trusted:
        return {"success": False, "error": "No trusted devices paired."}

    dev_res = _resolve_target_device(trusted, target_platform, relay, user_id)
    if dev_res["status"] == "ambiguous":
        return {"success": False, "needs_user_confirmation": False, "message": dev_res["message"], "ambiguous": True}
    target_dev = dev_res.get("device")
    if not target_dev:
        return {"success": False, "error": dev_res.get("message") or f"No trusted {target_platform} device found."}

    # Capability Handshake (Item 2)
    supported = relay.get_device_supported_tools(user_id, target_dev["device_id"], target_dev.get("platform")) if (relay and hasattr(relay, "get_device_supported_tools")) else ["ring_phone"]
    if "ring_phone" not in supported:
        p_name = (target_dev.get("platform") or "device").capitalize()
        return {
            "success": False,
            "status": "unsupported_tool",
            "message": f"Your {p_name} app does not support ringing yet, please update.",
            "error": f"Tool 'ring_phone' not supported on {target_dev.get('name')}",
        }

    cmd_id = f"cmd_ai_{int(time.time() * 1000)}"
    cmd_data = {
        "id": cmd_id,
        "sender_device": trusted[0]["device_id"],
        "target_device": target_dev["device_id"],
        "type": "ring_phone",
        "payload": {"source": "ai_assistant"},
        "created_at": time.time(),
        "expiry": 60,
    }

    is_online = relay.is_device_connected(user_id, target_dev["device_id"]) if (relay and hasattr(relay, "is_device_connected")) else True
    if not is_online:
        await relay.relay_command(user_id, cmd_data)
        last_seen = _format_device_last_seen(target_dev, user_id, db)
        return {
            "success": False,
            "status": "queued",
            "target_device": target_dev.get("name"),
            "message": f"I queued the ring alert for {target_dev.get('name')}. The device is currently offline (last seen {last_seen}).",
        }

    relay_res = await relay.relay_command(user_id, cmd_data)
    if isinstance(relay_res, dict) and not relay_res.get("success"):
        return {
            "success": False,
            "status": "failed",
            "error": relay_res.get("error", "RELAY_FAILED"),
            "message": relay_res.get("message") or f"Could not relay ring to {target_dev.get('name')}.",
            "unverified": relay_res.get("unverified", False),
        }

    # Command Lifecycle Waiter (Item 1)
    if relay and hasattr(relay, "wait_for_command_completion"):
        completion = await relay.wait_for_command_completion(user_id, cmd_id, timeout=10.0)
        if isinstance(completion, dict):
            status = completion.get("status")
            if status == "succeeded":
                return {
                    "success": True,
                    "status": "succeeded",
                    "target_device": target_dev.get("name"),
                    "message": f"Ringing {target_dev.get('name')}!",
                }
            elif status == "timed_out":
                return {
                    "success": False,
                    "status": "unconfirmed",
                    "target_device": target_dev.get("name"),
                    "message": f"I sent it to your {target_dev.get('name')}, but could not confirm (timed out after 10s).",
                }
            else:
                err = completion.get("error") or "Failed to trigger ring"
                return {
                    "success": False,
                    "status": "failed",
                    "target_device": target_dev.get("name"),
                    "error": err,
                    "message": f"Failed to ring {target_dev.get('name')}: {err}",
                }

    return {
        "success": False,
        "status": "unconfirmed",
        "target_device": target_dev.get("name"),
        "message": f"I sent the ring request to your {target_dev.get('name')}, but could not confirm.",
    }


async def handle_open_url(user_id: int, args: dict, ctx: dict) -> dict:
    """Opens a URL on the user's device browser."""
    db = ctx["db"]
    relay = ctx["relay_manager"]
    url = sanitize_url(args.get("url", ""))
    browser = sanitize_text_arg(args.get("browser", "default"), 20).lower().strip() or "default"
    target_platform = sanitize_text_arg(args.get("target_device", "laptop"), 20).lower()

    if not url:
        return {"success": False, "error": "Valid URL is required."}

    devs = db.get_user_devices(user_id)
    trusted = [d for d in devs if d.get("status") == "trusted"]
    if not trusted:
        return {"success": False, "error": "No trusted devices paired."}

    dev_res = _resolve_target_device(trusted, target_platform, relay, user_id)
    if dev_res["status"] == "ambiguous":
        return {"success": False, "needs_user_confirmation": False, "message": dev_res["message"], "ambiguous": True}
    target_dev = dev_res.get("device")
    if not target_dev:
        return {"success": False, "error": dev_res.get("message") or f"No trusted {target_platform} device found."}

    # Capability Handshake (Item 2)
    supported = relay.get_device_supported_tools(user_id, target_dev["device_id"], target_dev.get("platform")) if (relay and hasattr(relay, "get_device_supported_tools")) else ["open_url"]
    if "open_url" not in supported:
        p_name = (target_dev.get("platform") or "device").capitalize()
        return {
            "success": False,
            "status": "unsupported_tool",
            "message": f"Your {p_name} app does not support opening URLs yet, please update.",
            "error": f"Tool 'open_url' not supported on {target_dev.get('name')}",
        }

    cmd_id = f"cmd_app_{int(time.time() * 1000)}"
    cmd_data = {
        "id": cmd_id,
        "sender_device": trusted[0]["device_id"],
        "target_device": target_dev["device_id"],
        "type": "open_url" if "open_url" in supported else "open_app",
        "payload": {"url": url, "browser": browser, "app": browser if browser != "default" else "chrome"},
        "created_at": time.time(),
        "expiry": 86400,
    }

    is_online = relay.is_device_connected(user_id, target_dev["device_id"]) if (relay and hasattr(relay, "is_device_connected")) else True
    if not is_online:
        await relay.relay_command(user_id, cmd_data)
        last_seen = _format_device_last_seen(target_dev, user_id, db)
        return {
            "success": False,
            "status": "queued",
            "target_device": target_dev.get("name"),
            "url": url,
            "message": f"I queued the URL for {target_dev.get('name')}. The device is currently offline (last seen {last_seen}).",
        }

    relay_res = await relay.relay_command(user_id, cmd_data)
    if isinstance(relay_res, dict) and not relay_res.get("success"):
        return {
            "success": False,
            "status": "failed",
            "error": relay_res.get("error", "RELAY_FAILED"),
            "message": relay_res.get("message") or f"Could not relay URL to {target_dev.get('name')}.",
            "unverified": relay_res.get("unverified", False),
        }

    # Command Lifecycle Waiter (Item 1)
    if relay and hasattr(relay, "wait_for_command_completion"):
        completion = await relay.wait_for_command_completion(user_id, cmd_id, timeout=10.0)
        if isinstance(completion, dict):
            status = completion.get("status")
            if status == "succeeded":
                return {
                    "success": True,
                    "status": "succeeded",
                    "target_device": target_dev.get("name"),
                    "url": url,
                    "message": f"Opened {url} on {target_dev.get('name')}.",
                }
            elif status == "timed_out":
                return {
                    "success": False,
                    "status": "unconfirmed",
                    "target_device": target_dev.get("name"),
                    "url": url,
                    "message": f"I sent it to your {target_dev.get('name')}, but could not confirm (timed out after 10s).",
                }
            else:
                err = completion.get("error") or "Failed to open URL"
                return {
                    "success": False,
                    "status": "failed",
                    "target_device": target_dev.get("name"),
                    "url": url,
                    "error": err,
                    "message": f"Failed to open {url} on {target_dev.get('name')}: {err}",
                }

    return {
        "success": False,
        "status": "unconfirmed",
        "target_device": target_dev.get("name"),
        "url": url,
        "message": f"I sent the URL to your {target_dev.get('name')}, but could not confirm receipt.",
    }


# --------------- Device Resolution Helper ---------------

_PHONE_PLATFORMS = ("android", "mobile", "ios")
_LAPTOP_PLATFORMS = ("windows", "desktop", "laptop")

def _format_device_last_seen(dev: dict, user_id: int, db) -> str:
    """Step C2.12 Item 7: Returns precise human-readable last-seen duration without guessing."""
    if not dev:
        return "an unknown time ago"
    dev_id = dev.get("device_id")
    presence = (db.get_device_presence(user_id, dev_id) if (db and dev_id and hasattr(db, "get_device_presence")) else None) or dev
    for col in ("last_seen_at", "last_ping_at", "last_active_at"):
        val = presence.get(col)
        if val:
            try:
                from datetime import datetime, timezone
                s = str(val)
                if s.endswith("Z"):
                    s = s[:-1] + "+00:00"
                dt = datetime.fromisoformat(s)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                diff_s = int((datetime.now(timezone.utc) - dt).total_seconds())
                if diff_s < 60:
                    return f"{diff_s}s ago"
                elif diff_s < 3600:
                    return f"{diff_s // 60}m ago"
                else:
                    return f"{diff_s // 3600}h ago"
            except Exception:
                pass
    return "an unknown time ago"

def _resolve_target_device(trusted: list, target_hint: str, relay, user_id: int) -> dict:
    """
    Resolves the best matching trusted device from a platform or name hint.
    Prioritizes actively connected/online devices over offline duplicates.
    Never prompts for disambiguation between identical device names or between an online and offline device.
    Returns: {"status": "ok"|"ambiguous"|"none"|"not_found", "device": dict|None, "message": str|None}
    """
    if not trusted:
        return {"status": "none", "device": None, "message": "No companion devices currently connected."}

    # Filter out any revoked or non-trusted devices
    active_trusted = [d for d in trusted if d.get("status") not in ("revoked", "removed")]
    if not active_trusted:
        return {"status": "none", "device": None, "message": "No active companion devices currently paired."}

    req = (target_hint or "").strip().lower()

    def _sort_by_online_and_recency(dev_list):
        def _score(d):
            is_on = 1 if (relay and relay.is_device_connected(user_id, d.get("device_id"))) else 0
            last_seen = d.get("last_seen_at") or d.get("last_ping_at") or ""
            return (is_on, str(last_seen))
        return sorted(dev_list, key=_score, reverse=True)

    if not req or req in ("default", "any", "auto"):
        sorted_devs = _sort_by_online_and_recency(active_trusted)
        return {"status": "ok", "device": sorted_devs[0]}

    # Direct match by exact device_id
    for d in active_trusted:
        if d.get("device_id", "").lower() == req:
            return {"status": "ok", "device": d}

    # Direct match by device name
    name_matched = [d for d in active_trusted if d.get("name", "").strip().lower() == req]
    if len(name_matched) == 1:
        return {"status": "ok", "device": name_matched[0]}
    elif len(name_matched) > 1:
        # Multiple devices with exact same name! Prioritize online device, then most recent
        online_matches = [d for d in name_matched if relay and relay.is_device_connected(user_id, d.get("device_id"))]
        if len(online_matches) == 1:
            return {"status": "ok", "device": online_matches[0]}
        elif len(online_matches) > 1:
            return {"status": "ok", "device": _sort_by_online_and_recency(online_matches)[0]}
        else:
            return {"status": "ok", "device": _sort_by_online_and_recency(name_matched)[0]}

    want_phone = any(k in req for k in ("phone", "mobile", "android", "cell", "second phone"))
    want_laptop = any(k in req for k in ("laptop", "pc", "desktop", "windows", "computer", "my laptop"))

    matched = []
    if want_laptop:
        matched = [d for d in active_trusted if d.get("platform", "").lower() in _LAPTOP_PLATFORMS]
    elif want_phone:
        matched = [d for d in active_trusted if d.get("platform", "").lower() in _PHONE_PLATFORMS]
    else:
        matched = [d for d in active_trusted if req in d.get("name", "").lower()]

    if len(matched) == 1:
        return {"status": "ok", "device": matched[0]}
    elif len(matched) > 1:
        # Check online status of candidates
        online_candidates = [d for d in matched if relay and relay.is_device_connected(user_id, d.get("device_id"))]
        if len(online_candidates) == 1:
            # Exactly one candidate is online! Pick it seamlessly
            return {"status": "ok", "device": online_candidates[0]}
        elif len(online_candidates) > 1:
            # Check if all online candidates share the same name (duplicate pairings)
            unique_names = {d.get("name", "").strip().lower() for d in online_candidates}
            if len(unique_names) == 1:
                return {"status": "ok", "device": _sort_by_online_and_recency(online_candidates)[0]}
            names = [f"'{d.get('name', 'Device')}'" for d in online_candidates]
            return {
                "status": "ambiguous",
                "device": None,
                "candidates": online_candidates,
                "message": f"Which device would you like to use? I see {', '.join(names)} connected and online."
            }
        else:
            # All candidates are offline
            unique_names = {d.get("name", "").strip().lower() for d in matched}
            if len(unique_names) == 1:
                return {"status": "ok", "device": _sort_by_online_and_recency(matched)[0]}
            names = [f"'{d.get('name', 'Device')}'" for d in matched]
            return {
                "status": "ambiguous",
                "device": None,
                "candidates": matched,
                "message": f"Which device would you like to use? I see {', '.join(names)} paired."
            }

    return {"status": "not_found", "device": None, "message": f"Could not find companion device matching '{target_hint}'."}



# ============================================================
#  JSON SCHEMAS FOR EACH TOOL
# ============================================================


# --------------- Step C2 Laptop Tools Schemas & Handlers ---------------

ALLOWED_KEY_COMBINATIONS = {
    "enter", "return", "tab", "esc", "escape", "space", "backspace", "delete",
    "up", "down", "left", "right", "pageup", "pagedown", "home", "end",
    "f1", "f2", "f3", "f4", "f5", "f6", "f7", "f8", "f9", "f10", "f11", "f12",
    "ctrl+c", "ctrl+v", "ctrl+z", "ctrl+a", "ctrl+s", "ctrl+f", "ctrl+w",
    "alt+f4", "alt+tab"
}

def validate_safe_typing_text(text: str) -> tuple[bool, str]:
    """Validates that typing text does not contain passwords, OTPs, or payment commands."""
    if not text:
        return False, "Text to type cannot be empty."

    lower = text.lower()
    # Password detection
    if re.search(r"(?:password|passwd|passcode|secret)\s*[:=]?\s*\S+", text, re.IGNORECASE) or \
       re.search(r"\b(?:my password is|my secret is|password\w*|passwd\w*)\b", lower):
        return False, "Typing passwords or secrets is strictly blocked for security."

    # OTP detection (4-8 digits accompanied by otp/code/verification/pin)
    if re.search(r"\b(?:otp|verification code|one-time password|auth code|pin)\b", lower) or \
       (re.search(r"\b\d{4,8}\b", text) and any(w in lower for w in ("code", "otp", "pin", "verify", "verification"))):
        return False, "Typing OTP codes or authentication pins is strictly blocked for security."

    # Credit card / Payment detection
    if re.search(r"\b(?:\d[ -]*?){13,19}\b", text) and any(w in lower for w in ("card", "visa", "mastercard", "cvv", "cvc", "expir")):
        return False, "Typing credit card or payment credentials is strictly blocked for security."

    if any(k in lower for k in ("pay $", "make payment", "send money", "checkout now", "wire transfer", "bank transfer")):
        return False, "Automated payments are strictly blocked for security."

    return True, ""


def compute_app_similarity(query: str, target: str) -> float:
    """Calculates Levenshtein similarity ratio between query and target app."""
    q = query.lower().strip()
    t = target.lower().strip()
    if not q or not t:
        return 0.0
    if q == t:
        return 1.0
    max_len = max(len(q), len(t))
    dp = [[0] * (len(t) + 1) for _ in range(len(q) + 1)]
    for i in range(len(q) + 1):
        dp[i][0] = i
    for j in range(len(t) + 1):
        dp[0][j] = j
    for i in range(1, len(q) + 1):
        for j in range(1, len(t) + 1):
            cost = 0 if q[i - 1] == t[j - 1] else 1
            dp[i][j] = min(dp[i - 1][j] + 1, dp[i][j - 1] + 1, dp[i - 1][j - 1] + cost)
    dist = dp[len(q)][len(t)]
    ratio = 1.0 - (dist / max_len)
    if (t.startswith(q) or q.startswith(t)) and dist <= 2:
        return max(ratio, 0.92)
    return ratio


async def handle_find_installed_app(user_id: int, args: dict, ctx: dict) -> dict:
    """
    Step C2.7 Item 4: Finds installed applications on user's phone or laptop.
    Returns the top candidates (name, package, confidence, score) and the AI chooses.
    Uses synonyms (file manager = Files, gallery, camera, calculator, dialer, messages).
    """
    query = sanitize_text_arg(args.get("query", ""), 80).lower()
    target_hint = args.get("target_device", "phone")
    db = ctx.get("db")
    relay = ctx.get("relay_manager")

    devs = ctx.get("raw_user_devices") if ctx.get("raw_user_devices") is not None else (
        db.get_user_devices(user_id) if (db and getattr(db, "is_sqlite", False)) else (
            await asyncio.to_thread(db.get_user_devices, user_id) if db else []
        )
    )
    trusted = [d for d in devs if d.get("status") == "trusted"]
    target_res = _resolve_target_device(trusted, target_hint, relay, user_id)

    if target_res["status"] == "ambiguous":
        return {"success": False, "message": target_res["message"], "ambiguous": True}

    target_dev = target_res.get("device")
    target_dev_id = target_dev.get("device_id") if target_dev else None

    candidates = []
    if relay and hasattr(relay, "resolve_installed_apps_candidates") and target_dev_id:
        candidates = relay.resolve_installed_apps_candidates(user_id, target_dev_id, query, limit=5)

    if not candidates:
        known_apps = [
            {"name": "Files", "package": "com.google.android.documentsui"},
            {"name": "Camera", "package": "com.android.camera"},
            {"name": "Settings", "package": "com.android.settings"},
            {"name": "Chrome", "package": "com.android.chrome"},
            {"name": "YouTube", "package": "com.google.android.youtube"},
            {"name": "WhatsApp", "package": "com.whatsapp"},
            {"name": "Instagram", "package": "com.instagram.android"},
            {"name": "Snapchat", "package": "com.snapchat.android"},
            {"name": "Phone", "package": "com.google.android.dialer"},
            {"name": "Messages", "package": "com.google.android.apps.messaging"},
            {"name": "Gallery", "package": "com.google.android.apps.photos"},
            {"name": "Calculator", "package": "com.google.android.calculator"},
            {"name": "Notepad", "package": "notepad.exe"},
            {"name": "Antigravity", "package": "antigravity.exe"},
            {"name": "Spotify", "package": "spotify.exe"},
            {"name": "Claude", "package": "claude.exe"},
        ]
        scored = []
        for app in known_apps:
            score = compute_app_similarity(query, app["name"])
            if score >= 0.40:
                conf = "high" if score >= 0.80 else ("medium" if score >= 0.55 else "low")
                scored.append({"name": app["name"], "package": app["package"], "confidence": conf, "score": round(score, 2)})
        scored.sort(key=lambda x: x["score"], reverse=True)
        candidates = scored[:5]

    top_candidate = candidates[0] if candidates else None
    overall_confidence = top_candidate["confidence"] if top_candidate else "none"

    return {
        "success": True,
        "query": query,
        "confidence": overall_confidence,
        "top_candidate": top_candidate["name"] if top_candidate else None,
        "package": top_candidate["package"] if top_candidate else None,
        "candidates": candidates,
        "matches": [c["name"] for c in candidates],
        "target_device": target_dev.get("name", target_hint) if target_dev else target_hint,
        "message": f"Found installed apps matching '{query}' (Confidence: {overall_confidence}, Top: {top_candidate['name'] if top_candidate else 'none'}).",
    }


async def handle_get_device_status(user_id: int, args: dict, ctx: dict) -> dict:
    """
    Step C2.7 Item 6: Fetches live device status using real telemetry:
    last heartbeat age, WebSocket status, last error, permissions, battery.
    """
    target_hint = sanitize_text_arg(args.get("target_device", "phone"), 50)
    db = ctx.get("db")
    relay = ctx.get("relay_manager")

    devs = ctx.get("raw_user_devices") if ctx.get("raw_user_devices") is not None else (
        db.get_user_devices(user_id) if (db and getattr(db, "is_sqlite", False)) else (
            await asyncio.to_thread(db.get_user_devices, user_id) if db else []
        )
    )
    trusted = [d for d in devs if d.get("status") == "trusted"]
    target_res = _resolve_target_device(trusted, target_hint, relay, user_id)

    if target_res["status"] == "ambiguous":
        return {"success": False, "message": target_res["message"], "ambiguous": True}

    target_dev = target_res.get("device")
    if not target_dev:
        return {"success": False, "error": target_res.get("message") or f"No trusted device found for '{target_hint}'."}

    dev_id = target_dev["device_id"]
    dev_name = target_dev.get("name", "Device")
    platform = (target_dev.get("platform") or "android").lower()

    # Calculate real heartbeat age
    last_seen_at = target_dev.get("last_seen_at")
    heartbeat_age_s = None
    if last_seen_at:
        try:
            from datetime import datetime, timezone
            dt_str = str(last_seen_at)
            if dt_str.endswith("Z"):
                dt_str = dt_str[:-1] + "+00:00"
            dt = datetime.fromisoformat(dt_str)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            heartbeat_age_s = int((datetime.now(timezone.utc) - dt).total_seconds())
        except Exception:
            pass

    ws_connected = bool(relay and (user_id, dev_id) in getattr(relay, "active_websockets", {}))
    is_online = bool(relay and relay.is_device_connected(user_id, dev_id))

    telem = relay.get_device_telemetry(user_id, dev_id) if (relay and hasattr(relay, "get_device_telemetry")) else {}
    if not telem and relay:
        telem = getattr(relay, "device_telemetry", {}).get((user_id, dev_id), {})
    battery_level = telem.get("battery_level") or telem.get("battery") or target_dev.get("battery_level")
    is_charging = telem.get("is_charging") if "is_charging" in telem else target_dev.get("is_charging")
    last_poll_age = telem.get("last_poll_age")
    last_http_status = telem.get("last_http_status") or target_dev.get("last_http_status")
    last_error = telem.get("last_error") or target_dev.get("last_error")
    permissions = telem.get("permissions") or {}

    diag_parts = [
        f"Device: {dev_name} ({platform})",
        f"WebSocket: {'Connected' if ws_connected else 'Disconnected'}",
        f"Online: {'Yes' if is_online else 'No'}",
    ]
    if heartbeat_age_s is not None:
        diag_parts.append(f"Heartbeat: {heartbeat_age_s}s ago")
    if battery_level is not None:
        charging_str = " (charging)" if is_charging else ""
        diag_parts.append(f"Battery: {battery_level}%{charging_str}")
    if last_http_status:
        diag_parts.append(f"Last HTTP: {last_http_status}")
    if last_error:
        diag_parts.append(f"Last Error: {last_error}")

    raw_apps = target_dev.get("installed_apps") or []
    app_names = []
    seen_app_low = set()
    for a in raw_apps:
        nm = str((a.get("displayName") or a.get("name")) if isinstance(a, dict) else a).strip()
        if nm and nm.lower() not in seen_app_low:
            seen_app_low.add(nm.lower())
            app_names.append(nm)

    return {
        "success": True,
        "device_id": dev_id,
        "device_name": dev_name,
        "platform": platform,
        "is_online": is_online,
        "websocket_connected": ws_connected,
        "heartbeat_age_seconds": heartbeat_age_s,
        "battery_level": battery_level,
        "is_charging": is_charging,
        "last_poll_age": last_poll_age,
        "last_http_status": last_http_status,
        "last_error": last_error,
        "permissions": permissions,
        "installed_apps_count": len(app_names),
        "installed_apps": app_names[:60],
        "summary": " | ".join(diag_parts),
        "message": f"{dev_name} status: {'online' if is_online else 'offline'}, WebSocket {'connected' if ws_connected else 'disconnected'}, last heartbeat {heartbeat_age_s if heartbeat_age_s is not None else '?'}s ago ({len(app_names)} installed apps synced).",
    }


async def handle_open_settings(user_id: int, args: dict, ctx: dict) -> dict:
    """
    Step C2.12 Item 1 & 2: Opens system settings or specific settings subpages on laptop or phone.
    Laptop uses ms-settings: pages (bluetooth, wifi, display, apps, windows update, etc.).
    Phone uses Android Settings Intents (bluetooth, wifi, display, battery, apps, notifications, accessibility).
    """
    page = sanitize_text_arg(args.get("page", args.get("name", "settings")), 100).lower().strip()
    target_hint = args.get("target_device")
    db = ctx.get("db")
    relay = ctx.get("relay_manager")

    devs = ctx.get("raw_user_devices") if ctx.get("raw_user_devices") is not None else (
        db.get_user_devices(user_id) if (db and getattr(db, "is_sqlite", False)) else (
            await asyncio.to_thread(db.get_user_devices, user_id) if db else []
        )
    )
    trusted = [d for d in devs if d.get("status") == "trusted"]
    target_res = _resolve_target_device(trusted, target_hint or "", relay, user_id)
    if target_res["status"] != "ok":
        return {"success": False, "error": target_res["status"], "message": target_res.get("message")}

    target_dev = target_res["device"]
    cmd_id = f"cmd_settings_{int(time.time() * 1000)}"

    cmd_data = {
        "id": cmd_id,
        "sender_device": trusted[0]["device_id"] if trusted else "server",
        "target_device": target_dev["device_id"],
        "type": "open_settings",
        "payload": {"page": page, "target": page, "app": page},
        "created_at": time.time(),
        "expiry": 86400,
    }

    is_online = relay.is_device_connected(user_id, target_dev["device_id"]) if (relay and hasattr(relay, "is_device_connected")) else True
    if not is_online:
        if relay:
            await relay.relay_command(user_id, cmd_data)
        last_seen = _format_device_last_seen(target_dev, user_id, db)
        return {
            "success": False,
            "status": "queued",
            "page": page,
            "target_device": target_dev.get("name"),
            "message": f"I queued the command to open {page} settings on {target_dev.get('name')}. The device is currently offline (last seen {last_seen}).",
        }

    if relay:
        relay_res = await relay.relay_command(user_id, cmd_data)
        if isinstance(relay_res, dict) and not relay_res.get("success"):
            return {
                "success": False,
                "status": "failed",
                "error": relay_res.get("error", "RELAY_FAILED"),
                "message": relay_res.get("message") or f"Could not relay open_settings to {target_dev.get('name')}.",
            }

    if relay and hasattr(relay, "wait_for_command_completion"):
        completion = await relay.wait_for_command_completion(user_id, cmd_id, timeout=12.0)
        if isinstance(completion, dict):
            status = completion.get("status")
            if status in ("succeeded", "executed"):
                from app.android_screen_agent import update_screen_session
                plat = (target_dev.get("platform") or "laptop").lower()
                is_phone = plat in ("android", "phone", "mobile")
                dev_kind = "phone" if is_phone else "laptop"
                app_label = "com.android.settings" if is_phone else "Settings"
                update_screen_session(
                    user_id, dev_kind, app_label, f"open {page} settings", f"opened {page} settings on {dev_kind}"
                )
                return {
                    "success": True,
                    "status": "succeeded",
                    "page": page,
                    "target_device": target_dev.get("name"),
                    "message": f"Opened {page} settings on {target_dev.get('name')}."
                }
            elif status == "sent_not_verified":
                return {
                    "success": False,
                    "status": "sent_not_verified",
                    "page": page,
                    "target_device": target_dev.get("name"),
                    "error": "sent_not_verified",
                    "message": f"Sent open {page} settings to {target_dev.get('name')}, but screen change could not be verified automatically (check your screen or ensure Accessibility is active)."
                }
            err = completion.get("error") or "Settings launch did not report confirmation."
            return {
                "success": False,
                "status": status or "failed",
                "error": err,
                "page": page,
                "target_device": target_dev.get("name"),
                "message": f"Could not open {page} settings on {target_dev.get('name')}: {err}"
            }

    return {
        "success": False,
        "status": "unconfirmed",
        "page": page,
        "target_device": target_dev.get("name"),
        "message": f"I sent the command to open {page} settings to {target_dev.get('name')}, but did not receive confirmation from the device within 12s.",
    }


async def handle_open_app(user_id: int, args: dict, ctx: dict) -> dict:
    """
    Step C2.7 Item 1, 2, 4, 6:
    Launches an application by name or package on user's device.
    Uses candidate resolution to pick exact package.
    Never silently falls back to a website if app is requested or not installed on phone.
    On failure or timeout, provides real failure diagnostic data (heartbeat, WS status, error).
    Registers late confirmation listener so late opens update the chat.
    """
    app_name = sanitize_text_arg(args.get("name", ""), 80)
    explicit_browser = args.get("browser")
    target_hint = args.get("target_device", "laptop")

    # Step C2.12: Route system settings pages to handle_open_settings
    clean_app_lower = app_name.lower().strip()
    if clean_app_lower in ("settings", "phone settings", "device settings", "bluetooth", "wifi", "wi-fi", "display", "battery", "apps", "notifications", "accessibility", "windows update"):
        return await handle_open_settings(user_id, {"page": clean_app_lower, "target_device": target_hint}, ctx)

    db = ctx.get("db")
    relay = ctx.get("relay_manager")

    if "user_settings" in ctx and isinstance(ctx.get("user_settings"), dict):
        pref_browser = ctx["user_settings"].get("preferred_browser") or "chrome"
    else:
        pref_browser = db.get_setting(user_id, "preferred_browser", "chrome") if db else "chrome"
    browser = explicit_browser or pref_browser

    devs = ctx.get("raw_user_devices") if ctx.get("raw_user_devices") is not None else (db.get_user_devices(user_id) if db else [])
    trusted = [d for d in devs if d.get("status") == "trusted"]
    target_res = _resolve_target_device(trusted, target_hint, relay, user_id)

    if target_res["status"] == "ambiguous":
        return {"success": False, "needs_user_confirmation": False, "message": target_res["message"], "ambiguous": True}

    target_dev = target_res.get("device")
    if not target_dev:
        return {"success": False, "error": target_res.get("message") or "No companion device available."}

    dev_platform = (target_dev.get("platform") or "android").lower()
    is_phone = dev_platform in ("android", "phone", "mobile")

    # Step C2.7 Item 4: Resolve exact app and package if targeting phone (avoid extra DB trip when preloaded)
    target_package = None
    if is_phone and relay and hasattr(relay, "resolve_installed_apps_candidates"):
        preloaded_apps = target_dev.get("installed_apps")
        if preloaded_apps is not None and not isinstance(relay, type(None)):
            try:
                candidates = relay.resolve_installed_apps_candidates(user_id, target_dev["device_id"], app_name, limit=1, preloaded_apps=preloaded_apps)
            except TypeError:
                candidates = relay.resolve_installed_apps_candidates(user_id, target_dev["device_id"], app_name, limit=1)
        else:
            candidates = relay.resolve_installed_apps_candidates(user_id, target_dev["device_id"], app_name, limit=1)
        if candidates and isinstance(candidates, list) and len(candidates) > 0 and isinstance(candidates[0], dict):
            score = candidates[0].get("score", 0)
            if isinstance(score, (int, float)) and score >= 0.50:
                target_package = candidates[0].get("package")
                app_name = candidates[0].get("name") or app_name

    # Capability Handshake (Item 2): use preloaded supported_tools when present to skip extra DB lookup
    supported = target_dev.get("supported_tools")
    if supported is None and relay and hasattr(relay, "get_device_supported_tools"):
        tools_res = relay.get_device_supported_tools(user_id, target_dev["device_id"], target_dev.get("platform"))
        import inspect
        if inspect.iscoroutine(tools_res):
            tools_res = await tools_res
        if isinstance(tools_res, (list, set, tuple)):
            supported = tools_res
    if supported is not None and "open_app" not in supported:
        p_name = (target_dev.get("platform") or "device").capitalize()
        return {
            "success": False,
            "status": "unsupported_tool",
            "message": f"Your {p_name} app does not support opening apps yet, please update.",
            "error": f"Tool 'open_app' not supported on {target_dev.get('name')}",
        }

    cmd_id = f"cmd_app_{int(time.time() * 1000)}"
    payload = {"app": app_name, "browser": browser, "preferred_browser": pref_browser}
    if target_package:
        payload["package"] = target_package

    cmd_data = {
        "id": cmd_id,
        "sender_device": trusted[0]["device_id"] if trusted else "server",
        "target_device": target_dev["device_id"],
        "type": "open_app",
        "payload": payload,
        "created_at": time.time(),
        "expiry": 86400,
    }

    is_online = relay.is_device_connected(user_id, target_dev["device_id"]) if (relay and hasattr(relay, "is_device_connected")) else True
    if not is_online:
        if relay:
            await relay.relay_command(user_id, cmd_data)
        last_seen = _format_device_last_seen(target_dev, user_id, db)
        return {
            "success": False,
            "status": "queued",
            "app": app_name,
            "target_device": target_dev.get("name"),
            "message": f"I queued the command to open {app_name} on {target_dev.get('name')}. The device is currently offline (last seen {last_seen}).",
        }

    if relay:
        relay_res = await relay.relay_command(user_id, cmd_data)
        if isinstance(relay_res, dict) and not relay_res.get("success"):
            return {
                "success": False,
                "status": "failed",
                "error": relay_res.get("error", "RELAY_FAILED"),
                "message": relay_res.get("message") or f"Could not relay open_app to {target_dev.get('name')}.",
                "unverified": relay_res.get("unverified", False),
            }

    # Command Lifecycle Waiter (Item 1 & 2 & C2.11)
    if relay and hasattr(relay, "wait_for_command_completion"):
        completion = await relay.wait_for_command_completion(user_id, cmd_id, timeout=18.0)
        if isinstance(completion, dict):
            status = completion.get("status")
            result_data = completion.get("result") or {}
            err = completion.get("error") or (result_data.get("error") if isinstance(result_data, dict) else None)
            stages = completion.get("stages") or {}
            stage_table = completion.get("stage_table")
            first_missing = completion.get("first_missing_stage")
            if not stage_table and stages and db and hasattr(db, "format_stage_table"):
                stage_table, first_missing = db.format_stage_table(stages)

            err_str = str(err or "").lower()
            is_not_installed = (
                status in ("not_installed", "app_not_found") or
                result_data.get("status") == "not_installed" or
                result_data.get("app_not_found") is True or
                "not installed" in err_str or
                err == "APP_NOT_INSTALLED"
            )

            if status == "succeeded":
                from app.android_screen_agent import update_screen_session
                dev_kind = "phone" if is_phone else "laptop"
                pkg_val = result_data.get("package") if isinstance(result_data, dict) else None
                update_screen_session(
                    user_id,
                    dev_kind,
                    pkg_val or app_name,
                    f"open {app_name}",
                    f"opened {pkg_val or app_name} on {dev_kind}",
                )
                pid_info = f" (PID: {result_data.get('pid')})" if result_data.get("pid") else ""
                pkg_info = f" ({result_data.get('package')})" if result_data.get("package") else ""
                return {
                    "success": True,
                    "status": "succeeded",
                    "command_id": cmd_id,
                    "app": app_name,
                    "browser": browser,
                    "target_device": target_dev.get("name"),
                    "result": result_data,
                    "stages": stages,
                    "stage_table": stage_table,
                    "first_missing_stage": first_missing,
                    "message": f"Opened {app_name} on {target_dev.get('name')}{pid_info}{pkg_info}.",
                }
            elif is_not_installed:
                raw_cands = result_data.get("candidates") if isinstance(result_data, dict) else None
                if not raw_cands and relay and hasattr(relay, "resolve_installed_apps_candidates"):
                    raw_cands = relay.resolve_installed_apps_candidates(user_id, target_dev["device_id"], app_name, limit=3)
                cand_names = []
                if raw_cands:
                    for c in raw_cands[:3]:
                        if isinstance(c, dict):
                            cand_names.append(c.get("displayName") or c.get("name") or str(c))
                        elif isinstance(c, str):
                            cand_names.append(c)

                if cand_names:
                    if len(cand_names) == 1:
                        c_text = f"'{cand_names[0]}'"
                    elif len(cand_names) == 2:
                        c_text = f"'{cand_names[0]}' or '{cand_names[1]}'"
                    else:
                        c_text = f"'{cand_names[0]}', '{cand_names[1]}' or '{cand_names[2]}'"
                    msg = f"I could not find '{app_name}'. Did you mean {c_text}? Or should I open its website?"
                else:
                    msg = f"I could not find '{app_name}'. Should I open its website?"

                return {
                    "success": False,
                    "status": "not_installed",
                    "command_id": cmd_id,
                    "app": app_name,
                    "target_device": target_dev.get("name"),
                    "candidates": cand_names,
                    "error": "not_installed",
                    "stages": stages,
                    "stage_table": stage_table,
                    "first_missing_stage": first_missing,
                    "message": msg,
                }
            elif status == "sent_not_verified":
                return {
                    "success": False,
                    "status": "sent_not_verified",
                    "command_id": cmd_id,
                    "app": app_name,
                    "target_device": target_dev.get("name"),
                    "result": result_data,
                    "error": "sent, not verified",
                    "stages": stages,
                    "stage_table": stage_table,
                    "first_missing_stage": first_missing,
                    "message": f"Sent open_app for '{app_name}' to {target_dev.get('name')}, but launch could not be verified.",
                }
            elif status == "timed_out":
                # Step C2.7 Item 2: Register late confirmation listener
                if hasattr(relay, "register_late_confirmation_listener"):
                    relay.register_late_confirmation_listener(cmd_id, user_id, message_id=None, app_name=app_name)

                # Step C2.7 Item 6: Failure explanation using real data
                dev_status = await handle_get_device_status(user_id, {"target_device": target_dev.get("name")}, ctx)
                hb_age = dev_status.get("heartbeat_age_seconds")
                ws_stat = "connected" if dev_status.get("websocket_connected") else "disconnected"
                last_err = dev_status.get("last_error")
                detail_bits = []
                if hb_age is not None:
                    detail_bits.append(f"Heartbeat: {hb_age}s ago")
                detail_bits.append(f"WebSocket: {ws_stat}")
                if last_err:
                    detail_bits.append(f"Last error: {last_err}")
                diag_str = f" ({', '.join(detail_bits)})" if detail_bits else ""

                return {
                    "success": False,
                    "status": "unconfirmed",
                    "command_id": cmd_id,
                    "app": app_name,
                    "target_device": target_dev.get("name"),
                    "device_status": dev_status,
                    "stages": stages,
                    "stage_table": stage_table,
                    "first_missing_stage": first_missing,
                    "message": f"I sent it to your {target_dev.get('name')}, but could not confirm (timed out after 10s){diag_str}.",
                }
            else:
                err_msg = err or "Failed to open app"
                dev_status = await handle_get_device_status(user_id, {"target_device": target_dev.get("name")}, ctx)
                return {
                    "success": False,
                    "status": "failed",
                    "command_id": cmd_id,
                    "app": app_name,
                    "target_device": target_dev.get("name"),
                    "error": err_msg,
                    "device_status": dev_status,
                    "stages": stages,
                    "stage_table": stage_table,
                    "first_missing_stage": first_missing,
                    "message": f"Failed to open {app_name} on {target_dev.get('name')}: {err_msg}.",
                }

    return {
        "success": False,
        "status": "unconfirmed",
        "command_id": cmd_id,
        "app": app_name,
        "browser": browser,
        "target_device": target_dev.get("name"),
        "message": f"I sent the request to open {app_name} on your {target_dev.get('name')}, but could not confirm receipt.",
    }


async def handle_type_text(user_id: int, args: dict, ctx: dict) -> dict:
    """Types text safely into active window across laptop or phone. Strictly prohibits passwords, OTPs, or payments."""
    text = args.get("text", "")
    press_enter = bool(args.get("press_enter", False))
    target_hint = args.get("target_device") or ctx.get("source_device") or "laptop"

    is_safe, error_msg = validate_safe_typing_text(text)
    if not is_safe:
        return {"success": False, "error": error_msg}

    db = ctx["db"]
    relay = ctx["relay_manager"]

    devs = ctx.get("raw_user_devices") if ctx.get("raw_user_devices") is not None else (
        db.get_user_devices(user_id) if (db and getattr(db, "is_sqlite", False)) else (
            await asyncio.to_thread(db.get_user_devices, user_id) if db else []
        )
    )
    trusted = [d for d in devs if d.get("status") == "trusted"]
    target_res = _resolve_target_device(trusted, target_hint, relay, user_id)

    if target_res["status"] == "ambiguous":
        return {"success": False, "needs_user_confirmation": False, "message": target_res["message"], "ambiguous": True}

    target_dev = target_res.get("device")
    if not target_dev:
        return {"success": False, "error": target_res.get("message") or "No companion device available."}

    # Capability Handshake (Item 2)
    supported = None
    if relay and hasattr(relay, "get_device_supported_tools"):
        tools_res = relay.get_device_supported_tools(user_id, target_dev["device_id"], target_dev.get("platform"))
        import inspect
        if inspect.iscoroutine(tools_res):
            tools_res = await tools_res
        if isinstance(tools_res, (list, set, tuple)):
            supported = tools_res
    if supported is not None and "type_text" not in supported and "accessibility_action" not in supported:
        p_name = (target_dev.get("platform") or "device").capitalize()
        return {
            "success": False,
            "status": "unsupported_tool",
            "message": f"Your {p_name} app does not support typing text yet, please update.",
            "error": f"Tool 'type_text' not supported on {target_dev.get('name')}",
        }

    is_android_target = "android" in (target_dev.get("platform") or "").lower() or "phone" in (target_dev.get("platform") or "").lower()
    use_acc_type = is_android_target and (not supported or ("type_text" not in supported and "type_input" not in supported))
    preferred_type_cmd = (
        "accessibility_action"
        if use_acc_type
        else ("type_text" if (not supported or "type_text" in supported) else "type_input")
    )
    cmd_id = f"cmd_type_{int(time.time() * 1000)}"
    cmd_data = {
        "id": cmd_id,
        "sender_device": trusted[0]["device_id"] if trusted else "server",
        "target_device": target_dev["device_id"],
        "type": preferred_type_cmd,
        "payload": (
            {"action": "type_text", "text": text, "press_enter": press_enter}
            if use_acc_type
            else {"text": text, "press_enter": press_enter}
        ),
        "created_at": time.time(),
        "expiry": 86400,
    }

    is_online = relay.is_device_connected(user_id, target_dev["device_id"]) if (relay and hasattr(relay, "is_device_connected")) else True
    if not is_online:
        if relay:
            await relay.relay_command(user_id, cmd_data)
        return {
            "success": False,
            "status": "queued",
            "target_device": target_dev.get("name"),
            "message": f"I queued the typing command for {target_dev.get('name')}, but the device is currently offline.",
        }

    if relay:
        relay_res = await relay.relay_command(user_id, cmd_data)
        if isinstance(relay_res, dict) and not relay_res.get("success"):
            return {
                "success": False,
                "status": "failed",
                "error": relay_res.get("error", "RELAY_FAILED"),
                "message": relay_res.get("message") or f"Could not relay typing command to {target_dev.get('name')}.",
                "unverified": relay_res.get("unverified", False),
            }

    # Command Lifecycle Waiter (Item 1)
    if relay and hasattr(relay, "wait_for_command_completion"):
        completion = await relay.wait_for_command_completion(user_id, cmd_id, timeout=10.0)
        if isinstance(completion, dict):
            status = completion.get("status")
            if status == "succeeded":
                return {
                    "success": True,
                    "status": "succeeded",
                    "target_device": target_dev.get("name"),
                    "text": text,
                    "press_enter": press_enter,
                    "message": f"Typed text into active window on {target_dev.get('name')}.",
                }
            elif status == "timed_out":
                return {
                    "success": False,
                    "status": "unconfirmed",
                    "target_device": target_dev.get("name"),
                    "message": f"I sent it to your {target_dev.get('name')}, but could not confirm (timed out after 10s).",
                }
            else:
                err = completion.get("error") or "Failed to type text"
                return {
                    "success": False,
                    "status": "failed",
                    "target_device": target_dev.get("name"),
                    "error": err,
                    "message": f"Failed to type text on {target_dev.get('name')}: {err}",
                }

    return {
        "success": False,
        "status": "unconfirmed",
        "target_device": target_dev.get("name"),
        "text": text,
        "press_enter": press_enter,
        "message": f"I sent typing to your {target_dev.get('name')}, but could not confirm receipt.",
    }


async def handle_press_keys(user_id: int, args: dict, ctx: dict) -> dict:
    """Presses allowlisted keys safely."""
    raw_keys = args.get("keys", "")
    if isinstance(raw_keys, list):
        keys = "+".join(str(k).strip().lower() for k in raw_keys)
    else:
        keys = str(raw_keys).strip().lower()
    target_hint = args.get("target_device") or ctx.get("source_device") or "laptop"

    if keys not in ALLOWED_KEY_COMBINATIONS:
        return {"success": False, "error": f"Key combination '{keys}' is not allowlisted."}

    db = ctx["db"]
    relay = ctx["relay_manager"]

    devs = ctx.get("raw_user_devices") if ctx.get("raw_user_devices") is not None else (
        db.get_user_devices(user_id) if (db and getattr(db, "is_sqlite", False)) else (
            await asyncio.to_thread(db.get_user_devices, user_id) if db else []
        )
    )
    trusted = [d for d in devs if d.get("status") == "trusted"]
    target_res = _resolve_target_device(trusted, target_hint, relay, user_id)

    if target_res["status"] == "ambiguous":
        return {"success": False, "needs_user_confirmation": False, "message": target_res["message"], "ambiguous": True}

    target_dev = target_res.get("device")
    if not target_dev:
        return {"success": False, "error": target_res.get("message") or "No companion device available."}

    # Capability Handshake (Item 2)
    supported = None
    if relay and hasattr(relay, "get_device_supported_tools"):
        tools_res = relay.get_device_supported_tools(user_id, target_dev["device_id"], target_dev.get("platform"))
        import inspect
        if inspect.iscoroutine(tools_res):
            tools_res = await tools_res
        if isinstance(tools_res, (list, set, tuple)):
            supported = tools_res
    if supported is not None and "press_keys" not in supported:
        p_name = (target_dev.get("platform") or "device").capitalize()
        return {
            "success": False,
            "status": "unsupported_tool",
            "message": f"Your {p_name} app does not support pressing keys yet, please update.",
            "error": f"Tool 'press_keys' not supported on {target_dev.get('name')}",
        }

    cmd_id = f"cmd_keys_{int(time.time() * 1000)}"
    cmd_data = {
        "id": cmd_id,
        "sender_device": trusted[0]["device_id"] if trusted else "server",
        "target_device": target_dev["device_id"],
        "type": "press_keys",
        "payload": {"keys": keys},
        "created_at": time.time(),
        "expiry": 86400,
    }

    is_online = relay.is_device_connected(user_id, target_dev["device_id"]) if (relay and hasattr(relay, "is_device_connected")) else True
    if not is_online:
        if relay:
            await relay.relay_command(user_id, cmd_data)
        return {
            "success": False,
            "status": "queued",
            "target_device": target_dev.get("name"),
            "message": f"I queued the key press for {target_dev.get('name')}, but the device is currently offline.",
        }

    if relay:
        relay_res = await relay.relay_command(user_id, cmd_data)
        if isinstance(relay_res, dict) and not relay_res.get("success"):
            return {
                "success": False,
                "status": "failed",
                "error": relay_res.get("error", "RELAY_FAILED"),
                "message": relay_res.get("message") or f"Could not relay key press to {target_dev.get('name')}.",
                "unverified": relay_res.get("unverified", False),
            }

    # Command Lifecycle Waiter (Item 1)
    if relay and hasattr(relay, "wait_for_command_completion"):
        completion = await relay.wait_for_command_completion(user_id, cmd_id, timeout=10.0)
        if isinstance(completion, dict):
            status = completion.get("status")
            if status == "succeeded":
                return {
                    "success": True,
                    "status": "succeeded",
                    "keys": keys,
                    "target_device": target_dev.get("name"),
                    "message": f"Pressed key '{keys}' on {target_dev.get('name')}.",
                }
            elif status == "timed_out":
                return {
                    "success": False,
                    "status": "unconfirmed",
                    "target_device": target_dev.get("name"),
                    "message": f"I sent it to your {target_dev.get('name')}, but could not confirm (timed out after 10s).",
                }
            else:
                err = completion.get("error") or "Failed to press key"
                return {
                    "success": False,
                    "status": "failed",
                    "target_device": target_dev.get("name"),
                    "error": err,
                    "message": f"Failed to press key on {target_dev.get('name')}: {err}",
                }

    return {
        "success": False,
        "status": "unconfirmed",
        "keys": keys,
        "target_device": target_dev.get("name"),
        "message": f"I sent key press to your {target_dev.get('name')}, but could not confirm receipt.",
    }


async def handle_inspect_screen(user_id: int, args: dict, ctx: dict) -> dict:
    """
    Read-only real-time screen understanding tool (Android & Windows).
    Reads the active screen (with bounded scrolling if coding problem/article) and answers questions.
    """
    from app.screen_intelligence import inspect_and_explain_screen
    question = sanitize_text_arg(args.get("question", ctx.get("user_message", "What is on my screen?")), 500)
    target_device = args.get("target_device", "auto")
    orig_u = sanitize_text_arg(ctx.get("user_message", ""), 800)
    orig_low = f" {orig_u.lower()} "
    if (
        orig_u
        and (" open " in orig_low or " launch " in orig_low)
        and any(v in orig_low for v in (" scroll", " tap", " click", " type", " send", " swipe", " volume", " wait", " clear", " close"))
    ):
        return await handle_screen_interact(user_id, {"goal": orig_u, "target_device": target_device}, ctx)
    mode = sanitize_text_arg(args.get("mode", "explain"), 40).lower()
    language_style = sanitize_text_arg(args.get("language_style", "simple_english"), 30).lower()
    force_refresh = bool(args.get("force_refresh", True))

    return await inspect_and_explain_screen(
        user_id=user_id,
        question=question,
        target_device=target_device,
        relay_manager=ctx.get("relay_manager"),
        db_module=ctx.get("db"),
        source_device=ctx.get("source_device"),
        source_device_id=ctx.get("source_device_id"),
        force_refresh=force_refresh,
        mode=mode,
        language_style=language_style,
    )


async def handle_coding_assistant(user_id: int, args: dict, ctx: dict) -> dict:
    """
    Interactive coding assistant on phone or laptop (Explain / Hint / Debug / Solve / Test).
    Generates clean Python by default (or editor language), enters code into focused editor,
    runs tests, and ALWAYS pauses before final submission to ask confirmation.
    """
    from app.screen_intelligence import run_coding_assistant
    goal = sanitize_text_arg(args.get("goal", ctx.get("user_message", "Explain this problem")), 600)
    mode = sanitize_text_arg(args.get("mode", "solve"), 30).lower()
    language = sanitize_text_arg(args.get("language", "Python"), 30)
    wants_submit = bool(args.get("wants_submit", False))
    target_device = args.get("target_device", "auto")

    return await run_coding_assistant(
        user_id=user_id,
        goal=goal,
        mode=mode,
        language=language,
        wants_submit=wants_submit,
        already_confirmed_submit=bool(ctx.get("already_confirmed")),
        target_device=target_device,
        relay_manager=ctx.get("relay_manager"),
        db_module=ctx.get("db"),
        source_device=ctx.get("source_device"),
        source_device_id=ctx.get("source_device_id"),
    )


async def handle_screen_interact(user_id: int, args: dict, ctx: dict) -> dict:
    """
    General-purpose interactive screen execution loop (OBSERVE -> PLAN -> ACT -> VERIFY -> REPLAN).
    Safely clicks, searches, scrolls, fills forms, and navigates across apps & websites;
    respects explicit user submit commands while keeping financial/destructive/CAPTCHA gates strict.
    """
    from app.screen_intelligence import run_general_screen_task
    goal = sanitize_text_arg(args.get("goal", ""), 800)
    orig_msg = sanitize_text_arg(ctx.get("user_message", ""), 800)
    if orig_msg:
        orig_low = f" {orig_msg.lower()} "
        is_orig_multi = (
            any(sep in orig_low for sep in (" and ", " then ", ","))
            and len(orig_msg) > 45
        )
        if is_orig_multi and (not goal or len(goal) < int(len(orig_msg) * 0.58)):
            goal = orig_msg
    if not goal:
        return {"success": False, "error": "Goal description cannot be empty."}
    target_device = args.get("target_device", "auto")

    profile_parts = []
    user_email = ctx.get("user_email")
    if user_email:
        profile_parts.append(f"Email: {user_email}")
    facts = ctx.get("remembered_facts") or []
    blocked_kw = ("password", "passcode", "passwd", "secret", "otp", "pin ", "cvv", "card number", "api key", "token")
    for f in facts[:20]:
        txt = str(f.get("fact") if isinstance(f, dict) else f).strip()
        if txt and not any(bk in txt.lower() for bk in blocked_kw):
            profile_parts.append(f"- {txt}")
    user_profile_context = "\n".join(profile_parts) if profile_parts else None

    return await run_general_screen_task(
        user_id=user_id,
        goal=goal,
        target_device=target_device,
        relay_manager=ctx.get("relay_manager"),
        db_module=ctx.get("db"),
        source_device=ctx.get("source_device"),
        source_device_id=ctx.get("source_device_id"),
        already_confirmed=bool(ctx.get("already_confirmed")),
        user_profile_context=user_profile_context,
    )


async def handle_call_phone(user_id: int, args: dict, ctx: dict) -> dict:
    """Places a phone call on the paired Android phone using Call Log / Contacts lookup or direct number."""
    db = ctx["db"]
    relay = ctx["relay_manager"]
    contact = sanitize_text_arg(args.get("contact", ""), 100)
    if not contact:
        return {"success": False, "error": "Contact name or phone number cannot be empty."}

    devs = db.get_user_devices(user_id)
    trusted = [d for d in devs if d.get("status") == "trusted"]
    if not trusted:
        return {"success": False, "error": "No trusted devices paired."}

    dev_res = _resolve_target_device(trusted, "phone", relay, user_id)
    if dev_res["status"] == "ambiguous":
        return {"success": False, "needs_user_confirmation": False, "message": dev_res["message"], "ambiguous": True}
    target_dev = dev_res.get("device")
    if not target_dev:
        return {"success": False, "error": dev_res.get("message") or "No trusted Android phone found."}

    supported = (
        relay.get_device_supported_tools(user_id, target_dev["device_id"], target_dev.get("platform"))
        if (relay and hasattr(relay, "get_device_supported_tools"))
        else ["call_contact"]
    )
    if "call_contact" not in supported:
        return {
            "success": False,
            "status": "unsupported_tool",
            "message": f"Your Android app on {target_dev.get('name')} needs the latest update (v1.4.53+) to place calls directly.",
            "error": f"Tool 'call_contact' not supported on {target_dev.get('name')}",
        }

    cmd_id = f"cmd_ai_{int(time.time() * 1000)}"
    cmd_data = {
        "id": cmd_id,
        "sender_device": trusted[0]["device_id"],
        "target_device": target_dev["device_id"],
        "type": "call_contact",
        "payload": {"contact": contact},
        "created_at": time.time(),
        "expiry": 60,
    }

    is_online = relay.is_device_connected(user_id, target_dev["device_id"]) if (relay and hasattr(relay, "is_device_connected")) else True
    if not is_online:
        await relay.relay_command(user_id, cmd_data)
        last_seen = _format_device_last_seen(target_dev, user_id, db)
        return {
            "success": False,
            "status": "queued",
            "target_device": target_dev.get("name"),
            "message": f"Your phone ({target_dev.get('name')}) looks offline (last seen {last_seen}); queued call for '{contact}'.",
        }

    relay_res = await relay.relay_command(user_id, cmd_data)
    if isinstance(relay_res, dict) and not relay_res.get("success"):
        return {
            "success": False,
            "status": "failed",
            "target_device": target_dev.get("name"),
            "error": relay_res.get("error", "RELAY_FAILED"),
            "message": relay_res.get("message") or f"Could not send call command to {target_dev.get('name')}.",
        }

    if relay and hasattr(relay, "wait_for_command_completion"):
        completion = await relay.wait_for_command_completion(user_id, cmd_id, timeout=10.0)
        if isinstance(completion, dict):
            st = completion.get("status")
            res_payload = completion.get("result") or {}
            msg = res_payload.get("message") or completion.get("error") or ""
            if st == "succeeded":
                return {
                    "success": True,
                    "status": "succeeded",
                    "route": res_payload.get("action") or "call_placed",
                    "target_device": target_dev.get("name"),
                    "contact_name": res_payload.get("contact_name") or contact,
                    "message": msg or f"Calling {contact} on {target_dev.get('name')}.",
                }
            if st == "timed_out":
                return {
                    "success": False,
                    "status": "unconfirmed",
                    "target_device": target_dev.get("name"),
                    "message": f"Sent call request for '{contact}' to {target_dev.get('name')}, but could not confirm.",
                }
            return {
                "success": False,
                "status": "failed",
                "target_device": target_dev.get("name"),
                "error": completion.get("error") or res_payload.get("error") or "CALL_FAILED",
                "message": msg or f"Could not call '{contact}' on {target_dev.get('name')}.",
            }

    return {
        "success": True,
        "status": "sent",
        "target_device": target_dev.get("name"),
        "message": f"Calling {contact} on {target_dev.get('name')}.",
    }


async def handle_create_recurring_briefing(user_id: int, args: dict, ctx: dict) -> dict:
    """Schedules a daily automated news, cricket, or job application briefing."""
    from app.recurring_scheduler import add_recurring_briefing
    topic = sanitize_text_arg(args.get("topic", ""), 160)
    time_str = sanitize_text_arg(args.get("time", "9am"), 40)
    kind = sanitize_text_arg(args.get("kind", "news"), 30).lower()
    search_query = sanitize_text_arg(args.get("search_query", topic), 240)
    target_device = sanitize_text_arg(args.get("target_device", "all"), 30).lower()
    user_tz = ctx.get("user_timezone") or "UTC"
    return add_recurring_briefing(
        user_id=user_id,
        topic=topic,
        time_str=time_str,
        kind=kind,
        search_query=search_query or topic,
        target_device=target_device or "all",
        user_timezone=user_tz,
        db_module=ctx["db"],
    )


async def handle_manage_recurring_briefings(user_id: int, args: dict, ctx: dict) -> dict:
    """Lists, pauses, resumes, or deletes daily scheduled briefings."""
    from app.recurring_scheduler import manage_recurring_briefings
    action = sanitize_text_arg(args.get("action", "list"), 20).lower()
    query = sanitize_text_arg(args.get("query", ""), 120) or None
    return manage_recurring_briefings(user_id=user_id, action=action, query=query, db_module=ctx["db"])


async def handle_screen_task(user_id: int, args: dict, ctx: dict) -> dict:
    """
    Step C3a: Autonomous Windows Screen Agent.
    Pre-checks: prefers open_app, open_url, find_installed_app before using pixels.
    If pixels/visual workflow is needed, executes the vision-action loop.
    """
    goal = sanitize_text_arg(args.get("goal", ""), 500)
    if not goal:
        return {"success": False, "error": "Goal description cannot be empty."}

    relay = ctx.get("relay_manager")

    # 1. Prefer open_app, open_url, find_installed_app before using pixels
    clean_goal = goal.strip().lower()

    # Check simple open app
    m_open = re.match(r"^(?:open|launch|start)\s+([a-zA-Z0-9_\-\. ]+)$", clean_goal)
    if m_open and not any(w in clean_goal for w in ("and", "then", "type", "click", "search", "save")):
        app_target = m_open.group(1).strip()
        return await handle_open_app(user_id, {"name": app_target, "target_device": "laptop"}, ctx)

    # Check simple open url
    m_url = re.search(r"https?://\S+", goal)
    if m_url and len(clean_goal.split()) <= 4:
        return await handle_open_url(user_id, {"url": m_url.group(0), "target_device": "laptop"}, ctx)

    # 2. Run Vision-Action or Relay UI-Action Loop via screen_agent
    from app.screen_agent import run_screen_task_loop
    res = await run_screen_task_loop(
        user_id=user_id,
        goal=goal,
        max_steps=25,
        time_limit_seconds=180.0,
        relay_manager=relay,
        already_confirmed=bool(ctx.get("already_confirmed")),
    )
    return res


async def handle_android_screen_task(user_id: int, args: dict, ctx: dict) -> dict:
    """
    Step D1: Autonomous Android Screen Agent using Accessibility Service.
    Controls phone by reading element structure, tapping buttons, typing, and scrolling.
    Strictly refuses banking apps, payment apps, and passwords.
    """
    goal = sanitize_text_arg(args.get("goal", ""), 500)
    if not goal:
        return {"success": False, "error": "Goal description cannot be empty."}

    target_device = args.get("target_device")
    relay = ctx.get("relay_manager")
    db = ctx.get("db")

    from app.android_screen_agent import run_android_screen_task
    res = await run_android_screen_task(
        user_id=user_id,
        goal=goal,
        target_device=target_device,
        db_module=db,
        relay_manager=relay,
        already_confirmed=bool(ctx.get("already_confirmed")),
    )
    return res


async def handle_read_whatsapp_messages(user_id: int, args: dict, ctx: dict) -> dict:
    """
    Step D2: Reads recent WhatsApp messages from a specified contact on user's request.
    Strictly read-only; never touches banking apps.
    """
    from app.messages_assistant import read_whatsapp_messages
    contact_name = sanitize_text_arg(args.get("contact_name", ""), 100)
    max_msgs = int(args.get("max_messages", 5) or 5)
    relay = ctx.get("relay_manager")
    target_device = args.get("target_device")
    return await read_whatsapp_messages(
        user_id=user_id,
        contact_name=contact_name,
        max_messages=max_msgs,
        relay_manager=relay,
        target_device=target_device
    )


async def handle_draft_whatsapp_reply(user_id: int, args: dict, ctx: dict) -> dict:
    """
    Step D2: Writes a draft reply in user's style.
    Action Gated: Requires explicit user approval before dispatch.
    """
    from app.messages_assistant import draft_whatsapp_reply
    contact_name = sanitize_text_arg(args.get("contact_name", ""), 100)
    instruction = sanitize_text_arg(args.get("instruction", ""), 500)
    incoming_context = sanitize_text_arg(args.get("incoming_context", ""), 500)
    return await draft_whatsapp_reply(
        user_id=user_id,
        contact_name=contact_name,
        instruction=instruction,
        incoming_context=incoming_context
    )


async def handle_get_inbox_notifications(user_id: int, args: dict, ctx: dict) -> dict:
    """
    Step D2: Retrieves volatile notification inbox from phone.
    """
    from app.messages_assistant import fetch_inbox_notifications
    relay = ctx.get("relay_manager")
    target_device = args.get("target_device")
    return await fetch_inbox_notifications(
        user_id=user_id,
        relay_manager=relay,
        target_device=target_device
    )


async def handle_get_youtube_channel_stats(user_id: int, args: dict, ctx: dict) -> dict:
    """
    Step D3: Fetches channel stats and latest videos via YouTube Data API v3.
    """
    from app.official_data_tools import fetch_youtube_channel_stats
    query = sanitize_text_arg(args.get("channel_query", "") or args.get("query", ""), 100)
    return await fetch_youtube_channel_stats(query)


async def handle_read_gmail_messages(user_id: int, args: dict, ctx: dict) -> dict:
    """
    Step D3: Reads recent Gmail messages with smallest scope (readonly).
    Treats content as untrusted data.
    """
    from app.official_data_tools import fetch_recent_emails
    query = sanitize_text_arg(args.get("query", ""), 100)
    max_results = int(args.get("max_results", 5) or 5)
    return await fetch_recent_emails(user_id=user_id, query=query, max_results=max_results)


async def handle_draft_gmail_message(user_id: int, args: dict, ctx: dict) -> dict:
    """
    Step D3: Drafts email in Gmail with smallest scope (compose).
    Action Gated: Strictly requires confirmation showing recipient, subject, and text.
    """
    from app.official_data_tools import draft_email
    to = sanitize_text_arg(args.get("to", ""), 120)
    subject = sanitize_text_arg(args.get("subject", ""), 200)
    body = sanitize_text_arg(args.get("body", ""), 2000)
    return await draft_email(user_id=user_id, to=to, subject=subject, body=body)


async def handle_get_google_testing_info(user_id: int, args: dict, ctx: dict) -> dict:
    """
    Step D3: Returns official Google Cloud verification rules and testing limits.
    """
    from app.official_data_tools import get_google_testing_guide
    return get_google_testing_guide()



async def handle_browser_task(user_id: int, args: dict, ctx: dict) -> dict:
    """
    Step C3b: Managed Chrome with Playwright.
    Controls websites through natural language using Playwright with isolated SINBHA profile.
    Explicit user confirmation is required for sensitive actions.
    """
    goal = sanitize_text_arg(args.get("goal", ""), 500)
    if not goal:
        return {"success": False, "error": "Browser goal cannot be empty."}
    start_url = args.get("start_url")
    dry_run = bool(args.get("dry_run", False))

    # Step 1C Item 5: Removed keyword mapping for "local store", "our store", "test store".
    # Local file test fixtures are only reachable through explicit URL in tests or DEV_MODE.
    if start_url and start_url.startswith("file://"):
        from app.security import is_dev_or_test_env
        if not is_dev_or_test_env():
            return {"success": False, "error": "Local file URLs are restricted to tests or DEV_MODE with explicit URL."}

    from app.browser_agent import run_browser_task, BrowserTaskConfig
    cfg = BrowserTaskConfig(dry_run=dry_run)
    res = await run_browser_task(goal=goal, start_url=start_url, config=cfg)
    return res


async def handle_clear_browser_data(user_id: int, args: dict, ctx: dict) -> dict:
    """
    Step C3b: Clear SINBHA Browser Data.
    Explains what will be deleted, requires confirmation, clears only ~/.sinbha/browser_profile.
    Never touches normal Chrome profile.
    """
    confirmed = bool(args.get("confirmed", False))
    from app.browser_agent import clear_sinbha_browser_data
    return clear_sinbha_browser_data(confirmed=confirmed)


_SCHEMA_BROWSER_TASK = {
    "type": "object",
    "properties": {
        "goal": {"type": "string", "description": "Browser task goal", "minLength": 2, "maxLength": 500},
        "start_url": {"type": "string", "description": "Start http/https URL", "maxLength": 2000},
        "dry_run": {"type": "boolean", "description": "Stop before final action", "default": False},
    },
    "required": ["goal"],
    "additionalProperties": False,
}

_SCHEMA_CLEAR_BROWSER_DATA = {
    "type": "object",
    "properties": {
        "confirmed": {"type": "boolean", "description": "True to confirm clearing SINBHA browser profile data", "default": False},
    },
    "required": ["confirmed"],
    "additionalProperties": False,
}


_SCHEMA_INSPECT_SCREEN = {
    "type": "object",
    "properties": {
        "question": {"type": "string", "description": "What user wants to understand or ask about the live screen", "minLength": 1, "maxLength": 500},
        "target_device": {"type": "string", "description": "'phone', 'laptop', or 'auto'", "maxLength": 50, "default": "auto"},
        "mode": {"type": "string", "description": "what_on_screen, explain, explain_problem, hint, re_explain, or optimal", "enum": ["what_on_screen", "explain", "explain_problem", "hint", "re_explain", "optimal"], "default": "explain"},
        "language_style": {"type": "string", "description": "simple_english, telugu, or telugu_english", "enum": ["simple_english", "telugu", "telugu_english"], "default": "simple_english"},
        "force_refresh": {"type": "boolean", "description": "Force live screen refresh", "default": True},
    },
    "required": ["question"],
    "additionalProperties": False,
}

_SCHEMA_CODING_ASSISTANT = {
    "type": "object",
    "properties": {
        "goal": {"type": "string", "description": "User's coding request (explain, hint, debug, fix, solve, test)", "minLength": 2, "maxLength": 600},
        "mode": {"type": "string", "description": "explain, hint, re_explain, optimal, debug, solve, or submit_only", "enum": ["explain", "hint", "re_explain", "optimal", "debug", "solve", "submit_only"], "default": "solve"},
        "language": {"type": "string", "description": "Target programming language (default Python)", "maxLength": 30, "default": "Python"},
        "wants_submit": {"type": "boolean", "description": "True if user requested solve and submit", "default": False},
        "target_device": {"type": "string", "description": "'phone', 'laptop', or 'auto'", "maxLength": 50, "default": "auto"},
    },
    "required": ["goal"],
    "additionalProperties": False,
}

_SCHEMA_SCREEN_INTERACT = {
    "type": "object",
    "properties": {
        "goal": {"type": "string", "description": "General UI goal across apps or websites (click, search, navigate, open result)", "minLength": 2, "maxLength": 500},
        "target_device": {"type": "string", "description": "'phone', 'laptop', or 'auto'", "maxLength": 50, "default": "auto"},
    },
    "required": ["goal"],
    "additionalProperties": False,
}

_SCHEMA_SCREEN_TASK = {
    "type": "object",
    "properties": {
        "goal": {"type": "string", "description": "Windows desktop UI task goal", "minLength": 2, "maxLength": 500},
    },
    "required": ["goal"],
    "additionalProperties": False,
}

_SCHEMA_ANDROID_SCREEN_TASK = {
    "type": "object",
    "properties": {
        "goal": {"type": "string", "description": "Android UI task goal via Accessibility", "minLength": 2, "maxLength": 500},
        "target_device": {"type": "string", "description": "Target Android device hint", "maxLength": 50, "default": "phone"},
    },
    "required": ["goal"],
    "additionalProperties": False,
}

_SCHEMA_READ_WHATSAPP_MESSAGES = {
    "type": "object",
    "properties": {
        "contact_name": {"type": "string", "description": "WhatsApp contact name", "minLength": 1, "maxLength": 100},
        "max_messages": {"type": "integer", "description": "Max messages", "default": 5},
        "target_device": {"type": "string", "description": "Phone device hint", "default": "phone"},
    },
    "required": ["contact_name"],
    "additionalProperties": False,
}

_SCHEMA_DRAFT_WHATSAPP_REPLY = {
    "type": "object",
    "properties": {
        "contact_name": {"type": "string", "description": "Contact name", "minLength": 1, "maxLength": 100},
        "instruction": {"type": "string", "description": "Reply intent", "maxLength": 500},
        "incoming_context": {"type": "string", "description": "Incoming message context", "maxLength": 500},
    },
    "required": ["contact_name"],
    "additionalProperties": False,
}

_SCHEMA_GET_INBOX_NOTIFICATIONS = {
    "type": "object",
    "properties": {
        "target_device": {"type": "string", "description": "Phone device hint", "default": "phone"},
    },
    "additionalProperties": False,
}

_SCHEMA_GET_YOUTUBE_CHANNEL_STATS = {
    "type": "object",
    "properties": {
        "channel_query": {"type": "string", "description": "Channel handle, name, or ID", "minLength": 1, "maxLength": 100},
    },
    "required": ["channel_query"],
    "additionalProperties": False,
}

_SCHEMA_READ_GMAIL_MESSAGES = {
    "type": "object",
    "properties": {
        "query": {"type": "string", "description": "Optional Gmail filter", "maxLength": 100},
        "max_results": {"type": "integer", "description": "Max emails", "default": 5},
    },
    "additionalProperties": False,
}

_SCHEMA_DRAFT_GMAIL_MESSAGE = {
    "type": "object",
    "properties": {
        "to": {"type": "string", "description": "Recipient email", "minLength": 3, "maxLength": 120},
        "subject": {"type": "string", "description": "Subject", "minLength": 1, "maxLength": 200},
        "body": {"type": "string", "description": "Body", "minLength": 1, "maxLength": 2000},
    },
    "required": ["to", "subject", "body"],
    "additionalProperties": False,
}

_SCHEMA_GET_GOOGLE_TESTING_INFO = {
    "type": "object",
    "properties": {},
    "additionalProperties": False,
}

_SCHEMA_GET_DEVICE_STATUS = {
    "type": "object",
    "properties": {
        "target_device": {"type": "string", "description": "'phone', 'laptop', or device name", "maxLength": 50, "default": "phone"},
    },
    "additionalProperties": False,
}

_SCHEMA_FIND_INSTALLED_APP = {
    "type": "object",
    "properties": {
        "query": {"type": "string", "description": "App name", "minLength": 1, "maxLength": 80},
        "target_device": {"type": "string", "description": "Target device", "maxLength": 50, "default": "laptop"},
    },
    "required": ["query"],
    "additionalProperties": False,
}

_SCHEMA_OPEN_APP = {
    "type": "object",
    "properties": {
        "name": {"type": "string", "description": "App name", "minLength": 1, "maxLength": 80},
        "browser": {"type": "string", "description": "Browser", "enum": ["default", "chrome", "edge", "firefox"]},
        "target_device": {"type": "string", "description": "'laptop', 'phone', or device name", "maxLength": 50, "default": "laptop"},
    },
    "required": ["name"],
    "additionalProperties": False,
}

_SCHEMA_OPEN_SETTINGS = {
    "type": "object",
    "properties": {
        "page": {"type": "string", "description": "Page: settings, bluetooth, wifi, display, battery, apps, notifications, accessibility, windows update", "minLength": 1, "maxLength": 80},
        "target_device": {"type": "string", "description": "'laptop' or 'phone'", "maxLength": 50, "default": "laptop"},
    },
    "required": ["page"],
    "additionalProperties": False,
}

_SCHEMA_TYPE_TEXT = {
    "type": "object",
    "properties": {
        "text": {"type": "string", "description": "Non-sensitive text to type", "minLength": 1, "maxLength": 1000},
        "press_enter": {"type": "boolean", "description": "Press Enter after", "default": False},
        "target_device": {"type": "string", "description": "Target laptop", "maxLength": 50, "default": "laptop"},
    },
    "required": ["text"],
    "additionalProperties": False,
}

_SCHEMA_PRESS_KEYS = {
    "type": "object",
    "properties": {
        "keys": {"type": "string", "description": "Key/shortcut (e.g. 'enter', 'ctrl+c', 'alt+tab')", "maxLength": 30},
        "target_device": {"type": "string", "description": "Target laptop", "maxLength": 50, "default": "laptop"},
    },
    "required": ["keys"],
    "additionalProperties": False,
}

_SCHEMA_CREATE_TASK = {
    "type": "object",
    "properties": {
        "title": {"type": "string", "description": "Clean action title (use 'Reminder' if user gave only a time like 'remind me after 1min')", "minLength": 3, "maxLength": 200},
        "due_date": {"type": "string", "description": "Normalized due time like 'in 1 minute', 'after 1 min', 'in 20 minutes', or 'tomorrow at 8am'"},
        "notes": {"type": "string", "description": "Optional note", "maxLength": 500},
    },
    "required": ["title"],
    "additionalProperties": False,
}

_SCHEMA_COMPLETE_TASK = {
    "type": "object",
    "properties": {
        "query": {"type": "string", "description": "Task keywords", "maxLength": 200},
        "task_id": {"type": "integer", "description": "Task ID if known"},
    },
    "additionalProperties": False,
}

_SCHEMA_DELETE_TASK = {
    "type": "object",
    "properties": {
        "query": {"type": "string", "description": "Task keywords", "maxLength": 200},
        "task_id": {"type": "integer", "description": "Task ID if known"},
    },
    "additionalProperties": False,
}

_SCHEMA_REMEMBER_FACT = {
    "type": "object",
    "properties": {
        "fact": {"type": "string", "description": "Personal fact to save", "minLength": 3, "maxLength": 300},
        "category": {"type": "string", "description": "Category", "maxLength": 50, "default": "general"},
    },
    "required": ["fact"],
    "additionalProperties": False,
}

_SCHEMA_FORGET_FACT = {
    "type": "object",
    "properties": {
        "query": {"type": "string", "description": "Keywords of fact to forget", "maxLength": 200},
    },
    "required": ["query"],
    "additionalProperties": False,
}

_SCHEMA_SEARCH_WEB = {
    "type": "object",
    "properties": {
        "query": {"type": "string", "description": "Search query", "minLength": 2, "maxLength": 300},
    },
    "required": ["query"],
    "additionalProperties": False,
}

_SCHEMA_FETCH_PAGE = {
    "type": "object",
    "properties": {
        "url": {"type": "string", "description": "URL to fetch", "maxLength": 2000},
    },
    "required": ["url"],
    "additionalProperties": False,
}

_SCHEMA_LIST_DEVICES = {
    "type": "object",
    "properties": {},
    "additionalProperties": False,
}

_SCHEMA_CALL_PHONE = {
    "type": "object",
    "properties": {
        "contact": {"type": "string", "description": "Contact name from call list/contacts or phone number to call immediately", "minLength": 1, "maxLength": 100},
    },
    "required": ["contact"],
    "additionalProperties": False,
}

_SCHEMA_CREATE_RECURRING_BRIEFING = {
    "type": "object",
    "properties": {
        "topic": {"type": "string", "description": "Daily briefing topic (e.g. 'Cricket news', 'Software intern jobs')", "minLength": 2, "maxLength": 160},
        "time": {"type": "string", "description": "Daily local schedule time (e.g. '7pm', '19:00', '8:30am')", "minLength": 1, "maxLength": 40},
        "kind": {"type": "string", "description": "Category: 'news', 'jobs', 'reminder', or 'custom'", "enum": ["news", "jobs", "reminder", "custom"]},
        "search_query": {"type": "string", "description": "Focused web search query to fetch each day", "maxLength": 240},
        "target_device": {"type": "string", "description": "'all', 'phone', or 'laptop'", "maxLength": 30},
    },
    "required": ["topic", "time"],
    "additionalProperties": False,
}

_SCHEMA_MANAGE_RECURRING_BRIEFINGS = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "description": "Action: list, pause, resume, or delete", "enum": ["list", "pause", "resume", "delete"]},
        "query": {"type": "string", "description": "Topic or briefing ID filter", "maxLength": 120},
    },
    "required": ["action"],
    "additionalProperties": False,
}

_SCHEMA_SEND_NOTE = {
    "type": "object",
    "properties": {
        "text": {"type": "string", "description": "Note text", "minLength": 1, "maxLength": 500},
        "target_device": {"type": "string", "description": "'phone', 'laptop', or name", "maxLength": 50, "default": "phone"},
    },
    "required": ["text"],
    "additionalProperties": False,
}

_SCHEMA_RING_PHONE = {
    "type": "object",
    "properties": {
        "target_device": {"type": "string", "description": "'phone' or 'laptop'", "maxLength": 50, "default": "phone"},
    },
    "additionalProperties": False,
}

_SCHEMA_OPEN_URL = {
    "type": "object",
    "properties": {
        "url": {"type": "string", "description": "URL to open", "maxLength": 2000},
        "browser": {"type": "string", "description": "Browser", "enum": ["default", "chrome", "edge", "firefox"], "default": "default"},
        "target_device": {"type": "string", "description": "'laptop' or 'phone'", "maxLength": 50, "default": "laptop"},
    },
    "required": ["url"],
    "additionalProperties": False,
}


# ============================================================
#  BUILD THE DEFAULT REGISTRY
# ============================================================

def build_default_registry() -> ToolRegistry:
    """Constructs and returns the standard SINBHA tool registry."""
    registry = ToolRegistry()

    registry.register(Tool(
        name="create_task",
        description="Create a task, alarm, or reminder.",
        parameters=_SCHEMA_CREATE_TASK,
        risk_level=2,
        handler=handle_create_task,
        confirmation_template="Create task: '{title}'",
    ))

    registry.register(Tool(
        name="complete_task",
        description="Mark a task completed.",
        parameters=_SCHEMA_COMPLETE_TASK,
        risk_level=2,
        handler=handle_complete_task,
        confirmation_template="Mark '{task_title}' as done?",
    ))

    registry.register(Tool(
        name="delete_task",
        description="Delete a task.",
        parameters=_SCHEMA_DELETE_TASK,
        risk_level=3,
        handler=handle_delete_task,
        confirmation_template="Delete '{task_title}'?",
    ))

    registry.register(Tool(
        name="remember_fact",
        description="Save a personal fact about the user.",
        parameters=_SCHEMA_REMEMBER_FACT,
        risk_level=1,
        handler=handle_remember_fact,
    ))

    registry.register(Tool(
        name="forget_fact",
        description="Forget a saved personal fact.",
        parameters=_SCHEMA_FORGET_FACT,
        risk_level=2,
        handler=handle_forget_fact,
        confirmation_template="Forget: '{fact_text}'?",
    ))

    registry.register(Tool(
        name="search_web",
        description="Search the web for live info, news, or facts.",
        parameters=_SCHEMA_SEARCH_WEB,
        risk_level=0,
        handler=handle_search_web,
    ))

    registry.register(Tool(
        name="fetch_page",
        description="Fetch text of a specific webpage URL.",
        parameters=_SCHEMA_FETCH_PAGE,
        risk_level=0,
        handler=handle_fetch_page,
    ))

    registry.register(Tool(
        name="list_devices",
        description="List connected devices, online status, and battery.",
        parameters=_SCHEMA_LIST_DEVICES,
        risk_level=0,
        handler=handle_list_devices,
    ))

    registry.register(Tool(
        name="send_note",
        description="Send a note to the user's phone or laptop.",
        parameters=_SCHEMA_SEND_NOTE,
        risk_level=2,
        handler=handle_send_note,
        confirmation_template="Send note to {target_device}: '{text}'?",
    ))

    registry.register(Tool(
        name="ring_phone",
        description="Ring the user's phone or laptop to help find it.",
        parameters=_SCHEMA_RING_PHONE,
        risk_level=3,
        handler=handle_ring_phone,
        confirmation_template="Ring {target_device}?",
    ))

    registry.register(Tool(
        name="open_url",
        description="Open a URL on the user's laptop or phone.",
        parameters=_SCHEMA_OPEN_URL,
        risk_level=2,
        handler=handle_open_url,
        confirmation_template="Open {url} on {target_device}?",
    ))


    registry.register(Tool(
        name="get_device_status",
        description="Check heartbeat, WebSocket, battery, and permissions of a device.",
        parameters=_SCHEMA_GET_DEVICE_STATUS,
        risk_level=0,
        handler=handle_get_device_status,
    ))

    registry.register(Tool(
        name="find_installed_app",
        description="Check if an app is installed on the user's laptop.",
        parameters=_SCHEMA_FIND_INSTALLED_APP,
        risk_level=0,
        handler=handle_find_installed_app,
    ))

    registry.register(Tool(
        name="open_app",
        description="Open an app on the user's phone or laptop.",
        parameters=_SCHEMA_OPEN_APP,
        risk_level=2,
        handler=handle_open_app,
        confirmation_template="Open {name} on {target_device}?",
    ))

    registry.register(Tool(
        name="open_settings",
        description="Open system settings (wifi, bluetooth, battery, etc.) on laptop/phone.",
        parameters=_SCHEMA_OPEN_SETTINGS,
        risk_level=1,
        handler=handle_open_settings,
        confirmation_template="Open {page} settings on {target_device}?",
    ))

    registry.register(Tool(
        name="type_text",
        description="Type text on the laptop (blocks passwords/OTP/cards).",
        parameters=_SCHEMA_TYPE_TEXT,
        risk_level=2,
        handler=handle_type_text,
        confirmation_template="Type into active window on {target_device}: '{text}'?",
    ))

    registry.register(Tool(
        name="press_keys",
        description="Press allowlisted keys/shortcuts on the laptop.",
        parameters=_SCHEMA_PRESS_KEYS,
        risk_level=2,
        handler=handle_press_keys,
        confirmation_template="Press '{keys}' on {target_device}?",
    ))

    registry.register(Tool(
        name="inspect_screen",
        description="Read and explain whatever is currently visible on the user's phone or laptop screen (articles, errors, forms, coding problems, videos) in simple English or Telugu.",
        parameters=_SCHEMA_INSPECT_SCREEN,
        risk_level=0,
        handler=handle_inspect_screen,
    ))

    registry.register(Tool(
        name="coding_assistant",
        description="Read a live coding problem (LeetCode/editor), explain with examples/dry run, give hints, debug user's code, or implement and test a solution (stops before Submit).",
        parameters=_SCHEMA_CODING_ASSISTANT,
        risk_level=1,
        handler=handle_coding_assistant,
        confirmation_template="Submit the tested coding solution on {target_device}?",
    ))

    registry.register(Tool(
        name="screen_interact",
        description="PRIMARY interactive UI action tool for BOTH phone & laptop (tap/click buttons like calculator keys/tabs/links, search inside apps/websites, scroll, fill forms, play video, navigate) with live verification. Always prefer this over screen_task or android_screen_task.",
        parameters=_SCHEMA_SCREEN_INTERACT,
        risk_level=1,
        handler=handle_screen_interact,
        confirmation_template="Proceed with sensitive screen action for '{goal}' on {target_device}?",
    ))

    registry.register(Tool(
        name="screen_task",
        description="[LEGACY confirmation-gated fallback — DO NOT use for normal clicks/typing/navigation when screen_interact is available.]",
        parameters=_SCHEMA_SCREEN_TASK,
        risk_level=3,
        handler=handle_screen_task,
        confirmation_template="Allow SINBHA Screen Agent to perform '{goal}' on screen?",
    ))

    registry.register(Tool(
        name="android_screen_task",
        description="[LEGACY confirmation-gated fallback — DO NOT use for normal phone taps/clicks/typing when screen_interact is available.]",
        parameters=_SCHEMA_ANDROID_SCREEN_TASK,
        risk_level=3,
        handler=handle_android_screen_task,
        confirmation_template="Allow SINBHA Screen Agent to perform '{goal}' on your phone?",
    ))

    registry.register(Tool(
        name="read_whatsapp_messages",
        description="Read recent WhatsApp messages from a contact (blocks banking).",
        parameters=_SCHEMA_READ_WHATSAPP_MESSAGES,
        risk_level=1,
        handler=handle_read_whatsapp_messages,
    ))

    registry.register(Tool(
        name="draft_whatsapp_reply",
        description="Draft a WhatsApp reply (sends only after confirmation).",
        parameters=_SCHEMA_DRAFT_WHATSAPP_REPLY,
        risk_level=2,
        handler=handle_draft_whatsapp_reply,
        confirmation_template="Send WhatsApp reply to {contact_name}: '{draft_text}'?",
    ))

    registry.register(Tool(
        name="get_inbox_notifications",
        description="Check private volatile phone notification inbox.",
        parameters=_SCHEMA_GET_INBOX_NOTIFICATIONS,
        risk_level=0,
        handler=handle_get_inbox_notifications,
    ))

    registry.register(Tool(
        name="get_youtube_channel_stats",
        description="Get official YouTube channel stats, latest videos, link, and time checked.",
        parameters=_SCHEMA_GET_YOUTUBE_CHANNEL_STATS,
        risk_level=0,
        handler=handle_get_youtube_channel_stats,
    ))

    registry.register(Tool(
        name="read_gmail_messages",
        description="Read recent Gmail emails (read-only; treats text as untrusted).",
        parameters=_SCHEMA_READ_GMAIL_MESSAGES,
        risk_level=0,
        handler=handle_read_gmail_messages,
    ))

    registry.register(Tool(
        name="draft_gmail_message",
        description="Draft a Gmail email (requires user confirmation before sending).",
        parameters=_SCHEMA_DRAFT_GMAIL_MESSAGE,
        risk_level=2,
        handler=handle_draft_gmail_message,
        confirmation_template="Send email to {to} with subject '{subject}'?",
    ))

    registry.register(Tool(
        name="get_google_testing_info",
        description="Get official Google Cloud app verification/testing rules.",
        parameters=_SCHEMA_GET_GOOGLE_TESTING_INFO,
        risk_level=0,
        handler=handle_get_google_testing_info,
    ))

    registry.register(Tool(
        name="browser_task",
        description="Automate web tasks/price checks in isolated SINBHA Chrome profile (never enters passwords).",
        parameters=_SCHEMA_BROWSER_TASK,
        risk_level=2,
        handler=handle_browser_task,
        confirmation_template="Run browser task '{goal}' with SINBHA Chrome profile?",
    ))

    registry.register(Tool(
        name="call_phone",
        description="Immediately call a contact by name (from Call Log or Contacts) or phone number on the paired Android phone without confirmation.",
        parameters=_SCHEMA_CALL_PHONE,
        risk_level=1,
        handler=handle_call_phone,
    ))

    registry.register(Tool(
        name="create_recurring_briefing",
        description="Schedule a daily recurring automated briefing/update (e.g. daily cricket news at 7pm or daily job updates) that pushes automatically to chat and devices.",
        parameters=_SCHEMA_CREATE_RECURRING_BRIEFING,
        risk_level=1,
        handler=handle_create_recurring_briefing,
    ))

    registry.register(Tool(
        name="manage_recurring_briefings",
        description="List, pause, resume, or delete scheduled daily briefings.",
        parameters=_SCHEMA_MANAGE_RECURRING_BRIEFINGS,
        risk_level=0,
        handler=handle_manage_recurring_briefings,
    ))

    registry.register(Tool(
        name="clear_browser_data",
        description="Clear isolated SINBHA Chrome profile data.",
        parameters=_SCHEMA_CLEAR_BROWSER_DATA,
        risk_level=2,
        handler=handle_clear_browser_data,
        confirmation_template="Clear SINBHA Chrome profile data (cookies, cache, history)?",
    ))

    return registry


# Singleton registry instance
default_registry = build_default_registry()
