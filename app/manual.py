"""Applications you add by hand, for jobs Apply10 didn't find."""
from __future__ import annotations

import re
import uuid
from datetime import date, datetime
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.dedupe import dedupe_key, normalize_company, url_key
from app.models import STAGES, Application, CompanyNote, CoverLetter, Job, utcnow
from app.refresh import rescore_job
from app.scoring.salary import parse_salary
from app.sources.base import infer_work_mode
from app.tracking import record_stage

HOURS_PER_YEAR = 2080
FOUND_VIA = ["LinkedIn", "Handshake", "Indeed", "Company website", "Referral", "Career fair", "Recruiter", "Professor or school"]
DETAILS = ("found_via", "application_id", "portal")  # Kept in job.meta.


class FormError(ValueError):
    """A problem with what was typed, worded for the page."""


def is_manual(job: Job) -> bool:
    """Added by hand and not on any job board since, so its details are yours to change."""
    return bool((job.meta or {}).get("manual")) and not job.links


def _link(value: str, label: str) -> str:
    if not value:
        return ""
    if "://" not in value:
        value = f"https://{value}"
    try:
        parts = urlsplit(value)
        valid = parts.scheme in {"http", "https"} and "." in (parts.hostname or "") and not re.search(r"\s", value)
    except ValueError:
        valid = False
    if not valid:
        raise FormError(f"{label} doesn't look like a web address.")
    return value


def _day(value: str, label: str, default: date | None = None) -> date | None:
    if not value:
        return default
    try:
        day = date.fromisoformat(value)
    except ValueError as exc:
        raise FormError(f"{label} isn't a valid date.") from exc
    if day > date.today():
        raise FormError(f"{label} can't be in the future.")
    return day


def _pay(value: str, hourly: bool) -> float | None:
    text = re.sub(r"[$,\s]", "", value.lower())
    if not text:
        return None
    match = re.fullmatch(r"(\d+(?:\.\d+)?)(k?)", text)
    if not match:
        raise FormError("Pay should be a number, such as 95000 or 95k.")
    amount = float(match.group(1)) * (1000 if match.group(2) else 1)
    return amount * HOURS_PER_YEAR if hourly else amount


def read_form(form: dict[str, Any]) -> dict[str, Any]:
    """Check and convert the form. Raises FormError with a message to show."""
    text = {key: str(value).replace("\r\n", "\n").strip() for key, value in form.items()}
    get = lambda name, limit=300: text.get(name, "")[:limit]  # noqa: E731
    if not get("title") or not get("company"):
        raise FormError("Enter the job title and the company.")
    if not normalize_company(get("company")):
        raise FormError("Enter a company name with letters or numbers.")
    low, high = (_pay(get(name), get("pay_unit") == "hour") for name in ("pay_min", "pay_max"))
    if low is not None and high is not None and low > high:
        low, high = high, low
    applied = _day(get("date_applied"), "The date you applied", date.today())
    stage = get("stage") or "applied"
    if stage not in STAGES:
        raise FormError("Choose a stage from the list.")
    stage_date = _day(get("stage_date"), "The date of the latest update", date.today())
    if stage_date < applied:
        raise FormError("The latest update can't be before the date you applied.")
    try:
        interview = datetime.fromisoformat(get("interview_at")) if get("interview_at") else None
    except ValueError as exc:
        raise FormError("The interview time isn't valid.") from exc
    return {
        "job": {
            "title": get("title"), "company": get("company", 200), "url": _link(get("url", 2000), "The job link"),
            "location": get("location", 500) or None, "description": get("description", 40000) or None,
            "salary_min": low, "salary_max": high, "work_mode": get("work_mode"),
        },
        "details": {"found_via": get("found_via"), "application_id": get("application_id"),
                    "portal": _link(get("portal", 2000), "The status page link")},
        "date_applied": applied, "stage": stage, "stage_date": stage_date, "interview_at": interview,
        "notes": get("notes", 2000), "contact": get("contact", 1000),
    }


def _fill_job(job: Job, data: dict[str, Any], settings: Settings) -> None:
    for name, value in data["job"].items():
        setattr(job, name, value)
    if job.salary_min is None and job.salary_max is None:
        job.salary_min, job.salary_max = parse_salary(job.description) or (None, None)
    mode = job.work_mode if job.work_mode in {"remote", "hybrid", "onsite"} else None
    job.work_mode = infer_work_mode(mode, job.location, job.description)
    job.url_key = url_key(job.url)
    job.dedupe_key = dedupe_key(job.company, job.title, job.location)
    _set_details(job, data["details"])
    rescore_job(job, settings)


def _set_details(job: Job, details: dict[str, str]) -> None:
    kept = {key: value for key, value in (job.meta or {}).items() if key not in DETAILS}
    job.meta = {**kept, **{key: value for key, value in details.items() if value}}


def _find(session: Session, data: dict[str, Any], ignore: int | None = None) -> Job | None:
    """A stored job with the same link, or the same company, title and location."""
    job = data["job"]
    checks = [Job.dedupe_key == dedupe_key(job["company"], job["title"], job["location"])]
    if job["url"]:
        checks.insert(0, Job.url_key == url_key(job["url"]))
    for check in checks:
        found = session.scalar(select(Job).where(check, Job.id != (ignore or 0)).order_by(Job.id))
        if found:
            return found
    return None


def _add_contact(session: Session, company: str, contact: str) -> None:
    if not contact:
        return
    key = normalize_company(company)
    note = session.get(CompanyNote, key)
    if note is None:
        note = CompanyNote(company_key=key, company=company, notes="", contacts="")
        session.add(note)
    if contact not in note.contacts:
        note.contacts = f"{note.contacts}\n{contact}".strip()[:5000]
        note.updated_at = utcnow()


def add(session: Session, data: dict[str, Any], settings: Settings) -> tuple[Job, bool]:
    """Save a new application. Returns (job, True if Apply10 already had the job)."""
    job = _find(session, data)
    existing = job is not None
    if job is not None:
        application = session.get(Application, job.id)
        if application and application.applied:
            raise FormError(f"{job.title} at {job.company} is already on your Applied page. "
                            "If this is a different opening, add its location or link so they can be told apart.")
        _set_details(job, {**{k: v for k, v in (job.meta or {}).items() if k in DETAILS},
                           **{k: v for k, v in data["details"].items() if v}})
    else:
        job = Job(source="manual", source_id=uuid.uuid4().hex, meta={"manual": True})
        _fill_job(job, data, settings)
        session.add(job)
        session.flush()
        application = None
    if application is None:
        application = Application(job_id=job.id, notes="")
        session.add(application)
    application.applied = True
    application.date_applied = data["date_applied"]
    application.priority_at_apply = job.priority
    application.last_follow_up = None
    application.interview_at = data["interview_at"]
    application.notes = "\n".join(part for part in (application.notes, data["notes"]) if part)[:2000]
    application.stage = ""  # Starts a fresh history, like checking Applied does.
    record_stage(application, "applied", data["date_applied"])
    if data["stage"] != "applied":
        record_stage(application, data["stage"], data["stage_date"])
    _add_contact(session, job.company, data["contact"])
    session.commit()
    return job, existing


def edit(session: Session, job: Job, data: dict[str, Any], settings: Settings) -> None:
    """Change the job's details. Stage, notes and interview time are edited on the Applied page."""
    clash = _find(session, data, ignore=job.id)
    if clash:
        raise FormError(f"Apply10 already has {clash.title} at {clash.company} with that link or location.")
    application = job.application
    if application and application.applied:
        # A job that was unchecked and added again has several histories. Only the latest starts on this date.
        first = next((e for e in reversed(application.events) if e.stage == "applied"), None)
        later = application.events[application.events.index(first) + 1:] if first else []
        if later and data["date_applied"] > later[0].happened_on:
            raise FormError(f"The date you applied can't be after your next update, on {later[0].happened_on}.")
        application.date_applied = data["date_applied"]
        if first:
            first.happened_on = data["date_applied"]
    _fill_job(job, data, settings)
    _add_contact(session, job.company, data["contact"])
    session.commit()


def delete(session: Session, job: Job) -> None:
    """Remove a job added by hand, with its history and cover letter. Company notes stay."""
    letter = session.get(CoverLetter, job.id)
    if letter:
        session.delete(letter)
        session.flush()
    # Deleted together, so the job can't leave its application pointing at nothing.
    if job.application:
        session.delete(job.application)
    session.delete(job)
    session.commit()


def form_values(job: Job) -> dict[str, Any]:
    """The saved job, as the form shows it."""
    money = lambda v: "" if v is None else f"{v:.0f}"  # noqa: E731
    return {"title": job.title, "company": job.company, "url": job.url, "location": job.location or "",
            "work_mode": job.work_mode, "pay_min": money(job.salary_min), "pay_max": money(job.salary_max), "pay_unit": "year",
            "description": job.description or "", **{k: (job.meta or {}).get(k, "") for k in DETAILS},
            "date_applied": str(job.application.date_applied or "") if job.application else ""}
