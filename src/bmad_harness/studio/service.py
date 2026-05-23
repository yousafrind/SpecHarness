"""StudioService — per-project state + actions.

Provides three primary actions:
  - send_chat_message(text, active_doc_id)   user chats; agent responds with project context
  - generate_document(doc_type, notes)       user-triggered doc generation via a BMAD skill
  - update_document(doc_id, content)         user edits a doc; downstream marked needs_revision

Broadcasts StudioEvents to subscribers. One subscriber per UI session."""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from typing import AsyncIterator, Optional

from ..bmad.config import BmadConfig
from ..bmad.registry import BmadRegistry
from ..db.models import Document, Project, StudioMessage
from ..events import (
    AwaitingInput,
    ErrorEvent,
    HarnessEvent,
    ReasoningToken,
    SkillStarted,
    StreamToken,
)
from ..llm.base import LLMProvider
from ..session.runner import END_SENTINEL, SkillRunner
from .events import (
    ChatMessage as EvChatMessage,
    ChatThinking,
    DocEdited,
    DocError,
    DocGenerating,
    DocNeedsRevision,
    DocReady,
    DocStreamToken,
    DraftActiveChanged,
    StudioEvent,
)
from .phases import (
    DOC_TYPE_TO_SKILL,
    UPSTREAM_DEPS,
    get_doc_def,
    get_phase_for_doc_type,
)
from .repository import (
    DOC_STATUS_COMPLETE,
    DOC_STATUS_ERROR,
    DOC_STATUS_GENERATING,
    DOC_STATUS_NEEDS_REVISION,
    ENTITY_STATUS_ACTIVE,
    OQ_STATUS_ANSWERED,
    OQ_STATUS_OPEN,
    DocumentRepository,
    EntityRepository,
    EntityTraceRepository,
    OpenQuestionRepository,
    StudioMessageRepository,
)
from .research import research_brief, web_search
from .extraction import extract_open_questions
from .entity_extraction import (
    content_hash as compute_content_hash,
    extract_entities_and_traces,
    find_id_references_in_text,
)


# Doc types that should be backed by live web search results.
_DOC_TYPES_WITH_SEARCH = {"market_research", "domain_research"}

# Action protocol: the chat agent embeds `[STUDIO-ACTION: ...]` lines that the
# Python service detects and acts on. Supported actions:
#   draft:<doc_type>        — start drafting a document
#   answer_q:<question_id>  — mark an open question as answered + flag the doc
#                              as needs_revision so user can regen with answers
_ACTION_RE = re.compile(
    r"\[STUDIO-ACTION:\s*([a-z_]+)(?::([a-z0-9_\-]+))?\s*\]",
    re.IGNORECASE,
)
# Internal-only marker we surface to the agent in the system prompt so it can
# identify questions when emitting action tokens. The agent is told not to
# repeat these, but we strip them belt-and-suspenders just in case.
_QID_MARKER_RE = re.compile(r"\[q:[a-z0-9\-]+\]", re.IGNORECASE)


@dataclass
class _ActiveDraft:
    """The doc-generation conversation currently in progress, if any."""
    session_id: str
    doc_id: str
    doc_type: str
    title: str
    collected_artifact: str = ""  # last non-question turn (used on cancel)


class StudioService:
    """One per project, kept alive across UI sessions on a single Harness."""

    def __init__(
        self,
        project: Project,
        registry: BmadRegistry,
        config: BmadConfig,
        provider: LLMProvider,
        db_session_factory,
        input_queues: dict[str, asyncio.Queue],
        emit=None,
    ):
        self.project = project
        self.registry = registry
        self.config = config
        self.provider = provider
        self.db = db_session_factory
        self._input_queues = input_queues
        # Subscribers receive StudioEvents.
        self._subscribers: list[asyncio.Queue] = []
        self._external_emit = emit or (lambda e: None)
        # Serialize doc generations per-project.
        self._gen_lock = asyncio.Lock()
        # The currently active multi-turn drafting session (if any).
        self._active_draft: Optional[_ActiveDraft] = None

    # ------------------------------------------------------------------
    # Subscriptions
    # ------------------------------------------------------------------

    async def subscribe(self) -> AsyncIterator[StudioEvent]:
        """The UI consumes this. Each subscriber gets its own queue."""
        q: asyncio.Queue = asyncio.Queue()
        self._subscribers.append(q)
        try:
            while True:
                yield await q.get()
        finally:
            if q in self._subscribers:
                self._subscribers.remove(q)

    def _broadcast(self, event: StudioEvent) -> None:
        for q in list(self._subscribers):
            try:
                q.put_nowait(event)
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Public actions
    # ------------------------------------------------------------------

    async def get_documents(self) -> list[Document]:
        async with self.db() as db:
            rows = await DocumentRepository(db).list_for_project(self.project.id)
        return list(rows)

    async def get_messages(self) -> list[StudioMessage]:
        async with self.db() as db:
            rows = await StudioMessageRepository(db).list_for_project(self.project.id)
        return list(rows)

    async def send_chat_message(
        self, text: str, active_doc_id: Optional[str] = None,
    ) -> StudioMessage:
        """User says *text*. If a doc draft is mid-Q&A AND the message
        looks like an answer to the LLM's last question, route the message
        to the active skill session. Otherwise process as a regular chat."""

        # Route to active draft if applicable
        if self._active_draft is not None and self._looks_like_answer(text):
            async with self.db() as db:
                user_msg = await StudioMessageRepository(db).add(
                    project_id=self.project.id,
                    role="user",
                    content=text,
                    active_doc_id=self._active_draft.doc_id,
                )
            self._broadcast(EvChatMessage(role="user", content=text))
            q = self._input_queues.get(self._active_draft.session_id)
            if q is not None:
                await q.put(text)
            return user_msg

        async with self.db() as db:
            user_msg = await StudioMessageRepository(db).add(
                project_id=self.project.id,
                role="user",
                content=text,
                active_doc_id=active_doc_id,
            )
        self._broadcast(EvChatMessage(role="user", content=text))

        reply_text = await self._chat_reply(text, active_doc_id)

        # Parse + strip any action tokens before persisting the message
        actions: list[tuple[str, str]] = []
        def _capture(m):
            cmd = m.group(1).lower()
            arg = m.group(2) or ""  # preserve original case for ids
            actions.append((cmd, arg))
            return ""
        cleaned = _ACTION_RE.sub(_capture, reply_text).strip()
        # Also strip any leaked [q:<id>] markers — these are internal-only
        cleaned = _QID_MARKER_RE.sub("", cleaned).strip()
        # Collapse double spaces and stray punctuation left by removals
        cleaned = re.sub(r" {2,}", " ", cleaned)
        cleaned = re.sub(r"\(\s*\)", "", cleaned)
        if not cleaned:
            cleaned = reply_text  # fall back if action was the entire reply

        async with self.db() as db:
            asst_msg = await StudioMessageRepository(db).add(
                project_id=self.project.id,
                role="agent",
                content=cleaned,
                active_doc_id=active_doc_id,
            )
        self._broadcast(EvChatMessage(role="agent", content=cleaned))

        # Trigger any actions the agent emitted — with a guard against
        # over-eager re-drafting of completed docs.
        for cmd, arg in actions:
            if cmd == "draft" and arg:
                if not await self._user_message_authorizes_draft(text, arg):
                    # Agent tried to draft on its own initiative. Surface a
                    # confirmation prompt instead of silently overwriting.
                    self._broadcast(EvChatMessage(
                        role="agent",
                        content=(
                            f"(I was about to start drafting **{arg.replace('_', ' ')}**, "
                            "but you didn't explicitly ask me to. Click the ✨ next to that "
                            "doc if you want me to proceed.)"
                        ),
                    ))
                    continue
                asyncio.create_task(self._safe_generate(arg))
            elif cmd == "answer_q" and arg:
                # arg is the open-question id. Mark answered + flag doc.
                await self._handle_answer_q(arg, user_msg_text=text)

        return asst_msg

    async def _handle_answer_q(self, qid: str, user_msg_text: str) -> None:
        """Mark an open question as answered and flag its doc for revision."""
        async with self.db() as db:
            q = await OpenQuestionRepository(db).get(qid)
            if q is None or q.status != OQ_STATUS_OPEN:
                return
            await OpenQuestionRepository(db).mark_answered(qid, answer=user_msg_text[:1000])

            # Flag the parent document as needs_revision so the user knows
            # the doc is now out-of-sync with the resolved question.
            doc = await DocumentRepository(db).get(q.document_id)
            if doc and doc.status == DOC_STATUS_COMPLETE:
                await DocumentRepository(db).set_status(doc.id, DOC_STATUS_NEEDS_REVISION)
                self._broadcast(DocNeedsRevision(
                    doc_id=doc.id, doc_type=doc.doc_type, title=doc.title,
                    upstream_doc_type=doc.doc_type, upstream_title=doc.title,
                ))

    async def _user_message_authorizes_draft(self, text: str, doc_type: str) -> bool:
        """Conservative check: was the user's CURRENT message an explicit
        drafting request? Used to gate the agent action token so the chat
        can't overwrite docs proactively."""
        if not text:
            return False
        low = text.lower()

        # Explicit redraft verbs always count.
        explicit_verbs = (
            "draft", "redraft", "regenerate", "regen", "rewrite", "rewrite the",
            "create", "generate", "write the", "build the", "make the",
            "produce", "redo",
        )
        if any(v in low for v in explicit_verbs):
            return True

        # 'Yes' style confirmations — only honor if the IMMEDIATELY PREVIOUS
        # agent message explicitly offered to draft this specific doc.
        affirmatives = ("yes", "yeah", "yep", "yup", "sure", "ok", "go ahead",
                        "do it", "please do", "proceed")
        if any(a == low.strip().rstrip(".!?") for a in affirmatives) or any(
            low.startswith(a) for a in affirmatives
        ):
            async with self.db() as db:
                msgs = await StudioMessageRepository(db).list_for_project(self.project.id)
            # last agent message before the current user message
            prev_agent = next(
                (m.content for m in reversed(msgs[:-1]) if m.role == "agent"),
                "",
            )
            prev_low = prev_agent.lower()
            doc_label = (doc_type or "").replace("_", " ")
            # The previous agent message must have OFFERED to draft this doc.
            if (
                doc_label in prev_low
                and any(
                    phrase in prev_low for phrase in (
                        "want me to draft", "shall i draft", "should i draft",
                        "should i create", "shall i create", "want me to write",
                        "draft it", "draft this",
                    )
                )
            ):
                return True
        return False

    _QUESTION_STARTERS = (
        "what", "why", "how", "when", "where", "which", "who",
        "can you", "could you", "would you", "should i",
        "do you", "do i", "does", "is it", "is this", "are these",
        "what's", "whats", "explain", "clarify",
    )

    @classmethod
    def _looks_like_answer(cls, text: str) -> bool:
        """Smart routing: True = looks like an answer to the LLM's question.
        False = looks like a clarifying question of the user's own,
        so should be sent to the chat reply path instead.

        Heuristics: any '?' or question-word starter → not an answer.
        """
        low = text.strip().lower()
        if not low:
            return False
        if "?" in low:
            return False
        # starts with a question word
        for q in cls._QUESTION_STARTERS:
            if low.startswith(q + " ") or low == q:
                return False
        # Special escape hatch — user explicitly wants to chat:
        if low.startswith("/chat ") or low.startswith("(off-topic"):
            return False
        return True

    async def cancel_active_draft(self) -> None:
        """Abort the current multi-turn draft. Stash whatever artifact text
        has been collected so far as a 'draft' status doc; tear down the
        skill session."""
        draft = self._active_draft
        if draft is None:
            return
        # Save the partial artifact (if any) and mark as draft status.
        try:
            content = draft.collected_artifact or "_(cancelled before any output)_"
            async with self.db() as db:
                doc = await DocumentRepository(db).get(draft.doc_id)
                if doc is not None:
                    await DocumentRepository(db).set_content(
                        draft.doc_id, content, status="draft",
                    )
        except Exception:
            pass
        # Signal the skill session to exit
        q = self._input_queues.get(draft.session_id)
        if q is not None:
            try:
                await q.put(END_SENTINEL)
            except Exception:
                pass
        self._active_draft = None
        self._broadcast(DraftActiveChanged(doc_id=None, doc_type=None, title=None))
        self._broadcast(EvChatMessage(
            role="agent", content=f"Draft of **{draft.title}** cancelled.",
        ))

    @property
    def active_draft(self) -> Optional[_ActiveDraft]:
        return self._active_draft

    async def _safe_generate(self, doc_type: str) -> None:
        """Wrapper around generate_document that converts exceptions to a
        chat message instead of crashing the background task."""
        try:
            await self.generate_document(doc_type)
        except ValueError as e:
            self._broadcast(EvChatMessage(
                role="agent",
                content=f"⚠ Couldn't start drafting: {e}",
            ))
        except Exception as e:  # noqa: BLE001
            self._broadcast(EvChatMessage(
                role="agent",
                content=f"⚠ Draft failed: {type(e).__name__}: {e}",
            ))

    async def generate_document(
        self,
        doc_type: str,
        context_notes: str = "",
        replace: bool = False,
    ) -> Document:
        """Generate the document of *doc_type*. Drives the appropriate
        BMAD skill, streams tokens, persists result, broadcasts events."""
        doc_def = get_doc_def(doc_type)
        if doc_def is None:
            raise ValueError(f"unknown doc_type: {doc_type}")

        skill_id = DOC_TYPE_TO_SKILL.get(doc_type)
        if skill_id is None or self.registry.get(skill_id) is None:
            raise ValueError(f"no skill registered for doc_type {doc_type}")

        phase = get_phase_for_doc_type(doc_type)
        agent = phase.agent if phase else ""

        async with self._gen_lock:
            async with self.db() as db:
                repo = DocumentRepository(db)
                doc = await repo.create_or_get(
                    project_id=self.project.id,
                    doc_type=doc_type,
                    title=doc_def.label,
                    agent_persona=agent,
                )
                if doc.status == DOC_STATUS_COMPLETE and not replace:
                    # Existing complete doc — only regenerate if user asked
                    pass  # we proceed anyway; replace=True is enforced upstream
                await repo.set_status(doc.id, DOC_STATUS_GENERATING)

            self._broadcast(DocGenerating(
                doc_id=doc.id, doc_type=doc_type, title=doc.title,
            ))

            try:
                content = await self._run_skill_for_doc(
                    skill_id=skill_id,
                    doc_id=doc.id,
                    doc_type=doc_type,
                    notes=context_notes,
                )
            except Exception as e:  # noqa: BLE001
                async with self.db() as db:
                    await DocumentRepository(db).set_status(doc.id, DOC_STATUS_ERROR)
                self._broadcast(DocError(
                    doc_id=doc.id, doc_type=doc_type, title=doc.title,
                    message=str(e),
                ))
                raise

            # Persist content
            async with self.db() as db:
                doc = await DocumentRepository(db).set_content(
                    doc.id, content, status=DOC_STATUS_COMPLETE,
                )

            # Extract open questions + entity graph from the new content.
            try:
                await self._extract_and_persist_open_questions(doc)
            except Exception:
                pass
            try:
                await self._extract_and_persist_entities(doc)
            except Exception:
                pass

            self._broadcast(DocReady(
                doc_id=doc.id, doc_type=doc_type, title=doc.title,
            ))
            return doc

    async def update_document(self, doc_id: str, content: str) -> Document:
        """User edited a doc. Persist + mark downstream needs_revision."""
        async with self.db() as db:
            repo = DocumentRepository(db)
            doc = await repo.get(doc_id)
            if doc is None:
                raise KeyError(doc_id)
            updated = await repo.set_content(
                doc_id, content, status=DOC_STATUS_COMPLETE,
            )
            affected = await repo.mark_downstream_needs_revision(
                project_id=self.project.id,
                edited_doc_type=doc.doc_type,
                upstream_deps=UPSTREAM_DEPS,
            )

        # Re-extract open questions + entity graph from the new content
        try:
            await self._extract_and_persist_open_questions(updated)
        except Exception:
            pass
        try:
            await self._extract_and_persist_entities(updated)
        except Exception:
            pass

        self._broadcast(DocEdited(
            doc_id=updated.id, doc_type=updated.doc_type, title=updated.title,
        ))
        for a in affected:
            self._broadcast(DocNeedsRevision(
                doc_id=a.id, doc_type=a.doc_type, title=a.title,
                upstream_doc_type=updated.doc_type, upstream_title=updated.title,
            ))
        return updated

    async def _extract_and_persist_entities(self, doc: Document) -> tuple[int, int]:
        """Run entity extraction for *doc* (LLM + regex ID pass), but only
        if the content hash has changed since last extraction. Persists by
        stable_id so existing entity-ids survive (preserving traces).

        Returns (n_entities_active, n_traces) for the project after the pass.
        """
        new_hash = compute_content_hash(doc.content or "")
        if new_hash and doc.content_hash == new_hash and doc.entities_extracted_at is not None:
            # No content change — skip the LLM.
            return await self._entity_counts()

        # Gather existing project entities (for cross-doc trace targets).
        async with self.db() as db:
            existing = list(await EntityRepository(db).list_for_project(self.project.id))

        try:
            entities, traces = await extract_entities_and_traces(
                provider=self.provider,
                doc_kind=doc.doc_type,
                doc_title=doc.title,
                content=doc.content or "",
                existing_entities=existing,
            )
        except Exception:
            entities, traces = [], []

        # Belt-and-suspenders: scan the doc text for explicit ID references
        # to other entities and emit additional traces (kind=references).
        ref_ids = find_id_references_in_text(doc.content or "")
        # Restrict to ids that actually exist as entities in the project,
        # AFTER we've upserted from the LLM batch — so we do that pass below.

        async with self.db() as db:
            entity_repo = EntityRepository(db)
            trace_repo = EntityTraceRepository(db)

            # Upsert entities owned by this doc
            kept_stable_ids: set[str] = set()
            for ent in entities:
                kept_stable_ids.add(ent.stable_id)
                await entity_repo.upsert(
                    project_id=self.project.id,
                    document_id=doc.id,
                    doc_type=doc.doc_type,
                    stable_id=ent.stable_id,
                    kind=ent.kind,
                    label=ent.label,
                    description=ent.description,
                    tenant_id=doc.tenant_id,
                )
            # Mark previously-extracted entities for this doc that are no
            # longer present as 'stale' — keeps their DB ids so old traces
            # remain visible in history.
            await entity_repo.mark_stale_for_doc_except(doc.id, kept_stable_ids)

            # Persist LLM-emitted traces
            for tr in traces:
                src = await entity_repo.get_by_stable(self.project.id, tr.source_stable_id)
                tgt = await entity_repo.get_by_stable(self.project.id, tr.target_stable_id)
                if src is None or tgt is None:
                    continue
                await trace_repo.upsert(
                    project_id=self.project.id,
                    source_entity_id=src.id,
                    target_entity_id=tgt.id,
                    kind=tr.kind,
                    source="llm",
                    tenant_id=doc.tenant_id,
                )

            # Regex-pass: for each entity from THIS doc, see if its
            # description mentions other entities by stable_id and add a
            # 'references' trace.
            for ent in entities:
                owner = await entity_repo.get_by_stable(self.project.id, ent.stable_id)
                if owner is None:
                    continue
                refs = find_id_references_in_text(ent.description) | find_id_references_in_text(ent.label)
                for rid in refs:
                    if rid == ent.stable_id:
                        continue
                    target = await entity_repo.get_by_stable(self.project.id, rid)
                    if target is None:
                        continue
                    await trace_repo.upsert(
                        project_id=self.project.id,
                        source_entity_id=owner.id,
                        target_entity_id=target.id,
                        kind="references",
                        source="id_match",
                        tenant_id=doc.tenant_id,
                    )

            # Record content_hash + timestamp on the doc ONLY if extraction
            # actually produced something (or content is trivial). Empty
            # results for a substantive doc almost always mean LLM/parse
            # failure — don't gate future retries on that.
            from datetime import datetime
            should_gate = bool(entities) or len(doc.content.strip()) < 200
            if should_gate:
                doc_row = await DocumentRepository(db).get(doc.id)
                if doc_row is not None:
                    doc_row.content_hash = new_hash
                    doc_row.entities_extracted_at = datetime.utcnow()
                    await db.commit()

        return await self._entity_counts()

    async def _entity_counts(self) -> tuple[int, int]:
        async with self.db() as db:
            ents = await EntityRepository(db).list_for_project(self.project.id)
            traces = await EntityTraceRepository(db).list_for_project(self.project.id)
        return len(ents), len(traces)

    async def get_content_graph(self) -> dict:
        """Return a flat dict the UI can render: nodes + edges + columns."""
        async with self.db() as db:
            ents = await EntityRepository(db).list_for_project(self.project.id)
            traces = await EntityTraceRepository(db).list_for_project(self.project.id)
            docs = await DocumentRepository(db).list_for_project(self.project.id)
        return {
            "entities": list(ents),
            "traces": list(traces),
            "docs": list(docs),
        }

    async def _extract_and_persist_open_questions(self, doc: Document) -> int:
        """Run LLM extraction on the document's current content and persist
        the results, replacing any prior 'open' questions for the doc."""
        items = await extract_open_questions(
            self.provider, title=doc.title, content=doc.content,
        )
        async with self.db() as db:
            repo = OpenQuestionRepository(db)
            await repo.mark_stale_for_document(doc.id)
            for text in items:
                await repo.add(
                    project_id=self.project.id,
                    document_id=doc.id,
                    doc_type=doc.doc_type,
                    text=text,
                    doc_version_seen=doc.version,
                    tenant_id=doc.tenant_id,
                )
        return len(items)

    async def open_questions_summary(self) -> dict:
        """Return {'by_doc': {doc_type: [(qid, text), ...]}, 'total': int}
        used to enrich the chat system prompt and the doc-tree badges."""
        async with self.db() as db:
            qs = await OpenQuestionRepository(db).list_open_for_project(self.project.id)
            docs = await DocumentRepository(db).list_for_project(self.project.id)
        by_doc: dict[str, list] = {}
        for q in qs:
            by_doc.setdefault(q.doc_type, []).append((q.id, q.text))
        return {"by_doc": by_doc, "total": len(qs), "docs": list(docs)}

    async def open_question_counts(self) -> dict[str, int]:
        """doc_type -> count of open questions."""
        async with self.db() as db:
            docs = await DocumentRepository(db).list_for_project(self.project.id)
            counts_by_doc_id = await OpenQuestionRepository(db).open_counts_by_doc(self.project.id)
        # map doc.id -> doc_type
        out: dict[str, int] = {}
        for d in docs:
            n = counts_by_doc_id.get(d.id, 0)
            if n:
                out[d.doc_type] = n
        return out

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    async def _gather_upstream(self, doc_type: str) -> str:
        ups = UPSTREAM_DEPS.get(doc_type, [])
        if not ups:
            return ""
        chunks: list[str] = []
        async with self.db() as db:
            repo = DocumentRepository(db)
            for u in ups:
                doc = await repo.get_by_type(self.project.id, u)
                if doc and doc.content.strip():
                    chunks.append(
                        f"--- {doc.title} (v{doc.version}) ---\n{doc.content}"
                    )
        return "\n\n".join(chunks)

    async def _run_skill_for_doc(
        self,
        skill_id: str,
        doc_id: str,
        doc_type: str,
        notes: str,
    ) -> str:
        upstream = await self._gather_upstream(doc_type)
        doc_def = get_doc_def(doc_type)
        title = doc_def.label if doc_def else doc_type

        # For research-grade docs, run live web searches and inject results.
        research_md = ""
        if doc_type in _DOC_TYPES_WITH_SEARCH:
            research_md = await self._do_research_searches(doc_type, notes, upstream)

        prompt_parts: list[str] = []
        prompt_parts.append(
            f"Produce a complete {title} in markdown. "
            f"Use clear `##` and `###` section headings. "
            f"You may ask the user up to 3 short clarifying questions BEFORE "
            f"writing the final document, but only when something is truly "
            f"ambiguous. Each round, ask one or two questions, wait for the "
            f"user's reply, then either continue clarifying or produce the "
            f"final document.\n"
            f"When you produce the final document, output ONLY the markdown "
            f"document itself — no preamble, no 'Here is your...', no "
            f"questions. The document text IS your reply."
        )
        if doc_type in _DOC_TYPES_WITH_SEARCH and research_md:
            prompt_parts.append(
                "\nWhere relevant, cite the web sources by URL inline as "
                "`[source](https://...)` and reference at least 3 distinct "
                "sources. Do not fabricate numbers — only cite figures that "
                "appear in the search results below."
            )
        # Always provide project identity so docs don't drift off-topic.
        prompt_parts.append(
            f"\n=== Project ===\n"
            f"Name: {self.project.name}\n"
            f"Description: {self.project.description or '(none)'}"
        )
        if notes:
            prompt_parts.append(f"\n=== User notes ===\n{notes}")
        if upstream:
            prompt_parts.append(f"\n=== Upstream context ===\n{upstream}")
        # For research-grade docs, also include the broader project context
        # (other docs + recent chat) since formal upstream may be empty.
        if doc_type in _DOC_TYPES_WITH_SEARCH:
            project_ctx = await self._project_context_for_research()
            if project_ctx:
                prompt_parts.append(f"\n=== Project context ===\n{project_ctx}")
        if research_md:
            prompt_parts.append(f"\n=== Live web search results ===\n{research_md}")
        initial_input = "\n".join(prompt_parts)

        runner = SkillRunner(self.registry, self.config, self.db, self._input_queues)
        gen = runner.run(
            skill_id=skill_id,
            project=self.project,
            provider=self.provider,
            initial_input=initial_input,
        )

        turn_buf: list[str] = []      # tokens of the current LLM turn
        last_turn_text = ""           # last completed turn — used as final artifact
        session_id: Optional[str] = None
        turn_index = 0                # 0 = initial draft, >0 = after a user reply
        max_qa_rounds = 4             # hard cap so things never loop forever
        completed = False

        try:
            async for event in gen:
                if isinstance(event, SkillStarted):
                    session_id = event.session_id
                    # Register the active draft so chat smart-routing works
                    self._active_draft = _ActiveDraft(
                        session_id=session_id, doc_id=doc_id,
                        doc_type=doc_type, title=title,
                    )
                    self._broadcast(DraftActiveChanged(
                        doc_id=doc_id, doc_type=doc_type, title=title,
                    ))
                elif isinstance(event, ReasoningToken):
                    self._broadcast(ChatThinking(chars=len(event.token)))
                elif isinstance(event, StreamToken):
                    turn_buf.append(event.token)
                elif isinstance(event, AwaitingInput):
                    turn_text = "".join(turn_buf).strip()
                    turn_buf = []
                    last_turn_text = turn_text or last_turn_text
                    if self._active_draft is not None:
                        self._active_draft.collected_artifact = turn_text or self._active_draft.collected_artifact

                    if not turn_text:
                        # No output but skill waiting — treat as cancelled
                        completed = True
                        if session_id and session_id in self._input_queues:
                            await self._input_queues[session_id].put(END_SENTINEL)
                        break

                    if self._looks_like_clarifying_question(turn_text) and turn_index < max_qa_rounds:
                        # Surface the question into chat and wait for user reply.
                        # The reply will arrive via send_chat_message → smart-route → queue.
                        prefix = f"_(while drafting **{title}**)_\n\n"
                        async with self.db() as db:
                            await StudioMessageRepository(db).add(
                                project_id=self.project.id,
                                role="agent",
                                content=prefix + turn_text,
                                active_doc_id=doc_id,
                            )
                        self._broadcast(EvChatMessage(
                            role="agent", content=prefix + turn_text,
                        ))
                        turn_index += 1
                        # Don't end the runner — wait for user input on the queue.
                        # SkillRunner will continue the conversation on next reply.
                        continue
                    # Final artifact produced — commit and exit.
                    completed = True
                    if session_id and session_id in self._input_queues:
                        await self._input_queues[session_id].put(END_SENTINEL)
                    break
                elif isinstance(event, ErrorEvent):
                    raise RuntimeError(event.message)
        finally:
            if not completed and session_id and session_id in self._input_queues:
                try:
                    await self._input_queues[session_id].put(END_SENTINEL)
                except Exception:
                    pass
            try:
                async for _ in gen:
                    pass
            except Exception:
                pass
            # clear active-draft state
            self._active_draft = None
            self._broadcast(DraftActiveChanged(doc_id=None, doc_type=None, title=None))

        content = last_turn_text.strip()
        if not content:
            raise RuntimeError(f"empty output from {skill_id}")
        return content

    # Heuristic for "the LLM's turn ended with a clarifying question to the user".
    # Reuses the broader patterns from the chat-side classifier but applies at
    # the END of the turn rather than to a user input.
    _CLARIFY_RE = re.compile(
        r"\?\s*$|"
        r"\?\s*[^.!?]*$|"
        r"\b(please\s+(clarify|confirm|specify|tell\s+me|let\s+me\s+know))\b|"
        r"\b(which\s+(of|would|do))\b|"
        r"\b(would\s+you\s+(like|prefer))\b|"
        r"\b(could\s+you\s+(clarify|specify|elaborate|provide))\b|"
        r"\b(what\s+(is|are|would|should|do))\b",
        re.IGNORECASE,
    )

    @classmethod
    def _looks_like_clarifying_question(cls, text: str) -> bool:
        if not text.strip():
            return False
        # If the text reads like a markdown document (has multiple ## headings
        # and exceeds ~400 chars), it's the doc itself, not a question round.
        heading_count = text.count("\n##") + (1 if text.startswith("##") else 0)
        if heading_count >= 2 and len(text) > 400:
            return False
        # Tail check (last 600 chars) — questions tend to appear near the end.
        tail = text.strip()[-600:]
        if cls._CLARIFY_RE.search(tail):
            return True
        return False

    async def _project_context_for_research(self) -> str:
        """Combine any existing docs + recent user chat into one context blob.
        Used to give research-doc search-query planning real project context."""
        chunks: list[str] = []
        async with self.db() as db:
            docs = await DocumentRepository(db).list_for_project(self.project.id)
            for d in docs:
                if d.content and d.content.strip():
                    chunks.append(
                        f"--- {d.title} (v{d.version}) ---\n{d.content[:2500]}"
                    )
            msgs = await StudioMessageRepository(db).list_for_project(self.project.id)
        # Last 6 user messages — clarifies pivots that may not be in docs yet
        recent_user = [m.content for m in msgs if m.role == "user"][-6:]
        if recent_user:
            chunks.append(
                "--- Recent user messages ---\n"
                + "\n".join(f"- {t[:300]}" for t in recent_user)
            )
        return "\n\n".join(chunks)

    async def _do_research_searches(
        self, doc_type: str, notes: str, upstream: str,
    ) -> str:
        """Ask the LLM for 3-4 search queries, run them, return combined md."""
        # For research docs, formal upstream may be empty — pull in ANY existing
        # docs + recent chat as project context so search queries are relevant.
        project_context = await self._project_context_for_research()

        prompt = (
            f"You're preparing a {doc_type.replace('_', ' ')} report for the "
            f"project below. Generate 4 short, specific web-search queries "
            f"that would yield current, authoritative data SPECIFIC to this "
            f"project. Do NOT invent topics unrelated to the project. "
            f"Output ONLY the queries, one per line, no numbering, no commentary.\n\n"
            f"=== Project ===\n"
            f"Name: {self.project.name}\n"
            f"Description: {self.project.description or '(none)'}\n\n"
            f"=== User notes for this draft ===\n{notes or '(none)'}\n\n"
            f"=== Existing project docs ===\n{project_context or '(none yet)'}\n\n"
            f"=== Formal upstream chain ===\n"
            f"{upstream[:2000] if upstream else '(none for this doc type)'}"
        )
        # Use medium model for query planning
        try:
            chunks: list[str] = []
            async for tok in self.provider.stream(
                [{"role": "user", "content": prompt}],
                model=self.provider.model_for_tier("medium"),
                max_tokens=300,
                temperature=0.4,
            ):
                t = tok if isinstance(tok, str) else tok.text
                if not isinstance(tok, str) and tok.kind == "reasoning":
                    continue
                chunks.append(t)
            text = "".join(chunks).strip()
        except Exception:
            text = ""

        # Parse queries — one per line, ignore empties and numbering
        queries: list[str] = []
        for line in text.splitlines():
            q = line.strip().lstrip("-•0123456789. ").strip().strip('"')
            if 5 < len(q) < 200:
                queries.append(q)
        # Cap to 4
        queries = queries[:4]
        # Fallback if LLM produced nothing
        if not queries:
            base = (notes or self.project.name or "").strip() or doc_type.replace("_", " ")
            queries = [
                f"{base} market size 2025",
                f"{base} target audience demographics",
                f"{base} top competitors features",
                f"{base} trends 2025",
            ]

        # Tell subscribers what we're doing so the UI can show progress
        from .events import ChatMessage as EvChatMessage
        self._broadcast(EvChatMessage(
            role="agent",
            content="🔎 Searching the web for: " + " · ".join(f"`{q}`" for q in queries),
        ))

        return await research_brief(queries, per_query=5)

    async def _chat_reply(
        self, user_text: str, active_doc_id: Optional[str],
    ) -> str:
        """Run a freeform chat reply. Uses the medium-tier model directly,
        with a synthetic system prompt giving the agent project context."""
        # Build system prompt
        active_doc: Optional[Document] = None
        if active_doc_id:
            async with self.db() as db:
                active_doc = await DocumentRepository(db).get(active_doc_id)

        async with self.db() as db:
            docs = await DocumentRepository(db).list_for_project(self.project.id)
            messages = await StudioMessageRepository(db).list_for_project(self.project.id)

        doc_summary = "\n".join(
            f"  - {d.title} ({d.doc_type}, {d.status})" for d in docs
        ) or "  (no documents yet)"

        # Surface unresolved items from the docs so the agent knows what's
        # still pending across the project.
        oq_summary = await self.open_questions_summary()
        oq_section = ""
        if oq_summary["total"] > 0:
            lines = [f"OPEN QUESTIONS across the project ({oq_summary['total']}):"]
            for doc_type, items in oq_summary["by_doc"].items():
                doc_def = get_doc_def(doc_type)
                title = doc_def.label if doc_def else doc_type
                lines.append(f"  In {title}:")
                for qid, text in items[:8]:  # cap per-doc
                    lines.append(f"    [q:{qid}] {text}")
            oq_section = "\n".join(lines) + "\n\n"

        sys_prompt = (
            "You are the AI collaborator for a product-spec studio. The user "
            "is building a project. Your job is conversational: explain, "
            "discuss, suggest. You DO NOT decide on your own to modify the "
            "user's project.\n\n"
            + oq_section
            + (
                "RULES FOR OPEN QUESTIONS:\n"
                "1. NEVER repeat the `[q:<id>]` markers in your reply. They "
                "   are internal-only — for YOU to identify questions when "
                "   emitting action tokens. The user must never see them. "
                "   When referring to a question in chat, just paraphrase the "
                "   question text.\n"
                "2. When the user gives an answer that resolves one of the "
                "   open questions above, acknowledge the answer and emit an "
                "   action token at the end of your reply to mark it "
                "   resolved:\n"
                "     [STUDIO-ACTION: answer_q:<question-id>]\n"
                "   Use the uuid shown after `[q:` in the system prompt. "
                "   Emit multiple tokens if multiple questions were answered.\n"
                "3. These tokens are SAFE — they only mark the question "
                "   resolved and flag the doc for revision. They do NOT "
                "   overwrite docs.\n\n"
                if oq_section else ""
            )
            +
            "WEB SEARCH:\n"
            "The system has live web search wired in for research-type docs. "
            "When the user explicitly asks to draft Market Research Report or "
            "Domain Research Report, the backend grounds the report in real "
            "web sources. You CAN truthfully say research is web-verified.\n\n"
            "===== STRICT RULES FOR THE ACTION PROTOCOL =====\n"
            "There are 10 document types this system manages. Each has a "
            "corresponding action token of the form\n"
            "  [STUDIO-ACTION: draft:<doc_type>]\n"
            "where <doc_type> is one of: market_research, domain_research, "
            "product_brief, prd, epics_stories, architecture, ux_design, "
            "story_definition, test_plan, code_review.\n\n"
            "Emitting this token WILL OVERWRITE the user's document. So:\n"
            "1. NEVER emit the token unless the user's CURRENT message contains "
            "   an EXPLICIT, UNAMBIGUOUS instruction to draft / redraft / "
            "   regenerate a SPECIFIC named document. Phrases that qualify:\n"
            "     - 'draft the PRD'\n"
            "     - 'generate the market research'\n"
            "     - 'redo the architecture'\n"
            "     - 'yes, go ahead' (only when the IMMEDIATELY PREVIOUS "
            "       assistant turn explicitly offered to draft a SPECIFIC doc "
            "       and the user is replying yes)\n"
            "2. Asking 'what is X?', 'do I need X?', 'should I do X?', or "
            "   ANY informational/exploratory question is NOT a draft request. "
            "   Just answer the question. Do not offer to draft. Do not emit "
            "   any action token.\n"
            "3. Never proactively suggest 'I'll start drafting X now' in your "
            "   reply. If you think drafting X would help, ASK first: 'Want me "
            "   to draft X?' and wait for an explicit yes before emitting the "
            "   token.\n"
            "4. Existing docs that are 'complete' must NEVER be re-drafted "
            "   unless the user explicitly says to redo / regenerate / rewrite "
            "   that specific doc.\n"
            "5. When in doubt, emit NO token. The user can always click the ✨ "
            "   button next to any doc themselves.\n\n"
            f"Project: {self.project.name}\n"
            f"Documents (current state):\n{doc_summary}\n"
            + (
                f"\nThe user is currently viewing: {active_doc.title} "
                f"(status: {active_doc.status}). Discuss this document if "
                f"the user's message relates to it.\n"
                f"=== Doc content ===\n{active_doc.content[:2000]}\n"
                if active_doc else ""
            )
            + "\nReply briefly (2-4 sentences typical). Be helpful and direct. "
            "Never deny having web access — the system handles it. "
            "DEFAULT TO NOT EMITTING AN ACTION TOKEN."
        )

        # Recent history (last 8 turns) excluding the just-saved user message
        history: list[dict] = [{"role": "system", "content": sys_prompt}]
        recent = list(messages)[-9:-1]  # 8 prior, exclude the user msg just persisted
        for m in recent:
            role = "user" if m.role == "user" else "assistant"
            history.append({"role": role, "content": m.content})
        history.append({"role": "user", "content": user_text})

        # Stream
        chunks: list[str] = []
        try:
            async for tok in self.provider.stream(
                history,
                model=self.provider.model_for_tier("medium"),
                max_tokens=600,
            ):
                if isinstance(tok, str):
                    text, kind = tok, "content"
                else:
                    text, kind = tok.text, tok.kind
                if kind == "reasoning":
                    self._broadcast(ChatThinking(chars=len(text)))
                else:
                    chunks.append(text)
        except Exception as e:  # noqa: BLE001
            return f"(error talking to the model: {e})"

        return "".join(chunks).strip() or "(no response)"
