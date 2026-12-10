"""Authenticated endpoints for users to create, list, and revoke MediPay API keys."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request, Response, status

from src.api.api_keys import create_api_key, list_api_keys, revoke_api_key
from src.api.auth import require_firebase_user
from src.models.schemas import ApiKeyItem, CreateApiKeyRequest, CreatedApiKey

router = APIRouter(prefix="/auth", tags=["API Keys"])


@router.post(
    "/api-keys",
    response_model=CreatedApiKey,
    status_code=status.HTTP_201_CREATED,
    summary="Create a MediPay API key",
    description=(
        "Create a new MediPay API key for programmatic calls to /api/v1/chat and "
        "/api/v1/chat/stream. Requires a verified Firebase session; the full key "
        "is returned only once."
    ),
)
async def create_user_api_key(
    body: CreateApiKeyRequest,
    http_request: Request,
    user: dict[str, Any] = Depends(require_firebase_user),
) -> CreatedApiKey:
    client_ip = str(http_request.client.host) if http_request.client else "unknown"
    request_id = str(getattr(http_request.state, "request_id", "") or "")
    created = await create_api_key(
        user=user,
        name=body.name,
        expires_in_days=body.expires_in_days,
        client_ip=client_ip,
        request_id=request_id,
    )
    return CreatedApiKey(**created)


@router.get(
    "/api-keys",
    response_model=list[ApiKeyItem],
    summary="List user MediPay API keys",
    description="List API keys owned by the authenticated Firebase user (newest first).",
)
async def list_user_api_keys(
    user: dict[str, Any] = Depends(require_firebase_user),
) -> list[ApiKeyItem]:
    rows = await list_api_keys(owner_uid=str(user.get("uid") or ""))
    return [ApiKeyItem(**row) for row in rows]


@router.delete(
    "/api-keys/{key_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Revoke a MediPay API key",
    description="Permanently revoke an owned MediPay API key.",
)
async def revoke_user_api_key(
    key_id: str,
    http_request: Request,
    user: dict[str, Any] = Depends(require_firebase_user),
) -> Response:
    client_ip = str(http_request.client.host) if http_request.client else "unknown"
    request_id = str(getattr(http_request.state, "request_id", "") or "")
    await revoke_api_key(
        owner_uid=str(user.get("uid") or ""),
        key_id=key_id,
        client_ip=client_ip,
        request_id=request_id,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
