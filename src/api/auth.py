from __future__ import annotations

import inspect
import logging
import os
from typing import Any

import firebase_admin
import firebase_admin.credentials
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from firebase_admin import auth as fb_auth

from src.api.errors import ApiHTTPException

logger = logging.getLogger(__name__)

_bearer_scheme = HTTPBearer(auto_error=False)
_initialized = False
API_KEY_TOKEN_PREFIX = "mp_"
_ALLOWED_GOOGLE_ISSUERS = frozenset({"accounts.google.com", "https://accounts.google.com"})


def is_api_key_token(token: str | None) -> bool:
    return bool(token and token.startswith(API_KEY_TOKEN_PREFIX))


def _ensure_api_key_not_allowed(credentials: HTTPAuthorizationCredentials | None) -> None:
    if credentials is not None and is_api_key_token(credentials.credentials):
        raise ApiHTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="API key is not allowed for this endpoint",
            code="api_key_not_allowed",
        )


def _ensure_firebase_initialized() -> None:
    global _initialized
    if _initialized:
        return
    try:
        firebase_admin.get_app()
        _initialized = True
        return
    except ValueError:
        pass

    import json

    from src.config import get_settings

    settings = get_settings()
    service_account_json = getattr(settings, "firebase_service_account_json", "")

    if service_account_json:
        service_account_info = json.loads(service_account_json)
        cred = firebase_admin.credentials.Certificate(service_account_info)
        firebase_admin.initialize_app(cred)
        logger.info("Firebase Admin initialized with service account JSON")
    elif settings.app_env == "production" and not os.getenv("GOOGLE_APPLICATION_CREDENTIALS"):
        raise RuntimeError(
            "Firebase Admin credentials are required in production; configure "
            "FIREBASE_SERVICE_ACCOUNT_JSON or GOOGLE_APPLICATION_CREDENTIALS"
        )
    else:
        firebase_admin.initialize_app()
        logger.info("Firebase Admin initialized with application default credentials")
    _initialized = True


def verify_firebase_token(credentials: HTTPAuthorizationCredentials | None) -> dict[str, Any]:
    if credentials is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing authorization token",
        )
    _ensure_api_key_not_allowed(credentials)
    token = credentials.credentials
    # 1. Try Firebase verification if configured (strict project audience/issuer via Admin SDK).
    try:
        _ensure_firebase_initialized()
        decoded = fb_auth.verify_id_token(token)
        return decoded
    except Exception:
        pass

    # 2. Try Google OAuth2 ID token verification with strict audience and issuer checks.
    try:
        from google.auth.transport import requests as google_requests
        from google.oauth2 import id_token as google_id_token

        from src.config import get_settings

        settings = get_settings()
        google_client_id = settings.google_client_id.strip()
        if google_client_id:
            decoded = google_id_token.verify_oauth2_token(
                token,
                google_requests.Request(),
                google_client_id,
            )
            issuer = str(decoded.get("iss") or "")
            if issuer not in _ALLOWED_GOOGLE_ISSUERS:
                raise ValueError("Invalid Google ID token issuer")
            return {
                "uid": decoded.get("sub", ""),
                "email": decoded.get("email", ""),
                "email_verified": bool(decoded.get("email_verified", False)),
                "name": decoded.get("name", ""),
                "picture": decoded.get("picture", ""),
            }
    except Exception:
        pass

    logger.warning("Token verification failed for incoming request")
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not verify authorization token",
    )


def _is_guest_or_anonymous(user: dict[str, Any]) -> bool:
    if user.get("guest"):
        return True
    uid = str(user.get("uid") or "")
    if not uid or uid in {"guest-anonymous", "dev-anonymous"}:
        return True
    firebase_meta = user.get("firebase")
    if isinstance(firebase_meta, dict) and firebase_meta.get("sign_in_provider") == "anonymous":
        return True
    return False


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
) -> dict[str, Any]:
    _ensure_api_key_not_allowed(credentials)
    from src.config import get_settings

    settings = get_settings()
    if credentials is None:
        if settings.allow_guest_access or settings.app_env != "production":
            return {"uid": "guest-anonymous", "email": "guest@localhost", "guest": True, "auth_method": "firebase"}
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing authorization token",
        )
    user = verify_firebase_token(credentials)
    return {**user, "auth_method": "firebase"}


async def require_firebase_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
) -> dict[str, Any]:
    """Dedicated Firebase-session-only dependency for API key management (SEC-4)."""
    _ensure_api_key_not_allowed(credentials)
    if credentials is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing authorization token",
        )
    user = verify_firebase_token(credentials)
    if _is_guest_or_anonymous(user):
        raise ApiHTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Authenticated non-guest account required",
            code="forbidden",
        )
    return {**user, "auth_method": "firebase"}


async def get_chat_principal(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
) -> dict[str, Any]:
    """Authenticate /chat and /chat/stream via either MediPay API key or Firebase session."""
    if credentials is not None and is_api_key_token(credentials.credentials):
        from src.api.api_keys import authenticate_api_key_request

        return await authenticate_api_key_request(request, credentials.credentials)

    override = request.app.dependency_overrides.get(get_current_user)
    if override is not None:
        user = await override() if inspect.iscoroutinefunction(override) else override()
    else:
        user = await get_current_user(credentials)
    return {**user, "auth_method": str(user.get("auth_method") or "firebase")}


async def require_admin(
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    if user.get("auth_method") == "api_key":
        raise ApiHTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="API key is not allowed for admin endpoints",
            code="api_key_not_allowed",
        )
    uid = user.get("uid", "")
    from sqlalchemy import text

    from src.db.session import session_scope

    async with session_scope() as session:
        result = await session.execute(
            text("SELECT role FROM users WHERE uid = :uid"), {"uid": uid}
        )
        row = result.scalar_one_or_none()
    if row != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin access required",
        )
    return user
