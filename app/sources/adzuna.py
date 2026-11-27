"""Adzuna search API. Needs ADZUNA_APP_ID and ADZUNA_APP_KEY in .env."""
from __future__ import annotations

import os

from app.config import Settings
from app.sources.base import Board, RawJob, Source, clean_html, parse_date
from app.sources.http import CachedClient

API = "https://api.adzuna.com/v1/api/jobs/us/search/{page}"
QUERIES = ["software engineer new grad", "software engineer intern", "entry level software engineer", "junior data engineer"]


def parse_results(data: dict) -> list[RawJob]:
    jobs = []
    for item in data.get("results", []):
        # Adzuna estimates pay when a posting omits it. Those guesses are ignored.
        predicted = str(item.get("salary_is_predicted", "0")) == "1"
        jobs.append(
            RawJob(
                source="adzuna",
                source_id=str(item["id"]),
                title=clean_html(item.get("title")) or "",
                company=(item.get("company") or {}).get("display_name") or "Unknown",
                url=item.get("redirect_url") or "",
                location=(item.get("location") or {}).get("display_name"),
                date_posted=parse_date(item.get("created")),
                salary_min=None if predicted else item.get("salary_min"),
                salary_max=None if predicted else item.get("salary_max"),
                description=clean_html(item.get("description")),
            )
        )
    return jobs


class AdzunaSource(Source):
    name = "adzuna"

    def skip_reason(self, settings: Settings) -> str | None:
        if not (os.getenv("ADZUNA_APP_ID") and os.getenv("ADZUNA_APP_KEY")):
            return "no API key in .env"
        return None

    def boards(self, client: CachedClient, settings: Settings) -> list[Board]:
        credentials = {"app_id": os.environ["ADZUNA_APP_ID"], "app_key": os.environ["ADZUNA_APP_KEY"]}
        max_pages = int(settings.fetch.get("adzuna_max_pages", 3))

        def fetch(query: str) -> list[RawJob]:
            jobs: list[RawJob] = []
            for page in range(1, max_pages + 1):
                params = {**credentials, "what": query, "results_per_page": 50}
                results = parse_results(client.get_json(API.format(page=page), params))
                jobs += results
                if len(results) < 50:
                    break
            return jobs

        def make(query: str) -> Board:
            return Board(f"adzuna:{query}", lambda: fetch(query))

        return [make(query) for query in QUERIES]
