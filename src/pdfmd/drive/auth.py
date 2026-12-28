"""Google OAuth 2.0 for read/write Drive access.

Only the full ``drive`` scope is requested, which allows reading and writing any
file the user can access. Tokens are cached in the user config directory
(outside the repository) with owner-only permissions.
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from pdfmd.config import DRIVE_SCOPES, Settings
from pdfmd.utils.errors import AuthenticationError, ConfigurationError, DriveUnavailableError
from pdfmd.utils.logging import get_logger
from pdfmd.utils.retry import retry_call

log = get_logger("auth")


class AuthStatus(BaseModel):
    credentials_file: str
    credentials_present: bool
    token_file: str
    token_present: bool
    authenticated: bool = False
    expired: bool | None = None
    refreshable: bool | None = None
    scopes: list[str] = []
    scopes_valid: bool | None = None
    message: str = ""


def _check_scopes(granted: list[str] | tuple[str, ...] | None) -> None:
    granted_set = set(granted or [])
    if granted_set and granted_set != set(DRIVE_SCOPES):
        raise AuthenticationError(
            "Stored token has unexpected scopes "
            f"({', '.join(sorted(granted_set))}); expected {', '.join(DRIVE_SCOPES)}. "
            "Run 'pdfmd auth logout' and 'pdfmd auth login' again."
        )


def save_token(creds: Any, token_file: Path) -> None:
    """Atomically write the token with 0600 permissions."""
    token_file.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        token_file.parent.chmod(0o700)
    fd, tmp_name = tempfile.mkstemp(prefix=".token-", dir=token_file.parent)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(creds.to_json())
        with contextlib.suppress(OSError):
            tmp.chmod(0o600)
        os.replace(tmp, token_file)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


def load_credentials(settings: Settings, *, refresh: bool = True) -> Any:
    """Return valid credentials or raise :class:`AuthenticationError`."""
    from google.auth.exceptions import RefreshError, TransportError
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    token_file = settings.token_file
    if not token_file.is_file():
        raise AuthenticationError("Not authenticated with Google Drive. Run 'pdfmd auth login'.")
    try:
        info = json.loads(token_file.read_text(encoding="utf-8"))
        _check_scopes(info.get("scopes"))
        creds = Credentials.from_authorized_user_info(info, scopes=list(DRIVE_SCOPES))
    except AuthenticationError:
        raise
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise AuthenticationError(
            f"Stored token is invalid ({exc}). Run 'pdfmd auth login'."
        ) from exc

    if creds.valid:
        return creds
    if creds.expired and creds.refresh_token and refresh:
        try:
            retry_call(
                lambda: creds.refresh(Request()),
                max_attempts=settings.max_retries,
                description="token refresh",
            )
        except RefreshError as exc:
            raise AuthenticationError(
                "Google Drive authorization has expired or was revoked. Run 'pdfmd auth login'."
            ) from exc
        except (TransportError, OSError) as exc:
            raise DriveUnavailableError(
                f"Could not reach Google to refresh the sign-in ({type(exc).__name__}). "
                "Check your network connection and try again."
            ) from exc
        save_token(creds, token_file)
        return creds
    raise AuthenticationError("Google Drive token expired. Run 'pdfmd auth login'.")


def login(settings: Settings, *, open_browser: bool = True, port: int = 0) -> Any:
    """Run the installed-app OAuth flow in the local browser (read/write scope)."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    secrets = settings.credentials_file
    if not secrets.is_file():
        raise ConfigurationError(
            f"OAuth client file not found: {secrets}. Download a Desktop OAuth client JSON "
            "from Google Cloud Console and save it there (see docs/oauth-clients.html)."
        )
    try:
        flow = InstalledAppFlow.from_client_secrets_file(str(secrets), scopes=list(DRIVE_SCOPES))
    except (ValueError, KeyError) as exc:
        raise ConfigurationError(f"Invalid OAuth client file {secrets}: {exc}") from exc
    try:
        creds = flow.run_local_server(
            port=port,
            open_browser=open_browser,
            authorization_prompt_message="Open this URL to authorise read/write Drive access: {url}",
            success_message="pdfmd is authorised (read/write). You can close this window.",
        )
    except Exception as exc:  # consent denied, port in use, network down, scope changed...
        raise AuthenticationError(
            f"Google sign-in did not complete ({type(exc).__name__}: {exc}). "
            "Run 'pdfmd auth login' again."
        ) from exc
    _check_scopes(list(creds.scopes or DRIVE_SCOPES))
    save_token(creds, settings.token_file)
    log.info("Saved read/write Google Drive token to %s", settings.token_file)
    return creds


def logout(settings: Settings) -> bool:
    """Delete the locally cached token. Does not touch anything in Google Drive."""
    if settings.token_file.is_file():
        settings.token_file.unlink()
        return True
    return False


def auth_status(settings: Settings) -> AuthStatus:
    status = AuthStatus(
        credentials_file=str(settings.credentials_file),
        credentials_present=settings.credentials_file.is_file(),
        token_file=str(settings.token_file),
        token_present=settings.token_file.is_file(),
    )
    if not status.token_present:
        status.message = "Not authenticated. Run 'pdfmd auth login'."
        if not status.credentials_present:
            status.message = (
                "OAuth client file missing; see docs/oauth-clients.html, "
                "then run 'pdfmd auth login'."
            )
        return status
    try:
        info = json.loads(settings.token_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        status.message = f"Token file unreadable: {exc}"
        return status
    if not isinstance(info, dict):
        status.message = "Token file unreadable: not a JSON object"
        return status
    status.scopes = list(info.get("scopes") or [])
    status.scopes_valid = set(status.scopes) == set(DRIVE_SCOPES) if status.scopes else None
    status.refreshable = bool(info.get("refresh_token"))
    try:
        from google.oauth2.credentials import Credentials

        creds = Credentials.from_authorized_user_info(info, scopes=list(DRIVE_SCOPES))
        status.expired = bool(creds.expired)
        status.authenticated = bool(creds.valid or (creds.expired and creds.refresh_token))
        status.message = (
            "Authenticated (read/write)."
            if creds.valid
            else "Access token expired; it will be refreshed automatically."
            if status.authenticated
            else "Token invalid. Run 'pdfmd auth login'."
        )
    except (ValueError, KeyError) as exc:
        status.message = f"Token invalid: {exc}"
    if status.scopes_valid is False:
        status.authenticated = False
        status.message = (
            "Token has unexpected scopes and will be rejected. Run 'pdfmd auth logout' then login."
        )
    return status
