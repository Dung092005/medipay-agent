import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import ValidationError

from src.api.developer import (KEY_PATTERN, CompletionRequest, KeyCreate, authenticate_key, digest_key, generate_key, require_owner)


def test_key_format_entropy_and_digest():
    keys = {generate_key() for _ in range(100)}
    assert len(keys) == 100
    assert all(KEY_PATTERN.fullmatch(key) for key in keys)
    assert all(len(digest_key(key)) == 64 and key not in digest_key(key) for key in keys)


@pytest.mark.parametrize('name', ['', '   ', 'x'*81])
def test_invalid_name(name):
    with pytest.raises(ValidationError):
        KeyCreate(name=name)


def test_completion_rejects_unsupported_streaming():
    with pytest.raises(ValidationError):
        CompletionRequest(model='medipay-agent', messages=[{'role':'user','content':'BHYT?'}], stream=True)


@pytest.mark.asyncio
async def test_key_cannot_manage_keys():
    with pytest.raises(HTTPException) as exc:
        await require_owner(HTTPAuthorizationCredentials(scheme='Bearer', credentials=generate_key()))
    assert exc.value.status_code == 401


@pytest.mark.asyncio
async def test_invalid_key_rejected_before_database():
    with pytest.raises(HTTPException) as exc:
        await authenticate_key(HTTPAuthorizationCredentials(scheme='Bearer', credentials='invalid'))
    assert exc.value.status_code == 401
