"""Per-worker credentials for server-to-worker calls and worker heartbeats.

Each direction and each worker can have its own key:

* ``step_worker_key`` is what the server presents to the STEP worker.
* ``cad_worker_keys`` maps a CAD worker origin (``scheme://host:port``) to the key the server
  presents to that worker. A key is only ever sent to the origin it is configured for.
* ``worker_heartbeat_keys`` (plus ``step_heartbeat_key``) maps a worker type to the keys that
  may report heartbeats for that type, so one worker host cannot report for another type.

``internal_worker_key`` is the legacy shared key. While it is set it remains the fallback for
workers with no dedicated key and is still accepted on heartbeats, so existing single-key
installs keep working. Removing it completes the move to per-worker credentials.

The resolution rules live in ``modelryx.core.config`` so production validation can use them
without importing the rest of the application.
"""

from __future__ import annotations

import hmac

from modelryx.core.config import (
    Settings,
    resolve_heartbeat_keys,
    resolve_worker_key,
    worker_origin,
)

__all__ = [
    "WORKER_KEY_HEADER",
    "heartbeat_key_matches",
    "outbound_worker_headers",
    "outbound_worker_key",
    "worker_origin",
]

WORKER_KEY_HEADER = "X-Modelryx-Worker-Key"


def outbound_worker_key(settings: Settings, url: str | None) -> str | None:
    """Return the key the server presents to the worker at ``url``, if any."""
    return resolve_worker_key(settings, url)


def outbound_worker_headers(settings: Settings, url: str | None) -> dict[str, str]:
    """Authentication headers for a call to the worker at ``url``.

    Raises ``RuntimeError`` when no key is configured for that worker.
    """
    key = outbound_worker_key(settings, url)
    if not key:
        raise RuntimeError(
            "No worker key is configured for this worker. Set its key in "
            "MODELRYX_CAD_WORKER_KEYS (or MODELRYX_STEP_WORKER_KEY for the STEP worker)."
        )
    return {WORKER_KEY_HEADER: key}


def heartbeat_key_matches(settings: Settings, worker_type: str, supplied: str | None) -> bool:
    if not supplied:
        return False
    supplied_bytes = supplied.encode()
    matched = False
    # Compare against every candidate so timing does not reveal which one matched.
    for key in resolve_heartbeat_keys(settings, worker_type):
        matched |= hmac.compare_digest(key.encode(), supplied_bytes)
    return matched
