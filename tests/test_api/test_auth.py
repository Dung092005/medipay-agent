from unittest.mock import Mock

import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from google.auth.exceptions import InvalidValue

from src.api import auth
from src.config import Settings


@pytest.fixture
def token_verifiers(monkeypatch):
    settings = Settings(google_client_id="medipay-client")
    firebase = Mock()
    google = Mock()
    monkeypatch.setattr(auth, "get_settings", lambda: settings)
    monkeypatch.setattr(auth, "_ensure_firebase_initialized", lambda: None)
    monkeypatch.setattr(auth.fb_auth, "verify_id_token", firebase)
    monkeypatch.setattr(auth.google_id_token, "verify_oauth2_token", google)
    return firebase, google


def test_firebase_id_token_uses_configured_project(token_verifiers):
    firebase, google = token_verifiers
    firebase.return_value = {"uid": "firebase-user"}
    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials="firebase-token")

    assert auth.verify_firebase_token(credentials)["uid"] == "firebase-user"
    firebase.assert_called_once_with("firebase-token")
    google.assert_not_called()


def test_google_id_token_requires_configured_client_id(token_verifiers):
    firebase, google = token_verifiers
    firebase.side_effect = ValueError("Not a Firebase ID token")
    google.return_value = {"sub": "google-user", "email": "test@example.com"}
    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials="google-token")

    assert auth.verify_firebase_token(credentials)["uid"] == "google-user"
    assert google.call_count == 1
    assert google.call_args.kwargs == {"audience": "medipay-client"}


@pytest.mark.parametrize("error", [
    InvalidValue("Wrong token audience"),
    InvalidValue("Token expired"),
    ValueError("Invalid token format"),
])
def test_invalid_token_is_rejected_without_retrying_without_audience(token_verifiers, error):
    firebase, google = token_verifiers
    firebase.side_effect = ValueError("Firebase rejected the token")
    google.side_effect = error
    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials="invalid-token")

    with pytest.raises(HTTPException) as rejected:
        auth.verify_firebase_token(credentials)

    assert rejected.value.status_code == 401
    assert google.call_count == 1
    assert google.call_args.kwargs == {"audience": "medipay-client"}
