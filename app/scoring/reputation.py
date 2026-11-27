"""Company reputation. company_ratings.csv first, then a small built-in list, then neutral."""
from __future__ import annotations

from app.config import Ratings
from app.dedupe import normalize_company
from app.scoring.types import CriterionScore

_TIERS = {
    90: "Google, Alphabet, Apple, Microsoft, Amazon, Meta, Netflix, Nvidia, OpenAI, Anthropic, Stripe, Databricks, "
        "Jane Street, Two Sigma, Citadel, Hudson River Trading, Palantir, Waymo",
    80: "Airbnb, Cloudflare, Figma, Coinbase, Salesforce, Adobe, Oracle, IBM, Intel, Uber, LinkedIn, Spotify, "
        "Pinterest, Reddit, Discord, Dropbox, Atlassian, MongoDB, Snowflake, Datadog, CrowdStrike, Palo Alto Networks, "
        "Robinhood, Plaid, Ramp, Notion, Scale AI, Epic, Bloomberg, Capital One, Goldman Sachs, JPMorgan Chase, "
        "Morgan Stanley, Optiver, IMC, Point72, Jump Trading, Duolingo, Vercel, Samsara, Instacart, Lyft",
    70: "Twilio, Okta, GitLab, HubSpot, Elastic, Toast, Gusto, Brex, Affirm, SoFi, Chime, Asana, Benchling, "
        "Flatiron Health, Doximity, Zocdoc, Oscar, Lyra Health, Headway, Abridge, Zscaler, Rubrik, Tanium, Snyk, "
        "Grafana Labs, Sentry, Cohere, Perplexity, Mercury, Wealthfront, Betterment, Carta, Squarespace",
}
BUILT_IN = {normalize_company(name.strip()): score for score, names in _TIERS.items() for name in names.split(",")}


def score_reputation(company: str, rating: Ratings | None) -> CriterionScore:
    if rating and rating.reputation is not None:
        return CriterionScore(rating.reputation * 10, False, [f"company_ratings.csv: {rating.reputation:g}/10"])
    score = BUILT_IN.get(normalize_company(company))
    if score is not None:
        return CriterionScore(float(score), False, ["Built-in list of well-known employers"])
    return CriterionScore.unknown_score("Not in company_ratings.csv or the built-in list")
