"""Activity tab — live log of what the system is doing.

Subscribes to harness.on_event() and renders human-readable lines.
Filters out the noisy per-token events; shows milestones only."""

from __future__ import annotations

from datetime import datetime

from nicegui import ui

from ...events import (
    AwaitingInput,
    ComplexityMatrixReady,
    ErrorEvent,
    PhaseComplete,
    PhaseStarted,
    RunComplete,
    RunFailed,
    SkillStarted,
    StoryComplete,
    StoryFailed,
    StoryStarted,
)
from ..events import (
    DocEdited,
    DocError,
    DocGenerating,
    DocNeedsRevision,
    DocReady,
)


# Map BMAD skill canonical ids to user-facing labels
_SKILL_LABEL = {
    "bmad-market-research":  "researching the market",
    "bmad-domain-research":  "researching the domain",
    "bmad-product-brief":    "drafting the product brief",
    "bmad-prd":              "drafting the PRD",
    "bmad-create-architecture":  "drafting the architecture",
    "bmad-create-epics-and-stories": "drafting epics & stories",
    "bmad-create-ux-design": "drafting the UX design",
    "bmad-create-story":     "writing the story spec",
    "bmad-dev-story":        "drafting the implementation plan",
    "bmad-qa-generate-e2e-tests": "drafting the test plan",
    "bmad-code-review":      "reviewing the code",
}

_PHASE_LABEL = {
    "create": "spec",
    "dev":    "plan",
    "qa":     "tests",
    "review": "review",
}


def render_activity(harness, project, studio) -> None:
    with ui.element("div").style(
        "display:flex;flex-direction:column;width:100%;height:100%;"
        "padding:16px;gap:12px;background:#020617;"
    ):
        # Header
        with ui.element("div").style(
            "display:flex;align-items:center;gap:12px;flex:none;"
        ):
            ui.label("Activity").classes("text-sm font-semibold text-slate-300")
            ui.label(
                "Live feed of what the AI is doing across all tabs."
            ).classes("text-[10px] text-slate-500 italic")
            ui.element("div").style("flex:1;")
            clear_btn = ui.button(icon="clear_all").props(
                "dense flat color=slate-3"
            ).classes("text-xs")

        # Log
        log = ui.log(max_lines=2000).classes(
            "w-full font-mono text-[11px] text-emerald-300 bg-slate-900/60 "
            "border border-slate-800 rounded p-3"
        ).style("flex:1;min-height:0;")

        clear_btn.on("click", lambda: log.clear())

        def _emit(line: str) -> None:
            log.push(f"{datetime.now().strftime('%H:%M:%S')}  {line}")

        # Subscribe to harness-wide events (skill runs, automator events, errors).
        def _on_harness_event(event) -> None:
            if isinstance(event, SkillStarted):
                label = _SKILL_LABEL.get(event.skill_id, event.skill_id)
                _emit(f"started — {label}")
            elif isinstance(event, AwaitingInput):
                pass  # too noisy in raw form
            elif isinstance(event, StoryStarted):
                _emit(f"build — story {event.story_id}: {event.title}")
            elif isinstance(event, ComplexityMatrixReady):
                _emit(f"build — {len(event.stories)} story(s) loaded")
            elif isinstance(event, PhaseStarted):
                phase = _PHASE_LABEL.get(event.phase, event.phase)
                _emit(f"  • {phase} (try {event.attempt})")
            elif isinstance(event, PhaseComplete):
                phase = _PHASE_LABEL.get(event.phase, event.phase)
                _emit(f"  • {phase} done ({event.duration_ms} ms, {event.status})")
            elif isinstance(event, StoryComplete):
                _emit(f"build — story {event.story_id} complete")
            elif isinstance(event, StoryFailed):
                _emit(f"build — story {event.story_id} FAILED: {event.reason}")
            elif isinstance(event, RunComplete):
                _emit(
                    f"build run done — {event.stories_complete} built, "
                    f"{event.stories_failed} failed"
                )
            elif isinstance(event, RunFailed):
                _emit(f"build run FAILED: {event.reason}")
            elif isinstance(event, ErrorEvent):
                _emit(f"ERROR: {event.message}")

        # Subscribe to Studio events too (per-doc generation, edits)
        def _on_studio_event(event) -> None:
            if isinstance(event, DocGenerating):
                _emit(f"started — {event.title}")
            elif isinstance(event, DocReady):
                _emit(f"finished — {event.title}")
            elif isinstance(event, DocError):
                _emit(f"failed — {event.title}: {event.message}")
            elif isinstance(event, DocEdited):
                _emit(f"saved — you edited {event.title}")
            elif isinstance(event, DocNeedsRevision):
                _emit(
                    f"stale — {event.title} marked outdated (upstream: {event.upstream_title})"
                )

        harness.on_event(_on_harness_event)

        # subscribe to studio events in a background task
        import asyncio

        async def _drain_studio_events():
            async for ev in studio.subscribe():
                _on_studio_event(ev)

        asyncio.create_task(_drain_studio_events())

        _emit("activity log ready — subscribed to system events.")
