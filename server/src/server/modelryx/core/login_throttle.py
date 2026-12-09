"""Sign-in throttling that stops password guessing without letting anyone lock users out.

Three limits apply to ``POST /api/v1/auth/login``, all counted in the ``login_attempts`` table
so that every API process shares them:

* **Per client address**: too many failed sign-ins from one address within the window gets
  that address HTTP 429 for every account.
* **Per account and address**: too many failures for one username from one address gets that
  pair HTTP 429. Other addresses, including the real user's, are unaffected.
* **Account lock**: too many failures for one account from anywhere locks it, but only for
  addresses that have not signed in to that account successfully within
  ``login_known_client_days``. The owner's usual workstation keeps working while an attacker
  is locked out.

Throttled requests are refused before the password is checked, so they cost no hashing time
and reveal nothing about the password. Limits are keyed on the submitted username, so a 429
does not reveal whether an account exists.
"""

from __future__ import annotations

import ipaddress
import math
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import delete, exists, select
from sqlalchemy.orm import Session
from starlette.requests import Request

from modelryx.core.config import Settings
from modelryx.models import LoginAttempt, User

# How long failures are kept after they stop counting towards any limit.
_FAILURE_RETENTION = timedelta(days=1)


def client_address(request: Request, settings: Settings) -> str:
    """Return the address of the client that sent ``request``.

    ``X-Forwarded-For`` is used only when the TCP peer is a configured trusted proxy. The
    header is read right to left and the first address that is not itself a trusted proxy is
    the client, so a client cannot spoof its address by sending the header itself.
    """
    peer = request.client.host if request.client else ""
    networks = _trusted_networks(settings)
    if not networks or not _in_networks(peer, networks):
        return peer or "unknown"
    forwarded = [
        part.strip()
        for header in request.headers.getlist("x-forwarded-for")
        for part in header.split(",")
        if part.strip()
    ]
    for candidate in reversed(forwarded):
        if _parse_ip(candidate) is None:
            break
        if not _in_networks(candidate, networks):
            return candidate
    return peer or "unknown"


@dataclass(frozen=True)
class Throttled:
    retry_after_seconds: int


def check_throttle(
    db: Session, settings: Settings, *, username: str, client_ip: str, now: datetime
) -> Throttled | None:
    """Return a refusal if this address, or this username from this address, is throttled."""
    window_start = now - timedelta(minutes=settings.login_window_minutes)
    failures = (
        select(LoginAttempt.attempted_at)
        .where(
            LoginAttempt.client_ip == client_ip,
            LoginAttempt.succeeded.is_(False),
            LoginAttempt.attempted_at > window_start,
        )
        .order_by(LoginAttempt.attempted_at.desc())
    )
    for statement, limit in (
        (failures, settings.login_max_failures_per_ip),
        (
            failures.where(LoginAttempt.username == username),
            settings.login_max_failures_per_account_and_ip,
        ),
    ):
        # The limit-th most recent failure decides when the client may try again.
        oldest_counted = db.scalar(statement.offset(limit - 1).limit(1))
        if oldest_counted is not None:
            reopens = oldest_counted + timedelta(minutes=settings.login_window_minutes)
            return Throttled(max(1, math.ceil((reopens - now).total_seconds())))
    return None


def is_known_client(
    db: Session, settings: Settings, *, user: User, client_ip: str, now: datetime
) -> bool:
    """True if ``client_ip`` signed in to ``user`` successfully within the known-client period."""
    if settings.login_known_client_days <= 0 or user.id is None:
        return False
    since = now - timedelta(days=settings.login_known_client_days)
    return bool(
        db.scalar(
            select(
                exists().where(
                    LoginAttempt.user_id == user.id,
                    LoginAttempt.client_ip == client_ip,
                    LoginAttempt.succeeded.is_(True),
                    LoginAttempt.attempted_at > since,
                )
            )
        )
    )


def record_attempt(
    db: Session,
    settings: Settings,
    *,
    username: str,
    client_ip: str,
    user: User | None,
    succeeded: bool,
    now: datetime,
) -> None:
    """Record one checked password and prune attempts that no longer affect any limit."""
    db.add(
        LoginAttempt(
            attempted_at=now,
            client_ip=client_ip[:64],
            username=username[:255],
            user_id=user.id if user is not None else None,
            succeeded=succeeded,
        )
    )
    failure_cutoff = now - max(_FAILURE_RETENTION, timedelta(minutes=settings.login_window_minutes))
    success_cutoff = now - timedelta(days=max(settings.login_known_client_days, 1))
    db.execute(
        delete(LoginAttempt).where(
            LoginAttempt.attempted_at < failure_cutoff, LoginAttempt.succeeded.is_(False)
        )
    )
    db.execute(
        delete(LoginAttempt).where(
            LoginAttempt.attempted_at < success_cutoff, LoginAttempt.succeeded.is_(True)
        )
    )


def _trusted_networks(
    settings: Settings,
) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    return [ipaddress.ip_network(value, strict=False) for value in settings.trusted_proxies]


def _parse_ip(value: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(value)
    except ValueError:
        return None


def _in_networks(value: str, networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network]) -> bool:
    address = _parse_ip(value)
    return address is not None and any(address in network for network in networks)
