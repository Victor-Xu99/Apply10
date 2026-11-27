"""Shared scoring types."""
from __future__ import annotations

from dataclasses import dataclass, field

NEUTRAL = 50.0


@dataclass
class CriterionScore:
    score: float
    unknown: bool = False
    signals: list[str] = field(default_factory=list)

    @classmethod
    def unknown_score(cls, reason: str) -> "CriterionScore":
        return cls(NEUTRAL, True, [reason])
