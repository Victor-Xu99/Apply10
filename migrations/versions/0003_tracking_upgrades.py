"""Stage history, follow-ups, interview times, company notes, app state and dropped-listing stats.

Revision ID: 0003
Revises: 0002
"""
from datetime import date

from alembic import op
import sqlalchemy as sa

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("applications") as batch:
        batch.add_column(sa.Column("interview_at", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("last_follow_up", sa.Date(), nullable=True))
        batch.add_column(sa.Column("priority_at_apply", sa.Float(), nullable=True))
    with op.batch_alter_table("refresh_runs") as batch:
        batch.add_column(sa.Column("dropped", sa.JSON(), nullable=True))

    op.create_table(
        "stage_events",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("job_id", sa.Integer(), nullable=False),
        sa.Column("stage", sa.String(length=20), nullable=False),
        sa.Column("happened_on", sa.Date(), nullable=False),
        sa.ForeignKeyConstraint(["job_id"], ["applications.job_id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_stage_events_job_id", "stage_events", ["job_id"])
    op.create_table(
        "company_notes",
        sa.Column("company_key", sa.String(length=200), nullable=False),
        sa.Column("company", sa.String(length=200), nullable=False),
        sa.Column("notes", sa.Text(), nullable=False),
        sa.Column("contacts", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("company_key"),
    )
    op.create_table(
        "app_state",
        sa.Column("key", sa.String(length=60), nullable=False),
        sa.Column("value", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("key"),
    )

    # Give existing applications a history: Applied on its date, and the current stage dated today,
    # since the day it changed wasn't recorded. Also keep today's score as the score when applied.
    conn = op.get_bind()
    events = sa.table("stage_events", sa.column("job_id", sa.Integer), sa.column("stage", sa.String),
                      sa.column("happened_on", sa.Date))
    rows = conn.execute(sa.text(
        "SELECT a.job_id, a.date_applied, a.stage, j.priority FROM applications a JOIN jobs j ON j.id = a.job_id "
        "WHERE a.applied = 1"
    )).all()
    for job_id, applied_on, stage, priority in rows:
        applied_on = date.fromisoformat(str(applied_on)) if applied_on else date.today()
        backfill = [{"job_id": job_id, "stage": "applied", "happened_on": applied_on}]
        if stage and stage != "applied":
            backfill.append({"job_id": job_id, "stage": stage, "happened_on": date.today()})
        op.bulk_insert(events, backfill)
        conn.execute(sa.text("UPDATE applications SET priority_at_apply = :p WHERE job_id = :j"),
                     {"p": priority, "j": job_id})


def downgrade() -> None:
    op.drop_table("app_state")
    op.drop_table("company_notes")
    op.drop_index("ix_stage_events_job_id", table_name="stage_events")
    op.drop_table("stage_events")
    with op.batch_alter_table("refresh_runs") as batch:
        batch.drop_column("dropped")
    with op.batch_alter_table("applications") as batch:
        batch.drop_column("priority_at_apply")
        batch.drop_column("last_follow_up")
        batch.drop_column("interview_at")
