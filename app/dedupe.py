"""Normalization used to spot the same job across sources."""
from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlencode, urlsplit

_COMPANY_SUFFIX = re.compile(
    r"\b(incorporated|inc|llc|l\.l\.c|ltd|limited|corp|corporation|co|company|plc|gmbh|technologies|technology|labs)\b\.?$"
)
_TRACKING = re.compile(r"^(utm_.*|ref|referrer|source|src|gh_src|lever-source.*|ashby_.*|fbclid|gclid)$", re.I)
_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"


def normalize_company(name: str) -> str:
    text = re.sub(r"[^\w\s.]", " ", (name or "").lower())
    text = re.sub(r"\s+", " ", text).strip()
    previous = None
    while previous != text:
        previous = text
        text = _COMPANY_SUFFIX.sub("", text).strip(" .,")
    return text


def normalize_title(title: str) -> str:
    text = re.sub(r"[^\w\s+#]", " ", (title or "").lower())
    text = re.sub(r"\b(internship)\b", "intern", text)
    return re.sub(r"\s+", " ", text).strip()


def split_locations(location: str | None) -> list[str]:
    """Split a multi-location string. Commas stay, since they separate city and state."""
    if not location:
        return []
    parts = re.split(r"\s*(?:;|\||/| or | and )\s*", location, flags=re.I)
    return [p.strip() for p in parts if p.strip()]


def normalize_location(location: str | None) -> str:
    """City names only, so 'Austin, TX' and 'Austin, Texas, US' compare equal."""
    cities = set()
    for part in split_locations(location):
        city = part.split(",")[0].lower()
        cities.add(re.sub(r"[^\w\s]", "", city).strip())
    return "|".join(sorted(cities))


def dedupe_key(company: str, title: str, location: str | None) -> str:
    return f"{normalize_company(company)}::{normalize_title(title)}::{normalize_location(location)}"


def url_key(url: str) -> str:
    """A stable key for a posting URL. ATS links reduce to the platform's job ID."""
    parts = urlsplit((url or "").strip())
    host = parts.netloc.lower().removeprefix("www.")
    path = parts.path.rstrip("/")
    query = parse_qsl(parts.query)

    for key, value in query:
        if key.lower() == "gh_jid" and value.isdigit():
            return f"greenhouse:{value}"
    if "greenhouse.io" in host:
        match = re.search(r"/jobs/(\d+)", path)
        if match:
            return f"greenhouse:{match.group(1)}"
    if host.endswith("lever.co"):
        match = re.search(_UUID, path, re.I)
        if match:
            return f"lever:{match.group(0).lower()}"
    if "ashbyhq.com" in host:
        match = re.search(_UUID, path, re.I)
        if match:
            return f"ashby:{match.group(0).lower()}"

    kept = sorted((k, v) for k, v in query if not _TRACKING.match(k))
    suffix = f"?{urlencode(kept)}" if kept else ""
    return f"{host}{path.lower()}{suffix}"
