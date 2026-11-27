"""Lever public postings API."""
from __future__ import annotations

from app.config import Settings
from app.sources.base import Board, RawJob, Source, clean_html, normalize_work_mode, parse_date
from app.sources.http import CachedClient

API = "https://api.lever.co/v0/postings/{slug}"
_YEAR_FACTOR = {"per-year-salary": 1, "per-hour-wage": 2080, "per-month-salary": 12, "per-week-salary": 52}


def _salary(item: dict) -> tuple[float | None, float | None]:
    pay = item.get("salaryRange") or {}
    factor = _YEAR_FACTOR.get(pay.get("interval"))
    if not factor or pay.get("currency") not in (None, "USD") or pay.get("min") is None:
        return None, None
    return pay["min"] * factor, (pay.get("max") or pay["min"]) * factor


def parse_board(data: list, company: str) -> list[RawJob]:
    jobs = []
    for item in data:
        categories = item.get("categories") or {}
        sections = [item.get("openingPlain") or item.get("descriptionPlain") or item.get("descriptionBodyPlain")]
        for block in item.get("lists") or []:
            sections.append(f"{block.get('text', '')}\n{block.get('content', '')}")
        sections.append(item.get("additionalPlain"))
        low, high = _salary(item)
        jobs.append(
            RawJob(
                source="lever",
                source_id=item["id"],
                title=(item.get("text") or "").strip(),
                company=company,
                url=item.get("hostedUrl") or "",
                location=categories.get("location"),
                work_mode=normalize_work_mode(item.get("workplaceType")),
                date_posted=parse_date(item.get("createdAt")),
                salary_min=low,
                salary_max=high,
                description=clean_html("\n".join(s for s in sections if s)),
                meta={"country": item["country"]} if item.get("country") else {},
            )
        )
    return jobs


class LeverSource(Source):
    name = "lever"

    def boards(self, client: CachedClient, settings: Settings) -> list[Board]:
        def make(slug: str, company: str) -> Board:
            return Board(f"lever:{slug}", lambda: parse_board(client.get_json(API.format(slug=slug), {"mode": "json"}), company))

        return [make(c["slug"], c["name"]) for c in settings.companies.get("lever") or []]
