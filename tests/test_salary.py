import pytest

from app.scoring.salary import interpolate, parse_salary, score_salary


@pytest.mark.parametrize(
    "text, expected",
    [
        ("The base salary range is $120,000 - $150,000 per year.", (120_000, 150_000)),
        ("Pay: $120k-$150k", (120_000, 150_000)),
        ("Pay: $120-150K annually", (120_000, 150_000)),
        ("Hourly rate: $45/hour", (93_600, 93_600)),
        ("$40 - $50 per hour", (83_200, 104_000)),
        ("$40.50/hr", (84_240, 84_240)),
        ("Interns earn $8,000 per month", (96_000, 96_000)),
        ("Pay of $2,000 a week", (104_000, 104_000)),
        ("Compensation: USD 95,000 - 110,000", (95_000, 110_000)),
        ("Compensation: 95,000 - 110,000 USD", (95_000, 110_000)),
        ("Salary $130,000", (130_000, 130_000)),
    ],
)
def test_parses_pay(text, expected):
    assert parse_salary(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        None,
        "",
        "Competitive salary and a 401(k) match.",
        "We raised $100M in funding.",
        "Backed by $2 billion in assets.",
        "We have a $500 wellness allowance.",
        "Includes a $3,000 relocation bonus.",
        "C$120,000 - C$140,000",
    ],
)
def test_ignores_things_that_are_not_pay(text):
    assert parse_salary(text) is None


def test_prefers_salary_context_over_earlier_amounts():
    text = "We manage $90,000 accounts daily. The salary range is $100,000 - $120,000."
    assert parse_salary(text) == (100_000, 120_000)


def test_band_interpolation(settings):
    bands = settings.salary_bands
    assert interpolate(100_000, bands) == 60
    assert interpolate(90_000, bands) == 50
    assert interpolate(500_000, bands) == 100
    assert interpolate(30_000, bands) == 10


def test_missing_salary_is_neutral_and_marked(settings):
    result = score_salary(None, None, settings.salary_bands)
    assert result.score == 50
    assert result.unknown
    assert "not listed" in result.signals[0]


def test_listed_salary_uses_midpoint(settings):
    result = score_salary(100_000, 120_000, settings.salary_bands)
    assert not result.unknown
    assert result.score == pytest.approx(interpolate(110_000, settings.salary_bands))
