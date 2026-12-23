"""Applications added by hand: saving, matching jobs Apply10 has, later refreshes, editing and deleting."""
import csv
import io
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.db import make_engine, make_session_factory, migrate
from app.demo import demo_settings, seed_demo
from app.models import Application, CompanyNote, CoverLetter, Job, StageEvent
from app.refresh import ingest, rescore_all
from app.sources.base import BoardResult, RawJob
from app.web.routes import create_app

TODAY = date.today()
WEEK_AGO = TODAY - timedelta(days=7)
FORM = {"title": "Software Engineer Intern", "company": "Tiny Startup", "url": "tiny.example.com/jobs/1", "location": "Boston, MA",
        "pay_min": "40", "pay_max": "$45", "pay_unit": "hour", "date_applied": str(WEEK_AGO), "stage": "assessment",
        "stage_date": str(TODAY), "found_via": "Career fair", "application_id": "R-77", "portal": "https://tiny.example.com/me",
        "contact": "Pat, recruiter", "notes": "Sent the data resume", "description": "Python and SQL internship."}


@pytest.fixture
def ctx(tmp_path, settings):
    path = tmp_path / "manual.db"
    migrate(path)
    engine = make_engine(path)
    factory = make_session_factory(engine)
    with factory() as session:
        seed_demo(session, demo_settings(settings))
    yield TestClient(create_app(factory, lambda: settings, manager=None, demo=True), base_url="http://127.0.0.1"), factory, settings
    engine.dispose()


def added(session, company="Tiny Startup"):
    return session.scalar(select(Job).where(Job.company == company))


def test_add_saves_everything(ctx):
    client, factory, _ = ctx
    assert 'href="/applied/new"' in client.get("/applied").text and "Job title" in client.get("/applied/new").text
    page = client.post("/applied/new", data=FORM).text
    for text in ("Application added", "Tiny Startup", "Found via Career fair", "ID R-77", "Status page", "Sent the data resume"):
        assert text in page
    with factory() as session:
        job = added(session)
        assert job.url == "https://tiny.example.com/jobs/1" and (job.salary_min, job.salary_max) == (83200, 93600)
        assert job.priority > 0 and job.application.priority_at_apply == job.priority
        assert [(e.stage, e.happened_on) for e in job.application.events] == [("applied", WEEK_AGO), ("assessment", TODAY)]
        assert session.get(CompanyNote, "tiny startup").contacts == "Pat, recruiter"
    row = next(r for r in csv.DictReader(io.StringIO(client.get("/applied.csv").content.decode("utf-8-sig"))) if r["company"] == "Tiny Startup")
    assert row["found_via"] == "Career fair" and row["application_id"] == "R-77"
    assert "Added by you" in client.get("/insights").text


def test_only_title_and_company_are_needed(ctx):
    client, factory, _ = ctx
    page = client.post("/applied/new", data={"title": "Barista", "company": "Cafe"})
    assert page.status_code == 200 and "Barista" in page.text and 'href="#"' not in page.text
    client.post("/applied/new", data={"title": "Baker", "company": "Bakery"})  # A second one with no link isn't a duplicate.
    with factory() as session:
        assert added(session, "Cafe").application.date_applied == TODAY and added(session, "Bakery")


@pytest.mark.parametrize("change, message", [
    ({"title": " "}, "Enter the job title"), ({"company": "!!"}, "Enter a company name"),
    ({"url": "javascript://alert(1)"}, "web address"), ({"portal": "not a link"}, "web address"),
    ({"pay_min": "lots"}, "Pay should be"), ({"date_applied": str(TODAY + timedelta(days=2))}, "future"),
    ({"stage_date": str(WEEK_AGO - timedelta(days=1))}, "before the date you applied"), ({"stage": "hired"}, "Choose a stage"),
])
def test_mistakes_are_explained_and_nothing_is_lost(ctx, change, message):
    client, factory, _ = ctx
    response = client.post("/applied/new", data={**FORM, **change})
    assert response.status_code == 400 and message in response.text and "Sent the data resume" in response.text
    with factory() as session:
        assert added(session) is None


def test_a_job_apply10_already_has_is_marked_applied(ctx):
    client, factory, _ = ctx
    with factory() as session:
        known = session.scalar(select(Job).where(Job.company == "Lumen Ledger"))
        total = session.scalar(select(func.count()).select_from(Job))
    data = {**FORM, "url": known.url, "title": "Typed differently", "company": "Lumen"}
    assert "already had this job" in client.post("/applied/new", data=data).text
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(Job)) == total
        assert session.get(Job, known.id).title == known.title and session.get(Application, known.id).stage == "assessment"
    assert "already on your Applied page" in client.post("/applied/new", data=data).text
    assert client.post(f"/applied/{known.id}/delete").status_code == 400  # Not added by hand.
    assert client.get(f"/applied/{known.id}/edit").status_code == 400


def test_refresh_keeps_it_and_merges_a_later_listing(ctx):
    client, factory, settings = ctx
    client.post("/applied/new", data=FORM)
    with factory() as session:
        ingest(session, [], settings)
        rescore_all(session, settings)
        job = added(session)
        assert job.status == "open" and job.application.applied
        raw = RawJob(source="greenhouse", source_id="9", title="Software Engineer Intern", company="Tiny Startup",
                     url="https://job-boards.greenhouse.io/tiny/jobs/9", location="Boston, MA", description="Python internship.")
        raw.scope = "greenhouse:tiny"
        ingest(session, [BoardResult("greenhouse:tiny", [raw])], settings)
        job_id = job.id
    with factory() as session:
        jobs = session.scalars(select(Job).where(Job.company == "Tiny Startup")).all()
        assert [j.id for j in jobs] == [job_id] and jobs[0].source == "greenhouse"
        assert jobs[0].application.stage == "assessment" and jobs[0].meta["found_via"] == "Career fair"
    assert client.get(f"/applied/{job_id}/edit").status_code == 400  # The board's details are used now.


def test_edit(ctx):
    client, factory, _ = ctx
    client.post("/applied/new", data=FORM)
    with factory() as session:
        job_id = added(session).id
    page = client.get(f"/applied/{job_id}/edit").text
    assert 'value="83200"' in page and "Delete application" in page
    earlier = WEEK_AGO - timedelta(days=3)
    change = {**FORM, "title": "Backend Intern", "found_via": "", "date_applied": str(earlier)}
    assert "Backend Intern" in client.post(f"/applied/{job_id}/edit", data=change).text
    with factory() as session:
        job = session.get(Job, job_id)
        assert "found_via" not in job.meta and job.meta["manual"] and job.application.stage == "assessment"
        assert job.application.events[0].happened_on == job.application.date_applied == earlier
        assert job.application.notes == "Sent the data resume"


def test_delete_removes_only_that_application(ctx):
    client, factory, _ = ctx
    client.post("/applied/new", data=FORM)
    with factory() as session:
        job_id = added(session).id
        session.add(CoverLetter(job_id=job_id, body="x", previous="", posting=""))
        session.commit()
        others = session.scalar(select(func.count()).select_from(Job)) - 1
    assert "Tiny Startup" not in client.post(f"/applied/{job_id}/delete").text
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(Job)) == others
        assert not session.scalars(select(StageEvent).where(StageEvent.job_id == job_id)).all()
        assert session.get(CoverLetter, job_id) is None and session.get(CompanyNote, "tiny startup") is not None
