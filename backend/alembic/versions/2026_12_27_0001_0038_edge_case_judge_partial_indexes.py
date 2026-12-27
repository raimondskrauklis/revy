# backend/alembic/versions/2026_12_27_0001_0038_edge_case_judge_partial_indexes.py
"""Partial indexes for flagged edge-case judge candidate lookups."""
from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "2026_12_27_0001_0038_edge_case_judge_partial_indexes"
down_revision = "2026_12_27_0000_0037_edge_case_judge_flag"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_github_findings_potential_edge_case",
        "github_findings",
        ["potential_edge_case"],
        unique=False,
        postgresql_where=sa.text("potential_edge_case IS TRUE"),
    )
    op.create_index(
        "ix_github_finding_groups_potential_edge_case",
        "github_finding_groups",
        ["potential_edge_case"],
        unique=False,
        postgresql_where=sa.text("potential_edge_case IS TRUE"),
    )


def downgrade() -> None:
    op.drop_index("ix_github_finding_groups_potential_edge_case", table_name="github_finding_groups")
    op.drop_index("ix_github_findings_potential_edge_case", table_name="github_findings")
