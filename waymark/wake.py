"""Starting a scheduled worker early, when someone is waiting on it.

In production the worker is a Cloud Run job that runs every few hours, so the
database can sleep between passes. Account emails and user-requested checks
cannot wait that long, so the API asks Cloud Run for an execution right after
queuing them. The worker still does the work and sends the email; the API only
starts it.
"""
import logging
import threading
import time
import httpx

logger = logging.getLogger(__name__)

TOKEN_URL = "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"
# A worker started with --burst keeps making passes for BURST_SECONDS, one
# every PASS_SECONDS, so its last pass begins at least BURST_SECONDS after the
# wake that started it. A later request inside DEBOUNCE_SECONDS is therefore
# picked up by that run instead of starting a second one, which keeps
# overlapping executions rare; the margin covers the job's startup time.
BURST_SECONDS = 60
PASS_SECONDS = 10
DEBOUNCE_SECONDS = 40

_lock = threading.Lock()
_last_wake = None


def wake_worker(job):
    """Start one execution of `job` (projects/…/locations/…/jobs/…) unless one
    was started moments ago. Runs after the response, so it never delays it."""
    global _last_wake
    with _lock:
        started = time.monotonic()
        if _last_wake is not None and started - _last_wake < DEBOUNCE_SECONDS:
            return False
        _last_wake = started
    try:
        # The metadata server answers only inside Google Cloud, with a token
        # for the service's own account.
        token = httpx.get(TOKEN_URL, headers={"Metadata-Flavor": "Google"}, timeout=5).raise_for_status().json()["access_token"]
        httpx.post(f"https://run.googleapis.com/v2/{job}:run", headers={"Authorization": f"Bearer {token}"}, json={}, timeout=10).raise_for_status()
    except Exception as exc:
        with _lock:
            _last_wake = None
        # Only the type is logged, since a response body could carry the
        # token. The work stays queued for the next scheduled pass.
        logger.warning("Could not start the worker job (%s); queued work waits for its next scheduled pass", type(exc).__name__)
        return False
    return True
