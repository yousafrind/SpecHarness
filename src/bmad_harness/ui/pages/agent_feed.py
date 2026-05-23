from __future__ import annotations

from datetime import datetime

from nicegui import ui

from ...events import (
    AwaitingInput,
    ErrorEvent,
    SkillComplete,
    SkillStarted,
    StreamToken,
)


def render_agent_feed(harness, project) -> None:
    """Live feed of all harness events — every skill run streams through here.

    Subscribed via Harness.on_event() so events from any page or background
    task land in this log."""

    with ui.column().classes("w-full p-4 gap-2"):
        with ui.row().classes("w-full items-center gap-2"):
            ui.label("Agent feed").classes("text-lg font-bold")
            ui.space()
            clear_btn = ui.button("Clear").classes("text-xs")

        log = ui.log(max_lines=2000).classes(
            "w-full h-[28rem] font-mono text-xs bg-black text-green-300 p-3 rounded"
        )

        def _format(event) -> str | None:
            ts = datetime.now().strftime("%H:%M:%S")
            if isinstance(event, SkillStarted):
                return f"[{ts}] >>> start  {event.skill_id}  session={event.session_id[:8]}"
            if isinstance(event, StreamToken):
                # Don't spam one log line per token — show short tick markers,
                # but only every 80 chars to avoid swamping the UI.
                buf = _state.setdefault(event.session_id, {"chars": 0, "ticks": 0})
                buf["chars"] += len(event.token)
                if buf["chars"] >= 80:
                    buf["chars"] = 0
                    buf["ticks"] += 1
                    return f"[{ts}]      streaming session={event.session_id[:8]} ({buf['ticks']*80}+ chars)"
                return None
            if isinstance(event, AwaitingInput):
                preview = (event.last_response or "")[:60].replace("\n", " ")
                return f"[{ts}] <-- await  session={event.session_id[:8]} :: {preview!r}"
            if isinstance(event, SkillComplete):
                return f"[{ts}] === done   session={event.session_id[:8]}"
            if isinstance(event, ErrorEvent):
                return f"[{ts}] !!! ERROR  {event.message}"
            return f"[{ts}] {event}"

        _state: dict[str, dict] = {}

        def handler(event) -> None:
            line = _format(event)
            if line is not None:
                log.push(line)

        harness.on_event(handler)
        clear_btn.on_click(lambda: log.clear())

        ui.label(
            "Subscribed to all harness events. Story runs (Phase 7) will appear here too."
        ).classes("text-xs text-gray-500 italic")
