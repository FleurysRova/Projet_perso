"""Container healthcheck: `python -m app.healthcheck api|worker`.

Standard library only, so it works in the slim image without curl.
"""

import sys
import time
import urllib.request

from app.worker import HEARTBEAT_FILE, HEARTBEAT_TTL_S

API_READY_URL = "http://127.0.0.1:8000/api/health/ready"


def check_api() -> bool:
    try:
        with urllib.request.urlopen(API_READY_URL, timeout=4) as resp:  # fixed local URL
            return bool(resp.status == 200)
    except OSError:
        return False


def check_worker() -> bool:
    try:
        return time.time() - HEARTBEAT_FILE.stat().st_mtime < HEARTBEAT_TTL_S
    except FileNotFoundError:
        return False


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else "api"
    ok = check_worker() if target == "worker" else check_api()
    sys.exit(0 if ok else 1)
