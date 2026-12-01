"""The source interface. Add a job source by subclassing Source and registering it."""
from __future__ import annotations

import html
import logging
import re
from abc import ABC, abstractmethod
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Any, Callable

from app.config import Settings
from app.scoring.location import has_us_remote
from app.sources.http import CachedClient

log = logging.getLogger(__name__)


@dataclass
class RawJob:
    source: str
    source_id: str
    title: str
    company: str
    url: str
    location: str | None = None
    work_mode: str | None = None  # remote, hybrid or onsite when the source says so.
    date_posted: date | None = None
    salary_min: float | None = None
    salary_max: float | None = None
    description: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)  # terms, degrees, level_hint, country
    scope: str = ""  # Filled in by the runner.


class PartialJobs(list):
    """Returned by a board that stopped before the end of its listings. Its jobs are kept,
    but jobs missing from it aren't marked closed."""


@dataclass
class Board:
    """One fetchable unit. Closed-job detection works per board, so one failure stays contained."""

    scope: str
    fetch: Callable[[], list[RawJob]]


@dataclass
class BoardResult:
    scope: str
    jobs: list[RawJob] = field(default_factory=list)
    error: str | None = None
    partial: bool = False


class Source(ABC):
    name: str = ""

    def skip_reason(self, settings: Settings) -> str | None:
        """Return why this source can't run, such as a missing API key."""
        return None

    @abstractmethod
    def boards(self, client: CachedClient, settings: Settings) -> list[Board]:
        """List the boards to fetch. Each one returns active listings only."""


def run_sources(
    sources: list[Source],
    client: CachedClient,
    settings: Settings,
    on_progress: Callable[[int, int], None] | None = None,
) -> tuple[list[BoardResult], list[str]]:
    """Fetch every board. A failure is recorded on its result and never raised."""
    boards: list[Board] = []
    notes: list[str] = []
    for source in sources:
        reason = source.skip_reason(settings)
        if reason:
            log.info("Skipping %s: %s", source.name, reason)
            notes.append(f"{source.name} skipped: {reason}")
            continue
        try:
            boards.extend(source.boards(client, settings))
        except Exception as exc:  # A bad source must not stop the others.
            log.exception("Source %s failed to list boards", source.name)
            notes.append(f"{source.name} failed: {exc}")

    def run(board: Board) -> BoardResult:
        try:
            jobs = board.fetch()
        except Exception as exc:
            log.warning("%s failed: %s", board.scope, exc)
            return BoardResult(board.scope, error=str(exc))
        for job in jobs:
            job.scope = board.scope
        return BoardResult(board.scope, list(jobs), partial=isinstance(jobs, PartialJobs))

    results: list[BoardResult] = []
    with ThreadPoolExecutor(max_workers=int(settings.fetch.get("workers", 6))) as pool:
        futures = [pool.submit(run, board) for board in boards]
        for future in as_completed(futures):
            results.append(future.result())
            if on_progress:
                on_progress(len(results), len(boards))
    return results, notes


def clean_html(value: str | None) -> str | None:
    """Plain text from a posting's HTML. Some APIs escape their HTML, so unescape first."""
    if not value:
        return None
    text = html.unescape(value)
    text = re.sub(r"(?is)<(script|style).*?</\1>", " ", text)
    text = re.sub(r"(?i)<br\s*/?>|</(p|div|li|h[1-6]|tr)>", "\n", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    text = re.sub(r"[ \t\xa0]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n", text)
    return text.strip() or None


def parse_date(value: Any) -> date | None:
    """Accept epoch seconds, epoch milliseconds or ISO 8601."""
    if value in (None, ""):
        return None
    try:
        if isinstance(value, (int, float)):
            seconds = value / 1000 if value > 10_000_000_000 else value
            return datetime.fromtimestamp(seconds, tz=timezone.utc).date()
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).date()
    except (ValueError, OverflowError, OSError):
        return None


def normalize_work_mode(value: str | None) -> str | None:
    text = (value or "").lower().replace("-", "").replace(" ", "")
    if "remote" in text:
        return "remote"
    if "hybrid" in text:
        return "hybrid"
    if "onsite" in text or "inoffice" in text or "inperson" in text:
        return "onsite"
    return None


def infer_work_mode(explicit: str | None, location: str | None, description: str | None) -> str:
    """Prefer what the source states, then the location, then clear wording in the description."""
    if explicit in {"remote", "hybrid", "onsite"}:
        return explicit
    if "hybrid" in (location or "").lower():
        return "hybrid"
    if has_us_remote(location):  # "Remote; New York, NY" still offers remote. "Remote (Canada)" doesn't.
        return "remote"
    text = description or ""
    for match in re.finditer(r"\b(fully remote|100% remote|remote[- ]first|(this|a) (is a )?remote (position|role|job))\b", text, re.I):
        if not re.search(r"\b(not|isn't|non)\b[^.]{0,15}$", text[max(0, match.start() - 25):match.start()], re.I):
            return "remote"
    if re.search(r"\bhybrid\b(?! (cloud|infrastructure|model|search|approach))", text, re.I):
        return "hybrid"
    if re.search(r"\b(on[- ]?site|in[- ]office|in[- ]person)\b", text, re.I):
        return "onsite"
    return "unknown"
