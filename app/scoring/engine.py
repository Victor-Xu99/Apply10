"""Combine criterion scores into the priority score and its breakdown."""
from __future__ import annotations

from datetime import date
from typing import Any

from app.config import Settings
from app.dedupe import normalize_company
from app.scoring.experience import score_experience_fit
from app.scoring.location import score_location
from app.scoring.reputation import score_reputation
from app.scoring.salary import score_salary
from app.scoring.types import CriterionScore
from app.scoring.wlb import score_wlb

LABELS = {
    "work_life_balance": "Work-life balance",
    "salary": "Salary",
    "experience_fit": "Experience fit",
    "reputation": "Company reputation",
    "location": "Location",
}


def combine(parts: dict[str, CriterionScore], weights: dict[str, float]) -> tuple[float, dict[str, Any]]:
    total_weight = sum(weights.get(name, 0) for name in parts) or 1
    priority = 0.0
    breakdown: dict[str, Any] = {}
    for name, part in parts.items():
        share = weights.get(name, 0) / total_weight
        contribution = part.score * share
        priority += contribution
        breakdown[name] = {
            "label": LABELS.get(name, name),
            "score": round(part.score, 1),
            "unknown": part.unknown,
            "signals": part.signals,
            "weight": round(share * 100, 1),
            "contribution": round(contribution, 1),
            **part.details,
        }
    return round(priority, 1), breakdown


def age_adjustment(posted: date | None, cfg: dict[str, Any] | None, today: date | None = None) -> dict[str, Any] | None:
    """Points to take off for an old posting. It's outside the weights, so they stay as you set them."""
    if not cfg:
        return None
    if posted is None:
        return {"label": "Posting age", "adjustment": 0.0, "unknown": True, "signals": ["No posting date"]}
    age = ((today or date.today()) - posted).days
    grace, full = cfg["grace_days"], cfg["full_penalty_days"]
    penalty = 0.0
    if age > grace:
        penalty = round(min(1.0, (age - grace) / max(1, full - grace)) * cfg["max_penalty"], 1)
    return {"label": "Posting age", "adjustment": -penalty if penalty else 0.0, "unknown": False,
            "signals": [f"Posted {age} days ago"]}


def score_job(
    *,
    title: str,
    company: str,
    description: str | None,
    location: str | None,
    work_mode: str,
    salary_min: float | None,
    salary_max: float | None,
    settings: Settings,
    meta: dict[str, Any] | None = None,
    date_posted: date | None = None,
) -> tuple[float, dict[str, Any]]:
    rating = settings.ratings.get(normalize_company(company))
    profile = settings.profile
    parts = {
        "work_life_balance": score_wlb(description, work_mode, rating),
        "salary": score_salary(salary_min, salary_max, settings.salary_bands),
        "experience_fit": score_experience_fit(
            description, profile.get("skills", []), profile.get("keywords", []), title,
            (meta or {}).get("level_hint"), settings.raw.get("experience_fit"),
        ),
        "reputation": score_reputation(company, rating),
        "location": score_location(location, work_mode, settings.location),
    }
    priority, breakdown = combine(parts, settings.weights)
    age = age_adjustment(date_posted, settings.raw.get("posting_age"))
    if age:
        breakdown["posting_age"] = age
        priority = max(0.0, round(priority + age["adjustment"], 1))
    return priority, breakdown


def reweigh(scores: dict[str, Any], weights: dict[str, float]) -> float:
    """The priority a stored breakdown would get with other weights. Used to preview weight changes."""
    parts = {name: item for name, item in (scores or {}).items() if "adjustment" not in item}
    total = sum(weights.get(name, 0) for name in parts) or 1
    priority = sum(item["score"] * weights.get(name, 0) / total for name, item in parts.items())
    priority += sum(item["adjustment"] for item in (scores or {}).values() if "adjustment" in item)
    return round(max(0.0, priority), 1)


def badge(priority: float, cutoffs: dict[str, float]) -> str:
    if priority >= cutoffs["high"]:
        return "High"
    return "Medium" if priority >= cutoffs["medium"] else "Low"
