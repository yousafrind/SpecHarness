"""entities + entity_traces — fine-grained content graph

Revision ID: 004_entities
Revises: 003_open_questions
Create Date: 2026-05-22
"""
from alembic import op
import sqlalchemy as sa


revision = "004_entities"
down_revision = "003_open_questions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Add content_hash so we can diff-gate the LLM extraction
    with op.batch_alter_table("documents") as batch_op:
        batch_op.add_column(
            sa.Column(
                "content_hash", sa.String(length=64),
                nullable=False, server_default="",
            ),
        )
        batch_op.add_column(
            sa.Column(
                "entities_extracted_at", sa.DateTime(), nullable=True,
            ),
        )

    op.create_table(
        "entities",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("tenant_id", sa.String(length=36), sa.ForeignKey("tenants.id"), nullable=True),
        sa.Column("project_id", sa.String(length=36), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("document_id", sa.String(length=36), sa.ForeignKey("documents.id"), nullable=False),
        sa.Column("doc_type", sa.String(length=50), nullable=False),
        sa.Column("stable_id", sa.String(length=100), nullable=False),
        sa.Column("kind", sa.String(length=50), nullable=False),
        sa.Column("label", sa.String(length=500), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),  # active|stale
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("project_id", "stable_id", name="uq_entities_project_stable"),
    )

    op.create_table(
        "entity_traces",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("tenant_id", sa.String(length=36), sa.ForeignKey("tenants.id"), nullable=True),
        sa.Column("project_id", sa.String(length=36), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("source_entity_id", sa.String(length=36), sa.ForeignKey("entities.id"), nullable=False),
        sa.Column("target_entity_id", sa.String(length=36), sa.ForeignKey("entities.id"), nullable=False),
        sa.Column("kind", sa.String(length=50), nullable=False),
        sa.Column("source", sa.String(length=20), nullable=False),  # llm|id_match
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("source_entity_id", "target_entity_id", "kind",
                            name="uq_entity_traces_triple"),
    )

    op.create_index("ix_entities_doc", "entities", ["document_id"])
    op.create_index("ix_entities_kind", "entities", ["kind"])
    op.create_index("ix_traces_source", "entity_traces", ["source_entity_id"])
    op.create_index("ix_traces_target", "entity_traces", ["target_entity_id"])


def downgrade() -> None:
    op.drop_index("ix_traces_target", table_name="entity_traces")
    op.drop_index("ix_traces_source", table_name="entity_traces")
    op.drop_index("ix_entities_kind", table_name="entities")
    op.drop_index("ix_entities_doc", table_name="entities")
    op.drop_table("entity_traces")
    op.drop_table("entities")
    with op.batch_alter_table("documents") as batch_op:
        batch_op.drop_column("entities_extracted_at")
        batch_op.drop_column("content_hash")
