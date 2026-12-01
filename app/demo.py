"""Fake jobs for `python run.py --demo`. They live in demo.db, never in jobs.db."""
from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Ratings, Settings
from app.dedupe import dedupe_key, normalize_company, url_key
from app.models import STATUS_CLOSED, STATUS_OPEN, Application, Job
from app.refresh import rescore_all
from app.sources.base import infer_work_mode
from app.tracking import record_stage

DEMO_RATINGS = {
    "Northwind Health": Ratings(wlb=9, reputation=8),
    "Lumen Ledger": Ratings(wlb=6, reputation=9),
    "Harbor Robotics": Ratings(wlb=3, reputation=7),
}

# title, company, location, mode, min pay, max pay, days ago, description
_JOBS = [
    ("Software Engineer, New Grad", "Northwind Health", "Remote - US", "remote", 125000, 145000, 2,
     "Build Python and FastAPI services with React and SQL for clinical teams. Flexible hours and unlimited PTO."),
    ("Software Engineer, New Grad", "Northwind Health", "Seattle, WA", "hybrid", 125000, 145000, 2,
     "Build Python and FastAPI services with React and SQL for clinical teams. Flexible hours and unlimited PTO."),
    ("Backend Engineer Intern, Summer 2027", "Lumen Ledger", "New York, NY", "hybrid", 104000, 124800, 1,
     "Python, SQL and Docker on our payments platform. Hybrid schedule with flexible working."),
    ("Data Engineer, Early Career", "Cedar Grove Analytics", "Pittsburgh, PA", "hybrid", 98000, 115000, 4,
     "ETL pipelines in Python and SQL with Airflow. We care about work-life balance."),
    ("Machine Learning Engineer, New Grad", "Harbor Robotics", "Seattle, WA", "onsite", 150000, 175000, 3,
     "Fast-paced team, on-call rotation and some weekend launches. Python, PyTorch, Docker and Git."),
    ("Full Stack Engineer I", "Maple Street Software", "State College, PA", "hybrid", 88000, 102000, 6,
     "TypeScript, React, .NET and SQL. Requires 0-2 years of experience. Generous PTO."),
    ("Security Software Engineer, Associate", "Bastion Labs", "Washington, DC", "onsite", 110000, 130000, 5,
     "Java, C and Python for detection tooling. Requires 1-2 years of experience."),
    ("Software Engineering Intern, Summer 2027", "Tidepool Systems", "San Francisco, CA", "onsite", 112000, 124800, 7,
     "Work in Go, Kubernetes, and Python on our infrastructure team."),
    ("Junior Developer", "Ridgeline Apps", "Austin, TX", "remote", None, None, 9,
     "Remote-first company with a 4-day work week. JavaScript, TypeScript and React."),
    ("Biomedical Software Engineer, Entry Level", "Helix Imaging", "Boston, MA", "hybrid", 95000, 112000, 10,
     "Python, NumPy and Pandas for medical imaging pipelines, including fMRI data."),
    ("Associate Data Scientist", "Corner Store Metrics", "Chicago, IL", None, None, None, 12,
     "Scikit-learn, Pandas, SQL. Startup hustle and long hours are part of the fun."),
    ("Software Engineer, University Grad", "Quillon Finance", "Charlotte, NC", "onsite", 90000, 100000, 8,
     "Java and SQL. No remote work."),
    ("Platform Engineer, New Grad", "Stackyard", "Denver, CO", "hybrid", 118000, 135000, 14,
     "Terraform, AWS, Docker and Python. Flexible schedule."),
    ("Junior Frontend Developer", "Pixel Orchard", "Omaha, NE", "onsite", 62000, 70000, 20,
     "HTML, CSS, JavaScript and React."),
    ("Software Engineer Intern", "Open Trail Labs", None, None, None, None, 16,
     "A short posting with almost no details."),
    ("Software Developer, New Grad", "Old Mill Software", "Philadelphia, PA", "hybrid", 92000, 105000, 30,
     "Java, Python, SQL and Git. This listing is marked possibly closed in the demo."),
]


def demo_settings(settings: Settings) -> Settings:
    settings.ratings = {**settings.ratings, **{normalize_company(k): v for k, v in DEMO_RATINGS.items()}}
    return settings


def seed_demo(session: Session, settings: Settings) -> bool:
    """Seed only an empty database, so your demo clicks survive a restart."""
    if session.scalar(select(func.count()).select_from(Job)):
        return False
    today = date.today()
    for index, (title, company, location, mode, low, high, age, text) in enumerate(_JOBS):
        url = f"https://example.com/demo/{index}"
        session.add(
            Job(
                source="demo", source_id=str(index), title=title, company=company, url=url, url_key=url_key(url),
                dedupe_key=dedupe_key(company, title, location), location=location,
                work_mode=infer_work_mode(mode, location, text), date_posted=today - timedelta(days=age),
                salary_min=low, salary_max=high, description=text, meta={"level_hint": "demo"},
                status=STATUS_CLOSED if "possibly closed" in text else STATUS_OPEN,
            )
        )
    session.flush()
    applied = session.scalar(select(Job).where(Job.title == "Software Developer, New Grad"))
    application = Application(job_id=applied.id, applied=True, date_applied=today - timedelta(days=3),
                              notes="Demo: referred by a friend.", priority_at_apply=applied.priority)
    record_stage(application, "applied", today - timedelta(days=3))
    session.add(application)
    session.commit()
    rescore_all(session, settings)
    return True
