"""Reward raises and bonuses are whole shekel amounts, with separate manager and employee amounts per band

Revision ID: 0007_reward_amounts
Revises: 0006_scoring_rewards
Create Date: 2026-12-08
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0007_reward_amounts"
down_revision: str | None = "0006_scoring_rewards"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PERCENT = sa.Numeric(5, 2)

# table -> (percentage column, amount column) pairs. A band's old values become its employee amounts.
RENAMED = {
    "reward_rules": [("raise_pct", "employee_raise_amount"), ("bonus_pct", "employee_bonus_amount")],
    "reward_proposals": [
        ("raise_pct", "raise_amount"),
        ("bonus_pct", "bonus_amount"),
        ("band_raise_pct", "band_raise_amount"),
        ("band_bonus_pct", "band_bonus_amount"),
    ],
}
# New band columns, filled from the employee amounts.
MANAGER = [("manager_raise_amount", "employee_raise_amount"), ("manager_bonus_amount", "employee_bonus_amount")]


def _check(columns: list[str]) -> str:
    return " AND ".join(f"{name} >= 0" for name in columns)


def _rename(table: str, pairs: list[tuple[str, str]], to_amounts: bool) -> None:
    for pct, amount in pairs:
        # MySQL rounds 2.50 to 3 when the column becomes an integer.
        op.alter_column(
            table,
            pct if to_amounts else amount,
            new_column_name=amount if to_amounts else pct,
            existing_type=PERCENT if to_amounts else sa.Integer(),
            type_=sa.Integer() if to_amounts else PERCENT,
            existing_nullable=False,
        )


def upgrade() -> None:
    # Team decision (2026-12-08): a raise or bonus is a whole shekel amount, like 700,
    # and managers and employees in the same band get different amounts.
    for table, pairs in RENAMED.items():
        op.drop_constraint(f"{table}_percent_check", table, type_="check")
        _rename(table, pairs, to_amounts=True)

    for column, _ in MANAGER:
        op.add_column("reward_rules", sa.Column(column, sa.Integer(), nullable=False, server_default="0"))
    op.execute("UPDATE reward_rules SET " + ", ".join(f"{column} = {source}" for column, source in MANAGER))
    for column, _ in MANAGER:
        op.alter_column(
            "reward_rules", column, existing_type=sa.Integer(), server_default=None, existing_nullable=False
        )

    band_columns = [column for column, _ in MANAGER] + [amount for _, amount in RENAMED["reward_rules"]]
    op.create_check_constraint("reward_rules_amount_check", "reward_rules", _check(band_columns))
    proposal_columns = [amount for _, amount in RENAMED["reward_proposals"]]
    op.create_check_constraint("reward_proposals_amount_check", "reward_proposals", _check(proposal_columns))


def downgrade() -> None:
    # The manager amounts are lost. Fails while any amount is above 999: the old columns cannot hold it.
    for table, pairs in RENAMED.items():
        op.drop_constraint(f"{table}_amount_check", table, type_="check")
    for column, _ in MANAGER:
        op.drop_column("reward_rules", column)
    for table, pairs in RENAMED.items():
        _rename(table, pairs, to_amounts=False)
        op.create_check_constraint(f"{table}_percent_check", table, _check([pct for pct, _ in pairs]))
