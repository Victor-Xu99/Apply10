"""SQLAlchemy models. Rows here are never deleted by refresh or rescore."""
from __future__ import annotations

from datetime import date, datetime, timezone

from sqlalchemy import JSON, Boolean, Date, DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

STATUS_OPEN = "open"
STATUS_CLOSED = "possibly_closed"
STATUS_DISMISSED = "dismissed"

# Stored value and display label, in the order they usually happen.
STAGES = {
    "applied": "Applied",
    "assessment": "Assessment",
    "interview": "Interview",
    "offer": "Offer",
    "rejected": "Rejected",
    "withdrawn": "Withdrawn",
}


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source: Mapped[str] = mapped_column(String(40))
    source_id: Mapped[str] = mapped_column(String(200))
    title: Mapped[str] = mapped_column(String(300))
    company: Mapped[str] = mapped_column(String(200))
    url: Mapped[str] = mapped_column(Text)
    url_key: Mapped[str] = mapped_column(String(500), index=True)
    dedupe_key: Mapped[str] = mapped_column(String(700), index=True)
    location: Mapped[str | None] = mapped_column(String(500))
    work_mode: Mapped[str] = mapped_column(String(20), default="unknown")
    date_posted: Mapped[date | None] = mapped_column(Date)
    salary_min: Mapped[float | None] = mapped_column(Float)
    salary_max: Mapped[float | None] = mapped_column(Float)
    description: Mapped[str | None] = mapped_column(Text)
    meta: Mapped[dict] = mapped_column(JSON, default=dict)
    scores: Mapped[dict] = mapped_column(JSON, default=dict)
    priority: Mapped[float] = mapped_column(Float, default=0.0, index=True)
    filter_reason: Mapped[str | None] = mapped_column(String(200))
    first_seen: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_seen: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    status: Mapped[str] = mapped_column(String(20), default=STATUS_OPEN, index=True)

    application: Mapped["Application | None"] = relationship(back_populates="job", uselist=False)
    links: Mapped[list["JobLink"]] = relationship(back_populates="job")

    @property
    def apply_url(self) -> str | None:
        """The application form Apply10 can fill, or None."""
        from app.autofill import apply_url

        return apply_url(self)


class JobLink(Base):
    """One listing of a job on one source. A job can be listed on several."""

    __tablename__ = "job_links"
    __table_args__ = (
        UniqueConstraint("source", "source_id", name="uq_job_links_source"),
        Index("ix_job_links_scope", "scope"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"), index=True)
    source: Mapped[str] = mapped_column(String(40))
    source_id: Mapped[str] = mapped_column(String(200))
    scope: Mapped[str] = mapped_column(String(120))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    last_seen: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    job: Mapped[Job] = relationship(back_populates="links")


class Application(Base):
    __tablename__ = "applications"

    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"), primary_key=True)
    applied: Mapped[bool] = mapped_column(Boolean, default=False)
    date_applied: Mapped[date | None] = mapped_column(Date)
    stage: Mapped[str] = mapped_column(String(20), default="applied", server_default="applied")
    notes: Mapped[str] = mapped_column(Text, default="")
    interview_at: Mapped[datetime | None] = mapped_column(DateTime)  # Local time of the next interview or assessment.
    last_follow_up: Mapped[date | None] = mapped_column(Date)
    priority_at_apply: Mapped[float | None] = mapped_column(Float)  # Kept so Insights can judge the scoring later.

    job: Mapped[Job] = relationship(back_populates="application")
    events: Mapped[list["StageEvent"]] = relationship(
        back_populates="application", order_by="StageEvent.id", cascade="all, delete-orphan"
    )


class StageEvent(Base):
    """One stage change of an application, so the app knows when each stage happened."""

    __tablename__ = "stage_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("applications.job_id"), index=True)
    stage: Mapped[str] = mapped_column(String(20))
    happened_on: Mapped[date] = mapped_column(Date)

    application: Mapped[Application] = relationship(back_populates="events")


class CompanyNote(Base):
    """Your notes and contacts for a company, shared by all its jobs."""

    __tablename__ = "company_notes"

    company_key: Mapped[str] = mapped_column(String(200), primary_key=True)
    company: Mapped[str] = mapped_column(String(200))
    notes: Mapped[str] = mapped_column(Text, default="")
    contacts: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class CoverLetter(Base):
    """Your draft letter for a job. Kept apart from the job, so a refresh can't change it."""

    __tablename__ = "cover_letters"

    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"), primary_key=True)
    body: Mapped[str] = mapped_column(Text, default="")
    previous: Mapped[str] = mapped_column(Text, default="")  # The text the last draft replaced, for undo.
    posting: Mapped[str] = mapped_column(Text, default="")  # Pasted in when the job has no description.
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class AppState(Base):
    """Small settings the app remembers, such as when you last opened the Top 10."""

    __tablename__ = "app_state"

    key: Mapped[str] = mapped_column(String(60), primary_key=True)
    value: Mapped[str] = mapped_column(Text)


class RefreshRun(Base):
    __tablename__ = "refresh_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)
    fetched: Mapped[int] = mapped_column(Integer, default=0)
    kept: Mapped[int] = mapped_column(Integer, default=0)
    new: Mapped[int] = mapped_column(Integer, default=0)
    closed: Mapped[int] = mapped_column(Integer, default=0)
    errors: Mapped[list] = mapped_column(JSON, default=list)
    # Listings the filters dropped: {"counts": {reason: n}, "examples": [{title, company, url, location, reason}]}
    dropped: Mapped[dict] = mapped_column(JSON, default=dict)
