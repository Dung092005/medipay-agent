"""Shared API error types preserving stable machine-readable error codes."""

from __future__ import annotations

from fastapi import HTTPException


class ApiHTTPException(HTTPException):
    """HTTPException carrying an explicit ErrorResponse.code value."""

    def __init__(
        self,
        status_code: int,
        detail: str,
        *,
        code: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(status_code=status_code, detail=detail, headers=headers)
        self.code = code
