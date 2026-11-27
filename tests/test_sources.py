"""Parsers run against trimmed real responses, except Adzuna and USAJOBS, which follow their docs."""
import json
from pathlib import Path

from app.sources import adzuna, all_sources, ashby, greenhouse, lever, simplify, usajobs
from app.sources.base import Board, Source, clean_html, infer_work_mode, normalize_work_mode, parse_date, run_sources

SAMPLES = Path(__file__).parent / "samples"


def sample(name):
    return json.loads((SAMPLES / f"{name}.json").read_text(encoding="utf-8"))


def assert_valid(job):
    assert job.source_id and job.title and job.company
    assert job.url.startswith("http")
    assert job.date_posted is not None


def test_greenhouse():
    jobs = greenhouse.parse_board(sample("greenhouse"), "Stripe")
    assert len(jobs) == 2
    for job in jobs:
        assert_valid(job)
        assert "<" not in (job.description or "")[:300]  # Escaped HTML was cleaned.


def test_lever():
    jobs = lever.parse_board(sample("lever"), "Spotify")
    assert len(jobs) == 2
    for job in jobs:
        assert_valid(job)
        assert job.description


def test_lever_salary_range():
    item = {
        "id": "1", "text": "SWE", "hostedUrl": "https://x.co",
        "salaryRange": {"min": 50, "max": 60, "currency": "USD", "interval": "per-hour-wage"},
    }
    job = lever.parse_board([item], "X")[0]
    assert (job.salary_min, job.salary_max) == (104_000, 124_800)
    item["salaryRange"]["currency"] = "EUR"
    assert lever.parse_board([item], "X")[0].salary_min is None


def test_ashby_structured_pay():
    jobs = ashby.parse_board(sample("ashby"), "Ramp")
    assert jobs
    for job in jobs:
        assert_valid(job)
        assert job.salary_min and job.salary_max >= job.salary_min
        assert job.work_mode in {"remote", "hybrid", "onsite", None}


def test_simplify_keeps_only_active():
    data = sample("simplify")
    assert sum(1 for item in data if item["active"]) == 1
    jobs = simplify.parse_listings(data, "new_grad")
    assert len(jobs) == 1
    assert_valid(jobs[0])
    assert jobs[0].meta["level_hint"] == "new_grad"


def test_adzuna_ignores_predicted_pay():
    data = {"results": [
        {"id": 1, "title": "<strong>SWE</strong>", "company": {"display_name": "A"},
         "location": {"display_name": "Austin, TX"}, "redirect_url": "https://a.co/1",
         "created": "2026-11-01T00:00:00Z", "description": "x", "salary_min": 90000, "salary_max": 90000,
         "salary_is_predicted": "1"},
        {"id": 2, "title": "SWE", "company": {"display_name": "B"}, "redirect_url": "https://a.co/2",
         "salary_min": 95000, "salary_max": 99000, "salary_is_predicted": "0"},
    ]}
    first, second = adzuna.parse_results(data)
    assert first.title == "SWE" and first.salary_min is None
    assert second.salary_min == 95000


def test_usajobs():
    data = {"SearchResult": {"SearchResultItems": [{"MatchedObjectId": "9", "MatchedObjectDescriptor": {
        "PositionTitle": "Computer Scientist", "OrganizationName": "NIST", "PositionURI": "https://usajobs.gov/9",
        "PositionLocationDisplay": "Gaithersburg, Maryland", "PublicationStartDate": "2026-10-01T00:00:00",
        "PositionRemuneration": [{"MinimumRange": "80000", "MaximumRange": "100000", "RateIntervalCode": "PA"}],
        "UserArea": {"Details": {"JobSummary": "Build things."}},
    }}]}}
    job = usajobs.parse_results(data)[0]
    assert job.salary_min == 80000 and job.company == "NIST" and job.description == "Build things."


def test_keyed_sources_skip_without_keys(settings, monkeypatch):
    for name in ("ADZUNA_APP_ID", "ADZUNA_APP_KEY", "USAJOBS_API_KEY", "USAJOBS_EMAIL"):
        monkeypatch.delenv(name, raising=False)
    assert adzuna.AdzunaSource().skip_reason(settings)
    assert usajobs.UsajobsSource().skip_reason(settings)
    assert len(all_sources()) == 6


def test_one_failed_board_does_not_stop_others(settings):
    class Mixed(Source):
        name = "mixed"

        def boards(self, client, cfg):
            def boom():
                raise RuntimeError("down")
            return [Board("mixed:bad", boom), Board("mixed:good", lambda: [])]

    results, _ = run_sources([Mixed()], None, settings)
    by_scope = {r.scope: r for r in results}
    assert by_scope["mixed:bad"].error == "down"
    assert by_scope["mixed:good"].error is None


def test_helpers():
    assert clean_html("&lt;p&gt;Hi &amp;amp; bye&lt;/p&gt;") == "Hi & bye"
    assert parse_date(1773104958).isoformat() == "2026-03-10"
    assert parse_date(1773104958000).isoformat() == "2026-03-10"
    assert parse_date("2026-03-10T01:02:03Z").isoformat() == "2026-03-10"
    assert parse_date("garbage") is None
    assert normalize_work_mode("On-site") == "onsite"


def test_work_mode_inference():
    assert infer_work_mode("hybrid", "Remote", None) == "hybrid"
    assert infer_work_mode(None, "Remote - US", None) == "remote"
    assert infer_work_mode(None, "Remote (Canada)", None) == "unknown"
    assert infer_work_mode(None, "NYC", "Hybrid roles can work from anywhere 4 weeks a year.") == "hybrid"
    assert infer_work_mode(None, "NYC", "This is not a remote role.") == "unknown"
    assert infer_work_mode(None, "NYC", "We are remote-first.") == "remote"
    assert infer_work_mode(None, "NYC", "We run hybrid cloud systems.") == "unknown"
    assert infer_work_mode(None, "NYC", "Build things.") == "unknown"
