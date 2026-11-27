from datetime import date, timedelta

import pytest
from sqlalchemy import select

from app.db import make_engine, make_session_factory, migrate
from app.enrich import AtsRef, ats_ref
from app.models import STATUS_DISMISSED, Application, Job
from app.refresh import enrich_missing, ingest, rescore_all
from app.sources.base import BoardResult, RawJob
from app.sources.http import FetchError

UUID = "9d46074e-4fa8-44ce-9b2e-59296f6bf2e9"
GH_URL = "https://boards.greenhouse.io/acme/jobs/123"
LEVER_URL = f"https://jobs.lever.co/acme/{UUID}"
ASHBY_URL = f"https://jobs.ashbyhq.com/acme/{UUID}/application"


@pytest.mark.parametrize(
    "url, expected",
    [
        (GH_URL + "?utm_source=Simplify", AtsRef("greenhouse", "acme", "123")),
        ("https://job-boards.greenhouse.io/acme/jobs/123", AtsRef("greenhouse", "acme", "123")),
        ("https://boards.greenhouse.io/embed/job_app?for=acme&token=123", AtsRef("greenhouse", "acme", "123")),
        (LEVER_URL + "/apply", AtsRef("lever", "acme", UUID)),
        (ASHBY_URL, AtsRef("ashby", "acme", UUID)),
        (f"https://jobs.ashbyhq.com/within.ai/{UUID}/application?embed=true", AtsRef("ashby", "within.ai", UUID)),
        ("https://www.acme.com/careers/?gh_jid=123", None),  # Company site, so the slug is unknown.
        ("https://acme.wd1.myworkdayjobs.com/External/job/NY/SWE_R-1", None),
        ("https://boards.greenhouse.io/acme", None),
        ("https://boards.greenhouse.io/../jobs/123", None),
        ("https://greenhouse.io.evil.example/acme/jobs/123", None),
        (None, None),
    ],
)
def test_ats_ref(url, expected):
    assert ats_ref(url) == expected


class FakeClient:
    """Answers by URL. An exception as the value is raised, and calls are recorded."""

    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def get_json(self, url, params=None, headers=None):
        self.calls.append(url)
        value = self.responses.get(url, FetchError("host: HTTP 404", 404))
        if isinstance(value, Exception):
            raise value
        return value


GH_API = "https://boards-api.greenhouse.io/v1/boards/acme/jobs/123"
LEVER_API = f"https://api.lever.co/v0/postings/acme/{UUID}"
ASHBY_API = "https://api.ashbyhq.com/posting-api/job-board/acme"
GOOD_TEXT = "Requires 0-2 years of experience. Python and SQL. Flexible hours. Salary range $100,000 - $120,000."
GH_ITEM = {"id": 123, "title": "Software Engineer, New Grad", "absolute_url": GH_URL,
           "location": {"name": "New York, NY"}, "first_published": "2026-10-01T00:00:00Z", "content": f"&lt;p&gt;{GOOD_TEXT}&lt;/p&gt;"}


@pytest.fixture
def session(tmp_path):
    path = tmp_path / "enrich.db"
    migrate(path)
    engine = make_engine(path)
    with make_session_factory(engine)() as db:
        yield db
    engine.dispose()


def listing(url=GH_URL, source_id="s1", title="Software Engineer, New Grad", location="New York, NY"):
    return RawJob(source="simplify", source_id=source_id, title=title, company="Acme", url=url, location=location,
                  scope="simplify:r", meta={"level_hint": "new_grad"})


def seed(session, settings, *raws):
    ingest(session, [BoardResult("simplify:r", list(raws))], settings)
    rescore_all(session, settings)


def only_job(session):
    return session.scalar(select(Job))


def test_greenhouse_fills_details_and_changes_score(session, settings):
    seed(session, settings, listing())
    before = only_job(session).scores["salary"]["unknown"]
    counts = enrich_missing(session, FakeClient({GH_API: GH_ITEM}), settings)
    rescore_all(session, settings)
    job = only_job(session)
    assert counts == {"filled": 1, "not_found": 0, "failed": 0}
    assert before is True and job.scores["salary"]["unknown"] is False
    assert job.description.startswith("Requires") and job.salary_min == 100_000
    assert job.source == "greenhouse"


def test_lever_details(session, settings):
    seed(session, settings, listing(LEVER_URL))
    item = {"id": UUID, "text": "Software Engineer, New Grad", "hostedUrl": LEVER_URL, "createdAt": 1773104958000,
            "categories": {"location": "New York, NY"}, "workplaceType": "hybrid", "descriptionPlain": GOOD_TEXT}
    assert enrich_missing(session, FakeClient({LEVER_API: item}), settings)["filled"] == 1
    assert only_job(session).work_mode == "hybrid"


def test_ashby_fetches_one_board_for_many_jobs(session, settings):
    other = "11111111-1111-1111-1111-111111111111"
    seed(session, settings, listing(ASHBY_URL), listing(f"https://jobs.ashbyhq.com/acme/{other}", "s2", "Data Engineer, New Grad"))
    board = {"jobs": [
        {"id": UUID, "title": "Software Engineer, New Grad", "jobUrl": ASHBY_URL, "location": "New York, NY", "descriptionPlain": GOOD_TEXT},
        {"id": other, "title": "Data Engineer, New Grad", "jobUrl": f"https://jobs.ashbyhq.com/acme/{other}", "location": "New York, NY", "descriptionPlain": GOOD_TEXT},
    ]}
    client = FakeClient({ASHBY_API: board})
    assert enrich_missing(session, client, settings)["filled"] == 2
    assert client.calls == [ASHBY_API]


def test_saved_posting_is_not_fetched_again(session, settings):
    seed(session, settings, listing())
    enrich_missing(session, FakeClient({GH_API: GH_ITEM}), settings)
    client = FakeClient({GH_API: GH_ITEM})
    assert enrich_missing(session, client, settings)["filled"] == 0
    assert client.calls == []


def test_not_found_waits_before_retrying(session, settings):
    seed(session, settings, listing())
    client = FakeClient({})
    assert enrich_missing(session, client, settings)["not_found"] == 1
    assert only_job(session).status == "open"  # Only Simplify's own listing decides closure.
    client.calls.clear()
    enrich_missing(session, client, settings)
    assert client.calls == []

    job = only_job(session)
    job.meta = {**job.meta, "enrich_not_found": (date.today() - timedelta(days=8)).isoformat()}
    session.commit()
    enrich_missing(session, client, settings)
    assert client.calls == [GH_API]


def test_outage_retries_next_refresh_and_changes_nothing(session, settings):
    seed(session, settings, listing())
    outage = FakeClient({GH_API: FetchError("host: HTTP 503", 503)})
    assert enrich_missing(session, outage, settings)["failed"] == 1
    job = only_job(session)
    assert job.status == "open" and job.description is None and "enrich_not_found" not in job.meta
    assert enrich_missing(session, FakeClient({GH_API: GH_ITEM}), settings)["filled"] == 1


def test_malformed_posting_does_not_stop_refresh(session, settings):
    seed(session, settings, listing())
    assert enrich_missing(session, FakeClient({GH_API: {"unexpected": True}}), settings)["failed"] == 1


def test_posting_requiring_too_much_experience_gets_filtered(session, settings):
    seed(session, settings, listing())
    item = {**GH_ITEM, "content": "Requires 5+ years of experience in Python."}
    enrich_missing(session, FakeClient({GH_API: item}), settings)
    rescore_all(session, settings)
    assert only_job(session).filter_reason == "Requires 5+ years"


def test_dismissed_jobs_are_skipped(session, settings):
    seed(session, settings, listing())
    only_job(session).status = STATUS_DISMISSED
    session.commit()
    client = FakeClient({GH_API: GH_ITEM})
    enrich_missing(session, client, settings)
    assert client.calls == []


def test_application_history_survives(session, settings):
    seed(session, settings, listing())
    job = only_job(session)
    session.add(Application(job_id=job.id, applied=True, date_applied=date(2026, 11, 1), notes="keep me"))
    session.commit()
    enrich_missing(session, FakeClient({GH_API: GH_ITEM}), settings)
    rescore_all(session, settings)
    assert session.get(Application, job.id).notes == "keep me"


def test_next_refresh_keeps_enriched_data_and_adds_no_duplicate(session, settings):
    seed(session, settings, listing())
    enrich_missing(session, FakeClient({GH_API: GH_ITEM}), settings)
    counts = ingest(session, [BoardResult("simplify:r", [listing(title="Renamed By Curator, New Grad")])], settings)
    job = only_job(session)
    assert counts["new"] == 0
    assert job.description.startswith("Requires") and job.title == "Software Engineer, New Grad"
    assert job.status == "open"


def test_setting_turns_it_off(session, settings):
    seed(session, settings, listing())
    settings.fetch["enrich"] = False
    client = FakeClient({GH_API: GH_ITEM})
    enrich_missing(session, client, settings)
    assert client.calls == []
