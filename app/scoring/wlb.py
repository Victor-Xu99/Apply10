"""Work-life balance. company_ratings.csv wins; otherwise wording in the posting is a proxy."""
from __future__ import annotations

import re

from app.config import Ratings
from app.scoring.types import NEUTRAL, CriterionScore

POSITIVE = [
    (r"(4|four)[- ]day (work ?)?week", 20, "4-day week"),
    (r"flexible (work(ing)? )?(hours|schedule)", 10, "flexible hours"),
    (r"flexible work(ing)?\b", 8, "flexible working"),
    (r"(unlimited|generous|flexible|open) (pto|paid time off|time off|vacation)", 10, "generous PTO"),
    (r"\b(2[0-9]|3[0-9]) days? (of )?(pto|paid time off|vacation)", 8, "20+ days of PTO"),
    (r"(work[- /]life|life[- /]work) (balance|harmony|integration)", 8, "mentions work-life balance"),
    (r"remote[- ]first", 8, "remote-first"),
    (r"no[- ]meeting (days?|fridays?|wednesdays?)", 5, "no-meeting days"),
    (r"sabbatical", 5, "sabbatical"),
]
NEGATIVE = [
    (r"hustle", -15, "\"hustle\" language"),
    (r"long hours", -15, "long hours"),
    (r"work hard,? play hard", -12, "\"work hard, play hard\""),
    (r"on[- ]call", -12, "on-call"),
    (r"(nights?|evenings?)( and|,| or|/) ?weekends?|weekends?( work)?\b(?! off)", -12, "weekend work"),
    (r"high[- ]pressure|intense pace", -10, "high-pressure language"),
    (r"fast[- ]paced", -8, "\"fast-paced\""),
    (r"wear(ing)? many hats", -5, "\"wear many hats\""),
]
_NEGATED = re.compile(r"\b(no|not|without|never|zero|free of)\b[^.]{0,20}$", re.I)
MODE_POINTS = {"remote": (15, "fully remote"), "hybrid": (8, "hybrid")}


def score_wlb(description: str | None, work_mode: str, rating: Ratings | None) -> CriterionScore:
    if rating and rating.wlb is not None:
        return CriterionScore(rating.wlb * 10, False, [f"company_ratings.csv: {rating.wlb:g}/10 (overrides posting text)"])

    total, signals = 0, []
    if work_mode in MODE_POINTS:
        points, label = MODE_POINTS[work_mode]
        total += points
        signals.append(f"+{points} {label}")
    text = description or ""
    for pattern, points, label in POSITIVE:
        if re.search(pattern, text, re.I):
            total += points
            signals.append(f"+{points} {label}")
    for pattern, points, label in NEGATIVE:
        match = re.search(pattern, text, re.I)
        if match and not _NEGATED.search(text[max(0, match.start() - 40):match.start()]):
            total += points
            signals.append(f"{points} {label}")
    if not signals:
        reason = "No description available" if not text else "No work-life signals in the posting"
        return CriterionScore.unknown_score(reason)
    return CriterionScore(max(0.0, min(100.0, NEUTRAL + total)), False, signals)
