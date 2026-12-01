"""Pick the Top 10: one row per role, a cap per company, and no role you've already handled."""
from __future__ import annotations

import re
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.dedupe import normalize_company, normalize_title
from app.models import STATUS_DISMISSED, STATUS_OPEN, Application, Job
from app.scoring.engine import badge, reweigh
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


def priority_companies(settings: Settings) -> set[str]:
    """Normalized names from priority_companies, or nothing when ranking first is off."""
    cfg = settings.raw.get("priority_companies") or {}
    if not cfg.get("rank_first"):
        return set()
    return {normalize_company(name) for name in cfg.get("companies") or []}


def _pick(groups: list[list[Any]], wanted: int, cap: int | None, per_company: dict[str, int]) -> tuple[list, list]:
    """Take groups in order up to the cap per company. Returns (chosen, skipped for the cap)."""
    chosen: list[list[Any]] = []
    skipped: list[list[Any]] = []
    for group in groups:
        if len(chosen) == wanted:
            break
        company = normalize_company(group[0].company)
        if cap and per_company.get(company, 0) >= cap:
            skipped.append(group)
            continue
        per_company[company] = per_company.get(company, 0) + 1
        chosen.append(group)
    return chosen, skipped


def select_top(session: Session, settings: Settings, weights: dict[str, float] | None = None) -> list[dict[str, Any]]:
    """The Top 10. With `weights`, ranks by what the scores would be under those weights, without saving."""
    cfg = settings.raw.get("top10") or {}
    grouping = cfg.get("group_same_role", True)
    cap = cfg.get("max_per_company")
    favored = priority_companies(settings)
    label = (settings.raw.get("priority_companies") or {}).get("label") or "Priority"
    applied_ids = select(Application.job_id).where(Application.applied.is_(True))
    eligible = session.execute(
        select(Job.id, Job.company, Job.title, Job.location, Job.url, Job.priority, Job.date_posted,
               *([Job.scores] if weights else []))
        .where(Job.status == STATUS_OPEN, Job.filter_reason.is_(None), Job.id.not_in(applied_ids))
        .order_by(Job.priority.desc(), Job.date_posted.desc().nulls_last(), Job.id)
    ).all()
    priorities = {row.id: (reweigh(row.scores, weights) if weights else row.priority) for row in eligible}
    if weights:
        eligible.sort(key=lambda r: (-priorities[r.id], -(r.date_posted.toordinal() if r.date_posted else 0), r.id))

    handled = _handled_roles(session) if grouping else set()
    groups: dict[Any, list[Any]] = {}  # Keeps priority order, so a group's first job is its best.
    for row in eligible:
        key = role_key(row.company, row.title) if grouping else row.id
        if key not in handled:
            groups.setdefault(key, []).append(row)

    is_favored = lambda group: normalize_company(group[0].company) in favored  # noqa: E731
    first = [g for g in groups.values() if is_favored(g)]
    rest = [g for g in groups.values() if not is_favored(g)]

    # Priority companies fill the list first, then everyone else, each in score order.
    per_company: dict[str, int] = {}
    chosen, skipped_first = _pick(first, settings.top_n, cap, per_company)
    more, skipped_rest = _pick(rest, settings.top_n - len(chosen), cap, per_company)
    chosen += more
    # With few companies available, a short list is worse than going over the cap.
    chosen += (skipped_first + skipped_rest)[: settings.top_n - len(chosen)]

    jobs = {job.id: job for job in session.scalars(select(Job).where(Job.id.in_([g[0].id for g in chosen])))}
    result = []
    for group in chosen:
        job = jobs[group[0].id]
        others = group[1:]
        result.append(
            {
                "job": job,
                "priority": priorities[job.id],
                "badge": badge(priorities[job.id], settings.badges),
                "also_in": others[:MAX_OTHER_LOCATIONS],
                "more_locations": max(0, len(others) - MAX_OTHER_LOCATIONS),
                "priority_label": label if is_favored(group) else None,
            }
        )
    return result
