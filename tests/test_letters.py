"""Cover letters: staying on this PC, what the model is told, cleanup, claim checks and the page."""
import io
import json
import zipfile
from datetime import date
from xml.dom import minidom

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import letters
from app.db import make_engine, make_session_factory, migrate
from app.demo import demo_settings, seed_demo
from app.models import CompanyNote, CoverLetter, Job
from app.web.routes import create_app

MODEL = letters.DEFAULT_MODEL
RESUME = """Sam Lee
(555) 010-2345 sam@example.com linkedin.com/in/sam-lee github.com/Sam-Lee1
Education
State University May 2027
Built Python pipelines over 1,000+ scans, improving accuracy by 22%"""


class FakeOllama:
    def __init__(self):
        self.models = [{"name": MODEL}]
        self.reply = "First paragraph.\n\nSecond paragraph."
        self.sent = []
        self.down = False

    def __call__(self, request):
        assert request.url.host == "127.0.0.1"
        if self.down:
            raise httpx.ConnectError("refused")
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": self.models})
        self.sent.append(json.loads(request.content))
        return httpx.Response(200, json={"message": {"content": self.reply}})


@pytest.fixture
def ollama(monkeypatch, tmp_path):
    fake = FakeOllama()
    monkeypatch.setattr(letters, "_client", lambda timeout: httpx.Client(
        base_url=letters.OLLAMA_URL, transport=httpx.MockTransport(fake)))
    pdf = tmp_path / "resume.pdf"
    pdf.write_bytes(b"")
    monkeypatch.setattr(letters, "RESUME", pdf)
    monkeypatch.setattr(letters, "extract_text", lambda path: RESUME)
    return fake


@pytest.fixture
def ctx(tmp_path, settings, ollama):
    path = tmp_path / "letters.db"
    migrate(path)
    engine = make_engine(path)
    factory = make_session_factory(engine)
    settings.raw["cover_letter"] = {"model": MODEL}
    with factory() as session:
        seed_demo(session, demo_settings(settings))
        job_id = session.scalar(select(Job.id).where(Job.company == "Lumen Ledger"))
    yield TestClient(create_app(factory, lambda: settings, manager=None, demo=True), base_url="http://127.0.0.1"), factory, job_id
    engine.dispose()


def write(**changes):
    args = dict(model=MODEL, resume=RESUME, title="SWE", company="Acme", posting="Python work")
    return letters.write_letter(**{**args, **changes})


# --- Staying local ---

@pytest.mark.parametrize("model", [
    {"name": "big:cloud"}, {"name": "big:120b-cloud"},
    {"name": "alias:latest", "remote_host": "https://ollama.com:443", "remote_model": "big"},
])
def test_cloud_models_are_refused_before_sending_anything(ollama, model):
    ollama.models = [model]
    with pytest.raises(letters.LetterError, match="cloud"):
        write(model=model["name"])
    assert ollama.sent == []


def test_missing_model_and_stopped_ollama_explain_the_fix(ollama):
    ollama.models = []
    assert letters.problem(MODEL).command == f"ollama pull {MODEL}"
    ollama.down = True
    assert "isn't running" in str(letters.problem(MODEL))


# --- Writing ---

def test_contact_details_are_added_by_the_app_not_the_model(ollama):
    letter = write()
    prompt = ollama.sent[0]["messages"][1]["content"]
    assert "sam@example.com" not in prompt and "010-2345" not in prompt and "linkedin" not in prompt
    assert letter.startswith("Sam Lee\n(555) 010-2345 | sam@example.com | linkedin.com/in/sam-lee | github.com/Sam-Lee1\n")
    assert letter.endswith("Second paragraph.\n\nSincerely,\nSam Lee")


def test_extra_greeting_and_sign_off_are_removed():
    text = "Here is the letter:\n\nDear Acme Team,\n\nI build **pipelines**.\n\nBest practices matter.\n\nSincerely,\nSam Lee"
    assert letters.clean_body(text) == "I build pipelines.\n\nBest practices matter."


def test_revision_sends_only_the_paragraphs_of_the_draft(ollama):
    draft = letters.full_letter("Old paragraph.", RESUME, date(2026, 12, 1))
    write(draft=draft, request="shorter")
    prompt = ollama.sent[0]["messages"][1]["content"]
    assert "<DRAFT>\nOld paragraph.\n</DRAFT>" in prompt and "shorter" in prompt


def test_claims_missing_from_the_resume_are_flagged():
    letter = letters.full_letter("I used Python and Kubernetes on 1000 scans for 5 years, up 22%.", RESUME)
    assert letters.check_claims(letter, RESUME, ["Python"], "5 years") == [
        "Kubernetes isn't on your resume", "The number 5 comes from the posting, not your resume"]


def test_docx_is_valid_xml():
    with zipfile.ZipFile(io.BytesIO(letters.to_docx("A & B <x>\x0b\nline two\n\nNext"))) as archive:
        for name in archive.namelist():
            minidom.parseString(archive.read(name))
        assert archive.read("word/document.xml").count(b"<w:p>") == 2


# --- The page ---

def test_write_edit_and_switch_back(ctx, ollama):
    client, factory, job_id = ctx
    assert f'href="/letter/{job_id}"' in client.get("/").text
    assert "Write letter" in client.get(f"/letter/{job_id}").text
    assert "First paragraph." in client.post(f"/letter/{job_id}/write").text
    client.post(f"/letter/{job_id}/save", data={"body": "My edits"})
    ollama.reply = "Newer."
    client.post(f"/letter/{job_id}/write", data={"body": "My latest edits"})
    assert "My latest edits" in client.post(f"/letter/{job_id}/undo", data={"body": "Newer, edited"}).text
    with factory() as session:
        saved = session.get(CoverLetter, job_id)
        assert saved.body == "My latest edits" and saved.previous == "Newer, edited"


def test_failure_keeps_edits(ctx, ollama):
    client, factory, job_id = ctx
    ollama.down = True
    page = client.post(f"/letter/{job_id}/write", data={"body": "Keep me"}).text
    assert "running" in page and "Keep me" in page


def test_job_without_description_needs_a_pasted_one(ctx, ollama):
    client, factory, job_id = ctx
    with factory() as session:
        session.get(Job, job_id).description = None
        session.commit()
    assert 'name="posting"' in client.get(f"/letter/{job_id}").text
    assert "Paste the job description" in client.post(f"/letter/{job_id}/write").text and not ollama.sent
    client.post(f"/letter/{job_id}/write", data={"posting": "Pasted text"})
    assert "Pasted text" in ollama.sent[0]["messages"][1]["content"]
    with factory() as session:  # The job's own data, which drives filters and scores, is untouched.
        assert session.get(Job, job_id).description is None
        assert session.get(CoverLetter, job_id).posting == "Pasted text"


def test_notes_are_used_only_when_checked(ctx, ollama):
    client, factory, job_id = ctx
    with factory() as session:
        session.add(CompanyNote(company_key="lumen ledger", company="Lumen Ledger", notes="Team likes SQL", contacts="Pat"))
        session.commit()
    client.post(f"/letter/{job_id}/write")
    client.post(f"/letter/{job_id}/write", data={"use_notes": "true"})
    first, second = (s["messages"][1]["content"] for s in ollama.sent)
    assert "Team likes SQL" not in first and "Team likes SQL" in second and "Pat" not in second


def test_download_uses_the_text_on_the_page(ctx):
    client, _, job_id = ctx
    response = client.post(f"/letter/{job_id}/docx", data={"body": "Hello\r\nthere"})
    assert "Cover-Letter-Lumen-Ledger.docx" in response.headers["content-disposition"]
    assert b"Hello" in zipfile.ZipFile(io.BytesIO(response.content)).read("word/document.xml")
    assert client.post("/letter/99999/docx", data={"body": "x"}).status_code == 404
