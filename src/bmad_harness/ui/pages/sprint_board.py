from __future__ import annotations

import asyncio
from pathlib import Path

from nicegui import ui


def render_sprint_board(harness, project) -> None:
    """Kanban-style story-run board, plus an epic list with Run buttons.

    Now wired to AutomatorOrchestrator (Phase 7). Run buttons kick off the
    orchestrator in a background task; story runs populate the kanban as
    they advance through phases."""

    output_path = Path(project.output_path)
    epics_dir = output_path / "implementation-artifacts" / "epics"

    state: dict = {"running_task": None}

    with ui.column().classes("w-full p-4 gap-4"):
        ui.label("Story runs").classes("text-lg font-bold")

        kanban_row = ui.row().classes("w-full gap-4 items-start")
        col_containers: dict[str, "ui.column"] = {}

        with kanban_row:
            for status in ("queued", "running", "complete", "failed"):
                with ui.column().classes(
                    "min-w-64 bg-gray-100 p-3 rounded border border-gray-300 flex-1"
                ) as col:
                    ui.label(status.title()).classes("font-bold text-sm uppercase tracking-wider")
                    ui.separator()
                    col_containers[status] = ui.column().classes("w-full gap-2")

        async def refresh_kanban():
            # Clear all columns
            for c in col_containers.values():
                c.clear()
            runs = await harness.list_story_runs(project.id)
            if not runs:
                for status, c in col_containers.items():
                    with c:
                        ui.label("— none —").classes("text-xs text-gray-500 italic")
                return
            for status, c in col_containers.items():
                filtered = [r for r in runs if r.status == status]
                if not filtered:
                    with c:
                        ui.label("— none —").classes("text-xs text-gray-500 italic")
                    continue
                for run in filtered:
                    with c:
                        with ui.card().classes("w-full p-2"):
                            ui.label(run.story_title).classes("text-xs font-semibold")
                            ui.label(f"phase: {run.current_phase}").classes("text-xs")
                            with ui.row().classes("gap-1 items-center"):
                                ui.badge(run.complexity).classes("text-xs")
                                if run.review_attempts:
                                    ui.badge(f"retry x{run.review_attempts}").classes("text-xs")
                            if run.branch_name:
                                ui.label(run.branch_name).classes("text-xs font-mono text-gray-500")

        ui.button("Refresh", on_click=refresh_kanban).classes("text-xs")
        # initial paint
        asyncio.create_task(refresh_kanban())

        ui.separator()
        ui.label("Epics").classes("text-lg font-bold")
        ui.markdown(
            f"Epic markdown files live under `{epics_dir}`."
        ).classes("text-xs text-gray-500 font-mono")

        if not epics_dir.exists():
            ui.label("epics/ directory does not exist yet.").classes(
                "text-sm text-gray-500"
            )
            return

        epic_files = sorted(epics_dir.glob("*.md"))
        if not epic_files:
            ui.label("No epics found in this project yet.").classes("text-sm text-gray-500")
            return

        async def run_epic(epic_path: Path, max_stories: int):
            if state["running_task"] and not state["running_task"].done():
                ui.notify("An automator run is already in progress.", type="warning")
                return
            ui.notify(f"Starting automator on {epic_path.name} ({max_stories} story)…")

            async def _drive():
                try:
                    async for _event in harness.run_automator(
                        epic_path=str(epic_path),
                        project_id=project.id,
                        max_stories=max_stories,
                    ):
                        # Events are broadcast via harness.on_event, the Agent
                        # Feed shows them. We just refresh the kanban
                        # periodically as state advances.
                        await refresh_kanban()
                except Exception as e:  # noqa: BLE001
                    ui.notify(f"Automator failed: {e}", type="negative")
                finally:
                    await refresh_kanban()
                    ui.notify("Automator run finished.", type="positive")

            state["running_task"] = asyncio.create_task(_drive())

        for f in epic_files:
            with ui.card().classes("w-full"):
                with ui.row().classes("items-center w-full gap-3"):
                    ui.label(f.stem).classes("font-mono text-sm flex-1")
                    ui.label(f"{f.stat().st_size} bytes").classes("text-xs text-gray-500")
                    ui.button(
                        "Run 1 story",
                        on_click=lambda ff=f: run_epic(ff, max_stories=1),
                    ).classes("bg-blue-500 text-white text-xs")
                    ui.button(
                        "Run all",
                        on_click=lambda ff=f: run_epic(ff, max_stories=None),
                    ).classes("bg-blue-700 text-white text-xs")
