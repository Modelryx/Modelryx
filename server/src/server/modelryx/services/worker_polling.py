"""Read the status of a job on a CAD or STEP worker through short network failures."""

import logging
from collections.abc import Callable

import httpx

logger = logging.getLogger("modelryx.worker")

# With the waits between them, a worker may be unreachable for about 30 seconds.
STATUS_FAILURE_LIMIT = 6
MAX_WAIT_SECONDS = 15


def _is_transient(error: Exception) -> bool:
    if isinstance(error, httpx.HTTPStatusError):
        return error.response.status_code in {408, 425, 429} or error.response.status_code >= 500
    # A ValueError is an answer that is not JSON, such as the error page of a proxy.
    return isinstance(error, (httpx.TransportError, ValueError))


def read_job_status(
    client: httpx.Client,
    url: str,
    *,
    headers: dict[str, str],
    wait: Callable[[float], None],
) -> dict:
    """The job record of the worker. Raises the last error when the worker stays unreachable.

    ``wait`` sleeps for the given seconds. It must also check for a cancellation and the time
    limit of the job, and raise to stop.
    """
    failures = 0
    while True:
        try:
            response = client.get(url, headers=headers)
            response.raise_for_status()
            record = response.json()
            if not isinstance(record, dict):
                raise ValueError("The worker returned an invalid job status")
            return record
        except (httpx.HTTPError, ValueError) as error:
            failures += 1
            if not _is_transient(error) or failures >= STATUS_FAILURE_LIMIT:
                raise
            logger.warning(
                "worker_status_request_failed attempt=%s error=%s", failures, type(error).__name__
            )
        wait(min(MAX_WAIT_SECONDS, 2 ** (failures - 1)))
