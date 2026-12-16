"""OAuth handling (no network: Google libraries are exercised with local data)."""

from __future__ import annotations

import json
import stat
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from pdfmd.config import DRIVE_READONLY_SCOPE, load_settings
from pdfmd.drive import auth
from pdfmd.utils.errors import AuthenticationError, ConfigurationError


def token_info(
    expiry: datetime | None, scopes: list[str] | None = None, refresh: str | None = "1//r"
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "token": "ya29.test",
        "client_id": "cid.apps.googleusercontent.com",
        "client_secret": "s",
        "token_uri": "https://oauth2.googleapis.com/token",
        "scopes": scopes if scopes is not None else [DRIVE_READONLY_SCOPE],
    }
    if refresh:
        data["refresh_token"] = refresh
    if expiry:
        data["expiry"] = expiry.replace(tzinfo=None).isoformat() + "Z"
    return data


def write_token(path: Path, info: dict[str, Any]) -> None:
    path.write_text(json.dumps(info), encoding="utf-8")


def test_missing_token() -> None:
    with pytest.raises(AuthenticationError, match="auth login"):
        auth.load_credentials(load_settings())


def test_valid_token_loaded() -> None:
    s = load_settings()
    write_token(s.token_file, token_info(datetime.now(UTC) + timedelta(hours=1)))
    creds = auth.load_credentials(s)
    assert creds.valid and list(creds.scopes) == [DRIVE_READONLY_SCOPE]


def test_write_scope_token_rejected() -> None:
    s = load_settings()
    write_token(
        s.token_file,
        token_info(
            datetime.now(UTC) + timedelta(hours=1), scopes=["https://www.googleapis.com/auth/drive"]
        ),
    )
    with pytest.raises(AuthenticationError, match="read-only"):
        auth.load_credentials(s)
    status = auth.auth_status(s)
    assert status.read_only is False and not status.authenticated


def test_corrupt_token() -> None:
    s = load_settings()
    s.token_file.write_text("{not json", encoding="utf-8")
    with pytest.raises(AuthenticationError, match="invalid"):
        auth.load_credentials(s)
    assert "unreadable" in auth.auth_status(s).message


def test_expired_token_without_refresh() -> None:
    s = load_settings()
    write_token(s.token_file, token_info(datetime.now(UTC) - timedelta(hours=1), refresh=None))
    with pytest.raises(AuthenticationError, match="auth login"):
        auth.load_credentials(s)


def test_expired_token_refreshes_and_saves(monkeypatch: pytest.MonkeyPatch) -> None:
    from google.oauth2.credentials import Credentials

    s = load_settings()
    write_token(s.token_file, token_info(datetime.now(UTC) - timedelta(hours=1)))

    def fake_refresh(self: Credentials, request: Any) -> None:
        self.token = "ya29.new"
        self.expiry = (datetime.now(UTC) + timedelta(hours=1)).replace(tzinfo=None)

    monkeypatch.setattr(Credentials, "refresh", fake_refresh)
    creds = auth.load_credentials(s)
    assert creds.token == "ya29.new"
    assert json.loads(s.token_file.read_text(encoding="utf-8"))["token"] == "ya29.new"


def test_revoked_refresh_token(monkeypatch: pytest.MonkeyPatch) -> None:
    from google.auth.exceptions import RefreshError
    from google.oauth2.credentials import Credentials

    s = load_settings()
    write_token(s.token_file, token_info(datetime.now(UTC) - timedelta(hours=1)))

    def revoked(self: Credentials, request: Any) -> None:
        raise RefreshError("invalid_grant")

    monkeypatch.setattr(Credentials, "refresh", revoked)
    with pytest.raises(AuthenticationError, match="expired or was revoked"):
        auth.load_credentials(s)


def test_status_variants() -> None:
    s = load_settings()
    st = auth.auth_status(s)
    assert not st.token_present and "client file missing" in st.message.lower()
    s.credentials_file.write_text("{}", encoding="utf-8")
    assert "auth login" in auth.auth_status(s).message
    write_token(s.token_file, token_info(datetime.now(UTC) + timedelta(hours=1)))
    st = auth.auth_status(s)
    assert st.authenticated and st.read_only and st.message.startswith("Authenticated")
    write_token(s.token_file, token_info(datetime.now(UTC) - timedelta(hours=1)))
    st = auth.auth_status(s)
    assert st.authenticated and st.expired and "refreshed" in st.message
    write_token(s.token_file, token_info(datetime.now(UTC) - timedelta(hours=1), refresh=None))
    assert not auth.auth_status(s).authenticated


def test_login_requires_client_file() -> None:
    with pytest.raises(ConfigurationError, match="OAuth client file not found"):
        auth.login(load_settings())


def test_login_invalid_client_file() -> None:
    s = load_settings()
    s.credentials_file.write_text('{"nonsense": {}}', encoding="utf-8")
    with pytest.raises(ConfigurationError, match="Invalid OAuth client"):
        auth.login(s)


def test_login_requests_only_readonly_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow

    s = load_settings()
    s.credentials_file.write_text("{}", encoding="utf-8")
    captured: dict[str, Any] = {}

    class FakeFlow:
        def run_local_server(self, **kwargs: Any) -> Credentials:
            captured["kwargs"] = kwargs
            return Credentials.from_authorized_user_info(
                token_info(None), scopes=[DRIVE_READONLY_SCOPE]
            )

    def factory(path: str, scopes: list[str]) -> FakeFlow:
        captured["scopes"] = scopes
        return FakeFlow()

    monkeypatch.setattr(InstalledAppFlow, "from_client_secrets_file", staticmethod(factory))
    auth.login(s, open_browser=False)
    assert captured["scopes"] == [DRIVE_READONLY_SCOPE]
    assert captured["kwargs"]["open_browser"] is False
    assert s.token_file.is_file()
    if sys.platform != "win32":
        assert stat.S_IMODE(s.token_file.stat().st_mode) == 0o600


def test_logout() -> None:
    s = load_settings()
    assert auth.logout(s) is False
    s.token_file.write_text("{}", encoding="utf-8")
    assert auth.logout(s) is True and not s.token_file.exists()
