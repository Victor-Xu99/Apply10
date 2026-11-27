import pytest

from app.config import Ratings
from app.scoring.engine import badge, combine, score_job
from app.scoring.location import find_city, is_us_location, score_location
from app.scoring.reputation import score_reputation
from app.scoring.types import CriterionScore
from app.scoring.wlb import score_wlb


def test_wlb_unknown_without_signals():
    result = score_wlb("We build software.", "unknown", None)
    assert result.unknown and result.score == 50


def test_wlb_positive_signals():
    result = score_wlb("Flexible hours and unlimited PTO.", "remote", None)
    assert result.score == 85
    assert not result.unknown


def test_wlb_red_flags():
    assert score_wlb("A fast-paced team with on-call rotations and long hours.", "unknown", None).score == 15


def test_wlb_negated_red_flag_does_not_count():
    assert score_wlb("There is no on-call for interns.", "unknown", None).unknown


def test_wlb_csv_overrides_text():
    result = score_wlb("Hustle, long hours, weekends.", "unknown", Ratings(wlb=9))
    assert result.score == 90
    assert "company_ratings.csv" in result.signals[0]


def test_reputation_order():
    assert score_reputation("Stripe", Ratings(reputation=3)).score == 30
    assert score_reputation("Stripe, Inc.", None).score == 90
    unknown = score_reputation("Tiny Startup", None)
    assert unknown.unknown and unknown.score == 50


@pytest.mark.parametrize(
    "location, mode, expected",
    [
        ("New York, NY", "remote", 100),
        ("State College, PA", "onsite", 85),
        ("Altoona, PA", "hybrid", 85),  # Within 50 miles of home.
        ("Seattle, WA", "onsite", 85),
        ("Mountain View, CA", "onsite", 85),
        ("Cambridge, MA", "onsite", 85),
        ("Philadelphia, PA", "onsite", 70),
        ("Austin, TX", "unknown", 70),
        ("Omaha, NE", "onsite", 30),
        ("Austin, TX; New York, NY", "onsite", 85),  # Best of the listed locations.
        ("Remote in USA", "unknown", 100),
    ],
)
def test_location_tiers(settings, location, mode, expected):
    assert score_location(location, mode, settings.location).score == expected


def test_location_unknown(settings):
    assert score_location(None, "unknown", settings.location).unknown


def test_city_state_mismatch():
    assert find_city("Portland, ME") is None
    assert find_city("Portland, OR").state == "OR"
    assert find_city("South San Francisco, CA").name == "South San Francisco"
    assert find_city("New York, NY").name == "New York"


@pytest.mark.parametrize(
    "location, expected",
    [
        ("New York, NY", True), ("Remote", True), (None, True), ("London, UK", False), ("Toronto, Canada", False),
        ("Remote - Canada", False), ("Bengaluru", False), ("London, UK; New York, NY", True), ("Remote - US", True),
        ("Paris, TX", True), ("Cambridge, MA", True), ("Austin, Texas, US", True),
        ("Telford, UK; Hove, Brighton and Hove, UK", False), ("Canada - Remote (ON, AB, BC, or NS Only)", False),
        ("London, UK; Remote", True),
    ],
)
def test_us_detection(location, expected):
    assert is_us_location(location) is expected


def test_country_field_wins():
    assert is_us_location("Remote", "GB") is False
    assert is_us_location("Remote", "US") is True


def test_combine_uses_weights():
    parts = {"a": CriterionScore(100), "b": CriterionScore(0)}
    priority, breakdown = combine(parts, {"a": 75, "b": 25})
    assert priority == 75
    assert breakdown["a"]["weight"] == 75
    assert breakdown["b"]["contribution"] == 0


def test_weights_are_normalized():
    priority, _ = combine({"a": CriterionScore(80), "b": CriterionScore(80)}, {"a": 1, "b": 1})
    assert priority == 80


def test_all_missing_data_is_neutral_and_flagged(settings):
    priority, breakdown = score_job(
        title="SWE", company="Unknown Co", description=None, location=None, work_mode="unknown",
        salary_min=None, salary_max=None, settings=settings,
    )
    assert priority == 50
    assert all(item["unknown"] for item in breakdown.values())


def test_config_weights_match_prompt(settings):
    assert settings.weights == {
        "work_life_balance": 35, "salary": 25, "experience_fit": 20, "reputation": 12, "location": 8,
    }


def test_badges(settings):
    assert badge(90, settings.badges) == "High"
    assert badge(60, settings.badges) == "Medium"
    assert badge(20, settings.badges) == "Low"
