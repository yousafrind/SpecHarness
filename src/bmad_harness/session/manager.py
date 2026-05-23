from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Awaitable, Callable, Literal, Optional


class ProjectState(Enum):
    INCEPTION      = "inception"
    SPECIFICATION  = "specification"
    DECOMPOSITION  = "decomposition"
    IMPLEMENTATION = "implementation"


@dataclass
class StepResult:
    status: Literal["pending_approval", "awaiting_input", "complete", "error"]
    artifact: str
    artifact_type: str
    prompt_for_user: str
    session_id: Optional[str] = None
    run_id: Optional[str] = None


_STATE_SKILL: dict[ProjectState, str] = {
    ProjectState.INCEPTION:      "bmad-brainstorming",
    ProjectState.SPECIFICATION:  "bmad-prd",
    ProjectState.DECOMPOSITION:  "bmad-create-epics-and-stories",
    ProjectState.IMPLEMENTATION: "__implementation__",
}

_STATE_ARTIFACT_TYPE: dict[ProjectState, str] = {
    ProjectState.INCEPTION:      "brief_idea",
    ProjectState.SPECIFICATION:  "prd",
    ProjectState.DECOMPOSITION:  "epics_stories",
    ProjectState.IMPLEMENTATION: "implementation_plan",
}

_STATE_PROMPT: dict[ProjectState, str] = {
    ProjectState.INCEPTION:     "Review the brainstormed ideas. Approve to proceed to Specification, or reject with feedback.",
    ProjectState.SPECIFICATION: "Review the PRD. Approve to proceed to Decomposition, or reject with feedback.",
    ProjectState.DECOMPOSITION: "Review epics and stories. Approve to begin Implementation, or reject with feedback.",
    ProjectState.IMPLEMENTATION: "Implementation phase is active.",
}

_TRANSITIONS: dict[ProjectState, ProjectState] = {
    ProjectState.INCEPTION:      ProjectState.SPECIFICATION,
    ProjectState.SPECIFICATION:  ProjectState.DECOMPOSITION,
    ProjectState.DECOMPOSITION:  ProjectState.IMPLEMENTATION,
    ProjectState.IMPLEMENTATION: ProjectState.IMPLEMENTATION,
}


class ProjectSessionManager:
    """State-machine wrapper around SkillRunner.

    Drives a project through four states: INCEPTION → SPECIFICATION →
    DECOMPOSITION → IMPLEMENTATION. Each state runs exactly one BMAD skill,
    collects its streamed output, and returns a StepResult awaiting the
    caller's approve/reject decision.
    """

    def __init__(
        self,
        project: Any,
        runner: Any,
        db: Any,
        provider: Any = None,
        end_session: Optional[Callable[[str], Awaitable[None]]] = None,
        orchestrator: Any = None,
    ) -> None:
        self.project = project
        self.runner = runner
        self.provider = provider
        self.orchestrator = orchestrator
        self.db = db
        self._end_session = end_session
        self._state: ProjectState = ProjectState.INCEPTION
        self._context: dict = {}
        self._last_result: Optional[StepResult] = None
        # session_id of the most-recent collected skill run (for tests / UI)
        self.last_session_id: Optional[str] = None

    @property
    def state(self) -> ProjectState:
        return self._state

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def step(
        self,
        user_input: str,
        feedback: Optional[str] = None,
    ) -> StepResult:
        """Advance the current state using *user_input*.

        If *feedback* is provided it is prepended to the input so the LLM
        knows it is a corrective revision.
        """
        combined_input = (
            f"[Feedback from review: {feedback}]\n\n{user_input}"
            if feedback
            else user_input
        )

        dispatch = {
            ProjectState.INCEPTION:      self._run_inception,
            ProjectState.SPECIFICATION:  self._run_specification,
            ProjectState.DECOMPOSITION:  self._run_decomposition,
            ProjectState.IMPLEMENTATION: self._run_implementation,
        }
        result = await dispatch[self._state](combined_input)
        self._last_result = result
        return result

    async def approve(self) -> StepResult:
        """Accept the last artifact and advance to the next state."""
        self._state = _TRANSITIONS[self._state]
        return StepResult(
            status="awaiting_input",
            artifact="",
            artifact_type="state_change",
            prompt_for_user=f"Ready for {self._state.value}. What would you like to do?",
        )

    async def reject(self, feedback: str) -> StepResult:
        """Reject the last artifact; re-run the current state with feedback."""
        return await self.step(user_input=feedback, feedback=feedback)

    # ------------------------------------------------------------------
    # State handlers
    # ------------------------------------------------------------------

    async def _run_inception(self, combined_input: str) -> StepResult:
        artifact = await self._collect_skill(
            _STATE_SKILL[ProjectState.INCEPTION], combined_input
        )
        self._context["brief_idea"] = artifact
        return StepResult(
            status="pending_approval",
            artifact=artifact,
            artifact_type="brief_idea",
            prompt_for_user=_STATE_PROMPT[ProjectState.INCEPTION],
        )

    async def _run_specification(self, combined_input: str) -> StepResult:
        artifact = await self._collect_skill(
            _STATE_SKILL[ProjectState.SPECIFICATION], combined_input
        )
        self._context["prd"] = artifact
        return StepResult(
            status="pending_approval",
            artifact=artifact,
            artifact_type="prd",
            prompt_for_user=_STATE_PROMPT[ProjectState.SPECIFICATION],
        )

    async def _run_decomposition(self, combined_input: str) -> StepResult:
        artifact = await self._collect_skill(
            _STATE_SKILL[ProjectState.DECOMPOSITION], combined_input
        )
        self._context["epics_stories"] = artifact
        return StepResult(
            status="pending_approval",
            artifact=artifact,
            artifact_type="epics_stories",
            prompt_for_user=_STATE_PROMPT[ProjectState.DECOMPOSITION],
        )

    async def _run_implementation(self, combined_input: str) -> StepResult:
        # Orchestrator not yet built — stub returns immediately.
        return StepResult(
            status="complete",
            artifact=(
                "Implementation phase started. "
                "Use the Sprint Board to manage story runs."
            ),
            artifact_type="implementation_plan",
            prompt_for_user=_STATE_PROMPT[ProjectState.IMPLEMENTATION],
        )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    async def _collect_skill(self, skill_id: str, initial_input: str) -> str:
        """Run a skill via the runner, collect streamed tokens for one round,
        then cleanly terminate the runner so the session row goes to a stable
        state and the input queue is drained."""
        if self.provider is None:
            raise RuntimeError(
                "ProjectSessionManager has no LLM provider. "
                "Pass provider=... when constructing it (or use Harness.get_session_manager)."
            )

        from ..events import AwaitingInput, ErrorEvent, SkillStarted, StreamToken

        tokens: list[str] = []
        session_id: Optional[str] = None
        gen = self.runner.run(
            skill_id=skill_id,
            project=self.project,
            provider=self.provider,
            initial_input=initial_input,
        )
        try:
            async for event in gen:
                if isinstance(event, SkillStarted):
                    session_id = event.session_id
                    self.last_session_id = session_id
                elif isinstance(event, StreamToken):
                    tokens.append(event.token)
                elif isinstance(event, AwaitingInput):
                    # One round collected. Tell the runner to exit cleanly.
                    if session_id and self._end_session is not None:
                        await self._end_session(session_id)
                    else:
                        # Fallback: drop into queue directly via runner.
                        from .runner import END_SENTINEL
                        q = self.runner._input_queues.get(session_id) if session_id else None
                        if q is not None:
                            await q.put(END_SENTINEL)
                elif isinstance(event, ErrorEvent):
                    raise RuntimeError(f"Skill error: {event.message}")
        finally:
            # Drain any remaining events so the generator finalizes.
            try:
                async for _ in gen:
                    pass
            except Exception:
                pass

        return "".join(tokens)
