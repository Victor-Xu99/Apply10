"""Workday career sites, through the JSON API their own pages use.

Many Workday sites sit behind a bot check that turns away automated requests. When that happens the board
fails with a clear note and nothing is marked closed. Apply10 doesn't try to get past the check.
"""
from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import urlsplit

from app.config import Settings
from app.filters import check_role
from app.scoring.experience import _SENIOR_TITLE
from app.sources.base import Board, PartialJobs, RawJob, Source, clean_html, parse_date
from app.sources.http import CachedClient, FetchError

log = logging.getLogger(__name__)

PAGE = 20  # Workday's API returns at most 20 per request.
DEFAULT_TERMS = ["intern", "new grad", "university graduate", "early career", "entry level"]
_LOCALE = re.compile(r"^[a-z]{2}-[A-Z]{2}$")
_HOST = re.compile(r"^[a-z0-9-]+\.wd\d+\.myworkdayjobs\.com$")


def parse_site(url: str) -> tuple[str, str, str] | None:
    """(host, tenant, site) from a careers URL like https://acme.wd5.myworkdayjobs.com/en-US/External."""
    parts = urlsplit(url.strip())
    host = parts.netloc.lower()
    segments = [s for s in parts.path.split("/") if s and not _LOCALE.match(s)]
    if parts.scheme != "https" or not _HOST.match(host) or not segments or not re.match(r"^[\w-]+$", segments[0]):
        return None
    return host, host.split(".")[0], segments[0]


def worth_fetching(title: str, settings: Settings) -> bool:
    """Skip the full posting for titles the filters would drop anyway."""
    return not check_role(title, settings.filters) and not _SENIOR_TITLE.search(title)


def parse_detail(info: dict[str, Any], company: str, fallback_url: str) -> RawJob:
    locations = [info.get("location")] + list(info.get("additionalLocations") or [])
    location = "; ".join(loc for loc in locations if loc) or None
    remote = str(info.get("remoteType") or "").lower()
    country = (info.get("country") or {}).get("descriptor")
    meta = {}
    if country and not info.get("additionalLocations"):  # With several locations, the country is only the first one's.
        meta["country"] = "US" if country in {"United States of America", "United States"} else country
    return RawJob(
        source="workday",
        source_id=str(info.get("jobReqId") or info.get("id") or fallback_url),
        title=(info.get("title") or "").strip(),
        company=company,
        url=info.get("externalUrl") or fallback_url,
        location=location,
        work_mode="remote" if "remote" in remote else "hybrid" if "hybrid" in remote else None,
        date_posted=parse_date(info.get("startDate")),
        description=clean_html(info.get("jobDescription")),
        meta=meta,
    )


def fetch_site(client: CachedClient, settings: Settings, company: str, url: str) -> list[RawJob]:
    site = parse_site(url)
    if site is None:
        raise FetchError(f"workday: {url!r} isn't a myworkdayjobs.com careers URL")
    host, tenant, name = site
    api = f"https://{host}/wday/cxs/{tenant}/{name}"
    terms = settings.fetch.get("workday_search_terms") or DEFAULT_TERMS
    max_pages = int(settings.fetch.get("workday_max_pages", 5))

    postings: dict[str, dict] = {}
    truncated = False
    for term in terms:
        offset = 0
        for _ in range(max_pages):
            data = client.post_json(f"{api}/jobs", {"appliedFacets": {}, "limit": PAGE, "offset": offset, "searchText": term})
            batch = data.get("jobPostings") or []
            for posting in batch:
                if posting.get("externalPath"):
                    postings.setdefault(posting["externalPath"], posting)
            offset += PAGE
            if not batch or offset >= int(data.get("total") or 0):
                break
        else:
            truncated = True  # More results than we read, so a missing job may still be open.

    jobs = PartialJobs() if truncated else []
    for path, posting in postings.items():
        if not worth_fetching(posting.get("title") or "", settings):
            continue
        public_url = f"https://{host}/{name}{path}"
        try:
            detail = client.get_json(f"{api}{path}")
        except FetchError as exc:
            log.info("workday %s: skipped one posting: %s", tenant, exc)
            jobs = PartialJobs(jobs)  # One posting we couldn't read means the list isn't complete.
            continue
        info = (detail or {}).get("jobPostingInfo") or {}
        if info.get("title"):
            jobs.append(parse_detail(info, company, public_url))
    return jobs


class WorkdaySource(Source):
    name = "workday"

    def boards(self, client: CachedClient, settings: Settings) -> list[Board]:
        def make(company: str, url: str) -> Board:
            site = parse_site(url)
            scope = f"workday:{site[1]}/{site[2]}" if site else f"workday:{url}"
            return Board(scope, lambda: fetch_site(client, settings, company, url))

        return [make(c["name"], c["url"]) for c in settings.companies.get("workday") or []]
