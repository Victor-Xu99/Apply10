"""Decide what to enter in application forms. The browser extension reads the fields and types the answers.

Rules only answer when they're sure. Anything unclear stays blank for you, since a wrong answer
about work authorization or eligibility is worse than a missing one.
"""
from __future__ import annotations

import json
import re
import secrets
import time
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, urlencode

from sqlalchemy.orm import Session

from app.letters import contact
from app.models import AppState

if TYPE_CHECKING:
    from app.models import Job

STATE_KEY = "autofill_answers"
TOKEN_SECONDS = 3600

# name, label, kind and hint of each saved answer, grouped for the Answers page.
SECTIONS: list[tuple[str, list[tuple[str, str, str, str]]]] = [
    ("Contact", [
        ("first_name", "First name", "text", ""), ("last_name", "Last name", "text", ""),
        ("preferred_name", "Preferred name", "text", "Your first name is used if this is blank"),
        ("email", "Email", "text", ""), ("phone", "Phone", "text", ""),
        ("city", "Current location", "text", "Such as State College, Pennsylvania"),
        ("country", "Country", "text", "Such as United States"),
        ("linkedin", "LinkedIn", "text", ""), ("github", "GitHub", "text", ""), ("website", "Website or portfolio", "text", ""),
    ]),
    ("Education", [
        ("school", "School", "text", ""), ("degree", "Degree", "text", "Such as Bachelor's"),
        ("major", "Major", "text", ""), ("graduation", "Graduation date", "text", ""), ("gpa", "GPA", "text", ""),
    ]),
    ("Eligibility", [
        ("authorized", "Are you authorized to work in the US?", "yesno", ""),
        ("sponsor_now", "Do you need visa sponsorship now?", "yesno", ""),
        ("sponsor_future", "Will you need visa sponsorship in the future?", "yesno", ""),
        ("adult", "Are you at least 18?", "yesno", ""), ("relocate", "Are you willing to relocate?", "yesno", ""),
    ]),
    ("Other", [
        ("start", "Earliest start date", "text", ""), ("salary", "Pay expectations", "text", ""),
        ("heard", "How did you hear about us?", "text", "Such as Company website"),
    ]),
]
FIELD_NAMES = [name for _, fields in SECTIONS for name, *_ in fields]


# ---------- Saved answers ----------

def default_answers(resume: str, profile: dict[str, Any]) -> dict[str, str]:
    """What the resume already says. Eligibility is never guessed."""
    name, details = contact(resume)
    first, _, last = name.partition(" ")
    find = lambda text: next((d for d in details if text in d.lower()), "")  # noqa: E731
    link = lambda text: f"https://{find(text)}" if find(text) else ""  # noqa: E731
    phone = next((d for d in details if "@" not in d and "/" not in d), "")
    return {
        "first_name": first, "last_name": last, "email": find("@"), "phone": phone,
        "linkedin": link("linkedin.com"), "github": link("github.com"),
        "graduation": str(profile.get("graduation_date") or ""), "gpa": str(profile.get("gpa") or ""),
    }


def load_answers(session: Session) -> dict[str, str] | None:
    row = session.get(AppState, STATE_KEY)
    return json.loads(row.value) if row else None


def save_answers(session: Session, form: dict[str, Any]) -> None:
    answers = {name: str(form.get(name, "")).strip()[:300] for name in FIELD_NAMES}
    answers["custom"] = str(form.get("custom", "")).replace("\r\n", "\n").strip()[:8000]
    row = session.get(AppState, STATE_KEY)
    if row is None:
        session.add(AppState(key=STATE_KEY, value=json.dumps(answers)))
    else:
        row.value = json.dumps(answers)
    session.commit()


def custom_answers(text: str) -> list[tuple[str, str]]:
    """Lines of `words from the question = answer`."""
    pairs = (line.split("=", 1) for line in (text or "").splitlines() if "=" in line)
    return [(_norm(q), a.strip()) for q, a in pairs if q.strip() and a.strip()]


# ---------- Which form to open ----------

# Every link apply_url() supports contains one of these.
LINK_HINTS = ("greenhouse.io", "lever.co", "ashbyhq.com", "gh_jid=")


def apply_url(job: "Job") -> str | None:
    """The page with the application form, or None when the site isn't supported."""
    from app.enrich import _greenhouse_id, ats_ref

    ref = ats_ref(job.url)
    if ref and ref.slug:
        # quote() would double-encode slugs that are already encoded, such as trunk%20tools.
        slug = quote(ref.slug, safe="%")
        if ref.platform == "lever":
            return f"https://jobs.lever.co/{slug}/{ref.job_id}/apply"
        if ref.platform == "ashby":
            return f"https://jobs.ashbyhq.com/{slug}/{ref.job_id}/application"
        return _greenhouse_form(ref.slug, ref.job_id)
    posting_id = _greenhouse_id(job.url or "")
    if posting_id:
        # The company's own site hides which board it uses, but the refresh that found the job recorded it.
        for link in job.links:
            if link.source == "greenhouse" and link.source_id == posting_id and link.scope.startswith("greenhouse:"):
                return _greenhouse_form(link.scope.split(":", 1)[1], posting_id)
    return None


def _greenhouse_form(slug: str, job_id: str) -> str:
    # The embed page always shows the form. The normal page can redirect to the company's site.
    return "https://job-boards.greenhouse.io/embed/job_app?" + urlencode({"for": slug, "token": job_id})


class Tokens:
    """Each click of Fill application makes a token, so only that tab can ask for your details."""

    def __init__(self) -> None:
        self._jobs: dict[str, tuple[int, float]] = {}

    def create(self, job_id: int) -> str:
        now = time.monotonic()
        self._jobs = {t: v for t, v in self._jobs.items() if v[1] > now}
        token = secrets.token_urlsafe(24)
        self._jobs[token] = (job_id, now + TOKEN_SECONDS)
        return token

    def job_id(self, token: object) -> int | None:
        found = self._jobs.get(token) if isinstance(token, str) else None
        return found[0] if found and found[1] > time.monotonic() else None


# ---------- Matching questions to answers ----------

def _norm(text: str) -> str:
    text = text.replace("’", "'").replace("✱", " ").replace("*", " ")
    return re.sub(r"\s+", " ", text).strip().lower()


_PRIVATE = re.compile(
    r"\b(gender|sex|race|racial|ethnic\w*|hispanic|latin[oax]|veteran|military|disab\w*|pronouns?|sexual|orientation|transgender|"
    r"lgbt\w*|date of birth|birth ?date|age range|social security|ssn|criminal|convict\w*|religio\w*|marital|citizen\w*)\b")
_OTHER_COUNTRY = re.compile(
    r"\b(canad\w*|u\.?k\.?|united kingdom|ireland|india|german\w*|france|europe\w*|eu|australia|singapore|japan|mexico|brazil|"
    r"israel|poland|spain|netherlands|china|hong kong|korea|switzerland)\b")
_YES_NO_QUESTION = re.compile(r"^(do|does|did|have|has|are|is|will|would|can|could|if)\b")
_AUTHORIZED = re.compile(r"\b(authori[sz]ed|eligible|right|authori[sz]ation|legally (able|permitted|allowed))\b.{0,40}\bwork\b"
                         r"|\bwork authori[sz]ation\b")
_NO_DRAFT = re.compile(r"\b(additional|anything else|cover letter|comments?|address|references?|if (yes|no|so|other|applicable)|"
                       r"please (specify|list|explain)|salary|compensation|visa|sponsor\w*|authori[sz]\w*)\b")

# (what the label looks like, saved answer). Used for short labels only, not full questions.
_FACTS: list[tuple[str, str]] = [
    (r"\bpreferred (first )?name\b|\bnickname\b", "preferred_name"),
    (r"^(legal )?first name\b|^given name\b", "first_name"),
    (r"^(legal )?last name\b|^surname\b|^family name\b", "last_name"),
    (r"^(your )?(full |legal )*name$|^full (legal )?name\b", "full_name"),
    (r"^(your )?e-?mail( address)?\b", "email"),
    (r"^(mobile |cell )?(phone|telephone)( number)?\b|^mobile( number)?$", "phone"),
    (r"\blinked ?in\b", "linkedin"), (r"\bgit ?hub\b", "github"),
    (r"\bportfolio\b|^(personal )?website\b", "website"),
    (r"^country( of residence)?$", "country"),
    (r"^(current |your )?(location|city)( \(city\))?$|^(current )?city\b|^where are you (currently )?(located|based)", "city"),
    (r"^(school|university|college)( name)?$|\b(school|university) (do|did|are) you\b|^(current )?(school|university)\b|\bwhich (school|university|college)\b", "school"),
    (r"^degree( type)?$|\b(highest|current) (level of )?(degree|education)\b", "degree"),
    (r"^(major|discipline|field of study|area of study)\b", "major"),
    (r"\bgraduat\w+ (date|month|year)\b|^(expected )?graduation\b|\bwhen (do|will|did) you graduate\b", "graduation"),
    (r"\bgpa\b", "gpa"),
    (r"\b(earliest|available|desired|preferred) (possible )?start date\b|^start date$|\bwhen (can|could|are) you (able to |available to )?start\b", "start"),
    (r"\b(salary|compensation|pay)\b.{0,20}\b(expect\w*|require\w*|desired)|\b(expected|desired)\b.{0,20}\b(salary|compensation|pay)\b", "salary"),
    (r"\bhow (did )?you (first )?(hear|heard|learn|find|found)\b", "heard"),
]


def _eligibility(label: str, a: dict[str, str]) -> str | None:
    """Yes, No or None for work authorization questions. None when the wording is unclear."""
    if _OTHER_COUNTRY.search(label):
        return None
    now, future, authorized = a.get("sponsor_now"), a.get("sponsor_future"), a.get("authorized")
    either = "Yes" if "Yes" in (now, future) else "No" if now == future == "No" else None
    if "sponsor" in label:
        if re.search(r"\bwithout\b", label):
            if not _AUTHORIZED.search(label):
                return None
            if authorized == "No" or either == "Yes":
                return "No"
            return "Yes" if authorized == "Yes" and either == "No" else None
        if re.search(r"\b(not|don't|won't|no)\b", label) or not re.search(r"\b(require|need)\b", label):
            return None
        if re.search(r"\bfuture\b", label) and not re.search(r"\b(now|current\w*|present\w*)\b", label):
            return future or None
        # "Do you need sponsorship?" doesn't say when, so answer only if now and later agree.
        if re.search(r"\bfuture\b", label):
            return either
        return now if now and now == future else None
    if re.search(r"\b(visa|status|type|basis)\b", label) or not _AUTHORIZED.search(label):
        return None
    return authorized or None


def _yes_no(label: str, a: dict[str, str]) -> str | None:
    if "sponsor" in label or _AUTHORIZED.search(label):
        return _eligibility(label, a)
    if re.search(r"\b(at least|over|older than) (18|eighteen)\b|\b18 years (of age )?or older\b", label):
        return a.get("adult") or None
    if re.search(r"^(are you )?(willing|open|able) to relocat\w+\b|^would you (be willing to )?relocate\b|^are you (willing|open) to relocat", label):
        return a.get("relocate") or None
    return None


def pick_option(value: str, options: list[str]) -> str | None:
    """The one option that means `value`. None if nothing fits or more than one does."""
    wanted = _norm(value)
    names = [_norm(o) for o in options]
    tests = [lambda o: o == wanted, lambda o: re.match(rf"{re.escape(wanted)}(?!\w)", o)]
    if wanted not in {"yes", "no"}:
        tests.append(lambda o: re.search(rf"(?<!\w){re.escape(wanted)}(?!\w)", o))
    for test in tests:
        hits = [option for option, name in zip(options, names) if test(name)]
        if hits:
            return hits[0] if len(hits) == 1 else None
    return None


def match_field(field: dict[str, Any], a: dict[str, str]) -> dict[str, Any]:
    """What to do with one field: {"value"}, {"draft": True} or {} to leave it for you."""
    label = _norm(str(field.get("label") or ""))
    kind = field.get("type")
    options = [str(o) for o in field.get("options") or []]
    if not label or kind == "checkbox":
        return {}  # Checkboxes are often agreements, so they're always yours to tick.

    value = next((answer for words, answer in custom_answers(a.get("custom", "")) if words in label), None)
    if value is None:
        if _PRIVATE.search(label):
            return {}
        value = _yes_no(label, a)
    if value is None and len(label) <= (250 if options else 90) and not _YES_NO_QUESTION.match(label):
        known = {**a, "full_name": f"{a.get('first_name', '')} {a.get('last_name', '')}".strip(),
                 "preferred_name": a.get("preferred_name") or a.get("first_name", "")}
        name = next((key for pattern, key in _FACTS if re.search(pattern, label)), None)
        value = known.get(name or "") or None
        if name and value is None:
            return {}
    if value is not None:
        if options:
            option = pick_option(value, options)
            return {"value": option} if option else {}
        return {"value": value}
    if kind == "textarea" and len(label) > 12 and not _NO_DRAFT.search(label):
        return {"draft": True}
    return {}
