from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path
from typing import AsyncIterator, Optional

from ..bmad.config import BmadConfig
from ..bmad.registry import BmadRegistry
from ..bmad.scripts import BmadScripts, BmadScriptError
from ..db.repositories import (
    DecisionRepository,
    ImplementationRunRepository,
    StoryPhaseLogRepository,
    StoryRunRepository,
)
from ..events import (
    AwaitingInput,
    ComplexityMatrixReady,
    DecisionRequired,
    ErrorEvent,
    HarnessEvent,
    PhaseComplete,
    PhaseStarted,
    RunComplete,
    RunFailed,
    SkillStarted,
    StoryComplete,
    StoryFailed,
    StoryStarted,
    StreamToken,
)
from ..llm.base import LLMProvider
from ..session.runner import SkillRunner
from .sandbox import VenvSandbox


# 4-phase cycle for each story. The LLM reads each SKILL.md and follows it.
_PHASES = (
    ("create", "bmad-create-story"),
    ("dev",    "bmad-dev-story"),
    ("qa",     "bmad-qa-generate-e2e-tests"),
    ("review", "bmad-code-review"),
)

_REVIEW_FAILURE_PATTERNS = (
    re.compile(r"\bFAIL(ED|URE)?\b", re.IGNORECASE),
    re.compile(r"\bblock(er|ing)\b", re.IGNORECASE),
    re.compile(r"\bmust\s+fix\b", re.IGNORECASE),
    re.compile(r"\b(critical|severe)\s+(issue|finding|defect)\b", re.IGNORECASE),
    re.compile(r"\brequires?\s+changes?\b", re.IGNORECASE),
)

_MAX_REVIEW_ATTEMPTS = 3


def _classify_review(text: str) -> str:
    """Return 'pass' or 'fail' based on simple heuristic markers in the review output."""
    if not text:
        return "fail"
    for pat in _REVIEW_FAILURE_PATTERNS:
        if pat.search(text):
            return "fail"
    return "pass"


class AutomatorOrchestrator:
    """Drives the BMAD 4-phase story cycle without tmux.

    Replaces the tmux story-automator. Each phase runs as a one-round
    SkillRunner invocation against the project's LLM provider. Phase
    output is logged to story_phase_logs; the code-review phase triggers
    an auto-fix retry loop (max 3 attempts) on failure.

    Sandbox: a VenvSandbox is created per story (copy-on-write from the
    project's source). Code application from the LLM is NOT performed
    in this phase — that would require patch parsing. The sandbox exists
    so future phases (or v2) can layer code-application on top."""

    def __init__(
        self,
        registry: BmadRegistry,
        provider: LLMProvider,
        config: BmadConfig,
        db_session_factory,
        scripts: BmadScripts,
        input_queues: dict,
        sandboxes_root: Optional[Path] = None,
        emit=None,
    ):
        self.registry = registry
        self.provider = provider
        self.config = config
        self.db = db_session_factory
        self.scripts = scripts
        self._input_queues = input_queues
        self._sandboxes_root_override = sandboxes_root
        # External emitter hook (for harness-level event broadcasting).
        self._external_emit = emit or (lambda e: None)

    async def run_epic(
        self,
        epic_path: Path,
        project,
        run_id: str,
        max_stories: Optional[int] = None,
    ) -> AsyncIterator[HarnessEvent]:
        epic_path = Path(epic_path).resolve()
        sandboxes_root = self._sandboxes_root_override or (
            Path(project.output_path).parent / "sandboxes"
        )
        sandboxes_root.mkdir(parents=True, exist_ok=True)

        # --- 1. Parse epic via BMAD's own script ---
        try:
            epic_data = await self.scripts.parse_epic(str(epic_path))
        except BmadScriptError as e:
            yield self._emit(ErrorEvent(message=f"parse_epic failed: {e}"))
            yield self._emit(RunFailed(run_id=run_id, reason=f"parse_epic: {e}"))
            async with self.db() as db:
                await ImplementationRunRepository(db).set_status(run_id, "failed", str(e))
            return

        stories = epic_data.get("stories", [])
        if max_stories:
            stories = stories[:max_stories]

        # --- 2. Score complexity for each ---
        for s in stories:
            try:
                cx = await self.scripts.parse_story_complexity(str(epic_path), s["storyId"])
                complexity = cx.get("complexity") or {}
                s["complexity"] = (complexity.get("level") or "medium").lower()
                s["score"] = int(complexity.get("score") or 0)
            except BmadScriptError:
                s["complexity"] = "medium"
                s["score"] = 0

        async with self.db() as db:
            await ImplementationRunRepository(db).set_totals(run_id, len(stories))
            await ImplementationRunRepository(db).set_status(run_id, "running")

        yield self._emit(ComplexityMatrixReady(run_id=run_id, stories=list(stories)))

        # --- 3. Run each story ---
        completed = 0
        failed = 0
        for s in stories:
            async with self.db() as db:
                story_run = await StoryRunRepository(db).create(
                    run_id=run_id,
                    story_file=str(epic_path),
                    story_title=s["title"],
                    complexity=s["complexity"],
                    complexity_score=s["score"],
                )

            yield self._emit(StoryStarted(
                run_id=run_id, story_run_id=story_run.id,
                story_id=s["storyId"], title=s["title"],
            ))

            try:
                async for event in self._run_one_story(
                    story_run_id=story_run.id, story_meta=s, epic_path=epic_path,
                    project=project, sandboxes_root=sandboxes_root, run_id=run_id,
                ):
                    yield event
                completed += 1
                async with self.db() as db:
                    await ImplementationRunRepository(db).increment_counter(run_id, "stories_complete")
                yield self._emit(StoryComplete(
                    run_id=run_id, story_run_id=story_run.id, story_id=s["storyId"],
                ))
            except Exception as e:  # noqa: BLE001
                failed += 1
                async with self.db() as db:
                    await StoryRunRepository(db).set_status(
                        story_run.id, "failed", error_message=f"{type(e).__name__}: {e}"
                    )
                    await ImplementationRunRepository(db).increment_counter(run_id, "stories_failed")
                yield self._emit(StoryFailed(
                    run_id=run_id, story_run_id=story_run.id,
                    story_id=s["storyId"], reason=f"{type(e).__name__}: {e}",
                ))

        # --- 4. Wrap up ---
        async with self.db() as db:
            await ImplementationRunRepository(db).set_status(
                run_id, "complete" if failed == 0 else "failed"
            )
        yield self._emit(RunComplete(
            run_id=run_id, stories_complete=completed, stories_failed=failed,
        ))

    # ----------------------------------------------------------------
    # One story
    # ----------------------------------------------------------------
    async def _run_one_story(
        self, story_run_id: str, story_meta: dict, epic_path: Path,
        project, sandboxes_root: Path, run_id: str,
    ) -> AsyncIterator[HarnessEvent]:
        # Set up a sandbox for this story.
        source_path = Path(project.source_path)
        slug = re.sub(r"[^a-z0-9._-]+", "-", story_meta["title"].lower()).strip("-")[:40]
        branch = f"story/{story_meta['storyId']}-{slug or 'story'}"
        sandbox = VenvSandbox(sandboxes_root)
        sandbox_path = await sandbox.setup(source_path, branch_name=branch)

        async with self.db() as db:
            await StoryRunRepository(db).set_status(
                story_run_id, "running", branch_name=branch,
            )

        success = False
        try:
            review_attempts = 0
            phase_outputs: dict[str, str] = {}

            for phase_name, skill_id in _PHASES:
                attempt = 1
                if phase_name == "review":
                    review_attempts += 1
                    attempt = review_attempts

                async with self.db() as db:
                    await StoryRunRepository(db).set_phase(story_run_id, phase_name)

                yield self._emit(PhaseStarted(
                    story_run_id=story_run_id, phase=phase_name,
                    skill_id=skill_id, attempt=attempt,
                ))

                prompt = self._build_phase_prompt(
                    phase_name, story_meta, epic_path, phase_outputs, sandbox_path,
                )
                t0 = time.time()
                output, status = await self._run_skill_one_round(
                    skill_id=skill_id, project=project, initial_input=prompt,
                )
                duration_ms = int((time.time() - t0) * 1000)
                phase_outputs[phase_name] = output

                async with self.db() as db:
                    await StoryPhaseLogRepository(db).add(
                        story_run_id=story_run_id, phase=phase_name,
                        provider=self.provider.name,
                        model=self.provider.model_for_skill(skill_id),
                        output_summary=output[:1500],
                        status=status,
                        duration_ms=duration_ms,
                    )

                yield self._emit(PhaseComplete(
                    story_run_id=story_run_id, phase=phase_name, skill_id=skill_id,
                    output_summary=output[:200], duration_ms=duration_ms, status=status,
                ))

                # Review-phase auto-fix loop
                if phase_name == "review":
                    verdict = _classify_review(output)
                    while verdict == "fail" and review_attempts < _MAX_REVIEW_ATTEMPTS:
                        review_attempts += 1
                        async with self.db() as db:
                            await StoryRunRepository(db).increment_review_attempts(story_run_id)

                        # Re-run dev to address findings
                        yield self._emit(PhaseStarted(
                            story_run_id=story_run_id, phase="dev",
                            skill_id="bmad-dev-story", attempt=review_attempts,
                        ))
                        dev_prompt = self._build_dev_retry_prompt(
                            story_meta, epic_path, phase_outputs, output,
                        )
                        t0 = time.time()
                        new_dev, dev_status = await self._run_skill_one_round(
                            "bmad-dev-story", project, dev_prompt,
                        )
                        phase_outputs["dev"] = new_dev
                        async with self.db() as db:
                            await StoryPhaseLogRepository(db).add(
                                story_run_id=story_run_id, phase="dev",
                                provider=self.provider.name,
                                model=self.provider.model_for_skill("bmad-dev-story"),
                                output_summary=new_dev[:1500],
                                status=f"auto_fixed_attempt_{review_attempts - 1}",
                                duration_ms=int((time.time() - t0) * 1000),
                            )
                        yield self._emit(PhaseComplete(
                            story_run_id=story_run_id, phase="dev",
                            skill_id="bmad-dev-story",
                            output_summary=new_dev[:200],
                            duration_ms=int((time.time() - t0) * 1000),
                            status="auto_fixed",
                        ))

                        # Re-run review
                        yield self._emit(PhaseStarted(
                            story_run_id=story_run_id, phase="review",
                            skill_id="bmad-code-review", attempt=review_attempts,
                        ))
                        review_prompt = self._build_phase_prompt(
                            "review", story_meta, epic_path, phase_outputs, sandbox_path,
                        )
                        t0 = time.time()
                        output, status = await self._run_skill_one_round(
                            "bmad-code-review", project, review_prompt,
                        )
                        phase_outputs["review"] = output
                        async with self.db() as db:
                            await StoryPhaseLogRepository(db).add(
                                story_run_id=story_run_id, phase="review",
                                provider=self.provider.name,
                                model=self.provider.model_for_skill("bmad-code-review"),
                                output_summary=output[:1500],
                                status=status,
                                duration_ms=int((time.time() - t0) * 1000),
                            )
                        yield self._emit(PhaseComplete(
                            story_run_id=story_run_id, phase="review",
                            skill_id="bmad-code-review",
                            output_summary=output[:200],
                            duration_ms=int((time.time() - t0) * 1000),
                            status=status,
                        ))
                        verdict = _classify_review(output)

                    if verdict == "fail":
                        raise RuntimeError(
                            f"code-review still failing after {_MAX_REVIEW_ATTEMPTS} attempts"
                        )

            # All phases done -> commit any artifacts we wrote (none yet, MVP)
            # The sandbox stays as a record-of-work; commit-stub here so the
            # branch has at least one commit besides sandbox-init.
            try:
                # write a record of the run for traceability
                (sandbox_path / ".bmad-phase-outputs.md").write_text(
                    "\n\n---\n\n".join(
                        f"## {p}\n\n{phase_outputs.get(p, '')}"
                        for p, _ in _PHASES
                    ),
                    encoding="utf-8",
                )
                commit_hash = await sandbox.commit(
                    f"bmad: story {story_meta['storyId']} phases complete"
                )
                async with self.db() as db:
                    await StoryRunRepository(db).set_status(
                        story_run_id, "complete", commit_hash=commit_hash,
                    )
            except Exception:
                async with self.db() as db:
                    await StoryRunRepository(db).set_status(story_run_id, "complete")

            success = True
        finally:
            # Keep sandboxes on failure for inspection; clean on success.
            await sandbox.teardown(success=success)

    # ----------------------------------------------------------------
    # Helpers
    # ----------------------------------------------------------------
    async def _run_skill_one_round(
        self, skill_id: str, project, initial_input: str,
    ) -> tuple[str, str]:
        """Drive the SkillRunner for exactly one round and collect text.
        Returns (output, status)."""
        runner = SkillRunner(self.registry, self.config, self.db, self._input_queues)
        tokens: list[str] = []
        session_id: Optional[str] = None
        gen = runner.run(
            skill_id=skill_id, project=project, provider=self.provider,
            initial_input=initial_input,
        )
        status = "complete"
        try:
            async for event in gen:
                if isinstance(event, SkillStarted):
                    session_id = event.session_id
                elif isinstance(event, StreamToken):
                    tokens.append(event.token)
                elif isinstance(event, AwaitingInput):
                    if session_id and self._input_queues.get(session_id) is not None:
                        from ..session.runner import END_SENTINEL
                        await self._input_queues[session_id].put(END_SENTINEL)
                elif isinstance(event, ErrorEvent):
                    status = "failed"
                    return "".join(tokens), status
        finally:
            try:
                async for _ in gen:
                    pass
            except Exception:
                pass
        return "".join(tokens), status

    def _build_phase_prompt(
        self, phase: str, story_meta: dict, epic_path: Path,
        prior_outputs: dict, sandbox_path: Path,
    ) -> str:
        base = (
            f"You are running the **{phase}** phase for story {story_meta['storyId']}.\n"
            f"Story title: {story_meta['title']}\n"
            f"Epic file:   {epic_path}\n"
            f"Sandbox dir: {sandbox_path}\n"
            f"Complexity:  {story_meta.get('complexity', 'medium')} "
            f"(score {story_meta.get('score', 0)})\n\n"
            f"Keep output focused and brief. This is an automated cycle — please "
            f"produce only the artifact this phase is responsible for, no follow-up "
            f"questions. Limit total length to ~250 words.\n\n"
        )
        if phase == "create":
            return base + (
                "Produce a self-contained story spec card the developer can implement "
                "without re-reading the epic. Include: title, AC checklist, "
                "edge cases, and dependencies."
            )
        if phase == "dev":
            return base + (
                "Produce an implementation plan: file paths to create or modify, "
                "key data structures, and a 3-5 step task list. No code blocks needed."
            ) + (
                f"\n\nPrior 'create' output:\n{prior_outputs.get('create', '')[:800]}"
                if prior_outputs.get("create") else ""
            )
        if phase == "qa":
            return base + (
                "Produce a test plan with 4-6 e2e scenarios in Given/When/Then form, "
                "covering happy paths and the most likely failure modes."
            ) + (
                f"\n\nDev plan:\n{prior_outputs.get('dev', '')[:600]}"
                if prior_outputs.get("dev") else ""
            )
        if phase == "review":
            return base + (
                "Review the dev plan and test plan above. Reply with a one-line "
                "verdict (PASS or FAIL) followed by 2-3 bullet findings."
            ) + (
                f"\n\nDev plan:\n{prior_outputs.get('dev', '')[:600]}\n"
                f"\nQA plan:\n{prior_outputs.get('qa', '')[:600]}"
                if prior_outputs.get("dev") else ""
            )
        return base

    def _build_dev_retry_prompt(
        self, story_meta: dict, epic_path: Path,
        prior_outputs: dict, review_findings: str,
    ) -> str:
        return (
            f"The previous dev plan failed code review. Revise it to address the "
            f"findings below. Keep the same format as before (file paths, data "
            f"structures, 3-5 task list). Limit to ~250 words.\n\n"
            f"Review findings:\n{review_findings[:1000]}\n\n"
            f"Previous dev plan:\n{prior_outputs.get('dev', '')[:800]}"
        )

    # ----------------------------------------------------------------
    # Emitter — forward to harness broadcaster too.
    # ----------------------------------------------------------------
    def _emit(self, event: HarnessEvent) -> HarnessEvent:
        try:
            self._external_emit(event)
        except Exception:
            pass
        return event
