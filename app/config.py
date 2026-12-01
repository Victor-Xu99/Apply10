"""Load config.yaml, companies.yaml, profile.yaml and company_ratings.csv."""
from __future__ import annotations

import csv
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent


@dataclass
class Ratings:
    wlb: float | None = None
    reputation: float | None = None


@dataclass
class Settings:
    raw: dict[str, Any]
    profile: dict[str, Any] = field(default_factory=dict)
    companies: dict[str, list[dict[str, str]]] = field(default_factory=dict)
    ratings: dict[str, Ratings] = field(default_factory=dict)

    @property
    def weights(self) -> dict[str, float]:
        return self.raw["weights"]

    @property
    def filters(self) -> dict[str, Any]:
        return self.raw["filters"]

    @property
    def location(self) -> dict[str, Any]:
        return self.raw["location"]

    @property
    def fetch(self) -> dict[str, Any]:
        return self.raw["fetch"]

    @property
    def salary_bands(self) -> list[list[float]]:
        return self.raw["salary_bands"]

    @property
    def badges(self) -> dict[str, float]:
        return self.raw["badges"]

    @property
    def top_n(self) -> int:
        return int(self.raw.get("top_n", 10))


def _load_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open(encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def load_ratings(path: Path) -> dict[str, Ratings]:
    """Read company_ratings.csv. Blank or invalid cells are ignored, not fatal.

    Rows may use commas or tabs, since rows pasted from a spreadsheet arrive tab-separated.
    Columns are company, wlb_score, reputation_score, in that order.
    """
    from app.dedupe import normalize_company

    ratings: dict[str, Ratings] = {}
    if not path.exists():
        return ratings
    with path.open(encoding="utf-8-sig", newline="") as fh:
        lines = [line.strip("\r\n") for line in fh if line.strip()]
    for line in lines:
        cells = next(csv.reader([line], delimiter="\t" if "\t" in line else ","))
        name = cells[0].strip()
        if not name or name.lower() == "company":
            continue
        if len(cells) < 2:
            log.warning("company_ratings.csv: no scores found on the row for %s", name)
            continue
        rating = Ratings(
            wlb=_rating(cells[1], name),
            reputation=_rating(cells[2] if len(cells) > 2 else None, name),
        )
        ratings[normalize_company(name)] = rating
        # "Ansys (Synopsys)" should also match postings that just say "Ansys".
        short_name = normalize_company(name.split("(")[0])
        if short_name:
            ratings.setdefault(short_name, rating)
    return ratings


def _rating(value: str | None, company: str) -> float | None:
    if value is None or not value.strip():
        return None
    try:
        number = float(value)
    except ValueError:
        log.warning("company_ratings.csv: ignoring %r for %s", value, company)
        return None
    if not 1 <= number <= 10:
        log.warning("company_ratings.csv: %s is outside 1-10 for %s", value, company)
        return None
    return number


def load_settings(root: Path = ROOT) -> Settings:
    return Settings(
        raw=_load_yaml(root / "config.yaml"),
        profile=_load_yaml(root / "profile.yaml"),
        companies=_load_yaml(root / "companies.yaml"),
        ratings=load_ratings(root / "company_ratings.csv"),
    )


def save_weights(weights: dict[str, float], root: Path = ROOT) -> None:
    """Write new weights into config.yaml, changing only those numbers so comments and layout stay."""
    import re

    path = root / "config.yaml"
    text = path.read_text(encoding="utf-8")
    start = re.search(r"(?m)^weights:[ \t]*\r?\n", text)
    if not start:
        raise ValueError("config.yaml has no weights section")
    end = re.search(r"(?m)^\S", text[start.end():])
    block_end = start.end() + (end.start() if end else len(text) - start.end())
    block = text[start.end():block_end]
    for name, value in weights.items():
        number = f"{value:g}"
        block, found = re.subn(rf"(?m)^([ \t]+{re.escape(name)}:[ \t]*)[-\d.]+", lambda m: m.group(1) + number, block)
        if not found:
            raise ValueError(f"config.yaml has no weight named {name}")
    path.write_text(text[:start.end()] + block + text[block_end:], encoding="utf-8")
