from __future__ import annotations

import logging
import os
from typing import Any

import firebase_admin
import firebase_admin.credentials
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from firebase_admin import auth as fb_auth

logger = logging.getLogger(__name__)

_bearer_scheme = HTTPBearer(auto_error=False)
_initialized = False
API_KEY_PREFIXES = ("sk_live_", "mp_live_", "mp_")
_ALLOWED_GOOGLE_ISSUERS = frozenset({"accounts.google.com", "https://accounts.google.com"})


def is_api_key_token(token: str | None) -> bool:
    return bool(token and token.startswith(API_KEY_PREFIXES))


def _ensure_api_key_not_allowed(credentials: HTTPAuthorizationCredentials | None) -> None:
    if credentials is not None and is_api_key_token(credentials.credentials):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="API key is not allowed for this endpoint",
        )


def _has_firebase_admin_credentials() -> bool:
    from src.config import get_settings

    settings = get_settings()
    return bool(
        getattr(settings, "firebase_service_account_json", "").strip()
        or os.getenv("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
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
    failure_reasons: list[str] = []

    # 1. Try Firebase Admin SDK if credentials are explicitly configured (or already initialized)
    try:
        if _initialized or _has_firebase_admin_credentials():
            _ensure_firebase_initialized()
            decoded = fb_auth.verify_id_token(token)
            return decoded
    except Exception as exc:
        failure_reasons.append(f"firebase_admin:{type(exc).__name__}")

    # 2. Cryptographic Firebase ID token verification (audience = firebase_project_id)
    try:
        from google.auth.transport import requests as google_requests
        from google.oauth2 import id_token as google_id_token

        from src.config import get_settings

        settings = get_settings()
        firebase_project_id = getattr(settings, "firebase_project_id", "").strip()
        if firebase_project_id:
            decoded = google_id_token.verify_firebase_token(
                token,
                google_requests.Request(),
                audience=firebase_project_id,
                clock_skew_in_seconds=10,
            )
            sub = str(decoded.get("sub") or "")
            if sub:
                return {
                    "uid": sub,
                    "email": decoded.get("email", ""),
                    "email_verified": bool(decoded.get("email_verified", False)),
                    "name": decoded.get("name", ""),
                    "picture": decoded.get("picture", ""),
                }
    except Exception as exc:
        failure_reasons.append(f"firebase_id_token:{type(exc).__name__}:{exc}")

    # 3. Strict Google OAuth2 ID token verification (audience + issuer required)
    try:
        from google.auth.transport import requests as google_requests
        from google.oauth2 import id_token as google_id_token

        from src.config import get_settings

        settings = get_settings()
        allowed_client_ids = [
            cid.strip() for cid in settings.google_client_id.split(",") if cid.strip()
        ]
        for client_id in allowed_client_ids:
            try:
                decoded = google_id_token.verify_oauth2_token(
                    token,
                    google_requests.Request(),
                    audience=client_id,
                    clock_skew_in_seconds=10,
                )
            except Exception as exc:
                failure_reasons.append(f"google_oauth:{type(exc).__name__}:{exc}")
                continue
            issuer = str(decoded.get("iss") or "")
            sub = str(decoded.get("sub") or "")
            if issuer in _ALLOWED_GOOGLE_ISSUERS and sub:
                return {
                    "uid": sub,
                    "email": decoded.get("email", ""),
                    "email_verified": bool(decoded.get("email_verified", False)),
                    "name": decoded.get("name", ""),
                    "picture": decoded.get("picture", ""),
                }
            failure_reasons.append("google_oauth:InvalidIssuerOrSub")
    except Exception as exc:
        failure_reasons.append(f"google_oauth_setup:{type(exc).__name__}")

    logger.warning(
        "Token verification failed for incoming request (%s)",
        "; ".join(failure_reasons) or "no_verifier_configured",
    )
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not verify authorization token",
    )


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
) -> dict[str, Any]:
    _ensure_api_key_not_allowed(credentials)
    from src.config import get_settings

    settings = get_settings()
    if credentials is None:
        if settings.allow_guest_access or settings.app_env != "production":
            return {"uid": "guest-anonymous", "email": "guest@localhost", "guest": True}
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing authorization token",
        )
    return verify_firebase_token(credentials)


async def require_admin(
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    if user.get("guest"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin access required",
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
