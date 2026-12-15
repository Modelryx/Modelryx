import logging
import secrets
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from modelryx.core.audit import record_audit
from modelryx.core.auth import Principal, create_access_token, hash_password, verify_password
from modelryx.core.config import Settings, get_settings
from modelryx.core.db import get_db
from modelryx.core.login_throttle import (
    check_throttle,
    client_address,
    is_known_client,
    record_attempt,
)
from modelryx.core.roles import ensure_system_group, legacy_role, roles_for_user
from modelryx.core.sessions import (
    COOKIE_NAME,
    clear_session_cookie,
    create_session,
    refresh_session,
    require_session_request,
    revoke_session,
    session_expiry,
    set_session_cookie,
)
from modelryx.models import GroupMember, User

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/auth", tags=["authentication"])
Db = Annotated[Session, Depends(get_db)]
Config = Annotated[Settings, Depends(get_settings)]
DUMMY_PASSWORD_HASH = hash_password("modelryx-invalid-password-sentinel")


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=255)
    password: str = Field(min_length=1, max_length=1024)
    # True for the web app: start a browser session (HttpOnly refresh cookie) and return a
    # short-lived access token. Scripts leave it false and get a plain bearer token.
    session: bool = False


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    display_name: str
    role: str  # Deprecated display label for the retiring front-end UI; never authorize on it.
    roles: list[str]
    permissions: list[str]


@router.post(
    "/login",
    response_model=LoginResponse,
    responses={429: {"description": "Too many failed sign-ins from this client"}},
)
def login(
    payload: LoginRequest, request: Request, response: Response, db: Db, settings: Config
) -> LoginResponse:
    if payload.session:
        require_session_request(request, settings)
    username = payload.username.strip()
    now = datetime.now(UTC)
    client_ip = client_address(request, settings)
    throttled = check_throttle(db, settings, username=username, client_ip=client_ip, now=now)
    if throttled is not None:
        logger.warning("Sign-in throttled for client %s", client_ip)
        minutes = max(1, -(-throttled.retry_after_seconds // 60))
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=(
                "Too many failed sign-in attempts. "
                f"Try again in {minutes} minute{'s' if minutes != 1 else ''}."
            ),
            headers={"Retry-After": str(throttled.retry_after_seconds)},
        )
    user = db.scalar(select(User).where(User.external_subject == username).with_for_update())
    is_bootstrap = secrets_match_bootstrap(payload, username, settings)
    if is_bootstrap and (user is None or user.password_hash is None):
        if user is None:
            user = User(
                external_subject=username,
                display_name=settings.bootstrap_admin_display_name,
                password_hash=hash_password(payload.password),
                password_changed_at=datetime.now(UTC),
            )
            db.add(user)
            db.flush()
            group = ensure_system_group(db, user.id)
            user.memberships.append(
                GroupMember(
                    group_id=group.id, role="administrator", is_default=True, group=group
                )
            )
        else:
            user.password_hash = hash_password(payload.password)
            user.password_changed_at = datetime.now(UTC)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            user = db.scalar(select(User).where(User.external_subject == username))
    password_valid = verify_password(
        payload.password,
        user.password_hash if user is not None else DUMMY_PASSWORD_HASH,
    )
    account_locked = user is not None and user.locked_until is not None and user.locked_until > now
    # A lock stops unknown clients only: an address that signed in to this account recently
    # keeps working, so failed guesses from elsewhere cannot lock the owner out.
    locked = account_locked and not is_known_client(
        db, settings, user=user, client_ip=client_ip, now=now
    )
    if user is not None and user.is_active and not account_locked and not password_valid:
        if user.locked_until is not None:
            user.locked_until = None
            user.failed_login_attempts = 0
        user.failed_login_attempts = (user.failed_login_attempts or 0) + 1
        if user.failed_login_attempts >= settings.login_account_lock_failures:
            user.locked_until = now + timedelta(minutes=settings.login_lockout_minutes)
            record_audit(
                db,
                actor_id=user.id,
                action="user.login_locked",
                entity_type="user",
                entity_id=user.id,
                request_id=request.state.request_id,
                details={
                    "locked_until": user.locked_until.isoformat(),
                    "client_ip": client_ip,
                },
            )
    if user is None or user.is_active is False or locked or not password_valid:
        record_attempt(
            db,
            settings,
            username=username,
            client_ip=client_ip,
            user=user,
            succeeded=False,
            now=now,
        )
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    roles = tuple(sorted(roles_for_user(user)))
    if not account_locked:
        # A known client signing in during a lock leaves the lock in place for everyone else.
        user.failed_login_attempts = 0
        user.locked_until = None
    user.last_login_at = now
    record_attempt(
        db,
        settings,
        username=username,
        client_ip=client_ip,
        user=user,
        succeeded=True,
        now=now,
    )
    expiry_minutes = settings.jwt_expiry_minutes
    if payload.session:
        record, token = create_session(db, settings, user=user, client_ip=client_ip, now=now)
        set_session_cookie(
            response, request, settings, token, session_expiry(record, settings), now
        )
        expiry_minutes = settings.session_access_token_minutes
    db.commit()
    return _token_response(user, roles, settings, expiry_minutes)


@router.post(
    "/refresh",
    response_model=LoginResponse,
    responses={401: {"description": "No valid browser session"}},
)
def refresh(
    request: Request, response: Response, db: Db, settings: Config
) -> LoginResponse | JSONResponse:
    """Issue a new short-lived access token from the browser session cookie."""
    require_session_request(request, settings)
    now = datetime.now(UTC)
    result = refresh_session(db, settings, token=request.cookies.get(COOKIE_NAME), now=now)
    db.commit()
    if result is None:
        ended = JSONResponse(
            status_code=status.HTTP_401_UNAUTHORIZED,
            content={"detail": "Your session has ended. Sign in again."},
        )
        clear_session_cookie(ended, request, settings)
        return ended
    if result.token is not None:
        set_session_cookie(
            response,
            request,
            settings,
            result.token,
            session_expiry(result.session, settings),
            now,
        )
    roles = tuple(sorted(roles_for_user(result.user)))
    return _token_response(result.user, roles, settings, settings.session_access_token_minutes)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(request: Request, response: Response, db: Db, settings: Config) -> Response:
    """End the browser session and clear its cookie. Access tokens expire on their own."""
    require_session_request(request, settings)
    revoke_session(db, token=request.cookies.get(COOKIE_NAME), now=datetime.now(UTC))
    db.commit()
    response.status_code = status.HTTP_204_NO_CONTENT
    clear_session_cookie(response, request, settings)
    return response


def _token_response(
    user: User, roles: tuple[str, ...], settings: Settings, expiry_minutes: int
) -> LoginResponse:
    principal = Principal(
        subject=user.external_subject,
        display_name=user.display_name,
        roles=roles,
        auth_version=user.auth_version or 0,
    )
    return LoginResponse(
        access_token=create_access_token(principal, settings, expiry_minutes=expiry_minutes),
        expires_in=expiry_minutes * 60,
        display_name=user.display_name,
        role=legacy_role(roles),
        roles=list(roles),
        permissions=sorted(principal.permissions),
    )


def secrets_match_bootstrap(payload: LoginRequest, username: str, settings: Settings) -> bool:
    return secrets.compare_digest(
        username.encode("utf-8"), settings.bootstrap_admin_username.encode("utf-8")
    ) and secrets.compare_digest(
        payload.password.encode("utf-8"), settings.bootstrap_admin_password.encode("utf-8")
    )
