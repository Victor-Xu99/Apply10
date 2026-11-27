"""Parse pay from posting text and score it against the configured bands."""
from __future__ import annotations

import re

from app.scoring.types import CriterionScore

HOURS_PER_YEAR = 40 * 52
_MULTIPLIER = {"hour": HOURS_PER_YEAR, "week": 52, "month": 12, "year": 1}
_PERIOD_WORDS = {
    "hour": "hour", "hr": "hour", "hourly": "hour",
    "week": "week", "wk": "week", "weekly": "week",
    "month": "month", "mo": "month", "monthly": "month",
    "year": "year", "yr": "year", "annum": "year", "annual": "year", "annually": "year", "annualized": "year",
}
_NUM = r"\d[\d,]*(?:\.\d+)?"
_PAY = re.compile(
    rf"(?P<prefix>[A-Za-z]{{1,3}})?\$\s?(?P<low>{_NUM})\s?(?P<lowk>[kK])?(?P<lowunit>\s?(?:m|b|mm|million|billion|bn)\b)?"
    rf"(?:\s*(?:-|–|—|to)\s*(?:[A-Za-z]{{1,3}})?\$?\s?(?P<high>{_NUM})\s?(?P<highk>[kK])?)?"
    rf"(?:\s*(?:USD|US dollars)\b)?"
    rf"(?:\s*(?:/|per|an|a)\s*(?P<period>hour|hr|week|wk|month|mo|year|yr|annum)\b|\s+(?P<period2>hourly|weekly|monthly|annually|annual|annualized)\b)?",
    re.I,
)
_USD_WORD = re.compile(
    rf"(?:USD\s*(?P<low>{_NUM})\s*(?:-|–|—|to)\s*(?:USD\s*)?(?P<high>{_NUM}))|(?:(?P<low2>{_NUM})\s*(?:-|–|—|to)\s*(?P<high2>{_NUM})\s*USD)",
    re.I,
)
_POSITIVE = re.compile(r"salary|compensation|\bpay\b|base|wage|hourly|range|\bOTE\b", re.I)
_NEGATIVE = re.compile(
    r"stipend|bonus|relocation|housing|per diem|sign[- ]?on|reimburs|funding|raised|valuation|revenue|"
    r"assets|credit|allowance|wellness|learning|donat|tuition|401|grant|gift|billion|million",
    re.I,
)
_FOREIGN_PREFIX = {"c", "ca", "cad", "a", "au", "aud", "s", "sg", "nz", "hk", "r"}
MIN_ANNUAL, MAX_ANNUAL = 25_000, 600_000


def _number(value: str, has_k: bool) -> float:
    return float(value.replace(",", "")) * (1000 if has_k else 1)


def _annualize(low: float, high: float, period: str | None) -> tuple[float, float] | None:
    if period is None:
        # With no stated period, the size of the number tells us which it is.
        if high <= 250:
            period = "hour"
        elif low >= MIN_ANNUAL:
            period = "year"
        else:
            return None
    factor = _MULTIPLIER[period]
    low, high = low * factor, high * factor
    if low < MIN_ANNUAL or high > MAX_ANNUAL or low > high:
        return None
    return low, high


def parse_salary(text: str | None) -> tuple[float, float] | None:
    """Return (min, max) annual USD, or None. Hourly pay is annualized at 40 hrs x 52 weeks."""
    if not text:
        return None
    best: tuple[int, tuple[float, float]] | None = None

    def consider(pay: tuple[float, float] | None, start: int, end: int, is_range: bool) -> None:
        nonlocal best
        if pay is None:
            return
        before = text[max(0, start - 80):start]
        after = text[end:end + 25]
        if _NEGATIVE.search(before[-30:]) or _NEGATIVE.search(after):
            return
        rank = (2 if _POSITIVE.search(before + after) else 0) + (1 if is_range else 0)
        if best is None or rank > best[0]:  # Ties keep the first mention.
            best = (rank, pay)

    for match in _PAY.finditer(text):
        if match["lowunit"]:
            continue
        if (match["prefix"] or "").lower() in _FOREIGN_PREFIX:
            continue
        high_raw = match["high"]
        high_k = bool(match["highk"])
        low_k = bool(match["lowk"]) or (high_k and float(match["low"].replace(",", "")) < 1000)
        low = _number(match["low"], low_k)
        high = _number(high_raw, high_k) if high_raw else low
        word = match["period"] or match["period2"]
        period = _PERIOD_WORDS[word.lower()] if word else None
        consider(_annualize(low, high, period), match.start(), match.end(), bool(high_raw))

    for match in _USD_WORD.finditer(text):
        low = _number(match["low"] or match["low2"], False)
        high = _number(match["high"] or match["high2"], False)
        consider(_annualize(low, high, None), match.start(), match.end(), True)

    return best[1] if best else None


def interpolate(value: float, bands: list[list[float]]) -> float:
    points = sorted(bands)
    if value <= points[0][0]:
        return points[0][1] * (value / points[0][0])  # Falls toward 0 under the lowest band.
    for (x1, y1), (x2, y2) in zip(points, points[1:]):
        if value <= x2:
            return y1 + (y2 - y1) * (value - x1) / (x2 - x1)
    return points[-1][1]


def score_salary(salary_min: float | None, salary_max: float | None, bands: list[list[float]]) -> CriterionScore:
    if salary_min is None and salary_max is None:
        return CriterionScore.unknown_score("Salary not listed")
    low = salary_min if salary_min is not None else salary_max
    high = salary_max if salary_max is not None else salary_min
    midpoint = (low + high) / 2
    pay = f"${low:,.0f}" if low == high else f"${low:,.0f}–${high:,.0f}"
    return CriterionScore(interpolate(midpoint, bands), False, [f"Listed pay {pay} (annualized), midpoint ${midpoint:,.0f}"])
