"""Repositories for Studio's Document and StudioMessage tables."""

from __future__ import annotations

from datetime import datetime
from typing import Optional, Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import Document, Entity, EntityTrace, OpenQuestion, StudioMessage


# Doc statuses (must align with reference frontend)
DOC_STATUS_DRAFT = "draft"
DOC_STATUS_GENERATING = "generating"
DOC_STATUS_COMPLETE = "complete"
DOC_STATUS_ERROR = "error"
DOC_STATUS_NEEDS_REVISION = "needs_revision"


class DocumentRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def get_by_type(
        self, project_id: str, doc_type: str,
    ) -> Optional[Document]:
        result = await self.db.execute(
            select(Document).where(
                Document.project_id == project_id,
                Document.doc_type == doc_type,
            )
        )
        return result.scalar_one_or_none()

    async def get(self, doc_id: str) -> Optional[Document]:
        result = await self.db.execute(select(Document).where(Document.id == doc_id))
        return result.scalar_one_or_none()

    async def list_for_project(self, project_id: str) -> Sequence[Document]:
        result = await self.db.execute(
            select(Document).where(Document.project_id == project_id)
            .order_by(Document.created_at)
        )
        return result.scalars().all()

    async def create_or_get(
        self,
        project_id: str,
        doc_type: str,
        title: str,
        agent_persona: str = "",
        tenant_id: Optional[str] = None,
    ) -> Document:
        existing = await self.get_by_type(project_id, doc_type)
        if existing:
            return existing
        doc = Document(
            tenant_id=tenant_id,
            project_id=project_id,
            doc_type=doc_type,
            title=title,
            content="",
            agent_persona=agent_persona,
            version=1,
            status=DOC_STATUS_DRAFT,
        )
        self.db.add(doc)
        await self.db.commit()
        await self.db.refresh(doc)
        return doc

    async def set_status(self, doc_id: str, status: str) -> Optional[Document]:
        doc = await self.get(doc_id)
        if doc is None:
            return None
        doc.status = status
        await self.db.commit()
        await self.db.refresh(doc)
        return doc

    async def set_content(
        self, doc_id: str, content: str, status: str = DOC_STATUS_COMPLETE,
    ) -> Optional[Document]:
        doc = await self.get(doc_id)
        if doc is None:
            return None
        doc.content = content
        doc.version += 1
        doc.status = status
        await self.db.commit()
        await self.db.refresh(doc)
        return doc

    async def mark_downstream_needs_revision(
        self,
        project_id: str,
        edited_doc_type: str,
        upstream_deps: dict[str, list[str]],
    ) -> list[Document]:
        """Mark every existing document whose doc_type lists *edited_doc_type*
        in its upstream chain (transitively) as needs_revision."""
        # Walk forward through the deps graph
        affected_types: set[str] = set()
        # reverse map: doc_type -> set of dtypes that depend on it directly
        reverse: dict[str, set[str]] = {}
        for downstream, ups in upstream_deps.items():
            for u in ups:
                reverse.setdefault(u, set()).add(downstream)
        stack = list(reverse.get(edited_doc_type, set()))
        while stack:
            t = stack.pop()
            if t in affected_types:
                continue
            affected_types.add(t)
            stack.extend(reverse.get(t, set()))

        # Apply to existing docs
        updated: list[Document] = []
        for dt in affected_types:
            doc = await self.get_by_type(project_id, dt)
            if doc is not None and doc.status == DOC_STATUS_COMPLETE:
                doc.status = DOC_STATUS_NEEDS_REVISION
                updated.append(doc)
        if updated:
            await self.db.commit()
            for d in updated:
                await self.db.refresh(d)
        return updated


class StudioMessageRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def add(
        self,
        project_id: str,
        role: str,
        content: str,
        agent_persona: Optional[str] = None,
        active_doc_id: Optional[str] = None,
        tenant_id: Optional[str] = None,
    ) -> StudioMessage:
        msg = StudioMessage(
            tenant_id=tenant_id,
            project_id=project_id,
            role=role,
            content=content,
            agent_persona=agent_persona,
            active_doc_id=active_doc_id,
        )
        self.db.add(msg)
        await self.db.commit()
        await self.db.refresh(msg)
        return msg

    async def list_for_project(self, project_id: str) -> Sequence[StudioMessage]:
        result = await self.db.execute(
            select(StudioMessage).where(StudioMessage.project_id == project_id)
            .order_by(StudioMessage.created_at)
        )
        return result.scalars().all()


# ---------- Open questions ----------

OQ_STATUS_OPEN = "open"
OQ_STATUS_ANSWERED = "answered"
OQ_STATUS_STALE = "stale"


class OpenQuestionRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def add(
        self,
        project_id: str,
        document_id: str,
        doc_type: str,
        text: str,
        doc_version_seen: int,
        tenant_id: Optional[str] = None,
    ) -> OpenQuestion:
        q = OpenQuestion(
            tenant_id=tenant_id,
            project_id=project_id,
            document_id=document_id,
            doc_type=doc_type,
            text=text,
            status=OQ_STATUS_OPEN,
            doc_version_seen=doc_version_seen,
        )
        self.db.add(q)
        await self.db.commit()
        await self.db.refresh(q)
        return q

    async def get(self, qid: str) -> Optional[OpenQuestion]:
        result = await self.db.execute(select(OpenQuestion).where(OpenQuestion.id == qid))
        return result.scalar_one_or_none()

    async def list_open_for_project(self, project_id: str) -> Sequence[OpenQuestion]:
        result = await self.db.execute(
            select(OpenQuestion)
            .where(OpenQuestion.project_id == project_id,
                   OpenQuestion.status == OQ_STATUS_OPEN)
            .order_by(OpenQuestion.created_at)
        )
        return result.scalars().all()

    async def list_for_document(self, document_id: str) -> Sequence[OpenQuestion]:
        result = await self.db.execute(
            select(OpenQuestion)
            .where(OpenQuestion.document_id == document_id)
            .order_by(OpenQuestion.created_at)
        )
        return result.scalars().all()

    async def open_counts_by_doc(self, project_id: str) -> dict[str, int]:
        from sqlalchemy import func
        result = await self.db.execute(
            select(OpenQuestion.document_id, func.count(OpenQuestion.id))
            .where(OpenQuestion.project_id == project_id,
                   OpenQuestion.status == OQ_STATUS_OPEN)
            .group_by(OpenQuestion.document_id)
        )
        return dict(result.all())

    async def mark_stale_for_document(self, document_id: str) -> int:
        """Mark all current open questions for this doc as stale.
        Used before re-extracting after a save/regen so the count
        reflects only the current doc state."""
        from sqlalchemy import update
        result = await self.db.execute(
            update(OpenQuestion)
            .where(OpenQuestion.document_id == document_id,
                   OpenQuestion.status == OQ_STATUS_OPEN)
            .values(status=OQ_STATUS_STALE)
        )
        await self.db.commit()
        return result.rowcount or 0

    async def mark_answered(
        self, qid: str, answer: Optional[str] = None,
    ) -> Optional[OpenQuestion]:
        q = await self.get(qid)
        if q is None:
            return None
        q.status = OQ_STATUS_ANSWERED
        q.answer = answer
        q.answered_at = datetime.utcnow()
        await self.db.commit()
        await self.db.refresh(q)
        return q


# ---------- Entity + EntityTrace ----------

ENTITY_STATUS_ACTIVE = "active"
ENTITY_STATUS_STALE = "stale"


class EntityRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def get_by_stable(self, project_id: str, stable_id: str) -> Optional[Entity]:
        result = await self.db.execute(
            select(Entity).where(
                Entity.project_id == project_id,
                Entity.stable_id == stable_id,
            )
        )
        return result.scalar_one_or_none()

    async def get(self, entity_id: str) -> Optional[Entity]:
        result = await self.db.execute(select(Entity).where(Entity.id == entity_id))
        return result.scalar_one_or_none()

    async def upsert(
        self,
        project_id: str,
        document_id: str,
        doc_type: str,
        stable_id: str,
        kind: str,
        label: str,
        description: str,
        tenant_id: Optional[str] = None,
    ) -> Entity:
        existing = await self.get_by_stable(project_id, stable_id)
        if existing is not None:
            existing.document_id = document_id
            existing.doc_type = doc_type
            existing.kind = kind
            existing.label = label
            existing.description = description
            existing.status = ENTITY_STATUS_ACTIVE
            await self.db.commit()
            await self.db.refresh(existing)
            return existing
        e = Entity(
            tenant_id=tenant_id,
            project_id=project_id,
            document_id=document_id,
            doc_type=doc_type,
            stable_id=stable_id,
            kind=kind,
            label=label,
            description=description,
            status=ENTITY_STATUS_ACTIVE,
        )
        self.db.add(e)
        await self.db.commit()
        await self.db.refresh(e)
        return e

    async def mark_stale_for_doc_except(
        self, document_id: str, keep_stable_ids: set[str],
    ) -> int:
        """Mark all entities owned by *document_id* whose stable_id is NOT in
        *keep_stable_ids* as 'stale'. Used after re-extraction so removed
        entities flip status but their DB ids remain (preserving trace history)."""
        from sqlalchemy import update
        # Two-step because SQLite + AsyncSession + NOT IN can be brittle
        result = await self.db.execute(
            select(Entity).where(
                Entity.document_id == document_id,
                Entity.status == ENTITY_STATUS_ACTIVE,
            )
        )
        rows = result.scalars().all()
        n = 0
        for row in rows:
            if row.stable_id not in keep_stable_ids:
                row.status = ENTITY_STATUS_STALE
                n += 1
        if n:
            await self.db.commit()
        return n

    async def list_for_project(
        self, project_id: str, include_stale: bool = False,
    ) -> Sequence[Entity]:
        stmt = select(Entity).where(Entity.project_id == project_id)
        if not include_stale:
            stmt = stmt.where(Entity.status == ENTITY_STATUS_ACTIVE)
        stmt = stmt.order_by(Entity.doc_type, Entity.stable_id)
        result = await self.db.execute(stmt)
        return result.scalars().all()

    async def list_for_doc(self, document_id: str) -> Sequence[Entity]:
        result = await self.db.execute(
            select(Entity).where(Entity.document_id == document_id)
            .order_by(Entity.stable_id)
        )
        return result.scalars().all()


class EntityTraceRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def upsert(
        self,
        project_id: str,
        source_entity_id: str,
        target_entity_id: str,
        kind: str,
        source: str = "llm",
        tenant_id: Optional[str] = None,
    ) -> EntityTrace:
        # find existing
        result = await self.db.execute(
            select(EntityTrace).where(
                EntityTrace.source_entity_id == source_entity_id,
                EntityTrace.target_entity_id == target_entity_id,
                EntityTrace.kind == kind,
            )
        )
        ex = result.scalar_one_or_none()
        if ex is not None:
            return ex
        t = EntityTrace(
            tenant_id=tenant_id,
            project_id=project_id,
            source_entity_id=source_entity_id,
            target_entity_id=target_entity_id,
            kind=kind,
            source=source,
        )
        self.db.add(t)
        await self.db.commit()
        await self.db.refresh(t)
        return t

    async def list_for_project(self, project_id: str) -> Sequence[EntityTrace]:
        result = await self.db.execute(
            select(EntityTrace).where(EntityTrace.project_id == project_id)
        )
        return result.scalars().all()

    async def clear_outgoing(self, source_entity_id: str) -> int:
        """Remove all traces with this source. Used before re-emitting."""
        from sqlalchemy import delete
        await self.db.execute(
            delete(EntityTrace).where(EntityTrace.source_entity_id == source_entity_id)
        )
        await self.db.commit()
        return 0
