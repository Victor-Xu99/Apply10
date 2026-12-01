"""Apply10 entry point. Run `python run.py` for the app, or see --help for the other commands."""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from dotenv import load_dotenv

from app.config import ROOT, Settings, load_settings
from app.db import make_engine, make_session_factory, migrate
from app.profile import write_profile

log = logging.getLogger("apply10")
RESUME = ROOT / "resume" / "Victor-Xu-Resume.pdf"
PROFILE = ROOT / "profile.yaml"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Local job tracker and Top 10 recommender")
    parser.add_argument("--demo", action="store_true", help="run the UI on fake jobs in demo.db")
    parser.add_argument("--refresh", action="store_true", help="fetch and rescore jobs, then exit")
    parser.add_argument("--rescore", action="store_true", help="rescore stored jobs after config edits, then exit")
    parser.add_argument("--parse-resume", action="store_true", help="generate profile.yaml from the resume PDF")
    parser.add_argument("--check-sources", action="store_true", help="count jobs on every configured board, then exit")
    parser.add_argument("--force", action="store_true", help="with --refresh: ignore the cache. With --parse-resume: overwrite profile.yaml")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--open", action="store_true", help="open the browser too, or just open it if the app is already running")
    return parser.parse_args()


def pause_before_closing(message: str) -> None:
    """The shortcut's window would vanish before the message could be read."""
    print(message)
    try:
        input("Press Enter to close this window.")
    except EOFError:
        pass


def check_sources(settings: Settings) -> int:
    from app.sources import all_sources
    from app.sources.base import run_sources
    from app.sources.http import CachedClient

    client = CachedClient(ROOT / "cache", settings.fetch)
    results, notes = run_sources(all_sources(), client, settings)
    client.close()
    for result in sorted(results, key=lambda r: r.scope):
        print(f"{result.scope:45} {'FAILED: ' + result.error if result.error else len(result.jobs)}")
    for note in notes:
        print(note)
    return 0


def main() -> int:
    args = parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    # Request URLs can contain API keys, so keep httpx below INFO.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("alembic").setLevel(logging.WARNING)
    load_dotenv(ROOT / ".env")

    if args.open:
        from app.launcher import OTHER, RUNNING, probe, url_for

        state = probe(args.port)
        if state == RUNNING:
            import webbrowser

            log.info("Apply10 is already running, so this just opens it.")
            webbrowser.open(url_for(args.port))
            return 0
        if state == OTHER:
            pause_before_closing(f"Another program is using port {args.port}. Close it, or start Apply10 with --port.")
            return 1

    if args.parse_resume or not PROFILE.exists():
        if RESUME.exists():
            write_profile(RESUME, PROFILE, force=args.force)
        else:
            log.warning("No resume at %s, so profile.yaml wasn't generated", RESUME)
        if args.parse_resume:
            return 0

    settings = load_settings()
    if args.check_sources:
        return check_sources(settings)

    db_path: Path = ROOT / ("demo.db" if args.demo else "jobs.db")
    migrate(db_path)
    session_factory = make_session_factory(make_engine(db_path))

    from app.refresh import RefreshManager, rescore_all, run_refresh

    if args.refresh or args.rescore:
        if args.demo:
            log.error("--refresh and --rescore work on your real data, so they can't be combined with --demo")
            return 2
        if args.rescore:
            with session_factory() as session:
                log.info("Rescored %d jobs", rescore_all(session, settings))
            return 0
        from app.sources import all_sources

        run = run_refresh(session_factory, settings, all_sources(), force=args.force, on_progress=log.info)
        for error in run.errors:
            log.warning(error)
        return 0

    import uvicorn

    from app.web.routes import create_app

    if args.demo:
        from app.demo import demo_settings, seed_demo

        load = lambda: demo_settings(load_settings())  # noqa: E731
        with session_factory() as session:
            if not seed_demo(session, load()):
                rescore_all(session, load())  # Demo jobs are few, so keep their scores current with the code.
        app = create_app(session_factory, load, manager=None, demo=True)
    else:
        from app.sources import all_sources

        from app.launcher import url_for

        manager = RefreshManager(session_factory, load_settings, all_sources, app_url=url_for(args.port))
        manager.start_schedule()
        app = create_app(session_factory, load_settings, manager)

    log.info("Open http://127.0.0.1:%d", args.port)
    if not args.open:
        uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
        return 0

    from app.launcher import open_when_ready

    print(f"Apply10 is running at http://127.0.0.1:{args.port}. Close this window to stop it.")
    open_when_ready(args.port)
    try:
        uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
    except SystemExit as exc:  # uvicorn exits this way when it can't start, such as when the port is taken.
        if exc.code:
            pause_before_closing("Apply10 couldn't start. See the message above.")
        return int(exc.code or 0)
    return 0


if __name__ == "__main__":
    sys.exit(main())
