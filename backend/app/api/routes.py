"""
Sign-in, health probe and AI settings. The news workflow API lives in
automation_routes.py.
"""

import time
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel

from app.ai.errors import explain
from app.automation import actions
from app.database import check_db_connection
from app.services.auth_service import auth_service
from app.services.news_service import NewsService
from app.services.settings_service import settings_service
from app.utils.logger import get_logger

logger = get_logger(__name__)
router = APIRouter(prefix="/api/v1", tags=["system"])


# ── Auth helpers ─────────────────────────────────────────────────────

def get_current_user(
    authorization: Optional[str] = Header(None),
    x_session_token: Optional[str] = Header(None),
) -> Optional[dict]:
    """Extract and validate session token from headers."""
    token = authorization or x_session_token
    if token and token.startswith("Bearer "):
        token = token[7:]
    if not token:
        return None
    return auth_service.validate_token(token)


def require_auth(user: Optional[dict] = Depends(get_current_user)) -> dict:
    if not user:
        raise HTTPException(401, detail="Authentication required")
    return user


# ── Models ───────────────────────────────────────────────────────────

class LoginRequest(BaseModel):
    email: str
    password: str


class SettingsUpdate(BaseModel):
    updates: dict[str, str]


# ── Auth ─────────────────────────────────────────────────────────────

@router.post("/auth/login")
def login(req: LoginRequest, request: Request):
    ip = request.client.host if request.client else ""
    ua = request.headers.get("user-agent", "")
    token = auth_service.login(req.email, req.password, ip, ua)
    if not token:
        raise HTTPException(401, detail="Invalid credentials or insufficient permissions")
    user = auth_service.validate_token(token)
    return {"token": token, "user": user}


@router.post("/auth/logout")
def logout(user: dict = Depends(require_auth), authorization: Optional[str] = Header(None)):
    token = authorization or ""
    if token.startswith("Bearer "):
        token = token[7:]
    auth_service.logout(token)
    return {"message": "Logged out"}


@router.get("/auth/me")
def me(user: dict = Depends(require_auth)):
    return user


# ── Health ───────────────────────────────────────────────────────────

@router.get("/health")
def health_check():
    """Public uptime probe: reveals nothing about the workflow."""
    db_ok = check_db_connection()
    return {
        "status": "healthy" if db_ok else "degraded",
        "database": "connected" if db_ok else "disconnected",
        "timestamp": datetime.utcnow().isoformat(),
    }


# ── Settings ─────────────────────────────────────────────────────────

@router.get("/settings")
def get_settings_all(user: dict = Depends(require_auth)):
    return settings_service.get_all()


@router.put("/settings")
def update_settings(body: SettingsUpdate, user: dict = Depends(require_auth)):
    # Never allow direct API key changes through bulk update (security)
    safe_updates = {k: v for k, v in body.updates.items() if "api_key" not in k.lower()}
    success = settings_service.set_bulk(safe_updates, updated_by=user.get("user_id"))
    if not success:
        raise HTTPException(500, detail="Failed to update settings")
    return {"message": "Settings updated", "keys": list(safe_updates.keys())}


@router.put("/settings/ai-key")
def update_ai_key(body: dict, user: dict = Depends(require_auth)):
    """Securely update AI API key for Groq, Google Gemini, and/or OpenAI."""
    uid = user.get("user_id")
    groq_key = (body.get("groq_api_key") or "").strip()
    gemini_key = (body.get("gemini_api_key") or "").strip()
    openai_key = (body.get("openai_api_key") or "").strip()
    generic_key = (body.get("api_key") or "").strip()
    provider = (body.get("provider") or "").strip().lower()

    updated = []
    if generic_key:
        if len(generic_key) < 8:
            raise HTTPException(400, detail="Invalid API key (must be at least 8 characters)")
        # Auto-detect or use provider parameter
        if provider == "gemini" or generic_key.startswith("AIza"):
            settings_service.set("gemini_api_key_override", generic_key, "Admin-set Gemini API key", uid)
            updated.append("gemini")
        elif provider in ("openai", "chatgpt") or generic_key.startswith("sk-"):
            settings_service.set("openai_api_key_override", generic_key, "Admin-set OpenAI API key", uid)
            updated.append("openai")
        else:
            settings_service.set("groq_api_key_override", generic_key, "Admin-set Groq API key", uid)
            settings_service.set("grok_api_key_override", generic_key, "Admin-set Grok API key (alias)", uid)
            updated.append("groq")

    if groq_key:
        if len(groq_key) < 8:
            raise HTTPException(400, detail="Invalid Groq API key")
        settings_service.set("groq_api_key_override", groq_key, "Admin-set Groq API key", uid)
        settings_service.set("grok_api_key_override", groq_key, "Admin-set Grok API key (alias)", uid)
        if "groq" not in updated:
            updated.append("groq")

    if gemini_key:
        if len(gemini_key) < 8:
            raise HTTPException(400, detail="Invalid Gemini API key")
        settings_service.set("gemini_api_key_override", gemini_key, "Admin-set Gemini API key", uid)
        if "gemini" not in updated:
            updated.append("gemini")

    if openai_key:
        if len(openai_key) < 8:
            raise HTTPException(400, detail="Invalid OpenAI API key")
        settings_service.set("openai_api_key_override", openai_key, "Admin-set OpenAI API key", uid)
        if "openai" not in updated:
            updated.append("openai")

    if not updated:
        raise HTTPException(400, detail="No valid API key provided")

    return {"message": f"API key updated for: {', '.join(updated)}", "providers": updated}


@router.post("/settings/test-ai")
def test_ai_key(body: Optional[dict] = None, user: dict = Depends(require_auth)):
    """Test if current AI configuration is working for active or specified provider."""
    provider = "groq"
    try:
        from app.ai.provider import (
            normalize_provider,
            get_active_provider,
            get_provider_api_key,
            get_provider_model,
            build_ai_client,
            chat_completion,
            sanitize_error,
        )
        target_provider = None
        if body and isinstance(body, dict):
            target_provider = body.get("provider")

        provider = normalize_provider(target_provider or get_active_provider())
        api_key = get_provider_api_key(provider)
        if not api_key:
            return _failed(provider, f"No API key configured for {provider.title()}. Please save an API key first.")

        client = build_ai_client(provider)
        if not client:
            return _failed(provider, f"Failed to initialize client for {provider.title()}.")

        model = get_provider_model(provider)
        start_ms = int(time.time() * 1000)
        resp = chat_completion(
            client,
            model=model,
            max_tokens=250,
            temperature=0.0,
            messages=[
                {"role": "system", "content": "Output format: JSON only: {\"status\": \"ok\"}"},
                {"role": "user", "content": "Ping test."},
            ],
            response_format={"type": "json_object"},
            timeout=15,
        )
        elapsed_ms = int(time.time() * 1000) - start_ms
        requeued = 0
        if provider == get_active_provider():
            NewsService._clear_ai_alert()
            requeued = actions.requeue_ai_failures(str(user.get("email") or "operator"))
        return {
            "requeued": requeued,
            "success": True,
            "provider": provider,
            "model": model,
            "latency_ms": elapsed_ms,
            "error": None,
        }
    except Exception as exc:
        try:
            from app.ai.provider import sanitize_error
            err_msg = sanitize_error(exc)
        except Exception:
            err_msg = str(exc)
        return _failed(provider, err_msg)


def _failed(provider: str, message: str) -> dict:
    return {"success": False, "provider": provider, "model": None, "error": message,
            "explanation": explain(message, provider)}
