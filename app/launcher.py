"""Desktop-shortcut launch: reuse a running copy, otherwise start and open the browser when ready."""
from __future__ import annotations

import json
import logging
import threading
import time
import urllib.error
import urllib.request
import webbrowser

log = logging.getLogger(__name__)

RUNNING, OTHER, FREE = "apply10", "other", "free"


def url_for(port: int) -> str:
    return f"http://127.0.0.1:{port}/"


def probe(port: int) -> str:
    """Whether Apply10, something else, or nothing is answering on the port."""
    try:
        with urllib.request.urlopen(f"{url_for(port)}health", timeout=1) as response:
            body = json.loads(response.read().decode("utf-8") or "{}")
            return RUNNING if body.get("app") == "apply10" else OTHER
    except urllib.error.HTTPError:
        return OTHER  # Something answered, but it isn't Apply10.
    except (urllib.error.URLError, OSError, ValueError):
        return FREE


def open_when_ready(port: int, timeout: float = 60) -> threading.Thread:
    """Open the browser once the server answers, so the first page doesn't fail to load."""

    def wait_and_open() -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if probe(port) == RUNNING:
                webbrowser.open(url_for(port))
                return
            time.sleep(0.3)
        log.warning("The server didn't start within %.0f seconds", timeout)

    thread = threading.Thread(target=wait_and_open, daemon=True)
    thread.start()
    return thread
