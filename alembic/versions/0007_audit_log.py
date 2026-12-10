"""Audit log: audit_log, audit_log_hidden_from, and their append-only triggers

Revision ID: 0007_audit_log
Revises: 0005_participants_assignments
Create Date: 2026-12-09

The order with 0006_scoring_rewards (Anas's branch): this file is numbered 0007 because
it goes after 0006. Until that branch merges, it follows 0005, so this branch upgrades
on its own. Whoever merges second sets down_revision to "0006_scoring_rewards".
Otherwise `alembic upgrade head` stops with two heads.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import mysql

from alembic import op

revision: str = "0007_audit_log"
down_revision: str | None = "0005_participants_assignments"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE_ARGS = {"mysql_charset": "utf8mb4", "mysql_collate": "utf8mb4_unicode_ci"}

# MySQL error 1419: "You do not have the SUPER privilege and binary logging is enabled".
MYSQL_TRIGGER_NEEDS_SUPER = 1419

# L1: rows are only added. Each trigger refuses one kind of change on one table.
TRIGGERS = {
    "audit_log_no_update": ("UPDATE", "audit_log"),
    "audit_log_no_delete": ("DELETE", "audit_log"),
    "audit_log_hidden_from_no_update": ("UPDATE", "audit_log_hidden_from"),
    "audit_log_hidden_from_no_delete": ("DELETE", "audit_log_hidden_from"),
}

FIX_1419 = """
MySQL refused to create the audit log triggers (error 1419).

Binary logging is on, and the database user of the migration does not have the SUPER
privilege. MySQL 8 turns binary logging on by default. The tables were removed again, so
the migration can be run again after one of these fixes:

  1. On a development machine, as the MySQL root user, run once:
         SET PERSIST log_bin_trust_function_creators = 1;
     PERSIST keeps the setting after a restart.

  2. Run the migrations as a separate migration user that has the SUPER privilege, and
     keep the application's own user without it. This is the setup for production.
"""


def _timestamp(name: str) -> sa.Column:
    return sa.Column(
        name,
        sa.DateTime().with_variant(mysql.DATETIME(fsp=3), "mysql"),
        nullable=False,
        server_default=sa.text("CURRENT_TIMESTAMP(3)"),
    )


def _create_tables() -> None:
    # L2: one row per change. Only the changed fields go into old_values and new_values.
    op.create_table(
        "audit_log",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        _timestamp("created_at"),
        sa.Column("actor_id", sa.Integer(), nullable=False),
        sa.Column("table_name", sa.String(64), nullable=False),
        sa.Column("record_key", sa.String(64), nullable=False),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("old_values", sa.JSON(), nullable=True),
        sa.Column("new_values", sa.JSON(), nullable=True),
        sa.Column("change_id", sa.CHAR(32), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        # RESTRICT for both actions. InnoDB does not fire triggers for a cascade, so a
        # CASCADE here would change audit rows behind the triggers' back. Users are
        # never deleted (U2), and ids never change.
        sa.ForeignKeyConstraint(
            ["actor_id"],
            ["users.id"],
            name="audit_log_actor_id_fkey",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        **TABLE_ARGS,
    )
    op.create_index(
        "audit_log_record_idx", "audit_log", ["table_name", "record_key", "id"]
    )
    op.create_index("audit_log_actor_id_idx", "audit_log", ["actor_id", "id"])
    op.create_index("audit_log_created_at_idx", "audit_log", ["created_at", "id"])
    op.create_index("audit_log_change_id_idx", "audit_log", ["change_id"])

    # V4, V6: a row that names who reviews someone is hidden from that someone.
    op.create_table(
        "audit_log_hidden_from",
        sa.Column("audit_log_id", sa.BigInteger(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("audit_log_id", "user_id"),
        sa.ForeignKeyConstraint(
            ["audit_log_id"],
            ["audit_log.id"],
            name="audit_log_hidden_from_audit_log_id_fkey",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="audit_log_hidden_from_user_id_fkey",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        **TABLE_ARGS,
    )
    op.create_index(
        "audit_log_hidden_from_user_id_idx", "audit_log_hidden_from", ["user_id"]
    )


def _drop_tables() -> None:
    op.drop_table("audit_log_hidden_from")
    op.drop_table("audit_log")


def _create_triggers() -> None:
    # SIGNAL with SQLSTATE 45000 fails the statement with MySQL error 1644. The
    # application never runs UPDATE or DELETE on these tables, so the triggers only stop
    # bugs, scripts and people with direct database access. TRUNCATE and DROP do not
    # fire triggers. Only database rights can stop those (see the plan, decision D1).
    for name, (event, table) in TRIGGERS.items():
        op.execute(
            f"CREATE TRIGGER {name} BEFORE {event} ON {table} FOR EACH ROW "
            f"SIGNAL SQLSTATE '45000' "
            f"SET MESSAGE_TEXT = '{table} is append-only: "
            f"rows cannot be changed or removed.'"
        )


def upgrade() -> None:
    _create_tables()
    try:
        _create_triggers()
    except sa.exc.OperationalError as exc:
        code = exc.orig.args[0] if exc.orig is not None and exc.orig.args else None
        if code != MYSQL_TRIGGER_NEEDS_SUPER:
            raise
        # MySQL does not roll back DDL. Remove what was made, so a rerun starts clean.
        for name in TRIGGERS:
            op.execute(f"DROP TRIGGER IF EXISTS {name}")
        _drop_tables()
        raise RuntimeError(FIX_1419) from None


def downgrade() -> None:
    for name in TRIGGERS:
        op.execute(f"DROP TRIGGER IF EXISTS {name}")
    _drop_tables()
