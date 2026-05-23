from __future__ import annotations

import asyncio
from typing import AsyncIterator, Optional

from sqlalchemy.ext.asyncio import async_sessionmaker

from ..bmad.config import BmadConfig
from ..bmad.registry import BmadRegistry, SkillInfo
from ..db.models import Project, SkillSession
from ..db.repositories import (
    ConversationTurnRepository,
    SkillSessionRepository,
    TenantRepository,
)
from ..events import (
    AwaitingInput,
    ErrorEvent,
    HarnessEvent,
    ReasoningToken,
    SkillStarted,
    StreamToken,
)
from ..llm.base import LLMProvider


# Sentinel placed on the input queue to terminate the runner cleanly.
_END_SENTINEL = object()


class SkillRunner:
    """Runs any of the 118 BMAD skills against any LLM provider.

    The LLM reads SKILL.md (+ optional workflow.md) and follows it natively.
    Python manages the loop and persists turns; the LLM IS the runtime.

    Pause/resume model: when the assistant finishes a response, the runner
    emits AwaitingInput and then awaits an asyncio.Queue.get(). The caller
    delivers the next user message via the shared input-queue registry
    (managed by Harness). Putting _END_SENTINEL terminates the loop and
    closes the session.
    """

    def __init__(
        self,
        registry: BmadRegistry,
        config: BmadConfig,
        db_session_factory: async_sessionmaker,
        input_queues: dict[str, asyncio.Queue],
    ):
        self.registry = registry
        self.config = config
        self._db_session_factory = db_session_factory
        self._input_queues = input_queues

    async def run(
        self,
        skill_id: str,
        project: Project,
        provider: LLMProvider,
        initial_input: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> AsyncIterator[HarnessEvent]:
        skill = self.registry.get(skill_id)
        if skill is None:
            yield ErrorEvent(message=f"Unknown skill: {skill_id}")
            return

        try:
            system_prompt = self._build_system_prompt(skill, project)
        except FileNotFoundError as e:
            yield ErrorEvent(message=str(e))
            return

        session, prior_turns = await self._get_or_create_session(
            skill, project, provider, session_id
        )
        queue: asyncio.Queue = self._input_queues.setdefault(session.id, asyncio.Queue())

        yield SkillStarted(
            session_id=session.id,
            skill_id=skill.canonical_id,
            skill_name=skill.name,
        )

        # Build messages: fresh system prompt every run + persisted user/assistant turns
        messages: list[dict] = [{"role": "system", "content": system_prompt}]
        for t in prior_turns:
            if t.role in ("user", "assistant"):
                messages.append({"role": t.role, "content": t.content})

        # Seed initial input if provided (only on fresh runs — resume already has turns)
        if initial_input and not prior_turns:
            messages.append({"role": "user", "content": initial_input})
            async with self._db_session_factory() as db:
                await ConversationTurnRepository(db).add(
                    session.id, "user", initial_input, tenant_id=session.tenant_id
                )

        # Conversation loop
        while True:
            # If the most recent message is not 'user', we have nothing new to send.
            # That means we just resumed without prior input — wait for one.
            if not messages or messages[-1]["role"] != "user":
                await self._suspend(session.id, last_response=messages[-1]["content"] if len(messages) > 1 else "")
                yield AwaitingInput(
                    session_id=session.id,
                    last_response=messages[-1]["content"] if len(messages) > 1 else "",
                )
                user_text = await queue.get()
                if user_text is _END_SENTINEL or user_text is None:
                    break
                messages.append({"role": "user", "content": user_text})
                async with self._db_session_factory() as db:
                    await ConversationTurnRepository(db).add(
                        session.id, "user", user_text, tenant_id=session.tenant_id
                    )
                await self._resume(session.id)

            # Stream the next assistant response
            chosen_model = provider.model_for_skill(skill.canonical_id)
            chunks: list[str] = []
            try:
                async for tok in provider.stream(messages, model=chosen_model):
                    # Providers yield TokenChunk; older mocks may yield str.
                    if isinstance(tok, str):
                        text, kind = tok, "content"
                    else:
                        text, kind = tok.text, tok.kind
                    if kind == "reasoning":
                        yield ReasoningToken(session_id=session.id, token=text)
                    else:
                        chunks.append(text)
                        yield StreamToken(session_id=session.id, token=text)
            except Exception as e:  # noqa: BLE001 — surface provider errors as events
                yield ErrorEvent(
                    session_id=session.id,
                    message=f"{type(e).__name__}: {e}",
                )
                await self._set_status(session.id, "error")
                return

            response = "".join(chunks)
            messages.append({"role": "assistant", "content": response})
            async with self._db_session_factory() as db:
                await ConversationTurnRepository(db).add(
                    session.id, "assistant", response, tenant_id=session.tenant_id
                )

            # Suspend and wait for next user input
            await self._suspend(session.id, last_response=response)
            yield AwaitingInput(session_id=session.id, last_response=response)
            user_text = await queue.get()
            if user_text is _END_SENTINEL or user_text is None:
                break
            messages.append({"role": "user", "content": user_text})
            async with self._db_session_factory() as db:
                await ConversationTurnRepository(db).add(
                    session.id, "user", user_text, tenant_id=session.tenant_id
                )
            await self._resume(session.id)

    # ---- internals ----

    def _build_system_prompt(self, skill: SkillInfo, project: Project) -> str:
        if not skill.skill_md_path.exists():
            raise FileNotFoundError(
                f"SKILL.md not found for '{skill.canonical_id}' at {skill.skill_md_path}"
            )
        skill_md = skill.skill_md_path.read_text(encoding="utf-8")
        if skill.has_workflow:
            workflow_md = (skill.skill_root / "workflow.md").read_text(encoding="utf-8")
            skill_md = skill_md + "\n\n---\n\n" + workflow_md
        return self.config.resolve_variables(skill_md, project)

    async def _get_or_create_session(
        self,
        skill: SkillInfo,
        project: Project,
        provider: LLMProvider,
        session_id: Optional[str],
    ) -> tuple[SkillSession, list]:
        async with self._db_session_factory() as db:
            if session_id:
                session = await SkillSessionRepository(db).get(session_id)
                if session is None:
                    raise ValueError(f"Session {session_id} not found")
                turns = list(await ConversationTurnRepository(db).list_for_session(session.id))
                return session, turns

            tenant = await TenantRepository(db).get_or_create_local()
            session = await SkillSessionRepository(db).create(
                project_id=project.id,
                skill_id=skill.canonical_id,
                skill_name=skill.name,
                provider=provider.name,
                model=provider.model_for_skill(skill.canonical_id),
                tenant_id=tenant.id,
            )
            return session, []

    async def _suspend(self, session_id: str, last_response: str) -> None:
        async with self._db_session_factory() as db:
            await SkillSessionRepository(db).set_status(
                session_id,
                "suspended",
                suspended_reason="awaiting_input",
                pending_question=last_response[-2000:] if last_response else None,
            )

    async def _resume(self, session_id: str) -> None:
        async with self._db_session_factory() as db:
            await SkillSessionRepository(db).set_status(session_id, "active", None, None)

    async def _set_status(self, session_id: str, status: str) -> None:
        async with self._db_session_factory() as db:
            await SkillSessionRepository(db).set_status(session_id, status)


# Export sentinel so Harness can signal end-of-conversation.
END_SENTINEL = _END_SENTINEL
