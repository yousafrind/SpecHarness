from __future__ import annotations

from typing import Optional, Sequence

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .models import (
    ConversationTurn,
    Decision,
    ImplementationRun,
    Project,
    SkillSession,
    StoryPhaseLog,
    StoryRun,
    Tenant,
)


class TenantRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def get_or_create_local(self) -> Tenant:
        result = await self.db.execute(select(Tenant).where(Tenant.name == "local"))
        tenant = result.scalar_one_or_none()
        if tenant is None:
            tenant = Tenant(name="local")
            self.db.add(tenant)
            await self.db.commit()
            await self.db.refresh(tenant)
        return tenant


class ProjectRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def create(
        self,
        name: str,
        source_path: str,
        output_path: str,
        bmad_install_path: str,
        description: Optional[str] = None,
        default_provider: str = "deepseek",
        tenant_id: Optional[str] = None,
    ) -> Project:
        project = Project(
            tenant_id=tenant_id,
            name=name,
            description=description,
            source_path=source_path,
            output_path=output_path,
            bmad_install_path=bmad_install_path,
            default_provider=default_provider,
        )
        self.db.add(project)
        await self.db.commit()
        await self.db.refresh(project)
        return project

    async def get_by_name(self, name: str) -> Optional[Project]:
        result = await self.db.execute(select(Project).where(Project.name == name))
        return result.scalar_one_or_none()

    async def get_by_id(self, project_id: str) -> Optional[Project]:
        result = await self.db.execute(select(Project).where(Project.id == project_id))
        return result.scalar_one_or_none()

    async def list_all(self) -> Sequence[Project]:
        result = await self.db.execute(select(Project).order_by(Project.created_at))
        return result.scalars().all()


class SkillSessionRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def create(
        self,
        project_id: str,
        skill_id: str,
        skill_name: str,
        provider: str,
        model: str,
        tenant_id: Optional[str] = None,
    ) -> SkillSession:
        session = SkillSession(
            tenant_id=tenant_id,
            project_id=project_id,
            skill_id=skill_id,
            skill_name=skill_name,
            provider=provider,
            model=model,
            status="active",
        )
        self.db.add(session)
        await self.db.commit()
        await self.db.refresh(session)
        return session

    async def get(self, session_id: str) -> Optional[SkillSession]:
        result = await self.db.execute(select(SkillSession).where(SkillSession.id == session_id))
        return result.scalar_one_or_none()

    async def save(self, session: SkillSession) -> SkillSession:
        await self.db.merge(session)
        await self.db.commit()
        return session

    async def set_status(
        self,
        session_id: str,
        status: str,
        suspended_reason: Optional[str] = None,
        pending_question: Optional[str] = None,
    ) -> Optional[SkillSession]:
        session = await self.get(session_id)
        if session is None:
            return None
        session.status = status
        session.suspended_reason = suspended_reason
        session.pending_question = pending_question
        if status == "complete":
            session.completed_at = datetime.utcnow()
        await self.db.commit()
        await self.db.refresh(session)
        return session

    async def mark_complete(self, session_id: str) -> Optional[SkillSession]:
        return await self.set_status(session_id, "complete", None, None)

    async def list_for_project(self, project_id: str) -> Sequence[SkillSession]:
        result = await self.db.execute(
            select(SkillSession)
            .where(SkillSession.project_id == project_id)
            .order_by(SkillSession.updated_at.desc())
        )
        return result.scalars().all()

    async def list_all(self) -> Sequence[SkillSession]:
        result = await self.db.execute(
            select(SkillSession).order_by(SkillSession.updated_at.desc())
        )
        return result.scalars().all()


class ConversationTurnRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def add(
        self,
        session_id: str,
        role: str,
        content: str,
        tenant_id: Optional[str] = None,
    ) -> ConversationTurn:
        turn = ConversationTurn(
            tenant_id=tenant_id,
            session_id=session_id,
            role=role,
            content=content,
        )
        self.db.add(turn)
        await self.db.commit()
        await self.db.refresh(turn)
        return turn

    async def list_for_session(self, session_id: str) -> Sequence[ConversationTurn]:
        result = await self.db.execute(
            select(ConversationTurn)
            .where(ConversationTurn.session_id == session_id)
            .order_by(ConversationTurn.created_at)
        )
        return result.scalars().all()

    async def count_for_session(self, session_id: str) -> int:
        turns = await self.list_for_session(session_id)
        return len(turns)


class ImplementationRunRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def create(
        self,
        project_id: str,
        epic_name: str,
        provider: str,
        model_tier: str = "auto",
        sandbox_path: Optional[str] = None,
        tenant_id: Optional[str] = None,
    ) -> ImplementationRun:
        run = ImplementationRun(
            tenant_id=tenant_id,
            project_id=project_id,
            epic_name=epic_name,
            status="queued",
            provider=provider,
            model_tier=model_tier,
            sandbox_path=sandbox_path,
        )
        self.db.add(run)
        await self.db.commit()
        await self.db.refresh(run)
        return run

    async def get(self, run_id: str) -> Optional[ImplementationRun]:
        result = await self.db.execute(select(ImplementationRun).where(ImplementationRun.id == run_id))
        return result.scalar_one_or_none()

    async def set_status(
        self,
        run_id: str,
        status: str,
        error_message: Optional[str] = None,
    ) -> Optional[ImplementationRun]:
        run = await self.get(run_id)
        if run is None:
            return None
        run.status = status
        if status == "running" and run.started_at is None:
            run.started_at = datetime.utcnow()
        if status in ("complete", "failed"):
            run.completed_at = datetime.utcnow()
        if error_message is not None:
            run.error_message = error_message
        await self.db.commit()
        await self.db.refresh(run)
        return run

    async def increment_counter(
        self, run_id: str, field: str
    ) -> Optional[ImplementationRun]:
        if field not in ("stories_total", "stories_complete", "stories_failed"):
            raise ValueError(field)
        run = await self.get(run_id)
        if run is None:
            return None
        setattr(run, field, getattr(run, field) + 1)
        await self.db.commit()
        await self.db.refresh(run)
        return run

    async def set_totals(self, run_id: str, total: int) -> Optional[ImplementationRun]:
        run = await self.get(run_id)
        if run is None:
            return None
        run.stories_total = total
        await self.db.commit()
        await self.db.refresh(run)
        return run

    async def list_for_project(self, project_id: str) -> Sequence[ImplementationRun]:
        result = await self.db.execute(
            select(ImplementationRun)
            .where(ImplementationRun.project_id == project_id)
            .order_by(ImplementationRun.created_at.desc())
        )
        return result.scalars().all()


class StoryRunRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def create(
        self,
        run_id: str,
        story_file: str,
        story_title: str,
        complexity: str = "medium",
        complexity_score: int = 0,
        tenant_id: Optional[str] = None,
    ) -> StoryRun:
        story_run = StoryRun(
            tenant_id=tenant_id,
            run_id=run_id,
            story_file=story_file,
            story_title=story_title,
            complexity=complexity,
            complexity_score=complexity_score,
            current_phase="create",
            status="queued",
        )
        self.db.add(story_run)
        await self.db.commit()
        await self.db.refresh(story_run)
        return story_run

    async def get(self, story_run_id: str) -> Optional[StoryRun]:
        result = await self.db.execute(select(StoryRun).where(StoryRun.id == story_run_id))
        return result.scalar_one_or_none()

    async def set_phase(self, story_run_id: str, phase: str) -> Optional[StoryRun]:
        sr = await self.get(story_run_id)
        if sr is None:
            return None
        sr.current_phase = phase
        if sr.started_at is None:
            sr.started_at = datetime.utcnow()
        sr.status = "running"
        await self.db.commit()
        await self.db.refresh(sr)
        return sr

    async def set_status(
        self,
        story_run_id: str,
        status: str,
        error_message: Optional[str] = None,
        branch_name: Optional[str] = None,
        commit_hash: Optional[str] = None,
    ) -> Optional[StoryRun]:
        sr = await self.get(story_run_id)
        if sr is None:
            return None
        sr.status = status
        if branch_name is not None:
            sr.branch_name = branch_name
        if commit_hash is not None:
            sr.commit_hash = commit_hash
        if error_message is not None:
            sr.error_message = error_message
        if status in ("complete", "failed"):
            sr.completed_at = datetime.utcnow()
        await self.db.commit()
        await self.db.refresh(sr)
        return sr

    async def increment_review_attempts(self, story_run_id: str) -> Optional[StoryRun]:
        sr = await self.get(story_run_id)
        if sr is None:
            return None
        sr.review_attempts += 1
        await self.db.commit()
        await self.db.refresh(sr)
        return sr

    async def list_for_run(self, run_id: str) -> Sequence[StoryRun]:
        result = await self.db.execute(
            select(StoryRun).where(StoryRun.run_id == run_id).order_by(StoryRun.created_at)
        )
        return result.scalars().all()

    async def list_for_project(
        self, project_id: str, status: Optional[str] = None
    ) -> Sequence[StoryRun]:
        stmt = (
            select(StoryRun)
            .join(ImplementationRun, StoryRun.run_id == ImplementationRun.id)
            .where(ImplementationRun.project_id == project_id)
        )
        if status:
            stmt = stmt.where(StoryRun.status == status)
        stmt = stmt.order_by(StoryRun.created_at.desc())
        result = await self.db.execute(stmt)
        return result.scalars().all()


class StoryPhaseLogRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def add(
        self,
        story_run_id: str,
        phase: str,
        provider: str,
        model: str,
        output_summary: str,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        status: str = "complete",
        duration_ms: int = 0,
        tenant_id: Optional[str] = None,
    ) -> StoryPhaseLog:
        log = StoryPhaseLog(
            tenant_id=tenant_id,
            story_run_id=story_run_id,
            phase=phase,
            provider=provider,
            model=model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            output_summary=output_summary[:2000],
            status=status,
            duration_ms=duration_ms,
        )
        self.db.add(log)
        await self.db.commit()
        await self.db.refresh(log)
        return log

    async def list_for_story_run(self, story_run_id: str) -> Sequence[StoryPhaseLog]:
        result = await self.db.execute(
            select(StoryPhaseLog)
            .where(StoryPhaseLog.story_run_id == story_run_id)
            .order_by(StoryPhaseLog.created_at)
        )
        return result.scalars().all()


class DecisionRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def create(
        self,
        run_id: str,
        question: str,
        options: list,
        story_run_id: Optional[str] = None,
        context: str = "",
        tenant_id: Optional[str] = None,
    ) -> Decision:
        d = Decision(
            tenant_id=tenant_id,
            run_id=run_id,
            story_run_id=story_run_id,
            question=question,
            options=options,
            context=context,
        )
        self.db.add(d)
        await self.db.commit()
        await self.db.refresh(d)
        return d

    async def get(self, decision_id: str) -> Optional[Decision]:
        result = await self.db.execute(select(Decision).where(Decision.id == decision_id))
        return result.scalar_one_or_none()

    async def resolve(self, decision_id: str, chosen: str) -> Optional[Decision]:
        d = await self.get(decision_id)
        if d is None:
            return None
        d.chosen_option = chosen
        d.resolved_at = datetime.utcnow()
        await self.db.commit()
        await self.db.refresh(d)
        return d
