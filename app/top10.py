"""Pick the Top 10: one row per role, a cap per company, and no role you've already handled."""
from __future__ import annotations

import re
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.dedupe import normalize_company, normalize_title
from app.models import STATUS_DISMISSED, STATUS_OPEN, Application, Job
from app.scoring.engine import badge
from app.scoring.location import find_city

_PARENS = re.compile(r"\(([^)]*)\)")
MAX_OTHER_LOCATIONS = 3


def role_key(company: str, title: str) -> str:
    """Company and title, ignoring a city in parentheses, like 'Software Engineer (NYC)'."""
    cleaned = _PARENS.sub(lambda m: " " if find_city(m.group(1)) else m.group(0), title)
    return f"{normalize_company(company)}::{normalize_title(cleaned)}"


def _handled_roles(session: Session) -> set[str]:
    """Roles you applied to or dismissed. Their other locations stay out of the Top 10."""
    applied_ids = select(Application.job_id).where(Application.applied.is_(True))
    rows = session.execute(
        select(Job.company, Job.title).where(or_(Job.id.in_(applied_ids), Job.status == STATUS_DISMISSED))
    )
    return {role_key(company, title) for company, title in rows}


def select_top(session: Session, settings: Settings) -> list[dict[str, Any]]:
    cfg = settings.raw.get("top10") or {}
    grouping = cfg.get("group_same_role", True)
    cap = cfg.get("max_per_company")
    applied_ids = select(Application.job_id).where(Application.applied.is_(True))
    eligible = session.execute(
        select(Job.id, Job.company, Job.title, Job.location, Job.url)
        .where(Job.status == STATUS_OPEN, Job.filter_reason.is_(None), Job.id.not_in(applied_ids))
        .order_by(Job.priority.desc(), Job.date_posted.desc().nulls_last(), Job.id)
    ).all()

    handled = _handled_roles(session) if grouping else set()
    groups: dict[Any, list[Any]] = {}  # Keeps priority order, so a group's first job is its best.
    for row in eligible:
        key = role_key(row.company, row.title) if grouping else row.id
        if key not in handled:
            groups.setdefault(key, []).append(row)

    chosen: list[list[Any]] = []
    skipped: list[list[Any]] = []
    per_company: dict[str, int] = {}
    for group in groups.values():
        company = normalize_company(group[0].company)
        if cap and per_company.get(company, 0) >= cap:
            skipped.append(group)
            continue
        per_company[company] = per_company.get(company, 0) + 1
        chosen.append(group)
        if len(chosen) == settings.top_n:
            break
    # With few companies available, a short list is worse than going over the cap.
    chosen += skipped[: settings.top_n - len(chosen)]

    jobs = {job.id: job for job in session.scalars(select(Job).where(Job.id.in_([g[0].id for g in chosen])))}
    result = []
    for group in chosen:
        job = jobs[group[0].id]
        others = group[1:]
        result.append(
            {
                "job": job,
                "badge": badge(job.priority, settings.badges),
                "also_in": others[:MAX_OTHER_LOCATIONS],
                "more_locations": max(0, len(others) - MAX_OTHER_LOCATIONS),
            }
        )
    return result
