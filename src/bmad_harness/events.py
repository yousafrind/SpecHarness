from __future__ import annotations

from dataclasses import dataclass


@dataclass
class HarnessEvent:
    """Base class for harness events."""


@dataclass
class SkillStarted(HarnessEvent):
    session_id: str
    skill_id: str
    skill_name: str


@dataclass
class StreamToken(HarnessEvent):
    session_id: str
    token: str


@dataclass
class ReasoningToken(HarnessEvent):
    """Emitted for chain-of-thought / reasoning_content chunks from models
    that expose them separately (e.g. deepseek-reasoner). Useful for a
    'thinking…' indicator in the UI."""
    session_id: str
    token: str


@dataclass
class AwaitingInput(HarnessEvent):
    session_id: str
    last_response: str


@dataclass
class SkillComplete(HarnessEvent):
    session_id: str


@dataclass
class ErrorEvent(HarnessEvent):
    message: str
    session_id: str | None = None


# ---- automator events ----

@dataclass
class ComplexityMatrixReady(HarnessEvent):
    run_id: str
    stories: list  # list of dicts: {storyId, title, complexity, score}


@dataclass
class StoryStarted(HarnessEvent):
    run_id: str
    story_run_id: str
    story_id: str
    title: str


@dataclass
class StoryComplete(HarnessEvent):
    run_id: str
    story_run_id: str
    story_id: str


@dataclass
class StoryFailed(HarnessEvent):
    run_id: str
    story_run_id: str
    story_id: str
    reason: str


@dataclass
class PhaseStarted(HarnessEvent):
    story_run_id: str
    phase: str  # 'create' | 'dev' | 'qa' | 'review'
    skill_id: str
    attempt: int = 1


@dataclass
class PhaseComplete(HarnessEvent):
    story_run_id: str
    phase: str
    skill_id: str
    output_summary: str
    duration_ms: int
    status: str = "complete"


@dataclass
class DecisionRequired(HarnessEvent):
    run_id: str
    story_run_id: str | None
    decision_id: str
    question: str
    options: list


@dataclass
class RunComplete(HarnessEvent):
    run_id: str
    stories_complete: int
    stories_failed: int


@dataclass
class RunFailed(HarnessEvent):
    run_id: str
    reason: str
