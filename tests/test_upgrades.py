"""Top 10 grouping and caps, posting age, company-site links, restoring, stages and the stage migration."""
import csv
import io
import sqlite3
from datetime import date, timedelta

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db import _alembic_config, make_engine, make_session_factory, migrate
from app.demo import demo_settings, seed_demo
from app.enrich import make_target
from app.models import STATUS_CLOSED, STATUS_DISMISSED, STATUS_OPEN, Application, Job, JobLink
from app.refresh import enrich_missing, ingest, rescore_all
from app.scoring.engine import age_adjustment, score_job
from app.sources.base import BoardResult, RawJob
from app.sources.http import FetchError
from app.top10 import role_key, select_top
from app.web.routes import create_app


@pytest.fixture
def session(tmp_path):
    path = tmp_path / "up.db"
    migrate(path)
    engine = make_engine(path)
    with make_session_factory(engine)() as db:
        yield db
    engine.dispose()


def add_job(session, title="Software Engineer, New Grad", company="Acme", location="New York, NY", priority=50.0,
            status=STATUS_OPEN, filter_reason=None):
    key = f"{company}-{title}-{location}-{priority}"
    job = Job(source="test", source_id=key, title=title, company=company, url=f"https://e.com/{key}", url_key=key,
              dedupe_key=key, location=location, priority=priority, scores={}, meta={}, status=status,
              filter_reason=filter_reason)
    session.add(job)
    session.commit()
    return job


def titles(rows):
    return [row["job"].title for row in rows]


# --- Top 10 selection ---

def test_same_role_in_two_cities_is_one_row(session, settings):
    best = add_job(session, location="New York, NY", priority=80)
    other = add_job(session, location="Seattle, WA", priority=70)
    rows = select_top(session, settings)
    assert len(rows) == 1 and rows[0]["job"].id == best.id
    assert [o.id for o in rows[0]["also_in"]] == [other.id]


def test_city_in_parentheses_counts_as_same_role():
    assert role_key("Affirm", "Software Engineer, Early Career (NYC)") == role_key("Affirm", "Software Engineer, Early Career (SF)")
    assert role_key("Affirm", "Software Engineer (Backend)") != role_key("Affirm", "Software Engineer (Frontend)")


def test_extra_locations_are_counted_not_listed(session, settings):
    for index, city in enumerate(["Austin, TX", "Boston, MA", "Chicago, IL", "Denver, CO", "Miami, FL", "Dallas, TX"]):
        add_job(session, location=city, priority=80 - index)
    row = select_top(session, settings)[0]
    assert len(row["also_in"]) == 3 and row["more_locations"] == 2


def test_company_cap_lets_others_in(session, settings):
    for index in range(4):
        add_job(session, title=f"Role {index} Intern", company="Big", priority=90 - index)
    for index in range(10):
        add_job(session, title=f"Role {index} Intern", company=f"Other{index}", priority=50 - index)
    rows = select_top(session, settings)
    assert len(rows) == 10
    assert sum(1 for row in rows if row["job"].company == "Big") == 2


def test_cap_relaxes_when_list_would_be_short(session, settings):
    for index in range(5):
        add_job(session, title=f"Role {index} Intern", company="Big", priority=90 - index)
    assert len(select_top(session, settings)) == 5


def test_settings_can_turn_off_grouping_and_cap(session, settings):
    add_job(session, location="New York, NY", priority=80)
    add_job(session, location="Seattle, WA", priority=70)
    settings.raw["top10"] = {"group_same_role": False, "max_per_company": None}
    assert len(select_top(session, settings)) == 2


def test_applied_role_hides_its_other_cities(session, settings):
    applied = add_job(session, location="New York, NY", priority=80)
    other = add_job(session, location="Seattle, WA", priority=70)
    session.add(Application(job_id=applied.id, applied=True, date_applied=date.today()))
    session.commit()
    assert select_top(session, settings) == []
    session.get(Application, applied.id).applied = False
    session.commit()
    assert {o.id for o in select_top(session, settings)[0]["also_in"]} == {other.id}


def test_dismissed_role_hides_its_other_cities(session, settings):
    add_job(session, location="New York, NY", priority=80, status=STATUS_DISMISSED)
    add_job(session, location="Seattle, WA", priority=70)
    assert select_top(session, settings) == []


def test_closed_and_filtered_jobs_are_excluded(session, settings):
    add_job(session, title="Closed Intern", status=STATUS_CLOSED)
    add_job(session, title="Filtered Intern", filter_reason="Requires 5+ years")
    add_job(session, title="Good Intern", priority=10)
    assert titles(select_top(session, settings)) == ["Good Intern"]


# --- Posting age ---

CFG = {"grace_days": 60, "full_penalty_days": 365, "max_penalty": 10}
TODAY = date(2026, 11, 5)


@pytest.mark.parametrize("age, expected", [(0, 0.0), (60, 0.0), (365, -10.0), (2000, -10.0)])
def test_age_penalty(age, expected):
    assert age_adjustment(TODAY - timedelta(days=age), CFG, TODAY)["adjustment"] == expected


def test_age_penalty_scales_between():
    adjustment = age_adjustment(TODAY - timedelta(days=212), CFG, TODAY)["adjustment"]
    assert -6 < adjustment < -4


def test_age_unknown_without_date_and_off_without_config():
    assert age_adjustment(None, CFG, TODAY)["unknown"] is True
    assert age_adjustment(TODAY, None, TODAY) is None


def test_old_posting_scores_lower_than_new_one(settings):
    args = dict(title="SWE", company="Acme", description=None, location=None, work_mode="unknown",
                salary_min=None, salary_max=None, settings=settings)
    new, _ = score_job(**args, date_posted=date.today())
    old, breakdown = score_job(**args, date_posted=date.today() - timedelta(days=1000))
    assert new == 50 and old == 40
    assert breakdown["posting_age"]["adjustment"] == -10


# --- Company-site Greenhouse links ---

GOOD_TEXT = "Requires 0-2 years of experience. Python. Salary range $100,000 - $120,000."


class FakeClient:
    def __init__(self, responses):
        self.responses, self.calls = responses, []

    def get_json(self, url, params=None, headers=None):
        self.calls.append(url)
        value = self.responses.get(url, FetchError("host: HTTP 404", 404))
        if isinstance(value, Exception):
            raise value
        return value


def test_make_target_guesses_boards():
    target = make_target(1, "Praetorian Security, Inc.", "https://www.praetorian.com/careers/?gh_jid=5386005003")
    assert target.ref.job_id == "5386005003"
    assert target.slugs == ("praetoriansecurity", "praetoriansecurityinc", "praetorian")


def test_make_target_handles_embed_without_board():
    target = make_target(1, "Acme", "https://boards.greenhouse.io/embed/job_app?token=123")
    assert target.ref.job_id == "123" and target.slugs == ("acme",)


def test_make_target_ignores_other_platforms():
    assert make_target(1, "Acme", "https://acme.wd1.myworkdayjobs.com/External/job/NY/SWE_R-1") is None
    assert make_target(1, "Acme", "https://acme.com/careers?gh_jid=abc") is None


def seed_listing(session, settings, url):
    raw = RawJob(source="simplify", source_id="s1", title="Software Engineer, New Grad", company="Acme Inc", url=url,
                 location="New York, NY", scope="simplify:r", meta={"level_hint": "new_grad"})
    ingest(session, [BoardResult("simplify:r", [raw])], settings)
    rescore_all(session, settings)


def test_company_site_link_tries_boards_until_one_answers(session, settings):
    seed_listing(session, settings, "https://careers.acmecorp.com/jobs?gh_jid=123")
    api = "https://boards-api.greenhouse.io/v1/boards/acmecorp/jobs/123"
    item = {"id": 123, "title": "Software Engineer, New Grad", "absolute_url": "https://careers.acmecorp.com/jobs?gh_jid=123",
            "location": {"name": "New York, NY"}, "content": GOOD_TEXT}
    client = FakeClient({api: item})
    assert enrich_missing(session, client, settings)["filled"] == 1
    assert client.calls[-1] == api and len(client.calls) == 3
    assert session.scalar(select(Job)).salary_min == 100_000


def test_no_board_found_is_marked_not_guessed(session, settings):
    seed_listing(session, settings, "https://careers.acmecorp.com/jobs?gh_jid=123")
    assert enrich_missing(session, FakeClient({}), settings)["not_found"] == 1
    assert session.scalar(select(Job)).description is None


def test_outage_while_guessing_retries_later(session, settings):
    seed_listing(session, settings, "https://careers.acmecorp.com/jobs?gh_jid=123")
    api = "https://boards-api.greenhouse.io/v1/boards/acme/jobs/123"
    assert enrich_missing(session, FakeClient({api: FetchError("host: HTTP 503", 503)}), settings)["failed"] == 1
    assert "enrich_not_found" not in session.scalar(select(Job)).meta


# --- Web: restore and stages ---

@pytest.fixture
def ctx(tmp_path, settings):
    path = tmp_path / "web.db"
    migrate(path)
    engine = make_engine(path)
    factory = make_session_factory(engine)
    load = lambda: demo_settings(settings)  # noqa: E731
    with factory() as db:
        seed_demo(db, load())
    yield TestClient(create_app(factory, load, manager=None, demo=True), base_url="http://127.0.0.1"), factory
    engine.dispose()


def best(factory):
    with factory() as db:
        return db.scalar(select(Job).where(Job.status == STATUS_OPEN).order_by(Job.priority.desc()))


def test_grouped_row_shows_other_city(ctx):
    client, _ = ctx
    page = client.get("/").text
    assert "Also:" in page and "Seattle, WA" in page
    assert page.count('class="job-row"') == 10


def test_breakdown_shows_posting_age(ctx):
    client, _ = ctx
    assert "Posting age" in client.get("/").text


def test_dismiss_offers_undo_and_undo_restores(ctx):
    client, factory = ctx
    job = best(factory)
    board = client.post(f"/jobs/{job.id}/dismiss").text
    assert f"/jobs/{job.id}/restore" in board and "Undo" in board
    board = client.post(f"/jobs/{job.id}/restore").text
    assert f'id="why-{job.id}"' in board and "Undo" not in board


def test_dismissed_page_restores(ctx):
    client, factory = ctx
    job = best(factory)
    client.post(f"/jobs/{job.id}/dismiss")
    assert job.title in client.get("/dismissed").text
    assert client.post(f"/dismissed/{job.id}/restore").text == ""
    assert job.title not in client.get("/dismissed").text
    with factory() as db:
        assert db.get(Job, job.id).status == STATUS_OPEN


def test_restore_of_gone_job_comes_back_closed(ctx):
    client, factory = ctx
    job = best(factory)
    with factory() as db:
        db.add(JobLink(job_id=job.id, source="greenhouse", source_id="x", scope="greenhouse:x", active=False))
        db.commit()
    client.post(f"/jobs/{job.id}/dismiss")
    client.post(f"/dismissed/{job.id}/restore")
    with factory() as db:
        assert db.get(Job, job.id).status == STATUS_CLOSED


def test_restore_ignores_a_job_that_is_not_dismissed(ctx):
    client, factory = ctx
    job = best(factory)
    client.post(f"/dismissed/{job.id}/restore")
    with factory() as db:
        assert db.get(Job, job.id).status == STATUS_OPEN


def test_stage_saves_counts_and_exports(ctx):
    client, factory = ctx
    job = best(factory)
    client.post(f"/jobs/{job.id}/applied")
    response = client.post(f"/applied/{job.id}/stage", data={"stage": "interview"})
    assert "Saved" in response.text and "1 Interview" in response.text and 'hx-swap-oob="true"' in response.text
    page = client.get("/applied").text
    assert "1 Interview" in page and 'value="interview" selected' in page
    rows = list(csv.DictReader(io.StringIO(client.get("/applied.csv").content.decode("utf-8-sig"))))
    assert {row["stage"] for row in rows} == {"Interview", "Applied"}


def test_unknown_stage_rejected(ctx):
    client, factory = ctx
    job = best(factory)
    client.post(f"/jobs/{job.id}/applied")
    assert client.post(f"/applied/{job.id}/stage", data={"stage": "hacked"}).status_code == 400
    assert client.post("/applied/99999/stage", data={"stage": "offer"}).status_code == 404


def test_uncheck_and_recheck_starts_stage_over_but_keeps_note(ctx):
    client, factory = ctx
    job = best(factory)
    client.post(f"/jobs/{job.id}/applied")
    client.post(f"/applied/{job.id}/stage", data={"stage": "rejected"})
    client.post(f"/applied/{job.id}/notes", data={"notes": "keep me"})
    assert 'id="stage-counts"' in client.post(f"/applied/{job.id}/uncheck").text
    client.post(f"/jobs/{job.id}/applied")
    with factory() as db:
        application = db.get(Application, job.id)
        assert application.stage == "applied" and application.notes == "keep me"


# --- Migration ---

def test_stage_migration_keeps_existing_applications_and_backs_up(tmp_path):
    path = tmp_path / "old.db"
    command.upgrade(_alembic_config(path), "0001")
    conn = sqlite3.connect(path)
    conn.execute(
        "insert into jobs (id, source, source_id, title, company, url, url_key, dedupe_key, work_mode, meta, scores, priority, first_seen, last_seen, status) "
        "values (1, 's', '1', 'SWE', 'Acme', 'https://e.com', 'k', 'd', 'unknown', '{}', '{}', 50, '2026-01-01', '2026-01-01', 'open')"
    )
    conn.execute("insert into applications (job_id, applied, date_applied, notes) values (1, 1, '2026-11-01', 'real note')")
    conn.commit()
    conn.close()

    migrate(path)

    conn = sqlite3.connect(path)
    row = conn.execute("select applied, date_applied, notes, stage from applications").fetchone()
    conn.close()
    assert row == (1, "2026-11-01", "real note", "applied")
    backups = list((tmp_path / "backups").glob("old-*.db"))
    assert len(backups) == 1
    conn = sqlite3.connect(backups[0])
    assert conn.execute("select notes from applications").fetchone() == ("real note",)
    conn.close()


# --- company_ratings.csv formats ---

def test_ratings_accept_tabs_commas_and_mixed_rows(tmp_path):
    from app.config import load_ratings

    path = tmp_path / "ratings.csv"
    path.write_text(
        "company,wlb_score,reputation_score\nMicrosoft\t8.5\t9\nStripe, Inc.\t7\t\nFigma,6,8\nAnsys (Synopsys)\t8\t7.5\nBad\tabc\t99\nOnly\n",
        encoding="utf-8",
    )
    ratings = load_ratings(path)
    assert (ratings["microsoft"].wlb, ratings["microsoft"].reputation) == (8.5, 9)
    assert (ratings["stripe"].wlb, ratings["stripe"].reputation) == (7, None)
    assert ratings["figma"].reputation == 8
    assert ratings["ansys"].wlb == 8
    assert (ratings["bad"].wlb, ratings["bad"].reputation) == (None, None)
    assert "only" not in ratings


# --- Priority companies (FAANG+) ---

def favor(settings, *names, rank_first=True):
    settings.raw["priority_companies"] = {"rank_first": rank_first, "label": "FAANG+", "companies": list(names)}


def test_priority_companies_rank_first_in_score_order(session, settings):
    favor(settings, "Google", "Meta")
    add_job(session, title="Top Intern", company="Startup", priority=95)
    add_job(session, title="G Intern", company="Google", priority=55)
    add_job(session, title="M Intern", company="Meta, Inc.", priority=60)
    rows = select_top(session, settings)
    assert titles(rows) == ["M Intern", "G Intern", "Top Intern"]
    assert [row["priority_label"] for row in rows] == ["FAANG+", "FAANG+", None]
    assert rows[0]["job"].priority == 60  # The score itself is unchanged.


def test_priority_companies_keep_the_per_company_cap(session, settings):
    favor(settings, "Amazon")
    for index in range(5):
        add_job(session, title=f"A{index} Intern", company="Amazon", priority=60 - index)
    for index in range(10):
        add_job(session, title=f"O{index} Intern", company=f"Other{index}", priority=90 - index)
    rows = select_top(session, settings)
    assert titles(rows)[:2] == ["A0 Intern", "A1 Intern"]
    assert sum(1 for row in rows if row["job"].company == "Amazon") == 2


def test_priority_companies_still_respect_filters_and_history(session, settings):
    favor(settings, "Apple")
    add_job(session, title="Closed Intern", company="Apple", status=STATUS_CLOSED)
    add_job(session, title="Senior Engineer", company="Apple", filter_reason="Senior title (Senior)")
    applied = add_job(session, title="Applied Intern", company="Apple")
    session.add(Application(job_id=applied.id, applied=True, date_applied=date.today()))
    session.commit()
    add_job(session, title="Other Intern", company="Other", priority=10)
    assert titles(select_top(session, settings)) == ["Other Intern"]


def test_priority_ranking_can_be_turned_off(session, settings):
    favor(settings, "Google", rank_first=False)
    add_job(session, title="Top Intern", company="Startup", priority=95)
    add_job(session, title="G Intern", company="Google", priority=55)
    assert titles(select_top(session, settings)) == ["Top Intern", "G Intern"]


def test_config_lists_faang_plus(settings):
    from app.top10 import priority_companies

    names = priority_companies(settings)
    assert {"meta", "apple", "amazon", "netflix", "google", "microsoft", "nvidia"} <= names


def test_board_shows_priority_label(ctx):
    client, _ = ctx
    assert "FAANG+" not in client.get("/").text  # The demo has no priority companies.
