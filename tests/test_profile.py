from app.profile import build_profile

NOISY = """Pennsylvania State University Expected Graduation: May 2027
GP A: 3.59
Designed a Python ETL pipelinewith schema validation
(555) 010-0199 someone@example.com
Languages: Python, C, SQL
F rameworks & Libraries: React, FastAPI
Developer T ools: Git, Docker
Analyzed scans with MatLAB"""


def test_handles_split_and_joined_words():
    profile = build_profile(NOISY)
    assert profile["graduation_date"] == "May 2027"
    assert profile["gpa"] == 3.59
    assert profile["skills"] == ["Python", "C", "SQL", "React", "FastAPI", "Git", "Docker", "MATLAB"]
    assert "ETL" in profile["keywords"] and "schema validation" in profile["keywords"]


def test_contact_details_stay_out():
    text = str(build_profile(NOISY))
    assert "010-0199" not in text and "example.com" not in text
