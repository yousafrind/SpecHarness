"""Studio entry — registers the NiceGUI page. Two tabs (Workspace / Graph)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Optional

from nicegui import ui

from .workspace import render_workspace
from .graph import render_graph
from .build import render_build
from .activity import render_activity


def create_studio_app(harness, project_name: Optional[str] = None) -> None:
    """Register the Studio page. Call before ui.run()."""

    @ui.page("/")
    async def index(project: str = ""):
        # ----- pick project -----
        all_projects = await harness.list_projects()
        selected = project or project_name
        active = None
        if selected:
            for p in all_projects:
                if p.name == selected:
                    active = p
                    break
        if active is None and all_projects:
            active = all_projects[0]

        # ----- dark global theme -----
        ui.add_head_html(
            "<style>"
            "body{background:#0f172a;color:#e2e8f0;}"
            ".q-page{background:#0f172a;}"
            ".q-tab__label{font-size:11px;font-weight:600;letter-spacing:.5px;}"
            "</style>"
        )

        # ===== header =====
        with ui.header().classes(
            "bg-slate-900 border-b border-slate-800 items-center px-4 py-2"
        ).style("min-height:48px;"):
            ui.label("✨ Studio").classes(
                "text-base font-semibold tracking-wide text-slate-100"
            )
            ui.space()
            with ui.row().classes("items-center gap-2"):
                if all_projects:
                    ui.select(
                        [p.name for p in all_projects],
                        value=active.name if active else None,
                        on_change=lambda e: ui.navigate.to(f"/?project={e.value}"),
                    ).props("dense outlined dark color=blue-4").classes("min-w-44 text-xs")
                else:
                    ui.label("no project").classes("text-xs italic text-slate-500")

                async def make_project():
                    name = (new_name.value or "").strip()
                    src = (new_src.value or "").strip()
                    if not name:
                        ui.notify("name required", type="warning")
                        return
                    src_path = Path(src) if src else (
                        harness.storage / "projects" / name / "_source"
                    )
                    src_path.mkdir(parents=True, exist_ok=True)
                    p = await harness.create_project(name, source_path=str(src_path))
                    ui.navigate.to(f"/?project={p.name}")

                with ui.row().classes("ml-4 gap-1 items-center"):
                    new_name = ui.input(placeholder="project name").props(
                        "dense outlined dark"
                    ).classes("text-xs").style("width:140px;")
                    new_src = ui.input(placeholder="source dir (optional)").props(
                        "dense outlined dark"
                    ).classes("text-xs").style("width:180px;")
                    ui.button("+ New", on_click=make_project).props(
                        "dense flat color=blue-5"
                    ).classes("text-xs")

        # ===== body =====
        if active is None:
            with ui.column().classes("w-full h-screen items-center justify-center gap-3"):
                ui.label("✨").classes("text-4xl")
                ui.label("No projects yet").classes("text-lg text-slate-400")
                ui.label("Use the + New button at the top to create one.").classes(
                    "text-xs text-slate-500"
                )
            return

        harness.active_project = active
        studio = await harness.get_studio(active.id)

        with ui.tabs().classes(
            "w-full bg-slate-900 border-b border-slate-800"
        ).props("dense indicator-color=blue-4 active-color=white") as tabs:
            workspace_tab = ui.tab("Workspace")
            graph_tab = ui.tab("Document Graph")
            build_tab = ui.tab("Build")
            activity_tab = ui.tab("Activity")

        with ui.tab_panels(tabs, value=workspace_tab).classes(
            "w-full bg-slate-950"
        ).style("height:calc(100vh - 96px);"):
            with ui.tab_panel(workspace_tab).classes("p-0").style(
                "padding:0;height:100%;"
            ):
                render_workspace(harness, active, studio)
            with ui.tab_panel(graph_tab).classes("p-0").style(
                "padding:0;height:100%;"
            ):
                render_graph(harness, active, studio)
            with ui.tab_panel(build_tab).classes("p-0").style(
                "padding:0;height:100%;"
            ):
                render_build(harness, active, studio)
            with ui.tab_panel(activity_tab).classes("p-0").style(
                "padding:0;height:100%;"
            ):
                render_activity(harness, active, studio)
