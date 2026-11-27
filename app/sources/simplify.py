"""SimplifyJobs curated listings on GitHub. Only the dev branch has listings.json."""
from __future__ import annotations

from app.config import Settings
from app.sources.base import Board, RawJob, Source, parse_date
from app.sources.http import CachedClient

RAW = "https://raw.githubusercontent.com/SimplifyJobs/{repo}/dev/.github/scripts/listings.json"
REPOS = {"Summer2027-Internships": "intern", "New-Grad-Positions": "new_grad"}


def parse_listings(data: list, level_hint: str) -> list[RawJob]:
    """Return active, visible listings. Anything else counts as gone at the next refresh."""
    jobs = []
    for item in data:
        if not item.get("active") or not item.get("is_visible", True) or not item.get("url"):
            continue
        meta = {"level_hint": level_hint}
        if item.get("terms"):
            meta["terms"] = item["terms"]
        if item.get("degrees"):
            meta["degrees"] = item["degrees"]
        if item.get("sponsorship"):
            meta["sponsorship"] = item["sponsorship"]
        jobs.append(
            RawJob(
                source="simplify",
                source_id=item["id"],
                title=(item.get("title") or "").strip(),
                company=(item.get("company_name") or "").strip(),
                url=item["url"],
                location="; ".join(item.get("locations") or []) or None,
                date_posted=parse_date(item.get("date_posted")),
                meta=meta,
            )
        )
    return jobs


class SimplifySource(Source):
    name = "simplify"

    def boards(self, client: CachedClient, settings: Settings) -> list[Board]:
        def make(repo: str, hint: str) -> Board:
            return Board(f"simplify:{repo}", lambda: parse_listings(client.get_json(RAW.format(repo=repo)), hint))

        return [make(repo, hint) for repo, hint in REPOS.items()]
