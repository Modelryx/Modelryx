"""What a CAD or STEP worker says when it refuses a request or is not ready.

Workers name the reason differently: ``error``, ``detail`` or ``reason``, also inside ``license``.
"""

from typing import Any

import httpx

MAX_REASON = 1000
# The request never reached the worker, or its answer says that it can be sent again later.
UNREACHABLE_ERRORS = (httpx.NetworkError, httpx.TimeoutException, httpx.RemoteProtocolError)
TEMPORARY_STATUSES = {408, 425, 429}


class ExternalWorkerJobFailed(RuntimeError):
    """An external CAD worker ended the job as Failed and said whether a retry can help (IV-05)."""

    def __init__(self, message: str, code: str | None = None, retryable: bool | None = None):
        super().__init__(message)
        self.code = code
        self.retryable = retryable


def _text(value: Any) -> str:
    return " ".join(value.split())[:MAX_REASON] if isinstance(value, str) else ""


def _body(response: httpx.Response) -> dict[str, Any]:
    try:
        body = response.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def worker_reason(response: httpx.Response) -> str:
    """The reason in the answer of a worker, or an empty text."""
    body = _body(response)
    for source in (body, body.get("error"), body.get("license")):
        if isinstance(source, dict):
            for key in ("message", "detail", "reason", "error"):
                if text := _text(source.get(key)):
                    return text
    return ""


def _worker_code(response: httpx.Response) -> str | None:
    body = _body(response)
    nested = body.get("error")
    for source in (body, nested if isinstance(nested, dict) else {}):
        code = source.get("code")
        if isinstance(code, str) and 0 < len(code) <= 100:
            return code
    return None


def raise_for_worker_status(response: httpx.Response, worker: str) -> None:
    """Like ``raise_for_status``, with the reason that the worker gives.

    A refused request is refused again when it is sent again, so it is not retried.
    """
    if response.is_success:
        return
    status = response.status_code
    reason = worker_reason(response)
    suffix = f": {reason}" if reason else ""
    if status in {401, 403}:
        raise ExternalWorkerJobFailed(
            f"The {worker} worker did not accept the worker key (HTTP {status}){suffix}",
            "WORKER_AUTHENTICATION",
            False,
        )
    if 400 <= status < 500 and status not in TEMPORARY_STATUSES:
        raise ExternalWorkerJobFailed(
            f"The {worker} worker refused the request (HTTP {status}){suffix}",
            _worker_code(response) or ("SOURCE_TOO_LARGE" if status == 413 else None),
            False,
        )
    raise httpx.HTTPStatusError(
        f"The {worker} worker answered HTTP {status}{suffix}",
        request=response.request,
        response=response,
    )
