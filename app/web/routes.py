"""FastAPI app: dashboard, Applied and Dismissed pages, CSV export and refresh controls."""
from __future__ import annotations

import csv
import io
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload, sessionmaker

from app.config import Settings
from app.models import STAGES, STATUS_CLOSED, STATUS_DISMISSED, STATUS_OPEN, Application, Job, RefreshRun
from app.refresh import RefreshManager
from app.top10 import select_top

HERE = Path(__file__).parent
LOCAL_HOSTS = {"localhost", "127.0.0.1", "[::1]", "::1"}


def safe_url(url: str | None) -> str:
    """Links come from third parties, so only http(s) may become an href."""
    return url if url and urlsplit(url).scheme in {"http", "https"} else "#"


def csv_cell(value: object) -> str:
    """Stop spreadsheets from running a scraped title that starts like a formula."""
    text = "" if value is None else str(value)
    return f"'{text}" if text[:1] in {"=", "+", "-", "@", "\t", "\r"} else text


def format_pay(job: Job) -> str | None:
    if job.salary_min is None and job.salary_max is None:
        return None
    low = job.salary_min if job.salary_min is not None else job.salary_max
    high = job.salary_max if job.salary_max is not None else job.salary_min
    return f"${low / 1000:,.0f}k" if low == high else f"${low / 1000:,.0f}k–${high / 1000:,.0f}k"


def create_app(
    session_factory: sessionmaker[Session],
    load_settings: Callable[[], Settings],
    manager: RefreshManager | None,
    demo: bool = False,
) -> FastAPI:
    app = FastAPI(title="Apply10", docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.filters["safe_url"] = safe_url
    templates.env.filters["pay"] = format_pay

    @app.middleware("http")
    async def reject_cross_site_posts(request: Request, call_next):
        # There's no login, so stop other websites from posting to this local server.
        if request.method not in {"GET", "HEAD"}:
            origin = request.headers.get("origin")
            if origin and urlsplit(origin).hostname not in {h.strip("[]") for h in LOCAL_HOSTS}:
                return JSONResponse({"detail": "Cross-site request rejected"}, status_code=403)
        return await call_next(request)

    def summary(session: Session) -> dict:
        last = session.scalar(
            select(RefreshRun).where(RefreshRun.finished_at.is_not(None)).order_by(RefreshRun.id.desc()).limit(1)
        )
        count = lambda *where: session.scalar(select(func.count()).select_from(Job).where(*where))  # noqa: E731
        applied = session.scalar(
            select(func.count()).select_from(Application).where(Application.applied.is_(True))
        )
        applied_ids = select(Application.job_id).where(Application.applied.is_(True))
        return {
            "last": last,
            "applied": applied,
            "eligible": count(Job.status == STATUS_OPEN, Job.filter_reason.is_(None), Job.id.not_in(applied_ids)),
            "tracked": count(),
        }

    def board_context(session: Session) -> dict:
        settings_now = load_settings()  # Read fresh, so config edits apply without a restart.
        rows = select_top(session, settings_now)
        return {"rows": rows, "summary": summary(session), "demo": demo, "top_n": settings_now.top_n}

    def board_response(request: Request, session: Session, undo: Job | None = None) -> HTMLResponse:
        return templates.TemplateResponse(request, "_board.html", {**board_context(session), "undo": undo})

    def get_job(session: Session, job_id: int) -> Job:
        job = session.get(Job, job_id)
        if job is None:
            raise HTTPException(404, "Job not found")
        return job

    def set_applied(session: Session, job_id: int, applied: bool) -> None:
        get_job(session, job_id)
        application = session.get(Application, job_id)
        if application is None:
            application = Application(job_id=job_id, notes="")
            session.add(application)
        application.applied = applied
        application.date_applied = date.today() if applied else None
        if applied:
            application.stage = "applied"  # A new application starts over.
        session.commit()

    def restore_job(session: Session, job_id: int) -> None:
        """Undo a dismissal. A job that left its sources while dismissed comes back as possibly closed."""
        job = get_job(session, job_id)
        if job.status == STATUS_DISMISSED:
            job.status = STATUS_CLOSED if job.links and not any(link.active for link in job.links) else STATUS_OPEN
            session.commit()

    @app.get("/health")
    def health() -> dict:
        """Lets the desktop shortcut tell a running Apply10 apart from another program."""
        return {"app": "apply10"}

    @app.get("/", response_class=HTMLResponse)
    def dashboard(request: Request):
        with session_factory() as session:
            return templates.TemplateResponse(
                request, "dashboard.html", {**board_context(session), "active": "top", "refresh": refresh_state()}
            )

    @app.get("/board", response_class=HTMLResponse)
    def board(request: Request):
        with session_factory() as session:
            return board_response(request, session)

    @app.post("/jobs/{job_id}/applied", response_class=HTMLResponse)
    def mark_applied(request: Request, job_id: int):
        with session_factory() as session:
            set_applied(session, job_id, True)
            return board_response(request, session)

    @app.post("/jobs/{job_id}/dismiss", response_class=HTMLResponse)
    def dismiss(request: Request, job_id: int):
        with session_factory() as session:
            job = get_job(session, job_id)
            job.status = STATUS_DISMISSED
            session.commit()
            return board_response(request, session, undo=job)

    @app.post("/jobs/{job_id}/restore", response_class=HTMLResponse)
    def restore_from_board(request: Request, job_id: int):
        with session_factory() as session:
            restore_job(session, job_id)
            return board_response(request, session)

    @app.get("/dismissed", response_class=HTMLResponse)
    def dismissed_page(request: Request):
        with session_factory() as session:
            rows = session.scalars(
                select(Job).where(Job.status == STATUS_DISMISSED).order_by(Job.priority.desc(), Job.id)
            ).all()
            return templates.TemplateResponse(
                request, "dismissed.html", {"rows": rows, "active": "dismissed", "demo": demo}
            )

    @app.post("/dismissed/{job_id}/restore", response_class=HTMLResponse)
    def restore_from_page(job_id: int):
        with session_factory() as session:
            restore_job(session, job_id)
        return HTMLResponse("")

    def applied_rows(session: Session) -> list[Application]:
        return session.scalars(
            select(Application)
            .options(joinedload(Application.job))
            .where(Application.applied.is_(True))
            .order_by(Application.date_applied.desc(), Application.job_id.desc())
        ).all()

    def stage_counts(rows: list[Application]) -> list[tuple[str, int]]:
        counts = Counter(application.stage for application in rows)
        return [(label, counts[value]) for value, label in STAGES.items() if counts[value]]

    def counts_fragment(request: Request, session: Session) -> str:
        """Updates the counts line alongside whatever a response swaps in."""
        context = {"stage_counts": stage_counts(applied_rows(session)), "oob": True}
        return templates.get_template("_stage_counts.html").render(request=request, **context)

    @app.get("/applied", response_class=HTMLResponse)
    def applied_page(request: Request):
        with session_factory() as session:
            rows = applied_rows(session)
            return templates.TemplateResponse(
                request, "applied.html",
                {"rows": rows, "active": "applied", "demo": demo, "closed": STATUS_CLOSED, "stages": STAGES,
                 "stage_counts": stage_counts(rows)},
            )

    @app.post("/applied/{job_id}/uncheck", response_class=HTMLResponse)
    def uncheck(request: Request, job_id: int):
        with session_factory() as session:
            set_applied(session, job_id, False)
            return HTMLResponse(counts_fragment(request, session))

    @app.post("/applied/{job_id}/stage", response_class=HTMLResponse)
    def save_stage(request: Request, job_id: int, stage: str = Form(...)):
        if stage not in STAGES:
            raise HTTPException(400, "Unknown stage")
        with session_factory() as session:
            application = session.get(Application, job_id)
            if application is None:
                raise HTTPException(404, "Application not found")
            application.stage = stage
            session.commit()
            return HTMLResponse('<span class="saved">Saved</span>' + counts_fragment(request, session))

    @app.post("/applied/{job_id}/notes", response_class=HTMLResponse)
    def save_notes(job_id: int, notes: str = Form("")):
        with session_factory() as session:
            application = session.get(Application, job_id)
            if application is None:
                raise HTTPException(404, "Application not found")
            application.notes = notes[:2000]
            session.commit()
        return HTMLResponse('<span class="saved">Saved</span>')

    @app.get("/applied.csv")
    def export_csv():
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(["title", "company", "link", "date_posted", "date_applied", "stage", "status", "notes"])
        with session_factory() as session:
            for application in applied_rows(session):
                job = application.job
                writer.writerow(
                    [csv_cell(v) for v in (job.title, job.company, job.url, job.date_posted,
                                           application.date_applied, STAGES.get(application.stage, application.stage),
                                           job.status, application.notes)]
                )
        return Response(
            buffer.getvalue().encode("utf-8-sig"),
            media_type="text/csv",
            headers={"Content-Disposition": 'attachment; filename="applied_jobs.csv"'},
        )

    def refresh_state() -> dict:
        if manager is None:
            return {"running": False, "message": "", "errors": [], "run": None}
        run = manager.finished_run
        return {"running": manager.running, "message": manager.message, "errors": run.errors if run else [], "run": run}

    @app.post("/refresh", response_class=HTMLResponse)
    def start_refresh(request: Request):
        if demo or manager is None:
            return HTMLResponse('<span class="muted">Refresh is off in demo mode, so no real jobs mix in.</span>')
        manager.start()
        return templates.TemplateResponse(request, "_refresh.html", {"refresh": refresh_state()})

    @app.get("/refresh/status", response_class=HTMLResponse)
    def refresh_status(request: Request):
        state = refresh_state()
        response = templates.TemplateResponse(request, "_refresh.html", {"refresh": state})
        if not state["running"]:
            response.headers["HX-Trigger"] = "refreshDone"
        return response

    return app
