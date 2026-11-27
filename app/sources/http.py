"""A polite HTTP client: rate limit per host, retries, and a gzip disk cache with ETags."""
from __future__ import annotations

import gzip
import hashlib
import json
import logging
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx

log = logging.getLogger(__name__)
RETRY_STATUS = {429, 500, 502, 503, 504}


class FetchError(Exception):
    """Carries only host and status, so API keys in URLs never reach logs or the UI."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class CachedClient:
    def __init__(self, cache_dir: Path, cfg: dict[str, Any], force: bool = False) -> None:
        self.cache_dir = cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.ttl = float(cfg.get("cache_ttl_hours", 1)) * 3600
        self.min_interval = float(cfg.get("min_seconds_between_requests", 0.5))
        self.retries = int(cfg.get("retries", 3))
        self.force = force
        self._client = httpx.Client(
            timeout=float(cfg.get("timeout_seconds", 45)),
            headers={"User-Agent": cfg.get("user_agent", "Apply10-job-tracker/0.1")},
            follow_redirects=True,
        )
        self._lock = threading.Lock()
        self._next_slot: dict[str, float] = {}
        self.stats = {"network": 0, "not_modified": 0, "cache_hits": 0}

    def close(self) -> None:
        self._client.close()

    def _wait_turn(self, host: str) -> None:
        with self._lock:
            now = time.monotonic()
            slot = max(now, self._next_slot.get(host, 0.0))
            self._next_slot[host] = slot + self.min_interval
        if slot > now:
            time.sleep(slot - now)

    def _count(self, key: str) -> None:
        with self._lock:
            self.stats[key] += 1

    def _cache_path(self, url: str) -> Path:
        return self.cache_dir / f"{hashlib.sha256(url.encode()).hexdigest()[:32]}.json.gz"

    @staticmethod
    def _read_cache(path: Path) -> dict[str, Any] | None:
        try:
            with gzip.open(path, "rt", encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, ValueError, EOFError):
            return None

    @staticmethod
    def _write_cache(path: Path, entry: dict[str, Any]) -> None:
        temp = path.with_suffix(f".{threading.get_ident()}.tmp")
        with gzip.open(temp, "wt", encoding="utf-8", compresslevel=5) as fh:
            json.dump(entry, fh)
        temp.replace(path)

    def get_json(self, url: str, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None) -> Any:
        full_url = f"{url}?{urlencode(params)}" if params else url
        path = self._cache_path(full_url)
        cached = self._read_cache(path)
        if cached and not self.force and time.time() - cached["fetched_at"] < self.ttl:
            self._count("cache_hits")
            return json.loads(cached["body"])

        request_headers = dict(headers or {})
        if cached and cached.get("etag"):
            request_headers["If-None-Match"] = cached["etag"]
        host = urlsplit(url).netloc

        for attempt in range(self.retries):
            self._wait_turn(host)
            try:
                response = self._client.get(full_url, headers=request_headers)
            except httpx.HTTPError as exc:
                failure = f"{host}: {type(exc).__name__}"
            else:
                if response.status_code == 304 and cached:
                    self._count("not_modified")
                    cached["fetched_at"] = time.time()
                    self._write_cache(path, cached)
                    return json.loads(cached["body"])
                if response.status_code < 400:
                    self._count("network")
                    try:
                        data = response.json()
                    except ValueError as exc:
                        raise FetchError(f"{host}: response was not JSON") from exc
                    self._write_cache(
                        path, {"fetched_at": time.time(), "etag": response.headers.get("etag"), "body": response.text}
                    )
                    return data
                failure = f"{host}: HTTP {response.status_code}"
                if response.status_code not in RETRY_STATUS:
                    raise FetchError(failure, response.status_code)
                retry_after = response.headers.get("retry-after", "")
                if retry_after.isdigit():
                    time.sleep(min(int(retry_after), 30))
            if attempt < self.retries - 1:
                time.sleep(2**attempt)
        raise FetchError(failure)
