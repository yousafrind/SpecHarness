"""open_questions table — per-document unresolved items extracted by LLM

Revision ID: 003_open_questions
Revises: 002_studio_v2
Create Date: 2026-05-22
"""
from alembic import op
import sqlalchemy as sa


revision = "003_open_questions"
down_revision = "002_studio_v2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "open_questions",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("tenant_id", sa.String(length=36), sa.ForeignKey("tenants.id"), nullable=True),
        sa.Column("project_id", sa.String(length=36), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("document_id", sa.String(length=36), sa.ForeignKey("documents.id"), nullable=False),
        sa.Column("doc_type", sa.String(length=50), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),  # open|answered|stale
        sa.Column("answer", sa.Text(), nullable=True),
        sa.Column("doc_version_seen", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("answered_at", sa.DateTime(), nullable=True),
    )
    op.create_index(
        "ix_open_questions_doc_status",
        "open_questions", ["document_id", "status"],
    )


def downgrade() -> None:
    op.drop_index("ix_open_questions_doc_status", table_name="open_questions")
    op.drop_table("open_questions")
