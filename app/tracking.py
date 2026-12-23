"""Application tracking: stage history, follow-up nudges, calendar files and the Insights numbers."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from statistics import median
from typing import Any, Iterable

from app.dedupe import normalize_company
from app.models import STAGES, Application, StageEvent
from app.scoring.engine import badge

ACTIVE_STAGES = {"applied", "assessment", "interview"}
HEARD_BACK = {"assessment", "interview", "offer", "rejected"}  # A rejection is still an answer.
REACHED_INTERVIEW = {"interview", "offer"}
DEFAULT_FOLLOW_UP = {"nudge_days": 14, "ghost_days": 30}
MIN_SAMPLE = 5  # Below this, a rate is shown but marked as too few to judge.


def record_stage(application: Application, stage: str, on: date | None = None) -> None:
    """Add a history entry, unless the stage didn't change."""
    if application.events and application.events[-1].stage == stage and application.stage == stage:
        return
    application.events.append(StageEvent(stage=stage, happened_on=on or date.today()))
    application.stage = stage


def last_activity(application: Application) -> date | None:
    dates = [e.happened_on for e in application.events]
    dates += [d for d in (application.date_applied, application.last_follow_up) if d]
    return max(dates) if dates else None


def days_waiting(application: Application, today: date | None = None) -> int | None:
    last = last_activity(application)
    return ((today or date.today()) - last).days if last else None


def follow_up_status(application: Application, cfg: dict[str, Any] | None, today: date | None = None) -> dict | None:
    """A nudge for an application that's gone quiet, or None."""
    cfg = {**DEFAULT_FOLLOW_UP, **(cfg or {})}
    today = today or date.today()
    if application.stage not in ACTIVE_STAGES:
        return None
    if application.interview_at and application.interview_at.date() >= today:
        return None  # Something is already scheduled.
    waited = days_waiting(application, today)
    if waited is None:
        return None
    if application.stage == "applied" and waited >= cfg["ghost_days"]:
        return {"kind": "ghosted", "label": "Probably ghosted", "days": waited,
                "hint": f"No reply in {waited} days. Consider marking it Rejected or Withdrawn."}
    if waited >= cfg["nudge_days"]:
        return {"kind": "follow", "label": "Follow up?", "days": waited,
                "hint": f"Nothing has happened in {waited} days. A short note to the recruiter could help."}
    return None


def stages_reached(application: Application) -> set[str]:
    return {e.stage for e in application.events} | {application.stage}


# ---------- Calendar ----------

def _ics_text(value: str) -> str:
    return value.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r", "").replace("\n", "\\n")


def _fold(line: str) -> str:
    """Lines over 75 octets continue on the next line after a space, as RFC 5545 asks."""
    out, current = [], ""
    for char in line:
        if len((current + char).encode("utf-8")) > 74:
            out.append(current)
            current = " " + char
        else:
            current += char
    out.append(current)
    return "\r\n".join(out)


def interviews_ics(applications: Iterable[Application], minutes: int = 60) -> str:
    """One event per scheduled interview or assessment, in floating local time like the form uses."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Apply10//Job tracker//EN", "CALSCALE:GREGORIAN"]
    for application in applications:
        if not application.interview_at:
            continue
        job = application.job
        start = application.interview_at
        end = start + timedelta(minutes=minutes)
        stage = STAGES.get(application.stage, application.stage)
        lines += [
            "BEGIN:VEVENT",
            f"UID:apply10-{job.id}-{start:%Y%m%dT%H%M}@localhost",
            f"DTSTAMP:{stamp}",
            f"DTSTART:{start:%Y%m%dT%H%M%S}",
            f"DTEND:{end:%Y%m%dT%H%M%S}",
            f"SUMMARY:{_ics_text(f'{stage}: {job.company} – {job.title}')}",
            f"DESCRIPTION:{_ics_text((application.notes or '') + chr(10) + (job.url or ''))}",
            "BEGIN:VALARM", "TRIGGER:-PT1H", "ACTION:DISPLAY", f"DESCRIPTION:{_ics_text(job.company)}", "END:VALARM",
            "END:VEVENT",
        ]
    lines.append("END:VCALENDAR")
    return "\r\n".join(_fold(line) for line in lines) + "\r\n"


# ---------- Insights ----------

@dataclass
class Rate:
    group: str
    applied: int
    heard: int
    interviews: int

    @property
    def heard_pct(self) -> float:
        return 100 * self.heard / self.applied if self.applied else 0.0

    @property
    def interview_pct(self) -> float:
        return 100 * self.interviews / self.applied if self.applied else 0.0

    @property
    def small(self) -> bool:
        return self.applied < MIN_SAMPLE


SOURCE_LABELS = {"greenhouse": "Greenhouse", "lever": "Lever", "ashby": "Ashby", "simplify": "Simplify",
                 "workday": "Workday", "adzuna": "Adzuna", "usajobs": "USAJOBS", "manual": "Added by you", "demo": "Demo"}


def _rates(applications: list[Application], key) -> list[Rate]:
    groups: dict[str, list[Application]] = defaultdict(list)
    for application in applications:
        groups[key(application)].append(application)
    rates = []
    for name, members in groups.items():
        reached = [stages_reached(a) for a in members]
        rates.append(Rate(name, len(members), sum(bool(r & HEARD_BACK) for r in reached),
                          sum(bool(r & REACHED_INTERVIEW) for r in reached)))
    return sorted(rates, key=lambda r: (-r.applied, r.group))


def insights(applications: list[Application], settings_raw: dict[str, Any], favored: set[str],
             today: date | None = None) -> dict[str, Any]:
    today = today or date.today()
    reached = [stages_reached(a) for a in applications]
    funnel = [
        ("Applied", len(applications)),
        ("Heard back", sum(bool(r & HEARD_BACK) for r in reached)),
        ("Assessment or later", sum(bool(r & {"assessment", "interview", "offer"}) for r in reached)),
        ("Interview", sum(bool(r & REACHED_INTERVIEW) for r in reached)),
        ("Offer", sum("offer" in r for r in reached)),
    ]

    response_days = []
    for application in applications:
        first = next((e.happened_on for e in application.events if e.stage in HEARD_BACK), None)
        if first and application.date_applied:
            response_days.append((first - application.date_applied).days)

    cutoffs = settings_raw.get("badges") or {"high": 70, "medium": 55}
    label = (settings_raw.get("priority_companies") or {}).get("label") or "Priority"

    def badge_of(a: Application) -> str:
        score = a.priority_at_apply if a.priority_at_apply is not None else a.job.priority
        return badge(score, cutoffs)

    breakdowns = [
        ("Score when you applied", _rates(applications, badge_of)),
        ("Company", _rates(applications, lambda a: label if normalize_company(a.job.company) in favored else "Everyone else")),
        ("Where the listing came from", _rates(applications, lambda a: SOURCE_LABELS.get(a.job.source, a.job.source.title()))),
        ("Work mode", _rates(applications, lambda a: (a.job.work_mode or "unknown").capitalize())),
    ]

    # Applications per week for the last 12 weeks, oldest first.
    monday = today - timedelta(days=today.weekday())
    weeks = [monday - timedelta(weeks=i) for i in range(11, -1, -1)]
    per_week = Counter(
        a.date_applied - timedelta(days=a.date_applied.weekday()) for a in applications if a.date_applied
    )
    weekly = [(week, per_week.get(week, 0)) for week in weeks]

    return {
        "funnel": funnel,
        "breakdowns": breakdowns,
        "median_response_days": median(response_days) if response_days else None,
        "responses_timed": len(response_days),
        "weekly": weekly,
        "weekly_max": max([n for _, n in weekly] + [1]),
        "stage_now": Counter(a.stage for a in applications),
    }


def skill_gaps(score_dicts: Iterable[dict[str, Any]], limit: int = 15) -> list[tuple[str, int]]:
    """The skills your eligible jobs ask for most that aren't on your resume."""
    counts: Counter[str] = Counter()
    for scores in score_dicts:
        fit = (scores or {}).get("experience_fit") or {}
        counts.update(fit.get("missing") or [])
    return counts.most_common(limit)
