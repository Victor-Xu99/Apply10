"""Filling applications: which answer goes with which question, form links, and who may ask for your details."""
import base64
import io
import json
import zipfile

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import letters
from app.autofill import default_answers, match_field, pick_option
from app.db import make_engine, make_session_factory, migrate
from app.demo import demo_settings, seed_demo
from app.models import AppState, CoverLetter, Job, JobLink
from app.web.routes import create_app

ME = {"first_name": "Sam", "last_name": "Lee", "email": "sam@example.com", "phone": "555-010-2345", "city": "State College, PA",
      "country": "United States", "linkedin": "https://linkedin.com/in/sam", "github": "https://github.com/sam",
      "school": "State University", "degree": "Bachelor's", "graduation": "May 2027", "heard": "Company website",
      "authorized": "Yes", "sponsor_now": "No", "sponsor_future": "No", "adult": "Yes", "relocate": "Yes"}
YES_NO = ["Yes", "No"]


def ask(label, type="text", options=(), **changes):
    return match_field({"label": label, "type": type, "options": list(options)}, {**ME, **changes})


@pytest.mark.parametrize("label, value", [
    ("First Name*", "Sam"), ("Preferred Name", "Sam"), ("Full name✱", "Sam Lee"), ("Legal name", "Sam Lee"),
    ("Email Address", "sam@example.com"), ("Phone Number", "555-010-2345"), ("LinkedIn Profile URL", "https://linkedin.com/in/sam"),
    ("GitHub URL", "https://github.com/sam"), ("Location (City)", "State College, PA"), ("Current location", "State College, PA"),
    ("School", "State University"), ("Please tell us how you heard about this opportunity.", "Company website"), ("How did you hear about this job?", "Company website"),
])
def test_facts(label, value):
    assert ask(label) == {"value": value}


@pytest.mark.parametrize("label", [
    "Name Pronunciation", "Current Company", "Reference name", "Portfolio URL", "Name of your most recent manager",
    "Do you have a LinkedIn profile you're proud of?", "",
])
def test_unknown_facts_are_left(label):
    assert ask(label) == {}


NOW = "Do you require immigration sponsorship to work for Affirm in the United States?"
FUTURE = "Will you require immigration sponsorship at any point in the future to maintain authorization to work in the United States?"
BOTH = "Will you now or in the future require sponsorship for employment visa status?"
WITHOUT = "Are you legally authorized to work in the United States without sponsorship?"
WORK = "Are you legally authorized to work in the United States?"


@pytest.mark.parametrize("label, now, future, value", [
    (NOW, "No", "No", "No"), (NOW, "No", "Yes", None), (FUTURE, "No", "Yes", "Yes"), (FUTURE, "Yes", "No", "No"),
    (BOTH, "No", "No", "No"), (BOTH, "No", "Yes", "Yes"), (BOTH, "No", "", None),
    (WITHOUT, "No", "No", "Yes"), (WITHOUT, "No", "Yes", "No"), (WITHOUT, "", "", None), (WORK, "No", "Yes", "Yes"),
    ("Can you work here and not require sponsorship?", "No", "No", None),
    ("Are you authorized to work in Canada?", "No", "No", None),
    ("What is your current visa status or work authorization type?", "No", "No", None),
])
def test_eligibility_answers_only_clear_questions(label, now, future, value):
    expected = {"value": value} if value else {}
    assert ask(label, "radio", YES_NO, sponsor_now=now, sponsor_future=future) == expected


def test_blank_eligibility_is_never_guessed():
    for label in (NOW, FUTURE, BOTH, WITHOUT, WORK, "Are you at least 18 years old?", "Are you willing to relocate?"):
        assert ask(label, "radio", YES_NO, authorized="", sponsor_now="", sponsor_future="", adult="", relocate="") == {}


@pytest.mark.parametrize("label", ["Gender", "Are you Hispanic/Latino?", "Veteran Status", "Disability Status", "Pronouns",
                                   "How do you identify? (race/ethnicity)"])
def test_private_questions_are_left_unless_you_add_them(label):
    assert ask(label, "combobox", ["Yes", "No", "Decline"]) == {}
    assert ask(label, "text", custom=f"{label} = my answer") == {"value": "my answer"}


def test_checkboxes_are_never_ticked():
    assert ask("I agree to the terms", "checkbox", ["Yes"], custom="agree = Yes") == {}


def test_options_must_fit_exactly_one():
    assert pick_option("Yes", ["Yes, I live locally", "Yes, but I will relocate", "No"]) is None
    assert pick_option("Yes", ["Yes, I am", "No, I'm not"]) == "Yes, I am"
    assert pick_option("No", ["Not sure", "Yes"]) is None
    assert pick_option("Bachelor's", ["Associate's Degree", "Bachelor’s Degree", "Master's Degree"]) == "Bachelor’s Degree"
    assert ask("Degree", "combobox", ["High School", "Doctorate"]) == {}


def test_open_questions_get_a_draft():
    assert ask("Why do you want to work at Nooks?", "textarea") == {"draft": True}
    assert ask("Additional information", "textarea") == {}
    assert ask("What are your salary expectations?", "textarea") == {}


def test_defaults_come_from_the_resume_without_guessing_eligibility():
    got = default_answers("Sam Lee\n(555) 010-2345 sam@example.com linkedin.com/in/sam github.com/sam", {"gpa": 3.5})
    assert (got["first_name"], got["last_name"], got["phone"], got["gpa"]) == ("Sam", "Lee", "(555) 010-2345", "3.5")
    assert got["linkedin"] == "https://linkedin.com/in/sam" and "authorized" not in got


# --- The app's side ---

@pytest.fixture
def ctx(tmp_path, settings, monkeypatch):
    path = tmp_path / "fill.db"
    migrate(path)
    engine = make_engine(path)
    factory = make_session_factory(engine)
    pdf = tmp_path / "resume.pdf"
    pdf.write_bytes(b"%PDF resume")
    monkeypatch.setattr(letters, "RESUME", pdf)
    monkeypatch.setattr(letters, "extract_text", lambda path: "Sam Lee\nsam@example.com")
    with factory() as session:
        seed_demo(session, demo_settings(settings))
        job = session.scalar(select(Job).where(Job.company == "Lumen Ledger"))
        job.url = "https://job-boards.greenhouse.io/lumen/jobs/123"
        session.commit()
        job_id = job.id
    yield TestClient(create_app(factory, lambda: settings, manager=None, demo=True), base_url="http://127.0.0.1", follow_redirects=False), factory, job_id
    engine.dispose()


def start(client, job_id):
    client.post("/answers", data=ME)
    return client.post(f"/autofill/{job_id}/start").headers["location"]


def test_apply_links(ctx):
    client, factory, job_id = ctx
    uuid = "311d6e70-5cfa-4e80-89f6-fe00ac1f9f53"
    with factory() as session:
        job = session.get(Job, job_id)
        for url, expected in [
            ("https://boards.greenhouse.io/acme/jobs/9", "https://job-boards.greenhouse.io/embed/job_app?for=acme&token=9"),
            (f"https://jobs.ashbyhq.com/trunk%20tools/{uuid}", f"https://jobs.ashbyhq.com/trunk%20tools/{uuid}/application"),
            (f"https://jobs.lever.co/acme/{uuid}", f"https://jobs.lever.co/acme/{uuid}/apply"),
            ("https://acme.wd5.myworkdayjobs.com/x", None), ("https://acme.com/jobs?gh_jid=77", None),
        ]:
            job.url = url
            assert job.apply_url == expected
        job.links.append(JobLink(source="greenhouse", source_id="77", scope="greenhouse:acmeboard"))
        assert job.apply_url == "https://job-boards.greenhouse.io/embed/job_app?for=acmeboard&token=77"


def test_answers_must_be_reviewed_before_the_first_fill(ctx):
    client, factory, job_id = ctx
    assert f"/autofill/{job_id}/start" in client.get(f"/letter/{job_id}").text
    assert 'value="sam@example.com"' in client.get("/answers").text
    assert client.post(f"/autofill/{job_id}/start").headers["location"] == "/answers"
    location = start(client, job_id)
    assert location.startswith("https://job-boards.greenhouse.io/embed/job_app?for=lumen&token=123#apply10=80.")
    assert client.post("/autofill/1/start").status_code == 400  # A site it can't fill.


def test_only_a_page_opened_from_the_app_gets_your_details(ctx):
    client, factory, job_id = ctx
    token = start(client, job_id).rpartition(".")[2]
    zen = {"Origin": "moz-extension://abc"}
    extension = {"Origin": "chrome-extension://abc"}
    fields = {"token": token, "fields": [{"label": "Email", "type": "text"}]}
    reply = client.post("/autofill/api/fields", json=fields, headers=extension)
    assert reply.json()["answers"] == [{"value": "sam@example.com"}]
    assert "access-control-allow-origin" not in reply.headers
    assert client.post("/autofill/api/fields", json=fields, headers=zen).json() == reply.json()
    assert client.post(f"/jobs/{job_id}/dismiss", headers=zen).status_code == 403
    for bad in ("wrong", None, ["x"]):
        assert client.post("/autofill/api/fields", json={**fields, "token": bad}, headers=extension).status_code == 403
    assert client.post("/autofill/api/fields", json=fields, headers={"Origin": "https://evil.example"}).status_code == 403
    assert client.post(f"/jobs/{job_id}/dismiss", headers=extension).status_code == 403


def test_autofill_only_lists_the_jobs_with_the_button(ctx, monkeypatch):
    client, factory, _ = ctx
    monkeypatch.setattr("app.web.routes.PAGE_SIZE", 1)
    with factory() as session:
        jobs = session.scalars(select(Job).where(Job.status == "open", Job.filter_reason.is_(None), Job.application == None)).all()  # noqa: E711
        for job in jobs:
            job.url = f"https://example.com/{job.id}"
        jobs[0].url = "https://jobs.lever.co/acme/11111111-2222-3333-4444-555555555555"
        jobs[1].url = "https://acme.com/jobs?gh_jid=77"
        jobs[1].links.append(JobLink(source="greenhouse", source_id="77", scope="greenhouse:acme"))
        jobs[2].url = "https://other.com/jobs?gh_jid=78"  # Its board isn't known, so it has no button.
        session.commit()
        expected = {jobs[0].id, jobs[1].id}
    pages = [client.get(f"/jobs?fill=true&page_no={n}").text for n in (1, 2)]
    assert all("2 matches" in p and p.count('class="job-row"') == 1 for p in pages)
    assert {i for i in expected for p in pages if f'action="/autofill/{i}/start"' in p} == expected
    assert "fill=True&sort=score&page_no=2" in pages[0]


def test_extension_download_for_zen(ctx):
    client, _, _ = ctx
    with zipfile.ZipFile(io.BytesIO(client.get("/extension.xpi").content)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        scripts = [name for entry in manifest["content_scripts"] for name in entry["js"]] + manifest["background"]["scripts"]
        assert set(scripts) <= set(archive.namelist()) and manifest["browser_specific_settings"]["gecko"]["id"]


def test_files(ctx):
    client, factory, job_id = ctx
    token = start(client, job_id).rpartition(".")[2]
    get = lambda kind: client.post("/autofill/api/file", json={"token": token, "kind": kind})  # noqa: E731
    assert base64.b64decode(get("resume").json()["data"]) == b"%PDF resume"
    assert get("cover_letter").status_code == 404 and get("../.env").status_code == 404
    with factory() as session:
        session.add(CoverLetter(job_id=job_id, body="Dear team", previous="", posting=""))
        session.commit()
    assert base64.b64decode(get("cover_letter").json()["data"]).startswith(b"PK")


def test_draft_skips_what_the_resume_cant_answer(ctx, monkeypatch):
    client, factory, job_id = ctx
    token = start(client, job_id).rpartition(".")[2]
    prompts = []
    monkeypatch.setattr(letters, "_chat", lambda model, system, prompt: prompts.append(prompt) or "SKIP")
    draft = lambda: client.post("/autofill/api/draft", json={"token": token, "question": "Why us?"}).json()  # noqa: E731
    assert draft() == {"text": None}
    assert "Why us?" in prompts[0] and "Write the letter" not in prompts[0] and "sam@example.com" not in prompts[0]
    monkeypatch.setattr(letters, "_chat", lambda *args: "I like data.")
    assert draft() == {"text": "I like data."}
