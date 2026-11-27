"""Location: match cities offline, measure distance, and detect US vs. foreign postings."""
from __future__ import annotations

import math
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, NamedTuple

import yaml

from app.config import ROOT
from app.dedupe import split_locations
from app.scoring.types import CriterionScore

US_STATES = {
    "alabama": "AL", "alaska": "AK", "arizona": "AZ", "arkansas": "AR", "california": "CA", "colorado": "CO",
    "connecticut": "CT", "delaware": "DE", "florida": "FL", "georgia": "GA", "hawaii": "HI", "idaho": "ID",
    "illinois": "IL", "indiana": "IN", "iowa": "IA", "kansas": "KS", "kentucky": "KY", "louisiana": "LA", "maine": "ME",
    "maryland": "MD", "massachusetts": "MA", "michigan": "MI", "minnesota": "MN", "mississippi": "MS", "missouri": "MO",
    "montana": "MT", "nebraska": "NE", "nevada": "NV", "new hampshire": "NH", "new jersey": "NJ", "new mexico": "NM",
    "new york": "NY", "north carolina": "NC", "north dakota": "ND", "ohio": "OH", "oklahoma": "OK", "oregon": "OR",
    "pennsylvania": "PA", "rhode island": "RI", "south carolina": "SC", "south dakota": "SD", "tennessee": "TN",
    "texas": "TX", "utah": "UT", "vermont": "VT", "virginia": "VA", "washington": "WA", "west virginia": "WV",
    "wisconsin": "WI", "wyoming": "WY", "district of columbia": "DC",
}
_STATE_CODES = set(US_STATES.values())
_US_TEXT = re.compile(r"\b(united states|u\.s\.a?\.?|usa|us|america)\b", re.I)
_FOREIGN = re.compile(
    r"\b(canada|ontario|quebec|british columbia|alberta|toronto|vancouver|montreal|ottawa|waterloo|calgary|"
    r"uk|u\.k\.|united kingdom|england|scotland|wales|london|manchester|edinburgh|cambridge, uk|ireland|dublin|france|paris|"
    r"germany|berlin|munich|netherlands|amsterdam|spain|madrid|barcelona|portugal|lisbon|italy|milan|sweden|stockholm|"
    r"switzerland|zurich|poland|warsaw|krakow|austria|vienna|denmark|copenhagen|norway|oslo|finland|helsinki|belgium|"
    r"czech|prague|romania|bucharest|ukraine|greece|turkey|israel|tel aviv|india|bangalore|bengaluru|hyderabad|pune|mumbai|"
    r"delhi|gurgaon|gurugram|noida|chennai|china|shanghai|beijing|shenzhen|hong kong|taiwan|taipei|japan|tokyo|korea|seoul|"
    r"singapore|malaysia|kuala lumpur|philippines|manila|vietnam|thailand|bangkok|indonesia|jakarta|australia|sydney|"
    r"melbourne|new zealand|auckland|brazil|sao paulo|são paulo|mexico|mexico city|argentina|buenos aires|colombia|bogota|"
    r"chile|costa rica|south africa|nigeria|kenya|egypt|uae|dubai|abu dhabi|saudi arabia|riyadh|qatar|doha|bahrain|kuwait|oman|"
    r"jordan|lebanon|pakistan|bangladesh|sri lanka|nepal|peru|uruguay|ecuador|hungary|budapest|serbia|croatia|bulgaria|lithuania|"
    r"latvia|estonia|iceland|reykjavik|reykjavík|luxembourg|morocco|ghana|cape town|johannesburg|lagos|nairobi|cairo|emea|apac|latam|europe|eu)\b",
    re.I,
)


class City(NamedTuple):
    name: str
    state: str
    lat: float
    lon: float
    pattern: re.Pattern[str]


@lru_cache(maxsize=1)
def load_cities(path: Path = ROOT / "data" / "cities.yaml") -> tuple[City, ...]:
    with path.open(encoding="utf-8") as fh:
        table: dict[str, list[Any]] = yaml.safe_load(fh)
    cities = []
    for key, (lat, lon, *aliases) in table.items():
        name, state = [p.strip() for p in key.split(",")]
        names = sorted([name, *aliases], key=len, reverse=True)
        alias = "|".join(re.escape(n) for n in names)
        cities.append(City(name, state, lat, lon, re.compile(rf"(?<![\w.])(?:{alias})(?!\w)", re.I)))
    # Longest first, so South San Francisco is tried before San Francisco.
    return tuple(sorted(cities, key=lambda c: len(c.name), reverse=True))


def miles_between(a: City, b: City) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (a.lat, a.lon, b.lat, b.lon))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 3958.8 * 2 * math.asin(math.sqrt(h))


def _states_in(text: str) -> set[str]:
    states = {code for code in re.findall(r"\b[A-Z]{2}\b", text) if code in _STATE_CODES}
    lowered = text.lower()
    states |= {code for name, code in US_STATES.items() if re.search(rf"\b{name}\b", lowered)}
    return states


def find_city(text: str) -> City | None:
    states = _states_in(text)
    for city in load_cities():
        if city.pattern.search(text):
            # "Portland, ME" must not match Portland, OR. "New York, NY" contains its own city name as a state.
            if states and city.state not in states:
                continue
            return city
    return None


def _is_foreign_part(part: str) -> bool:
    return bool(_FOREIGN.search(part)) and not _US_TEXT.search(part.replace("uk", "")) and not _states_in(part)


def is_us_location(location: str | None, country: str | None = None) -> bool:
    """False when foreign places are listed with no clear US place. No clue at all counts as US."""
    if country and country.strip().upper() not in {"US", "USA", "UNITED STATES"}:
        return False
    parts = split_locations(location)
    if not any(_is_foreign_part(p) for p in parts):
        return True
    # A foreign place is listed, so require a clear US place. Splitting can leave fragments like "Brighton".
    return any(
        not _is_foreign_part(p) and (find_city(p) or _states_in(p) or _US_TEXT.search(p) or re.search(r"\bremote\b", p, re.I))
        for p in parts
    )


def has_us_remote(location: str | None) -> bool:
    return any(re.search(r"\bremote\b", p, re.I) and not _is_foreign_part(p) for p in split_locations(location))


def score_location(location: str | None, work_mode: str, cfg: dict[str, Any]) -> CriterionScore:
    if work_mode == "remote":
        return CriterionScore(float(cfg["remote_score"]), False, ["Remote"])
    parts = split_locations(location)
    if not parts:
        return CriterionScore.unknown_score("No location listed")

    home = find_city(cfg["home"])
    best: tuple[float, str] | None = None
    recognized_us = False
    for part in parts:
        if re.search(r"\bremote\b", part, re.I) and not _is_foreign_part(part):
            candidate = (float(cfg["remote_score"]), "Remote option listed")
            if best is None or candidate[0] > best[0]:
                best = candidate
            continue
        if _is_foreign_part(part):
            continue
        city = find_city(part)
        if city is None:
            recognized_us = recognized_us or bool(_states_in(part)) or bool(_US_TEXT.search(part))
            continue
        recognized_us = True
        if home and miles_between(home, city) <= cfg["home_radius_miles"]:
            candidate = (float(cfg["home_score"]), f"{city.name} is near home ({cfg['home']})")
            if best is None or candidate[0] > best[0]:
                best = candidate
        for tier in cfg["tiers"]:
            for hub_name in tier["cities"]:
                hub = find_city(hub_name)
                if hub and miles_between(hub, city) <= cfg["hub_radius_miles"]:
                    candidate = (float(tier["score"]), f"{city.name} is in the {hub.name} area")
                    if best is None or candidate[0] > best[0]:
                        best = candidate
    if best:
        return CriterionScore(best[0], False, [best[1]])
    if recognized_us:
        return CriterionScore(float(cfg["other_us_score"]), False, ["US location outside your listed areas"])
    return CriterionScore.unknown_score(f"Couldn't place location: {location}")
