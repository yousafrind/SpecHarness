from __future__ import annotations

from typing import Optional

from nicegui import ui

from .pages.chat import render_chat
from .pages.sprint_board import render_sprint_board
from .pages.agent_feed import render_agent_feed


def create_app(harness, project_name: Optional[str] = None) -> None:
    """Register the NiceGUI page on the running app.

    Call this BEFORE `ui.run()` (Harness.start_ui does both)."""

    @ui.page("/")
    async def index(project: str = ""):
        # Resolve project context. URL query param > CLI flag > first project.
        all_projects = await harness.list_projects()
        active_project = None
        selected_name = project or project_name
        if selected_name:
            for p in all_projects:
                if p.name == selected_name:
                    active_project = p
                    break
        if active_project is None:
            active_project = all_projects[0] if all_projects else None
        harness.active_project = active_project

        # Header
        with ui.header().classes("bg-gray-900 text-white items-center"):
            ui.label("BMAD Harness").classes("text-xl font-bold")
            ui.space()
            with ui.row().classes("items-center gap-2"):
                ui.label("Project:").classes("text-sm")
                project_names = [p.name for p in all_projects] or ["<none>"]

                def _on_project_change(e):
                    # Navigate to /?project=<name> so the page re-renders.
                    ui.navigate.to(f"/?project={e.value}")

                ui.select(
                    project_names,
                    value=active_project.name if active_project else "<none>",
                    on_change=_on_project_change,
                ).classes("bg-gray-800 text-white min-w-48")
                ui.label("Provider:").classes("text-sm ml-4")
                providers = harness.available_providers or ["<none>"]
                ui.select(
                    providers,
                    value=(active_project.default_provider
                           if active_project and active_project.default_provider in providers
                           else providers[0]),
                ).classes("w-32 bg-gray-800 text-white")

        if not active_project:
            with ui.column().classes("w-full p-8 items-center"):
                ui.label("No project found.").classes("text-lg")
                ui.label(
                    "Create one via the CLI:  bmad-harness project create <name> --source <path>"
                ).classes("text-sm text-gray-500 font-mono")
            return

        # Tabs
        with ui.tabs().classes("w-full") as tabs:
            chat_tab = ui.tab("Chat")
            board_tab = ui.tab("Sprint Board")
            feed_tab = ui.tab("Agent Feed")

        with ui.tab_panels(tabs, value=chat_tab).classes("w-full"):
            with ui.tab_panel(chat_tab):
                render_chat(harness, active_project)
            with ui.tab_panel(board_tab):
                render_sprint_board(harness, active_project)
            with ui.tab_panel(feed_tab):
                render_agent_feed(harness, active_project)
