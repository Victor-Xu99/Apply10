import csv
import io
import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db import make_engine, make_session_factory, migrate
from app.demo import demo_settings, seed_demo
from app.models import STATUS_DISMISSED, Application, Job
from app.web.routes import create_app, csv_cell, safe_url


@pytest.fixture
def ctx(tmp_path, settings):
    path = tmp_path / "web.db"
    migrate(path)
    engine = make_engine(path)
    factory = make_session_factory(engine)
    load = lambda: demo_settings(settings)  # noqa: E731
    with factory() as session:
        seed_demo(session, load())
    yield TestClient(create_app(factory, load, manager=None, demo=True), base_url="http://127.0.0.1"), factory
    engine.dispose()


def rows(html):
    return html.count('class="job-row"')


def best_job(factory):
    with factory() as session:
        return session.scalar(select(Job).where(Job.status == "open").order_by(Job.priority.desc()))


def test_dashboard_shows_ten(ctx):
    client, _ = ctx
    page = client.get("/").text
    assert rows(page) == 10 and "Why this score?" in page and 'target="_blank"' in page


def test_applied_leaves_top_ten_and_backfills(ctx):
    client, factory = ctx
    job = best_job(factory)
    board = client.post(f"/jobs/{job.id}/applied").text
    assert rows(board) == 10
    assert f'id="why-{job.id}"' not in board
    assert f'id="why-{job.id}"' not in client.get("/").text
    assert job.title in client.get("/applied").text
    with factory() as session:
        assert session.get(Application, job.id).date_applied is not None


def test_applied_today_counts_only_today(ctx):
    client, factory = ctx
    stat = "<dt>Applied today</dt><dd>{}</dd>".format
    assert stat(0) in client.get("/").text  # The demo's own application is from an earlier day.
    job = best_job(factory)
    assert stat(1) in client.post(f"/jobs/{job.id}/applied").text
    client.post(f"/applied/{job.id}/uncheck")
    assert stat(0) in client.get("/").text


def test_uncheck_returns_job_and_keeps_note(ctx):
    client, factory = ctx
    job = best_job(factory)
    client.post(f"/jobs/{job.id}/applied")
    client.post(f"/applied/{job.id}/notes", data={"notes": "called recruiter"})
    client.post(f"/applied/{job.id}/uncheck")
    assert f'id="why-{job.id}"' in client.get("/").text
    with factory() as session:
        application = session.get(Application, job.id)
        assert not application.applied and application.date_applied is None
        assert application.notes == "called recruiter"


def test_dismiss_is_permanent(ctx):
    client, factory = ctx
    job = best_job(factory)
    assert f'id="why-{job.id}"' not in client.post(f"/jobs/{job.id}/dismiss").text
    with factory() as session:
        assert session.get(Job, job.id).status == STATUS_DISMISSED


def test_csv_export(ctx):
    client, _ = ctx
    response = client.get("/applied.csv")
    assert response.headers["content-type"].startswith("text/csv")
    data = list(csv.DictReader(io.StringIO(response.content.decode("utf-8-sig"))))
    assert data[0]["company"] == "Old Mill Software" and data[0]["notes"]


def test_refresh_is_off_in_demo(ctx):
    client, _ = ctx
    assert "demo mode" in client.post("/refresh").text


def test_cross_site_post_rejected(ctx):
    client, _ = ctx
    assert client.post("/jobs/1/dismiss", headers={"Origin": "https://evil.example"}).status_code == 403
    assert client.post("/jobs/1/dismiss", headers={"Origin": "http://localhost:8000"}).status_code == 200


@pytest.mark.parametrize("host, status", [
    ("127.0.0.1:8000", 200), ("localhost:8000", 200), ("LOCALHOST", 200), ("[::1]:8000", 200),
    ("evil.example:8000", 403), ("127.0.0.1.evil.example", 403), ("localhost@evil.example", 403), ("[bad", 403), ("", 403),
])
def test_pages_answer_only_to_this_pc(ctx, host, status):
    """Stops a website that points its own address here from reading your answers."""
    client, _ = ctx
    for path in ("/answers", "/applied.csv", "/static/app.js"):
        assert client.get(path, headers={"Host": host}).status_code == status


def test_updates_reach_the_browser(ctx):
    client, _ = ctx
    links = re.findall(r'"(/static/[^"]+)"', client.get("/").text)
    assert len(links) == 3 and all(re.search(r"\?v=\d+$", link) for link in links)
    assert all(client.get(link).headers["cache-control"] == "no-cache" for link in links)


def test_unknown_job_is_404(ctx):
    client, _ = ctx
    assert client.post("/jobs/99999/applied").status_code == 404


def test_scraped_text_is_escaped(ctx):
    client, factory = ctx
    with factory() as session:
        job = session.scalar(select(Job).where(Job.status == "open").order_by(Job.priority.desc()))
        job.title = "<script>alert(1)</script>"
        job.url = "javascript:alert(1)"
        session.commit()
    page = client.get("/").text
    assert "<script>alert(1)" not in page and 'href="javascript:' not in page


def test_helpers():
    assert safe_url("javascript:alert(1)") == "#"
    assert safe_url("https://a.co") == "https://a.co"
    assert csv_cell("=HYPERLINK(1)") == "'=HYPERLINK(1)"
    assert csv_cell(None) == ""


def test_health_identifies_the_app(ctx):
    client, _ = ctx
    assert client.get("/health").json() == {"app": "apply10"}


def test_probe_reports_a_free_port():
    import socket

    from app.launcher import FREE, probe

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    assert probe(port) == FREE
