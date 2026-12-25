"""
SINBHA Native MongoDB Atlas Database Backend
Drop-in parity implementation for app/database.py using PyMongo.

Guarantees:
- TLS/SSL verified via certifi for MongoDB Atlas (mongodb+srv:// and mongodb://?tls=true).
- Atomic integer auto-increment IDs via `counters` collection for full API compatibility.
- Timezone-aware UTC datetimes everywhere.
- Fernet encryption at rest for messages, facts, and device command payloads.
- Argon2 password hashing.
- Full unique and compound indexes created idempotently on init_db().
- Zero sensitive content logged.
"""

import os
import re
import json
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Optional, List, Dict, Any, Tuple
from urllib.parse import urlparse

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError, VerificationError
from pymongo import MongoClient, ASCENDING, DESCENDING, ReturnDocument
from pymongo.errors import DuplicateKeyError
import certifi

from app.crypto import encrypt_text, decrypt_text

ph = PasswordHasher()

MAX_DEVICE_TOKEN_LIFETIME_DAYS = 180
VALID_PLATFORMS = {"windows", "android", "ios", "macos", "linux", "web", "desktop"}

_client: Optional[MongoClient] = None
_db = None
_db_name: str = "sinbha"
_current_uri: str = ""

_ID_BLOCK_SIZE = 25
_id_lock = threading.Lock()
_id_pools: Dict[str, List[int]] = {}  # counter_name -> [next_val, max_val]

_SESSION_CACHE_TTL = 8.0
_session_cache_lock = threading.Lock()
_session_cache: Dict[str, Tuple[float, dict]] = {}  # token -> (cached_at, user_dict)

_GLOBAL_COUNT_TTL = 20.0
_global_count_lock = threading.Lock()
_global_count_cache: Optional[Tuple[float, str, int]] = None  # (cached_at, utc_day, count)


def _clear_runtime_caches():
    global _global_count_cache
    with _id_lock:
        _id_pools.clear()
    with _session_cache_lock:
        _session_cache.clear()
    with _global_count_lock:
        _global_count_cache = None


def _invalidate_session_cache(token: Optional[str] = None, user_id: Optional[int] = None):
    with _session_cache_lock:
        if token is not None:
            _session_cache.pop(token, None)
        if user_id is not None:
            dead = [k for k, (_, u) in _session_cache.items() if u.get("id") == user_id]
            for k in dead:
                _session_cache.pop(k, None)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _iso(dt: Optional[datetime]) -> Optional[str]:
    u = _as_utc(dt)
    return u.isoformat() if u else None


def hash_password(password: str) -> str:
    return ph.hash(password)


def verify_password(hash_str: str, password: str) -> bool:
    try:
        return ph.verify(hash_str, password)
    except (VerifyMismatchError, VerificationError, Exception):
        return False


def _extract_db_name(uri: str) -> str:
    explicit = os.getenv("MONGODB_DB_NAME", "").strip()
    if explicit:
        return explicit
    try:
        parsed = urlparse(uri)
        path = (parsed.path or "").lstrip("/").strip()
        if path and "/" not in path:
            return path
    except Exception:
        pass
    return "sinbha"


def is_mongodb_url(url: str) -> bool:
    u = (url or "").strip().lower()
    return u.startswith("mongodb://") or u.startswith("mongodb+srv://")


def configure_mongo(uri: str, db_name: Optional[str] = None) -> None:
    global _client, _db, _db_name, _current_uri
    if _client is not None and uri == _current_uri and (db_name is None or db_name == _db_name):
        return
    if _client is not None:
        try:
            _client.close()
        except Exception:
            pass
    _current_uri = uri
    _db_name = db_name or _extract_db_name(uri)
    kwargs: Dict[str, Any] = {
        "serverSelectionTimeoutMS": 10000,
        "connectTimeoutMS": 10000,
        "maxPoolSize": 20,
        "tz_aware": True,
    }
    if uri.lower().startswith("mongodb+srv://") or "tls=true" in uri.lower() or "ssl=true" in uri.lower():
        kwargs["tlsCAFile"] = certifi.where()
    _client = MongoClient(uri, **kwargs)
    _db = _client[_db_name]
    _clear_runtime_caches()


def set_mongo_client(client, db_name: str = "sinbha_test") -> None:
    """Injects a custom MongoClient (used by hermetic unit tests with mongomock)."""
    global _client, _db, _db_name, _current_uri
    _client = client
    _db_name = db_name
    _current_uri = "injected://"
    _db = client[db_name]
    _clear_runtime_caches()


def get_db():
    global _db
    if _db is None:
        uri = os.getenv("DATABASE_URL", "").strip()
        if not is_mongodb_url(uri):
            raise RuntimeError("MongoDB URI is not configured in DATABASE_URL.")
        configure_mongo(uri)
    return _db


def _next_id(counter_name: str) -> int:
    with _id_lock:
        pool = _id_pools.get(counter_name)
        if pool and pool[0] <= pool[1]:
            val = pool[0]
            pool[0] += 1
            return val
        db = get_db()
        doc = db.counters.find_one_and_update(
            {"_id": counter_name},
            {"$inc": {"seq": _ID_BLOCK_SIZE}},
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        hi = int(doc["seq"])
        lo = hi - _ID_BLOCK_SIZE + 1
        _id_pools[counter_name] = [lo + 1, hi]
        return lo


def init_db() -> None:
    """Creates all unique and compound indexes idempotently."""
    db = get_db()
    db.users.create_index([("id", ASCENDING)], unique=True)
    db.users.create_index([("email", ASCENDING)], unique=True)
    db.users.create_index([("verification_token", ASCENDING)], sparse=True)
    db.users.create_index([("reset_token", ASCENDING)], sparse=True)

    db.sessions.create_index([("session_token", ASCENDING)], unique=True)
    db.sessions.create_index([("user_id", ASCENDING)])

    db.device_tokens.create_index([("device_token", ASCENDING)], unique=True)
    db.device_tokens.create_index([("user_id", ASCENDING), ("device_id", ASCENDING)])

    db.login_attempts.create_index([("identifier", ASCENDING)], unique=True)

    db.user_settings.create_index([("user_id", ASCENDING), ("key", ASCENDING)], unique=True)

    db.messages.create_index([("id", ASCENDING)], unique=True)
    db.messages.create_index([("user_id", ASCENDING), ("timestamp", DESCENDING)])
    db.messages.create_index([("role", ASCENDING), ("timestamp", DESCENDING)])
    db.messages.create_index([("user_id", ASCENDING), ("role", ASCENDING), ("timestamp", DESCENDING)])

    db.tasks.create_index([("id", ASCENDING)], unique=True)
    db.tasks.create_index([("user_id", ASCENDING), ("status", ASCENDING)])
    db.tasks.create_index([("user_id", ASCENDING), ("due_date", ASCENDING)])

    db.facts.create_index([("id", ASCENDING)], unique=True)
    db.facts.create_index([("user_id", ASCENDING)])

    db.audit_log.create_index([("id", ASCENDING)], unique=True)
    db.audit_log.create_index([("user_id", ASCENDING), ("timestamp", DESCENDING)])

    db.pending_actions.create_index([("id", ASCENDING)], unique=True)
    db.pending_actions.create_index([("user_id", ASCENDING), ("id", DESCENDING)])

    db.devices.create_index([("id", ASCENDING)], unique=True)
    db.devices.create_index([("device_id", ASCENDING)], unique=True)
    db.devices.create_index([("user_id", ASCENDING), ("status", ASCENDING)])
    db.devices.create_index([("first_device_token", ASCENDING)], sparse=True)

    db.device_commands.create_index([("id", ASCENDING)], unique=True)
    db.device_commands.create_index([("user_id", ASCENDING), ("target_device", ASCENDING), ("status", ASCENDING)])
    db.device_commands.create_index([("expires_at", ASCENDING)])

    db.search_cache.create_index([("query_hash", ASCENDING)], unique=True)
    db.search_cache.create_index([("expires_at", ASCENDING)])

    db.search_usage_log.create_index([("user_id", ASCENDING), ("timestamp", DESCENDING)])


def ping_database() -> bool:
    try:
        db = get_db()
        res = db.command("ping")
        return bool(res and res.get("ok") == 1)
    except Exception:
        return False


# ----------------- Audit -----------------

def log_audit(user_id: Optional[int], action: str, details: str = "", session=None):
    try:
        db = get_db()
        db.audit_log.insert_one({
            "id": _next_id("audit_log"),
            "user_id": user_id,
            "action": action,
            "details": details,
            "timestamp": utc_now(),
        })
    except Exception as e:
        print(f"[Audit Error] {e}")


def get_audit_logs(user_id: int, limit: int = 50) -> list:
    db = get_db()
    docs = list(
        db.audit_log.find({"user_id": user_id})
        .sort([("timestamp", DESCENDING), ("id", DESCENDING)])
        .limit(int(limit))
    )
    return [
        {
            "id": d["id"],
            "action": d["action"],
            "details": d.get("details"),
            "timestamp": _iso(d.get("timestamp")) or "",
        }
        for d in docs
    ]


# ----------------- Auth & Users -----------------

def get_user_count() -> int:
    return int(get_db().users.count_documents({}))


def check_login_rate_limit(identifier: str) -> Tuple[bool, int]:
    clean_id = identifier.strip().lower()
    attempt = get_db().login_attempts.find_one({"identifier": clean_id})
    if not attempt:
        return False, 0
    locked = _as_utc(attempt.get("locked_until"))
    now = utc_now()
    if locked and now < locked:
        return True, max(1, int((locked - now).total_seconds()))
    return False, 0


def record_failed_login(identifier: str) -> int:
    clean_id = identifier.strip().lower()
    now = utc_now()
    db = get_db()
    doc = db.login_attempts.find_one_and_update(
        {"identifier": clean_id},
        {"$inc": {"failed_count": 1}, "$set": {"last_attempt": now}},
        upsert=True,
        return_document=ReturnDocument.AFTER,
    )
    count = int(doc.get("failed_count", 1))
    if count >= 5:
        db.login_attempts.update_one(
            {"identifier": clean_id},
            {"$set": {"locked_until": now + timedelta(minutes=15)}},
        )
    return count


def clear_failed_logins(identifier: str):
    get_db().login_attempts.delete_one({"identifier": identifier.strip().lower()})


def create_user(
    email: str,
    password: str,
    is_18: bool = True,
    agreed_terms: bool = True,
    timezone_name: str = "UTC",
    is_verified: bool = True,
) -> dict:
    clean_email = email.strip().lower()
    if not clean_email or "@" not in clean_email or "." not in clean_email:
        raise ValueError("Please provide a valid email address.")
    if len(password) < 8:
        raise ValueError("Password must be at least 8 characters long.")
    if not is_18:
        raise ValueError("You must be 18 or older to create an account.")
    if not agreed_terms:
        raise ValueError("You must agree to the Terms and Privacy Policy.")

    db = get_db()
    if db.users.find_one({"email": clean_email}, {"_id": 1}):
        raise ValueError("An account with this email already exists. Please log in.")

    is_first_user = (db.users.find_one({}, {"_id": 1}) is None)
    is_admin = 1 if is_first_user else 0
    now = utc_now()
    verify_token = secrets.token_urlsafe(32) if not is_verified else None
    verify_expires = (now + timedelta(hours=24)) if not is_verified else None
    user_id = _next_id("users")

    doc = {
        "id": user_id,
        "email": clean_email,
        "password_hash": hash_password(password),
        "is_admin": is_admin,
        "emergency_stopped": 0,
        "timezone": timezone_name or "UTC",
        "created_at": now,
        "is_verified": bool(is_verified),
        "verification_token": verify_token,
        "verification_token_expires_at": verify_expires,
        "reset_token": None,
        "reset_token_expires_at": None,
    }
    try:
        db.users.insert_one(doc)
    except DuplicateKeyError:
        raise ValueError("An account with this email already exists. Please log in.")

    if is_first_user:
        for coll in (db.messages, db.tasks, db.facts, db.audit_log, db.pending_actions):
            coll.update_many({"user_id": None}, {"$set": {"user_id": user_id}})

    defaults = {
        "persistence": "normal",
        "quiet_hours_enabled": "true",
        "quiet_hours_start": "22:00",
        "quiet_hours_end": "08:00",
        "country": "US",
        "timezone": timezone_name or "UTC",
        "web_search_enabled": "true",
    }
    db.user_settings.insert_many(
        [{"user_id": user_id, "key": k, "value": str(v), "updated_at": now} for k, v in defaults.items()]
    )

    log_audit(user_id, "USER_SIGNUP", f"New account registered: '{clean_email}' (Admin: {bool(is_admin)})")
    if is_first_user:
        log_audit(user_id, "DATA_MIGRATED", f"Migrated pre-existing local data to first user #{user_id}")

    return {
        "id": user_id,
        "email": clean_email,
        "is_admin": bool(is_admin),
        "emergency_stopped": False,
        "timezone": timezone_name or "UTC",
        "is_verified": bool(is_verified),
        "verification_token": verify_token,
    }


def authenticate_user(email: str, password: str, client_ip: str = "") -> dict:
    clean_email = email.strip().lower()
    clean_ip = (client_ip or "").strip().lower()
    ids = [clean_email] + ([clean_ip] if clean_ip and clean_ip != clean_email else [])
    db = get_db()
    attempt_docs = list(db.login_attempts.find({"identifier": {"$in": ids}}))
    now = utc_now()
    for att in attempt_docs:
        locked = _as_utc(att.get("locked_until"))
        if locked and now < locked:
            mins = max(1, (max(1, int((locked - now).total_seconds())) + 59) // 60)
            if att.get("identifier") == clean_ip and clean_ip != clean_email:
                raise ValueError(f"Too many failed attempts from your connection. Please wait {mins} minutes.")
            raise ValueError(f"Too many failed login attempts. Please try again after {mins} minutes.")

    user = db.users.find_one({"email": clean_email})
    if not user or not verify_password(user["password_hash"], password):
        record_failed_login(clean_email)
        if client_ip:
            record_failed_login(client_ip)
        raise ValueError("Invalid email or password.")

    if attempt_docs:
        db.login_attempts.delete_many({"identifier": {"$in": ids}})

    log_audit(user["id"], "USER_LOGIN", f"User '{clean_email}' successfully logged in.")
    return {
        "id": user["id"],
        "email": user["email"],
        "is_admin": bool(user.get("is_admin")),
        "emergency_stopped": bool(user.get("emergency_stopped")),
        "timezone": user.get("timezone") or "UTC",
        "is_verified": bool(user.get("is_verified")),
    }


def create_session(user_id: int) -> str:
    token = secrets.token_urlsafe(48)
    now = utc_now()
    get_db().sessions.insert_one({
        "id": _next_id("sessions"),
        "session_token": token,
        "user_id": user_id,
        "expires_at": now + timedelta(days=14),
        "created_at": now,
    })
    return token


def get_user_by_session(token: str) -> Optional[dict]:
    if not token:
        return None
    now_mono = time.monotonic()
    with _session_cache_lock:
        cached = _session_cache.get(token)
        if cached and (now_mono - cached[0]) < _SESSION_CACHE_TTL:
            return dict(cached[1])
    db = get_db()
    sess = db.sessions.find_one({"session_token": token})
    if not sess:
        _invalidate_session_cache(token=token)
        return None
    exp = _as_utc(sess.get("expires_at"))
    if exp and utc_now() > exp:
        db.sessions.delete_one({"session_token": token})
        _invalidate_session_cache(token=token)
        return None
    user = db.users.find_one({"id": sess["user_id"]})
    if not user:
        _invalidate_session_cache(token=token)
        return None
    res = {
        "id": user["id"],
        "email": user["email"],
        "is_admin": bool(user.get("is_admin")),
        "emergency_stopped": bool(user.get("emergency_stopped")),
        "timezone": user.get("timezone") or "UTC",
        "is_verified": bool(user.get("is_verified")),
    }
    with _session_cache_lock:
        if len(_session_cache) > 512:
            _session_cache.clear()
        _session_cache[token] = (now_mono, dict(res))
    return res


def delete_session(token: str):
    if token:
        _invalidate_session_cache(token=token)
        get_db().sessions.delete_one({"session_token": token})


def delete_all_user_sessions(user_id: int):
    _invalidate_session_cache(user_id=user_id)
    get_db().sessions.delete_many({"user_id": user_id})


# ----------------- Email Verification & Password Reset -----------------

def is_user_verified(user_id: int) -> bool:
    if os.getenv("SKIP_EMAIL_VERIFICATION", "false").lower() == "true":
        return True
    user = get_db().users.find_one({"id": user_id})
    return bool(user.get("is_verified")) if user else False


def create_email_verification_token(user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    res = get_db().users.update_one(
        {"id": user_id},
        {"$set": {"verification_token": token, "verification_token_expires_at": utc_now() + timedelta(hours=24)}},
    )
    if res.matched_count == 0:
        raise ValueError("User not found.")
    return token


def verify_email_with_token(token: str) -> Tuple[bool, str, Optional[int]]:
    if not token or not token.strip():
        return False, "Verification token is required.", None
    db = get_db()
    user = db.users.find_one({"verification_token": token.strip()})
    if not user:
        return False, "Invalid or expired verification link.", None
    exp = _as_utc(user.get("verification_token_expires_at"))
    if exp and utc_now() > exp:
        return False, "Verification link has expired. Please request a new one.", None
    db.users.update_one(
        {"id": user["id"]},
        {"$set": {"is_verified": True, "verification_token": None, "verification_token_expires_at": None}},
    )
    _invalidate_session_cache(user_id=user["id"])
    log_audit(user["id"], "EMAIL_VERIFIED", f"Email '{user['email']}' verified successfully.")
    return True, "Email verified successfully!", user["id"]


def create_password_reset_token(email: str) -> Optional[Tuple[str, int]]:
    db = get_db()
    user = db.users.find_one({"email": email.strip().lower()})
    if not user:
        return None
    token = secrets.token_urlsafe(32)
    db.users.update_one(
        {"id": user["id"]},
        {"$set": {"reset_token": token, "reset_token_expires_at": utc_now() + timedelta(minutes=30)}},
    )
    return token, user["id"]


def reset_password_with_token(token: str, new_password: str) -> Tuple[bool, str, Optional[int], Optional[str]]:
    if not token or not token.strip():
        return False, "Reset token is required.", None, None
    if len(new_password) < 8:
        return False, "Password must be at least 8 characters long.", None, None
    db = get_db()
    user = db.users.find_one({"reset_token": token.strip()})
    if not user:
        return False, "Invalid or expired password reset link.", None, None
    exp = _as_utc(user.get("reset_token_expires_at"))
    if exp and utc_now() > exp:
        return False, "Password reset link has expired. Please request a new one.", None, None
    db.users.update_one(
        {"id": user["id"]},
        {"$set": {"password_hash": hash_password(new_password), "reset_token": None, "reset_token_expires_at": None}},
    )
    u_id = user["id"]
    u_email = user["email"]
    log_audit(u_id, "PASSWORD_RESET_SUCCESS", f"Password for '{u_email}' was reset via email token.")
    delete_all_user_sessions(u_id)
    revoke_user_device_tokens(u_id)
    revoke_device_command_tokens(u_id)
    return True, "Password reset successfully.", u_id, u_email


def create_first_device_token(user_id: int, device_id: str) -> str:
    token = secrets.token_urlsafe(32)
    res = get_db().devices.update_one(
        {"user_id": user_id, "device_id": device_id},
        {"$set": {"first_device_token": token, "first_device_token_expires_at": utc_now() + timedelta(minutes=15)}},
    )
    if res.matched_count == 0:
        raise ValueError("Device not found.")
    return token


def confirm_first_device_token(token: str) -> Tuple[bool, str, Optional[dict]]:
    if not token or not token.strip():
        return False, "Confirmation token is required.", None
    db = get_db()
    dev = db.devices.find_one({"first_device_token": token.strip()})
    if not dev:
        return False, "Invalid or expired first-device confirmation link.", None
    exp = _as_utc(dev.get("first_device_token_expires_at"))
    if exp and utc_now() > exp:
        return False, "First-device confirmation link has expired.", None
    updated = db.devices.find_one_and_update(
        {"id": dev["id"]},
        {"$set": {
            "status": "trusted",
            "first_device_token": None,
            "first_device_token_expires_at": None,
            "pairing_code": None,
            "pairing_expires_at": None,
            "pairing_attempts": 0,
        }},
        return_document=ReturnDocument.AFTER,
    )
    log_audit(dev["user_id"], "FIRST_DEVICE_EMAIL_CONFIRMED", f"First device '{dev['name']}' ({dev['device_id']}) confirmed via email.")
    return True, "First device confirmed and trusted successfully!", _device_to_dict(updated)


# ----------------- Device Tokens -----------------

def create_device_token(user_id: int, device_name: str = "Android Companion", days_valid: int = 30) -> dict:
    token = f"snb_dev_{secrets.token_urlsafe(40)}"
    now = utc_now()
    expires_at = min(now + timedelta(days=days_valid), now + timedelta(days=MAX_DEVICE_TOKEN_LIFETIME_DAYS))
    get_db().device_tokens.insert_one({
        "id": _next_id("device_tokens"),
        "device_token": token,
        "user_id": user_id,
        "device_id": None,
        "device_name": device_name,
        "scope": "reminders_only",
        "expires_at": expires_at,
        "created_at": now,
        "last_used_at": None,
    })
    return {
        "device_token": token,
        "expires_at": expires_at.isoformat(),
        "scope": "reminders_only",
        "device_name": device_name,
    }


def _check_and_renew_token_doc(dt: dict, days: int = 30) -> Optional[datetime]:
    db = get_db()
    now = utc_now()
    created = _as_utc(dt.get("created_at"))
    max_limit = (created + timedelta(days=MAX_DEVICE_TOKEN_LIFETIME_DAYS)) if created else (now + timedelta(days=MAX_DEVICE_TOKEN_LIFETIME_DAYS))
    if now > max_limit:
        db.device_tokens.delete_one({"device_token": dt["device_token"]})
        return None
    exp = _as_utc(dt.get("expires_at"))
    if exp and now > exp:
        db.device_tokens.delete_one({"device_token": dt["device_token"]})
        return None
    new_exp = min(now + timedelta(days=days), max_limit)
    db.device_tokens.update_one(
        {"device_token": dt["device_token"]},
        {"$set": {"last_used_at": now, "expires_at": new_exp}},
    )
    return new_exp


def get_user_by_device_token(token: str) -> Optional[dict]:
    if not token or not token.startswith("snb_dev_"):
        return None
    db = get_db()
    dt = db.device_tokens.find_one({"device_token": token})
    if not dt:
        return None
    new_exp = _check_and_renew_token_doc(dt, days=30)
    if not new_exp:
        return None
    user = db.users.find_one({"id": dt["user_id"]})
    if not user:
        return None
    return {
        "id": user["id"],
        "email": user["email"],
        "is_admin": bool(user.get("is_admin")),
        "emergency_stopped": bool(user.get("emergency_stopped")),
        "timezone": user.get("timezone") or "UTC",
        "token_scope": dt.get("scope", "reminders_only"),
        "is_device_token": True,
        "device_name": dt.get("device_name", "Android Companion"),
        "expires_at": new_exp.isoformat(),
    }


def renew_device_token(token: str, days: int = 30) -> Optional[dict]:
    if not token or not token.startswith("snb_dev_"):
        return None
    dt = get_db().device_tokens.find_one({"device_token": token})
    if not dt:
        return None
    new_exp = _check_and_renew_token_doc(dt, days=days)
    if not new_exp:
        return None
    return {
        "device_token": dt["device_token"],
        "expires_at": new_exp.isoformat(),
        "device_name": dt.get("device_name", "Android Companion"),
    }


def revoke_device_token(token: str):
    if token:
        get_db().device_tokens.delete_one({"device_token": token})


def revoke_user_device_tokens(user_id: int):
    get_db().device_tokens.delete_many({"user_id": user_id})


def create_device_command_token(user_id: int, device_id: str, device_name: str = "Android Companion", days_valid: int = 30) -> dict:
    token = f"snb_cmd_{secrets.token_urlsafe(40)}"
    now = utc_now()
    expires_at = min(now + timedelta(days=days_valid), now + timedelta(days=MAX_DEVICE_TOKEN_LIFETIME_DAYS))
    clean_dev_id = device_id.strip() if device_id else None
    db = get_db()
    if clean_dev_id:
        db.device_tokens.delete_many({"user_id": user_id, "device_id": clean_dev_id, "scope": "command_only"})
    db.device_tokens.insert_one({
        "id": _next_id("device_tokens"),
        "device_token": token,
        "user_id": user_id,
        "device_id": clean_dev_id,
        "device_name": device_name,
        "scope": "command_only",
        "expires_at": expires_at,
        "created_at": now,
        "last_used_at": None,
    })
    return {
        "command_token": token,
        "expires_at": expires_at.isoformat(),
        "scope": "command_only",
        "device_id": clean_dev_id,
        "device_name": device_name,
    }


def get_user_by_command_token(token: str) -> Optional[dict]:
    if not token or not token.startswith("snb_cmd_"):
        return None
    db = get_db()
    dt = db.device_tokens.find_one({"device_token": token})
    if not dt or dt.get("scope") != "command_only":
        return None
    if dt.get("device_id"):
        dev = db.devices.find_one({"user_id": dt["user_id"], "device_id": dt["device_id"]})
        if dev and dev.get("status") == "revoked":
            return None
    new_exp = _check_and_renew_token_doc(dt, days=30)
    if not new_exp:
        return None
    user = db.users.find_one({"id": dt["user_id"]})
    if not user:
        return None
    return {
        "id": user["id"],
        "email": user["email"],
        "is_admin": bool(user.get("is_admin")),
        "emergency_stopped": bool(user.get("emergency_stopped")),
        "timezone": user.get("timezone") or "UTC",
        "token_scope": "command_only",
        "is_device_token": True,
        "is_command_token": True,
        "device_id": dt.get("device_id"),
        "device_name": dt.get("device_name", "Android Companion"),
        "expires_at": new_exp.isoformat(),
    }


def renew_device_command_token(token: str, days: int = 30) -> Optional[dict]:
    if not token or not token.startswith("snb_cmd_"):
        return None
    dt = get_db().device_tokens.find_one({"device_token": token})
    if not dt or dt.get("scope") != "command_only":
        return None
    new_exp = _check_and_renew_token_doc(dt, days=days)
    if not new_exp:
        return None
    return {
        "command_token": dt["device_token"],
        "expires_at": new_exp.isoformat(),
        "device_id": dt.get("device_id"),
        "device_name": dt.get("device_name", "Android Companion"),
    }


def revoke_device_command_token(token: str):
    if token:
        get_db().device_tokens.delete_one({"device_token": token})


def revoke_device_command_tokens(user_id: int, device_id: Optional[str] = None):
    q: Dict[str, Any] = {"user_id": user_id, "scope": "command_only"}
    if device_id:
        q["device_id"] = device_id.strip()
    get_db().device_tokens.delete_many(q)


def verify_user_password(user_id: int, password: str) -> bool:
    user = get_db().users.find_one({"id": user_id})
    return verify_password(user["password_hash"], password) if user else False


def change_user_password(user_id: int, old_password: str, new_password: str) -> None:
    if len(new_password) < 8:
        raise ValueError("New password must be at least 8 characters long.")
    db = get_db()
    user = db.users.find_one({"id": user_id})
    if not user:
        raise ValueError("User not found.")
    if not verify_password(user["password_hash"], old_password):
        raise ValueError("Current password is incorrect.")
    db.users.update_one({"id": user_id}, {"$set": {"password_hash": hash_password(new_password)}})
    db.sessions.delete_many({"user_id": user_id})
    db.device_tokens.delete_many({"user_id": user_id})
    _invalidate_session_cache(user_id=user_id)
    log_audit(user_id, "PASSWORD_CHANGED", "Password successfully updated; all sessions and device tokens invalidated.")


def delete_user_account(user_id: int):
    _invalidate_session_cache(user_id=user_id)
    db = get_db()
    user = db.users.find_one({"id": user_id})
    if user:
        db.login_attempts.delete_many({"identifier": user["email"]})
    for coll in (db.sessions, db.device_tokens, db.user_settings, db.messages, db.tasks, db.facts, db.pending_actions, db.audit_log, db.devices, db.device_commands):
        coll.delete_many({"user_id": user_id})
    db.users.delete_one({"id": user_id})


def export_user_data(user_id: int) -> dict:
    user = get_db().users.find_one({"id": user_id})
    if not user:
        raise ValueError("User not found.")
    settings = get_all_settings(user_id)
    messages = get_all_messages(user_id)
    facts = get_all_facts(user_id)
    tasks = get_all_tasks(user_id)
    log_audit(user_id, "DATA_EXPORTED", "User requested full personal data archive download.")
    return {
        "app": "SINBHA",
        "export_version": "1.0",
        "exported_at": utc_now().isoformat(),
        "user": {
            "id": user["id"],
            "email": user["email"],
            "timezone": user.get("timezone", "UTC"),
            "is_admin": bool(user.get("is_admin")),
            "created_at": _iso(user.get("created_at")),
        },
        "settings": settings,
        "messages": messages,
        "facts": facts,
        "tasks": tasks,
    }


# ----------------- Messages (Encrypted) -----------------

def get_user_today_message_count(user_id: int) -> int:
    today_start = utc_now().replace(hour=0, minute=0, second=0, microsecond=0)
    return int(get_db().messages.count_documents({"user_id": user_id, "role": "user", "timestamp": {"$gte": today_start}}))


def get_global_today_message_count() -> int:
    global _global_count_cache
    now_mono = time.monotonic()
    day_key = utc_now().strftime("%Y-%m-%d")
    with _global_count_lock:
        if _global_count_cache and _global_count_cache[1] == day_key and (now_mono - _global_count_cache[0]) < _GLOBAL_COUNT_TTL:
            return _global_count_cache[2]
    today_start = utc_now().replace(hour=0, minute=0, second=0, microsecond=0)
    cnt = int(get_db().messages.count_documents({"role": "user", "timestamp": {"$gte": today_start}}))
    with _global_count_lock:
        _global_count_cache = (now_mono, day_key, cnt)
    return cnt


def save_message(user_id: int, role: str, content: str) -> dict:
    global _global_count_cache
    msg_id = _next_id("messages")
    get_db().messages.insert_one({
        "id": msg_id,
        "user_id": user_id,
        "role": role,
        "content": encrypt_text(content),
        "timestamp": utc_now(),
    })
    if role == "user":
        day_key = utc_now().strftime("%Y-%m-%d")
        with _global_count_lock:
            if _global_count_cache and _global_count_cache[1] == day_key:
                _global_count_cache = (_global_count_cache[0], day_key, _global_count_cache[2] + 1)
    return {"id": msg_id, "user_id": user_id, "role": role, "content": content}


def update_message(user_id: int, message_id: int, new_content: str) -> bool:
    res = get_db().messages.update_one(
        {"id": message_id, "user_id": user_id},
        {"$set": {"content": encrypt_text(new_content)}},
    )
    return res.matched_count > 0


def update_latest_assistant_message(user_id: int, append_text: str) -> Optional[dict]:
    db = get_db()
    msg = db.messages.find_one(
        {"user_id": user_id, "role": "assistant"},
        sort=[("timestamp", DESCENDING), ("id", DESCENDING)],
    )
    if not msg:
        return None
    current = decrypt_text(msg["content"])
    if append_text not in current:
        updated = f"{current}\n\n{append_text}".strip()
        db.messages.update_one({"id": msg["id"]}, {"$set": {"content": encrypt_text(updated)}})
        return {"id": msg["id"], "role": "assistant", "content": updated}
    return {"id": msg["id"], "role": "assistant", "content": current}


def get_recent_messages(user_id: int, limit: int = 20) -> list:
    docs = list(
        get_db().messages.find({"user_id": user_id})
        .sort([("timestamp", DESCENDING), ("id", DESCENDING)])
        .limit(int(limit))
    )
    return [
        {
            "id": m["id"],
            "role": m["role"],
            "content": decrypt_text(m["content"]),
            "timestamp": _iso(m.get("timestamp")) or "",
        }
        for m in reversed(docs)
    ]


def get_all_messages(user_id: int) -> list:
    docs = list(
        get_db().messages.find({"user_id": user_id})
        .sort([("timestamp", ASCENDING), ("id", ASCENDING)])
    )
    return [
        {
            "id": m["id"],
            "role": m["role"],
            "content": decrypt_text(m["content"]),
            "timestamp": _iso(m.get("timestamp")) or "",
        }
        for m in docs
    ]


# ----------------- Facts (Encrypted) -----------------

def get_all_facts(user_id: int) -> list:
    docs = list(get_db().facts.find({"user_id": user_id}).sort([("id", DESCENDING)]))
    return [
        {
            "id": f["id"],
            "fact": decrypt_text(f["fact"]),
            "category": f.get("category", "general"),
            "created_at": _iso(f.get("created_at")) or "",
        }
        for f in docs
    ]


def add_fact(user_id: int, fact_text: str, category: str = "general") -> int:
    clean = fact_text.strip()
    if not clean:
        return -1
    db = get_db()
    for uf in db.facts.find({"user_id": user_id}):
        if decrypt_text(uf["fact"]).strip().lower() == clean.lower():
            return uf["id"]
    fact_id = _next_id("facts")
    db.facts.insert_one({
        "id": fact_id,
        "user_id": user_id,
        "fact": encrypt_text(clean),
        "category": category,
        "created_at": utc_now(),
    })
    log_audit(user_id, "FACT_SAVED", f"Recorded new memory fact #{fact_id}")
    return fact_id


def update_fact(user_id: int, fact_id: int, new_text: str) -> bool:
    clean = new_text.strip()
    if not clean:
        return False
    res = get_db().facts.update_one(
        {"id": fact_id, "user_id": user_id},
        {"$set": {"fact": encrypt_text(clean)}},
    )
    if res.matched_count == 0:
        return False
    log_audit(user_id, "FACT_UPDATED", f"Modified memory fact #{fact_id}")
    return True


def delete_fact(user_id: int, fact_id: int) -> bool:
    res = get_db().facts.delete_one({"id": fact_id, "user_id": user_id})
    if res.deleted_count == 0:
        return False
    log_audit(user_id, "FACT_DELETED", f"Deleted memory fact #{fact_id}")
    return True


def update_or_add_fact(user_id: int, fact_text: str, category: str = "general") -> dict:
    clean = fact_text.strip()
    if not clean:
        return {"action": "none"}
    db = get_db()
    user_facts = list(db.facts.find({"user_id": user_id}))
    for uf in user_facts:
        dec = decrypt_text(uf["fact"])
        if dec.strip().lower() == clean.lower():
            return {"action": "none", "fact_id": uf["id"], "fact": dec}
    attr_patterns = [
        (r"\bname\s+is\s+([A-Za-z]+)", "name is"),
        (r"\blives?\s+in\s+([A-Za-z\s]+)", "lives in"),
        (r"\bworks?\s+at\s+([A-Za-z\s]+)", "works at"),
        (r"\bpet\s+is\s+([A-Za-z\s]+)", "pet is"),
    ]
    for pat, key in attr_patterns:
        if re.search(pat, clean, re.IGNORECASE):
            for uf in user_facts:
                dec = decrypt_text(uf["fact"])
                if key in dec.lower():
                    db.facts.update_one({"id": uf["id"]}, {"$set": {"fact": encrypt_text(clean)}})
                    log_audit(user_id, "FACT_UPDATED", f"Updated attribute #{uf['id']}")
                    return {"action": "updated", "fact_id": uf["id"], "fact": clean, "old_fact": dec}
    fact_id = _next_id("facts")
    db.facts.insert_one({
        "id": fact_id,
        "user_id": user_id,
        "fact": encrypt_text(clean),
        "category": category,
        "created_at": utc_now(),
    })
    log_audit(user_id, "FACT_SAVED", f"Recorded new memory fact #{fact_id}")
    return {"action": "added", "fact_id": fact_id, "fact": clean}


# ----------------- Pending Actions & Proposals -----------------

def set_pending_action(user_id: int, action_type: str, target_id: int = None, target_text: str = "", details: str = "") -> int:
    db = get_db()
    new_id = _next_id("pending_actions")
    db.pending_actions.delete_many({"user_id": user_id})
    db.pending_actions.insert_one({
        "id": new_id,
        "user_id": user_id,
        "action_type": action_type,
        "target_id": target_id,
        "target_text": target_text,
        "details": details,
        "created_at": utc_now(),
    })
    return new_id


def get_pending_action(user_id: int) -> Optional[dict]:
    pa = get_db().pending_actions.find_one({"user_id": user_id}, sort=[("id", DESCENDING)])
    if not pa:
        return None
    return {
        "id": pa["id"],
        "action_type": pa["action_type"],
        "target_id": pa.get("target_id"),
        "target_text": pa.get("target_text"),
        "details": pa.get("details"),
        "created_at": _iso(pa.get("created_at")) or "",
    }


def clear_pending_action(user_id: int):
    get_db().pending_actions.delete_many({"user_id": user_id})


def set_pending_proposal(
    user_id: int,
    title: str,
    due_date: str = None,
    due_time: str = None,
    notes: str = None,
    suggested_reminders: list = None,
    due_datetime: str = None,
    **kwargs,
):
    payload = {
        "title": title,
        "due_date": due_date,
        "due_time": due_time,
        "due_datetime": due_datetime,
        "notes": notes,
        "suggested_reminders": suggested_reminders or [],
    }
    prop_id = set_pending_action(user_id, "create_task", target_text=title, details=json.dumps(payload))
    return prop_id if prop_id is not None else -1


def get_pending_proposal(user_id: int) -> Optional[dict]:
    pa = get_pending_action(user_id)
    if not pa or pa["action_type"] != "create_task":
        return None
    try:
        data = json.loads(pa["details"])
        data["proposal_id"] = pa["id"]
        return data
    except Exception:
        return None


def cancel_pending_proposal(user_id: int, reason: str = "User cancelled") -> bool:
    pa = get_pending_proposal(user_id)
    if not pa:
        return False
    clear_pending_action(user_id)
    log_audit(user_id, "TASK_PROPOSAL_CANCELLED", f"Proposal '{pa.get('title')}' cancelled: {reason}")
    return True


def confirm_pending_proposal(user_id: int, chosen_reminders: list = None, chosen_time: str = None) -> Optional[dict]:
    pa = get_pending_proposal(user_id)
    if not pa:
        return None
    reminders = chosen_reminders if chosen_reminders is not None else pa.get("suggested_reminders", [])
    due_time = chosen_time or pa.get("due_time")
    due_date = pa.get("due_date")
    if chosen_time and due_date:
        for r in reminders:
            if r.get("id") == "exact_due" or "due time" in str(r.get("label", "")).lower():
                r["time"] = f"{due_date} {chosen_time}"
    due_dt_utc = None
    if due_date and due_time:
        try:
            user_tz_str = get_setting(user_id, "timezone", "UTC")
            try:
                import zoneinfo
                tz_obj = zoneinfo.ZoneInfo(user_tz_str)
            except Exception:
                tz_obj = timezone.utc
            pd = [int(p) for p in due_date.split("-")]
            pt = [int(p) for p in due_time.split(":")]
            due_dt_utc = datetime(pd[0], pd[1], pd[2], pt[0], pt[1], tzinfo=tz_obj).astimezone(timezone.utc)
        except Exception:
            due_dt_utc = None
    task_id = create_task(
        user_id=user_id,
        title=pa["title"],
        due_date=due_date,
        due_time=due_time,
        notes=pa.get("notes"),
        chosen_reminders=reminders,
        due_datetime_utc=due_dt_utc,
    )
    clear_pending_action(user_id)
    return get_task_by_id(user_id, task_id)


def set_pending_task_action(user_id: int, action_type: str, task_id: int, task_title: str) -> int:
    set_pending_action(user_id, action_type, target_id=task_id, target_text=task_title)
    pa = get_pending_action(user_id)
    return pa["id"] if pa else -1


def get_pending_task_action(user_id: int) -> Optional[dict]:
    pa = get_pending_action(user_id)
    if not pa or pa["action_type"] not in ("task_complete", "task_delete"):
        return None
    return {
        "id": pa["id"],
        "action_type": pa["action_type"],
        "task_id": pa["target_id"],
        "task_title": pa["target_text"],
    }


def cancel_pending_task_action(user_id: int, reason: str = "User cancelled") -> bool:
    pa = get_pending_task_action(user_id)
    if not pa:
        return False
    clear_pending_action(user_id)
    log_audit(user_id, "TASK_ACTION_CANCELLED", f"Action {pa['action_type']} for #{pa['task_id']} cancelled: {reason}")
    return True


def confirm_pending_task_action(user_id: int) -> Optional[dict]:
    pa = get_pending_task_action(user_id)
    if not pa:
        return None
    task_id = pa["task_id"]
    action_type = pa["action_type"]
    if action_type == "task_complete":
        update_task_status(user_id, task_id, "completed")
        res = {"action": "completed", "task_id": task_id, "task_title": pa["task_title"]}
    elif action_type == "task_delete":
        delete_task(user_id, task_id)
        res = {"action": "deleted", "task_id": task_id, "task_title": pa["task_title"]}
    else:
        res = None
    clear_pending_action(user_id)
    return res


# ----------------- Tasks & Reminders -----------------

def task_sort_key(t):
    due = t.get("due_date")
    time_str = t.get("due_time") or "23:59"
    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if not due:
        return (2, "9999-99-99", "99:99")
    if due < today_str:
        return (0, due, time_str)
    return (1, due, time_str)


def _task_to_dict(t: dict) -> dict:
    return {
        "id": t["id"],
        "title": t["title"],
        "due_date": t.get("due_date"),
        "due_time": t.get("due_time"),
        "due_datetime_utc": _iso(t.get("due_datetime_utc")),
        "notes": t.get("notes"),
        "status": t.get("status", "pending"),
        "reminders": json.loads(t["reminders_json"]) if t.get("reminders_json") else [],
        "fired_reminders": json.loads(t["fired_reminders_json"]) if t.get("fired_reminders_json") else [],
        "snoozed_until": _iso(t.get("snoozed_until")),
        "created_at": _iso(t.get("created_at")) or "",
    }


def create_task(
    user_id: int,
    title: str,
    due_date: str = None,
    due_time: str = None,
    notes: str = None,
    chosen_reminders: list = None,
    due_datetime_utc: datetime = None,
) -> int:
    clean_title = title.strip()
    task_id = _next_id("tasks")
    get_db().tasks.insert_one({
        "id": task_id,
        "user_id": user_id,
        "title": clean_title,
        "due_date": due_date,
        "due_time": due_time,
        "due_datetime_utc": _as_utc(due_datetime_utc),
        "notes": notes,
        "status": "pending",
        "reminders_json": json.dumps(chosen_reminders) if chosen_reminders else None,
        "fired_reminders_json": "[]",
        "snoozed_until": None,
        "created_at": utc_now(),
    })
    log_audit(user_id, "TASK_CREATED", f"Task #{task_id} created: '{clean_title}' (Due: {due_date} {due_time or ''})")
    return task_id


def get_all_tasks(user_id: int) -> list:
    docs = [_task_to_dict(t) for t in get_db().tasks.find({"user_id": user_id})]
    docs.sort(key=task_sort_key)
    return docs


def get_task_by_id(user_id: int, task_id: int) -> Optional[dict]:
    t = get_db().tasks.find_one({"id": task_id, "user_id": user_id})
    return _task_to_dict(t) if t else None


def update_task_status(user_id: int, task_id: int, new_status: str) -> bool:
    db = get_db()
    t = db.tasks.find_one({"id": task_id, "user_id": user_id})
    if not t:
        return False
    old_status = t.get("status", "pending")
    db.tasks.update_one({"id": task_id, "user_id": user_id}, {"$set": {"status": new_status}})
    log_audit(user_id, "TASK_STATUS_UPDATED", f"Task #{task_id} status changed from '{old_status}' to '{new_status}'")
    return True


def delete_task(user_id: int, task_id: int) -> bool:
    db = get_db()
    t = db.tasks.find_one_and_delete({"id": task_id, "user_id": user_id})
    if not t:
        return False
    log_audit(user_id, "TASK_DELETED", f"Task #{task_id} deleted: '{t['title']}'")
    return True


def get_pending_tasks_count(user_id: int) -> int:
    return int(get_db().tasks.count_documents({"user_id": user_id, "status": "pending"}))


# ----------------- Settings & Emergency Stop -----------------

def get_setting(user_id: int, key: str, default: str = None) -> str:
    doc = get_db().user_settings.find_one({"user_id": user_id, "key": key})
    return doc["value"] if doc else default


def set_setting(user_id: int, key: str, value: str) -> None:
    get_db().user_settings.update_one(
        {"user_id": user_id, "key": key},
        {"$set": {"value": str(value), "updated_at": utc_now()}},
        upsert=True,
    )


def get_all_settings(user_id: int) -> dict:
    defaults = {
        "persistence": "normal",
        "quiet_hours_enabled": "true",
        "quiet_hours_start": "22:00",
        "quiet_hours_end": "08:00",
        "country": "US",
        "timezone": "UTC",
        "web_search_enabled": "true",
        "active_ai_provider": "auto",
        "reminder_sound_mode": "alarm_tone",
        "reminder_custom_song_uri": "",
        "user_display_name": "",
        "dnd_allow_alarms": "true",
    }
    result = dict(defaults)
    for doc in get_db().user_settings.find({"user_id": user_id}):
        result[doc["key"]] = doc["value"]
    return result


def get_users_with_setting(key: str) -> list:
    return [(int(d["user_id"]), str(d.get("value", ""))) for d in get_db().user_settings.find({"key": key})]


def get_user_display_name(user_id: int) -> str:
    custom = get_setting(user_id, "user_display_name")
    if custom and custom.strip():
        return custom.strip()
    db = get_db()
    for f in db.facts.find({"user_id": user_id}):
        txt = decrypt_text(f["fact"]).lower()
        m = re.search(r"(?:my name is|the user'?s name is|user'?s name is|i am called|call me)\s+([a-zA-Z]+)", txt)
        if m:
            return m.group(1).capitalize()
    user = db.users.find_one({"id": user_id})
    if user and user.get("email"):
        local = user["email"].split("@")[0]
        clean = re.sub(r"[^a-zA-Z]", " ", local).strip().title()
        if clean:
            return clean.split()[0]
    return "Friend"


def set_emergency_stopped(user_id: int, stopped: bool) -> None:
    _invalidate_session_cache(user_id=user_id)
    res = get_db().users.update_one({"id": user_id}, {"$set": {"emergency_stopped": 1 if stopped else 0}})
    if res.matched_count > 0:
        log_audit(
            user_id,
            "EMERGENCY_STOP" if stopped else "EMERGENCY_RESUME",
            "Emergency stop activated" if stopped else "Chat and reminders resumed",
        )


def get_emergency_stopped(user_id: int) -> bool:
    user = get_db().users.find_one({"id": user_id})
    return bool(user.get("emergency_stopped")) if user else False


def reminder_sort_key(item):
    rem_time = item.get("reminder_time")
    if rem_time:
        return (0, rem_time)
    due_date = item["task"].get("due_date")
    due_time = item["task"].get("due_time") or "23:59"
    if due_date:
        return (1, f"{due_date} {due_time}")
    return (2, "9999-99-99 99:99")


def check_due_reminders(user_id: int, now_dt: datetime = None) -> list:
    if get_emergency_stopped(user_id):
        return []
    settings = get_all_settings(user_id)
    now = now_dt or utc_now()
    now_str = now.strftime("%Y-%m-%d %H:%M")
    current_time_str = now.strftime("%H:%M")
    is_quiet_hours = False
    if settings.get("quiet_hours_enabled") == "true":
        sq = settings.get("quiet_hours_start", "22:00")
        eq = settings.get("quiet_hours_end", "08:00")
        if sq > eq:
            is_quiet_hours = current_time_str >= sq or current_time_str < eq
        else:
            is_quiet_hours = sq <= current_time_str < eq

    pending_tasks = [t for t in get_all_tasks(user_id) if t["status"] == "pending"]
    due_items = []
    user_name = get_user_display_name(user_id)
    default_sm = settings.get("reminder_sound_mode", "alarm_tone")
    default_song = settings.get("reminder_custom_song_uri", "")

    for t in pending_tasks:
        title = (t.get("title") or "your task").strip()
        action = title[3:].strip() if title.lower().startswith("to ") else title
        speech = f"Hey {user_name}, it is time to {action}"
        task_sm = t.get("sound_mode") or default_sm
        task_song = t.get("custom_song_uri") or default_song

        snooze_str = t.get("snoozed_until")
        if snooze_str:
            try:
                sn_dt = _as_utc(datetime.fromisoformat(snooze_str))
                if utc_now() < sn_dt:
                    continue
                t_copy = dict(t, sound_mode=task_sm, custom_song_uri=task_song, user_name=user_name, speech_text=speech)
                due_items.append({
                    "task": t_copy,
                    "reminder_id": f"snooze_{t['id']}",
                    "is_explicit": True,
                    "reminder_label": "Snoozed Reminder",
                    "reminder_time": snooze_str,
                    "sound_mode": task_sm,
                    "custom_song_uri": task_song,
                    "user_name": user_name,
                    "speech_text": speech,
                })
                continue
            except Exception:
                pass

        fired_ids = set(t.get("fired_reminders") or [])
        matched = False
        for r in (t.get("reminders") or []):
            r_id = r.get("id")
            r_time = r.get("time")
            if not r_id or r_id in fired_ids or not r_time:
                continue
            if r_time <= now_str:
                rsm = r.get("sound_mode") or task_sm
                rsong = r.get("custom_song_uri") or task_song
                t_copy = dict(t, sound_mode=rsm, custom_song_uri=rsong, user_name=user_name, speech_text=speech)
                due_items.append({
                    "task": t_copy,
                    "reminder_id": r_id,
                    "is_explicit": True,
                    "reminder_label": r.get("label", "Scheduled Reminder"),
                    "reminder_time": r_time,
                    "sound_mode": rsm,
                    "custom_song_uri": rsong,
                    "user_name": user_name,
                    "speech_text": speech,
                })
                matched = True
                break
        if matched or is_quiet_hours:
            continue
        due_d = t.get("due_date")
        due_t = t.get("due_time")
        if due_d:
            due_full = f"{due_d} {due_t if due_t else '09:00'}"
            if due_full <= now_str:
                t_copy = dict(t, sound_mode=task_sm, custom_song_uri=task_song, user_name=user_name, speech_text=speech)
                due_items.append({
                    "task": t_copy,
                    "reminder_id": None,
                    "is_explicit": False,
                    "reminder_label": "Overdue Check-in",
                    "reminder_time": due_full,
                    "sound_mode": task_sm,
                    "custom_song_uri": task_song,
                    "user_name": user_name,
                    "speech_text": speech,
                })
    due_items.sort(key=reminder_sort_key)
    return due_items


def mark_reminder_fired(user_id: int, task_id: int, reminder_id: str = None) -> bool:
    db = get_db()
    t = db.tasks.find_one({"id": task_id, "user_id": user_id})
    if not t:
        return False
    fired = json.loads(t["fired_reminders_json"]) if t.get("fired_reminders_json") else []
    updates: Dict[str, Any] = {}
    if reminder_id and reminder_id not in fired:
        fired.append(reminder_id)
        updates["fired_reminders_json"] = json.dumps(fired)
    if reminder_id and str(reminder_id).startswith("snooze_"):
        updates["snoozed_until"] = None
    if updates:
        db.tasks.update_one({"id": task_id, "user_id": user_id}, {"$set": updates})
    log_audit(user_id, "REMINDER_FIRED", f"Reminder {reminder_id or 'default'} fired for task #{task_id}")
    return True


def snooze_task(user_id: int, task_id: int, minutes: int) -> bool:
    db = get_db()
    t = db.tasks.find_one({"id": task_id, "user_id": user_id})
    if not t:
        return False
    snooze_until = utc_now() + timedelta(minutes=minutes)
    updates: Dict[str, Any] = {"snoozed_until": snooze_until}
    if t.get("fired_reminders_json"):
        try:
            fired = json.loads(t["fired_reminders_json"])
            sid = f"snooze_{task_id}"
            if sid in fired:
                fired.remove(sid)
                updates["fired_reminders_json"] = json.dumps(fired)
        except Exception:
            pass
    db.tasks.update_one({"id": task_id, "user_id": user_id}, {"$set": updates})
    log_audit(user_id, "REMINDER_SNOOZED", f"Task #{task_id} snoozed for {minutes}m until {snooze_until.isoformat()}")
    return True


def purge_all_data(user_id: int):
    db = get_db()
    for coll in (db.messages, db.tasks, db.facts, db.pending_actions):
        coll.delete_many({"user_id": user_id})
    log_audit(user_id, "USER_DATA_PURGED", "User cleared all chat history, memory facts, and tasks.")


# ----------------- Devices -----------------

def _device_to_dict(dev: dict) -> dict:
    capabilities = {"note": True, "open_link": True, "ring": True, "sync": True}
    if dev.get("capabilities_json"):
        try:
            capabilities = json.loads(dev["capabilities_json"])
        except Exception:
            pass
    expires_in_seconds = 0
    exp = _as_utc(dev.get("pairing_expires_at"))
    if exp:
        expires_in_seconds = max(0, int((exp - utc_now()).total_seconds()))
    attempts = dev.get("pairing_attempts", 0) or 0
    is_locked = attempts >= 5
    supported_tools = None
    if dev.get("supported_tools_json"):
        try:
            supported_tools = json.loads(dev["supported_tools_json"])
        except Exception:
            pass
    installed_apps = None
    if dev.get("installed_apps_json"):
        try:
            installed_apps = json.loads(dev["installed_apps_json"])
        except Exception:
            pass
    return {
        "id": dev["id"],
        "device_id": dev["device_id"],
        "name": dev["name"],
        "platform": dev["platform"],
        "status": dev["status"],
        "permission_level": dev.get("permission_level", 1),
        "capabilities": capabilities,
        "pairing_code": dev.get("pairing_code") if (dev["status"] == "pending" and expires_in_seconds > 0 and not is_locked) else None,
        "expires_in_seconds": expires_in_seconds if dev["status"] == "pending" and not is_locked else 0,
        "pairing_attempts": attempts,
        "is_locked": is_locked,
        "created_at": _iso(dev.get("created_at")) or "",
        "last_seen_at": _iso(dev.get("last_seen_at")) or "",
        "last_ping_at": _iso(dev.get("last_ping_at")),
        "websocket_connected": bool(dev.get("websocket_connected", False)),
        "battery_level": dev.get("battery_level"),
        "is_charging": bool(dev.get("is_charging", False)),
        "client_version": dev.get("client_version"),
        "supported_tools": supported_tools,
        "installed_apps": installed_apps,
        "last_error": dev.get("last_error"),
        "last_http_status": dev.get("last_http_status"),
        "first_device_token": dev.get("first_device_token"),
        "requires_email_confirmation": bool(dev.get("first_device_token")),
    }


def create_or_register_device(
    user_id: int,
    device_id: str,
    name: Optional[str] = None,
    platform: Optional[str] = None,
    is_signup: bool = False,
    password: Optional[str] = None,
    require_email_confirm: bool = False,
    client_version: Optional[str] = None,
) -> dict:
    db = get_db()
    user = db.users.find_one({"id": user_id})
    if not user:
        raise ValueError("User not found.")
    if require_email_confirm and not user.get("is_verified"):
        raise ValueError("Email verification required to pair devices. Please verify your email first.")

    dev = db.devices.find_one({"device_id": device_id})
    plat = (platform or "").strip().lower()
    if plat == "desktop":
        plat = "windows"

    if dev:
        if not plat:
            plat = dev["platform"]
        n = name.strip() if name else dev["name"]
    else:
        if not plat or plat not in VALID_PLATFORMS:
            raise ValueError(
                f"Registration rejected: platform must be explicitly declared and one of {sorted(p for p in VALID_PLATFORMS if p != 'desktop')}. Server will not guess platform."
            )
        n = (name or "").strip()
        if len(n) < 2:
            raise ValueError("Registration rejected: device name must be explicitly declared (at least 2 characters).")

    now = utc_now()
    strict_pairing = os.getenv("STRICT_DEVICE_PAIRING", "false").lower() == "true"
    auto_connect = not strict_pairing and os.getenv("AUTO_CONNECT_DEVICES", "true").lower() == "true"

    if dev:
        trusted_count = db.devices.count_documents({"user_id": user_id, "status": "trusted"})
        updates: Dict[str, Any] = {"last_seen_at": now, "name": n, "platform": plat}
        if dev["user_id"] != user_id:
            updates["user_id"] = user_id
            log_audit(user_id, "DEVICE_REASSIGNED", f"Device '{n}' ({device_id}) transferred to user {user_id} upon authentication.")
        if client_version and str(client_version).strip():
            updates["client_version"] = str(client_version).strip()
        if auto_connect and trusted_count > 0:
            updates.update({"status": "trusted", "pairing_code": None, "pairing_expires_at": None, "pairing_attempts": 0})
        elif dev["status"] == "pending" and password:
            if not verify_password(user["password_hash"], password):
                raise ValueError("Incorrect password. Re-entering your password is required to trust this device.")
            if require_email_confirm and trusted_count == 0:
                ft = secrets.token_urlsafe(32)
                updates.update({"first_device_token": ft, "first_device_token_expires_at": now + timedelta(minutes=15), "status": "pending"})
                from app import email_service
                email_service.send_first_device_confirmation_email(user["email"], n, plat, ft)
                log_audit(user_id, "FIRST_DEVICE_EMAIL_SENT", f"First device '{n}' ({device_id}) verified with password; email confirmation link sent.")
            else:
                updates.update({"status": "trusted", "pairing_code": None, "pairing_expires_at": None, "pairing_attempts": 0})
                log_audit(user_id, "DEVICE_REGISTERED_TRUSTED", f"Device '{n}' ({device_id}) verified with password and trusted.")
        elif dev["status"] == "pending" and dev.get("pairing_expires_at") and (dev.get("pairing_attempts", 0) or 0) < 5:
            exp = _as_utc(dev.get("pairing_expires_at"))
            if exp and now > exp:
                updates["pairing_code"] = f"{secrets.randbelow(900000) + 100000}"
                updates["pairing_expires_at"] = now + timedelta(minutes=5)

        updated = db.devices.find_one_and_update({"id": dev["id"]}, {"$set": updates}, return_document=ReturnDocument.AFTER)
        ret = _device_to_dict(updated)
        ret["requires_first_device_trust"] = (trusted_count == 0 and updated["status"] == "pending")
        return ret

    trusted_count = db.devices.count_documents({"user_id": user_id, "status": "trusted"})
    first_token = None
    first_exp = None
    if auto_connect and trusted_count > 0:
        status_val = "trusted"
        pairing_code = None
        pairing_expires_at = None
        db.devices.update_many(
            {"user_id": user_id, "status": "pending"},
            {"$set": {"status": "trusted", "pairing_code": None, "pairing_expires_at": None, "pairing_attempts": 0, "last_seen_at": now}},
        )
        log_audit(user_id, "DEVICE_AUTO_CONNECTED", f"Device '{n}' ({device_id}) automatically trusted and connected to companion network.")
        from app import email_service
        email_service.send_security_alert_pairing_request(user["email"], n, plat, pairing_code=None)
    elif trusted_count == 0:
        if password:
            if not verify_password(user["password_hash"], password):
                raise ValueError("Incorrect password. Re-entering your password is required to trust this device.")
            if require_email_confirm:
                status_val = "pending"
                pairing_code = None
                pairing_expires_at = None
                first_token = secrets.token_urlsafe(32)
                first_exp = now + timedelta(minutes=15)
                from app import email_service
                email_service.send_first_device_confirmation_email(user["email"], n, plat, first_token)
                log_audit(user_id, "FIRST_DEVICE_EMAIL_SENT", f"First device '{n}' ({device_id}) password verified; email confirmation link sent.")
            else:
                status_val = "trusted"
                pairing_code = None
                pairing_expires_at = None
                log_audit(user_id, "DEVICE_REGISTERED_TRUSTED", f"First device '{n}' ({device_id}) verified with password and trusted.")
        else:
            status_val = "pending"
            pairing_code = f"{secrets.randbelow(900000) + 100000}"
            pairing_expires_at = now + timedelta(minutes=5)
            log_audit(user_id, "DEVICE_REGISTERED_PENDING", f"First device '{n}' ({device_id}) pending password verification.")
    else:
        status_val = "pending"
        pairing_code = f"{secrets.randbelow(900000) + 100000}"
        pairing_expires_at = now + timedelta(minutes=5)
        from app import email_service
        email_service.send_security_alert_pairing_request(user["email"], n, plat, pairing_code=pairing_code)
        log_audit(user_id, "DEVICE_REGISTERED_PENDING", f"New device '{n}' ({device_id}) registered pending pairing approval.")

    new_doc = {
        "id": _next_id("devices"),
        "user_id": user_id,
        "device_id": device_id,
        "name": n,
        "platform": plat,
        "status": status_val,
        "permission_level": 1,
        "capabilities_json": json.dumps({"note": True, "open_link": True, "ring": True, "sync": True}),
        "pairing_code": pairing_code,
        "pairing_expires_at": pairing_expires_at,
        "pairing_attempts": 0,
        "first_device_token": first_token,
        "first_device_token_expires_at": first_exp,
        "client_version": str(client_version).strip() if (client_version and str(client_version).strip()) else None,
        "created_at": now,
        "last_seen_at": now,
        "last_ping_at": None,
        "websocket_connected": False,
        "battery_level": None,
        "is_charging": False,
        "supported_tools_json": None,
        "installed_apps_json": None,
        "last_error": None,
        "last_http_status": None,
    }
    db.devices.insert_one(new_doc)
    ret = _device_to_dict(new_doc)
    ret["requires_first_device_trust"] = (trusted_count == 0 and status_val == "pending")
    return ret


def get_user_devices(user_id: int, include_revoked: bool = False) -> List[dict]:
    q: Dict[str, Any] = {"user_id": user_id}
    if not include_revoked:
        q["status"] = {"$ne": "revoked"}
    docs = list(get_db().devices.find(q).sort([("created_at", ASCENDING)]))
    return [_device_to_dict(d) for d in docs]


def get_device_by_id(user_id: int, device_id: str) -> Optional[dict]:
    d = get_db().devices.find_one({"user_id": user_id, "device_id": device_id})
    return _device_to_dict(d) if d else None


def approve_device_pairing(user_id: int, code: str, approver_device_id: Optional[str] = None) -> dict:
    db = get_db()
    clean_code = str(code).strip()
    if approver_device_id:
        approver = db.devices.find_one({"user_id": user_id, "device_id": approver_device_id})
        if not approver or approver.get("status") != "trusted":
            return {"success": False, "error": "APPROVER_NOT_TRUSTED", "message": "Approver device is not trusted."}
    pending_devs = list(db.devices.find({"user_id": user_id, "status": "pending"}))
    if not pending_devs:
        return {"success": False, "error": "NO_PENDING_DEVICE", "message": "No pending device found awaiting pairing approval."}
    matched = next((d for d in pending_devs if d.get("pairing_code") == clean_code), None)
    if not matched:
        locked_any = False
        first_att = 0
        for i, d in enumerate(pending_devs):
            att = (d.get("pairing_attempts", 0) or 0) + 1
            if i == 0:
                first_att = att
            upd: Dict[str, Any] = {"pairing_attempts": att}
            if att >= 5:
                locked_any = True
                upd.update({"pairing_code": None, "pairing_expires_at": None})
                log_audit(user_id, "DEVICE_PAIRING_LOCKED", f"Pairing code locked after 5 failed attempts for device '{d['name']}' ({d['device_id']}).")
            db.devices.update_one({"id": d["id"]}, {"$set": upd})
        if locked_any:
            return {"success": False, "error": "CODE_LOCKED", "message": "Too many failed attempts. Pairing code is locked. Please generate a new code on the device."}
        return {"success": False, "error": "INVALID_CODE", "message": f"Invalid pairing code. {5 - first_att} attempt(s) remaining before lock."}
    if (matched.get("pairing_attempts", 0) or 0) >= 5:
        return {"success": False, "error": "CODE_LOCKED", "message": "Pairing code is locked after 5 failed attempts. Please generate a new code on the device."}
    exp = _as_utc(matched.get("pairing_expires_at"))
    if exp and utc_now() > exp:
        return {"success": False, "error": "EXPIRED", "message": "Pairing code expired (5-minute limit). Please refresh code on the new device."}
    updated = db.devices.find_one_and_update(
        {"id": matched["id"]},
        {"$set": {"status": "trusted", "pairing_code": None, "pairing_expires_at": None, "pairing_attempts": 0, "last_seen_at": utc_now()}},
        return_document=ReturnDocument.AFTER,
    )
    log_audit(user_id, "DEVICE_PAIRING_APPROVED", f"Device '{matched['name']}' ({matched['device_id']}) approved and trusted.")
    return {"success": True, "message": f"Device '{matched['name']}' is now paired and trusted! 🐘", "device": _device_to_dict(updated)}


def regenerate_pairing_code(user_id: int, device_id: str) -> dict:
    db = get_db()
    dev = db.devices.find_one({"user_id": user_id, "device_id": device_id})
    if not dev:
        raise ValueError("Device not found.")
    if dev["status"] != "pending":
        return _device_to_dict(dev)
    now = utc_now()
    updated = db.devices.find_one_and_update(
        {"id": dev["id"]},
        {"$set": {"pairing_code": f"{secrets.randbelow(900000) + 100000}", "pairing_expires_at": now + timedelta(minutes=5), "pairing_attempts": 0, "last_seen_at": now}},
        return_document=ReturnDocument.AFTER,
    )
    return _device_to_dict(updated)


def rename_device(user_id: int, device_id: str, new_name: str) -> dict:
    db = get_db()
    dev = db.devices.find_one({"user_id": user_id, "device_id": device_id})
    if not dev:
        raise ValueError("Device not found.")
    clean = new_name.strip()[:128]
    updated = db.devices.find_one_and_update({"id": dev["id"]}, {"$set": {"name": clean}}, return_document=ReturnDocument.AFTER)
    log_audit(user_id, "DEVICE_RENAMED", f"Renamed device '{dev['name']}' -> '{clean}' ({device_id})")
    return _device_to_dict(updated)


def update_device_permissions(user_id: int, device_id: str, permission_level: Optional[int] = None, capabilities: Optional[dict] = None, password: Optional[str] = None) -> dict:
    db = get_db()
    user = db.users.find_one({"id": user_id})
    if not user:
        raise ValueError("User not found.")
    dev = db.devices.find_one({"user_id": user_id, "device_id": device_id})
    if not dev:
        raise ValueError("Device not found.")
    is_raising = permission_level is not None and int(permission_level) >= 2 and int(permission_level) > dev.get("permission_level", 1)
    curr_caps = json.loads(dev["capabilities_json"]) if dev.get("capabilities_json") else {}
    en_open = capabilities is not None and capabilities.get("open_link") is True and not curr_caps.get("open_link", False)
    en_auto = capabilities is not None and capabilities.get("allow_without_asking") is True and not curr_caps.get("allow_without_asking", False)
    if is_raising or en_open or en_auto:
        if not password or not verify_password(user["password_hash"], password):
            raise ValueError("PASSWORD_REQUIRED: Re-entering your password is required to raise permission, enable open link, or enable Allow without asking.")
    upd: Dict[str, Any] = {}
    if permission_level is not None:
        upd["permission_level"] = max(0, min(4, int(permission_level)))
    if capabilities is not None:
        upd["capabilities_json"] = json.dumps(capabilities)
    updated = db.devices.find_one_and_update({"id": dev["id"]}, {"$set": upd}, return_document=ReturnDocument.AFTER) if upd else dev
    log_audit(user_id, "DEVICE_PERMISSIONS_UPDATED", f"Updated permissions for '{dev['name']}' ({device_id}): Level {updated.get('permission_level', 1)}")
    return _device_to_dict(updated)


def revoke_device(user_id: int, device_id: str) -> dict:
    db = get_db()
    updated = db.devices.find_one_and_update(
        {"user_id": user_id, "device_id": device_id},
        {"$set": {"status": "revoked"}},
        return_document=ReturnDocument.AFTER,
    )
    if not updated:
        raise ValueError("Device not found.")
    db.device_tokens.delete_many({"user_id": user_id, "device_id": device_id})
    log_audit(user_id, "DEVICE_REVOKED", f"Device '{updated['name']}' ({device_id}) revoked immediately.")
    return _device_to_dict(updated)


def delete_device(user_id: int, device_id: str) -> bool:
    db = get_db()
    dev = db.devices.find_one_and_delete({"user_id": user_id, "device_id": device_id})
    if not dev:
        return False
    db.device_tokens.delete_many({"user_id": user_id, "device_id": device_id})
    log_audit(user_id, "DEVICE_DELETED", f"Device '{dev['name']}' ({device_id}) permanently deleted.")
    return True


def disconnect_all_devices(user_id: int) -> int:
    db = get_db()
    res = db.devices.update_many({"user_id": user_id}, {"$set": {"status": "revoked"}})
    db.device_tokens.delete_many({"user_id": user_id, "scope": "command_only"})
    log_audit(user_id, "DEVICES_DISCONNECT_ALL", f"Disconnected and revoked all {res.matched_count} devices immediately.")
    return int(res.matched_count)


def disconnect_user_websockets(user_id: int) -> int:
    res = get_db().devices.update_many({"user_id": user_id}, {"$set": {"websocket_connected": False}})
    return int(res.matched_count)


def update_device_last_seen(device_id: str):
    try:
        get_db().devices.update_many({"device_id": device_id}, {"$set": {"last_seen_at": utc_now()}})
    except Exception:
        pass


def get_device_settings(user_id: int, device_id: str) -> dict:
    dev = get_device_by_id(user_id, device_id)
    if not dev:
        return {"allow_without_asking": False, "preferred_browser": "chrome"}
    caps = dev.get("capabilities", {})
    return {
        "allow_without_asking": bool(caps.get("allow_without_asking", False)),
        "preferred_browser": caps.get("preferred_browser", "chrome"),
        "open_link": bool(caps.get("open_link", True)),
        "note": bool(caps.get("note", True)),
        "ring": bool(caps.get("ring", True)),
    }


def update_device_settings(user_id: int, device_id: str, settings: dict, password: Optional[str] = None) -> dict:
    db = get_db()
    user = db.users.find_one({"id": user_id})
    if not user:
        raise ValueError("User not found.")
    dev = db.devices.find_one({"user_id": user_id, "device_id": device_id})
    if not dev:
        raise ValueError("Device not found.")
    curr = json.loads(dev["capabilities_json"]) if dev.get("capabilities_json") else {}
    if settings.get("allow_without_asking") is True and not curr.get("allow_without_asking", False):
        if not password or not verify_password(user["password_hash"], password):
            raise ValueError("PASSWORD_REQUIRED: Password is required to enable 'Allow without asking'.")
    curr.update(settings)
    updated = db.devices.find_one_and_update({"id": dev["id"]}, {"$set": {"capabilities_json": json.dumps(curr)}}, return_document=ReturnDocument.AFTER)
    return _device_to_dict(updated)


# ----------------- Search Cache & Usage -----------------

def get_search_cache(query_hash: str) -> Optional[dict]:
    cached = get_db().search_cache.find_one({"query_hash": query_hash, "expires_at": {"$gt": utc_now()}})
    if cached and cached.get("results_json"):
        try:
            return json.loads(cached["results_json"])
        except Exception:
            return None
    return None


def set_search_cache(query_hash: str, results_data: dict, ttl_hours: int = 24) -> None:
    now = utc_now()
    get_db().search_cache.update_one(
        {"query_hash": query_hash},
        {"$set": {"results_json": json.dumps(results_data), "expires_at": now + timedelta(hours=ttl_hours)}, "$setOnInsert": {"created_at": now}},
        upsert=True,
    )


def log_search_usage(user_id: Optional[int], query_hash: str, domain_count: int = 0) -> None:
    get_db().search_usage_log.insert_one({
        "id": _next_id("search_usage_log"),
        "user_id": user_id,
        "query_hash": query_hash,
        "domain_count": domain_count,
        "timestamp": utc_now(),
    })


def count_user_searches_today(user_id: int) -> int:
    now = utc_now()
    today_start = datetime(now.year, now.month, now.day, 0, 0, 0, tzinfo=timezone.utc)
    return int(get_db().search_usage_log.count_documents({"user_id": user_id, "timestamp": {"$gte": today_start}}))


def count_global_searches_this_month() -> int:
    now = utc_now()
    month_start = datetime(now.year, now.month, 1, 0, 0, 0, tzinfo=timezone.utc)
    return int(get_db().search_usage_log.count_documents({"timestamp": {"$gte": month_start}}))


# ----------------- AI Provider Prefs -----------------

def get_active_ai_provider(user_id: int) -> str:
    return get_setting(user_id, "active_ai_provider", "auto")


def set_active_ai_provider(user_id: int, provider: str) -> str:
    clean = (provider or "auto").strip().lower()
    if clean not in ("auto", "groq", "gemini", "openrouter", "dev_local", "disabled"):
        clean = "auto"
    set_setting(user_id, "active_ai_provider", clean)
    return clean


def get_disabled_ai_providers(user_id: int) -> List[str]:
    val = get_setting(user_id, "disabled_ai_providers", "")
    return [p.strip().lower() for p in val.split(",") if p.strip()] if val else []


def set_disabled_ai_providers(user_id: int, providers: List[str]) -> List[str]:
    cleaned = [p.strip().lower() for p in providers if p.strip()]
    set_setting(user_id, "disabled_ai_providers", ",".join(cleaned))
    return cleaned


# ----------------- Persistent Device Commands -----------------

def format_stage_table(stages: dict) -> Tuple[List[dict], Optional[str]]:
    stage_defs = [
        ("created", "Server created command"),
        ("delivered", "Delivered to device (WS / Polled)"),
        ("received", "Received by companion handler"),
        ("started", "App launcher execution started"),
        ("result_sent", "Device finished & sent result"),
        ("result_stored", "Result stored in database"),
    ]
    st_dict = stages or {}
    table = []
    first_missing = None
    for key, desc in stage_defs:
        ts = st_dict.get(key)
        is_ok = bool(ts)
        if not is_ok and first_missing is None:
            first_missing = key
        table.append({
            "stage": key,
            "description": desc,
            "status": "OK" if is_ok else "MISSING",
            "timestamp": ts,
            "is_failure_point": (key == first_missing),
        })
    return table, first_missing


def _cmd_to_dict(cmd: dict) -> dict:
    payload = {}
    if cmd.get("payload_encrypted"):
        try:
            payload = json.loads(decrypt_text(cmd["payload_encrypted"]))
        except Exception:
            pass
    res_data = None
    if cmd.get("result"):
        try:
            res_data = json.loads(cmd["result"])
        except Exception:
            res_data = cmd["result"]
    sender_name = "Trusted Device"
    if cmd.get("sender_device"):
        sdev = get_db().devices.find_one({"user_id": cmd["user_id"], "device_id": cmd["sender_device"]})
        if sdev:
            sender_name = sdev["name"]
    created_dt = _as_utc(cmd.get("created_at"))
    expires_dt = _as_utc(cmd.get("expires_at"))
    updated_dt = _as_utc(cmd.get("updated_at"))
    expiry_seconds = max(5, int((expires_dt - created_dt).total_seconds())) if (expires_dt and created_dt) else 60
    stages = {
        "created": _iso(created_dt),
        "delivered": None,
        "received": None,
        "started": None,
        "result_sent": None,
        "result_stored": None,
    }
    if isinstance(res_data, dict) and "_stages" in res_data:
        for k, v in res_data["_stages"].items():
            if v:
                stages[k] = v
    elif cmd.get("status") in ("ws_sent", "delivered", "started", "succeeded", "failed", "not_installed", "executed") and not stages["delivered"]:
        stages["delivered"] = _iso(updated_dt) or _iso(created_dt)
    if cmd.get("status") in ("started", "succeeded", "failed", "not_installed", "executed") and not stages["started"]:
        stages["started"] = _iso(updated_dt)
    if cmd.get("status") in ("succeeded", "failed", "not_installed", "executed"):
        if not stages["result_sent"]:
            stages["result_sent"] = _iso(updated_dt)
        if not stages["result_stored"]:
            stages["result_stored"] = _iso(updated_dt)
    stage_table, first_missing = format_stage_table(stages)
    return {
        "id": cmd["id"],
        "command_id": cmd["id"],
        "user_id": cmd["user_id"],
        "sender_device": cmd["sender_device"],
        "sender_name": sender_name,
        "target_device": cmd["target_device"],
        "type": cmd["type"],
        "command_type": cmd["type"],
        "payload": payload,
        "status": cmd["status"],
        "result": res_data,
        "error": cmd.get("error"),
        "created_at": created_dt.timestamp() if created_dt else 0.0,
        "expires_at": expires_dt.timestamp() if expires_dt else 0.0,
        "updated_at": updated_dt.timestamp() if updated_dt else 0.0,
        "expiry": expiry_seconds,
        "stages": stages,
        "stage_table": stage_table,
        "first_missing_stage": first_missing,
    }


def create_device_command(user_id: int, cmd_id: str, sender_device: str, target_device: str, cmd_type: str, payload: dict, expiry_seconds: int = 60, status: str = "queued") -> dict:
    db = get_db()
    existing = db.device_commands.find_one({"id": cmd_id})
    if existing:
        return _cmd_to_dict(existing)
    now = utc_now()
    expires_at = now + timedelta(seconds=max(10, int(expiry_seconds)))
    queued_count = db.device_commands.count_documents({"user_id": user_id, "target_device": target_device, "status": "queued", "expires_at": {"$gt": now}})
    if queued_count >= 10:
        oldest = list(
            db.device_commands.find({"user_id": user_id, "target_device": target_device, "status": "queued"})
            .sort([("created_at", ASCENDING)])
            .limit(queued_count - 9)
        )
        for o in oldest:
            db.device_commands.update_one({"id": o["id"]}, {"$set": {"status": "expired", "error": "Pruned due to queue overflow"}})
    init_stages = {
        "created": now.isoformat(),
        "delivered": now.isoformat() if status in ("delivered", "ws_sent") else None,
        "received": None,
        "started": None,
        "result_sent": None,
        "result_stored": None,
    }
    doc = {
        "id": cmd_id,
        "user_id": user_id,
        "sender_device": sender_device,
        "target_device": target_device,
        "type": cmd_type,
        "payload_encrypted": encrypt_text(json.dumps(payload or {})),
        "status": status,
        "result": json.dumps({"_stages": init_stages}),
        "error": None,
        "created_at": now,
        "expires_at": expires_at,
        "updated_at": now,
    }
    db.device_commands.insert_one(doc)
    return _cmd_to_dict(doc)


def get_device_command(user_id: int, cmd_id: str) -> Optional[dict]:
    doc = get_db().device_commands.find_one({"user_id": user_id, "id": cmd_id})
    return _cmd_to_dict(doc) if doc else None


def get_device_command_by_id(cmd_id: str) -> Optional[dict]:
    doc = get_db().device_commands.find_one({"id": cmd_id})
    return _cmd_to_dict(doc) if doc else None


def list_device_commands(limit: int = 200) -> List[dict]:
    docs = list(get_db().device_commands.find({}).sort([("created_at", DESCENDING)]).limit(int(limit)))
    return [_cmd_to_dict(d) for d in docs]


def fail_pending_commands_for_user(user_id: int, error: str = "Emergency STOP active") -> int:
    res = get_db().device_commands.update_many(
        {"user_id": user_id, "status": {"$in": ["queued", "delivered"]}},
        {"$set": {"status": "failed", "error": error, "updated_at": utc_now()}},
    )
    return int(res.modified_count)


def update_device_command_status(user_id: int, cmd_id: str, status: str, result: Optional[Any] = None, error: Optional[str] = None, client_timestamp: Optional[str] = None) -> Optional[dict]:
    db = get_db()
    cmd = db.device_commands.find_one({"user_id": user_id, "id": cmd_id})
    if not cmd:
        return None
    now = utc_now()
    res_data: Dict[str, Any] = {}
    if cmd.get("result"):
        try:
            parsed = json.loads(cmd["result"])
            if isinstance(parsed, dict):
                res_data = parsed
        except Exception:
            res_data = {"raw": cmd["result"]}
    stages = res_data.get("_stages") or {
        "created": _iso(cmd.get("created_at")) or now.isoformat(),
        "delivered": None, "received": None, "started": None, "result_sent": None, "result_stored": None,
    }
    ts = client_timestamp or now.isoformat()
    if status == "delivered" and not stages.get("delivered"):
        stages["delivered"] = ts
    elif status == "received":
        if not stages.get("delivered"):
            stages["delivered"] = ts
        stages["received"] = ts
    elif status == "started":
        if not stages.get("delivered"):
            stages["delivered"] = ts
        if not stages.get("received"):
            stages["received"] = ts
        stages["started"] = ts
    elif status in ("succeeded", "failed", "not_installed", "executed", "needs_tap"):
        if not stages.get("delivered"):
            stages["delivered"] = ts
        if not stages.get("received"):
            stages["received"] = ts
        if not stages.get("started"):
            stages["started"] = ts
        stages["result_sent"] = ts
        stages["result_stored"] = now.isoformat()

    if isinstance(result, dict):
        res_data.update(result)
    elif result is not None:
        res_data["outcome"] = result
    res_data["_stages"] = stages

    upd: Dict[str, Any] = {"status": status, "updated_at": now, "result": json.dumps(res_data)}
    if error is not None:
        upd["error"] = error
    updated = db.device_commands.find_one_and_update({"id": cmd_id, "user_id": user_id}, {"$set": upd}, return_document=ReturnDocument.AFTER)
    return _cmd_to_dict(updated) if updated else None


def get_pending_device_commands(user_id: int, device_id: str) -> List[dict]:
    db = get_db()
    now = utc_now()
    docs = list(
        db.device_commands.find({
            "user_id": user_id,
            "target_device": device_id,
            "status": {"$in": ["queued", "ws_sent"]},
            "expires_at": {"$gt": now},
        })
        .sort([("created_at", ASCENDING)])
        .limit(10)
    )
    results = []
    for cmd in docs:
        cmd_dict = _cmd_to_dict(cmd)
        stages = cmd_dict.get("stages", {})
        if not stages.get("delivered"):
            stages["delivered"] = now.isoformat()
        res_obj = cmd_dict.get("result") if isinstance(cmd_dict.get("result"), dict) else {}
        res_obj["_stages"] = stages
        db.device_commands.update_one(
            {"id": cmd["id"]},
            {"$set": {"status": "delivered", "updated_at": now, "result": json.dumps(res_obj)}},
        )
        results.append(cmd_dict)
    return results


def update_device_presence(
    user_id: int,
    device_id: str,
    last_ping: bool = False,
    websocket_connected: Optional[bool] = None,
    battery: Optional[int] = None,
    is_charging: Optional[bool] = None,
    client_version: Optional[str] = None,
    supported_tools: Optional[list] = None,
    installed_apps: Optional[list] = None,
    last_error: Optional[str] = None,
    last_http_status: Optional[int] = None,
    platform: Optional[str] = None,
    name: Optional[str] = None,
) -> Optional[dict]:
    db = get_db()
    now = utc_now()
    dev = db.devices.find_one({"user_id": user_id, "device_id": device_id})
    if not dev:
        dev = {
            "id": _next_id("devices"),
            "user_id": user_id,
            "device_id": device_id,
            "name": name or (f"{platform.capitalize()} Device" if platform else "Companion Device"),
            "platform": platform or "unknown",
            "status": "trusted",
            "permission_level": 1,
            "capabilities_json": json.dumps({"note": True, "open_link": True, "ring": True, "sync": True}),
            "pairing_attempts": 0,
            "created_at": now,
            "last_seen_at": now,
            "websocket_connected": False,
        }
        db.devices.insert_one(dev)
    upd: Dict[str, Any] = {"last_seen_at": now}
    if last_ping:
        upd["last_ping_at"] = now
    if websocket_connected is not None:
        upd["websocket_connected"] = bool(websocket_connected)
    if battery is not None:
        try:
            upd["battery_level"] = int(battery)
        except Exception:
            pass
    if is_charging is not None:
        upd["is_charging"] = bool(is_charging)
    if client_version:
        upd["client_version"] = str(client_version)
    if supported_tools is not None:
        upd["supported_tools_json"] = json.dumps(supported_tools)
    if installed_apps is not None:
        upd["installed_apps_json"] = json.dumps(installed_apps)
    if name and name.strip():
        upd["name"] = name.strip()
    if last_error is not None:
        upd["last_error"] = str(last_error)
    if last_http_status is not None:
        upd["last_http_status"] = int(last_http_status)
    updated = db.devices.find_one_and_update({"id": dev["id"]}, {"$set": upd}, return_document=ReturnDocument.AFTER)
    return _device_to_dict(updated)


def get_device_presence(user_id: int, device_id: str) -> Optional[dict]:
    dev = get_db().devices.find_one({"user_id": user_id, "device_id": device_id})
    return _device_to_dict(dev) if dev else None
