"""Greenhouse public job board API."""
from __future__ import annotations

from app.config import Settings
from app.sources.base import Board, RawJob, Source, clean_html, parse_date
from app.sources.http import CachedClient

API = "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs"


def parse_board(data: dict, company: str) -> list[RawJob]:
    jobs = []
    for item in data.get("jobs", []):
        jobs.append(
            RawJob(
                source="greenhouse",
                source_id=str(item["id"]),
                title=(item.get("title") or "").strip(),
                company=company,
                url=item.get("absolute_url") or "",
                location=(item.get("location") or {}).get("name"),
                date_posted=parse_date(item.get("first_published") or item.get("updated_at")),
                description=clean_html(item.get("content")),
            )
        )
    return jobs


class GreenhouseSource(Source):
    name = "greenhouse"

    def boards(self, client: CachedClient, settings: Settings) -> list[Board]:
        def make(slug: str, company: str) -> Board:
            return Board(
                f"greenhouse:{slug}",
                lambda: parse_board(client.get_json(API.format(slug=slug), {"content": "true"}), company),
            )

        return [make(c["slug"], c["name"]) for c in settings.companies.get("greenhouse") or []]
