"""FastAPI app: Top 10, browse, Applied, Insights, companies, weights and refresh controls."""
from __future__ import annotations

import base64
import csv
import io
import math
import re
import zipfile
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable
from urllib.parse import urlencode, urlsplit

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, joinedload, selectinload, sessionmaker

from app import autofill, letters, manual
from app.config import Settings, save_weights
from app.dedupe import normalize_company
from app.models import (STAGES, STATUS_CLOSED, STATUS_DISMISSED, STATUS_OPEN, Application, AppState, CompanyNote,
                        CoverLetter, Job, RefreshRun, utcnow)
from app.refresh import RefreshManager, rescore_all
from app.scoring.engine import LABELS, badge
from app.top10 import priority_companies, select_top
from app.tracking import days_waiting, follow_up_status, insights, interviews_ics, record_stage, skill_gaps

HERE = Path(__file__).parent
EXTENSION = HERE.parent.parent / "extension"
LOCAL_HOSTS = {"localhost", "127.0.0.1", "[::1]", "::1"}
PAGE_SIZE = 50
NEW_VISIT_GAP = timedelta(minutes=30)  # A visit after this long is a new visit for the New badge.
WORK_MODES = ["remote", "hybrid", "onsite", "unknown"]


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




def parse_local_datetime(value: str) -> datetime | None:
    """The value of a datetime-local input, or None when it's blank."""
    value = (value or "").strip()
    if not value:
        return None
    try:
        return datetime.fromisoformat(value).replace(tzinfo=None, second=0, microsecond=0)
    except ValueError as exc:
        raise HTTPException(400, "Couldn't read that date and time") from exc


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
    templates.env.filters["company_key"] = normalize_company
    templates.env.globals["stage_labels"] = STAGES
    # Part of each script and style link, so an update never runs with the browser's old copies.
    templates.env.globals["asset_version"] = int(max(f.stat().st_mtime for f in (HERE / "static").iterdir()))

    @app.middleware("http")
    async def reject_other_sites(request: Request, call_next):
        # Another website can point its own address at this PC (DNS rebinding) and then read these pages as its own.
        # The browser still sends that site's address as the host, so answer only to this PC's own names.
        try:
            host = urlsplit(f"//{request.headers.get('host', '')}").hostname
        except ValueError:
            host = None
        if host not in LOCAL_HOSTS:
            return JSONResponse({"detail": "Open Apply10 at http://127.0.0.1"}, status_code=403)
        # There's no login, so stop other websites from posting to this local server.
        if request.method not in {"GET", "HEAD"}:
            origin = request.headers.get("origin")
            # The Fill application extension calls these from its own origin. They need a token instead.
            extension = (origin or "").startswith(("chrome-extension://", "moz-extension://")) and request.url.path.startswith("/autofill/api/")
            if origin and not extension and urlsplit(origin).hostname not in {h.strip("[]") for h in LOCAL_HOSTS}:
                return JSONResponse({"detail": "Cross-site request rejected"}, status_code=403)
        response = await call_next(request)
        if request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-cache"  # Keep a copy, but check that it's current before using it.
        return response

    def page(request: Request, template: str, active: str, /, **context) -> HTMLResponse:
        settings_now = load_settings()
        return templates.TemplateResponse(
            request, template, {"active": active, "demo": demo, "top_n": settings_now.top_n, **context}
        )

    # ---------- Small stored values ----------

    def get_state(session: Session, key: str) -> str | None:
        row = session.get(AppState, key)
        return row.value if row else None

    def set_state(session: Session, key: str, value: str) -> None:
        row = session.get(AppState, key)
        if row is None:
            session.add(AppState(key=key, value=value))
        else:
            row.value = value

    def new_since(session: Session) -> datetime | None:
        """Jobs first seen after this get the New badge. It's the start of your previous visit."""
        value = get_state(session, "visit_prev")
        return datetime.fromisoformat(value) if value else None

    def mark_visit(session: Session) -> None:
        now = utcnow()
        last = get_state(session, "visit_last")
        if last is None:
            set_state(session, "visit_prev", now.isoformat())
        elif now - datetime.fromisoformat(last) > NEW_VISIT_GAP:
            set_state(session, "visit_prev", last)
        set_state(session, "visit_last", now.isoformat())
        session.commit()

    def noted_companies(session: Session) -> set[str]:
        return set(session.scalars(
            select(CompanyNote.company_key).where(or_(CompanyNote.notes != "", CompanyNote.contacts != ""))
        ))

    # ---------- Top 10 ----------

    def applied_ids_query():
        return select(Application.job_id).where(Application.applied.is_(True))

    def summary(session: Session) -> dict:
        last = session.scalar(
            select(RefreshRun).where(RefreshRun.finished_at.is_not(None)).order_by(RefreshRun.id.desc()).limit(1)
        )
        count = lambda *where: session.scalar(select(func.count()).select_from(Job).where(*where))  # noqa: E731
        applied = session.scalar(
            select(func.count()).select_from(Application).where(Application.applied.is_(True))
        )
        since = new_since(session)
        eligible = (Job.status == STATUS_OPEN, Job.filter_reason.is_(None), Job.id.not_in(applied_ids_query()))
        return {
            "last": last,
            "applied": applied,
            "applied_today": session.scalar(select(func.count()).select_from(Application).where(
                Application.applied.is_(True), Application.date_applied == date.today())),
            "eligible": count(*eligible),
            "new": count(*eligible, Job.first_seen > since) if since else 0,
            "tracked": count(),
        }

    def board_context(session: Session) -> dict:
        settings_now = load_settings()  # Read fresh, so config edits apply without a restart.
        rows = select_top(session, settings_now)
        return {"rows": rows, "summary": summary(session), "demo": demo, "top_n": settings_now.top_n,
                "new_since": new_since(session), "noted": noted_companies(session),
                "follow_ups": len(follow_up_rows(session, settings_now))}

    def board_response(request: Request, session: Session, undo: Job | None = None) -> HTMLResponse:
        return templates.TemplateResponse(request, "_board.html", {**board_context(session), "undo": undo})

    def get_job(session: Session, job_id: int) -> Job:
        job = session.get(Job, job_id)
        if job is None:
            raise HTTPException(404, "Job not found")
        return job

    def set_applied(session: Session, job_id: int, applied: bool) -> None:
        job = get_job(session, job_id)
        application = session.get(Application, job_id)
        if application is None:
            application = Application(job_id=job_id, notes="")
            session.add(application)
        application.applied = applied
        application.date_applied = date.today() if applied else None
        if applied:
            application.priority_at_apply = job.priority
            application.last_follow_up = None
            application.stage = ""  # A new application starts over at Applied, with a fresh history entry.
            record_stage(application, "applied")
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
            mark_visit(session)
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

    # ---------- Browse every eligible job ----------

    def browse_row(job: Job, settings_now: Settings) -> dict:
        favored = priority_companies(settings_now)
        label = (settings_now.raw.get("priority_companies") or {}).get("label") or "Priority"
        return {"job": job, "priority": job.priority, "badge": badge(job.priority, settings_now.badges),
                "priority_label": label if normalize_company(job.company) in favored else None,
                "also_in": [], "more_locations": 0}

    @app.get("/jobs", response_class=HTMLResponse)
    def browse(request: Request, q: str = "", level: str = "", mode: str = "", loc: str = "", new: bool = False,
               fill: bool = False, sort: str = "score", page_no: int = 1):
        settings_now = load_settings()
        cutoffs = settings_now.badges
        params = {"q": q, "level": level, "mode": mode, "loc": loc, "new": new, "fill": fill, "sort": sort}
        with session_factory() as session:
            saved = get_state(session, "browse_filters") or ""
            if not request.query_params and saved:
                return RedirectResponse(f"/jobs?{saved}", status_code=303)
            # Only the filter form and Clear always send q. Links from the Top 10 don't, so they never replace saved filters.
            if "q" in request.query_params:
                chosen = {k: "true" if v is True else v for k, v in params.items() if v and (k, v) != ("sort", "score")}
                current = urlencode({"q": q, **chosen}) if chosen else ""
                if current != saved:
                    set_state(session, "browse_filters", current)
                    session.commit()
            since = new_since(session)
            where = [Job.status == STATUS_OPEN, Job.filter_reason.is_(None), Job.id.not_in(applied_ids_query())]
            if q.strip():
                term = f"%{q.strip()}%"
                where.append(or_(Job.title.ilike(term), Job.company.ilike(term)))
            if loc.strip():
                where.append(Job.location.ilike(f"%{loc.strip()}%"))
            if mode in WORK_MODES:
                where.append(Job.work_mode == mode)
            if level == "high":
                where.append(Job.priority >= cutoffs["high"])
            elif level == "medium":
                where += [Job.priority >= cutoffs["medium"], Job.priority < cutoffs["high"]]
            elif level == "low":
                where.append(Job.priority < cutoffs["medium"])
            if new and since:
                where.append(Job.first_seen > since)
            order = {
                "newest": [Job.date_posted.desc().nulls_last(), Job.priority.desc()],
                "pay": [func.coalesce(Job.salary_max, Job.salary_min).desc().nulls_last(), Job.priority.desc()],
                "company": [Job.company, Job.priority.desc()],
            }.get(sort, [Job.priority.desc(), Job.date_posted.desc().nulls_last()])
            query = select(Job).where(*where).order_by(*order, Job.id)
            if fill:
                # SQL narrows the list to likely links. apply_url then decides, so this always matches the button.
                likely = or_(*(Job.url.ilike(f"%{text}%") for text in autofill.LINK_HINTS))
                fillable = [j for j in session.scalars(query.where(likely).options(selectinload(Job.links))) if j.apply_url]
                total = len(fillable)
            else:
                total = session.scalar(select(func.count()).select_from(Job).where(*where))
            pages = max(1, math.ceil(total / PAGE_SIZE))
            page_no = min(max(1, page_no), pages)
            start = (page_no - 1) * PAGE_SIZE
            jobs = fillable[start:start + PAGE_SIZE] if fill else session.scalars(query.offset(start).limit(PAGE_SIZE)).all()
            return page(request, "browse.html", "browse", rows=[browse_row(j, settings_now) for j in jobs],
                        total=total, page_no=page_no, pages=pages, params=params, modes=WORK_MODES,
                        new_since=since, noted=noted_companies(session))

    def browse_done(request: Request, message: str, job: Job, undo: bool) -> HTMLResponse:
        return templates.TemplateResponse(request, "_browse_done.html", {"message": message, "job": job, "undo": undo})

    @app.post("/browse/{job_id}/applied", response_class=HTMLResponse)
    def browse_applied(request: Request, job_id: int):
        with session_factory() as session:
            set_applied(session, job_id, True)
            return browse_done(request, "Marked as applied:", get_job(session, job_id), undo=False)

    @app.post("/browse/{job_id}/dismiss", response_class=HTMLResponse)
    def browse_dismiss(request: Request, job_id: int):
        with session_factory() as session:
            job = get_job(session, job_id)
            job.status = STATUS_DISMISSED
            session.commit()
            return browse_done(request, "Dismissed", job, undo=True)

    @app.post("/browse/{job_id}/restore", response_class=HTMLResponse)
    def browse_restore(request: Request, job_id: int):
        with session_factory() as session:
            restore_job(session, job_id)
            job = get_job(session, job_id)
            return templates.TemplateResponse(
                request, "_job_rows.html",
                {"row": browse_row(job, load_settings()), "mode": "browse", "new_since": new_since(session),
                 "noted": noted_companies(session)},
            )

    @app.get("/filtered", response_class=HTMLResponse)
    def filtered_page(request: Request, reason: str = ""):
        from app.refresh import reason_group

        with session_factory() as session:
            last = session.scalar(
                select(RefreshRun).where(RefreshRun.finished_at.is_not(None), RefreshRun.dropped.is_not(None))
                .order_by(RefreshRun.id.desc()).limit(1)
            )
            dropped = (last.dropped if last else None) or {}
            stored = session.scalars(
                select(Job).where(Job.status == STATUS_OPEN, Job.filter_reason.is_not(None))
                .order_by(Job.priority.desc())
            ).all()
            counts = Counter(dropped.get("counts") or {})
            counts.update(reason_group(job.filter_reason) for job in stored)
            examples = [
                {"title": j.title, "company": j.company, "url": j.url, "location": j.location,
                 "reason": j.filter_reason, "group": reason_group(j.filter_reason), "stored": True}
                for j in stored
            ] + list(dropped.get("examples") or [])
            if reason:
                examples = [e for e in examples if e["group"] == reason]
            return page(request, "filtered.html", "filtered", counts=counts.most_common(), examples=examples[:300],
                        shown_more=max(0, len(examples) - 300), reason=reason, run=last, total=sum(counts.values()))

    # ---------- Dismissed ----------

    @app.get("/dismissed", response_class=HTMLResponse)
    def dismissed_page(request: Request):
        with session_factory() as session:
            rows = session.scalars(
                select(Job).where(Job.status == STATUS_DISMISSED).order_by(Job.priority.desc(), Job.id)
            ).all()
            return page(request, "dismissed.html", "dismissed", rows=rows)

    @app.post("/dismissed/{job_id}/restore", response_class=HTMLResponse)
    def restore_from_page(job_id: int):
        with session_factory() as session:
            restore_job(session, job_id)
        return HTMLResponse("")

    # ---------- Applied ----------

    def applied_rows(session: Session) -> list[Application]:
        return session.scalars(
            select(Application)
            .options(joinedload(Application.job), selectinload(Application.events))
            .where(Application.applied.is_(True))
            .order_by(Application.date_applied.desc(), Application.job_id.desc())
        ).all()

    def follow_up_rows(session: Session, settings_now: Settings) -> list[Application]:
        cfg = settings_now.raw.get("follow_up")
        return [a for a in applied_rows(session) if follow_up_status(a, cfg)]

    def stage_counts(rows: list[Application]) -> list[tuple[str, int]]:
        counts = Counter(application.stage for application in rows)
        return [(label, counts[value]) for value, label in STAGES.items() if counts[value]]

    def counts_fragment(request: Request, session: Session) -> str:
        """Updates the counts line alongside whatever a response swaps in."""
        context = {"stage_counts": stage_counts(applied_rows(session)), "oob": True}
        return templates.get_template("_stage_counts.html").render(request=request, **context)

    def next_step_fragment(request: Request, application: Application, oob: bool = False) -> str:
        cfg = load_settings().raw.get("follow_up")
        return templates.get_template("_next_step.html").render(
            request=request, application=application, follow=follow_up_status(application, cfg),
            waiting=days_waiting(application), oob=oob,
        )

    def get_application(session: Session, job_id: int) -> Application:
        application = session.get(Application, job_id)
        if application is None:
            raise HTTPException(404, "Application not found")
        return application

    @app.get("/applied", response_class=HTMLResponse)
    def applied_page(request: Request, show: str = "", added: str = ""):
        settings_now = load_settings()
        cfg = settings_now.raw.get("follow_up")
        with session_factory() as session:
            rows = applied_rows(session)
            follows = {a.job_id: follow_up_status(a, cfg) for a in rows}
            needing = sum(1 for f in follows.values() if f)
            shown = [a for a in rows if follows[a.job_id]] if show == "follow" else rows
            upcoming = sorted((a for a in rows if a.interview_at and a.interview_at >= datetime.now()),
                              key=lambda a: a.interview_at)
            return page(request, "applied.html", "applied", rows=shown, closed=STATUS_CLOSED, stages=STAGES,
                        stage_counts=stage_counts(rows), follows=follows, needing=needing, show=show,
                        waiting={a.job_id: days_waiting(a) for a in rows}, upcoming=upcoming,
                        noted=noted_companies(session), added=added,
                        manual_ids={a.job_id for a in rows if manual.is_manual(a.job)})

    # ---------- Applications added by hand ----------

    def manual_form(request: Request, values: dict, job: Job | None = None, error: str = "") -> HTMLResponse:
        response = page(request, "manual.html", "applied", values=values, job=job, error=error, stages=STAGES,
                        found_via=manual.FOUND_VIA, today=date.today())
        response.status_code = 400 if error else 200
        return response

    def get_manual(session: Session, job_id: int) -> Job:
        job = get_job(session, job_id)
        if not manual.is_manual(job):
            raise HTTPException(400, "Only applications you added by hand can be edited or deleted")
        return job

    @app.get("/applied/new", response_class=HTMLResponse)
    def new_application(request: Request):
        return manual_form(request, {"date_applied": str(date.today())})

    @app.post("/applied/new", response_class=HTMLResponse)
    async def add_application(request: Request):
        form = dict(await request.form())
        with session_factory() as session:
            try:
                _, existing = manual.add(session, manual.read_form(form), load_settings())
            except manual.FormError as exc:
                return manual_form(request, form, error=str(exc))
        return RedirectResponse(f"/applied?added={'existing' if existing else 'new'}", status_code=303)

    @app.get("/applied/{job_id}/edit", response_class=HTMLResponse)
    def edit_application(request: Request, job_id: int):
        with session_factory() as session:
            job = get_manual(session, job_id)
            return manual_form(request, manual.form_values(job), job)

    @app.post("/applied/{job_id}/edit", response_class=HTMLResponse)
    async def save_application(request: Request, job_id: int):
        form = dict(await request.form())
        with session_factory() as session:
            job = get_manual(session, job_id)
            try:
                manual.edit(session, job, manual.read_form(form), load_settings())
            except manual.FormError as exc:
                return manual_form(request, form, job, str(exc))
        return RedirectResponse("/applied", status_code=303)

    @app.post("/applied/{job_id}/delete")
    def delete_application(job_id: int):
        with session_factory() as session:
            manual.delete(session, get_manual(session, job_id))
        return RedirectResponse("/applied", status_code=303)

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
            application = get_application(session, job_id)
            record_stage(application, stage)
            session.commit()
            return HTMLResponse('<span class="saved">Saved</span>' + counts_fragment(request, session)
                                + next_step_fragment(request, application, oob=True))

    @app.post("/applied/{job_id}/followed-up", response_class=HTMLResponse)
    def followed_up(request: Request, job_id: int):
        with session_factory() as session:
            application = get_application(session, job_id)
            application.last_follow_up = date.today()
            session.commit()
            return HTMLResponse(next_step_fragment(request, application))

    @app.post("/applied/{job_id}/interview", response_class=HTMLResponse)
    def save_interview(request: Request, job_id: int, interview_at: str = Form("")):
        with session_factory() as session:
            application = get_application(session, job_id)
            application.interview_at = parse_local_datetime(interview_at)
            session.commit()
            return HTMLResponse(next_step_fragment(request, application))

    @app.post("/applied/{job_id}/notes", response_class=HTMLResponse)
    def save_notes(job_id: int, notes: str = Form("")):
        with session_factory() as session:
            application = get_application(session, job_id)
            application.notes = notes[:2000]
            session.commit()
        return HTMLResponse('<span class="saved">Saved</span>')

    def ics_response(body: str, filename: str) -> Response:
        return Response(body.encode("utf-8"), media_type="text/calendar",
                        headers={"Content-Disposition": f'attachment; filename="{filename}"'})

    @app.get("/applied/{job_id}/interview.ics")
    def interview_ics(job_id: int):
        with session_factory() as session:
            application = session.scalar(
                select(Application).options(joinedload(Application.job)).where(Application.job_id == job_id)
            )
            if application is None or not application.interview_at:
                raise HTTPException(404, "No interview scheduled")
            return ics_response(interviews_ics([application]), f"interview-{job_id}.ics")

    @app.get("/interviews.ics")
    def all_interviews_ics():
        with session_factory() as session:
            return ics_response(interviews_ics(applied_rows(session)), "apply10-interviews.ics")

    @app.get("/applied.csv")
    def export_csv():
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(["title", "company", "link", "date_posted", "date_applied", "stage", "status",
                         "interview_at", "last_follow_up", "score_when_applied", "stage_history", "notes",
                         "found_via", "application_id"])
        with session_factory() as session:
            for application in applied_rows(session):
                job = application.job
                history = "; ".join(f"{STAGES.get(e.stage, e.stage)} {e.happened_on}" for e in application.events)
                writer.writerow(
                    [csv_cell(v) for v in (job.title, job.company, job.url, job.date_posted,
                                           application.date_applied, STAGES.get(application.stage, application.stage),
                                           job.status, application.interview_at, application.last_follow_up,
                                           application.priority_at_apply, history, application.notes,
                                           (job.meta or {}).get("found_via"), (job.meta or {}).get("application_id"))]
                )
        return Response(
            buffer.getvalue().encode("utf-8-sig"),
            media_type="text/csv",
            headers={"Content-Disposition": 'attachment; filename="applied_jobs.csv"'},
        )

    # ---------- Insights ----------

    @app.get("/insights", response_class=HTMLResponse)
    def insights_page(request: Request):
        settings_now = load_settings()
        with session_factory() as session:
            rows = applied_rows(session)
            stats = insights(rows, settings_now.raw, priority_companies(settings_now))
            eligible_scores = session.scalars(
                select(Job.scores).where(Job.status == STATUS_OPEN, Job.filter_reason.is_(None))
            ).all()
            return page(request, "insights.html", "insights", stats=stats, gaps=skill_gaps(eligible_scores),
                        eligible=len(eligible_scores), applications=len(rows))

    # ---------- Companies ----------

    def company_names(session: Session) -> dict[str, str]:
        """Normalized key to the name as shown, for every company with a job or a note."""
        names: dict[str, str] = {}
        for name in session.scalars(select(Job.company).distinct()):
            names.setdefault(normalize_company(name), name)
        for note in session.scalars(select(CompanyNote)):
            names.setdefault(note.company_key, note.company)
        return names

    @app.get("/companies", response_class=HTMLResponse)
    def companies_page(request: Request, q: str = ""):
        with session_factory() as session:
            applied_ids = set(session.scalars(applied_ids_query()))
            stats: dict[str, dict] = {}

            def entry_for(key: str, name: str) -> dict:
                return stats.setdefault(key, {"name": name, "key": key, "open": 0, "applied": 0, "noted": False})

            for job_id, company, status, reason in session.execute(
                select(Job.id, Job.company, Job.status, Job.filter_reason)
            ):
                entry = entry_for(normalize_company(company), company)
                if job_id in applied_ids:
                    entry["applied"] += 1
                elif status == STATUS_OPEN and reason is None:
                    entry["open"] += 1
            for note in session.scalars(select(CompanyNote)):
                entry_for(note.company_key, note.company)["noted"] = bool(note.notes or note.contacts)
            rows = [e for e in stats.values() if e["open"] or e["applied"] or e["noted"]]
            if q.strip():
                rows = [e for e in rows if q.strip().lower() in e["name"].lower()]
            rows.sort(key=lambda e: (not e["noted"], -e["applied"], -e["open"], e["name"].lower()))
            return page(request, "companies.html", "companies", rows=rows, q=q)

    @app.get("/company", response_class=HTMLResponse)
    def company_page(request: Request, name: str):
        key = normalize_company(name)
        settings_now = load_settings()
        with session_factory() as session:
            display = company_names(session).get(key) if key else None
            if display is None:
                raise HTTPException(404, "Company not found")
            note = session.get(CompanyNote, key)
            applications = {a.job_id: a for a in applied_rows(session)}
            jobs = [j for j in session.scalars(select(Job).order_by(Job.priority.desc()))
                    if normalize_company(j.company) == key]
            return page(request, "company.html", "companies", name=display, note=note, jobs=jobs,
                        applications=applications, closed=STATUS_CLOSED, dismissed=STATUS_DISMISSED,
                        cutoffs=settings_now.badges)

    @app.post("/company/notes", response_class=HTMLResponse)
    def save_company_notes(name: str = Form(...), notes: str = Form(""), contacts: str = Form("")):
        key = normalize_company(name)
        if not key:
            raise HTTPException(400, "Company name is required")
        with session_factory() as session:
            note = session.get(CompanyNote, key)
            if note is None:
                note = CompanyNote(company_key=key, company=name.strip()[:200])
                session.add(note)
            note.notes, note.contacts, note.updated_at = notes[:5000], contacts[:5000], utcnow()
            session.commit()
        return HTMLResponse('<span class="saved">Saved</span>')

    # ---------- Cover letters ----------

    def letter_model() -> str:
        return str((load_settings().raw.get("cover_letter") or {}).get("model") or letters.DEFAULT_MODEL)

    def save_letter(session: Session, job_id: int, **values: str) -> CoverLetter:
        letter = session.get(CoverLetter, job_id)
        if letter is None:
            letter = CoverLetter(job_id=job_id, body="", previous="", posting="")
            session.add(letter)
        for name, value in values.items():
            setattr(letter, name, value.replace("\r\n", "\n"))
        letter.updated_at = utcnow()
        session.commit()
        return letter

    def letter_context(session: Session, job: Job, error: letters.LetterError | None = None) -> dict:
        letter = session.get(CoverLetter, job.id)
        warnings: list[str] = []
        if letter and letter.body:
            try:
                warnings = letters.check_claims(letter.body, letters.read_resume(), load_settings().profile.get("skills") or [],
                                                job.description or letter.posting)
            except letters.LetterError as exc:
                error = error or exc
        return {"job": job, "letter": letter, "warnings": warnings, "error": error, "model": letter_model()}

    @app.get("/letter/{job_id}", response_class=HTMLResponse)
    def letter_page(request: Request, job_id: int):
        with session_factory() as session:
            job = get_job(session, job_id)
            note = session.get(CompanyNote, normalize_company(job.company))
            return page(request, "letter.html", "", has_notes=bool(note and note.notes.strip()),
                        **letter_context(session, job, letters.problem(letter_model())))

    @app.post("/letter/{job_id}/write", response_class=HTMLResponse)
    def write_letter(request: Request, job_id: int, body: str = Form(""), posting: str = Form(""),
                     instruction: str = Form(""), use_notes: bool = Form(False)):
        with session_factory() as session:
            job = get_job(session, job_id)
            # Save first, so a failed draft can't lose your edits or the posting you pasted.
            values = {"body": body[:20000]}
            if not job.description:
                values["posting"] = posting[:40000]
            letter = save_letter(session, job_id, **values)
            note = session.get(CompanyNote, normalize_company(job.company)) if use_notes else None
            details = {"title": job.title, "company": job.company, "posting": job.description or letter.posting,
                       "notes": note.notes if note else "", "request": instruction, "draft": letter.body}
        # No database session is held while the model writes, which can take a minute.
        error = None
        text = ""
        try:
            if not details["posting"].strip():
                raise letters.LetterError("Paste the job description first, so the letter has something to match.")
            text = letters.write_letter(model=letter_model(), resume=letters.read_resume(), **details)
        except letters.LetterError as exc:
            error = exc
        with session_factory() as session:
            if text:
                save_letter(session, job_id, body=text, previous=details["draft"])
            return templates.TemplateResponse(request, "_letter.html",
                                              letter_context(session, get_job(session, job_id), error))

    @app.post("/letter/{job_id}/save", response_class=HTMLResponse)
    def save_letter_edits(job_id: int, body: str = Form("")):
        with session_factory() as session:
            get_job(session, job_id)
            save_letter(session, job_id, body=body[:20000])
        return HTMLResponse('<span class="saved">Saved</span>')

    @app.post("/letter/{job_id}/undo", response_class=HTMLResponse)
    def undo_letter(request: Request, job_id: int, body: str = Form("")):
        """Swap the draft with the one before it, so doing it twice changes nothing."""
        with session_factory() as session:
            job = get_job(session, job_id)
            letter = session.get(CoverLetter, job_id)
            if letter and letter.previous:
                save_letter(session, job_id, body=letter.previous, previous=body[:20000])
            return templates.TemplateResponse(request, "_letter.html", letter_context(session, job))

    @app.post("/letter/{job_id}/docx")
    def letter_docx(job_id: int, body: str = Form("")):
        """Built from the text on the page, so the file always has your latest edits."""
        with session_factory() as session:
            job = get_job(session, job_id)
            if not body.strip():
                raise HTTPException(400, "The letter is empty")
            save_letter(session, job_id, body=body[:20000])
            company = re.sub(r"[^A-Za-z0-9]+", "-", job.company).strip("-") or "letter"
        return Response(letters.to_docx(body.replace("\r\n", "\n")),
                        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                        headers={"Content-Disposition": f'attachment; filename="Cover-Letter-{company}.docx"'})

    # ---------- Filling applications ----------

    tokens = autofill.Tokens()

    def saved_answers(session: Session) -> dict[str, str]:
        saved = autofill.load_answers(session)
        if saved is not None:
            return saved
        try:
            return autofill.default_answers(letters.read_resume(), load_settings().profile)
        except letters.LetterError:
            return {}

    @app.get("/answers", response_class=HTMLResponse)
    def answers_page(request: Request, saved: bool = False):
        with session_factory() as session:
            return page(request, "answers.html", "answers", sections=autofill.SECTIONS, answers=saved_answers(session),
                        never_saved=autofill.load_answers(session) is None, saved=saved,
                        extension_dir=EXTENSION)

    @app.get("/extension.xpi")
    def extension_file():
        """The extension as one file, which Zen and Firefox need for a lasting install."""
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(EXTENSION.iterdir()):
                if path.suffix in {".js", ".json"}:
                    archive.write(path, path.name)
        # Sent as a plain download, since the browser would try to install an .xpi type right away.
        return Response(buffer.getvalue(), media_type="application/octet-stream",
                        headers={"Content-Disposition": 'attachment; filename="apply10-autofill.xpi"'})

    @app.post("/answers")
    async def save_answers(request: Request):
        form = dict(await request.form())
        with session_factory() as session:
            autofill.save_answers(session, form)
        return RedirectResponse("/answers?saved=1", status_code=303)

    @app.post("/autofill/{job_id}/start")
    def start_autofill(request: Request, job_id: int):
        with session_factory() as session:
            job = get_job(session, job_id)
            if not job.apply_url:
                raise HTTPException(400, "Apply10 can't fill in this site's form")
            if autofill.load_answers(session) is None:
                return RedirectResponse("/answers", status_code=303)
            # The part after # stays in the browser. It tells the extension where to ask and with which token.
            return RedirectResponse(f"{job.apply_url}#apply10={request.url.port or 80}.{tokens.create(job_id)}", status_code=303)

    def autofill_job(session: Session, data: dict) -> Job:
        job_id = tokens.job_id(data.get("token"))
        if job_id is None:
            raise HTTPException(403, "This page's link to Apply10 expired. Click Fill application again.")
        return get_job(session, job_id)

    async def json_body(request: Request) -> dict:
        try:
            data = await request.json()
        except ValueError as exc:
            raise HTTPException(400, "Expected JSON") from exc
        if not isinstance(data, dict):
            raise HTTPException(400, "Expected a JSON object")
        return data

    @app.post("/autofill/api/fields")
    async def autofill_fields(request: Request):
        """What to enter in each field the extension found."""
        data = await json_body(request)
        with session_factory() as session:
            job = autofill_job(session, data)
            answers = saved_answers(session)
            letter = session.get(CoverLetter, job.id)
            fields = [f for f in (data.get("fields") or [])[:300] if isinstance(f, dict)]
            return {"answers": [autofill.match_field(f, answers) for f in fields],
                    "cover_letter": bool(letter and letter.body), "company": job.company}

    @app.post("/autofill/api/file")
    async def autofill_file(request: Request):
        data = await json_body(request)
        with session_factory() as session:
            job = autofill_job(session, data)
            letter = session.get(CoverLetter, job.id)
        if data.get("kind") == "resume" and letters.RESUME.exists():
            name, kind, content = letters.RESUME.name, "application/pdf", letters.RESUME.read_bytes()
        elif data.get("kind") == "cover_letter" and letter and letter.body:
            name, content = "Cover-Letter.docx", letters.to_docx(letter.body)
            kind = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        else:
            raise HTTPException(404, "File not found")
        return {"name": name, "type": kind, "data": base64.b64encode(content).decode()}

    @app.post("/autofill/api/draft")
    async def autofill_draft(request: Request):
        """A draft for one open question, written by the local model."""
        data = await json_body(request)
        with session_factory() as session:
            job = autofill_job(session, data)
            letter = session.get(CoverLetter, job.id)
            details = {"title": job.title, "company": job.company,
                       "posting": job.description or (letter.posting if letter else "")}
        try:
            text = await run_in_threadpool(
                lambda: letters.draft_answer(model=letter_model(), resume=letters.read_resume(),
                                             question=str(data.get("question") or ""), **details))
        except letters.LetterError as exc:
            return {"text": None, "error": str(exc)}
        return {"text": text}

    # ---------- Weights ----------

    def read_weights(form: dict, current: dict[str, float]) -> dict[str, float]:
        weights = {}
        for name in current:
            try:
                value = float(form.get(name, current[name]))
            except (TypeError, ValueError) as exc:
                raise HTTPException(400, f"Weight for {name} must be a number") from exc
            if not math.isfinite(value):
                raise HTTPException(400, f"Weight for {name} must be a number")
            weights[name] = min(100.0, max(0.0, value))
        if not any(weights.values()):
            raise HTTPException(400, "At least one weight must be above 0")
        return weights

    def preview_context(session: Session, settings_now: Settings, weights: dict[str, float]) -> dict:
        now_rows = select_top(session, settings_now)
        now_rank = {row["job"].id: i for i, row in enumerate(now_rows, 1)}
        preview = select_top(session, settings_now, weights)
        for i, row in enumerate(preview, 1):
            row["was"] = now_rank.get(row["job"].id)
            row["rank"] = i
        preview_ids = {row["job"].id for row in preview}
        total = sum(weights.values()) or 1
        return {
            "preview": preview,
            "shares": {name: round(100 * value / total) for name, value in weights.items()},
            "changed": weights != {k: float(v) for k, v in settings_now.weights.items()},
            "dropped_out": [row for row in now_rows if row["job"].id not in preview_ids],
        }

    @app.get("/tune", response_class=HTMLResponse)
    def tune_page(request: Request, saved: bool = False):
        settings_now = load_settings()
        weights = {k: float(v) for k, v in settings_now.weights.items()}
        with session_factory() as session:
            return page(request, "tune.html", "tune", weights=weights, labels=LABELS, saved=saved,
                        **preview_context(session, settings_now, weights))

    @app.post("/tune/preview", response_class=HTMLResponse)
    async def tune_preview(request: Request):
        settings_now = load_settings()
        weights = read_weights(dict(await request.form()), settings_now.weights)
        with session_factory() as session:
            return templates.TemplateResponse(request, "_tune_preview.html",
                                              {**preview_context(session, settings_now, weights), "demo": demo, "oob": True})

    @app.post("/tune/save")
    async def tune_save(request: Request):
        if demo:
            raise HTTPException(400, "Saving weights is off in demo mode, since it changes your real config.yaml")
        settings_now = load_settings()
        weights = read_weights(dict(await request.form()), settings_now.weights)
        save_weights(weights)
        with session_factory() as session:
            rescore_all(session, load_settings())
        return RedirectResponse("/tune?saved=1", status_code=303)

    # ---------- Refresh ----------

    def refresh_state() -> dict:
        if manager is None:
            return {"running": False, "message": "", "errors": [], "run": None, "next_auto": None, "seen": 0}
        run = manager.finished_run
        return {"running": manager.running, "message": manager.message, "errors": run.errors if run else [],
                "run": run, "next_auto": manager.next_auto, "seen": run.id if run else 0}

    @app.post("/refresh", response_class=HTMLResponse)
    def start_refresh(request: Request):
        if demo or manager is None:
            return HTMLResponse('<span class="muted">Refresh is off in demo mode, so no real jobs mix in.</span>')
        manager.start()
        return templates.TemplateResponse(request, "_refresh.html", {"refresh": refresh_state()})

    @app.get("/refresh/status", response_class=HTMLResponse)
    def refresh_status(request: Request, seen: int = -1):
        state = refresh_state()
        response = templates.TemplateResponse(request, "_refresh.html", {"refresh": state})
        # Reload the board only when a refresh finished since the page last looked, so an open panel stays open.
        if not state["running"] and (seen == -1 or state["seen"] != seen):
            response.headers["HX-Trigger"] = "refreshDone"
        return response

    return app
