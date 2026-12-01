"""Scoring and rewards: score_weights, results, reward_rules, reward_proposals

Revision ID: 0006_scoring_rewards
Revises: 0005_participants_assignments
Create Date: 2026-11-24
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import mysql

from alembic import op

revision: str = "0006_scoring_rewards"
down_revision: str | None = "0005_participants_assignments"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE_ARGS = {"mysql_charset": "utf8mb4", "mysql_collate": "utf8mb4_unicode_ci"}

# Same list and order as templates.review_type (0004) and assignments.review_type (0005).
REVIEW_TYPES = ("self", "manager", "peer", "upward")
SCORE_GROUPS = ("without_reports", "managers")
PROPOSAL_STATUSES = ("proposed", "approved", "rejected")


def _timestamp(name: str, nullable: bool = False) -> sa.Column:
    return sa.Column(
        name,
        sa.DateTime().with_variant(mysql.DATETIME(fsp=3), "mysql"),
        nullable=nullable,
        server_default=None if nullable else sa.text("CURRENT_TIMESTAMP(3)"),
    )


def _score(name: str, nullable: bool = False) -> sa.Column:
    # A score from 1.00 to 5.00, rounded to 2 decimals (S6).
    return sa.Column(name, sa.Numeric(3, 2), nullable=nullable)


def _percent(name: str) -> sa.Column:
    # A raise or bonus percentage, 0 or more, with 2 decimals (RW1). Percentages only (RW5).
    return sa.Column(name, sa.Numeric(5, 2), nullable=False)


def upgrade() -> None:
    # S7, S8: how much each review type counts in the final score, for each group of a cycle.
    # A cycle with no rows uses the PDF defaults.
    op.create_table(
        "score_weights",
        sa.Column("cycle_id", sa.Integer(), nullable=False),
        sa.Column("score_group", sa.Enum(*SCORE_GROUPS, name="score_group"), nullable=False),
        sa.Column("review_type", sa.Enum(*REVIEW_TYPES, name="review_type"), nullable=False),
        sa.Column("weight", sa.SmallInteger(), nullable=False),
        sa.PrimaryKeyConstraint("cycle_id", "score_group", "review_type"),
        # Deleting a draft cycle deletes its weights (CYC-8).
        sa.ForeignKeyConstraint(
            ["cycle_id"],
            ["cycles.id"],
            name="score_weights_cycle_id_fkey",
            ondelete="CASCADE",
            onupdate="CASCADE",
        ),
        sa.CheckConstraint("weight >= 0 AND weight <= 100", name="score_weights_weight_check"),
        **TABLE_ARGS,
    )

    # SCR-3: one person's result in one cycle. calculated_score is what the scoring wrote.
    # adjusted_score is HR's change (S10). The final score is the adjusted one when there is one.
    op.create_table(
        "results",
        sa.Column("cycle_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("score_group", sa.Enum(*SCORE_GROUPS, name="score_group"), nullable=False),
        _score("calculated_score"),
        sa.Column("review_types_included", sa.SmallInteger(), nullable=False),
        _score("adjusted_score", nullable=True),
        sa.Column("adjustment_reason", sa.String(500), nullable=True),
        sa.Column("adjusted_by", sa.Integer(), nullable=True),
        _timestamp("adjusted_at", nullable=True),
        _timestamp("calculated_at"),
        sa.PrimaryKeyConstraint("cycle_id", "user_id"),
        sa.ForeignKeyConstraint(
            ["cycle_id", "user_id"],
            ["cycle_participants.cycle_id", "cycle_participants.user_id"],
            name="results_participant_fkey",
            ondelete="CASCADE",
            onupdate="CASCADE",
        ),
        # RESTRICT for both actions: MySQL refuses a CHECK on a column whose foreign key has a
        # referential action, and results_adjustment_check reads adjusted_by. Same below.
        sa.ForeignKeyConstraint(
            ["adjusted_by"],
            ["users.id"],
            name="results_adjusted_by_fkey",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.CheckConstraint("calculated_score >= 1 AND calculated_score <= 5", name="results_calculated_score_check"),
        sa.CheckConstraint(
            "adjusted_score IS NULL OR (adjusted_score >= 1 AND adjusted_score <= 5)",
            name="results_adjusted_score_check",
        ),
        sa.CheckConstraint(
            "review_types_included >= 1 AND review_types_included <= 4", name="results_types_included_check"
        ),
        # An adjustment is all or nothing: score, reason, who and when together.
        sa.CheckConstraint(
            "(adjusted_score IS NULL AND adjustment_reason IS NULL AND adjusted_by IS NULL AND adjusted_at IS NULL)"
            " OR (adjusted_score IS NOT NULL AND adjustment_reason IS NOT NULL"
            " AND adjusted_by IS NOT NULL AND adjusted_at IS NOT NULL)",
            name="results_adjustment_check",
        ),
        **TABLE_ARGS,
    )
    op.create_index("results_adjusted_by_idx", "results", ["adjusted_by"])

    # RW1: the reward bands of a cycle. The minimum is included, the maximum is not, except that
    # a band ending at 5.00 includes 5.00. Gaps and overlaps are allowed while editing; a cycle
    # can be finalized only without them (RW2).
    op.create_table(
        "reward_rules",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("cycle_id", sa.Integer(), nullable=False),
        _score("min_score"),
        _score("max_score"),
        _percent("raise_pct"),
        _percent("bonus_pct"),
        _timestamp("created_at"),
        _timestamp("updated_at"),
        # Deleting a draft cycle deletes its bands (CYC-8).
        sa.ForeignKeyConstraint(
            ["cycle_id"],
            ["cycles.id"],
            name="reward_rules_cycle_id_fkey",
            ondelete="CASCADE",
            onupdate="CASCADE",
        ),
        sa.CheckConstraint(
            "min_score >= 1 AND max_score <= 5 AND min_score < max_score", name="reward_rules_range_check"
        ),
        sa.CheckConstraint("raise_pct >= 0 AND bonus_pct >= 0", name="reward_rules_percent_check"),
        **TABLE_ARGS,
    )
    op.create_index("reward_rules_cycle_id_idx", "reward_rules", ["cycle_id", "min_score"])

    # RW4: one proposal per person per cycle, made when the cycle is finalized.
    # band_* keep the band's values; raise_pct and bonus_pct are the current ones (RWD-7).
    op.create_table(
        "reward_proposals",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("cycle_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("reward_rule_id", sa.Integer(), nullable=False),
        _score("score"),
        _percent("band_raise_pct"),
        _percent("band_bonus_pct"),
        _percent("raise_pct"),
        _percent("bonus_pct"),
        sa.Column(
            "status",
            sa.Enum(*PROPOSAL_STATUSES, name="proposal_status"),
            nullable=False,
            server_default="proposed",
        ),
        sa.Column("decided_by", sa.Integer(), nullable=True),
        _timestamp("decided_at", nullable=True),
        # The reason of the last adjustment or reversal (RW6, RW8).
        sa.Column("reason", sa.String(500), nullable=True),
        sa.Column("adjusted_by", sa.Integer(), nullable=True),
        _timestamp("adjusted_at", nullable=True),
        _timestamp("created_at"),
        _timestamp("updated_at"),
        sa.UniqueConstraint("cycle_id", "user_id", name="reward_proposals_cycle_id_user_id_key"),
        sa.ForeignKeyConstraint(
            ["cycle_id", "user_id"],
            ["results.cycle_id", "results.user_id"],
            name="reward_proposals_result_fkey",
            ondelete="RESTRICT",
            onupdate="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["reward_rule_id"],
            ["reward_rules.id"],
            name="reward_proposals_reward_rule_id_fkey",
            ondelete="RESTRICT",
            onupdate="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["decided_by"],
            ["users.id"],
            name="reward_proposals_decided_by_fkey",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["adjusted_by"],
            ["users.id"],
            name="reward_proposals_adjusted_by_fkey",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.CheckConstraint(
            "raise_pct >= 0 AND bonus_pct >= 0 AND band_raise_pct >= 0 AND band_bonus_pct >= 0",
            name="reward_proposals_percent_check",
        ),
        sa.CheckConstraint("score >= 1 AND score <= 5", name="reward_proposals_score_check"),
        # RW7: a decided proposal records who decided and when. A proposed one has neither.
        sa.CheckConstraint(
            "(status = 'proposed' AND decided_by IS NULL AND decided_at IS NULL)"
            " OR (status <> 'proposed' AND decided_by IS NOT NULL AND decided_at IS NOT NULL)",
            name="reward_proposals_decision_check",
        ),
        **TABLE_ARGS,
    )
    op.create_index("reward_proposals_reward_rule_id_idx", "reward_proposals", ["reward_rule_id"])
    op.create_index("reward_proposals_decided_by_idx", "reward_proposals", ["decided_by"])
    op.create_index("reward_proposals_adjusted_by_idx", "reward_proposals", ["adjusted_by"])
    op.create_index("reward_proposals_status_idx", "reward_proposals", ["cycle_id", "status"])


def downgrade() -> None:
    op.drop_table("reward_proposals")
    op.drop_table("reward_rules")
    op.drop_table("results")
    op.drop_table("score_weights")
