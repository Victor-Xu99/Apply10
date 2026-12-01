"""Experience: the hard level filter, then how well the resume matches the posting."""
from __future__ import annotations

import re

from app.scoring.types import CriterionScore

_SENIOR_TITLE = re.compile(
    r"\b(senior|sr\.?|staff|principal|lead|manager|director|head of|vp|vice president|chief|architect|"
    r"distinguished|fellow|mid[- ]level|supervisor|iii|iv)\b",
    re.I,
)
_ENTRY_TITLE = re.compile(
    r"\b(intern|interns|internship|co-?op|new[- ]?grad(uate)?s?|graduate|entry[- ]level|junior|jr\.?|associate|"
    r"early[- ]career|university|campus|apprentice|apprenticeship|rotational|residency)\b|\b(engineer|developer|scientist) (i|1)\b",
    re.I,
)
_ENTRY_TEXT = re.compile(
    r"\b(new[- ]grad(uate)?s?|recent (college |university )?grad(uate)?s?|entry[- ]level|early[- ]career)\b", re.I
)
_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
_NUM = r"(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten)"
_YEARS = re.compile(rf"\b{_NUM}\s*\+?\s*(?:(?:-|–|—|to)\s*{_NUM}\s*\+?\s*)?(?:years?|yrs?)\b", re.I)
_EXPERIENCE = re.compile(r"experience|background|industry", re.I)
_OPTIONAL = re.compile(r"prefer|nice to have|bonus|a plus|not required", re.I)
_NOT_REQUIREMENT = re.compile(r"\b(our|we have|we've|company|founded|over the (last|past)|for the (last|past)|in business)\b", re.I)


def _to_int(value: str) -> int:
    return _WORDS.get(value.lower(), 0) if not value.isdigit() else int(value)


def required_years(description: str | None) -> int | None:
    """The highest minimum years a posting requires, or None if it states none."""
    if not description:
        return None
    found: list[int] = []
    for match in _YEARS.finditer(description):
        start = max(description.rfind(".", 0, match.start()), description.rfind("\n", 0, match.start())) + 1
        ends = [i for i in (description.find(".", match.end()), description.find("\n", match.end())) if i != -1]
        sentence = description[start:min(ends) if ends else len(description)]
        after = description[match.end():match.end() + 80]
        if not _EXPERIENCE.search(after) and not _EXPERIENCE.search(description[max(start, match.start() - 40):match.start()]):
            continue
        if _OPTIONAL.search(sentence) or _NOT_REQUIREMENT.search(sentence):
            continue
        found.append(_to_int(match.group(1)))
    return max(found) if found else None


def check_level(title: str, description: str | None, level_hint: str | None, max_years: int = 2) -> str | None:
    """Return why a job fails the hard filter, or None if it passes."""
    match = _SENIOR_TITLE.search(title)
    if match:
        return f"Senior title ({match.group(0)})"
    years = required_years(description)
    if years is not None and years > max_years:
        return f"Requires {years}+ years"
    if _ENTRY_TITLE.search(title) or level_hint:
        return None
    if years is not None:
        return None  # States a requirement within the limit.
    if description and _ENTRY_TEXT.search(description):
        return None
    return "No entry-level signal"


SKILL_VOCAB: dict[str, str] = {
    "Python": r"\bpython\b", "Java": r"\bjava\b", "C": r"(?-i:(?<![\w+#.\-])C(?![\w+#\-]))", "C++": r"(?<!\w)c\+\+",
    "C#": r"(?<!\w)c#", "SQL": r"\b(sql|postgres(ql)?|mysql)\b", "JavaScript": r"\bjavascript\b",
    "TypeScript": r"\btypescript\b", "React": r"(?-i:\bReact(\.js|JS)?\b)", "FastAPI": r"\bfastapi\b",
    ".NET": r"(?<!\w)\.net\b", "Scikit-learn": r"\bscikit[- ]?learn\b|\bsklearn\b", "Pandas": r"\bpandas\b",
    "NumPy": r"\bnumpy\b", "Docker": r"\bdocker\b", "Git": r"\bgit\b", "VHDL": r"\bvhdl\b", "Verilog": r"\bverilog\b",
    "MATLAB": r"\bmatlab\b", "HTML": r"\bhtml5?\b", "CSS": r"\bcss3?\b", "UNIX": r"\b(unix|linux)\b", "Bash": r"\bbash\b",
    # Common requirements that aren't on the resume. They lower coverage when a posting asks for them.
    "Go": r"\bgolang\b|(?-i:\bGo\b(?!\s+(to|beyond|above|deep|back|live|further)))", "Rust": r"(?-i:\bRust\b)",
    "Kubernetes": r"\bkubernetes\b|\bk8s\b", "AWS": r"\baws\b", "GCP": r"\bgcp\b|google cloud", "Azure": r"\bazure\b",
    "Terraform": r"\bterraform\b", "Kafka": r"\bkafka\b", "Spark": r"(?-i:\bSpark\b)|\bpyspark\b", "Ruby": r"(?-i:\bRuby\b)",
    "Rails": r"\brails\b", "PHP": r"\bphp\b", "Scala": r"(?-i:\bScala\b)", "Kotlin": r"\bkotlin\b", "Swift": r"(?-i:\bSwift\b)",
    "PyTorch": r"\bpytorch\b", "TensorFlow": r"\btensorflow\b", "Node.js": r"\bnode(\.js|js)\b", "GraphQL": r"\bgraphql\b",
    "Airflow": r"\bairflow\b", "dbt": r"(?-i:\bdbt\b)", "Snowflake": r"(?-i:\bSnowflake\b(?! ?(inc|is)))", "Angular": r"(?-i:\bAngular\b)",
}


def _pattern(skill: str) -> re.Pattern[str]:
    return re.compile(SKILL_VOCAB.get(skill, rf"(?<!\w){re.escape(skill)}(?!\w)"), re.I)


def score_experience_fit(
    description: str | None,
    skills: list[str],
    keywords: list[str],
    title: str = "",
    level_hint: str | None = None,
    cfg: dict | None = None,
) -> CriterionScore:
    """Coverage of the skills a posting names, then a nudge for how entry-level the role is."""
    if not description:
        return CriterionScore.unknown_score("No description to compare with your resume")
    mine = {s.lower() for s in skills}
    all_terms = list(dict.fromkeys(list(SKILL_VOCAB) + skills))
    mentioned = [term for term in all_terms if _pattern(term).search(description)]
    if not mentioned:
        return CriterionScore.unknown_score("Posting names no recognizable skills")

    matched = [t for t in mentioned if t.lower() in mine]
    missing = [t for t in mentioned if t.lower() not in mine]
    coverage = len(matched) / len(mentioned)
    score = coverage * 70 + min(len(matched), 5) / 5 * 30
    signals = [f"You have {len(matched)} of {len(mentioned)} named skills"]
    if matched:
        signals.append("Matches: " + ", ".join(matched))
    if missing:
        signals.append("Missing: " + ", ".join(missing))
    hits = [k for k in keywords if re.search(rf"(?<!\w){re.escape(k)}(?!\w)", description, re.I)]
    if hits:
        score += min(len(hits) * 2, 10)
        signals.append("Resume keywords: " + ", ".join(hits))
    cfg = cfg or {}
    years = required_years(description)
    if _ENTRY_TITLE.search(title) or level_hint:
        bonus = cfg.get("entry_level_bonus", 0)
        if bonus:
            score += bonus
            signals.append(f"+{bonus} explicitly entry-level")
    elif years:
        penalty = cfg.get("penalty_per_required_year", 0) * years
        if penalty:
            score -= penalty
            signals.append(f"-{penalty} generic title asking for {years}+ years of experience")
    return CriterionScore(max(0.0, min(100.0, score)), False, signals, {"matched": matched, "missing": missing})
