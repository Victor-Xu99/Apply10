"""Turn the resume PDF into an editable profile.yaml. Contact details are left out."""
from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

import yaml
from pypdf import PdfReader

log = logging.getLogger(__name__)

# Terms to look for in the resume text. Only the ones found go in the profile.
KEYWORD_VOCAB = [
    "ETL", "data pipeline", "REST API", "schema validation", "monorepo",
    "logistic regression", "hospital", "clinical", "medical", "fMRI", "CT-perfusion", "cryptography",
    "post-quantum", "systems programming", "Linux",
]
# Themes of your work that the resume implies but does not spell out.
THEME_KEYWORDS = ["machine learning", "healthcare"]
EXTRA_SKILLS = ["MATLAB", "Bash"]  # Used in experience bullets but missing from the skills section.

TARGET_TITLES = [
    "Software Engineer", "Backend Engineer", "Full Stack Engineer", "Data Engineer",
    "Machine Learning Engineer", "Data Scientist", "Health Tech Software Engineer",
    "Security Software Engineer",
]


def extract_text(pdf_path: Path) -> str:
    return "\n".join(page.extract_text() or "" for page in PdfReader(str(pdf_path)).pages)


def _spaced(label: str) -> str:
    """A regex matching label even when PDF extraction splits it, like 'F rameworks'."""
    return r"\s?".join(re.escape(ch) for ch in label if not ch.isspace())


def build_profile(text: str) -> dict[str, Any]:
    skills: list[str] = []
    for label in ("Languages", "Frameworks & Libraries", "Developer Tools"):
        match = re.search(rf"{_spaced(label)}\s*:\s*(.+)", text)
        if match:
            skills += [s.strip() for s in match.group(1).split(",") if s.strip()]
    # PDF extraction also joins words, like 'pipelinewith', so compare with all spaces removed.
    squashed = re.sub(r"\s+", "", text).lower()
    for skill in EXTRA_SKILLS:
        if skill.lower() in squashed and skill.lower() not in {s.lower() for s in skills}:
            skills.append(skill)

    graduation = re.search(rf"{_spaced('Expected Graduation')}\s*:\s*([A-Za-z]+ \d{{4}})", text)
    gpa = re.search(rf"{_spaced('GPA')}\s*:\s*([\d.]+)", text)
    keywords = [k for k in KEYWORD_VOCAB if re.sub(r"\s+", "", k).lower() in squashed]
    return {
        "graduation_date": graduation.group(1) if graduation else None,
        "gpa": float(gpa.group(1)) if gpa else None,
        "degree": "B.S. Computer Science, minor in Cybersecurity",
        "skills": skills,
        "titles": TARGET_TITLES,
        "keywords": keywords + THEME_KEYWORDS,
    }


def write_profile(pdf_path: Path, out_path: Path, force: bool = False) -> bool:
    """Write profile.yaml. An existing file is kept unless force is set, since it may have edits."""
    if out_path.exists() and not force:
        log.info("%s already exists; use --force to regenerate it", out_path.name)
        return False
    profile = build_profile(extract_text(pdf_path))
    header = "# Generated from your resume. Edit freely, then run: python run.py --rescore\n"
    out_path.write_text(header + yaml.safe_dump(profile, sort_keys=False, allow_unicode=True), encoding="utf-8")
    log.info("Wrote %s with %d skills", out_path.name, len(profile["skills"]))
    return True
