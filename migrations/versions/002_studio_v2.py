"""studio v2 — documents (per doc_type) + studio_messages + projects.current_phase

Revision ID: 002_studio_v2
Revises: 001_initial
Create Date: 2026-05-21

"""
from alembic import op
import sqlalchemy as sa


revision = "002_studio_v2"
down_revision = "001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Add current_phase to projects (SQLite-safe: use batch mode)
    with op.batch_alter_table("projects") as batch_op:
        batch_op.add_column(
            sa.Column("current_phase", sa.String(length=50), nullable=False,
                      server_default="analysis"),
        )

    op.create_table(
        "documents",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("tenant_id", sa.String(length=36), sa.ForeignKey("tenants.id"), nullable=True),
        sa.Column("project_id", sa.String(length=36), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("doc_type", sa.String(length=50), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("agent_persona", sa.String(length=50), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=50), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("project_id", "doc_type", name="uq_documents_project_doctype"),
    )

    op.create_table(
        "studio_messages",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("tenant_id", sa.String(length=36), sa.ForeignKey("tenants.id"), nullable=True),
        sa.Column("project_id", sa.String(length=36), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("role", sa.String(length=20), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("agent_persona", sa.String(length=50), nullable=True),
        sa.Column("active_doc_id", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("studio_messages")
    op.drop_table("documents")
    with op.batch_alter_table("projects") as batch_op:
        batch_op.drop_column("current_phase")
