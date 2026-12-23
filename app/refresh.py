"""Fetch, filter, dedupe, merge and rescore. This never deletes a job or application."""
from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload, sessionmaker

from app.config import ROOT, Settings
from app.dedupe import dedupe_key, url_key
from app.enrich import Target, fetch_details, make_target
from app.filters import filter_reason
from app.models import STATUS_CLOSED, STATUS_DISMISSED, STATUS_OPEN, Job, JobLink, RefreshRun, utcnow
from app.scoring.engine import score_job
from app.scoring.salary import parse_salary
from app.sources.base import BoardResult, RawJob, Source, infer_work_mode, run_sources
from app.sources.http import CachedClient

log = logging.getLogger(__name__)

# Lower wins when two sources disagree. ATS boards are the employer's own data.
SOURCE_RANK = {"greenhouse": 0, "lever": 0, "ashby": 0, "workday": 0, "usajobs": 1, "adzuna": 2, "simplify": 3}
_MERGE_FIELDS = ("title", "company", "url", "location", "work_mode", "date_posted", "salary_min", "salary_max", "description")


MAX_DROPPED_EXAMPLES = 40  # Per reason, so the Filtered out page stays small.


def reason_group(reason: str) -> str:
    """'Requires 3+ years' and 'Requires 5+ years' count as one reason."""
    text = re.sub(r"\s*\([^)]*\)", "", reason)
    return re.sub(r"\d+", "N", text).strip()


def _rank(source: str) -> int:
    return SOURCE_RANK.get(source, 1)


@dataclass
class _Group:
    raws: list[RawJob] = field(default_factory=list)

    def merged(self) -> dict[str, Any]:
        """Combine listings of one job. The first non-empty value in rank order wins."""
        ordered = sorted(self.raws, key=lambda r: _rank(r.source))
        values: dict[str, Any] = {"meta": {}, "source": ordered[0].source, "source_id": ordered[0].source_id}
        for raw in ordered:
            for name in _MERGE_FIELDS:
                if values.get(name) in (None, "") and getattr(raw, name) not in (None, ""):
                    values[name] = getattr(raw, name)
            for key, value in raw.meta.items():
                values["meta"].setdefault(key, value)
        return values


def _group_listings(raws: list[RawJob]) -> list[_Group]:
    groups: list[_Group] = []
    index: dict[str, _Group] = {}
    for raw in raws:
        if (raw.location or "").strip().lower() in {"n/a", "na", "none", "tbd", "-"}:
            raw.location = None
    for raw in sorted(raws, key=lambda r: _rank(r.source)):
        keys = [f"u:{url_key(raw.url)}", f"d:{dedupe_key(raw.company, raw.title, raw.location)}"]
        group = next((index[k] for k in keys if k in index), None)
        if group is None:
            group = _Group()
            groups.append(group)
        group.raws.append(raw)
        for key in keys:
            index.setdefault(key, group)
    return groups


def ingest(session: Session, results: list[BoardResult], settings: Settings) -> dict[str, int]:
    """Apply fetched listings to the database. Only boards that succeeded can close a job."""
    jobs = session.scalars(select(Job).options(selectinload(Job.links))).all()
    by_url = {job.url_key: job for job in jobs}
    by_dedupe = {job.dedupe_key: job for job in jobs}
    links = {(link.source, link.source_id): link for job in jobs for link in job.links}

    now = utcnow()
    # A partial fetch adds jobs but can't close any, since a missing job may just be past the last page.
    good_scopes = {r.scope for r in results if r.error is None and not r.partial}
    raws = [raw for r in results if r.error is None for raw in r.jobs]
    seen: set[tuple[str, str]] = set()
    counts = {"fetched": len(raws), "kept": 0, "new": 0, "closed": 0}
    dropped: dict[str, Any] = {"counts": {}, "examples": []}
    examples_per_reason: dict[str, int] = {}

    for group in _group_listings(raws):
        values = group.merged()
        if not values.get("title") or not values.get("url"):
            continue
        job = next(
            (links[(r.source, r.source_id)].job for r in group.raws if (r.source, r.source_id) in links), None
        )
        keys = [(url_key(r.url), dedupe_key(r.company, r.title, r.location)) for r in group.raws]
        for u_key, d_key in keys:
            job = job or by_url.get(u_key) or by_dedupe.get(d_key)

        reason = filter_reason(
            title=values["title"], description=values.get("description"), location=values.get("location"),
            meta=values["meta"], cfg=settings.filters, profile=settings.profile,
        )
        if job is None:
            if reason:
                group_name = reason_group(reason)
                dropped["counts"][group_name] = dropped["counts"].get(group_name, 0) + 1
                if examples_per_reason.get(group_name, 0) < MAX_DROPPED_EXAMPLES:
                    examples_per_reason[group_name] = examples_per_reason.get(group_name, 0) + 1
                    dropped["examples"].append({
                        "title": values["title"], "company": values.get("company") or "", "url": values["url"],
                        "location": values.get("location"), "reason": reason, "group": group_name,
                    })
                continue  # Never stored, so the database holds only relevant jobs.
            job = Job(source=values["source"], source_id=values["source_id"], title=values["title"],
                      company=values["company"], url=values["url"], url_key="", dedupe_key="", first_seen=now,
                      status=STATUS_OPEN, meta={})
            session.add(job)
            counts["new"] += 1
        _apply(job, values, now)
        by_url[job.url_key] = job
        by_dedupe[job.dedupe_key] = job
        if not reason:
            counts["kept"] += 1
        for raw in group.raws:
            pair = (raw.source, raw.source_id)
            seen.add(pair)
            link = links.get(pair)
            if link is None:
                link = JobLink(job=job, source=raw.source, source_id=raw.source_id, scope=raw.scope)
                session.add(link)
                links[pair] = link
            link.job = job
            link.scope = raw.scope
            link.active = True
            link.last_seen = now

    for pair, link in links.items():
        if pair not in seen and link.scope in good_scopes:
            link.active = False

    session.flush()
    for job in session.scalars(select(Job).options(selectinload(Job.links))).all():
        if job.status == STATUS_DISMISSED or not job.links:
            continue
        status = STATUS_OPEN if any(link.active for link in job.links) else STATUS_CLOSED
        if status == STATUS_CLOSED and job.status != STATUS_CLOSED:
            counts["closed"] += 1
        job.status = status
    session.commit()
    counts["dropped"] = dropped
    return counts


def _apply(job: Job, values: dict[str, Any], now) -> None:
    """Update a job. A lower-ranked source only fills gaps, so it can't erase richer data."""
    outranks = job.url_key == "" or _rank(values["source"]) <= _rank(job.source)
    for name in _MERGE_FIELDS:
        value = values.get(name)
        if value not in (None, "") and (outranks or getattr(job, name) in (None, "", "unknown")):
            setattr(job, name, value)
    if outranks:
        job.source, job.source_id = values["source"], values["source_id"]
    job.meta = {**(job.meta or {}), **values["meta"]}
    job.last_seen = now
    job.url_key = url_key(job.url)
    job.dedupe_key = dedupe_key(job.company, job.title, job.location)
    # Work out pay and work mode only after merging, since they may come from the merged description.
    if job.salary_min is None and job.salary_max is None:
        pay = parse_salary(job.description)
        if pay:
            job.salary_min, job.salary_max = pay
    job.work_mode = infer_work_mode(job.work_mode, job.location, job.description)


def enrich_missing(
    session: Session,
    client: CachedClient,
    settings: Settings,
    on_progress: Callable[[int, int], None] | None = None,
) -> dict[str, int]:
    """Fill in eligible jobs that have no description. Each posting is saved, so it's fetched once."""
    counts = {"filled": 0, "not_found": 0, "failed": 0}
    if not settings.fetch.get("enrich", True):
        return counts
    today = date.today()
    retry_after = timedelta(days=int(settings.fetch.get("enrich_retry_days", 7)))
    jobs = session.scalars(
        select(Job).where(Job.status == STATUS_OPEN, Job.filter_reason.is_(None), Job.description.is_(None))
    ).all()

    targets: list[Target] = []
    for job in jobs:
        target = make_target(job.id, job.company, job.url)
        checked = (job.meta or {}).get("enrich_not_found")
        if target and not (checked and today - date.fromisoformat(checked) < retry_after):
            targets.append(target)
    if not targets:
        return counts

    details, counts["failed"] = fetch_details(
        targets, client, int(settings.fetch.get("workers", 6)), on_progress
    )
    now = utcnow()
    for job_id, raw in details.items():
        job = session.get(Job, job_id)
        if raw is None or not raw.description:
            job.meta = {**(job.meta or {}), "enrich_not_found": today.isoformat()}
            counts["not_found"] += 1
            continue
        values = {"source": raw.source, "source_id": raw.source_id, "meta": raw.meta}
        values.update({name: getattr(raw, name) for name in _MERGE_FIELDS})
        _apply(job, values, now)
        job.meta = {key: value for key, value in job.meta.items() if key != "enrich_not_found"}
        counts["filled"] += 1
    session.commit()
    return counts


def rescore_job(job: Job, settings: Settings) -> None:
    job.filter_reason = filter_reason(
        title=job.title, description=job.description, location=job.location, meta=job.meta or {},
        cfg=settings.filters, profile=settings.profile,
    )
    job.priority, job.scores = score_job(
        title=job.title, company=job.company, description=job.description, location=job.location,
        work_mode=job.work_mode, salary_min=job.salary_min, salary_max=job.salary_max, settings=settings,
        meta=job.meta, date_posted=job.date_posted,
    )


def rescore_all(session: Session, settings: Settings) -> int:
    """Rerun filters and scores on every stored job, so config edits take effect."""
    jobs = session.scalars(select(Job)).all()
    for job in jobs:
        rescore_job(job, settings)
    session.commit()
    return len(jobs)


def run_refresh(
    session_factory: sessionmaker[Session],
    settings: Settings,
    sources: list[Source],
    force: bool = False,
    on_progress: Callable[[str], None] | None = None,
) -> RefreshRun:
    say = on_progress or (lambda _message: None)
    client = CachedClient(ROOT / "cache", settings.fetch, force=force)
    with session_factory() as session:
        run = RefreshRun()
        session.add(run)
        session.commit()
        try:
            say("Fetching jobs...")
            results, notes = run_sources(
                sources, client, settings, lambda done, total: (done % 10 == 0 or done == total) and say(f"Fetched {done} of {total} boards...")
            )
            errors = notes + [f"{r.scope}: {r.error}" for r in results if r.error]
            say("Saving...")
            counts = ingest(session, results, settings)
            say("Fetching full postings...")
            enriched = enrich_missing(
                session, client, settings,
                lambda done, total: (done % 25 == 0 or done == total) and say(f"Fetched {done} of {total} postings..."),
            )
            log.info("Postings: %s", enriched)
            if enriched["failed"]:
                errors.append(f"Couldn't fetch {enriched['failed']} full postings. They'll be retried next refresh.")
            say("Scoring...")
            rescore_all(session, settings)
            run.fetched, run.kept, run.new, run.closed = (
                counts["fetched"], counts["kept"], counts["new"], counts["closed"]
            )
            run.errors = errors
            run.dropped = counts["dropped"]
            log.info(
                "Refresh: %d boards, %d fetched, %d kept, %d new, %d possibly closed, %d notes. HTTP: %s",
                len(results), run.fetched, run.kept, run.new, run.closed, len(errors), client.stats,
            )
        except Exception as exc:
            session.rollback()
            run.errors = [f"Refresh failed: {exc}"]
            log.exception("Refresh failed")
        run.finished_at = utcnow()
        session.commit()
        session.expunge(run)
    client.close()
    return run


def new_high_jobs(session: Session, settings: Settings, since) -> list[Job]:
    """Eligible jobs first seen after `since` whose score earns the High badge, best first."""
    from app.models import Application

    applied_ids = select(Application.job_id).where(Application.applied.is_(True))
    return session.scalars(
        select(Job).where(
            Job.first_seen >= since, Job.status == STATUS_OPEN, Job.filter_reason.is_(None),
            Job.priority >= settings.badges["high"], Job.id.not_in(applied_ids),
        ).order_by(Job.priority.desc())
    ).all()


class RefreshManager:
    """Runs one refresh at a time in the background so the UI stays responsive.

    With `auto_refresh.every_hours` set in config.yaml, it also refreshes on that schedule while the app
    is running, and can show a desktop notification when new High-priority jobs turn up.
    """

    def __init__(self, session_factory: sessionmaker[Session], load: Callable[[], Settings],
                 sources: Callable[[], list[Source]], app_url: str = "http://127.0.0.1:8000/") -> None:
        self._session_factory = session_factory
        self._load = load
        self._sources = sources
        self._app_url = app_url
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.running = False
        self.message = ""
        self.finished_run: RefreshRun | None = None
        self.next_auto = None  # UTC time of the next scheduled refresh, or None when it's off.
        self._opened_at = utcnow()

    def start(self, scheduled: bool = False) -> bool:
        with self._lock:
            if self.running:
                return False
            self.running = True
            self.message = "Starting scheduled refresh..." if scheduled else "Starting..."
        threading.Thread(target=self._run, args=(scheduled,), daemon=True).start()
        return True

    def _set_message(self, message: str) -> None:
        self.message = message

    def _run(self, scheduled: bool = False) -> None:
        try:
            settings = self._load()
            self.finished_run = run_refresh(self._session_factory, settings, self._sources(),
                                            on_progress=self._set_message)
            if scheduled:
                self._notify(settings, self.finished_run)
        except Exception:
            log.exception("Refresh thread failed")
            self.message = "Refresh failed. See the server log."
        finally:
            self.running = False

    def _notify(self, settings: Settings, run: RefreshRun) -> None:
        cfg = settings.raw.get("auto_refresh") or {}
        if not cfg.get("notify", True) or not run.new:
            return
        from app.notify import new_jobs_message, notify

        with self._session_factory() as session:
            jobs = [(j.title, j.company) for j in new_high_jobs(session, settings, run.started_at)]
        if jobs:
            notify(*new_jobs_message(jobs), self._app_url)

    # ---------- Schedule ----------

    def interval_hours(self) -> float:
        try:
            return float((self._load().raw.get("auto_refresh") or {}).get("every_hours") or 0)
        except (TypeError, ValueError):
            return 0.0

    def _last_finished(self):
        with self._session_factory() as session:
            return session.scalar(
                select(RefreshRun.finished_at).where(RefreshRun.finished_at.is_not(None))
                .order_by(RefreshRun.id.desc()).limit(1)
            )

    def due_at(self):
        """When the next scheduled refresh should run, or None when scheduling is off."""
        hours = self.interval_hours()
        if hours <= 0:
            return None
        last = self._last_finished()
        # Wait a minute after startup even when overdue, so the app opens quickly.
        soonest = self._opened_at + timedelta(minutes=1)
        return max(soonest, last + timedelta(hours=hours)) if last else soonest

    def start_schedule(self) -> threading.Thread:
        """Check every minute whether a refresh is due. config.yaml edits apply without a restart."""
        def loop() -> None:
            while not self._stop.is_set():
                try:
                    if not self.running:
                        self.next_auto = self.due_at()
                    if self.next_auto and utcnow() >= self.next_auto and not self.running:
                        log.info("Starting scheduled refresh")
                        self.start(scheduled=True)
                except Exception:
                    log.exception("Refresh schedule check failed")
                self._stop.wait(60)

        thread = threading.Thread(target=loop, daemon=True, name="apply10-schedule")
        thread.start()
        return thread

    def stop_schedule(self) -> None:
        self._stop.set()
