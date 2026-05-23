"""Workspace tab — chat | doc tree | doc editor."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from typing import Optional

from nicegui import ui

from ..events import (
    ChatMessage,
    ChatThinking,
    DocEdited,
    DocError,
    DocGenerating,
    DocNeedsRevision,
    DocReady,
    DocStreamToken,
    DraftActiveChanged,
)
from ..phases import BMAD_PHASES, get_phase_for_doc_type
from ..repository import (
    DOC_STATUS_COMPLETE,
    DOC_STATUS_ERROR,
    DOC_STATUS_GENERATING,
    DOC_STATUS_NEEDS_REVISION,
    DocumentRepository,
    StudioMessageRepository,
)


# Phase color tokens (Tailwind)
_PHASE_TEXT = {
    "blue":   "text-blue-400",
    "purple": "text-purple-400",
    "amber":  "text-amber-400",
    "green":  "text-green-400",
}


def render_workspace(harness, project, studio) -> None:
    """Three-pane: chat | tree | editor. Shares per-page state."""
    # Per-page session state
    state: dict = {
        "active_doc_id": None,
        "active_doc": None,        # full Document object
        "documents": [],           # cached list
        "doc_tree_container": None,
        "messages_container": None,
        "editor_view": None,       # ui.markdown
        "editor_edit": None,       # ui.textarea
        "editor_edit_mode": False,
        "active_doc_label": None,
        "thinking_label": None,
        "doc_streaming_buf": [],
        "doc_streaming_md": None,
    }

    # 3-pane horizontal split. NiceGUI's ui.row provides display:flex
    # automatically; children stretch by default. Each pane sets its own
    # flex-1 / fixed widths, and `min-h-0` + `flex-col` propagates height.
    with ui.row().classes(
        "no-wrap items-stretch w-full"
    ).style("height:100%;gap:0;margin:0;padding:0;"):
        # LEFT: CHAT
        with ui.column().classes(
            "no-wrap border-r border-slate-800 bg-slate-900/40"
        ).style(
            "width:40%;min-width:380px;height:100%;gap:0;padding:0;margin:0;"
        ):
            _render_chat(harness, project, studio, state)

        # MIDDLE: DOC TREE
        with ui.column().classes(
            "no-wrap border-r border-slate-800 bg-slate-900/30 overflow-y-auto"
        ).style(
            "width:240px;min-width:220px;height:100%;gap:0;padding:0;margin:0;"
        ):
            _render_doc_tree(harness, project, studio, state)

        # RIGHT: EDITOR
        with ui.column().classes(
            "no-wrap bg-slate-950"
        ).style(
            "flex:1 1 0;min-width:0;height:100%;gap:0;padding:0;margin:0;"
        ):
            _render_editor(harness, project, studio, state)

    # Install the auto-scroll-to-bottom JS once per page.
    ui.add_body_html(f"<script>{_AUTOSCROLL_JS}</script>")

    # Start the studio event consumer for this UI page
    asyncio.create_task(_drain_studio_events(harness, project, studio, state))
    # Initial load
    asyncio.create_task(_initial_load(harness, project, studio, state))


# ============================================================================
# CHAT
# ============================================================================

def _render_chat(harness, project, studio, state):
    # Header (fixed)
    with ui.row().classes(
        "no-wrap items-center w-full px-4 py-3 bg-gradient-to-r "
        "from-slate-800 to-slate-900 border-b border-slate-700"
    ).style("flex:0 0 auto;gap:8px;margin:0;"):
        ui.label("✨").classes("text-base")
        with ui.column().classes("gap-0").style("gap:0;padding:0;"):
            ui.label("AI Collaborator").classes(
                "text-xs font-bold text-white leading-tight"
            )
            ui.label("Ask anything about your project").classes(
                "text-[10px] text-slate-400 leading-tight"
            )

    # Active doc context banner (fixed; hidden when no active doc)
    state["active_doc_label"] = ui.label("").classes(
        "w-full px-3 py-1.5 bg-slate-800/60 border-b border-slate-700/60 "
        "text-[10px] text-slate-400 hidden"
    ).style("flex:0 0 auto;")

    # Drafting-in-progress banner with cancel button.
    with ui.row().classes(
        "no-wrap w-full px-3 py-1.5 bg-amber-900/40 border-b border-amber-700/50 "
        "items-center gap-2 hidden"
    ).style("flex:0 0 auto;") as draft_banner:
        ui.icon("edit_note").classes("text-amber-300 text-xs")
        draft_label = ui.label("").classes("text-[11px] text-amber-200 flex-1")
        async def do_cancel():
            await studio.cancel_active_draft()
        ui.button("Cancel", on_click=do_cancel).props(
            "dense flat color=amber-3"
        ).classes("text-[10px]")
    state["draft_banner"] = draft_banner
    state["draft_label"] = draft_label

    # Messages scroll area (grows) — plain div with native overflow so the
    # browser's scrollbar is always visible.
    scroll = ui.element("div").classes("w-full bmad-scroll").style(
        "flex:1 1 0;min-height:0;background:transparent;overflow-y:auto;"
    )
    with scroll:
        state["messages_container"] = ui.column().classes("w-full p-3 gap-3")
    state["chat_scroll"] = scroll

    # Thinking indicator (fixed; reserves a line)
    state["thinking_label"] = ui.label("").classes(
        "w-full px-3 py-1 text-[10px] text-purple-300 italic"
    ).style("flex:0 0 auto;min-height:1.25rem;")

    # Input (fixed at bottom)
    with ui.row().classes(
        "no-wrap items-center w-full p-3 border-t border-slate-800 bg-slate-900/40"
    ).style("flex:0 0 auto;gap:8px;margin:0;"):
        chat_input = ui.input(placeholder="What's on your mind?").props(
            "dense outlined dark"
        ).classes("text-xs").style("flex:1 1 0;")

        async def do_send():
            text = (chat_input.value or "").strip()
            if not text:
                return
            chat_input.value = ""
            await studio.send_chat_message(text, active_doc_id=state.get("active_doc_id"))

        chat_input.on("keydown.enter", do_send)
        ui.button(icon="send", on_click=do_send).props("dense round color=blue-6")

    state["chat_input"] = chat_input


# ============================================================================
# DOC TREE
# ============================================================================

def _render_doc_tree(harness, project, studio, state):
    with ui.column().classes("px-3 py-3 border-b border-slate-800"):
        ui.label("SPEC DOCUMENTS").classes(
            "text-[10px] font-bold text-slate-500 tracking-widest"
        )

    state["doc_tree_container"] = ui.column().classes("flex-1 gap-0 px-2 py-2 w-full")


async def _refresh_doc_tree(harness, project, studio, state):
    container = state.get("doc_tree_container")
    if container is None:
        return
    container.clear()
    docs = state.get("documents", [])
    docs_by_type = {d.doc_type: d for d in docs}
    # Fetch open-question counts per doc_type so we can show a badge
    try:
        oq_counts = await studio.open_question_counts()
    except Exception:
        oq_counts = {}

    with container:
        for phase in BMAD_PHASES:
            color_text = _PHASE_TEXT.get(phase.color, "text-slate-400")
            completed = sum(
                1 for d in phase.documents
                if docs_by_type.get(d.type) and docs_by_type[d.type].status == DOC_STATUS_COMPLETE
            )

            with ui.row().classes(
                "w-full items-center justify-between px-2 py-1.5 hover:bg-slate-800/50 rounded"
            ):
                ui.label(f"{phase.agent_icon} {phase.short_label}").classes(
                    f"text-[11px] font-bold {color_text}"
                )
                ui.label(f"{completed}/{len(phase.documents)}").classes(
                    "text-[9px] text-slate-500"
                )

            for doc_def in phase.documents:
                doc = docs_by_type.get(doc_def.type)
                status = doc.status if doc else None
                is_active = doc and doc.id == state.get("active_doc_id")

                bg = "bg-blue-500/15 border border-blue-500/30" if is_active else "hover:bg-slate-800/60"

                with ui.row().classes(
                    f"w-full items-center gap-1.5 px-2 py-1 mx-1 my-0.5 rounded {bg}"
                ).style("cursor:pointer;") as row:
                    # status icon
                    if status == DOC_STATUS_GENERATING:
                        icon, color = "hourglass_top", "text-yellow-400 animate-spin"
                    elif status == DOC_STATUS_NEEDS_REVISION:
                        icon, color = "warning", "text-amber-400"
                    elif status == DOC_STATUS_COMPLETE:
                        icon, color = "check_circle", "text-green-400"
                    elif status == DOC_STATUS_ERROR:
                        icon, color = "error", "text-red-400"
                    else:
                        icon, color = "radio_button_unchecked", "text-slate-600"
                    ui.icon(icon).classes(f"text-xs {color}")

                    label_color = (
                        "text-amber-300" if status == DOC_STATUS_NEEDS_REVISION
                        else "text-slate-200" if status == DOC_STATUS_COMPLETE
                        else "text-yellow-400" if status == DOC_STATUS_GENERATING
                        else "text-red-400" if status == DOC_STATUS_ERROR
                        else "text-slate-500"
                    )
                    ui.label(doc_def.label).classes(
                        f"text-[11px] truncate flex-1 {label_color}"
                    ).style("max-width:140px;")

                    n_open = oq_counts.get(doc_def.type, 0)
                    if n_open:
                        ui.label(f"{n_open}").classes(
                            "text-[9px] bg-blue-500/30 text-blue-200 px-1.5 py-0.5 rounded-full"
                        ).tooltip(f"{n_open} open question(s)")

                    if status == DOC_STATUS_NEEDS_REVISION:
                        ui.label("outdated").classes(
                            "text-[8px] bg-amber-900/60 text-amber-400 px-1 py-0.5 rounded"
                        )

                    # Sparkles button (only when no doc yet, or on error).
                    # Clicking ✨ immediately kicks off drafting in the
                    # background; the doc tree + editor + activity all
                    # update via the studio event stream.
                    if doc is None or status == DOC_STATUS_ERROR:
                        spark = ui.icon("auto_awesome").classes(
                            "text-xs text-blue-400 hover:text-blue-200"
                        ).style("cursor:pointer;").tooltip(f"Draft {doc_def.label}")
                        spark.on(
                            "click",
                            lambda _e, dt=doc_def.type, lbl=doc_def.label:
                                asyncio.create_task(
                                    _on_sparkle_click(studio, state, dt, lbl)
                                ),
                        )

                # Click row -> select doc (only if exists and is openable)
                def _make_handler(dt):
                    async def _h(_e):
                        doc_now = next(
                            (d for d in state.get("documents", []) if d.doc_type == dt),
                            None,
                        )
                        if doc_now and doc_now.status in (
                            DOC_STATUS_COMPLETE, DOC_STATUS_NEEDS_REVISION,
                        ):
                            await _select_document(harness, studio, state, doc_now.id)
                    return _h
                row.on("click", _make_handler(doc_def.type))


async def _on_sparkle_click(studio, state, doc_type: str, label: str) -> None:
    """Directly trigger drafting of *doc_type*. Doc-tree, editor, and
    activity log all update via studio's event stream."""
    from ..events import ChatMessage as EvChatMessage
    # Show a chat acknowledgement so it feels like the agent decided to act.
    studio._broadcast(EvChatMessage(
        role="agent",
        content=f"Drafting **{label}** now — I'll let you know when it's ready.",
    ))
    try:
        await studio.generate_document(doc_type)
    except ValueError as e:
        ui.notify(f"Can't draft {label}: {e}", type="negative")
    except Exception as e:  # noqa: BLE001
        ui.notify(f"Draft failed: {e}", type="negative")


# ============================================================================
# EDITOR
# ============================================================================

def _render_editor(harness, project, studio, state):
    # Header row (fixed)
    with ui.row().classes(
        "no-wrap items-center w-full px-4 py-2 bg-slate-900/40 border-b border-slate-800"
    ).style("flex:0 0 auto;gap:12px;margin:0;"):
        state["editor_title"] = ui.label("(select a document)").classes(
            "text-sm font-semibold text-slate-300"
        )
        state["editor_status"] = ui.label("").classes("text-[10px] text-slate-500")
        ui.label("").style("flex:1 1 0;")  # spacer
        state["edit_btn"] = ui.button(
            "Edit", icon="edit", on_click=lambda: _toggle_edit(state),
        ).props("dense flat color=slate-3").classes("text-xs")
        state["diff_btn"] = ui.button(
            "Show diff", icon="difference",
            on_click=lambda: _show_diff(state),
        ).props("dense flat color=amber-4").classes("text-xs")
        state["diff_btn"].set_visibility(False)
        state["save_btn"] = ui.button(
            "Save", icon="save",
            on_click=lambda: asyncio.create_task(_save_doc(harness, studio, state)),
        ).props("dense flat color=green-5").classes("text-xs")
        state["save_btn"].set_visibility(False)
        state["generate_btn"] = ui.button(
            "Generate", icon="auto_awesome",
            on_click=lambda: asyncio.create_task(_generate_active(studio, state)),
        ).props("dense flat color=blue-5").classes("text-xs")
        state["generate_btn"].set_visibility(False)

    # Stale banner (fixed, hidden by default)
    state["editor_banner"] = ui.label("").classes(
        "w-full px-4 py-1.5 bg-amber-900/30 border-b border-amber-700/40 "
        "text-[11px] text-amber-300 hidden"
    ).style("flex:0 0 auto;")

    # Body (grows) — markdown view + open-questions cards OR codemirror edit.
    # Plain div with native overflow so the OS scrollbar is always visible.
    with ui.element("div").classes("w-full bmad-scroll").style(
        "flex:1 1 0;min-height:0;background:#020617;overflow-y:auto;"
    ) as scroll:
        # Container that holds the rendered view + inline open-question cards.
        # We hide this whole element in edit mode and show the editor instead.
        with ui.column().classes("w-full m-0 p-0 gap-0") as view_wrap:
            # Inline open-question cards — populated by _refresh_view_questions.
            state["view_questions_container"] = ui.column().classes(
                "w-full max-w-4xl mx-auto px-6 pt-4"
            ).style("gap:8px;")
            state["editor_view"] = ui.markdown("").classes(
                "p-6 prose prose-invert prose-sm max-w-4xl mx-auto text-slate-200"
            )
        state["editor_view_wrap"] = view_wrap

        # The CodeMirror editor — markdown source mode, dark theme, line wrap.
        with ui.column().classes("w-full hidden m-0 p-0 gap-0") as edit_wrap:
            state["editor_cm"] = ui.codemirror(
                value="",
                language="Markdown",
                theme="oneDark",
                line_wrapping=True,
                on_change=lambda e: _on_editor_change(state, e.value),
            ).classes("w-full").style(
                "min-height:60vh;font-size:13px;"
            )
        state["editor_edit_wrap"] = edit_wrap

    # Status bar (always visible at the bottom of the editor pane)
    with ui.row().classes(
        "no-wrap items-center w-full px-4 py-1.5 "
        "bg-slate-900/60 border-t border-slate-800"
    ).style("flex:0 0 auto;gap:12px;font-size:10px;"):
        state["status_version"] = ui.label("").classes("text-slate-500")
        state["status_saved"] = ui.label("").classes("text-slate-500")
        state["status_stale"] = ui.label("").classes("text-amber-400")
        ui.label("").style("flex:1 1 0;")
        state["status_autosave"] = ui.label("").classes("text-slate-600 italic")


def _toggle_edit(state):
    if state.get("active_doc_id") is None:
        return
    state["editor_edit_mode"] = not state["editor_edit_mode"]
    if state["editor_edit_mode"]:
        # Enter edit mode: snapshot current value, swap to CodeMirror.
        view_wrap = state.get("editor_view_wrap")
        edit_wrap = state.get("editor_edit_wrap")
        cm = state.get("editor_cm")
        if view_wrap is None or edit_wrap is None or cm is None:
            return
        view_wrap.classes(add="hidden")
        edit_wrap.classes(remove="hidden")
        # source-of-truth before edits — the currently rendered markdown
        snapshot = state["editor_view"].content
        state["editor_snapshot"] = snapshot
        # Check localStorage for a stashed draft from a prior session
        _restore_autosave_draft(state, snapshot)
        state["save_btn"].set_visibility(True)
        state["diff_btn"].set_visibility(True)
        state["edit_btn"].text = "Cancel"
        state["status_autosave"].set_text("editing…")
    else:
        view_wrap = state.get("editor_view_wrap")
        edit_wrap = state.get("editor_edit_wrap")
        if view_wrap and edit_wrap:
            edit_wrap.classes(add="hidden")
            view_wrap.classes(remove="hidden")
        state["save_btn"].set_visibility(False)
        state["diff_btn"].set_visibility(False)
        state["edit_btn"].text = "Edit"
        state["status_autosave"].set_text("")
        # Clear any draft so re-entering edit mode starts fresh
        _clear_autosave_draft(state)


def _on_editor_change(state, new_value: str) -> None:
    """Fires on every CodeMirror change. Save the draft to localStorage so a
    reload mid-edit doesn't lose work."""
    if not state.get("editor_edit_mode"):
        return
    state["editor_dirty"] = new_value
    state["status_autosave"].set_text("autosaving…")
    _stash_autosave_draft(state, new_value)


def _autosave_key(state) -> str | None:
    doc_id = state.get("active_doc_id")
    return f"bmad-draft-{doc_id}" if doc_id else None


def _stash_autosave_draft(state, value: str) -> None:
    key = _autosave_key(state)
    if not key:
        return
    safe_val = json.dumps(value)
    try:
        ui.run_javascript(
            f"localStorage.setItem({json.dumps(key)}, {safe_val}); "
            f"window.__bmadDraftStashedAt = Date.now();"
        )
        state["status_autosave"].set_text(
            f"draft saved locally · {datetime.now().strftime('%H:%M:%S')}"
        )
    except Exception:
        pass


def _restore_autosave_draft(state, fallback_value: str) -> None:
    """On entering edit mode, restore the unsaved draft (if any) into the
    editor. Otherwise initialise with the current saved value."""
    key = _autosave_key(state)
    cm = state.get("editor_cm")
    if cm is None:
        return
    if not key:
        cm.value = fallback_value
        return
    # We can't read localStorage synchronously from Python. Push a JS shim
    # that loads the value into the editor element directly.
    js = (
        f"(function(){{"
        f"  const raw = localStorage.getItem({json.dumps(key)});"
        f"  if(raw){{"
        f"    try{{"
        f"      const v = JSON.parse(raw);"
        f"      const el = document.getElementById('c{cm.id}');"
        f"      if(el && window.__bmadSetCodeMirror){{"
        f"        window.__bmadSetCodeMirror(el, v);"
        f"      }}"
        f"    }}catch(e){{}}"
        f"  }}"
        f"}})();"
    )
    cm.value = fallback_value
    try:
        ui.run_javascript(js)
    except Exception:
        pass


def _clear_autosave_draft(state) -> None:
    key = _autosave_key(state)
    if not key:
        return
    try:
        ui.run_javascript(f"localStorage.removeItem({json.dumps(key)});")
    except Exception:
        pass


def _show_diff(state) -> None:
    """Open a modal showing a line-by-line diff between the editor's current
    text and the snapshot taken when edit mode started. Added lines green,
    removed lines red and collapsed by default."""
    if not state.get("editor_edit_mode"):
        return
    snapshot = state.get("editor_snapshot", "") or ""
    current = state.get("editor_dirty")
    if current is None:
        cm = state.get("editor_cm")
        current = cm.value if cm else snapshot

    import difflib
    diff = list(difflib.ndiff(
        snapshot.splitlines() or [""],
        current.splitlines() or [""],
    ))
    added = [d[2:] for d in diff if d.startswith("+ ")]
    removed = [d[2:] for d in diff if d.startswith("- ")]

    with ui.dialog() as dialog, ui.card().classes("bg-slate-900").style(
        "min-width:760px;max-width:90vw;max-height:80vh;overflow:auto;"
    ):
        ui.label("Changes since you opened this draft").classes(
            "text-sm font-semibold text-slate-200"
        )
        if not added and not removed:
            ui.label("(no changes yet)").classes("text-xs italic text-slate-500")
        else:
            # Added (green)
            if added:
                ui.label(f"Added · {len(added)} line(s)").classes(
                    "text-[11px] font-bold text-emerald-300 mt-2"
                )
                with ui.column().classes("gap-0").style(
                    "background:rgba(16,185,129,0.08);"
                    "border-left:3px solid #10b981;padding:8px 12px;"
                ):
                    for line in added:
                        ui.label(line or " ").classes(
                            "text-[11px] font-mono text-emerald-200"
                        ).style("white-space:pre-wrap;")

            # Removed (red, collapsed)
            if removed:
                with ui.row().classes("items-center gap-2 mt-3"):
                    ui.label(f"Removed · {len(removed)} line(s)").classes(
                        "text-[11px] font-bold text-rose-300"
                    )
                    expanded = {"shown": False}
                    removed_col = ui.column().classes("hidden gap-0 w-full mt-1").style(
                        "background:rgba(244,63,94,0.08);"
                        "border-left:3px solid #f43f5e;padding:8px 12px;"
                    )
                    with removed_col:
                        for line in removed:
                            ui.label(line or " ").classes(
                                "text-[11px] font-mono text-rose-200 line-through"
                            ).style("white-space:pre-wrap;opacity:0.85;")

                    def toggle():
                        expanded["shown"] = not expanded["shown"]
                        if expanded["shown"]:
                            removed_col.classes(remove="hidden")
                            toggle_btn.text = "Hide removed"
                        else:
                            removed_col.classes(add="hidden")
                            toggle_btn.text = "Show removed"
                    toggle_btn = ui.button("Show removed", on_click=toggle).props(
                        "dense flat color=rose-3"
                    ).classes("text-[10px]")

        with ui.row().classes("w-full justify-end mt-3"):
            ui.button("Close", on_click=dialog.close).props("dense flat").classes("text-xs")
    dialog.open()


async def _save_doc(harness, studio, state):
    doc_id = state.get("active_doc_id")
    if not doc_id:
        return
    cm = state.get("editor_cm")
    new_content = state.get("editor_dirty")
    if new_content is None and cm is not None:
        new_content = cm.value
    if new_content is None:
        return
    try:
        updated = await studio.update_document(doc_id, new_content)
    except Exception as e:  # noqa: BLE001
        ui.notify(f"save failed: {e}", type="negative")
        return
    # Leave edit mode
    state["editor_edit_mode"] = False
    view_wrap = state.get("editor_view_wrap")
    edit_wrap = state.get("editor_edit_wrap")
    if view_wrap and edit_wrap:
        edit_wrap.classes(add="hidden")
        view_wrap.classes(remove="hidden")
    state["editor_view"].set_content(updated.content)
    state["save_btn"].set_visibility(False)
    state["diff_btn"].set_visibility(False)
    state["edit_btn"].text = "Edit"
    _clear_autosave_draft(state)
    state["editor_dirty"] = None
    state["editor_snapshot"] = updated.content
    # Update status bar
    state["status_version"].set_text(f"v{updated.version}")
    state["status_saved"].set_text(f"saved {datetime.now().strftime('%H:%M:%S')}")
    state["status_autosave"].set_text("")
    ui.notify(
        f"Saved v{updated.version}. Downstream docs flagged for rebuild.",
        type="positive",
    )


async def _generate_active(studio, state):
    """Force-regenerate the active document (e.g. when status=needs_revision or error)."""
    doc_id = state.get("active_doc_id")
    doc = next(
        (d for d in state.get("documents", []) if d.id == doc_id), None,
    )
    if not doc:
        return
    try:
        await studio.generate_document(doc.doc_type, replace=True)
    except Exception as e:  # noqa: BLE001
        ui.notify(f"generation failed: {e}", type="negative")


async def _select_document(harness, studio, state, doc_id: str):
    docs = state.get("documents", [])
    doc = next((d for d in docs if d.id == doc_id), None)
    if doc is None:
        return
    state["active_doc_id"] = doc_id
    state["active_doc"] = doc
    state["editor_title"].set_text(doc.title)
    state["editor_status"].set_text(f"v{doc.version} · {doc.status}")
    state["editor_view"].set_content(doc.content or "_(empty)_")
    # Reset edit/view visibility
    view_wrap = state.get("editor_view_wrap")
    edit_wrap = state.get("editor_edit_wrap")
    if view_wrap and edit_wrap:
        view_wrap.classes(remove="hidden")
        edit_wrap.classes(add="hidden")
    state["editor_edit_mode"] = False
    state["edit_btn"].text = "Edit"
    state["save_btn"].set_visibility(False)
    state["diff_btn"].set_visibility(False)
    state["editor_dirty"] = None
    state["editor_snapshot"] = doc.content or ""

    state["generate_btn"].set_visibility(
        doc.status in (DOC_STATUS_NEEDS_REVISION, DOC_STATUS_ERROR)
    )
    if doc.status == DOC_STATUS_NEEDS_REVISION:
        state["editor_banner"].set_text(
            "⚠ This document needs revision — upstream changed. Click Generate to refresh."
        )
        state["editor_banner"].classes(remove="hidden")
    else:
        state["editor_banner"].classes(add="hidden")

    # active doc banner above chat
    state["active_doc_label"].set_text(f"💬 Discussing: {doc.title}")
    state["active_doc_label"].classes(remove="hidden")

    # Status bar
    state["status_version"].set_text(f"v{doc.version}")
    state["status_saved"].set_text(f"updated {doc.updated_at.strftime('%H:%M')}")
    # Stale-doc count (across the project)
    stale = [d for d in docs if d.status == DOC_STATUS_NEEDS_REVISION]
    state["status_stale"].set_text(
        f"{len(stale)} doc(s) stale" if stale else ""
    )
    state["status_autosave"].set_text("")

    # Inline open-question cards above the rendered view
    await _refresh_inline_questions(harness, studio, state, doc)

    # Refresh tree highlight
    await _refresh_doc_tree(harness, None, studio, state)


async def _refresh_inline_questions(harness, studio, state, doc) -> None:
    """Render answerable cards for any open questions tied to the active doc.
    The cards live above the rendered markdown. Click 'Answer' to submit."""
    container = state.get("view_questions_container")
    if container is None:
        return
    container.clear()
    # Pull this doc's open questions
    from ..repository import OpenQuestionRepository, OQ_STATUS_OPEN
    async with harness.session() as db:
        questions = await OpenQuestionRepository(db).list_for_document(doc.id)
    open_qs = [q for q in questions if q.status == OQ_STATUS_OPEN]
    if not open_qs:
        return
    with container:
        with ui.element("div").classes(
            "w-full"
        ).style(
            "background:rgba(251,191,36,0.08);"
            "border-left:3px solid #f59e0b;"
            "padding:10px 14px;border-radius:4px;"
        ):
            with ui.row().classes("items-center gap-2"):
                ui.icon("help").classes("text-amber-300 text-sm")
                ui.label(
                    f"{len(open_qs)} open question(s) in this document — "
                    "answer here to record and mark the doc for rebuild."
                ).classes("text-[11px] text-amber-200")
            for q in open_qs:
                _render_inline_question(harness, studio, state, q)


def _render_inline_question(harness, studio, state, q) -> None:
    """One Q&A row with an inline input + Answer button."""
    with ui.column().classes("w-full mt-2").style("gap:4px;"):
        ui.label(q.text).classes("text-[12px] text-amber-100 leading-snug")
        with ui.row().classes("no-wrap items-center w-full").style("gap:6px;"):
            answer_input = ui.input(placeholder="your answer…").props(
                "dense outlined dark"
            ).classes("text-[11px]").style("flex:1 1 0;")

            async def submit():
                text = (answer_input.value or "").strip()
                if not text:
                    return
                # Mark answered server-side
                from ..repository import OpenQuestionRepository, DOC_STATUS_NEEDS_REVISION, DocumentRepository
                async with harness.session() as db:
                    await OpenQuestionRepository(db).mark_answered(q.id, answer=text)
                    doc = await DocumentRepository(db).get(q.document_id)
                    if doc is not None and doc.status not in (
                        DOC_STATUS_NEEDS_REVISION,
                    ):
                        await DocumentRepository(db).set_status(
                            doc.id, DOC_STATUS_NEEDS_REVISION,
                        )
                # Refresh local UI
                state["documents"] = await studio.get_documents()
                # Re-render this question pane
                active = state.get("active_doc_id")
                if active:
                    doc_now = next(
                        (d for d in state["documents"] if d.id == active), None,
                    )
                    if doc_now:
                        await _refresh_inline_questions(harness, studio, state, doc_now)
                await _refresh_doc_tree(harness, None, studio, state)
                ui.notify("Answer recorded. Doc flagged for rebuild.", type="positive")

            answer_input.on("keydown.enter", submit)
            ui.button("Answer", on_click=submit).props(
                "dense flat color=amber-4"
            ).classes("text-[10px]")


# ============================================================================
# Studio event consumer
# ============================================================================

async def _initial_load(harness, project, studio, state):
    docs = await studio.get_documents()
    msgs = await studio.get_messages()
    state["documents"] = list(docs)
    await _refresh_doc_tree(harness, project, studio, state)
    # Replay messages into chat
    for m in msgs:
        _append_message(state, m.role, m.content)
    # Welcome line if empty
    if not msgs:
        _append_message(
            state, "agent",
            f"Ready to help you build **{project.name}**. Click the ✨ next to "
            "any document on the right to draft it, or just describe what "
            "you're trying to build and I'll suggest a starting point.",
        )
    else:
        # Opening nudge: if there are open questions across docs, mention them
        # so the user knows what's still pending.
        try:
            counts = await studio.open_question_counts()
            total = sum(counts.values())
        except Exception:
            total = 0
        if total > 0:
            from ..phases import get_doc_def
            parts = []
            for dt, n in counts.items():
                d = get_doc_def(dt)
                parts.append(f"{d.label if d else dt} ({n})")
            _append_message(
                state, "agent",
                f"Picking back up. You have **{total} open question(s)** across "
                f"your docs: {', '.join(parts)}. Want to tackle them now?",
            )
    # After all history is in the DOM, jump to the bottom so the latest
    # turn is visible.
    await asyncio.sleep(0.3)
    _scroll_chat_to_bottom()


async def _drain_studio_events(harness, project, studio, state):
    async for event in studio.subscribe():
        try:
            await _handle_event(harness, project, studio, state, event)
        except Exception as e:  # noqa: BLE001
            print(f"[studio ui] event handler error: {e}")


async def _handle_event(harness, project, studio, state, event):
    if isinstance(event, ChatMessage):
        _append_message(state, event.role, event.content)
        if event.role == "agent":
            state["thinking_label"].set_text("")
            state["thinking_chars_total"] = 0
            state["thinking_last_paint"] = 0
    elif isinstance(event, ChatThinking):
        # Throttle UI updates — chain-of-thought fires hundreds of events.
        prev = state.get("thinking_chars_total", 0)
        new_total = prev + event.chars
        state["thinking_chars_total"] = new_total
        if new_total - state.get("thinking_last_paint", 0) > 60:
            state["thinking_last_paint"] = new_total
            state["thinking_label"].set_text(f"thinking… ({new_total} chars)")
    elif isinstance(event, DocGenerating):
        state["documents"] = await studio.get_documents()
        await _refresh_doc_tree(harness, project, studio, state)
        if event.doc_id == state.get("active_doc_id"):
            state["editor_status"].set_text("generating…")
            state["editor_view"].set_content(
                "_⏳ Drafting in progress — this can take 30-60 seconds._"
            )
            state["doc_streaming_buf"] = []
            state["doc_streaming_chars"] = 0
    elif isinstance(event, DocStreamToken):
        # Don't update the markdown view on every token — that overwhelms the
        # WebSocket. Just update a char counter so the user sees progress.
        if event.doc_id == state.get("active_doc_id"):
            buf = state.get("doc_streaming_buf") or []
            buf.append(event.token)
            state["doc_streaming_buf"] = buf
            chars = sum(len(t) for t in buf)
            state["doc_streaming_chars"] = chars
            # Update the status line ~every 200 chars (lightweight text update)
            if chars - state.get("doc_streaming_last_paint", 0) > 200:
                state["doc_streaming_last_paint"] = chars
                state["editor_status"].set_text(f"generating… {chars} chars")
    elif isinstance(event, DocReady):
        # Clear streaming state
        state["doc_streaming_buf"] = []
        state["doc_streaming_chars"] = 0
        state["doc_streaming_last_paint"] = 0
        state["thinking_label"].set_text("")
        state["documents"] = await studio.get_documents()
        await _refresh_doc_tree(harness, project, studio, state)
        if state.get("active_doc_id") is None or state.get("active_doc_id") == event.doc_id:
            await _select_document(harness, studio, state, event.doc_id)
    elif isinstance(event, DocError):
        state["documents"] = await studio.get_documents()
        await _refresh_doc_tree(harness, project, studio, state)
        ui.notify(f"Couldn't draft {event.title}: {event.message}", type="negative")
    elif isinstance(event, DocEdited):
        state["documents"] = await studio.get_documents()
        await _refresh_doc_tree(harness, project, studio, state)
        # Inject acknowledgement in chat
        _append_message(
            state, "agent",
            f"I noticed you updated **{event.title}**. I've noted your revisions.",
        )
    elif isinstance(event, DocNeedsRevision):
        state["documents"] = await studio.get_documents()
        await _refresh_doc_tree(harness, project, studio, state)
        _append_message(
            state, "agent",
            f"Your changes to **{event.upstream_title}** may affect **{event.title}**. "
            "Open it and click Generate to refresh.",
        )
    elif isinstance(event, DraftActiveChanged):
        banner = state.get("draft_banner")
        label = state.get("draft_label")
        if banner is None or label is None:
            return
        if event.title:
            label.set_text(
                f"Drafting {event.title} — answer the question in chat, or click Cancel."
            )
            banner.classes(remove="hidden")
        else:
            label.set_text("")
            banner.classes(add="hidden")


def _append_message(state, role: str, content: str):
    container = state.get("messages_container")
    if container is None:
        return
    scroll = state.get("chat_scroll")
    with container:
        with ui.row().classes("w-full gap-2 items-start " + (
            "justify-end" if role == "user" else "justify-start"
        )):
            if role != "user":
                with ui.element("div").classes(
                    "w-6 h-6 rounded-full bg-slate-800 flex items-center justify-center"
                ):
                    ui.label("✨").classes("text-xs leading-none")
            bubble_class = (
                "bg-blue-600 text-white rounded-tr-none"
                if role == "user" else
                "bg-slate-800 text-slate-200 rounded-tl-none"
            )
            ui.markdown(content).classes(
                f"max-w-[80%] px-3 py-2 rounded-xl text-xs leading-relaxed {bubble_class}"
            )
            if role == "user":
                with ui.element("div").classes(
                    "w-6 h-6 rounded-full bg-slate-700 flex items-center justify-center"
                ):
                    ui.icon("person").classes("text-xs text-slate-300")
    # Auto-scroll the chat scroll-area to the bottom.
    # NiceGUI's scroll_to() doesn't reliably jump to the latest content here
    # because Quasar measures *after* the next paint — direct DOM works.
    _scroll_chat_to_bottom()


_AUTOSCROLL_JS = """
(function(){
  if(window.__bmadAutoScrollInstalled) return;
  window.__bmadAutoScrollInstalled = true;
  // Track per-element pin state — only auto-scroll a container if the
  // user was already at (or near) the bottom. This keeps scroll position
  // stable when the user has scrolled UP to read older content.
  const tolerance = 40;  // px considered "near bottom"
  const wasAtBottom = new WeakMap();
  function snapshot() {
    document.querySelectorAll('.bmad-scroll').forEach(s=>{
      wasAtBottom.set(s, (s.scrollTop + s.clientHeight) >= (s.scrollHeight - tolerance));
    });
  }
  function pin() {
    document.querySelectorAll('.bmad-scroll').forEach(s=>{
      if(wasAtBottom.get(s) !== false) {
        s.scrollTop = s.scrollHeight;
      }
    });
  }
  setTimeout(pin, 200);
  const obs = new MutationObserver(()=>{
    snapshot();
    setTimeout(pin, 50);
  });
  obs.observe(document.body, {childList:true, subtree:true});
})();
"""


def _scroll_chat_to_bottom() -> None:
    # No-op now — autoscroll is installed once per page via JS and re-pins
    # on any DOM mutation. Avoid calling ui.run_javascript from background
    # tasks (it raises when there's no client context).
    pass
