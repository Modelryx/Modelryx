"""Browser sign-in sessions: an HttpOnly refresh cookie plus short-lived access tokens.

The web app keeps its access token in memory only, so script injection cannot read a
long-lived credential from storage. The refresh token lives in an HttpOnly cookie scoped to
``/api/v1/auth`` and is rotated on every use. See docs/security/browser-sessions.md.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta

from fastapi import HTTPException, Request, Response, status
from sqlalchemy import delete, or_, select, update
from sqlalchemy.orm import Session

from modelryx.core.config import Settings
from modelryx.core.login_throttle import _in_networks, _trusted_networks
from modelryx.models import AuthSession, User

COOKIE_NAME = "modelryx_session"
COOKIE_PATH = "/api/v1/auth"
# Header the web app sends on session calls. A cross-origin page cannot add it without a
# CORS preflight, which only the configured web app origins pass.
CSRF_HEADER = "X-Modelryx-Session"
# A second tab that sent the previous token while the first tab rotated it still succeeds
# for this long; later replays of a rotated token revoke the session.
ROTATION_GRACE = timedelta(seconds=60)


@dataclass(frozen=True)
class RefreshResult:
    user: User
    # The new refresh token to set, or None when the grace path reused the current cookie.
    token: str | None
    session: AuthSession


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def require_session_request(request: Request, settings: Settings) -> None:
    """Reject cookie-session calls that a browser could send from another site.

    The custom header forces a CORS preflight, and an ``Origin`` header, when present, must
    be one of the configured web app origins or the API's own origin.
    """
    if request.headers.get(CSRF_HEADER) != "1":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Session requests must send the {CSRF_HEADER} header",
        )
    origin = request.headers.get("origin")
    if origin is None:
        return
    # Behind a trusted HTTPS proxy, the API itself sees plain HTTP.
    scheme = "https" if _request_is_https(request, settings) else request.url.scheme
    own_origin = f"{scheme}://{request.url.netloc}"
    allowed = {value.rstrip("/") for value in settings.cors_origins} | {own_origin}
    if origin.rstrip("/") not in allowed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This web app origin is not allowed to use sign-in sessions",
        )


def _request_is_https(request: Request, settings: Settings) -> bool:
    if request.url.scheme == "https":
        return True
    peer = request.client.host if request.client else ""
    networks = _trusted_networks(settings)
    if networks and _in_networks(peer, networks):
        forwarded = request.headers.get("x-forwarded-proto", "")
        return forwarded.split(",")[0].strip().lower() == "https"
    return False


def cookie_secure(request: Request, settings: Settings) -> bool:
    if settings.session_cookie_secure is not None:
        return settings.session_cookie_secure
    return settings.session_cookie_samesite == "none" or _request_is_https(request, settings)


def set_session_cookie(
    response: Response,
    request: Request,
    settings: Settings,
    token: str,
    expires_at: datetime,
    now: datetime,
) -> None:
    response.set_cookie(
        COOKIE_NAME,
        token,
        max_age=max(1, int((expires_at - now).total_seconds())),
        path=COOKIE_PATH,
        httponly=True,
        secure=cookie_secure(request, settings),
        samesite=settings.session_cookie_samesite,
    )


def clear_session_cookie(response: Response, request: Request, settings: Settings) -> None:
    response.delete_cookie(
        COOKIE_NAME,
        path=COOKIE_PATH,
        httponly=True,
        secure=cookie_secure(request, settings),
        samesite=settings.session_cookie_samesite,
    )


def create_session(
    db: Session, settings: Settings, *, user: User, client_ip: str, now: datetime
) -> tuple[AuthSession, str]:
    # Sessions past their absolute expiry are no longer useful; drop this user's on sign-in.
    db.execute(
        delete(AuthSession).where(AuthSession.user_id == user.id, AuthSession.expires_at <= now)
    )
    token = secrets.token_urlsafe(32)
    record = AuthSession(
        user_id=user.id,
        token_hash=hash_token(token),
        auth_version=user.auth_version or 0,
        created_at=now,
        last_used_at=now,
        expires_at=now + timedelta(days=settings.session_max_days),
        client_ip=client_ip[:64],
    )
    db.add(record)
    return record, token


def session_expiry(record: AuthSession, settings: Settings) -> datetime:
    """When the cookie should expire: at the idle timeout or the absolute limit."""
    return min(
        record.expires_at, record.last_used_at + timedelta(hours=settings.session_idle_hours)
    )


def _is_expired(record: AuthSession, settings: Settings, now: datetime) -> bool:
    return (
        record.revoked_at is not None
        or record.expires_at <= now
        or record.last_used_at + timedelta(hours=settings.session_idle_hours) <= now
    )


def refresh_session(
    db: Session, settings: Settings, *, token: str | None, now: datetime
) -> RefreshResult | None:
    """Validate and rotate a refresh token. Returns None when it cannot be used.

    The caller commits. A replay of an already-rotated token outside the grace period
    revokes the whole session, because the cookie may have been copied.
    """
    if not token:
        return None
    digest = hash_token(token)
    record = db.scalar(
        select(AuthSession)
        .where(or_(AuthSession.token_hash == digest, AuthSession.previous_token_hash == digest))
        .with_for_update(of=AuthSession)
    )
    if record is None or _is_expired(record, settings, now):
        return None
    user = record.user
    if user is None or not user.is_active or (user.auth_version or 0) != record.auth_version:
        record.revoked_at = now
        return None
    if record.token_hash != digest:
        if record.rotated_at is not None and now - record.rotated_at <= ROTATION_GRACE:
            record.last_used_at = now
            return RefreshResult(user=user, token=None, session=record)
        record.revoked_at = now
        return None
    new_token = secrets.token_urlsafe(32)
    record.previous_token_hash = digest
    record.token_hash = hash_token(new_token)
    record.rotated_at = now
    record.last_used_at = now
    return RefreshResult(user=user, token=new_token, session=record)


def revoke_session(db: Session, *, token: str | None, now: datetime) -> None:
    if not token:
        return
    digest = hash_token(token)
    db.execute(
        update(AuthSession)
        .where(
            or_(AuthSession.token_hash == digest, AuthSession.previous_token_hash == digest),
            AuthSession.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )
