import pytest

from app.dedupe import dedupe_key, normalize_company, normalize_location, normalize_title, url_key


@pytest.mark.parametrize(
    "name, expected",
    [("Stripe, Inc.", "stripe"), ("Stripe", "stripe"), ("Grafana Labs", "grafana"), ("Acme Technologies LLC", "acme")],
)
def test_company(name, expected):
    assert normalize_company(name) == expected


def test_title_ignores_punctuation_and_case():
    assert normalize_title("Software Engineer, Intern") == normalize_title("software engineer - intern")
    assert normalize_title("Software Engineering Internship") == "software engineering intern"


def test_location_ignores_state_format_and_order():
    assert normalize_location("Austin, TX") == normalize_location("Austin, Texas, US")
    assert normalize_location("Seattle, WA; Austin, TX") == normalize_location("Austin, TX | Seattle, WA")


def test_same_job_across_sources_shares_a_key():
    assert dedupe_key("Stripe, Inc.", "Software Engineer, Intern", "New York, NY") == dedupe_key(
        "Stripe", "Software Engineer - Intern", "New York, New York, US"
    )


def test_different_locations_are_different_jobs():
    assert dedupe_key("Stripe", "SWE", "New York, NY") != dedupe_key("Stripe", "SWE", "Seattle, WA")


@pytest.mark.parametrize(
    "a, b",
    [
        ("https://job-boards.greenhouse.io/stripe/jobs/123?utm_source=Simplify", "https://stripe.com/jobs/search?gh_jid=123"),
        ("https://boards.greenhouse.io/stripe/jobs/123", "https://job-boards.greenhouse.io/stripe/jobs/123"),
        (
            "https://jobs.lever.co/spotify/9d46074e-4fa8-44ce-9b2e-59296f6bf2e9/apply?ref=x",
            "https://jobs.lever.co/spotify/9d46074e-4fa8-44ce-9b2e-59296f6bf2e9",
        ),
        (
            "https://jobs.ashbyhq.com/ramp/9d46074e-4fa8-44ce-9b2e-59296f6bf2e9/application",
            "https://jobs.ashbyhq.com/ramp/9d46074e-4fa8-44ce-9b2e-59296f6bf2e9",
        ),
        ("https://www.example.com/careers/1/?utm_source=a&ref=b", "https://example.com/careers/1"),
    ],
)
def test_equivalent_urls(a, b):
    assert url_key(a) == url_key(b)


def test_meaningful_query_is_kept():
    assert url_key("https://example.com/job?id=1") != url_key("https://example.com/job?id=2")
