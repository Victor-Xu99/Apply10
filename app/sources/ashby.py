"""Ashby public job board API."""
from __future__ import annotations

from app.config import Settings
from app.scoring.salary import parse_salary
from app.sources.base import Board, RawJob, Source, clean_html, normalize_work_mode, parse_date
from app.sources.http import CachedClient

API = "https://api.ashbyhq.com/posting-api/job-board/{slug}"
_YEAR_FACTOR = {"1 YEAR": 1, "1 HOUR": 2080, "1 MONTH": 12, "1 WEEK": 52}


def _salary(item: dict) -> tuple[float | None, float | None]:
    compensation = item.get("compensation") or {}
    for part in compensation.get("summaryComponents") or []:
        factor = _YEAR_FACTOR.get(part.get("interval"))
        if part.get("compensationType") == "Salary" and factor and part.get("currencyCode") in (None, "USD") and part.get("minValue"):
            return part["minValue"] * factor, (part.get("maxValue") or part["minValue"]) * factor
    summary = compensation.get("scrapeableCompensationSalarySummary") or compensation.get("compensationTierSummary")
    return parse_salary(summary) or (None, None)


def _location(item: dict) -> str | None:
    names = [item.get("location")] + [s.get("location") for s in item.get("secondaryLocations") or []]
    return "; ".join(dict.fromkeys(n for n in names if n)) or None


def parse_board(data: dict, company: str) -> list[RawJob]:
    jobs = []
    for item in data.get("jobs", []):
        if item.get("isListed") is False:
            continue
        low, high = _salary(item)
        mode = "remote" if item.get("isRemote") and item.get("workplaceType") is None else normalize_work_mode(item.get("workplaceType"))
        country = ((item.get("address") or {}).get("postalAddress") or {}).get("addressCountry")
        jobs.append(
            RawJob(
                source="ashby",
                source_id=item["id"],
                title=(item.get("title") or "").strip(),
                company=company,
                url=item.get("jobUrl") or item.get("applyUrl") or "",
                location=_location(item),
                work_mode=mode,
                date_posted=parse_date(item.get("publishedAt")),
                salary_min=low,
                salary_max=high,
                description=item.get("descriptionPlain") or clean_html(item.get("descriptionHtml")),
                meta={"country": country} if country and not item.get("secondaryLocations") else {},
            )
        )
    return jobs


class AshbySource(Source):
    name = "ashby"

    def boards(self, client: CachedClient, settings: Settings) -> list[Board]:
        def make(slug: str, company: str) -> Board:
            return Board(
                f"ashby:{slug}",
                lambda: parse_board(client.get_json(API.format(slug=slug), {"includeCompensation": "true"}), company),
            )

        return [make(c["slug"], c["name"]) for c in settings.companies.get("ashby") or []]
