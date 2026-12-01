"""Hard filters. A job that fails gets a reason, and never reaches the Top 10."""
from __future__ import annotations

import re
from typing import Any

from app.scoring.experience import check_level
from app.scoring.location import is_us_location

_SEASON_YEAR = re.compile(r"\b(spring|summer|fall|autumn|winter)\s*['’]?\s*(20)?(\d{2})\b", re.I)
_YEAR = re.compile(r"\b(20\d{2})\b")
_GRAD_WORDS = re.compile(r"new[- ]?grad|graduate|university|early[- ]career|class of", re.I)


def _grad_year(profile: dict[str, Any]) -> int | None:
    match = re.search(r"\b(20\d{2})\b", str(profile.get("graduation_date") or ""))
    return int(match.group(1)) if match else None


def check_role(title: str, cfg: dict[str, Any]) -> str | None:
    for pattern in cfg.get("exclude_title_terms", []):
        match = re.search(pattern, title, re.I)
        if match:
            return f"Excluded title term ({match.group(0).strip()})"
    for patterns in cfg.get("role_families", {}).values():
        if any(re.search(p, title, re.I) for p in patterns):
            return None
    return "Outside target roles"


def check_term(title: str, terms: list[str] | None, cfg: dict[str, Any], grad_year: int | None) -> str | None:
    accepted = {t.lower() for t in cfg.get("accepted_terms", [])}
    real_terms = [t for t in (terms or []) if t and t.upper() != "N/A"]
    if real_terms:
        if not any(t.lower() in accepted for t in real_terms):
            return f"Term not accepted ({', '.join(real_terms)})"
    elif not cfg.get("accept_no_term", True):
        return "No term listed"
    match = _SEASON_YEAR.search(title)
    if match and f"{match.group(1)} 20{match.group(3)}".lower() not in accepted:
        return f"Term not accepted ({match.group(0)})"
    if grad_year and _GRAD_WORDS.search(title):
        year = _YEAR.search(title)
        if year and int(year.group(1)) < grad_year:
            return f"For an earlier graduating class ({year.group(1)})"
    return None


def check_degree(degrees: list[str] | None) -> str | None:
    if degrees and not any("bachelor" in d.lower() for d in degrees):
        return "Requires a graduate degree"
    return None


def filter_reason(
    *,
    title: str,
    description: str | None,
    location: str | None,
    meta: dict[str, Any],
    cfg: dict[str, Any],
    profile: dict[str, Any],
) -> str | None:
    """Run every hard filter. Title checks come first because they're cheapest."""
    reason = (
        check_role(title, cfg)
        or check_term(title, meta.get("terms"), cfg, _grad_year(profile))
        or check_degree(meta.get("degrees"))
    )
    if reason:
        return reason
    if cfg.get("us_only") and not is_us_location(location, meta.get("country")):
        return "Outside the US"
    return check_level(title, description, meta.get("level_hint"), int(cfg.get("max_years_experience", 2)))


