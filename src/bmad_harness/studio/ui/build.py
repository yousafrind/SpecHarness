"""Build tab — sprint-style kanban of story runs.

Reads from harness.list_story_runs() and renders cards by status.
A 'Start a build run' button writes the project's Stories doc to an
epic file and triggers harness.run_automator() in the background."""

from __future__ import annotations

import asyncio
from pathlib import Path

from nicegui import ui

from ..repository import DocumentRepository


_COLUMNS = (
    ("queued",   "To do",      "border-slate-600"),
    ("running",  "Building",   "border-blue-500"),
    ("complete", "Done",       "border-green-500"),
    ("failed",   "Stuck",      "border-red-500"),
)

_PHASE_LABEL = {
    "create": "writing spec",
    "dev":    "drafting plan",
    "qa":     "drafting tests",
    "review": "reviewing",
}


def render_build(harness, project, studio) -> None:
    state: dict = {"columns": {}, "task": None}

    with ui.element("div").style(
        "display:flex;flex-direction:column;width:100%;height:100%;"
        "padding:16px;gap:12px;overflow-y:auto;background:#020617;"
    ):
        # Header
        with ui.element("div").style(
            "display:flex;align-items:center;gap:12px;flex:none;"
        ):
            ui.label("Build runs").classes("text-sm font-semibold text-slate-300")
            ui.label(
                "Each story goes through 4 steps (spec → plan → tests → review). "
                "Source: your Stories document."
            ).classes("text-[10px] text-slate-500 italic")
            ui.element("div").style("flex:1;")
            ui.button(
                "Build 1 story", icon="play_arrow",
                on_click=lambda: asyncio.create_task(_start(harness, project, studio, state, max_stories=1)),
            ).props("dense color=blue-6").classes("text-xs")
            ui.button(
                "Build all", icon="rocket_launch",
                on_click=lambda: asyncio.create_task(_start(harness, project, studio, state, max_stories=None)),
            ).props("dense color=blue-7").classes("text-xs")
            ui.button(
                icon="refresh",
                on_click=lambda: asyncio.create_task(_refresh(harness, project, state)),
            ).props("dense flat").classes("text-xs")

        # Kanban row
        with ui.element("div").style(
            "display:flex;flex-direction:row;gap:12px;width:100%;align-items:stretch;"
        ):
            for status, label, border in _COLUMNS:
                with ui.element("div").classes(
                    f"bg-slate-900/40 border-2 {border} rounded p-3"
                ).style(
                    "flex:1;min-width:0;display:flex;flex-direction:column;gap:8px;"
                ):
                    ui.label(label).classes(
                        "text-[10px] font-bold tracking-widest text-slate-400 uppercase"
                    )
                    state["columns"][status] = ui.column().classes("w-full gap-2")

    asyncio.create_task(_refresh(harness, project, state))


async def _start(harness, project, studio, state, max_stories):
    async with harness.session() as db:
        stories = await DocumentRepository(db).get_by_type(project.id, "epics_stories")
    if stories is None or not stories.content.strip():
        ui.notify(
            "You need an Epics & Stories document first. Click ✨ next to it in the Workspace tab.",
            type="warning",
        )
        return

    # Write the stories doc to an epic markdown file for parse_epic
    epic_dir = (
        Path(project.output_path) / "implementation-artifacts" / "epics"
    )
    epic_dir.mkdir(parents=True, exist_ok=True)
    epic_path = epic_dir / f"stories-v{stories.version}.md"
    epic_path.write_text(stories.content, encoding="utf-8")

    ui.notify(
        f"Starting build run ({'1 story' if max_stories == 1 else 'all stories'})…",
        type="positive",
    )

    async def _drive():
        try:
            async for _ in harness.run_automator(
                epic_path=str(epic_path),
                project_id=project.id,
                max_stories=max_stories,
            ):
                await _refresh(harness, project, state)
        except Exception as e:  # noqa: BLE001
            ui.notify(f"Build run failed: {e}", type="negative")
        finally:
            await _refresh(harness, project, state)

    state["task"] = asyncio.create_task(_drive())


async def _refresh(harness, project, state):
    columns = state.get("columns") or {}
    if not columns:
        return
    runs = await harness.list_story_runs(project.id)
    for status, col in columns.items():
        col.clear()
    if not runs:
        for status, col in columns.items():
            with col:
                ui.label("— none —").classes("text-[10px] text-slate-600 italic")
        return
    for status, col in columns.items():
        filtered = [r for r in runs if r.status == status]
        if not filtered:
            with col:
                ui.label("— none —").classes("text-[10px] text-slate-600 italic")
            continue
        for run in filtered:
            with col:
                with ui.element("div").classes(
                    "w-full p-2 rounded bg-slate-800 border border-slate-700"
                ):
                    ui.label(run.story_title or "(untitled)").classes(
                        "text-[11px] font-semibold text-slate-200"
                    )
                    sub = _PHASE_LABEL.get(run.current_phase, run.current_phase or "")
                    ui.label(sub).classes("text-[10px] text-slate-400")
                    with ui.element("div").style("display:flex;gap:4px;margin-top:4px;"):
                        ui.label(run.complexity).classes(
                            "text-[9px] bg-slate-700 text-slate-300 px-1.5 py-0.5 rounded"
                        )
                        if run.review_attempts:
                            ui.label(f"retry x{run.review_attempts}").classes(
                                "text-[9px] bg-yellow-900/60 text-yellow-300 px-1.5 py-0.5 rounded"
                            )
