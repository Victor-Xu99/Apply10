"""USAJOBS search API. Needs USAJOBS_API_KEY and USAJOBS_EMAIL in .env."""
from __future__ import annotations

import os

from app.config import Settings
from app.sources.base import Board, RawJob, Source, clean_html, parse_date
from app.sources.http import CachedClient

API = "https://data.usajobs.gov/api/search"
QUERIES = ["software engineer", "computer scientist", "data scientist"]
_YEAR_FACTOR = {"PA": 1, "PH": 2080}


def parse_results(data: dict) -> list[RawJob]:
    jobs = []
    items = (data.get("SearchResult") or {}).get("SearchResultItems") or []
    for wrapper in items:
        item = wrapper.get("MatchedObjectDescriptor") or {}
        low, high = None, None
        for pay in item.get("PositionRemuneration") or []:
            factor = _YEAR_FACTOR.get(pay.get("RateIntervalCode"))
            try:
                if factor:
                    low, high = float(pay["MinimumRange"]) * factor, float(pay["MaximumRange"]) * factor
                    break
            except (KeyError, TypeError, ValueError):
                continue
        details = (item.get("UserArea") or {}).get("Details") or {}
        text = "\n".join(filter(None, [details.get("JobSummary"), item.get("QualificationSummary")]))
        jobs.append(
            RawJob(
                source="usajobs",
                source_id=str(wrapper.get("MatchedObjectId") or item.get("PositionID")),
                title=(item.get("PositionTitle") or "").strip(),
                company=item.get("OrganizationName") or "US Federal Government",
                url=item.get("PositionURI") or "",
                location=item.get("PositionLocationDisplay"),
                date_posted=parse_date(item.get("PublicationStartDate")),
                salary_min=low,
                salary_max=high,
                description=clean_html(text),
            )
        )
    return jobs


class UsajobsSource(Source):
    name = "usajobs"

    def skip_reason(self, settings: Settings) -> str | None:
        if not (os.getenv("USAJOBS_API_KEY") and os.getenv("USAJOBS_EMAIL")):
            return "no API key in .env"
        return None

    def boards(self, client: CachedClient, settings: Settings) -> list[Board]:
        headers = {
            "Host": "data.usajobs.gov",
            "User-Agent": os.environ["USAJOBS_EMAIL"],
            "Authorization-Key": os.environ["USAJOBS_API_KEY"],
        }

        def make(query: str) -> Board:
            params = {"Keyword": query, "ResultsPerPage": 200}
            return Board(f"usajobs:{query}", lambda: parse_results(client.get_json(API, params, headers)))

        return [make(query) for query in QUERIES]
