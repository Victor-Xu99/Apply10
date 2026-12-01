"""Refreshing must never lose application history or close jobs because of a failed fetch."""
from datetime import date

import pytest
from sqlalchemy import select

from app.db import make_engine, make_session_factory, migrate
from app.models import STATUS_CLOSED, STATUS_DISMISSED, STATUS_OPEN, Application, Job, JobLink
from app.refresh import ingest, rescore_all
from app.sources.base import BoardResult, RawJob


def raw(source_id="1", title="Software Engineer Intern", company="Acme", url=None, source="greenhouse",
        scope="greenhouse:acme", **kw):
    url = url or f"https://example.com/jobs/{source_id}"
    return RawJob(source=source, source_id=source_id, title=title, company=company, url=url, scope=scope,
                  location=kw.pop("location", "New York, NY"), **kw)


@pytest.fixture
def session(tmp_path):
    path = tmp_path / "test.db"
    migrate(path)
    engine = make_engine(path)
    with make_session_factory(engine)() as db:
        yield db
    engine.dispose()


def job_by_title(session, title):
    return session.scalar(select(Job).where(Job.title == title))


def apply_to(session, job):
    session.add(Application(job_id=job.id, applied=True, date_applied=date(2026, 11, 1), notes="keep me"))
    session.commit()


def test_new_jobs_are_stored_and_irrelevant_ones_skipped(session, settings):
    counts = ingest(session, [BoardResult("greenhouse:acme", [raw(), raw("2", title="Recruiter")])], settings)
    dropped = counts.pop("dropped")
    assert counts == {"fetched": 2, "kept": 1, "new": 1, "closed": 0}
    assert session.scalar(select(Job)).title == "Software Engineer Intern"
    assert dropped["counts"] == {"Excluded title term": 1}
    assert dropped["examples"][0]["title"] == "Recruiter"


def test_second_refresh_adds_no_duplicates(session, settings):
    results = [BoardResult("greenhouse:acme", [raw()])]
    ingest(session, results, settings)
    assert ingest(session, results, settings)["new"] == 0
    assert len(session.scalars(select(Job)).all()) == 1


def test_failed_board_closes_nothing(session, settings):
    ingest(session, [BoardResult("greenhouse:acme", [raw()])], settings)
    counts = ingest(session, [BoardResult("greenhouse:acme", error="HTTP 500")], settings)
    assert counts["closed"] == 0
    assert session.scalar(select(Job)).status == STATUS_OPEN


def test_removed_company_closes_nothing(session, settings):
    ingest(session, [BoardResult("greenhouse:acme", [raw()])], settings)
    ingest(session, [BoardResult("greenhouse:other", [])], settings)
    assert session.scalar(select(Job)).status == STATUS_OPEN


def test_missing_job_is_flagged_not_deleted_and_can_reopen(session, settings):
    ingest(session, [BoardResult("greenhouse:acme", [raw()])], settings)
    assert ingest(session, [BoardResult("greenhouse:acme", [])], settings)["closed"] == 1
    assert session.scalar(select(Job)).status == STATUS_CLOSED
    ingest(session, [BoardResult("greenhouse:acme", [raw()])], settings)
    assert session.scalar(select(Job)).status == STATUS_OPEN


def test_applied_and_dismissed_survive_everything(session, settings):
    both = [raw("1", "Backend Intern"), raw("2", "Frontend Intern")]
    ingest(session, [BoardResult("greenhouse:acme", both)], settings)
    applied, dismissed = job_by_title(session, "Backend Intern"), job_by_title(session, "Frontend Intern")
    apply_to(session, applied)
    dismissed.status = STATUS_DISMISSED
    session.commit()

    for results in ([BoardResult("greenhouse:acme", error="down")], [BoardResult("greenhouse:acme", [])],
                    [BoardResult("greenhouse:acme", both)]):
        ingest(session, results, settings)
        rescore_all(session, settings)
        application = session.get(Application, applied.id)
        assert application.applied and application.notes == "keep me"
        assert application.date_applied == date(2026, 11, 1)
        assert session.get(Job, dismissed.id).status == STATUS_DISMISSED


def test_applied_job_survives_config_making_it_ineligible(session, settings):
    ingest(session, [BoardResult("greenhouse:acme", [raw()])], settings)
    job = session.scalar(select(Job))
    apply_to(session, job)
    settings.filters["role_families"] = {"none": ["nothing-matches-this"]}
    rescore_all(session, settings)
    assert session.get(Job, job.id).filter_reason
    assert session.get(Application, job.id).notes == "keep me"


def test_same_job_on_two_sources_merges_with_ats_data_winning(session, settings):
    ats = raw("55", title="Software Engineer", url="https://job-boards.greenhouse.io/acme/jobs/55",
              description="Requires 0-2 years of experience with Python. Salary range $100,000 - $120,000.")
    curated = raw("abc", title="Software Engineer, New Grad", source="simplify", scope="simplify:New-Grad-Positions",
                  url="https://boards.greenhouse.io/acme/jobs/55?utm_source=Simplify",
                  meta={"level_hint": "new_grad"})
    ingest(session, [BoardResult("greenhouse:acme", [ats]), BoardResult("simplify:New-Grad-Positions", [curated])], settings)
    job = session.scalar(select(Job))
    assert len(session.scalars(select(Job)).all()) == 1
    assert job.source == "greenhouse" and job.salary_min == 100_000
    assert job.meta["level_hint"] == "new_grad"
    assert len(session.scalars(select(JobLink)).all()) == 2


def test_curated_hint_rescues_generic_ats_title(session, settings):
    """The ATS copy alone would fail the level filter, but the curated listing vouches for it."""
    ats = raw("55", title="Software Engineer", url="https://job-boards.greenhouse.io/acme/jobs/55", description="Python.")
    curated = raw("abc", title="Software Engineer", source="simplify", scope="simplify:r",
                  url="https://boards.greenhouse.io/acme/jobs/55", meta={"level_hint": "new_grad"})
    counts = ingest(session, [BoardResult("greenhouse:acme", [ats]), BoardResult("simplify:r", [curated])], settings)
    assert counts["new"] == 1
    assert session.scalar(select(Job)).description == "Python."


def test_merged_job_stays_open_while_one_source_lists_it(session, settings):
    ats = raw("55", url="https://job-boards.greenhouse.io/acme/jobs/55")
    curated = raw("abc", source="simplify", scope="simplify:r", url="https://boards.greenhouse.io/acme/jobs/55",
                  meta={"level_hint": "intern"})
    ingest(session, [BoardResult("greenhouse:acme", [ats]), BoardResult("simplify:r", [curated])], settings)
    ingest(session, [BoardResult("greenhouse:acme", [ats]), BoardResult("simplify:r", [])], settings)
    assert session.scalar(select(Job)).status == STATUS_OPEN
    ingest(session, [BoardResult("greenhouse:acme", []), BoardResult("simplify:r", [])], settings)
    assert session.scalar(select(Job)).status == STATUS_CLOSED


def test_lower_ranked_source_cannot_erase_richer_data(session, settings):
    ats = raw("55", url="https://job-boards.greenhouse.io/acme/jobs/55", description="Python. Salary $100,000 - $120,000.")
    ingest(session, [BoardResult("greenhouse:acme", [ats])], settings)
    curated = raw("abc", source="simplify", scope="simplify:r", url="https://boards.greenhouse.io/acme/jobs/55",
                  title="Renamed By Curator Intern", meta={"level_hint": "intern"})
    ingest(session, [BoardResult("greenhouse:acme", error="down"), BoardResult("simplify:r", [curated])], settings)
    job = session.scalar(select(Job))
    assert job.title == "Software Engineer Intern"
    assert job.description.startswith("Python") and job.source == "greenhouse"


def test_migration_is_safe_to_rerun_and_keeps_data(tmp_path, settings):
    path = tmp_path / "again.db"
    migrate(path)
    engine = make_engine(path)
    with make_session_factory(engine)() as db:
        ingest(db, [BoardResult("greenhouse:acme", [raw()])], settings)
    engine.dispose()
    migrate(path)
    engine = make_engine(path)
    with make_session_factory(engine)() as db:
        assert len(db.scalars(select(Job)).all()) == 1
    engine.dispose()
