"""Fetch full postings for listings that link to Greenhouse, Lever or Ashby but have no description."""
from __future__ import annotations

import logging
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Callable, NamedTuple
from urllib.parse import parse_qs, urlsplit

from app.dedupe import normalize_company
from app.sources import ashby, greenhouse, lever
from app.sources.base import RawJob
from app.sources.http import CachedClient, FetchError

log = logging.getLogger(__name__)

_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_SLUG = re.compile(r"^(?!\.)[\w%.-]+$")  # Slugs come from third-party links, so they stay one safe path segment.


class AtsRef(NamedTuple):
    platform: str
    slug: str
    job_id: str


@dataclass
class Target:
    job_id: int
    company: str
    ref: AtsRef
    slugs: tuple[str, ...] = ()  # Boards to try when the link doesn't name one.


def ats_ref(url: str | None) -> AtsRef | None:
    """Read the platform, board slug and job ID from a posting URL. Company-site links have no slug."""
    parts = urlsplit(url or "")
    host = parts.netloc.lower()
    segments = [s for s in parts.path.split("/") if s]
    ref: AtsRef | None = None

    if host.endswith("greenhouse.io"):
        if segments[:1] == ["embed"]:
            query = parse_qs(parts.query)
            slug, token = query.get("for", [""])[0], query.get("token", [""])[0]
            if token.isdigit():
                ref = AtsRef("greenhouse", slug, token)
        else:
            match = re.search(r"/jobs/(\d+)", parts.path)
            if match and segments:
                ref = AtsRef("greenhouse", segments[0], match.group(1))
    elif host.endswith("lever.co") or host.endswith("ashbyhq.com"):
        match = re.search(_UUID, parts.path, re.I)
        if match and segments:
            platform = "lever" if host.endswith("lever.co") else "ashby"
            ref = AtsRef(platform, segments[0], match.group(0).lower())

    return ref if ref and _SLUG.match(ref.slug) else None


def _greenhouse_id(url: str) -> str | None:
    """The job ID in a company-site link (?gh_jid=) or a Greenhouse embed link with no board (?token=)."""
    parts = urlsplit(url)
    query = parse_qs(parts.query)
    value = query.get("gh_jid", [""])[0]
    if not value and parts.netloc.lower().endswith("greenhouse.io"):
        value = query.get("token", [""])[0]
    return value if value.isdigit() else None


def _guess_slugs(url: str, company: str) -> tuple[str, ...]:
    """Likely board names, from the company name and the site's domain."""
    labels = urlsplit(url).netloc.lower().split(".")
    domain = labels[-2] if len(labels) >= 2 and labels[-2] != "greenhouse" else ""
    names = [normalize_company(company), company.lower(), domain]
    guesses = (re.sub(r"[^a-z0-9]", "", name) for name in names)
    return tuple(dict.fromkeys(g for g in guesses if g))


def make_target(job_id: int, company: str, url: str | None) -> Target | None:
    """How to find a posting's details, or None if its platform has no public API."""
    ref = ats_ref(url)
    if ref:
        return Target(job_id, company, ref)
    posting_id = _greenhouse_id(url or "")
    if posting_id:
        slugs = _guess_slugs(url or "", company)
        if slugs:
            return Target(job_id, company, AtsRef("greenhouse", "", posting_id), slugs)
    return None


def _fetch_greenhouse(client: CachedClient, target: Target) -> list[tuple[int, RawJob | None]]:
    """A job ID only resolves on its own board, so a guessed board can't return another company's job."""
    for slug in target.slugs or (target.ref.slug,):
        url = f"{greenhouse.API.format(slug=slug)}/{target.ref.job_id}"
        try:
            item = client.get_json(url, {"content": "true"})
        except FetchError as exc:
            if exc.status != 404:
                raise
            continue
        return [(target.job_id, greenhouse.parse_board({"jobs": [item]}, target.company)[0])]
    return [(target.job_id, None)]


def _fetch_lever(client: CachedClient, target: Target) -> list[tuple[int, RawJob | None]]:
    url = f"{lever.API.format(slug=target.ref.slug)}/{target.ref.job_id}"
    item = client.get_json(url, {"mode": "json"})
    return [(target.job_id, lever.parse_board([item], target.company)[0])]


def _fetch_ashby(client: CachedClient, targets: list[Target]) -> list[tuple[int, RawJob | None]]:
    """Ashby has no single-job endpoint, so fetch the board once for all of its targets."""
    data = client.get_json(ashby.API.format(slug=targets[0].ref.slug), {"includeCompensation": "true"})
    found = {raw.source_id: raw for raw in ashby.parse_board(data, targets[0].company)}
    results = []
    for target in targets:
        raw = found.get(target.ref.job_id)
        if raw:
            raw.company = target.company
        results.append((target.job_id, raw))
    return results


def fetch_details(
    targets: list[Target],
    client: CachedClient,
    workers: int = 6,
    on_progress: Callable[[int, int], None] | None = None,
) -> tuple[dict[int, RawJob | None], int]:
    """Return ({job_id: posting, or None if the platform no longer has it}, failed count).

    Failed fetches are left out of the result, so those jobs are retried at the next refresh.
    """
    ashby_boards: dict[str, list[Target]] = defaultdict(list)
    tasks: list[tuple[Callable[[], list[tuple[int, RawJob | None]]], list[Target]]] = []
    for target in targets:
        if target.ref.platform == "ashby":
            ashby_boards[target.ref.slug].append(target)
        elif target.ref.platform == "greenhouse":
            tasks.append(((lambda t=target: _fetch_greenhouse(client, t)), [target]))
        else:
            tasks.append(((lambda t=target: _fetch_lever(client, t)), [target]))
    for group in ashby_boards.values():
        tasks.append(((lambda g=group: _fetch_ashby(client, g)), group))

    details: dict[int, RawJob | None] = {}
    failed = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(task): group for task, group in tasks}
        for done, future in enumerate(as_completed(futures), start=1):
            group = futures[future]
            try:
                details.update(future.result())
            except FetchError as exc:
                if exc.status == 404:
                    details.update({t.job_id: None for t in group})
                else:
                    failed += len(group)
                    log.warning("Couldn't fetch details from %s", exc)
            except Exception as exc:  # A malformed posting shouldn't stop the refresh.
                failed += len(group)
                log.warning("Couldn't read details for %s: %s", group[0].ref.slug, exc)
            if on_progress:
                on_progress(done, len(futures))
    return details, failed
