"""Engine setup and Alembic migrations, with a backup before any schema change."""
from __future__ import annotations

import logging
import shutil
from datetime import datetime
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from app.config import ROOT

log = logging.getLogger(__name__)


def make_engine(db_path: Path) -> Engine:
    engine = create_engine(
        f"sqlite:///{db_path.as_posix()}", connect_args={"check_same_thread": False, "timeout": 30}
    )

    @event.listens_for(engine, "connect")
    def _pragmas(conn, _record) -> None:
        cursor = conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.close()

    return engine


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False)


def _alembic_config(db_path: Path) -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    # '%' is special in ConfigParser values.
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path.as_posix()}".replace("%", "%%"))
    return cfg


def _is_current(engine: Engine, cfg: Config) -> bool:
    head = ScriptDirectory.from_config(cfg).get_current_head()
    with engine.connect() as conn:
        return MigrationContext.configure(conn).get_current_revision() == head


def migrate(db_path: Path) -> None:
    """Bring the database to the latest schema, backing up an existing file first."""
    cfg = _alembic_config(db_path)
    engine = make_engine(db_path)
    try:
        existed = db_path.exists() and db_path.stat().st_size > 0
        if _is_current(engine, cfg):
            return
        if existed:
            backup_dir = db_path.parent / "backups"
            backup_dir.mkdir(exist_ok=True)
            backup = backup_dir / f"{db_path.stem}-{datetime.now():%Y%m%d-%H%M%S}{db_path.suffix}"
            shutil.copy2(db_path, backup)
            log.info("Backed up database to %s", backup)
        command.upgrade(cfg, "head")
    finally:
        engine.dispose()
