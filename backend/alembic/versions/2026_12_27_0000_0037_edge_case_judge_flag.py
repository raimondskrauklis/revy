# backend/alembic/versions/2026_12_27_0000_0037_edge_case_judge_flag.py
"""github_findings / github_finding_groups potential_edge_case + retrieval_context."""
from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "2026_12_27_0000_0037_edge_case_judge_flag"
down_revision = "2026_09_21_0900_0036_workspace_credit_limits"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "github_findings",
        sa.Column(
            "potential_edge_case",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.add_column(
        "github_finding_groups",
        sa.Column(
            "potential_edge_case",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.add_column(
        "github_findings",
        sa.Column("retrieval_context", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("github_findings", "retrieval_context")
    op.drop_column("github_finding_groups", "potential_edge_case")
    op.drop_column("github_findings", "potential_edge_case")
