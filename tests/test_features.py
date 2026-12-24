"""Stage history, follow-ups, calendar, Insights, browse, filtered, companies, weights, schedule and Workday."""
import csv
import io
from datetime import date, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config import save_weights
from app.db import make_engine, make_session_factory, migrate
from app.demo import demo_settings, seed_demo
from app.models import Application, AppState, CompanyNote, Job, RefreshRun, StageEvent, utcnow
from app.notify import new_jobs_message
from app.refresh import RefreshManager, new_high_jobs, reason_group
from app.scoring.engine import reweigh
from app.sources.base import BoardResult, PartialJobs, RawJob
from app.sources.http import FetchError, _raise_if_blocked
from app.sources.workday import fetch_site, parse_detail, parse_site
from app.top10 import select_top
from app.tracking import follow_up_status, insights, interviews_ics, record_stage, skill_gaps
from app.web import routes


@pytest.fixture
def ctx(tmp_path, settings):
    path = tmp_path / "web.db"
    migrate(path)
    engine = make_engine(path)
    factory = make_session_factory(engine)
    load = lambda: demo_settings(settings)  # noqa: E731
    with factory() as session:
        seed_demo(session, load())
    yield TestClient(create(factory, load), base_url="http://127.0.0.1"), factory
    engine.dispose()


def create(factory, load, demo=True):
    return routes.create_app(factory, load, manager=None, demo=demo)


def best_job(factory):
    with factory() as session:
        return session.scalar(select(Job).where(Job.status == "open").order_by(Job.priority.desc()))


def application(stage="applied", applied_on=date(2026, 11, 1), events=(), **extra):
    app = Application(job_id=1, applied=True, date_applied=applied_on, **{"notes": "", **extra})
    record_stage(app, "applied", applied_on)
    for name, on in events:
        record_stage(app, name, on)
    return app


# ---------- Tracking ----------

def test_record_stage_keeps_history_and_skips_repeats():
    app = application(events=[("interview", date(2026, 11, 10)), ("interview", date(2026, 11, 12))])
    assert [(e.stage, e.happened_on) for e in app.events] == [
        ("applied", date(2026, 11, 1)), ("interview", date(2026, 11, 10))]
    assert app.stage == "interview"


def test_follow_up_nudges():
    today = date(2026, 11, 30)
    assert follow_up_status(application(applied_on=today - timedelta(days=5)), None, today) is None
    assert follow_up_status(application(applied_on=today - timedelta(days=20)), None, today)["kind"] == "follow"
    assert follow_up_status(application(applied_on=today - timedelta(days=40)), None, today)["kind"] == "ghosted"
    # A follow-up resets the clock, a closed stage never nudges, and a scheduled interview waits.
    assert follow_up_status(application(applied_on=today - timedelta(days=40),
                                        last_follow_up=today - timedelta(days=2)), None, today) is None
    assert follow_up_status(application(applied_on=today - timedelta(days=40),
                                        events=[("rejected", today - timedelta(days=30))]), None, today) is None
    assert follow_up_status(application(applied_on=today - timedelta(days=40),
                                        interview_at=datetime(2026, 12, 3, 10)), None, today) is None
    assert follow_up_status(application(applied_on=today - timedelta(days=8)), {"nudge_days": 7}, today)


def test_interview_calendar_escapes_and_folds():
    app = application(interview_at=datetime(2026, 12, 3, 14, 30), notes="Bring; notes, here")
    app.job = Job(id=7, title="Engineer, New Grad " + "x" * 80, company="Acme", url="https://a.co/j")
    body = interviews_ics([app, application()])
    assert body.count("BEGIN:VEVENT") == 1
    assert "DTSTART:20261203T143000" in body and "DTEND:20261203T153000" in body
    assert "Bring\\; notes\\, here" in body
    assert all(len(line.encode()) <= 75 for line in body.split("\r\n"))


def test_insights_counts_any_stage_ever_reached():
    rows = []
    for i, events in enumerate([[], [("interview", date(2026, 11, 8)), ("rejected", date(2026, 11, 20))],
                                [("assessment", date(2026, 11, 4))]]):
        app = application(events=events, priority_at_apply=80 if i else 40)
        app.job = Job(id=i, title="t", company="Google" if i == 1 else "Acme", source="greenhouse", work_mode="remote",
                      priority=0)
        rows.append(app)
    stats = insights(rows, {"badges": {"high": 70, "medium": 55}}, {"google"}, today=date(2026, 11, 30))
    assert dict(stats["funnel"]) == {"Applied": 3, "Heard back": 2, "Assessment or later": 2, "Interview": 1, "Offer": 0}
    assert stats["median_response_days"] == 5
    by_badge = {r.group: r for r in dict(stats["breakdowns"])["Score when you applied"]}
    assert by_badge["High"].applied == 2 and by_badge["High"].heard == 2 and by_badge["Low"].heard == 0
    assert sum(n for _, n in stats["weekly"]) == 3


def test_skill_gaps():
    scores = [{"experience_fit": {"missing": ["Go", "AWS"]}}, {"experience_fit": {"missing": ["Go"]}}, {}, None]
    assert skill_gaps(scores) == [("Go", 2), ("AWS", 1)]


def test_breakdown_saves_matched_and_missing(ctx):
    _, factory = ctx
    with factory() as session:
        job = session.scalar(select(Job).where(Job.company == "Tidepool Systems"))
        assert "Go" in job.scores["experience_fit"]["missing"]
        assert "Python" in job.scores["experience_fit"]["matched"]


# ---------- Weights ----------

def test_reweigh_matches_stored_priority(ctx):
    _, factory = ctx
    with factory() as session:
        for job in session.scalars(select(Job)):
            weights = {"work_life_balance": 35, "salary": 25, "experience_fit": 20, "reputation": 12, "location": 8}
            assert reweigh(job.scores, weights) == pytest.approx(job.priority, abs=0.15)


def test_preview_weights_change_order_without_saving(ctx, settings):
    _, factory = ctx
    with factory() as session:
        before = [r["job"].id for r in select_top(session, demo_settings(settings))]
        pay_only = {"work_life_balance": 0, "salary": 100, "experience_fit": 0, "reputation": 0, "location": 0}
        preview = select_top(session, demo_settings(settings), pay_only)
        assert [r["job"].id for r in preview] != before
        assert preview[0]["job"].company == "Harbor Robotics"  # Highest pay in the demo.
        assert [r["job"].id for r in select_top(session, demo_settings(settings))] == before


def test_save_weights_keeps_comments(tmp_path):
    (tmp_path / "config.yaml").write_text(
        "# top\nweights:\n  salary: 25   # pay\n  location: 8\n\nbadges:\n  high: 70\n", encoding="utf-8")
    save_weights({"salary": 40, "location": 12.5}, tmp_path)
    assert (tmp_path / "config.yaml").read_text(encoding="utf-8") == (
        "# top\nweights:\n  salary: 40   # pay\n  location: 12.5\n\nbadges:\n  high: 70\n")
    with pytest.raises(ValueError):
        save_weights({"nope": 1}, tmp_path)


def test_tune_pages(ctx, monkeypatch, settings):
    client, factory = ctx
    assert "Scoring weights" in client.get("/tune").text
    preview = client.post("/tune/preview", data={"salary": 100, "work_life_balance": 0, "experience_fit": 0,
                                                 "reputation": 0, "location": 0}).text
    assert "with these weights" in preview and 'id="out-salary"' in preview
    assert client.post("/tune/preview", data={"salary": "nan"}).status_code == 400
    assert client.post("/tune/save", data={"salary": 50}).status_code == 400  # Off in demo mode.

    saved = {}
    monkeypatch.setattr(routes, "save_weights", lambda weights: saved.update(weights))
    real = routes.create_app(factory, lambda: demo_settings(settings), manager=None, demo=False)
    response = TestClient(real, base_url="http://127.0.0.1").post("/tune/save", data={"salary": 50}, follow_redirects=False)
    assert response.status_code == 303 and saved["salary"] == 50 and saved["location"] == 8


# ---------- Web ----------

def test_applied_flow_records_history_and_calendar(ctx):
    client, factory = ctx
    job = best_job(factory)
    interview = (datetime.now() + timedelta(days=7)).replace(hour=14, minute=30, second=0, microsecond=0)
    client.post(f"/jobs/{job.id}/applied")
    fragment = client.post(f"/applied/{job.id}/stage", data={"stage": "interview"}).text
    assert 'id="next-' in fragment and "hx-swap-oob" in fragment
    client.post(f"/applied/{job.id}/interview", data={"interview_at": f"{interview:%Y-%m-%dT%H:%M}"})
    assert client.post(f"/applied/{job.id}/interview", data={"interview_at": "soon"}).status_code == 400
    with factory() as session:
        app = session.get(Application, job.id)
        assert [e.stage for e in app.events] == ["applied", "interview"]
        assert app.interview_at == interview and app.priority_at_apply == job.priority
    ics = client.get(f"/applied/{job.id}/interview.ics")
    assert ics.headers["content-type"].startswith("text/calendar") and f"DTSTART:{interview:%Y%m%dT%H%M%S}" in ics.text
    assert "BEGIN:VEVENT" in client.get("/interviews.ics").text
    page = client.get("/applied").text
    assert "History" in page and "Coming up" in page
    data = list(csv.DictReader(io.StringIO(client.get("/applied.csv").content.decode("utf-8-sig"))))
    row = next(r for r in data if r["title"] == job.title)
    assert row["stage_history"].startswith("Applied") and "Interview" in row["stage_history"]


def test_follow_up_shows_and_clears(ctx):
    client, factory = ctx
    with factory() as session:
        app = session.scalar(select(Application))
        app.date_applied = date.today() - timedelta(days=20)
        for event in app.events:
            event.happened_on = app.date_applied
        session.commit()
        job_id = app.job_id
    assert "could use a follow-up" in client.get("/").text
    assert "Follow up?" in client.get("/applied?show=follow").text
    assert "Follow up?" not in client.post(f"/applied/{job_id}/followed-up").text
    assert "could use a follow-up" not in client.get("/").text


def test_new_badge_marks_jobs_since_last_visit(ctx):
    client, factory = ctx
    assert 'class="badge new"' not in client.get("/").text  # The first visit has nothing to compare with.
    with factory() as session:
        long_ago = (utcnow() - timedelta(hours=2)).isoformat()
        session.get(AppState, "visit_prev").value = long_ago
        session.get(AppState, "visit_last").value = long_ago
        job = session.scalar(select(Job).where(Job.status == "open").order_by(Job.priority.desc()))
        job.first_seen = utcnow() - timedelta(minutes=5)
        for other in session.scalars(select(Job).where(Job.id != job.id)):
            other.first_seen = utcnow() - timedelta(days=3)
        session.commit()
    page = client.get("/").text
    assert page.count('class="badge new"') == 1
    assert client.get("/jobs?new=true").text.count('class="job-row"') == 1


def test_browse_filters_sorts_and_acts_in_place(ctx):
    client, factory = ctx
    page = client.get("/jobs").text
    assert page.count('class="job-row"') == 15
    assert client.get("/jobs?q=northwind").text.count('class="job-row"') == 2
    assert client.get("/jobs?mode=remote&level=high").text.count('class="job-row"') >= 1
    assert "Harbor Robotics" in client.get("/jobs?sort=pay").text.split('class="job-row"')[1]
    job = best_job(factory)
    assert "Undo" in client.post(f"/browse/{job.id}/dismiss").text
    assert 'class="job-row"' in client.post(f"/browse/{job.id}/restore").text
    assert "See Applied" in client.post(f"/browse/{job.id}/applied").text
    assert f'id="why-{job.id}"' not in client.get("/jobs").text


def test_browse_remembers_filters_until_cleared(ctx):
    client, _ = ctx
    form = "/jobs?q=northwind&loc=&level=&mode=&sort=pay&fill=true"
    client.get(form)
    client.get("/answers")
    back = client.get("/jobs")
    assert back.text == client.get(form).text
    assert dict(back.url.params) == {"q": "northwind", "sort": "pay", "fill": "true"}

    # Shortcuts from the Top 10 show their own list and leave the saved filters alone.
    assert client.get("/jobs?sort=score").text.count('class="job-row"') == 15
    client.get("/jobs?new=true")
    assert client.get("/jobs").url.params["q"] == "northwind"

    assert 'href="/jobs?q="' in back.text
    client.get("/jobs?q=")
    cleared = client.get("/jobs")
    assert not cleared.url.query and cleared.text.count('class="job-row"') == 15


def test_filtered_page_groups_reasons(ctx):
    client, factory = ctx
    with factory() as session:
        session.add(RefreshRun(finished_at=utcnow(), dropped={
            "counts": {"Requires N+ years": 3},
            "examples": [{"title": "Engineer II", "company": "Acme", "url": "https://a.co/1", "location": None,
                          "reason": "Requires 3+ years", "group": "Requires N+ years"}]}))
        session.commit()
    page = client.get("/filtered").text
    assert "Requires N+ years" in page and "Engineer II" in page
    assert "Engineer II" not in client.get("/filtered?reason=Senior%20title").text
    assert reason_group("Senior title (staff)") == "Senior title"


def test_company_notes(ctx):
    client, factory = ctx
    assert client.get("/company?name=Nobody%20Inc").status_code == 404
    assert "Saved" in client.post("/company/notes", data={"name": "Northwind Health", "notes": "Loop: 3 rounds",
                                                          "contacts": "Sam, recruiter"}).text
    page = client.get("/company?name=northwind%20health").text
    assert "Loop: 3 rounds" in page and "Sam, recruiter" in page
    assert "badge noted" in client.get("/").text
    assert client.get("/companies?q=north").text.count("/company?name=") == 1
    with factory() as session:
        assert session.scalar(select(CompanyNote)).company == "Northwind Health"


def test_insights_page(ctx):
    client, factory = ctx
    page = client.get("/insights").text
    assert "How far your applications get" in page and "Skills your jobs ask for" in page and "Go" in page


def test_new_pages_escape_scraped_text(ctx):
    client, factory = ctx
    with factory() as session:
        job = session.scalar(select(Job).where(Job.status == "open"))
        job.company = "<script>alert(1)</script>"
        session.commit()
    for url in ("/jobs", "/companies", "/company?name=%3Cscript%3Ealert(1)%3C/script%3E"):
        assert "<script>alert(1)" not in client.get(url).text


# ---------- Refresh schedule and notifications ----------

def test_schedule_due_time(ctx, settings):
    _, factory = ctx
    settings.raw = {**settings.raw, "auto_refresh": {"every_hours": 6}}
    manager = RefreshManager(factory, lambda: settings, list)
    assert manager.due_at() == manager._opened_at + timedelta(minutes=1)  # Never refreshed.
    finished = utcnow() - timedelta(hours=1)
    with factory() as session:
        session.add(RefreshRun(finished_at=finished))
        session.commit()
    assert manager.due_at() == finished + timedelta(hours=6)
    settings.raw["auto_refresh"]["every_hours"] = 0
    assert manager.due_at() is None


def test_new_high_jobs_and_message(ctx, settings):
    _, factory = ctx
    with factory() as session:
        found = new_high_jobs(session, demo_settings(settings), utcnow() - timedelta(days=1))
        assert found and all(j.priority >= 70 for j in found)
        assert not new_high_jobs(session, demo_settings(settings), utcnow() + timedelta(days=1))
    title, body = new_jobs_message([("A", "X"), ("B", "Y"), ("C", "Z"), ("D", "W")])
    assert title == "Apply10: 4 new High-priority jobs" and body.endswith("and 1 more")


# ---------- Partial boards and Workday ----------

def test_partial_board_adds_jobs_but_closes_nothing(tmp_path, settings):
    from app.refresh import ingest

    path = tmp_path / "p.db"
    migrate(path)
    engine = make_engine(path)
    raw = lambda i: RawJob(source="greenhouse", source_id=str(i), title="Software Engineer Intern",  # noqa: E731
                           company="Acme", url=f"https://boards.greenhouse.io/acme/jobs/{i}",
                           location=["Seattle, WA", "Austin, TX"][i - 1], scope="greenhouse:acme",
                           description="Python. Internship.")
    with make_session_factory(engine)() as session:
        ingest(session, [BoardResult("greenhouse:acme", [raw(1), raw(2)])], settings)
        ingest(session, [BoardResult("greenhouse:acme", [raw(1)], partial=True)], settings)
        assert {j.status for j in session.scalars(select(Job))} == {"open"}
        ingest(session, [BoardResult("greenhouse:acme", [raw(1)])], settings)
        assert sorted(j.status for j in session.scalars(select(Job))) == ["open", "possibly_closed"]
    engine.dispose()


def test_workday_site_urls():
    assert parse_site("https://acme.wd5.myworkdayjobs.com/en-US/External") == ("acme.wd5.myworkdayjobs.com", "acme", "External")
    assert parse_site("https://acme.wd5.myworkdayjobs.com/Careers/job/x") == ("acme.wd5.myworkdayjobs.com", "acme", "Careers")
    assert parse_site("http://acme.wd5.myworkdayjobs.com/External") is None
    assert parse_site("https://evil.example/External") is None


class FakeWorkday:
    def __init__(self, total=2):
        self.total = total
        self.details = 0

    def post_json(self, url, body):
        assert url.endswith("/wday/cxs/acme/External/jobs")
        if body["offset"] >= self.total:
            return {"total": self.total, "jobPostings": []}
        postings = [{"title": "Software Engineer, New Grad", "externalPath": "/job/Remote/SWE_R1"},
                    {"title": "Senior Staff Engineer", "externalPath": "/job/Remote/Staff_R2"}]
        return {"total": self.total, "jobPostings": postings[: self.total - body["offset"]]}

    def get_json(self, url):
        self.details += 1
        return {"jobPostingInfo": {
            "title": "Software Engineer, New Grad", "jobReqId": "R1", "jobDescription": "<p>Python and <b>SQL</b>.</p>",
            "location": "Remote, USA", "additionalLocations": ["Austin, TX"], "startDate": "2026-11-20",
            "externalUrl": "https://acme.wd5.myworkdayjobs.com/External/job/Remote/SWE_R1", "remoteType": "Remote",
            "country": {"descriptor": "United States of America"}}}


def test_workday_fetch_skips_senior_titles(settings):
    settings.raw["fetch"] = {**settings.fetch, "workday_search_terms": ["new grad"]}
    client = FakeWorkday()
    jobs = fetch_site(client, settings, "Acme", "https://acme.wd5.myworkdayjobs.com/External")
    assert not isinstance(jobs, PartialJobs) and client.details == 1
    job = jobs[0]
    assert (job.source, job.source_id, job.work_mode, job.date_posted) == ("workday", "R1", "remote", date(2026, 11, 20))
    assert job.location == "Remote, USA; Austin, TX" and job.description == "Python and SQL ."
    assert "country" not in job.meta  # Several locations, so the country isn't trusted.


def test_workday_fetch_marks_truncated_results_partial(settings):
    settings.raw["fetch"] = {**settings.fetch, "workday_search_terms": ["intern"], "workday_max_pages": 1}
    jobs = fetch_site(FakeWorkday(total=500), settings, "Acme", "https://acme.wd5.myworkdayjobs.com/External")
    assert isinstance(jobs, PartialJobs)


def test_workday_detail_country():
    job = parse_detail({"title": "SWE", "id": "x", "country": {"descriptor": "Canada"}}, "Acme", "https://a")
    assert job.meta == {"country": "Canada"} and job.url == "https://a"


def test_bot_check_is_not_retried():
    page = httpx.Response(429, headers={"content-type": "text/html"}, text="<h1>Security Check</h1> Enable JavaScript")
    with pytest.raises(FetchError, match="security check"):
        _raise_if_blocked("acme.wd5.myworkdayjobs.com", page)
    _raise_if_blocked("x", httpx.Response(429, headers={"content-type": "application/json"}, text="{}"))


# ---------- Migration ----------

def test_migration_backfills_history(tmp_path):
    from alembic import command

    from app.db import _alembic_config

    path = tmp_path / "old.db"
    cfg = _alembic_config(path)
    command.upgrade(cfg, "0002")
    engine = make_engine(path)
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "INSERT INTO jobs (id, source, source_id, title, company, url, url_key, dedupe_key, work_mode, meta, scores,"
            " priority, first_seen, last_seen, status) VALUES (1, 'x', '1', 'SWE', 'Acme', 'u', 'u', 'd', 'remote', '{}',"
            " '{}', 77, '2026-11-01', '2026-11-01', 'open')")
        conn.exec_driver_sql("INSERT INTO applications (job_id, applied, date_applied, notes, stage)"
                             " VALUES (1, 1, '2026-11-02', '', 'interview')")
    engine.dispose()
    migrate(path)
    engine = make_engine(path)
    with make_session_factory(engine)() as session:
        app = session.get(Application, 1)
        assert [e.stage for e in app.events] == ["applied", "interview"]
        assert app.events[0].happened_on == date(2026, 11, 2) and app.priority_at_apply == 77
        assert session.scalar(select(StageEvent).where(StageEvent.stage == "interview")).happened_on == date.today()
    engine.dispose()
