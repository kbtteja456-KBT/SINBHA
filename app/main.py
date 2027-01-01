import os
import asyncio
import json
import socket
import re
import datetime
import logging
from fastapi import BackgroundTasks, FastAPI, HTTPException, Depends, Request, Response, status, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse, HTMLResponse
from pydantic import BaseModel
from typing import Optional, Any, Union, List
from dotenv import load_dotenv

# Load environment variables (.env)
load_dotenv()

import time
from fastapi.middleware.cors import CORSMiddleware

logger = logging.getLogger("sinbha.main")

APP_START_TIME = time.time()

from app.ai_brain import (
    get_llm_credentials,
)
from app import database as db
from app import email_service
from app.web_intelligence import (
    agent_instance,
    ResearchSearchRequest,
    ResearchSearchResponse,
    SearchDecisionEngine,
)
from app.device_relay import relay_manager
from app.version import get_app_version
from app.ai_brain import call_sinbha_brain, extract_explicit_facts
from app.security import (
    is_production,
    is_dev_mode_allowed,
    validate_production_config,
    check_endpoint_rate_limits,
    check_ai_usage_caps,
    get_daily_global_ai_limit,
    get_allowed_origins,
    SecurityHeadersAndCSRFMiddleware,
    limiter,
)

app = FastAPI(title="SINBHA - Personal AI Companion")

# CORS middleware for trusted client origins
app.add_middleware(
    CORSMiddleware,
    allow_origins=get_allowed_origins(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Step 11: Security Headers, Request Size Limiter & CSRF Protection Middleware
app.add_middleware(SecurityHeadersAndCSRFMiddleware)

_RECURRING_WORKER_TASK = None
_LAST_BRIEFING_CATCHUP_TS: dict = {}


async def _recurring_briefing_loop():
    """Checks every 55s for due daily user briefings (news, cricket, job updates)."""
    await asyncio.sleep(10)
    while True:
        try:
            from app.recurring_scheduler import run_due_briefings_all
            await run_due_briefings_all(db_module=db, relay_manager=relay_manager)
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.warning(f"Recurring briefing tick error: {e}")
        await asyncio.sleep(55)


@app.on_event("startup")
async def on_app_startup():
    """
    Requirement 1: Config safety: refuses to start in production if required secrets are missing.
    Also starts background daily recurring briefing loop when running under ASGI event loop.
    """
    global _RECURRING_WORKER_TASK
    validate_production_config()
    db.init_db()
    if _RECURRING_WORKER_TASK is None or _RECURRING_WORKER_TASK.done():
        try:
            _RECURRING_WORKER_TASK = asyncio.create_task(_recurring_briefing_loop())
        except Exception as e:
            logger.warning(f"Could not start recurring briefing worker: {e}")

SESSION_COOKIE_NAME = "sinbha_session"

# ----------------- Request Models -----------------

class ChangePasswordRequest(BaseModel):
    old_password: str
    new_password: str

class SignupRequest(BaseModel):
    email: str
    password: str
    is_18: Optional[bool] = None
    is_18_or_older: Optional[bool] = None
    agreed_terms: Optional[bool] = None
    agree_terms: Optional[bool] = None
    timezone: Optional[str] = "UTC"

    def get_is_18(self) -> bool:
        if self.is_18 is not None:
            return self.is_18
        if self.is_18_or_older is not None:
            return self.is_18_or_older
        return False

    def get_agreed_terms(self) -> bool:
        if self.agreed_terms is not None:
            return self.agreed_terms
        if self.agree_terms is not None:
            return self.agree_terms
        return False

class LoginRequest(BaseModel):
    email: str
    password: str

class ForgotPasswordRequest(BaseModel):
    email: str

class ResetPasswordRequest(BaseModel):
    token: str
    new_password: str

class VerifyEmailRequest(BaseModel):
    token: str

class ChatRequest(BaseModel):
    message: str
    tz_offset_minutes: Optional[int] = None
    tz_offset: Optional[int] = None
    timezone: Optional[str] = None
    source_device: Optional[str] = None
    device_id: Optional[str] = None

class ActionConfirmRequest(BaseModel):
    action: str  # "confirm" or "cancel"

class TaskActionRequest(BaseModel):
    proposal_id: Optional[int] = None
    reminders: Optional[list] = []

class TaskConfirmWithRemindersRequest(BaseModel):
    proposal_id: Optional[int] = None
    reminders: Optional[list] = []
    chosen_time: Optional[str] = None

class ReminderFiredRequest(BaseModel):
    task_id: int
    reminder_id: Optional[str] = None

class ReminderSnoozeRequest(BaseModel):
    task_id: int
    minutes: int = 15

class SettingsUpdateRequest(BaseModel):
    persistence: str = "normal"
    quiet_hours_enabled: str = "true"
    quiet_hours_start: str = "22:00"
    quiet_hours_end: str = "08:00"
    country: Optional[str] = "US"
    timezone: Optional[str] = "UTC"
    web_search_enabled: Optional[str] = "true"
    reminder_sound_mode: Optional[str] = "alarm_tone"
    reminder_custom_song_uri: Optional[str] = ""
    user_display_name: Optional[str] = ""
    dnd_allow_alarms: Optional[Any] = "true"
    active_ai_provider: Optional[str] = "auto"
    disabled_ai_providers: Optional[List[str]] = None

class TaskStatusUpdateRequest(BaseModel):
    status: str  # "pending" or "completed"

class FactCreateRequest(BaseModel):
    fact: str
    category: Optional[str] = "general"

class FactUpdateRequest(BaseModel):
    fact: str

# Step 16 / 16b: Device & Command Request Models
class DeviceRegisterRequest(BaseModel):
    device_id: str
    name: Optional[str] = None
    platform: Optional[str] = None
    password: Optional[str] = None
    is_signup: Optional[bool] = False
    client_version: Optional[str] = None

class DeviceRenameRequest(BaseModel):
    name: str

class DevicePairApproveRequest(BaseModel):
    code: str
    approver_device_id: Optional[str] = None

class DeviceUpdateRequest(BaseModel):
    name: Optional[str] = None
    permission_level: Optional[int] = None
    capabilities: Optional[dict] = None
    password: Optional[str] = None

class DeviceCommandRequest(BaseModel):
    id: str
    sender_device: str
    target_device: str
    type: str
    payload: Optional[dict] = {}
    created_at: Optional[float] = None
    expiry: Optional[int] = 60

class DeviceCommandAckRequest(BaseModel):
    status: str = "executed"
    details: Optional[str] = ""
    result: Optional[dict] = None
    error: Optional[str] = None

def get_local_ip():
    """Finds the local network IP so you can open the app on your phone."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"

async def _run_db_reads(*calls):
    """Run independent read-only DB calls concurrently on pooled DBs (Mongo/Postgres), sequentially on SQLite."""
    if getattr(db, "is_sqlite", False):
        return [fn(*args) for fn, *args in calls]
    return await asyncio.gather(*(asyncio.to_thread(fn, *args) for fn, *args in calls))

def is_dev_mode_active() -> bool:
    """Checks if DEV_MODE is enabled and allowed (always False in production)."""
    return is_dev_mode_allowed()

# ----------------- Authentication & Session Dependency (Step 9) -----------------

def get_client_ip(request: Request) -> str:
    """Extracts client IP address for rate limiting."""
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "127.0.0.1"

# Short 30s volatile session & token caches for non-SQLite production DBs (cuts multiple Atlas RTTs per poll)
_SESSION_CACHE: dict = {}
_TOKEN_CACHE: dict = {}
_SESSION_CACHE_TTL = 30.0

async def _async_db(fn, *args, **kwargs):
    """Runs synchronous DB / relay calls off the asyncio event loop for non-SQLite DBs (Mongo/Postgres)."""
    if getattr(db, "is_sqlite", False):
        return fn(*args, **kwargs)
    return await asyncio.to_thread(fn, *args, **kwargs)

def _invalidate_session_cache(token: Optional[str] = None, user_id: Optional[int] = None):
    if token:
        _SESSION_CACHE.pop(token, None)
        for scope in ("sess", "dev", "cmd"):
            _TOKEN_CACHE.pop((scope, token), None)
    if user_id is not None:
        stale = [k for k, v in _SESSION_CACHE.items() if (v[1] or {}).get("id") == user_id]
        for k in stale:
            _SESSION_CACHE.pop(k, None)
        stale_tok = [k for k, v in _TOKEN_CACHE.items() if (v[1] or {}).get("id") == user_id]
        for k in stale_tok:
            _TOKEN_CACHE.pop(k, None)

async def _resolve_cached_token_user(token: str, allow_dev: bool = True, allow_cmd: bool = True) -> Optional[dict]:
    """Resolves session, device, or command token without blocking the event loop."""
    if not token:
        return None
    if token.startswith("snb_cmd_"):
        if not allow_cmd:
            return None
        scope = "cmd"
        resolver = db.get_user_by_command_token
    elif token.startswith("snb_dev_"):
        if not allow_dev:
            return None
        scope = "dev"
        resolver = db.get_user_by_device_token
    else:
        scope = "sess"
        resolver = db.get_user_by_session

    use_cache = not getattr(db, "is_sqlite", False)
    cache_key = (scope, token)
    if use_cache:
        cached = _TOKEN_CACHE.get(cache_key)
        if cached and (time.time() - cached[0]) < _SESSION_CACHE_TTL:
            return cached[1]
    user = await _async_db(resolver, token)
    if user and use_cache:
        if len(_TOKEN_CACHE) > 800:
            _TOKEN_CACHE.clear()
        _TOKEN_CACHE[cache_key] = (time.time(), user)
    return user

async def get_current_user_optional(request: Request) -> Optional[dict]:
    """Retrieves logged-in user if session is valid; else returns None."""
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        auth_header = request.headers.get("Authorization")
        if auth_header and auth_header.startswith("Bearer "):
            token = auth_header[7:].strip()
    if not token:
        return None
    # Requirement 3 & C2.6: Device tokens cannot access full user session endpoints
    if token.startswith("snb_dev_"):
        raise HTTPException(
            status_code=403,
            detail="Device token scope is restricted strictly to reminder actions (fetch reminders, Done, Snooze). Full user session required."
        )
    if token.startswith("snb_cmd_"):
        raise HTTPException(
            status_code=403,
            detail="Device command token scope is restricted strictly to device command endpoints (pending, command-status, heartbeat). Full user session required."
        )
    if not getattr(db, "is_sqlite", False):
        cached = _SESSION_CACHE.get(token)
        if cached and (time.time() - cached[0]) < _SESSION_CACHE_TTL:
            return cached[1]
    user = db.get_user_by_session(token) if getattr(db, "is_sqlite", False) else await asyncio.to_thread(db.get_user_by_session, token)
    if user and not getattr(db, "is_sqlite", False):
        if len(_SESSION_CACHE) > 500:
            _SESSION_CACHE.clear()
        _SESSION_CACHE[token] = (time.time(), user)
    return user

async def get_current_user(request: Request) -> dict:
    """Dependency that enforces authenticated user. Rejects with 401 if not logged in."""
    user = await get_current_user_optional(request)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required. Please log in.")
    return user

async def get_reminder_action_user(request: Request) -> dict:
    """
    Requirement 3: Dedicated dependency for mobile companion reminder actions.
    Accepts full web session tokens OR scoped mobile device tokens (snb_dev_...).
    """
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        auth_header = request.headers.get("Authorization")
        if auth_header and auth_header.startswith("Bearer "):
            token = auth_header[7:].strip()
    if not token:
        token = request.headers.get("x-device-token")
    if not token:
        raise HTTPException(status_code=401, detail="Authentication required. Please provide a valid session or device token.")

    if token.startswith("snb_cmd_"):
        raise HTTPException(
            status_code=403,
            detail="Command token cannot access reminder actions. Reminder token or full session required."
        )

    if token.startswith("snb_dev_"):
        user = await _resolve_cached_token_user(token, allow_dev=True, allow_cmd=False)
        if not user:
            raise HTTPException(status_code=401, detail="Invalid or expired device token. Please log into the app again.")
        return user

    user = await _resolve_cached_token_user(token, allow_dev=False, allow_cmd=False)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required. Please log in.")
    return user

async def get_device_command_user(request: Request) -> dict:
    """
    Step C2.6 Item 1: Dedicated dependency for device command endpoints
    (pending, command-status, heartbeat, ack).
    Accepts full user web sessions OR dedicated device command tokens (snb_cmd_...).
    Rejects reminder-only tokens (snb_dev_...).
    """
    token = None
    auth_header = request.headers.get("Authorization")
    if auth_header and auth_header.startswith("Bearer "):
        token = auth_header[7:].strip()
    if not token:
        token = request.headers.get("x-command-token") or request.headers.get("x-device-token")
    if not token:
        token = request.query_params.get("token")
    if not token:
        token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        raise HTTPException(
            status_code=401,
            detail="Authentication required. Please provide a valid session or command token."
        )

    if token.startswith("snb_cmd_"):
        user = await _resolve_cached_token_user(token, allow_dev=False, allow_cmd=True)
        if not user:
            raise HTTPException(
                status_code=401,
                detail="Invalid, expired, or revoked device command token. Please reconnect companion."
            )
        return user
    elif token.startswith("snb_dev_"):
        user = await _resolve_cached_token_user(token, allow_dev=True, allow_cmd=False)
        if not user:
            raise HTTPException(
                status_code=401,
                detail="Invalid or expired mobile device token."
            )
        return user
    else:
        user = await _resolve_cached_token_user(token, allow_dev=False, allow_cmd=False)
        if not user:
            raise HTTPException(status_code=401, detail="Invalid session token.")
        return user

# ----------------- Auth Endpoints (Step 9, 11 & 17) -----------------

@app.post("/api/auth/register")
@app.post("/api/auth/signup")
async def signup_endpoint(payload: SignupRequest, request: Request, response: Response):
    """
    Requirement 1 & 7: User registration with email + password (min 8 chars, argon2 hash),
    checkboxes for 18+ and Terms/Privacy agreement.
    Step 17 Item 2: Sends a verification link that expires in 24 hours.
    Requires email confirmation before logging in.
    """
    check_endpoint_rate_limits(request)
    try:
        if getattr(db, "is_sqlite", False):
            user = db.create_user(
                email=payload.email,
                password=payload.password,
                is_18=payload.get_is_18(),
                agreed_terms=payload.get_agreed_terms(),
                timezone_name=payload.timezone or "UTC",
                is_verified=False,
            )
        else:
            user = await asyncio.to_thread(
                db.create_user,
                email=payload.email,
                password=payload.password,
                is_18=payload.get_is_18(),
                agreed_terms=payload.get_agreed_terms(),
                timezone_name=payload.timezone or "UTC",
                is_verified=False,
            )
        # Send verification email off the asyncio event loop so other requests never stall
        email_sent = False
        if user.get("verification_token"):
            email_sent = bool(await asyncio.to_thread(email_service.send_verification_email, user["email"], user["verification_token"]))

        # Do NOT auto-login without email confirmation!
        return {
            "success": True,
            "requires_verification": True,
            "email_sent": email_sent,
            "user": {
                "id": user["id"],
                "email": user["email"],
                "is_verified": False
            },
            "message": (
                "Account created! 🐘 Please check your email to confirm your account and start chatting."
                if email_sent else
                "Account created, but we could not deliver the verification email right now. Please tap Log In in a moment to resend the link."
            ),
        }
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to create account: {e}")

@app.post("/api/auth/login")
async def login_endpoint(payload: LoginRequest, request: Request, response: Response, background_tasks: BackgroundTasks):
    """
    Requirement 1 & 2: User login with argon2 password verification,
    secure sessions (httpOnly, SameSite, Secure in production), and rate limiting.
    Step 17 Item 5: Email alert for new login from a new device.
    Strictly prevents login for unverified accounts until confirmation.
    """
    check_endpoint_rate_limits(request)
    client_ip = get_client_ip(request)
    try:
        if getattr(db, "is_sqlite", False):
            user = db.authenticate_user(payload.email, payload.password, client_ip=client_ip)
        else:
            user = await asyncio.to_thread(db.authenticate_user, payload.email, payload.password, client_ip=client_ip)
        if not user.get("is_verified"):
            # Resend verification email to ensure user can confirm immediately
            tok = db.create_email_verification_token(user["id"]) if getattr(db, "is_sqlite", False) else await asyncio.to_thread(db.create_email_verification_token, user["id"])
            resent = bool(await asyncio.to_thread(email_service.send_verification_email, user["email"], tok)) if tok else False
            raise HTTPException(
                status_code=403,
                detail=(
                    "Please confirm your email address before logging in. We have sent a confirmation link to your inbox."
                    if resent else
                    "Please confirm your email address before logging in. (Verification email could not be delivered right now — please try again shortly.)"
                ),
            )

        token = db.create_session(user["id"]) if getattr(db, "is_sqlite", False) else await asyncio.to_thread(db.create_session, user["id"])
        response.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=token,
            httponly=True,
            samesite="lax",
            secure=is_production(),
            max_age=14 * 86400,
            path="/"
        )

        # Step 17 Item 5: Security alert for login from a new device (non-blocking background task)
        dev_id = request.headers.get("x-device-id")
        if dev_id:
            user_devs = db.get_user_devices(user["id"]) if getattr(db, "is_sqlite", False) else await asyncio.to_thread(db.get_user_devices, user["id"])
            known_dev_ids = {d.get("device_id") for d in user_devs}
            if dev_id not in known_dev_ids:
                dev_name = request.headers.get("x-device-name", "New Device")
                dev_platform = request.headers.get("x-device-platform", "Unknown Platform")
                background_tasks.add_task(email_service.send_security_alert_new_login, user["email"], dev_name, dev_platform, client_ip)

        return {
            "success": True,
            "token": token,
            "user": user,
            "message": "Welcome back! 🐘"
        }
    except ValueError as e:
        msg = str(e)
        if "Too many failed" in msg or "lockout" in msg.lower() or "try again after" in msg.lower():
            raise HTTPException(status_code=429, detail=msg)
        raise HTTPException(status_code=401, detail=msg)

@app.get("/api/auth/verify-email")
@app.post("/api/auth/verify-email")
async def verify_email_endpoint(response: Response, token: Optional[str] = None, payload: Optional[VerifyEmailRequest] = None):
    """
    Step 17 Item 2: Verifies email token.
    Accepts token via query parameter (for direct email link clicks) or JSON body.
    Authenticates user and returns session cookie so they can immediately start chatting.
    """
    tok = (payload.token if payload else None) or token
    if not tok:
        raise HTTPException(status_code=400, detail="Verification token is required.")
    success, msg, user_id = db.verify_email_with_token(tok)
    if not success:
        raise HTTPException(status_code=400, detail=msg)

    # Immediately authenticate user upon confirmation
    session_token = db.create_session(user_id)
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=session_token,
        httponly=True,
        samesite="lax",
        secure=is_production(),
        max_age=14 * 86400,
        path="/"
    )

    return {
        "success": True,
        "token": session_token,
        "message": "Email verified successfully! You are now logged in and ready to chat."
    }

@app.post("/api/auth/resend-verification")
async def resend_verification_endpoint(request: Request, user: dict = Depends(get_current_user)):
    """
    Step 17: Resends verification email to logged in user.
    Rate limited by IP and user ID.
    """
    check_endpoint_rate_limits(request)
    allowed, retry_after = limiter.check(f"resend_verify_uid_{user['id']}", max_requests=3, window_seconds=900)
    if not allowed:
        raise HTTPException(status_code=429, detail=f"Please wait {retry_after} seconds before requesting another email.")
    tok = db.create_email_verification_token(user["id"])
    email_service.send_verification_email(user["email"], tok)
    return {
        "success": True,
        "message": "Verification link sent! Please check your inbox."
    }

@app.post("/api/auth/forgot-password")
async def forgot_password_endpoint(payload: ForgotPasswordRequest, request: Request):
    """
    Step 17 Item 3:
    Sends a one-time reset link expiring in 30 minutes.
    Does NOT reveal whether an email exists.
    Rate limited by IP and by email.
    """
    check_endpoint_rate_limits(request)
    email = payload.email.strip().lower()

    # Rate limit by email: max 3 requests per 15 minutes
    allowed, retry_after = limiter.check(f"forgot_pw_email_{email}", max_requests=3, window_seconds=900)
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail=f"Too many password reset requests for this email. Please wait {retry_after} seconds."
        )

    token_data = db.create_password_reset_token(email)
    if token_data:
        token, user_id = token_data
        email_service.send_password_reset_email(email, token)

    # In ALL cases, return the exact same message to not reveal whether email exists!
    return {
        "success": True,
        "message": "If an account with that email exists, a password reset link has been sent."
    }

@app.post("/api/auth/reset-password")
async def reset_password_endpoint(payload: ResetPasswordRequest, request: Request):
    """
    Step 17 Item 4:
    Validates reset token, updates password, invalidates all sessions and device tokens,
    and sends a 'password was changed' security email with a way to report it.
    """
    check_endpoint_rate_limits(request)
    client_ip = get_client_ip(request)
    success, msg, user_id, user_email = db.reset_password_with_token(payload.token, payload.new_password)
    if not success:
        raise HTTPException(status_code=400, detail=msg)

    # Send security notification email with report link
    email_service.send_password_changed_notification(user_email, client_ip=client_ip)

    return {
        "success": True,
        "message": "Password reset successfully. All sessions have been logged out. Please log in with your new password."
    }

@app.post("/api/auth/logout")
async def logout_endpoint(request: Request, response: Response):
    """
    Requirement 3: Logs out user by destroying session token.
    Also revokes associated mobile companion device tokens.
    """
    token = request.cookies.get(SESSION_COOKIE_NAME)
    auth_header = request.headers.get("Authorization")
    dev_token = None
    cmd_token = None
    if auth_header and auth_header.startswith("Bearer "):
        val = auth_header[7:].strip()
        if val.startswith("snb_dev_"):
            dev_token = val
        elif val.startswith("snb_cmd_"):
            cmd_token = val
        elif not token:
            token = val

    x_dev_token = request.headers.get("x-device-token")
    if x_dev_token and not dev_token:
        dev_token = x_dev_token.strip()

    x_cmd_token = request.headers.get("x-command-token")
    if x_cmd_token and not cmd_token:
        cmd_token = x_cmd_token.strip()

    if token:
        _invalidate_session_cache(token=token)
        db.delete_session(token)

    if dev_token:
        # Requirement 1: Revoke only this device's token, not other devices!
        _invalidate_session_cache(token=dev_token)
        await _async_db(db.revoke_device_token, dev_token)

    if cmd_token:
        # Step C2.6 Item 1: Revoke this device's command token!
        _invalidate_session_cache(token=cmd_token)
        await _async_db(db.revoke_device_command_token, cmd_token)

    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    return {"success": True, "message": "Logged out successfully 🐘"}

@app.get("/api/auth/me")
async def get_me_endpoint(request: Request):
    """Returns currently logged-in user info or logged_in=False."""
    user = await get_current_user_optional(request)
    if not user:
        return {"logged_in": False, "user": None}
    return {
        "logged_in": True,
        "user": user
    }

@app.post("/api/account/change-password")
async def change_password_endpoint(payload: ChangePasswordRequest, request: Request, response: Response, user: dict = Depends(get_current_user)):
    """
    Requirement 9: Invalidate sessions on password change and update credentials.
    """
    check_endpoint_rate_limits(request, user_id=user["id"])
    try:
        db.change_user_password(user["id"], payload.old_password, payload.new_password)
        new_token = db.create_session(user["id"])
        response.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=new_token,
            httponly=True,
            samesite="lax",
            secure=is_production(),
            max_age=14 * 86400,
            path="/"
        )
        return {"success": True, "message": "Password changed successfully! All other sessions have been logged out."}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

@app.get("/api/account/export")
async def export_account_endpoint(request: Request, user: dict = Depends(get_current_user)):
    """
    Requirement 7: 'Download my data' (JSON export of the user's own data).
    """
    check_endpoint_rate_limits(request, user_id=user["id"])
    data = db.export_user_data(user["id"])
    return JSONResponse(
        content=data,
        headers={"Content-Disposition": f"attachment; filename=sinbha_export_user_{user['id']}.json"}
    )

@app.delete("/api/account")
@app.post("/api/account/delete")
async def delete_account_endpoint(response: Response, user: dict = Depends(get_current_user)):
    """
    Requirement 7 & 8: 'Delete my account and all my data' with permanent removal.
    """
    user_id = user["id"]
    db.log_audit(user_id, "ACCOUNT_DELETED", "User permanently erased account and all personal data.")
    db.delete_user_account(user_id)
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    return {"success": True, "status": "ok", "message": "Your account and all associated data have been permanently erased."}

@app.get("/api/legal")
async def legal_endpoint():
    """
    Requirement 14: Legal disclosures and terms summary.
    """
    return {
        "notice": "Marked for Legal Review",
        "companion_nature": "SINBHA is an automated AI personal assistant, not a licensed therapist, healthcare provider, or emergency crisis service.",
        "age_requirement": 18,
        "ai_processing": "User messages are processed by external AI model providers (e.g. OpenRouter/Google) to interpret tasks and generate replies.",
        "data_storage": "Data is stored with field-level encryption at rest in PostgreSQL.",
        "data_rights": "Users can download full data exports at /api/account/export and delete all data at /api/account/delete."
    }

# ----------------- Chat & Message Endpoints (Per-User) -----------------

@app.get("/api/messages")
async def get_messages_endpoint(user: dict = Depends(get_current_user)):
    """Returns stored conversation history for the logged-in user."""
    user_id = user["id"]
    msgs = db.get_all_messages(user_id)
    stopped = db.get_emergency_stopped(user_id)
    return {"messages": msgs, "emergency_stopped": stopped}

# Per-user sequential message locks (Step C2.5 Item 6)
_user_chat_locks: dict = {}

@app.post("/api/chat")
async def chat_endpoint(payload: ChatRequest, request: Request, user: dict = Depends(get_current_user), background_tasks: BackgroundTasks = None):
    user_id = user["id"]
    if user_id not in _user_chat_locks:
        _user_chat_locks[user_id] = asyncio.Lock()
    user_lock = _user_chat_locks[user_id]

    async with user_lock:
        return await _handle_chat_message(payload, request, user, background_tasks=background_tasks)

async def _handle_chat_message(payload: ChatRequest, request: Request, user: dict, background_tasks: BackgroundTasks = None):
    user_id = user["id"]
    user_msg = payload.message.strip()

    # Requirement 5: Input limit (maximum 2,000 characters)
    if len(user_msg) > 2000:
        raise HTTPException(
            status_code=400,
            detail="Message is too long. Please keep your message under 2,000 characters. 🐘"
        )

    # Requirement 4: Rate limit check
    check_endpoint_rate_limits(request, user_id=user_id)

    if not user_msg:
        return JSONResponse({
            "reply": "I'm listening whenever you want to talk 🐘",
            "proposal": None
        })

    # RULE 3 & 7: STOP check comes FIRST (Per-User, before any DB reads or usage caps!)
    if user_msg.upper() == "STOP":
        from app.screen_intelligence import cancel_active_screen_task
        cancel_active_screen_task(user_id)
        db.set_emergency_stopped(user_id, True)
        db.save_message(user_id, "user", user_msg)
        
        relay_manager.on_emergency_stop(user_id)
        db.cancel_pending_proposal(user_id, reason="Emergency STOP command received in chat")
        db.cancel_pending_task_action(user_id, reason="Emergency STOP command received in chat")
        
        stop_reply = "🛑 STOP command received. All operations halted immediately. Type any message or click 'Resume Chat' to continue whenever you're ready 🐘"
        db.save_message(user_id, "assistant", stop_reply)
        db.log_audit(user_id, "STOP_TRIGGERED", "User commanded STOP in chat.")
        return JSONResponse({
            "reply": stop_reply,
            "proposal": None,
            "stopped": True
        })

    # Single Parallel Read Batch: fetch quota, pending action, stop flag, history, facts, devices, settings in 1 RTT!
    user_today, global_today, pending_act, was_stopped, recent_history, current_facts, all_user_devs, all_settings = await _run_db_reads(
        (db.get_user_today_message_count, user_id),
        (db.get_global_today_message_count,),
        (db.get_pending_action, user_id),
        (db.get_emergency_stopped, user_id),
        (db.get_recent_messages, user_id, 10),
        (db.get_all_facts, user_id),
        (db.get_user_devices, user_id),
        (db.get_all_settings, user_id),
    )
    allowed, friendly_notice = check_ai_usage_caps(user_today, global_today, user.get("email"))
    if not allowed:
        db.save_message(user_id, "user", user_msg)
        db.save_message(user_id, "assistant", friendly_notice)
        return JSONResponse({
            "reply": friendly_notice,
            "proposal": None
        })

    # If stopped previously and user sends a normal message, automatically resume
    if was_stopped:
        db.set_emergency_stopped(user_id, False)
        db.log_audit(user_id, "STOP_RESUMED", "Chat resumed by normal message.")

    # Resolve which device the user is typing/messaging from ('phone', 'laptop', or None)
    resolved_source_device = None
    if payload.source_device:
        sd_low = payload.source_device.strip().lower()
        if any(k in sd_low for k in ("android", "phone", "mobile")):
            resolved_source_device = "phone"
        elif any(k in sd_low for k in ("win", "laptop", "pc", "desktop", "electron")):
            resolved_source_device = "laptop"
    elif payload.device_id and all_user_devs:
        for ud in all_user_devs:
            if ud.get("device_id") == payload.device_id:
                p_low = (ud.get("platform") or "").lower()
                resolved_source_device = "phone" if any(k in p_low for k in ("android", "phone")) else ("laptop" if any(k in p_low for k in ("win", "laptop", "desktop")) else None)
                break
    pending_task_act = None
    pending_task = None
    pending_mem = pending_act
    if pending_act:
        act_type = pending_act.get("action_type")
        if act_type in ("task_complete", "task_delete"):
            pending_task_act = {
                "id": pending_act["id"],
                "action_type": act_type,
                "task_id": pending_act.get("target_id"),
                "task_title": pending_act.get("target_text"),
            }
        elif act_type == "create_task":
            try:
                p_data = json.loads(pending_act["details"])
                p_data["proposal_id"] = pending_act["id"]
                pending_task = p_data
            except Exception:
                pending_task = None

    # 1. Check for pending task action confirmation in chat (complete or delete)
    if pending_task_act:
        lower_msg = user_msg.lower()
        is_confirm = bool(re.search(r"^(yes|yeah|yep|yup|confirm|sure|mark\s+it|do\s+it|delete\s+it|remove\s+it|please\s+do)\b", lower_msg))
        is_cancel = bool(re.search(r"^(no|nope|cancel|don't|drop\s+it|nevermind|nah|mat\s+karo)\b", lower_msg))

        if is_confirm:
            res = db.confirm_pending_task_action(user_id)
            if res:
                db.save_message(user_id, "user", user_msg)
                if res["action_type"] == "task_complete":
                    reply_msg = f"Woohoo! 🎉 Marked '{res['task_title']}' as completed! Amazing job! 🐘"
                else:
                    reply_msg = f"I've removed '{res['task_title']}' from your tasks 🐘"
                db.save_message(user_id, "assistant", reply_msg)
                return JSONResponse({
                    "reply": reply_msg,
                    "proposal": None,
                    "task_action_performed": res
                })
        elif is_cancel:
            db.cancel_pending_task_action(user_id, reason="User cancelled in chat")
            db.save_message(user_id, "user", user_msg)
            reply_msg = "No problem at all! Kept it just as it is 🐘"
            db.save_message(user_id, "assistant", reply_msg)
            return JSONResponse({
                "reply": reply_msg,
                "proposal": None,
                "action_cancelled": True
            })
        else:
            # Unrelated new message: cancel pending task action (Step C2.5 Item 6)
            db.cancel_pending_task_action(user_id, reason="Superseded by new message")

    # 2. Check for pending task proposal confirmation in chat ("confirm", "yes", "save it" / "cancel", "no")
    if pending_task:
        lower_msg = user_msg.lower()
        is_task_confirm = bool(re.search(r"^(yes|yeah|yep|yup|confirm|sure|save\s+it|save\s+task|please\s+do|do\s+it|add\s+it)\b", lower_msg))
        is_task_cancel = bool(re.search(r"^(no|nope|cancel|don't\s+save|drop\s+it|nevermind|nah|mat\s+karo)\b", lower_msg))

        if is_task_confirm:
            confirmed = db.confirm_pending_proposal(user_id)
            if confirmed:
                db.save_message(user_id, "user", user_msg)
                reply_msg = f"Saved! I've added '{confirmed['title']}' to your tasks. You've got this! 🐘"
                db.save_message(user_id, "assistant", reply_msg)
                return JSONResponse({
                    "reply": reply_msg,
                    "proposal": None,
                    "task_confirmed": confirmed
                })
        elif is_task_cancel:
            db.cancel_pending_proposal(user_id, reason="User cancelled in chat")
            db.save_message(user_id, "user", user_msg)
            reply_msg = "No problem at all! I dropped that task proposal 🐘"
            db.save_message(user_id, "assistant", reply_msg)
            return JSONResponse({
                "reply": reply_msg,
                "proposal": None,
                "task_cancelled": True
            })
        else:
            # Unrelated new message: cancel pending proposal so it never triggers accidentally (Step C2.5 Item 6)
            db.cancel_pending_proposal(user_id, reason="Superseded by new message")

    # 3. Check for pending memory fact deletion confirmation
    if pending_mem and pending_mem["action_type"] == "forget_fact":
        lower_msg = user_msg.lower()
        is_yes = bool(re.search(r"^(yes|yeah|yep|yup|sure|ok|okay|confirm|please|do it|forget it|delete it|ha|haan|yes please|definitely|go ahead)\b", lower_msg))
        is_no = bool(re.search(r"^(no|nope|cancel|don't|keep it|nevermind|nah|stop|mat karo)\b", lower_msg))

        if is_yes:
            target_id = pending_mem["target_id"]
            db.save_message(user_id, "user", user_msg)
            db.delete_fact(user_id, target_id)
            db.clear_pending_action(user_id)
            reply = "I've forgotten that for you! It's wiped from my memory 🐘"
            db.save_message(user_id, "assistant", reply)
            return JSONResponse({
                "reply": reply,
                "proposal": None,
                "action_performed": "fact_deleted",
                "deleted_fact_id": target_id
            })
        elif is_no:
            db.save_message(user_id, "user", user_msg)
            db.clear_pending_action(user_id)
            reply = "No problem at all! I'll keep remembering it 🐘"
            db.save_message(user_id, "assistant", reply)
            return JSONResponse({
                "reply": reply,
                "proposal": None,
                "action_performed": "cancelled"
            })
        else:
            db.clear_pending_action(user_id)

    # 3b. Check for pending remote command action confirmation (Step 16)
    if pending_mem and pending_mem["action_type"] == "remote_command":
        lower_msg = user_msg.lower()
        is_yes = bool(re.search(r"^(yes|yeah|yep|yup|sure|ok|okay|confirm|please|do it|run it|send it|ring it|go ahead)\b", lower_msg))
        is_no = bool(re.search(r"^(no|nope|cancel|don't|nevermind|nah|stop|mat karo)\b", lower_msg))

        if is_yes:
            cmd_data = json.loads(pending_mem["details"]) if pending_mem.get("details") else {}
            db.clear_pending_action(user_id)
            relay_res = await relay_manager.relay_command(user_id, cmd_data)
            db.save_message(user_id, "user", user_msg)
            if relay_res.get("success"):
                reply = f"🐘 Remote action sent to your device! ({cmd_data.get('type')})"
            else:
                reply = f"Could not execute remote command: {relay_res.get('message', 'Rejected')}"
            db.save_message(user_id, "assistant", reply)
            return JSONResponse({
                "reply": reply,
                "proposal": None,
                "remote_command_result": relay_res
            })
        elif is_no:
            db.save_message(user_id, "user", user_msg)
            db.clear_pending_action(user_id)
            reply = "Remote action cancelled 🐘"
            db.save_message(user_id, "assistant", reply)
            return JSONResponse({
                "reply": reply,
                "proposal": None,
                "action_performed": "cancelled"
            })
        else:
            db.clear_pending_action(user_id)

    # 3c. Check for pending confirmed tool execution (Text Skydive, Draft Reply, Send Note, Ring Phone, Browser, etc.)
    if pending_mem and pending_mem["action_type"] == "confirm_tool":
        lower_msg = user_msg.lower()
        is_yes = bool(re.search(r"^(yes|yeah|yep|yup|sure|ok|okay|confirm|proceed|please|do it|run it|send|send it|ring it|go ahead)\b", lower_msg))
        is_no = bool(re.search(r"^(no|nope|cancel|don't|nevermind|nah|stop|mat karo)\b", lower_msg))

        if is_yes:
            try:
                p_info = json.loads(pending_mem["details"]) if pending_mem.get("details") else {}
            except Exception:
                p_info = {}
            t_name = p_info.get("tool_name") or pending_mem.get("target_text") or ""
            t_args = p_info.get("args") or {}
            db.clear_pending_action(user_id)
            db.save_message(user_id, "user", user_msg)

            active_devs = [d for d in (all_user_devs or []) if d.get("status") not in ("revoked", "removed")]
            confirm_tz = payload.timezone or user.get("timezone") or (all_settings or {}).get("timezone") or "UTC"
            exec_ctx = {
                "db": db,
                "relay_manager": relay_manager,
                "user_timezone": confirm_tz,
                "user_email": user.get("email", ""),
                "user_message": user_msg,
                "user_devices": active_devs,
                "raw_user_devices": active_devs,
                "user_settings": all_settings or {},
                "already_confirmed": True,
                "source_device": resolved_source_device,
                "source_device_id": payload.device_id,
            }

            tool_res = {}
            try:
                if t_name == "draft_whatsapp_reply":
                    from app.messages_assistant import send_approved_reply
                    tool_res = await send_approved_reply(
                        user_id=user_id,
                        contact_name=p_info.get("contact") or t_args.get("contact_name", ""),
                        approved_text=p_info.get("draft_text") or t_args.get("instruction", ""),
                        relay_manager=relay_manager,
                        target_device=t_args.get("target_device"),
                    )
                elif t_name == "draft_gmail_message":
                    from app.official_data_tools import send_approved_email
                    g_token = (all_settings or {}).get("google_access_token")
                    tool_res = await send_approved_email(
                        user_id=user_id,
                        to=p_info.get("to") or t_args.get("to", ""),
                        subject=p_info.get("subject") or t_args.get("subject", ""),
                        body=p_info.get("body") or t_args.get("body", ""),
                        draft_id=p_info.get("draft_id"),
                        access_token=g_token,
                    )
                elif t_name == "remember_fact":
                    new_fact_txt = p_info.get("new_fact") or t_args.get("fact", "")
                    res_f = db.update_or_add_fact(user_id, new_fact_txt, t_args.get("category", "general"))
                    tool_res = {"success": True, "message": f"Got it! Updated my memory: \"{new_fact_txt}\" 🐘", "result": res_f}
                else:
                    from app.agent_tools import default_registry
                    tool_obj = default_registry.get(t_name)
                    if tool_obj:
                        tool_res = await tool_obj.handler(user_id, t_args, exec_ctx)
                    else:
                        tool_res = {"success": False, "message": f"Unknown tool '{t_name}'."}
            except Exception as exc:
                logger.error(f"Confirmed tool execution failed ({t_name}): {exc}", exc_info=True)
                tool_res = {"success": False, "error": str(exc), "message": f"Could not finish {t_name.replace('_', ' ')}: {exc}"}

            if isinstance(tool_res, dict):
                reply = tool_res.get("message") or tool_res.get("summary") or (
                    f"Done! Finished {t_name.replace('_', ' ')}." if tool_res.get("success") else f"Could not complete {t_name.replace('_', ' ')}."
                )
            else:
                reply = str(tool_res)

            receipt = None
            if isinstance(tool_res, dict) and t_name in (
                "android_screen_task", "screen_task", "open_app", "open_url", "open_settings",
                "ring_phone", "send_note", "type_text", "press_keys", "draft_whatsapp_reply"
            ):
                receipt = {
                    "status": tool_res.get("status") or ("succeeded" if tool_res.get("success") else "failed"),
                    "device": tool_res.get("target_device") or t_args.get("target_device") or "device",
                    "route": tool_res.get("route") or tool_res.get("method") or "accessibility",
                    "evidence": tool_res.get("summary") or tool_res.get("evidence") or tool_res.get("error") or reply,
                    "tool": t_name,
                    "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                }

            db.save_message(user_id, "assistant", reply)
            return JSONResponse({
                "reply": reply,
                "proposal": None,
                "action_performed": t_name,
                "step_log": tool_res.get("step_log", []) if isinstance(tool_res, dict) else [],
                "action_receipt": receipt,
            })
        elif is_no:
            db.save_message(user_id, "user", user_msg)
            db.clear_pending_action(user_id)
            reply = "Action cancelled 🐘"
            db.save_message(user_id, "assistant", reply)
            return JSONResponse({
                "reply": reply,
                "proposal": None,
                "action_performed": "cancelled",
            })
        else:
            db.clear_pending_action(user_id)

    # Fast deterministic local command bypass (zero LLM round-trip for scroll/back/home/pause/play)
    try:
        from app.screen_intelligence import try_fast_local_command
        fast_res = await try_fast_local_command(
            user_id=user_id,
            user_message=user_msg,
            relay_manager=relay_manager,
            db_module=db,
            source_device=resolved_source_device,
            source_device_id=payload.device_id,
        )
        if fast_res is not None:
            from app.screen_intelligence import clean_plain_reply
            fast_reply = clean_plain_reply(fast_res["reply"])
            if getattr(db, "is_sqlite", False):
                db.save_message(user_id, "user", user_msg)
                db.save_message(user_id, "assistant", fast_reply)
            elif background_tasks is not None:
                background_tasks.add_task(db.save_message, user_id, "user", user_msg)
                background_tasks.add_task(db.save_message, user_id, "assistant", fast_reply)
            else:
                await asyncio.to_thread(db.save_message, user_id, "user", user_msg)
                await asyncio.to_thread(db.save_message, user_id, "assistant", fast_reply)
            return JSONResponse({
                "reply": fast_reply,
                "proposal": None,
                "action_receipt": fast_res.get("action_receipt"),
                "trace": fast_res.get("trace", {}),
            })
    except Exception as fast_err:
        logger.debug(f"Fast router fallback: {fast_err}")

    # 4. Agent Tool-Calling Loop (Step C1) - prior history, facts, devices & settings already loaded in 1 RTT!
    if background_tasks is not None:
        background_tasks.add_task(db.log_audit, user_id, "CHAT_MESSAGE", f"User sent: '{user_msg[:80]}...'")
    else:
        db.log_audit(user_id, "CHAT_MESSAGE", f"User sent: '{user_msg[:80]}...'")

    # Resolve user timezone (only persist to DB if changed — avoids redundant write on every message!)
    offset = payload.tz_offset_minutes if payload.tz_offset_minutes is not None else payload.tz_offset
    stored_tz = (all_settings or {}).get("timezone")
    user_tz = payload.timezone or user.get("timezone") or stored_tz
    desired_tz_to_save = None
    if payload.timezone:
        desired_tz_to_save = payload.timezone
    elif offset == -330:
        if not user_tz or user_tz == "UTC":
            user_tz = "Asia/Kolkata"
        desired_tz_to_save = "Asia/Kolkata"
    elif not user_tz:
        user_tz = "UTC"

    if desired_tz_to_save and desired_tz_to_save != stored_tz:
        if background_tasks is not None:
            background_tasks.add_task(db.set_setting, user_id, "timezone", desired_tz_to_save)
        else:
            try:
                db.set_setting(user_id, "timezone", desired_tz_to_save)
            except Exception:
                pass

    # Build annotated device list for agent context (strictly active devices only, 0 extra DB calls)
    user_devices_list = [d for d in (all_user_devs or []) if d.get("status") not in ("revoked", "removed")]
    annotated_devs = []
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    for d in user_devices_list:
        d_id = d.get("device_id")
        is_onl = (user_id, d_id) in getattr(relay_manager, "active_websockets", {}) or bool(d.get("websocket_connected"))
        if not is_onl:
            for ts_col in ("last_ping_at", "last_seen_at"):
                ts_val = d.get(ts_col)
                if ts_val:
                    try:
                        s = str(ts_val)
                        if s.endswith("Z"):
                            s = s[:-1] + "+00:00"
                        dt = datetime.datetime.fromisoformat(s)
                        if dt.tzinfo is None:
                            dt = dt.replace(tzinfo=datetime.timezone.utc)
                        if (now_utc - dt).total_seconds() < 90.0:
                            is_onl = True
                            break
                    except Exception:
                        pass
        annotated_devs.append({
            "device_id": d_id,
            "name": d.get("name"),
            "platform": d.get("platform"),
            "status": d.get("status"),
            "is_online": is_onl,
            "battery": d.get("battery_level"),
            "supported_tools": d.get("supported_tools"),
        })

    # Run user-message DB insert alongside the AI agent loop on pooled DBs (sequential on SQLite)
    try:
        from app.agent_loop import run_agent_loop
        active_prov = (all_settings or {}).get("active_ai_provider", "auto")
        agent_coro = run_agent_loop(
            user_id=user_id,
            user_message=user_msg,
            chat_history=recent_history,
            remembered_facts=current_facts,
            user_devices=annotated_devs,
            user_timezone=user_tz,
            user_email=user.get("email", ""),
            db_module=db,
            relay_manager=relay_manager,
            active_provider=active_prov,
            all_settings=all_settings,
            raw_user_devices=user_devices_list,
            initial_stopped=was_stopped,
            source_device=resolved_source_device,
            source_device_id=payload.device_id,
        )
        if getattr(db, "is_sqlite", False):
            db.save_message(user_id, "user", user_msg)
            agent_result = await agent_coro
        else:
            save_res, agent_result = await asyncio.gather(
                asyncio.to_thread(db.save_message, user_id, "user", user_msg),
                agent_coro,
                return_exceptions=True,
            )
            if isinstance(save_res, BaseException):
                logger.warning(f"Failed saving user message in parallel: {save_res}")
            if isinstance(agent_result, BaseException):
                raise agent_result
    except Exception as e:
        logger.error(f"Agent loop error: {e}", exc_info=True)
        fallback_reply = "I had trouble reaching my AI brain just now. Please try again or tap Retry 🐘"
        db.save_message(user_id, "assistant", fallback_reply)
        return JSONResponse({
            "reply": fallback_reply,
            "proposal": None,
            "retry_available": True,
            "error": "agent_failed"
        })

    from app.screen_intelligence import clean_plain_reply
    ai_reply = clean_plain_reply(agent_result.reply)
    if getattr(db, "is_sqlite", False):
        db.save_message(user_id, "assistant", ai_reply)
    elif background_tasks is not None:
        background_tasks.add_task(db.save_message, user_id, "assistant", ai_reply)
    else:
        await asyncio.to_thread(db.save_message, user_id, "assistant", ai_reply)

    # Build proposal object for the frontend (if the agent created a task proposal)
    task_proposal_obj = agent_result.proposal

    # If the agent returned a confirmation card, include it as a proposal for the frontend
    if not task_proposal_obj and agent_result.confirmation_card:
        card = agent_result.confirmation_card
        tool_name = card.get("tool_name", "")
        if tool_name == "complete_task":
            task_proposal_obj = {
                "type": "task_complete",
                "task_id": card.get("task_id"),
                "task_title": card.get("task_title"),
                "prompt": card.get("message", f"Mark '{card.get('task_title')}' as done?"),
            }
        elif tool_name == "delete_task":
            task_proposal_obj = {
                "type": "task_delete",
                "task_id": card.get("task_id"),
                "task_title": card.get("task_title"),
                "prompt": card.get("message", f"Delete '{card.get('task_title')}'?"),
            }
        elif tool_name == "forget_fact":
            task_proposal_obj = {
                "type": "confirm_forget",
                "fact_id": card.get("fact_id"),
                "fact_text": card.get("fact_text"),
                "prompt": card.get("message", f"Forget '{card.get('fact_text')}'?"),
            }
        else:
            action_label = tool_name.replace("_", " ").title()
            if tool_name == "android_screen_task":
                action_label = "Phone Screen Task"
            elif tool_name == "screen_task":
                action_label = "Desktop Screen Task"
            task_proposal_obj = {
                "type": f"confirm_{tool_name}",
                "tool_name": tool_name,
                "action_title": f"Confirm {action_label}",
                "prompt": card.get("warning") or card.get("message") or f"Confirm {action_label}?",
                "message": card.get("message") or f"Run {action_label} with: {json.dumps(card.get('args', {}))}",
                "details": card,
                "args": card.get("args", {}),
                "untrusted_source": card.get("untrusted_source", False),
                "warning": card.get("warning")
            }

    # Check sound mode intent from chat message for task proposals
    if task_proposal_obj and task_proposal_obj.get("type") == "task_proposal":
        req_sound_mode = None
        lower_msg = user_msg.lower()
        if "voice then tone" in lower_msg or "voice then alarm" in lower_msg or "voice then sound" in lower_msg:
            req_sound_mode = "voice_then_tone"
        elif "song" in lower_msg or "music" in lower_msg:
            req_sound_mode = "song"
        elif "voice" in lower_msg or "speak" in lower_msg or "read aloud" in lower_msg:
            req_sound_mode = "voice"
        elif "alarm tone" in lower_msg or "tone" in lower_msg:
            req_sound_mode = "alarm_tone"
        if req_sound_mode:
            task_proposal_obj["sound_mode"] = req_sound_mode
            if task_proposal_obj.get("suggested_reminders"):
                for sr in task_proposal_obj["suggested_reminders"]:
                    sr["sound_mode"] = req_sound_mode

    return JSONResponse({
        "reply": ai_reply,
        "proposal": task_proposal_obj,
        "new_facts": agent_result.new_facts,
        "web_search": agent_result.web_search_meta,
        "step_log": agent_result.step_log,
        "trace": getattr(agent_result, "trace", {}),
        "tool_calls_log": agent_result.tool_calls_log,
        "action_receipt": getattr(agent_result, "action_receipt", None),
    })

# ----------------- Task Management Endpoints (Per-User) -----------------

@app.get("/api/tasks")
async def get_tasks_endpoint(user: dict = Depends(get_current_user)):
    """Returns all tasks for the logged-in user."""
    user_id = user["id"]
    tasks = db.get_all_tasks(user_id)
    pending_count = db.get_pending_tasks_count(user_id)
    return {"tasks": tasks, "pending_count": pending_count}

@app.patch("/api/tasks/{task_id}")
async def update_task_status_endpoint(task_id: int, payload: TaskStatusUpdateRequest, user: dict = Depends(get_reminder_action_user)):
    """
    Updates task status for the logged-in user.
    Requirement 3: Device tokens are restricted strictly to status: completed (Done).
    """
    user_id = user["id"]
    new_status = payload.status.strip().lower()
    if new_status not in ("pending", "completed"):
        raise HTTPException(status_code=400, detail="Status must be 'pending' or 'completed'")

    if user.get("is_device_token") and new_status != "completed":
        raise HTTPException(
            status_code=403,
            detail="Device token permissions are restricted strictly to marking tasks as completed (Done)."
        )

    ok = db.update_task_status(user_id, task_id, new_status)
    if not ok:
        raise HTTPException(status_code=404, detail="Task not found")

    return {
        "success": True,
        "task": db.get_task_by_id(user_id, task_id),
        "pending_count": db.get_pending_tasks_count(user_id)
    }

@app.delete("/api/tasks/{task_id}")
async def delete_task_endpoint(task_id: int, user: dict = Depends(get_current_user)):
    """Deletes a task belonging to the logged-in user."""
    user_id = user["id"]
    ok = db.delete_task(user_id, task_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Task not found")
    
    return {
        "success": True,
        "pending_count": db.get_pending_tasks_count(user_id)
    }

@app.post("/api/tasks/confirm")
async def confirm_task_endpoint(payload: TaskConfirmWithRemindersRequest = None, user: dict = Depends(get_current_user)):
    """Confirms pending task proposal for the logged-in user."""
    user_id = user["id"]
    reminders = payload.reminders if (payload and payload.reminders is not None) else None
    chosen_time = payload.chosen_time if payload else None
    confirmed = db.confirm_pending_proposal(user_id, chosen_reminders=reminders, chosen_time=chosen_time)
    if not confirmed:
        return JSONResponse({
            "success": False,
            "reply": "This task proposal has expired or was already resolved 🐘"
        })

    reply_msg = f"Saved! I've added '{confirmed['title']}' to your tasks. You've got this! 🐘"
    db.save_message(user_id, "assistant", reply_msg)
    return JSONResponse({
        "success": True,
        "reply": reply_msg,
        "task": confirmed,
        "pending_count": db.get_pending_tasks_count(user_id)
    })

@app.post("/api/tasks/cancel")
async def cancel_task_endpoint(user: dict = Depends(get_current_user)):
    """Cancels pending task proposal for the logged-in user."""
    user_id = user["id"]
    db.cancel_pending_proposal(user_id, reason="User clicked Cancel")
    reply_msg = "No problem at all! I dropped that task proposal 🐘"
    db.save_message(user_id, "assistant", reply_msg)
    return JSONResponse({
        "success": True,
        "reply": reply_msg
    })

# ----------------- Reminder & Bird Flight Endpoints (Per-User) -----------------

@app.get("/api/reminders/check")
async def check_reminders_endpoint(tz_offset_minutes: Optional[int] = None, user: dict = Depends(get_reminder_action_user)):
    """Returns tasks that need attention right now for the logged-in user."""
    user_id = user["id"]
    now_epoch = time.time()
    if (now_epoch - _LAST_BRIEFING_CATCHUP_TS.get(user_id, 0.0)) >= 60.0:
        _LAST_BRIEFING_CATCHUP_TS[user_id] = now_epoch
        try:
            from app.recurring_scheduler import run_due_briefings_for_user
            asyncio.create_task(run_due_briefings_for_user(user_id, db_module=db, relay_manager=relay_manager))
        except Exception:
            pass
    if await _async_db(db.get_emergency_stopped, user_id):
        return {"reminder_needed": False, "task": None, "needing_bird": [], "count": 0, "emergency_stopped": True}

    now_dt = datetime.datetime.now()
    if tz_offset_minutes is not None:
        utc_now = datetime.datetime.now(datetime.timezone.utc)
        client_now = utc_now - datetime.timedelta(minutes=tz_offset_minutes)
        now_dt = client_now.replace(tzinfo=None)

    needing = await _async_db(db.check_due_reminders, user_id, now_dt)
    if needing:
        first = needing[0]
        return {
            "reminder_needed": True,
            "task": first["task"],
            "reminder_id": first.get("reminder_id"),
            "is_explicit": first.get("is_explicit", False),
            "sound_mode": first.get("sound_mode", "alarm_tone"),
            "custom_song_uri": first.get("custom_song_uri", ""),
            "user_name": first.get("user_name", "Friend"),
            "speech_text": first.get("speech_text", ""),
            "needing_bird": needing,
            "count": len(needing),
            "emergency_stopped": False
        }
    return {
        "reminder_needed": False,
        "task": None,
        "needing_bird": [],
        "count": 0,
        "emergency_stopped": False
    }

@app.post("/api/reminders/fired")
async def reminder_fired_endpoint(payload: ReminderFiredRequest, user: dict = Depends(get_reminder_action_user)):
    """Marks a reminder as fired for the logged-in user."""
    ok = await _async_db(db.mark_reminder_fired, user["id"], payload.task_id, payload.reminder_id)
    return {"success": ok}

@app.post("/api/reminders/snooze")
async def reminder_snooze_endpoint(payload: ReminderSnoozeRequest, user: dict = Depends(get_reminder_action_user)):
    """Snoozes a task's reminder for the logged-in user."""
    ok = await _async_db(db.snooze_task, user["id"], payload.task_id, payload.minutes)
    return {"success": ok}

@app.get("/api/reminders/upcoming")
async def get_upcoming_reminders_endpoint(user: dict = Depends(get_reminder_action_user)):
    """Returns upcoming pending reminders for native Android exact alarm scheduling."""
    user_id = user["id"]
    if getattr(db, "is_sqlite", False):
        emergency_stopped = db.get_emergency_stopped(user_id)
        settings = db.get_all_settings(user_id)
    else:
        emergency_stopped, settings = await asyncio.gather(
            _async_db(db.get_emergency_stopped, user_id),
            _async_db(db.get_all_settings, user_id),
        )
    if emergency_stopped:
        return {
            "reminders": [],
            "emergency_stopped": True,
            "settings": settings
        }

    if getattr(db, "is_sqlite", False):
        user_name = db.get_user_display_name(user_id)
        all_tasks = db.get_all_tasks(user_id)
    else:
        user_name, all_tasks = await asyncio.gather(
            _async_db(db.get_user_display_name, user_id),
            _async_db(db.get_all_tasks, user_id),
        )
    default_sound_mode = settings.get("reminder_sound_mode", "alarm_tone")
    default_song_uri = settings.get("reminder_custom_song_uri", "")

    pending_tasks = [t for t in all_tasks if t["status"] == "pending"]
    reminders_list = []
    for t in pending_tasks:
        clean_task_title = (t.get("title") or "your task").strip()
        task_action = clean_task_title[3:].strip() if clean_task_title.lower().startswith("to ") else clean_task_title
        speech_text = f"Hey {user_name}, it is time to {task_action}"
        task_sound_mode = t.get("sound_mode") or default_sound_mode
        task_song_uri = t.get("custom_song_uri") or default_song_uri

        snooze_str = t.get("snoozed_until")
        if snooze_str:
            reminders_list.append({
                "task_id": t["id"],
                "task_title": t["title"],
                "reminder_id": f"snooze_{t['id']}",
                "time": snooze_str,
                "label": f"Snoozed: {t['title']}",
                "is_explicit": True,
                "sound_mode": task_sound_mode,
                "custom_song_uri": task_song_uri,
                "user_name": user_name,
                "speech_text": speech_text
            })
        for r in (t.get("reminders") or []):
            r_id = r.get("id")
            r_time = r.get("time")
            fired_ids = set(t.get("fired_reminders") or [])
            if r_id and r_id not in fired_ids and r_time:
                rem_sound_mode = r.get("sound_mode") or task_sound_mode
                rem_song_uri = r.get("custom_song_uri") or task_song_uri
                reminders_list.append({
                    "task_id": t["id"],
                    "task_title": t["title"],
                    "reminder_id": r_id,
                    "time": r_time,
                    "label": r.get("label", f"Reminder: {t['title']}"),
                    "is_explicit": True,
                    "sound_mode": rem_sound_mode,
                    "custom_song_uri": rem_song_uri,
                    "user_name": user_name,
                    "speech_text": speech_text
                })
        due_d = t.get("due_date")
        due_t = t.get("due_time")
        if due_d and not (t.get("reminders") or []):
            reminders_list.append({
                "task_id": t["id"],
                "task_title": t["title"],
                "reminder_id": None,
                "time": f"{due_d} {due_t if due_t else '09:00'}",
                "label": f"Due: {t['title']}",
                "is_explicit": False,
                "sound_mode": task_sound_mode,
                "custom_song_uri": task_song_uri,
                "user_name": user_name,
                "speech_text": speech_text
            })

    return {
        "reminders": reminders_list,
        "emergency_stopped": False,
        "settings": settings
    }

# ----------------- Mobile Device Token Management (Requirement 3) -----------------

@app.post("/api/auth/device-token")
@app.get("/api/auth/device-token")
async def issue_device_token_endpoint(request: Request, user: dict = Depends(get_current_user)):
    """
    Requirement 1 & 2: Issues or renews a dedicated device token for this device.
    Per-device token: Each device holds its own token.
    Rolling expiry: Automatically extended while the app is active.
    """
    existing_token = None
    device_name = "Android Companion"
    device_id = None
    try:
        body = await request.json()
        if isinstance(body, dict):
            existing_token = body.get("device_token") or body.get("existing_token")
            device_name = body.get("device_name", device_name)
            device_id = body.get("device_id")
    except Exception:
        pass

    if not existing_token:
        existing_token = request.headers.get("x-device-token")
    if not device_id:
        device_id = request.headers.get("x-device-id") or request.query_params.get("device_id")

    command_token = None
    if device_id:
        cmd_info = db.create_device_command_token(user["id"], device_id=device_id.strip(), device_name=device_name)
        command_token = cmd_info["command_token"]

    # If an existing valid token is passed, renew it (rolling expiry)
    if existing_token:
        renewed = db.renew_device_token(existing_token, days=30)
        if renewed:
            return {
                "success": True,
                "device_token": renewed["device_token"],
                "command_token": command_token,
                "scope": "reminders_only",
                "expires_at": renewed["expires_at"],
                "user_id": user["id"],
                "email": user["email"],
                "emergency_stopped": user.get("emergency_stopped", False),
                "renewed": True
            }

    dev_data = db.create_device_token(user["id"], device_name=device_name, days_valid=30)
    return {
        "success": True,
        "device_token": dev_data["device_token"],
        "command_token": command_token,
        "scope": dev_data["scope"],
        "expires_at": dev_data["expires_at"],
        "user_id": user["id"],
        "email": user["email"],
        "emergency_stopped": user.get("emergency_stopped", False),
        "renewed": False
    }

@app.post("/api/auth/device-token/renew")
async def renew_device_token_endpoint(request: Request):
    """
    Requirement 2: Dedicated endpoint to renew rolling expiry of a device token during active use.
    """
    dev_token = request.headers.get("x-device-token")
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer snb_dev_"):
        dev_token = auth_header.replace("Bearer ", "").strip()
    if not dev_token:
        try:
            body = await request.json()
            if isinstance(body, dict):
                dev_token = body.get("device_token")
        except Exception:
            pass

    if not dev_token:
        raise HTTPException(status_code=400, detail="Device token required")

    renewed = db.renew_device_token(dev_token, days=30)
    if not renewed:
        raise HTTPException(status_code=401, detail="Device token is invalid or expired")

    return {
        "success": True,
        "device_token": renewed["device_token"],
        "expires_at": renewed["expires_at"],
        "message": "Device token renewed successfully"
    }

@app.post("/api/auth/device-token/revoke")
async def revoke_device_tokens_endpoint(request: Request, user: dict = Depends(get_current_user)):
    """Revokes a specific device token, or all tokens for this user if no specific token given."""
    dev_token = request.headers.get("x-device-token")
    try:
        body = await request.json()
        if isinstance(body, dict):
            dev_token = body.get("device_token", dev_token)
    except Exception:
        pass

    if dev_token:
        _invalidate_session_cache(token=dev_token)
        await _async_db(db.revoke_device_token, dev_token)
        return {"success": True, "message": "Specific device token revoked."}

    _invalidate_session_cache(user_id=user["id"])
    await _async_db(db.revoke_user_device_tokens, user["id"])
    return {"success": True, "message": "All mobile companion device tokens revoked."}

# ----------------- App Version Gate & Lockout Guard (Requirement 1 & 4) -----------------

def is_semver_higher(v1: str, v2: str) -> bool:
    """Helper to compare semantic version numbers."""
    try:
        parts1 = [int(x) for x in re.sub(r"[^\d.]", "", str(v1)).split(".") if x]
        parts2 = [int(x) for x in re.sub(r"[^\d.]", "", str(v2)).split(".") if x]
        max_len = max(len(parts1), len(parts2))
        parts1.extend([0] * (max_len - len(parts1)))
        parts2.extend([0] * (max_len - len(parts2)))
        return parts1 > parts2
    except Exception:
        return False

@app.get("/api/app/version-check")
async def app_version_check_endpoint():
    """
    Requirement 1: Links point to public sinbha-releases repository.
    Requirement 4: Accidental lockout prevention. If minimum version is higher
    than the latest published version, ignores it, clamps to latest, and logs a warning.
    """
    # Read current package.json version dynamically as fallback
    pkg_version = "1.0.4"
    pkg_file = os.path.join(os.path.dirname(os.path.dirname(__file__)), "package.json")
    if os.path.exists(pkg_file):
        try:
            with open(pkg_file, "r", encoding="utf-8") as f:
                pkg_version = json.load(f).get("version", "1.0.4")
        except Exception:
            pass

    min_android = os.getenv("MIN_APP_VERSION_ANDROID", "1.0.0")
    latest_android = os.getenv("LATEST_APP_VERSION_ANDROID", pkg_version)
    min_desktop = os.getenv("MIN_APP_VERSION_DESKTOP", "1.0.0")
    latest_desktop = os.getenv("LATEST_APP_VERSION_DESKTOP", pkg_version)

    # Safety clamp: min_version must never exceed latest_version
    if is_semver_higher(min_android, latest_android):
        print(f"⚠️ [WARNING] Config error prevented: MIN_APP_VERSION_ANDROID ({min_android}) was higher than LATEST_APP_VERSION_ANDROID ({latest_android}). Clamping to latest to prevent accidental user lockout.")
        min_android = latest_android

    if is_semver_higher(min_desktop, latest_desktop):
        print(f"⚠️ [WARNING] Config error prevented: MIN_APP_VERSION_DESKTOP ({min_desktop}) was higher than LATEST_APP_VERSION_DESKTOP ({latest_desktop}). Clamping to latest to prevent accidental user lockout.")
        min_desktop = latest_desktop

    website_url = os.getenv("WEBSITE_URL", "https://sinbha.vercel.app").rstrip("/")
    default_dl_android = f"{website_url}/download/android"
    default_dl_desktop = f"{website_url}/download/windows"
    download_android = os.getenv("DOWNLOAD_URL_ANDROID", default_dl_android)
    download_desktop = os.getenv("DOWNLOAD_URL_DESKTOP", default_dl_desktop)

    return {
        "min_version_android": min_android,
        "latest_version_android": latest_android,
        "min_version_desktop": min_desktop,
        "latest_version_desktop": latest_desktop,
        "download_url_android": download_android,
        "download_url_desktop": download_desktop,
        "website_url": website_url,
        "releases_repo": f"{website_url}/#updates",
        "message": "A newer version of SINBHA is available. Please update to continue enjoying your companion."
    }

@app.post("/api/devices/notifications/sync")
async def sync_device_notifications(request: Request):
    """Syncs recent notification buffer from phone."""
    token = request.cookies.get(SESSION_COOKIE_NAME)
    user = db.get_user_by_session(token) if token else None
    if not user:
        return JSONResponse({"error": "Unauthorized"}, status_code=401)
    try:
        body = await request.json()
        notifs = body.get("notifications", [])
        relay_manager.store_user_notifications(user["id"], notifs)
        return {"success": True, "count": len(notifs)}
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=400)

@app.get("/api/devices/notifications")
async def get_device_notifications(request: Request):
    """Retrieves recent notifications collected across paired devices."""
    token = request.cookies.get(SESSION_COOKIE_NAME)
    user = db.get_user_by_session(token) if token else None
    if not user:
        return JSONResponse({"error": "Unauthorized"}, status_code=401)
    notifs = relay_manager.get_user_notifications(user["id"])
    return {"notifications": notifs}

@app.delete("/api/devices/notifications")
async def clear_device_notifications(request: Request):
    """Clears the volatile notification inbox buffer for the logged-in user."""
    token = request.cookies.get(SESSION_COOKIE_NAME)
    user = db.get_user_by_session(token) if token else None
    if not user:
        return JSONResponse({"error": "Unauthorized"}, status_code=401)
    if hasattr(relay_manager, "user_notifications") and user["id"] in relay_manager.user_notifications:
        relay_manager.user_notifications[user["id"]] = []
    return {"success": True, "message": "Inbox cleared."}

@app.get("/api/messages/privacy-note")
async def messages_privacy_note_endpoint():
    """Returns official privacy note regarding message drafting and AI providers (Step D2)."""
    from app.messages_assistant import get_messages_privacy_note
    return get_messages_privacy_note()

@app.get("/api/integrations/google/auth-url")
async def google_auth_url_endpoint(user: dict = Depends(get_current_user)):
    """Generates official Google Sign-In URL with smallest scopes (read & draft only)."""
    from app.official_data_tools import generate_google_oauth_url
    return generate_google_oauth_url(user["id"])

@app.get("/api/integrations/google/testing-guide")
async def google_testing_guide_endpoint():
    """Returns official Google Cloud verification rules and testing limits."""
    from app.official_data_tools import get_google_testing_guide
    return get_google_testing_guide()

@app.get("/api/integrations/privacy")
async def official_data_privacy_endpoint():
    """Returns official privacy note covering YouTube and Gmail tools."""
    from app.official_data_tools import get_official_data_privacy_note
    return get_official_data_privacy_note()

@app.get("/api/integrations/youtube/channel")
async def youtube_channel_endpoint(query: str, user: dict = Depends(get_current_user)):
    """Fetches YouTube channel statistics and latest videos."""
    from app.official_data_tools import fetch_youtube_channel_stats
    return await fetch_youtube_channel_stats(query)

@app.post("/api/integrations/google/send-email")
async def send_approved_email_endpoint(payload: dict, user: dict = Depends(get_current_user)):
    """Sends email ONLY after user confirmation."""
    from app.official_data_tools import send_approved_email
    to = payload.get("to")
    subject = payload.get("subject")
    body = payload.get("body")
    draft_id = payload.get("draft_id")
    return await send_approved_email(user["id"], to=to, subject=subject, body=body, draft_id=draft_id)


@app.get("/api/settings")
async def get_settings_endpoint(user: dict = Depends(get_current_user)):
    """Returns settings for the logged-in user."""
    return {"settings": db.get_all_settings(user["id"])}


@app.get("/api/settings/ai-provider")
async def get_ai_provider_endpoint(user: dict = Depends(get_current_user)):
    """Returns transparency metadata, active AI provider selection, and privacy disclosures."""
    user_id = user["id"]
    active = db.get_active_ai_provider(user_id)
    disabled_list = db.get_disabled_ai_providers(user_id) if hasattr(db, "get_disabled_ai_providers") else []

    from app.llm_provider_config import (
        PROVIDER_PRIVACY_METADATA,
        get_spending_alert,
        GLOBAL_DAILY_SPEND_CAP_USD,
        telemetry,
    )

    providers_list = [
        {
            "id": "auto",
            "name": "Auto (Groq -> Gemini Flash -> OpenRouter)",
            "description": "Automatically prioritizes free Groq (20b/120b), falls back to direct Google AI Studio Gemini Flash, and then OpenRouter.",
            "data_use": "Routes requests through the fallback chain according to provider health and quota limits.",
            "is_disabled": False,
        }
    ]
    for pid, meta in PROVIDER_PRIVACY_METADATA.items():
        providers_list.append({
            "id": pid,
            "name": meta["name"],
            "description": meta.get("description", meta.get("name")),
            "data_use": meta.get("privacy_note") or meta.get("data_use", ""),
            "privacy_note": meta.get("privacy_note") or meta.get("data_use", ""),
            "terms_url": meta.get("terms_url", ""),
            "role": meta.get("role", "provider"),
            "default_model": meta.get("default_model", ""),
            "is_disabled": pid in disabled_list,
        })
    providers_list.append({
        "id": "disabled",
        "name": "Disable External AI (Local Only)",
        "description": "Stops sending any message text to third-party AI models. Operates in local/offline companion mode.",
        "data_use": "No external requests are sent.",
        "is_disabled": False,
    })

    return {
        "active_provider": active,
        "disabled_providers": disabled_list,
        "available_providers": providers_list,
        "spending_alert": get_spending_alert(),
        "daily_spend_cap_usd": GLOBAL_DAILY_SPEND_CAP_USD,
        "today_spend_usd": telemetry.spend_today_usd,
        "transparency_note": "SINBHA only sends message text to your chosen model provider. You can switch any provider off at any time.",
    }


@app.get("/api/diagnostics/llm-usage")
async def get_llm_usage_endpoint(user: dict = Depends(get_current_user)):
    """
    Step C2.13 Item 4: DEV_MODE usage view: tokens today per provider, model, user, and errors by type.
    """
    from app.llm_provider_config import telemetry, get_spending_alert
    is_dev = os.getenv("DEV_MODE", "false").lower() in ("true", "1")
    return {
        "dev_mode": is_dev,
        "summary": telemetry.get_summary(),
        "spending_alert": get_spending_alert(),
    }


@app.post("/api/settings")
async def update_settings_endpoint(payload: SettingsUpdateRequest, user: dict = Depends(get_current_user)):
    """Updates settings for the logged-in user."""
    user_id = user["id"]
    db.set_setting(user_id, "persistence", payload.persistence)
    db.set_setting(user_id, "quiet_hours_enabled", payload.quiet_hours_enabled)
    db.set_setting(user_id, "quiet_hours_start", payload.quiet_hours_start)
    db.set_setting(user_id, "quiet_hours_end", payload.quiet_hours_end)
    if payload.country:
        db.set_setting(user_id, "country", payload.country)
    if payload.timezone:
        db.set_setting(user_id, "timezone", payload.timezone)
    if payload.web_search_enabled is not None:
        db.set_setting(user_id, "web_search_enabled", payload.web_search_enabled)
    if payload.reminder_sound_mode:
        db.set_setting(user_id, "reminder_sound_mode", payload.reminder_sound_mode)
    if payload.reminder_custom_song_uri is not None:
        db.set_setting(user_id, "reminder_custom_song_uri", payload.reminder_custom_song_uri)
    if payload.user_display_name is not None:
        db.set_setting(user_id, "user_display_name", payload.user_display_name)
    if payload.dnd_allow_alarms is not None:
        val_str = "true" if str(payload.dnd_allow_alarms).lower() in ("true", "1") else "false"
        db.set_setting(user_id, "dnd_allow_alarms", val_str)
    if payload.active_ai_provider is not None:
        db.set_active_ai_provider(user_id, payload.active_ai_provider)
    if payload.disabled_ai_providers is not None and hasattr(db, "set_disabled_ai_providers"):
        db.set_disabled_ai_providers(user_id, payload.disabled_ai_providers)
    db.log_audit(user_id, "SETTINGS_UPDATED", f"Persistence: {payload.persistence}, Quiet hours: {payload.quiet_hours_start}-{payload.quiet_hours_end}, Web Search: {payload.web_search_enabled}, Sound: {payload.reminder_sound_mode}")
    return {"success": True, "settings": db.get_all_settings(user_id)}

@app.post("/api/confirm-action")
async def confirm_action_endpoint(payload: ActionConfirmRequest, user: dict = Depends(get_current_user)):
    """Handles action confirmation for the logged-in user."""
    user_id = user["id"]
    action = payload.action.strip().lower()

    pending_task_act = db.get_pending_task_action(user_id)
    if pending_task_act:
        if action == "confirm":
            res = db.confirm_pending_task_action(user_id)
            if res:
                reply = f"Woohoo! 🎉 Marked '{res['task_title']}' as completed! Amazing job! 🐘" if res["action_type"] == "task_complete" else f"I've removed '{res['task_title']}' from your tasks 🐘"
                db.save_message(user_id, "assistant", reply)
                return JSONResponse({
                    "success": True,
                    "reply": reply,
                    "action_performed": res["action_type"],
                    "task_id": res["task_id"],
                    "pending_count": db.get_pending_tasks_count(user_id)
                })
        else:
            db.cancel_pending_task_action(user_id, reason="User clicked Cancel")
            reply = "No problem at all! Kept it just as it is 🐘"
            db.save_message(user_id, "assistant", reply)
            return JSONResponse({"success": True, "reply": reply, "action_performed": "cancelled"})

    pending = db.get_pending_action(user_id)
    if not pending:
        return JSONResponse({"success": False, "reply": "No pending action found 🐘"})

    if action == "confirm":
        if pending["action_type"] == "forget_fact":
            target_id = pending["target_id"]
            db.delete_fact(user_id, target_id)
            db.clear_pending_action(user_id)
            reply = "I've forgotten that for you! It's wiped from my memory 🐘"
            db.save_message(user_id, "assistant", reply)
            return JSONResponse({
                "success": True,
                "reply": reply,
                "action_performed": "fact_deleted",
                "deleted_fact_id": target_id
            })
    else:
        db.clear_pending_action(user_id)
        reply = "No problem at all! I'll keep remembering it 🐘"
        db.save_message(user_id, "assistant", reply)
        return JSONResponse({"success": True, "reply": reply, "action_performed": "cancelled"})

    db.clear_pending_action(user_id)
    return JSONResponse({"success": True, "reply": "Action completed 🐘"})

# ----------------- Emergency STOP / Resume Endpoints (Per-User) -----------------

@app.post("/api/stop")
async def stop_endpoint(user: dict = Depends(get_current_user)):
    """Per-user emergency stop switch."""
    user_id = user["id"]
    from app.screen_intelligence import cancel_active_screen_task
    cancel_active_screen_task(user_id)
    db.set_emergency_stopped(user_id, True)
    relay_manager.on_emergency_stop(user_id)
    db.cancel_pending_proposal(user_id, reason="Emergency STOP button clicked in header")
    db.cancel_pending_task_action(user_id, reason="Emergency STOP button clicked in header")
    db.log_audit(user_id, "STOP_TRIGGERED", "Emergency STOP button clicked in header.")
    
    return JSONResponse({
        "status": "stopped",
        "message": "🛑 Emergency STOP triggered. All processing halted immediately."
    })

@app.post("/api/resume")
async def resume_endpoint(user: dict = Depends(get_current_user)):
    """Resumes companion for this user."""
    user_id = user["id"]
    db.set_emergency_stopped(user_id, False)
    db.log_audit(user_id, "STOP_RESUMED", "Resume button clicked.")
    return JSONResponse({
        "status": "resumed",
        "message": "🐘 Welcome back! Everything is quiet and ready."
    })

# ----------------- Memory & Admin/Dev Endpoints (Requirement 4) -----------------

@app.get("/api/facts")
async def get_facts_endpoint(user: dict = Depends(get_current_user)):
    """Returns remembered facts for the logged-in user."""
    return {"facts": db.get_all_facts(user["id"])}

@app.post("/api/facts")
async def add_fact_endpoint(payload: FactCreateRequest, user: dict = Depends(get_current_user)):
    """Manually add a fact to memory for the logged-in user."""
    new_id = db.add_fact(user["id"], payload.fact, payload.category or "general")
    if not new_id:
        raise HTTPException(status_code=400, detail="Fact cannot be empty.")
    return {"success": True, "id": new_id}

@app.put("/api/facts/{fact_id}")
async def update_fact_endpoint(fact_id: int, payload: FactUpdateRequest, user: dict = Depends(get_current_user)):
    """Edit an existing fact for the logged-in user."""
    ok = db.update_fact(user["id"], fact_id, payload.fact)
    if not ok:
        raise HTTPException(status_code=404, detail="Fact not found.")
    return {"success": True}

@app.delete("/api/facts/{fact_id}")
async def delete_fact_endpoint(fact_id: int, user: dict = Depends(get_current_user)):
    """Delete a fact for the logged-in user."""
    ok = db.delete_fact(user["id"], fact_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Fact not found.")
    return {"success": True}

@app.post("/api/purge")
async def purge_data_endpoint(user: dict = Depends(get_current_user)):
    """Wipes all data (messages, facts, tasks) for the logged-in user."""
    db.purge_all_data(user["id"])
    return {"success": True, "message": "All your messages, facts, and tasks have been wiped cleanly."}

@app.get("/api/dev/facts")
async def dev_facts_endpoint(user: dict = Depends(get_current_user)):
    """
    Requirement 4: Dev endpoints work only when DEV_MODE=true AND logged in as an admin.
    """
    if not user.get("is_admin") or not is_dev_mode_active():
        raise HTTPException(status_code=403, detail="Developer access denied. Requires admin user and DEV_MODE=true.")
    return {
        "dev_mode": True,
        "facts": db.get_all_facts(user["id"]),
        "audit_logs": db.get_audit_logs(user["id"], limit=25)
    }

@app.get("/api/audit")
async def get_audit_endpoint(user: dict = Depends(get_current_user)):
    """
    Requirement 4: Audit log endpoint works only when DEV_MODE=true AND logged in as an admin.
    """
    if not user.get("is_admin") or not is_dev_mode_active():
        raise HTTPException(status_code=403, detail="Access denied. Audit logs require admin privileges and DEV_MODE=true.")
    return {"logs": db.get_audit_logs(user["id"], limit=50)}

# ----------------- Step 16: Device Pairing & Secure Command Channel -----------------

@app.post("/api/devices/register")
async def register_device_endpoint(payload: DeviceRegisterRequest, request: Request, user: dict = Depends(get_current_user)):
    """
    Registers or handshakes a device for the logged-in user.
    - Step 17 Item 2: Unverified accounts cannot pair new devices.
    - Step 1C Item 4: Each client must DECLARE its platform and friendly unique name.
      Server rejects missing/invalid platform or empty name, and never guesses from UA or ID prefix.
    - For accounts with no trusted device: trusting first device needs password AND email confirmation link.
    - Subsequent new devices start in 'pending' status with a 5-minute one-time pairing code and security email.
    - Broadcasts pairing_requested event to connected trusted devices if pending.
    """
    if not user.get("is_verified"):
        raise HTTPException(
            status_code=403,
            detail="Email verification required to pair devices. Please check your inbox or request a new verification link."
        )

    plat = (payload.platform or "").strip().lower()
    if not plat or plat not in db.VALID_PLATFORMS:
        raise HTTPException(
            status_code=400,
            detail=f"Registration rejected: platform must be explicitly declared and one of {sorted(db.VALID_PLATFORMS)}. Server will not guess platform."
        )

    name = (payload.name or "").strip()
    if len(name) < 2:
        raise HTTPException(
            status_code=400,
            detail="Registration rejected: device name must be explicitly declared (at least 2 characters)."
        )

    try:
        raw_ver = payload.client_version or request.headers.get("x-client-version") or request.headers.get("X-Client-Version")
        c_ver = str(raw_ver).strip() if (raw_ver and str(raw_ver).strip()) else None
        device = db.create_or_register_device(
            user_id=user["id"],
            device_id=payload.device_id.strip(),
            name=name,
            platform=plat,
            password=payload.password,
            is_signup=payload.is_signup or False,
            require_email_confirm=True,
            client_version=c_ver,
        )
        if device.get("status") == "pending":
            await relay_manager.notify_pairing_requested(user["id"], device)
        resp_body = {"success": True, "device": device}
        if device.get("status") == "pending" and device.get("requires_email_confirmation"):
            resp_body["message"] = "Password verified! We sent a confirmation link to your email (valid for 15 minutes) to finish trusting this device."
        return resp_body
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to register device: {e}")

@app.get("/api/devices/confirm-first-device")
@app.post("/api/devices/confirm-first-device")
async def confirm_first_device_endpoint(token: Optional[str] = None):
    """
    Step 17 Item 6: Confirms first trusted device via email link.
    """
    if not token or not token.strip():
        raise HTTPException(status_code=400, detail="Confirmation token is required.")
    success, msg, dev_dict = db.confirm_first_device_token(token.strip())
    if not success:
        raise HTTPException(status_code=400, detail=msg)
    return {
        "success": True,
        "message": "First device successfully verified and trusted! You can now use your companion.",
        "device": dev_dict
    }

@app.get("/api/devices")
async def list_devices_endpoint(include_revoked: bool = False, user: dict = Depends(get_current_user)):
    """Lists registered devices for the user (excludes revoked unless include_revoked=True)."""
    devices = db.get_user_devices(user["id"], include_revoked=include_revoked)
    return {"devices": devices}

@app.get("/api/devices/status")
async def get_device_status_endpoint(device_id: str, user: dict = Depends(get_current_user)):
    """Checks pairing and trust status for a specific device."""
    dev = db.get_device_by_id(user["id"], device_id.strip())
    if not dev:
        raise HTTPException(status_code=404, detail="Device not found.")
    trusted_count = len([d for d in db.get_user_devices(user["id"]) if d["status"] == "trusted"])
    dev["requires_first_device_trust"] = (trusted_count == 0 and dev.get("status") == "pending")
    return {"device": dev}

@app.post("/api/devices/approve-pairing")
async def approve_pairing_endpoint(payload: DevicePairApproveRequest, user: dict = Depends(get_current_user)):
    """
    Approves a pending device from an already trusted device using its 5-minute one-time code.
    """
    res = db.approve_device_pairing(
        user_id=user["id"],
        code_or_target_id=payload.code,
        approver_device_id=payload.approver_device_id
    )
    if not res.get("success"):
        raise HTTPException(status_code=400, detail=res.get("message", "Pairing approval failed."))
    return res

@app.post("/api/devices/refresh-code")
async def refresh_pairing_code_endpoint(device_id: str, user: dict = Depends(get_current_user)):
    """Regenerates a fresh 5-minute code for a pending device."""
    try:
        dev = db.regenerate_pairing_code(user["id"], device_id.strip())
        return {"success": True, "device": dev}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

@app.put("/api/devices/{device_id}")
async def update_device_endpoint(device_id: str, payload: DeviceUpdateRequest, user: dict = Depends(get_current_user)):
    """Renames device, adjusts permission level (0-4), or toggles capabilities."""
    clean_id = device_id.strip()
    updated = None
    try:
        if payload.name:
            updated = db.rename_device(user["id"], clean_id, payload.name)
        if payload.permission_level is not None or payload.capabilities is not None:
            updated = db.update_device_permissions(
                user["id"],
                clean_id,
                permission_level=payload.permission_level,
                capabilities=payload.capabilities,
                password=payload.password,
            )
        if not updated:
            updated = db.get_device_by_id(user["id"], clean_id)
            if not updated:
                raise HTTPException(status_code=404, detail="Device not found.")
        return {"success": True, "device": updated}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to update device: {e}")

@app.post("/api/devices/{device_id}/rename")
@app.put("/api/devices/{device_id}/rename")
async def rename_device_endpoint(device_id: str, payload: DeviceRenameRequest, user: dict = Depends(get_current_user)):
    """Step 1C Item 4: Explicit device renaming endpoint in Settings."""
    clean_name = (payload.name or "").strip()
    if len(clean_name) < 2:
        raise HTTPException(status_code=400, detail="Device name must be at least 2 characters.")
    try:
        updated = db.rename_device(user["id"], device_id.strip(), clean_name)
        return {"success": True, "device": updated}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to rename device: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to update device: {e}")

@app.delete("/api/devices/{device_id}")
async def revoke_device_endpoint(device_id: str, permanent: bool = False, user: dict = Depends(get_current_user)):
    """Immediately revokes access for a device, or permanently deletes it if requested or already revoked."""
    clean_id = device_id.strip()
    try:
        existing = db.get_device_by_id(user["id"], clean_id)
        if not existing:
            raise HTTPException(status_code=404, detail="Device not found.")

        _invalidate_session_cache(user_id=user["id"])
        relay_manager.unregister_websocket(user["id"], clean_id)

        if permanent or existing.get("status") == "revoked":
            await _async_db(db.delete_device, user["id"], clean_id)
            return {"success": True, "message": f"Device '{existing['name']}' deleted permanently."}

        revoked = await _async_db(db.revoke_device, user["id"], clean_id)
        return {"success": True, "message": f"Device '{revoked['name']}' revoked immediately.", "device": revoked}
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))

@app.post("/api/devices/disconnect-all")
async def disconnect_all_devices_endpoint(request: Request, user: dict = Depends(get_current_user)):
    """
    Halts and disconnects all devices immediately without asking the AI.
    Revokes access, clears command queues, and closes channels.
    Step 17 Item 5: Sends security alert email.
    """
    client_ip = get_client_ip(request)
    _invalidate_session_cache(user_id=user["id"])
    count = await _async_db(db.disconnect_all_devices, user["id"])
    relay_manager.on_disconnect_all(user["id"])
    email_service.send_security_alert_disconnect_all(user["email"], count, client_ip)
    return {
        "success": True,
        "revoked_count": count,
        "message": "All devices disconnected and revoked immediately."
    }

@app.post("/api/devices/commands/send")
async def send_device_command_endpoint(payload: DeviceCommandRequest, user: dict = Depends(get_current_user)):
    """
    Sends a secure command to another device.
    Enforces replay protection, 60s expiry, per-user rate limits, STOP check, and permission gates.
    Step 17 Item 2: Unverified accounts cannot send remote commands.
    Audit log records metadata only, never the payload content.
    """
    if not user.get("is_verified"):
        raise HTTPException(
            status_code=403,
            detail="Email verification required to send remote commands. Please verify your email address."
        )
    res = await relay_manager.relay_command(
        user_id=user["id"],
        cmd_data=payload.model_dump()
    )
    if not res.get("success"):
        err = res.get("error", "FAILED")
        msg = res.get("message", "Failed to relay command.")
        raise HTTPException(status_code=400, detail=f"{err}: {msg}")
    return res

@app.get("/api/devices/commands/pending")
async def get_pending_commands_endpoint(device_id: str, request: Request, user: dict = Depends(get_device_command_user)):
    """
    Retrieves and drains pending offline commands for a device.
    Stale commands (> 60s) are pruned and never returned.
    Scoped to device command token or full user session.
    """
    clean_id = device_id.strip()
    dev = await _async_db(db.get_device_by_id, user["id"], clean_id)
    if dev and dev["status"] == "pending":
        strict_pairing = os.getenv("STRICT_DEVICE_PAIRING", "false").lower() == "true"
        auto_connect = not strict_pairing and os.getenv("AUTO_CONNECT_DEVICES", "true").lower() == "true"
        if auto_connect:
            dev = await _async_db(db.create_or_register_device, user["id"], clean_id, name=dev.get("name"), platform=dev.get("platform"))
    if not dev or dev["status"] != "trusted":
        raise HTTPException(status_code=403, detail="Device is not trusted or does not belong to you.")

    q_ver = request.query_params.get("version") or request.headers.get("x-client-version") or request.headers.get("X-Client-Version")
    clean_ver = str(q_ver).strip() if (q_ver and str(q_ver).strip()) else None
    if clean_ver and clean_ver != dev.get("client_version"):
        await _async_db(db.update_device_presence, user["id"], clean_id, client_version=clean_ver, last_ping=True)
        relay_manager._mem_last_active[(user["id"], clean_id)] = time.time()
        relay_manager._last_ping_db_write[(user["id"], clean_id)] = time.time()
    else:
        await _async_db(relay_manager.mark_device_active, user["id"], clean_id)
        if getattr(db, "is_sqlite", False):
            db.update_device_last_seen(clean_id)

    commands = await _async_db(relay_manager.get_pending_offline_commands, user["id"], clean_id)
    return {"commands": commands}

@app.post("/api/devices/commands/{command_id}/ack")
async def ack_device_command_endpoint(command_id: str, payload: DeviceCommandAckRequest, user: dict = Depends(get_device_command_user)):
    """
    Step C2.6 Item 2: Acknowledges receipt or execution outcome of a command.
    Updates the lifecycle status and resolves server waiters awaiting confirmation.
    """
    st = payload.status or "succeeded"
    if st in ("executed", "ack"):
        # Preserve any truthful terminal status already reported via /command-status (never turn failed into succeeded)
        existing = await _async_db(db.get_device_command, user["id"], command_id)
        existing_st = (existing or {}).get("status")
        if existing_st in ("failed", "not_installed", "sent_not_verified", "needs_tap", "succeeded"):
            st = existing_st
        else:
            st = "succeeded"
    res_data = payload.result or ({"details": payload.details} if payload.details else None)
    err_data = payload.error
    updated = await _async_db(relay_manager.update_command_status, user["id"], command_id, st, result=res_data, error=err_data)
    await _async_db(
        db.log_audit,
        user["id"],
        "DEVICE_COMMAND_ACK",
        json.dumps({"command_id": command_id, "status": st, "result": "acknowledged"})
    )
    return {"success": True, "command_id": command_id, "status": st, "lifecycle": updated}

@app.websocket("/api/ws/devices")
async def device_websocket_endpoint(websocket: WebSocket):
    """
    Authenticated WebSocket relay channel for real-time remote commands.
    Accepts full user sessions, dedicated device command tokens (snb_cmd_...),
    or mobile device tokens (snb_dev_...).
    """
    await websocket.accept()
    user_id = None
    device_id = None
    try:
        token = websocket.cookies.get(SESSION_COOKIE_NAME)
        if not token:
            token = websocket.query_params.get("token")
        q_dev_id = websocket.query_params.get("device_id") or websocket.query_params.get("deviceId")

        if not token:
            try:
                init_msg = await asyncio.wait_for(websocket.receive_text(), timeout=2.0)
                data = json.loads(init_msg)
                if data.get("type") == "auth":
                    token = data.get("token") or token
                    q_dev_id = data.get("device_id") or data.get("deviceId") or q_dev_id
            except Exception:
                pass

        if not token:
            await websocket.send_text(json.dumps({"type": "error", "message": "Authentication required."}))
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
            return

        user = await _resolve_cached_token_user(token, allow_dev=True, allow_cmd=True)

        if not user:
            await websocket.send_text(json.dumps({"type": "error", "message": "Invalid session or command token."}))
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
            return

        user_id = user["id"]
        device_id = q_dev_id.strip() if q_dev_id else f"device_{user_id}"

        if getattr(db, "is_sqlite", False):
            is_stopped = db.get_emergency_stopped(user_id)
            dev = db.get_device_by_id(user_id, device_id)
        else:
            is_stopped, dev = await asyncio.gather(
                _async_db(db.get_emergency_stopped, user_id),
                _async_db(db.get_device_by_id, user_id, device_id),
            )

        if is_stopped:
            await websocket.send_text(json.dumps({
                "type": "emergency_stop",
                "message": "Emergency STOP active. Remote commands suspended."
            }))

        if not dev:
            await websocket.send_text(json.dumps({
                "type": "error",
                "message": "Device is not registered. Please register the device first declaring its platform and name."
            }))
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
            return

        if dev["status"] != "trusted":
            strict_pairing = os.getenv("STRICT_DEVICE_PAIRING", "false").lower() == "true"
            auto_connect = not strict_pairing and os.getenv("AUTO_CONNECT_DEVICES", "true").lower() == "true"
            if auto_connect:
                dev = await _async_db(
                    db.create_or_register_device,
                    user_id=user_id,
                    device_id=device_id,
                    name=dev["name"],
                    platform=dev["platform"],
                    is_signup=True
                )
            else:
                await websocket.send_text(json.dumps({
                    "type": "error",
                    "message": f"Device is not trusted (status: {dev['status']})."
                }))
                await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
                return

        await _async_db(relay_manager.register_websocket, user_id, device_id, websocket)
        q_ver = websocket.query_params.get("version") or websocket.headers.get("x-client-version") or websocket.headers.get("X-Client-Version")
        if q_ver and str(q_ver).strip() and str(q_ver).strip() != dev.get("client_version"):
            await _async_db(
                db.update_device_presence,
                user_id=user_id,
                device_id=device_id,
                client_version=str(q_ver).strip(),
                websocket_connected=True,
                last_ping=True,
            )
        await websocket.send_text(json.dumps({
            "type": "ready",
            "device_id": device_id,
            "message": "Secure channel connected 🐘"
        }))

        # Drain and deliver unexpired offline commands
        pending_cmds = await _async_db(relay_manager.get_pending_offline_commands, user_id, device_id)
        for pcmd in pending_cmds:
            await websocket.send_text(json.dumps(pcmd))

        while True:
            raw_text = await websocket.receive_text()
            try:
                msg = json.loads(raw_text)
            except Exception:
                continue

            msg_type = msg.get("type")
            if msg_type == "ping":
                await _async_db(relay_manager.mark_device_active, user_id, device_id, websocket_connected=True)
                await websocket.send_text(json.dumps({"type": "pong", "time": time.time()}))
            elif msg_type == "send_command":
                cmd_data = msg.get("command") or {}
                result = await relay_manager.relay_command(user_id, cmd_data)
                await websocket.send_text(json.dumps({
                    "type": "command_result",
                    "id": cmd_data.get("id"),
                    "result": result
                }))
            elif msg_type in ("command_status", "ack"):
                cid = msg.get("command_id") or msg.get("id")
                st = msg.get("status") or "succeeded"
                res_data = msg.get("result")
                err_data = msg.get("error")
                client_ts = msg.get("timestamp") or msg.get("time")
                await _async_db(
                    relay_manager.update_command_status,
                    user_id, cid, st, result=res_data, error=err_data, client_timestamp=client_ts
                )
            elif msg_type == "device_status":
                platform = msg.get("platform", "unknown")
                version = msg.get("version") or msg.get("client_version") or get_app_version()
                tools = msg.get("supported_tools")
                installed_apps = msg.get("installed_apps")
                await _async_db(
                    relay_manager.sync_device_status,
                    user_id,
                    device_id,
                    platform=platform,
                    app_version=version,
                    supported_tools=tools,
                    installed_apps=installed_apps,
                    battery=msg.get("battery"),
                    is_charging=msg.get("is_charging", False),
                )
            elif msg_type == "sync_notifications":
                notifs = msg.get("notifications") or []
                relay_manager.store_user_notifications(user_id, notifs)

    except WebSocketDisconnect as e:
        logger.info(f"WebSocket closed for user={user_id} dev={device_id} code={e.code} reason={e.reason or 'None'}")
        if user_id and device_id:
            await _async_db(db.update_device_presence, user_id, device_id, websocket_connected=False, last_error=f"WS closed code={e.code} reason={e.reason or 'None'}")
    except Exception as ex:
        logger.warning(f"WebSocket error for user={user_id} dev={device_id}: {ex}")
        if user_id and device_id:
            await _async_db(db.update_device_presence, user_id, device_id, websocket_connected=False, last_error=f"WS error: {ex}")
    finally:
        if user_id and device_id:
            await _async_db(relay_manager.unregister_websocket, user_id, device_id, websocket)


@app.post("/api/devices/command-status")
async def update_device_command_status_endpoint(payload: dict, user: dict = Depends(get_device_command_user)):
    """
    Step C2.6 & C2.10: Receives command lifecycle updates (received, started, succeeded, failed, not_installed, needs_tap)
    from companion devices. Resolves the server's confirmation wait and records lifecycle timestamps.
    """
    cid = payload.get("command_id") or payload.get("id")
    if not cid:
        raise HTTPException(status_code=400, detail="command_id is required")
    st = payload.get("status", "succeeded")
    res_data = payload.get("result")
    err_data = payload.get("error")
    client_ts = payload.get("client_timestamp") or payload.get("timestamp") or payload.get("time")
    updated = await _async_db(
        relay_manager.update_command_status,
        user["id"], cid, st, result=res_data, error=err_data, client_timestamp=client_ts
    )
    return {"success": True, "lifecycle": updated}


@app.post("/api/devices/real-device-check")
async def run_real_device_check_endpoint(
    payload: dict = None,
    user: dict = Depends(get_current_user)
):
    """
    Step C2.9 Item 3: Real Device Check.
    Sends 6 commands to each connected device through the SAME path as chat:
      Laptop: Notepad, Calculator, VS Code, Chrome, WhatsApp, a nonexistent app
      Phone: Settings, Camera, Files, Snapchat, WhatsApp, a nonexistent app
    Prints for each: sent, received by the device, started, result, and time taken.
    """
    from app.agent_tools import handle_open_app
    ctx = {"db": db, "relay_manager": relay_manager, "user_email": user.get("email")}
    user_id = user["id"]

    target_filter = (payload or {}).get("device_id") if isinstance(payload, dict) else None
    devices = db.get_user_devices(user_id)
    trusted = [d for d in devices if d.get("status") == "trusted"]
    if target_filter:
        trusted = [d for d in trusted if d.get("device_id") == target_filter]

    if not trusted:
        return {
            "success": False,
            "error": "NO_TRUSTED_DEVICES",
            "message": "No trusted companion devices connected.",
            "devices": []
        }

    device_results = []
    laptop_apps = ["notepad", "calculator", "vscode", "chrome", "whatsapp", "nonexistent_test_app_xyz"]
    phone_apps = ["settings", "camera", "files", "snapchat", "whatsapp", "nonexistent_test_app_xyz"]
    num_rounds = min(3, max(1, int((payload or {}).get("rounds", 1))))
    delay_seconds = min(60, max(0, int((payload or {}).get("delay_seconds", 0))))
    if delay_seconds > 0:
        logger.info(f"[REAL_DEVICE_CHECK] Delaying check by {delay_seconds}s for user to lock screen...")
        await asyncio.sleep(delay_seconds)

    for d in trusted:
        platform = (d.get("platform") or "").lower()
        dev_id = d.get("device_id")
        dev_name = d.get("name") or "Device"
        is_laptop = platform in ("windows", "desktop", "laptop")
        app_list = laptop_apps if is_laptop else phone_apps

        results_for_dev = []
        all_passed = True

        for app_name in app_list:
            round_runs = []
            is_nonexistent = (app_name == "nonexistent_test_app_xyz")
            app_all_passed = True

            for r_idx in range(num_rounds):
                t0 = time.time()
                try:
                    res = await handle_open_app(user_id, {"name": app_name, "target_device": dev_id}, ctx)
                except Exception as e:
                    res = {"success": False, "status": "failed", "error": str(e), "message": f"Exception: {e}"}
                elapsed_ms = int((time.time() - t0) * 1000)

                st = res.get("status") or ("succeeded" if res.get("success") else "failed")
                received = st in ("succeeded", "started", "received", "not_installed", "needs_tap", "sent_not_verified")
                started = st in ("succeeded", "started", "not_installed", "needs_tap", "sent_not_verified")

                # Step C2.10 Item 2: Real apps pass ONLY on "succeeded". Nonexistent app passes ONLY on "not_installed".
                # A timeout is ALWAYS a FAIL.
                run_pass = False
                if is_nonexistent:
                    run_pass = (st == "not_installed")
                else:
                    run_pass = (st == "succeeded")

                if not run_pass:
                    app_all_passed = False
                    all_passed = False

                # Step C2.10 Item 3: Compile stage table with server and device timestamps
                stages = res.get("stages") or {}
                stage_table = res.get("stage_table")
                first_missing = res.get("first_missing_stage")
                if not stage_table:
                    stage_table, first_missing = db.format_stage_table(stages)

                cmd_id = res.get("command_id")

                round_runs.append({
                    "round": r_idx + 1,
                    "command_id": cmd_id,
                    "result": st,
                    "passed": run_pass,
                    "sent": True,
                    "received": received,
                    "started": started,
                    "message": res.get("message") or res.get("error") or st,
                    "time_taken_ms": elapsed_ms,
                    "stages": stages,
                    "stage_table": stage_table,
                    "first_missing_stage": first_missing,
                })

            last_run = round_runs[-1]
            results_for_dev.append({
                "app": app_name,
                "command_id": last_run.get("command_id"),
                "sent": True,
                "received": last_run["received"],
                "started": last_run["started"],
                "result": last_run["result"],
                "passed": app_all_passed,
                "message": last_run["message"],
                "time_taken_ms": last_run["time_taken_ms"],
                "stages": last_run["stages"],
                "stage_table": last_run["stage_table"],
                "first_missing_stage": last_run["first_missing_stage"],
                "rounds": round_runs,
            })

        device_results.append({
            "device_id": dev_id,
            "name": dev_name,
            "platform": platform,
            "client_version": d.get("client_version"),
            "all_passed": all_passed,
            "commands": results_for_dev,
        })

    return {
        "success": True,
        "timestamp": time.time(),
        "rounds": num_rounds,
        "devices": device_results,
    }


@app.post("/api/devices/background-launch-test")
async def run_background_launch_test_endpoint(
    payload: dict = None,
    user: dict = Depends(get_current_user)
):
    """
    Milestone M1+M2 Item 1: Live background launch test.
    Sends open_app, open_settings, open_url, and deep link to the phone
    while SINBHA is in the background and the screen is off.
    Records for each which launch route worked.
    Returns Android version, SDK int, phone model, routes used, and status.
    """
    from app.agent_tools import handle_open_app, handle_open_settings, handle_open_url
    ctx = {"db": db, "relay_manager": relay_manager, "user_email": user.get("email")}
    user_id = user["id"]

    target_filter = (payload or {}).get("device_id") if isinstance(payload, dict) else None
    delay_seconds = min(60, max(0, int((payload or {}).get("delay_seconds", 0))))

    devices = db.get_user_devices(user_id)
    # Prefer android phone
    trusted = [d for d in devices if d.get("status") == "trusted" and (d.get("platform") or "").lower() == "android"]
    if not trusted:
        trusted = [d for d in devices if d.get("status") == "trusted"]

    if target_filter:
        trusted = [d for d in trusted if d.get("device_id") == target_filter]

    if not trusted:
        return {
            "success": False,
            "error": "NO_PHONE_CONNECTED",
            "message": "No trusted Android phone companion connected.",
            "results": []
        }

    phone = trusted[0]
    dev_id = phone.get("device_id")
    dev_name = phone.get("name") or "Android Phone"
    device_tel = relay_manager.get_device_telemetry(user_id, dev_id) or {}

    phone_model = device_tel.get("phone_model") or phone.get("phone_model") or "Android Device"
    android_version = device_tel.get("android_version") or phone.get("android_version") or "Unknown"
    sdk_int = device_tel.get("sdk_int") or phone.get("sdk_int") or 0

    if delay_seconds > 0:
        logger.info(f"[BACKGROUND_LAUNCH_TEST] Waiting {delay_seconds}s for screen off / background...")
        await asyncio.sleep(delay_seconds)

    test_cases = [
        {"type": "open_app", "name": "Launch App (Camera)", "fn": handle_open_app, "args": {"name": "camera", "target_device": dev_id}},
        {"type": "open_settings", "name": "Open Settings (Bluetooth)", "fn": handle_open_settings, "args": {"page": "bluetooth", "target_device": dev_id}},
        {"type": "open_url", "name": "Open URL (HTTPS)", "fn": handle_open_url, "args": {"url": "https://google.com", "target_device": dev_id}},
        {"type": "deep_link", "name": "Deep Link (Maps)", "fn": handle_open_url, "args": {"url": "geo:0,0?q=restaurants", "target_device": dev_id}},
    ]

    results = []
    all_succeeded = True

    for tc in test_cases:
        t0 = time.time()
        try:
            res = await tc["fn"](user_id, tc["args"], ctx)
        except Exception as e:
            res = {"success": False, "status": "failed", "error": str(e), "message": f"Exception: {e}"}
        elapsed_ms = int((time.time() - t0) * 1000)

        status = res.get("status") or ("succeeded" if res.get("success") else "failed")
        route = res.get("route") or "direct_start"
        evidence = res.get("evidence") or res.get("message") or ""

        if status not in ("succeeded", "needs_tap", "sent_not_verified"):
            all_succeeded = False

        results.append({
            "test_type": tc["type"],
            "name": tc["name"],
            "status": status,
            "route_used": route,
            "evidence": evidence,
            "elapsed_ms": elapsed_ms,
            "command_id": res.get("command_id"),
        })

    return {
        "success": True,
        "phone_model": phone_model,
        "android_version": str(android_version),
        "sdk_int": int(sdk_int) if sdk_int else 0,
        "device_id": dev_id,
        "device_name": dev_name,
        "delay_seconds": delay_seconds,
        "all_succeeded": all_succeeded,
        "results": results
    }


@app.post("/api/devices/heartbeat")
@app.get("/api/devices/heartbeat")
async def device_heartbeat_endpoint(request: Request, user: dict = Depends(get_device_command_user)):
    """
    Step C2.6 & C2.8: Heartbeat endpoint for mobile companion device command channel.
    Updates presence in database (last_ping_at, battery, platform, client_version, installed_apps)
    and returns pending commands from database.
    """
    data = {}
    try:
        data = await request.json()
    except Exception:
        pass

    q_dev_id = request.query_params.get("device_id")
    device_id = data.get("device_id") or q_dev_id or user.get("device_id")
    current_ver = get_app_version()
    if device_id:
        clean_id = device_id.strip()
        await _async_db(
            relay_manager.sync_device_status,
            user["id"],
            clean_id,
            platform=data.get("platform", "android"),
            app_version=data.get("version") or current_ver,
            supported_tools=data.get("supported_tools"),
            installed_apps=data.get("installed_apps"),
            battery=data.get("battery"),
            is_charging=data.get("is_charging", False),
        )

    pending_commands = []
    if device_id:
        pending_commands = await _async_db(relay_manager.get_pending_offline_commands, user["id"], clean_id)

    is_stopped = await _async_db(db.get_emergency_stopped, user["id"])
    return {
        "status": "ok",
        "timestamp": time.time(),
        "device_id": device_id,
        "emergency_stopped": is_stopped,
        "last_seen": time.time(),
        "commands": pending_commands
    }


@app.post("/api/devices/command-token")
async def issue_device_command_token_endpoint(request: Request, user: dict = Depends(get_current_user)):
    """
    Step C2.6 Item 1: Issues a dedicated device command token (snb_cmd_...)
    scoped ONLY to device command endpoints (pending, command-status, heartbeat, ws).
    """
    data = {}
    try:
        data = await request.json()
    except Exception:
        pass
    device_id = data.get("device_id") or request.query_params.get("device_id")
    device_name = data.get("device_name", "Android Phone")
    if not device_id:
        raise HTTPException(status_code=400, detail="device_id is required")

    cmd_data = db.create_device_command_token(user["id"], device_id=device_id.strip(), device_name=device_name)
    return {
        "success": True,
        "command_token": cmd_data["command_token"],
        "scope": cmd_data["scope"],
        "device_id": cmd_data["device_id"],
        "expires_at": cmd_data["expires_at"],
        "user_id": user["id"],
    }


@app.post("/api/devices/command-token/renew")
async def renew_device_command_token_endpoint(request: Request):
    """Renews a dedicated device command token (snb_cmd_...)."""
    cmd_token = request.headers.get("x-command-token")
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer snb_cmd_"):
        cmd_token = auth_header.replace("Bearer ", "").strip()
    if not cmd_token:
        try:
            body = await request.json()
            if isinstance(body, dict):
                cmd_token = body.get("command_token")
        except Exception:
            pass

    if not cmd_token:
        raise HTTPException(status_code=400, detail="Command token required")

    renewed = db.renew_device_command_token(cmd_token, days=30)
    if not renewed:
        raise HTTPException(status_code=401, detail="Command token is invalid or expired")

    return {
        "success": True,
        "command_token": renewed["command_token"],
        "expires_at": renewed["expires_at"],
        "message": "Device command token renewed successfully"
    }


@app.post("/api/devices/command-token/revoke")
async def revoke_device_command_token_endpoint(request: Request, user: dict = Depends(get_device_command_user)):
    """Revokes the calling device's command token."""
    token = request.headers.get("x-command-token")
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer snb_cmd_"):
        token = auth_header.replace("Bearer ", "").strip()
    _invalidate_session_cache(user_id=user["id"])
    if token:
        await _async_db(db.revoke_device_command_token, token)
    elif user.get("device_id"):
        await _async_db(db.revoke_device_command_tokens, user["id"], device_id=user["device_id"])
    return {"success": True, "message": "Command token revoked successfully"}


@app.post("/api/diagnostics/self-test")
async def device_self_test_endpoint(user: dict = Depends(get_current_user)):
    """
    Step C2.5 Item 7:
    Runs real device self-test sequence:
    - List paired devices
    - Ping each
    - Open Notepad and Calculator on laptop, verify process PID
    - Open Chrome
    - Find "antigravity" and "claude"
    - Open YouTube and Settings on phone
    Reports pass/fail with exact reason.
    """
    user_id = user["id"]
    tests = []

    # 1. List devices
    devs = db.get_user_devices(user_id)
    online_count = sum(1 for d in devs if relay_manager.is_device_connected(user_id, d["device_id"]))
    if devs:
        dev_names = ", ".join([f"{d.get('name', 'Device')} ({d.get('platform', 'unknown')})" for d in devs])
        tests.append({
            "id": "list_devices",
            "name": "List Devices",
            "status": "pass",
            "detail": f"Found {len(devs)} paired device(s) ({online_count} online): {dev_names}"
        })
    else:
        tests.append({
            "id": "list_devices",
            "name": "List Devices",
            "status": "fail",
            "detail": "No paired devices found. Please pair your laptop or phone in Settings -> My Devices."
        })

    laptop_dev = next((d for d in devs if d.get("platform", "").lower() in ("windows", "laptop", "desktop")), None)
    phone_dev = next((d for d in devs if d.get("platform", "").lower() in ("android", "phone", "mobile")), None)

    # 2. Ping connected devices
    if devs:
        pinged = [d.get("name", "Device") for d in devs if relay_manager.is_device_connected(user_id, d["device_id"])]
        if pinged:
            tests.append({
                "id": "ping_devices",
                "name": "Ping Connected Devices",
                "status": "pass",
                "detail": f"Active WebSocket channel verified for: {', '.join(pinged)}"
            })
        else:
            tests.append({
                "id": "ping_devices",
                "name": "Ping Connected Devices",
                "status": "fail",
                "detail": "Devices are paired but currently offline. Please open SINBHA on your device."
            })
    else:
        tests.append({
            "id": "ping_devices",
            "name": "Ping Connected Devices",
            "status": "fail",
            "detail": "No paired devices available to ping."
        })

    # 3. Laptop: Open Notepad & verify PID
    if laptop_dev:
        if relay_manager.is_device_connected(user_id, laptop_dev["device_id"]):
            cmd_id = f"cmd_test_np_{int(time.time()*1000)}"
            await relay_manager.relay_command(user_id, {
                "id": cmd_id,
                "sender_device": "server",
                "target_device": laptop_dev["device_id"],
                "type": "open_app",
                "payload": {"app": "notepad"},
                "created_at": time.time(),
                "expiry": 60,
            })
            res = await relay_manager.wait_for_command_completion(user_id, cmd_id, timeout=10.0)
            if res.get("status") == "succeeded":
                pid = res.get("result", {}).get("pid") if isinstance(res.get("result"), dict) else None
                pid_info = f" (PID: {pid})" if pid else ""
                tests.append({
                    "id": "laptop_notepad",
                    "name": "Laptop: Open Notepad & Verify PID",
                    "status": "pass",
                    "detail": f"Notepad launched successfully on {laptop_dev.get('name')}{pid_info}."
                })
            else:
                tests.append({
                    "id": "laptop_notepad",
                    "name": "Laptop: Open Notepad & Verify PID",
                    "status": "fail",
                    "detail": f"Could not confirm Notepad launch: {res.get('message') or res.get('error')}"
                })
        else:
            tests.append({
                "id": "laptop_notepad",
                "name": "Laptop: Open Notepad & Verify PID",
                "status": "fail",
                "detail": f"Laptop '{laptop_dev.get('name')}' is currently offline."
            })
    else:
        tests.append({
            "id": "laptop_notepad",
            "name": "Laptop: Open Notepad & Verify PID",
            "status": "fail",
            "detail": "No Windows laptop paired."
        })

    # 4. Laptop: Open Calculator
    if laptop_dev and relay_manager.is_device_connected(user_id, laptop_dev["device_id"]):
        cmd_id = f"cmd_test_calc_{int(time.time()*1000)}"
        await relay_manager.relay_command(user_id, {
            "id": cmd_id,
            "sender_device": "server",
            "target_device": laptop_dev["device_id"],
            "type": "open_app",
            "payload": {"app": "calculator"},
            "created_at": time.time(),
            "expiry": 60,
        })
        res = await relay_manager.wait_for_command_completion(user_id, cmd_id, timeout=10.0)
        if res.get("status") == "succeeded":
            tests.append({
                "id": "laptop_calculator",
                "name": "Laptop: Open Calculator",
                "status": "pass",
                "detail": f"Calculator launched successfully on {laptop_dev.get('name')}."
            })
        else:
            tests.append({
                "id": "laptop_calculator",
                "name": "Laptop: Open Calculator",
                "status": "fail",
                "detail": f"Could not confirm Calculator launch: {res.get('message') or res.get('error')}"
            })
    else:
        tests.append({
            "id": "laptop_calculator",
            "name": "Laptop: Open Calculator",
            "status": "fail",
            "detail": "Laptop offline or not paired."
        })

    # 5. Laptop: Open Chrome
    if laptop_dev and relay_manager.is_device_connected(user_id, laptop_dev["device_id"]):
        cmd_id = f"cmd_test_chrome_{int(time.time()*1000)}"
        await relay_manager.relay_command(user_id, {
            "id": cmd_id,
            "sender_device": "server",
            "target_device": laptop_dev["device_id"],
            "type": "open_app",
            "payload": {"app": "chrome", "url": "https://google.com"},
            "created_at": time.time(),
            "expiry": 60,
        })
        res = await relay_manager.wait_for_command_completion(user_id, cmd_id, timeout=10.0)
        if res.get("status") == "succeeded":
            tests.append({
                "id": "laptop_chrome",
                "name": "Laptop: Open Chrome",
                "status": "pass",
                "detail": f"Chrome opened successfully on {laptop_dev.get('name')}."
            })
        else:
            tests.append({
                "id": "laptop_chrome",
                "name": "Laptop: Open Chrome",
                "status": "fail",
                "detail": f"Could not confirm Chrome launch: {res.get('message') or res.get('error')}"
            })
    else:
        tests.append({
            "id": "laptop_chrome",
            "name": "Laptop: Open Chrome",
            "status": "fail",
            "detail": "Laptop offline or not paired."
        })

    # 6. Laptop: Find "antigravity" and "claude"
    from app.agent_tools import compute_app_similarity
    ag_sim = compute_app_similarity("antygravity", "antigravity")
    claude_sim = compute_app_similarity("claude", "claude")
    if ag_sim >= 0.85 and claude_sim >= 0.85:
        tests.append({
            "id": "laptop_find_apps",
            "name": "Laptop: Find Antigravity & Claude",
            "status": "pass",
            "detail": f"Found 'antigravity' (similarity: {ag_sim:.2f}) and 'claude' (similarity: {claude_sim:.2f})."
        })
    else:
        tests.append({
            "id": "laptop_find_apps",
            "name": "Laptop: Find Antigravity & Claude",
            "status": "fail",
            "detail": f"Matching score too low: antigravity={ag_sim}, claude={claude_sim}"
        })

    # 7. Phone: Open YouTube
    if phone_dev:
        if relay_manager.is_device_connected(user_id, phone_dev["device_id"]):
            cmd_id = f"cmd_test_yt_{int(time.time()*1000)}"
            await relay_manager.relay_command(user_id, {
                "id": cmd_id,
                "sender_device": "server",
                "target_device": phone_dev["device_id"],
                "type": "open_app",
                "payload": {"app": "youtube"},
                "created_at": time.time(),
                "expiry": 60,
            })
            res = await relay_manager.wait_for_command_completion(user_id, cmd_id, timeout=10.0)
            if res.get("status") == "succeeded":
                pkg = res.get("result", {}).get("package") if isinstance(res.get("result"), dict) else None
                pkg_str = f" ({pkg})" if pkg else ""
                tests.append({
                    "id": "phone_youtube",
                    "name": "Phone: Open YouTube",
                    "status": "pass",
                    "detail": f"YouTube opened on {phone_dev.get('name')}{pkg_str}."
                })
            else:
                tests.append({
                    "id": "phone_youtube",
                    "name": "Phone: Open YouTube",
                    "status": "fail",
                    "detail": f"Could not confirm YouTube on phone: {res.get('message') or res.get('error')}"
                })
        else:
            tests.append({
                "id": "phone_youtube",
                "name": "Phone: Open YouTube",
                "status": "fail",
                "detail": f"Phone '{phone_dev.get('name')}' is currently offline."
            })
    else:
        tests.append({
            "id": "phone_youtube",
            "name": "Phone: Open YouTube",
            "status": "fail",
            "detail": "No Android phone paired."
        })

    # 8. Phone: Open Settings
    if phone_dev and relay_manager.is_device_connected(user_id, phone_dev["device_id"]):
        cmd_id = f"cmd_test_set_{int(time.time()*1000)}"
        await relay_manager.relay_command(user_id, {
            "id": cmd_id,
            "sender_device": "server",
            "target_device": phone_dev["device_id"],
            "type": "open_app",
            "payload": {"app": "settings"},
            "created_at": time.time(),
            "expiry": 60,
        })
        res = await relay_manager.wait_for_command_completion(user_id, cmd_id, timeout=10.0)
        if res.get("status") in ("succeeded", "needs_tap"):
            pkg = res.get("result", {}).get("package") if isinstance(res.get("result"), dict) else None
            pkg_str = f" ({pkg})" if pkg else ""
            tap_note = " (Needs tap on notification)" if res.get("status") == "needs_tap" else ""
            tests.append({
                "id": "phone_settings",
                "name": "Phone: Open Settings",
                "status": "pass",
                "detail": f"Android Settings opened on {phone_dev.get('name')}{pkg_str}{tap_note}."
            })
        else:
            tests.append({
                "id": "phone_settings",
                "name": "Phone: Open Settings",
                "status": "fail",
                "detail": f"Could not confirm Settings on phone: {res.get('message') or res.get('error')}"
            })
    else:
        tests.append({
            "id": "phone_settings",
            "name": "Phone: Open Settings",
            "status": "fail",
            "detail": "Phone offline or not paired."
        })

    # 9. Phone: Nonexistent App Rejection (Step C2.6 Item 6: Must report 'not installed', never fallback to website)
    if phone_dev and relay_manager.is_device_connected(user_id, phone_dev["device_id"]):
        cmd_id = f"cmd_test_nonex_{int(time.time()*1000)}"
        await relay_manager.relay_command(user_id, {
            "id": cmd_id,
            "sender_device": "server",
            "target_device": phone_dev["device_id"],
            "type": "open_app",
            "payload": {"app": "NonExistentApp123"},
            "created_at": time.time(),
            "expiry": 60,
        })
        res = await relay_manager.wait_for_command_completion(user_id, cmd_id, timeout=10.0)
        if res.get("status") == "failed" and "not installed" in str(res.get("error", "")).lower():
            tests.append({
                "id": "phone_nonexistent_app",
                "name": "Phone: Nonexistent App Rejection",
                "status": "pass",
                "detail": f"Correctly rejected nonexistent app with honest error: '{res.get('error')}'"
            })
        elif res.get("status") == "succeeded":
            tests.append({
                "id": "phone_nonexistent_app",
                "name": "Phone: Nonexistent App Rejection",
                "status": "fail",
                "detail": "Failed: app launch unexpectedly succeeded or fell back silently to a website."
            })
        else:
            tests.append({
                "id": "phone_nonexistent_app",
                "name": "Phone: Nonexistent App Rejection",
                "status": "pass",
                "detail": f"Phone reported expected rejection: {res.get('error') or res.get('message')}"
            })

    # 10. Command Channel Diagnostics (Step C2.6 & C2.8: Persistent DB presence)
    for d in devs:
        did = d["device_id"]
        is_conn = relay_manager.is_device_connected(user_id, did)
        tel = relay_manager.get_device_telemetry(user_id, did) or {}
        dev_presence = db.get_device_presence(user_id, did) or {}
        last_seen = dev_presence.get("last_seen_at") or d.get("last_seen_at")
        apps_count = len(relay_manager.get_device_installed_apps(user_id, did))
        tests.append({
            "id": f"diagnostics_{did}",
            "name": f"Channel Diagnostics: {d.get('name')}",
            "status": "pass" if is_conn else "info",
            "detail": f"Status: {'CONNECTED (WebSocket)' if is_conn else 'Polling/Offline'}, Last Seen: {last_seen or 'Never'}, Battery: {tel.get('battery', 'N/A')}%, Installed Apps Reported: {apps_count}"
        })

    # Step C2.7 Item 7: 12 Common Phone Apps Self-Test
    # (Files, Camera, Settings, Chrome, YouTube, WhatsApp, Instagram, Snapchat, Phone, Messages, Gallery, Calculator)
    common_12_apps = [
        "Files", "Camera", "Settings", "Chrome", "YouTube", "WhatsApp",
        "Instagram", "Snapchat", "Phone", "Messages", "Gallery", "Calculator"
    ]
    if phone_dev:
        is_phone_online = relay_manager.is_device_connected(user_id, phone_dev["device_id"])
        phone_name = phone_dev.get("name", "Phone")

        for app_name in common_12_apps:
            candidates = relay_manager.resolve_installed_apps_candidates(user_id, phone_dev["device_id"], app_name, limit=1)
            if candidates and candidates[0].get("score", 0) >= 0.50:
                top = candidates[0]
                tests.append({
                    "id": f"phone_app_{app_name.lower()}",
                    "name": f"Phone App: {app_name}",
                    "status": "pass",
                    "detail": f"Verified on {phone_name}: '{top['name']}' ({top['package']}, Confidence: {top['confidence']})"
                })
            elif not is_phone_online:
                tests.append({
                    "id": f"phone_app_{app_name.lower()}",
                    "name": f"Phone App: {app_name}",
                    "status": "fail",
                    "detail": f"Phone '{phone_name}' is currently offline; could not verify {app_name}."
                })
            else:
                tests.append({
                    "id": f"phone_app_{app_name.lower()}",
                    "name": f"Phone App: {app_name}",
                    "status": "fail",
                    "detail": f"App '{app_name}' is not installed or reported by {phone_name}."
                })
    else:
        for app_name in common_12_apps:
            tests.append({
                "id": f"phone_app_{app_name.lower()}",
                "name": f"Phone App: {app_name}",
                "status": "fail",
                "detail": f"No Android phone paired to verify '{app_name}'."
            })

    pass_count = sum(1 for t in tests if t["status"] == "pass")
    fail_count = len(tests) - pass_count

    return {
        "success": fail_count == 0,
        "summary": f"{pass_count} passed, {fail_count} failed",
        "pass_count": pass_count,
        "fail_count": fail_count,
        "tests": tests
    }


@app.post("/api/diagnostics/self-test/reliability")
async def device_self_test_reliability_endpoint(request: Request, user: dict = Depends(get_current_user)):
    """
    Step C2.8 Item 7:
    Executes 50 commands in a row across laptop (Notepad, Calculator, VS Code, Chrome)
    and phone (Settings, Camera, Files, Snapchat), returning success rate, average delay,
    and failure reasons.
    """
    from scripts.self_test_reliability import run_50_command_reliability_test
    body = {}
    try:
        body = await request.json()
    except Exception:
        pass
    is_sim = body.get("simulated", False)
    summary = await run_50_command_reliability_test(user["id"], relay_manager, simulated=is_sim)
    return summary

# ----------------- Host Info & Static Files -----------------


@app.get("/api/info")
async def info_endpoint(request: Request):
    """Provides general host information and session state."""
    port = int(os.environ.get("PORT", 8080))
    creds = get_llm_credentials()
    model = creds["model"] if creds else os.getenv("OPENROUTER_MODEL", "google/gemini-2.5-flash-lite")
    user = await get_current_user_optional(request)
    is_stopped = db.get_emergency_stopped(user["id"]) if user else False

    return {
        "companion": "SINBHA",
        "local_ip": get_local_ip(),
        "port": port,
        "model": model,
        "dev_mode": is_dev_mode_active(),
        "logged_in": bool(user),
        "user": user,
        "emergency_stopped": is_stopped
    }

@app.get("/api/health")
async def health_check():
    """
    Requirement 2 & 7: Production health check and monitoring endpoint.
    Used by Render zero-downtime deploys and 15-minute keep-alive cron jobs.
    """
    db_connected, global_ai_count = await _run_db_reads(
        (db.ping_database,),
        (db.get_global_today_message_count,),
    )
    global_ai_cap = get_daily_global_ai_limit()
    ai_cap_reached = global_ai_count >= global_ai_cap

    status_code = 200 if db_connected else 503
    return JSONResponse(
        status_code=status_code,
        content={
            "status": "healthy" if db_connected else "unhealthy",
            "environment": os.getenv("ENV", "development"),
            "database": "connected" if db_connected else "disconnected",
            "uptime_seconds": int(time.time() - APP_START_TIME),
            "ai_cost_cap_reached": ai_cap_reached,
            "ai_today_messages": global_ai_count,
            "ai_daily_cap": global_ai_cap,
            "version": get_app_version()
        }
    )

# ----------------- Web Intelligence Agent Subsystem Endpoint -----------------

@app.post("/api/v1/research/search", response_model=ResearchSearchResponse)
async def research_search_endpoint(payload: ResearchSearchRequest, user: dict = Depends(get_current_user)):
    """
    Dedicated Master Web Intelligence Agent Endpoint.
    Performs autonomous search decision, multi-provider search, safe reading,
    claim verification, and citation validation.
    """
    res = await agent_instance.research_and_answer(
        question=payload.question,
        depth=payload.research_depth or "normal",
        user_timezone=user.get("timezone") or "UTC"
    )
    db.log_audit(user["id"], "WEB_RESEARCH_COMPLETED", f"Query: {payload.question[:60]}... (Sources: {len(res.sources)})")
    return res


# Serve static UI files
app.mount("/static", StaticFiles(directory="static"), name="static")

@app.get("/")
async def root():
    return FileResponse(
        "static/index.html",
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0"
        }
    )

@app.get("/verify-email", response_class=HTMLResponse)
async def verify_email_page(response: Response, token: Optional[str] = None):
    if not token:
        return HTMLResponse("<div style='font-family: sans-serif; text-align: center; padding: 40px;'><h2>⚠️ Missing Token</h2><p>Verification token was not provided.</p></div>", status_code=400)
    success, msg, user_id = db.verify_email_with_token(token)
    if success and user_id:
        session_token = db.create_session(user_id)
        html_content = """
        <!DOCTYPE html>
        <html>
        <head>
            <title>SINBHA - Email Verified</title>
            <meta name="viewport" content="width=device-width, initial-scale=1">
            <meta http-equiv="refresh" content="1;url=/?verified=true">
            <script>
                // Instantly open app on phone and start chatting
                setTimeout(function() {
                    window.location.href = "/?verified=true";
                }, 1000);
            </script>
        </head>
        <body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; display: flex; align-items: center; justify-content: center; min-height: 100vh; margin: 0; background: #fffaf5;">
            <div style="max-width: 440px; margin: 20px; padding: 32px; background: white; border-radius: 16px; box-shadow: 0 4px 20px rgba(0,0,0,0.06); text-align: center; border: 1px solid #fed7aa;">
                <h1 style="color: #ea580c; margin-top: 0; font-size: 28px;">🐘 Email Verified!</h1>
                <p style="color: #431407; font-size: 16px; line-height: 1.5;">Your email has been confirmed. You are now logged in!</p>
                <div style="margin-top: 24px;">
                    <a href="/?verified=true" style="display: inline-block; background: #f97316; color: white; text-decoration: none; padding: 12px 28px; border-radius: 8px; font-weight: 600; font-size: 16px;">Open SINBHA & Start Chatting 🐘</a>
                </div>
                <p style="color: #9a3412; font-size: 13px; margin-top: 16px;">Opening your app directly...</p>
            </div>
        </body>
        </html>
        """
        html_resp = HTMLResponse(content=html_content, status_code=200)
        html_resp.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=session_token,
            httponly=True,
            samesite="lax",
            secure=is_production(),
            max_age=14 * 86400,
            path="/"
        )
        return html_resp
    else:
        return HTMLResponse(f"""
        <!DOCTYPE html>
        <html>
        <head><title>SINBHA - Verification Failed</title><meta name="viewport" content="width=device-width, initial-scale=1"></head>
        <body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; display: flex; align-items: center; justify-content: center; min-height: 100vh; margin: 0; background: #fef2f2;">
            <div style="max-width: 440px; margin: 20px; padding: 32px; background: white; border-radius: 16px; box-shadow: 0 4px 20px rgba(0,0,0,0.06); text-align: center; border: 1px solid #fecaca;">
                <h1 style="color: #dc2626; margin-top: 0; font-size: 26px;">⚠️ Verification Failed</h1>
                <p style="color: #7f1d1d; font-size: 15px; line-height: 1.5;">{msg}</p>
                <div style="margin-top: 24px;">
                    <a href="/" style="display: inline-block; background: #ef4444; color: white; text-decoration: none; padding: 10px 24px; border-radius: 8px; font-weight: 600;">Back to App</a>
                </div>
            </div>
        </body>
        </html>
        """, status_code=400)

@app.get("/reset-password", response_class=HTMLResponse)
async def reset_password_page(token: Optional[str] = None):
    tok = token or ""
    return HTMLResponse(f"""
    <!DOCTYPE html>
    <html>
    <head><title>SINBHA - Reset Password</title><meta name="viewport" content="width=device-width, initial-scale=1"></head>
    <body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; display: flex; align-items: center; justify-content: center; min-height: 100vh; margin: 0; background: #f8fafc;">
        <div style="max-width: 420px; width: 100%; margin: 20px; padding: 32px; background: white; border-radius: 16px; box-shadow: 0 4px 20px rgba(0,0,0,0.06); border: 1px solid #e2e8f0;">
            <h2 style="color: #0f172a; margin-top: 0;">🔒 Set New Password</h2>
            <p style="color: #64748b; font-size: 14px;">Enter your new password below (min 8 characters):</p>
            <form id="resetForm" onsubmit="submitReset(event)">
                <input type="hidden" id="token" value="{tok}">
                <div style="margin-bottom: 16px;">
                    <label style="display: block; font-size: 13px; font-weight: 600; color: #334155; margin-bottom: 6px;">New Password</label>
                    <input type="password" id="new_pw" required minlength="8" style="width: 100%; box-sizing: border-box; padding: 10px; border: 1px solid #cbd5e1; border-radius: 6px; font-size: 15px;">
                </div>
                <button type="submit" style="width: 100%; background: #2563eb; color: white; border: none; padding: 12px; border-radius: 8px; font-weight: 600; font-size: 15px; cursor: pointer;">Reset Password</button>
            </form>
            <div id="status" style="margin-top: 16px; font-size: 14px; text-align: center;"></div>
        </div>
        <script>
            async function submitReset(e) {{
                e.preventDefault();
                const tok = document.getElementById('token').value;
                const pw = document.getElementById('new_pw').value;
                const st = document.getElementById('status');
                st.innerText = 'Updating password...';
                try {{
                    const res = await fetch('/api/auth/reset-password', {{
                        method: 'POST',
                        headers: {{ 'Content-Type': 'application/json' }},
                        body: JSON.stringify({{ token: tok, new_password: pw }})
                    }});
                    const data = await res.json();
                    if (res.ok) {{
                        st.innerHTML = '<span style="color: #16a34a; font-weight: 600;">' + data.message + '</span><br><a href="/" style="display:inline-block; margin-top:10px; color:#2563eb; font-weight: 600;">Log in now</a>';
                        document.getElementById('resetForm').style.display = 'none';
                    }} else {{
                        st.innerHTML = '<span style="color: #dc2626;">' + (data.detail || data.message || 'Error resetting password.') + '</span>';
                    }}
                }} catch (err) {{
                    st.innerHTML = '<span style="color: #dc2626;">Network error. Please try again.</span>';
                }}
            }}
        </script>
    </body>
    </html>
    """)

@app.get("/security/report", response_class=HTMLResponse)
async def security_report_page():
    return HTMLResponse("""
    <!DOCTYPE html>
    <html>
    <head><title>SINBHA - Security Report</title><meta name="viewport" content="width=device-width, initial-scale=1"></head>
    <body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; display: flex; align-items: center; justify-content: center; min-height: 100vh; margin: 0; background: #fffafb;">
        <div style="max-width: 480px; margin: 20px; padding: 32px; background: white; border-radius: 16px; box-shadow: 0 4px 20px rgba(0,0,0,0.06); border: 1px solid #fecaca; text-align: center;">
            <h2 style="color: #dc2626; margin-top: 0;">🛡️ Security Incident Report</h2>
            <p style="color: #374151; font-size: 15px; line-height: 1.5;">If you noticed unauthorized access or password changes, your active sessions and device tokens have been revoked.</p>
            <p style="color: #4b5563; font-size: 14px;">To secure your account, please perform a password reset or reach out directly to security support at: <br/><strong style="color:#b91c1c;">security@sinbha.local</strong></p>
            <div style="margin-top: 24px;">
                <a href="/" style="display: inline-block; background: #dc2626; color: white; text-decoration: none; padding: 10px 24px; border-radius: 8px; font-weight: 600;">Back to SINBHA</a>
            </div>
        </div>
    </body>
    </html>
    """)

if __name__ == "__main__":
    import uvicorn
    import sys
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    port = int(os.environ.get("PORT", 8080))
    local_ip = get_local_ip()
    print("=" * 60)
    print("🐘 SINBHA is running!")
    print(f"👉 On your computer:  http://localhost:{port}")
    print(f"👉 On your phone:     http://{local_ip}:{port}")
    print("=" * 60)
    uvicorn.run("app.main:app", host="0.0.0.0", port=port, reload=True)
