"""Source registry. To add a source, create a module for it and list its class here."""
from __future__ import annotations

from app.sources.adzuna import AdzunaSource
from app.sources.ashby import AshbySource
from app.sources.base import Source
from app.sources.greenhouse import GreenhouseSource
from app.sources.lever import LeverSource
from app.sources.simplify import SimplifySource
from app.sources.usajobs import UsajobsSource
from app.sources.workday import WorkdaySource


def all_sources() -> list[Source]:
    return [GreenhouseSource(), LeverSource(), AshbySource(), SimplifySource(), WorkdaySource(), AdzunaSource(),
            UsajobsSource()]
