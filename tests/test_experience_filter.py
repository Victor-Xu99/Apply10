import pytest

from app.filters import check_role, check_term, filter_reason
from app.scoring.experience import check_level, required_years, score_experience_fit


@pytest.mark.parametrize(
    "title",
    [
        "Senior Software Engineer", "Sr. Backend Engineer", "Staff Engineer", "Principal Data Scientist",
        "Lead Developer", "Engineering Manager", "Director of Engineering", "Software Engineer III",
    ],
)
def test_senior_titles_are_excluded_even_with_hint(title):
    assert check_level(title, None, "new_grad") is not None


@pytest.mark.parametrize(
    "title",
    [
        "Software Engineering Intern", "Software Engineer, New Grad", "Associate Software Engineer",
        "Entry-Level Developer", "Early Career Data Engineer", "Junior Backend Engineer", "Software Engineer I",
        "University Grad - Software Engineer", "Co-op, Machine Learning",
    ],
)
def test_entry_titles_pass(title):
    assert check_level(title, None, None) is None


@pytest.mark.parametrize(
    "text, years",
    [
        ("Requires 5+ years of experience in Python.", 5),
        ("3-5 years of professional experience", 3),
        ("0-2 years of experience", 0),
        ("At least three years of relevant experience", 3),
        ("2+ years Python experience. 4+ years of software experience.", 4),
        ("Founded 10 years ago, we love code.", None),
        ("Our team has 15 years of experience in fintech.", None),
        ("5+ years of experience preferred.", None),
        ("No requirements listed.", None),
    ],
)
def test_required_years(text, years):
    assert required_years(text) == years


def test_years_over_limit_excludes_entry_title():
    assert check_level("Associate Engineer", "Requires 3+ years of experience.", None) is not None


def test_two_years_passes_generic_title():
    assert check_level("Software Engineer", "Requires 1-2 years of experience.", None) is None


def test_generic_title_with_no_signal_is_excluded():
    assert check_level("Software Engineer", "Build things with us.", None) == "No entry-level signal"


def test_curated_new_grad_listing_passes_generic_title():
    assert check_level("Software Engineer", None, "new_grad") is None


def test_role_filter(settings):
    cfg = settings.filters
    assert check_role("Backend Software Engineer", cfg) is None
    assert check_role("Data Engineer Intern", cfg) is None
    assert check_role("Trading Assistant", cfg) is not None
    assert check_role("Sales Engineer", cfg) is not None
    assert check_role("Hardware Engineer", cfg) is not None
    assert check_role("PhD Software Engineer Intern", cfg) is not None


def test_term_filter(settings):
    cfg = settings.filters
    assert check_term("SWE Intern", ["Summer 2027"], cfg, 2027) is None
    assert check_term("SWE Intern", ["Summer 2026"], cfg, 2027) is not None
    assert check_term("SWE Intern", ["Summer 2026", "Summer 2027"], cfg, 2027) is None
    assert check_term("SWE Intern", ["N/A"], cfg, 2027) is None
    assert check_term("SWE Intern", None, cfg, 2027) is None
    assert check_term("SWE Intern, Fall 2026", None, cfg, 2027) is not None
    assert check_term("SWE Intern - Summer '27", None, cfg, 2027) is None
    assert check_term("2025 New Grad Software Engineer", None, cfg, 2027) is not None
    assert check_term("2027 New Grad Software Engineer", None, cfg, 2027) is None


def test_filter_reason_passes_good_job_and_drops_foreign(settings):
    args = dict(description=None, meta={"terms": ["Summer 2027"]}, cfg=settings.filters, profile=settings.profile)
    assert filter_reason(title="Software Engineer Intern", location="New York, NY", **args) is None
    assert filter_reason(title="Software Engineer Intern", location="London, UK", **args) == "Outside the US"


def test_skill_fit_rewards_coverage():
    skills = ["Python", "SQL", "React"]
    good = score_experience_fit("We use Python, SQL and React.", skills, [])
    weak = score_experience_fit("We use Python, Rust, Kubernetes, Kafka and Scala.", skills, [])
    assert good.score > weak.score
    assert "Missing: " in " ".join(weak.signals)


def test_skill_fit_avoids_false_matches():
    assert score_experience_fit("Learn to react to change and go to market. C-level support.", ["React", "C"], []).unknown


def test_skill_fit_unknown_without_description():
    result = score_experience_fit(None, ["Python"], [])
    assert result.unknown and result.score == 50
