from __future__ import annotations

import asyncio
from typing import Optional

from nicegui import ui

from ...events import (
    AwaitingInput,
    ErrorEvent,
    ReasoningToken,
    SkillStarted,
    StreamToken,
)
from ...llm.base import tier_for_skill


def render_chat(harness, project) -> None:
    """Skill chat panel — skill picker, conversation log, send/approve/reject."""

    state: dict = {
        "session_id": None,
        "task": None,
        "awaiting": False,
        "thinking": False,  # deepseek-reasoner emits reasoning_content first
        "asst_buf": [],
    }

    with ui.column().classes("w-full h-full p-4 gap-3"):
        # Skill picker — searchable
        skills = harness.registry.list_all()
        skill_options = {
            s.canonical_id: f"[{s.module}] {s.canonical_id}  ({tier_for_skill(s.canonical_id)})"
            for s in sorted(skills, key=lambda s: s.canonical_id)
        }
        with ui.row().classes("w-full items-center gap-2"):
            ui.label("Skill:").classes("w-16 text-sm")
            skill_picker = ui.select(
                skill_options,
                value="bmad-brainstorming",
                with_input=True,
            ).classes("flex-1")
            session_label = ui.label("(no session)").classes(
                "text-xs font-mono text-gray-500 w-72 text-right"
            )

        # Conversation log
        log = ui.log(max_lines=2000).classes(
            "w-full h-96 font-mono text-sm bg-gray-50 border rounded p-2"
        )

        thinking_indicator = ui.label("").classes("text-xs text-purple-600 italic")

        # Input + send buttons
        with ui.row().classes("w-full gap-2 items-end"):
            msg_input = ui.textarea(placeholder="Your message…").classes("flex-1").props("autogrow")
            send_btn = ui.button("Send").classes("bg-blue-600 text-white")
            approve_btn = ui.button("Approve").classes("bg-green-600 text-white")
            reject_btn = ui.button("Reject").classes("bg-red-600 text-white")
            end_btn = ui.button("End").classes("bg-gray-500 text-white")

        ui.markdown(
            "**Tips**: *Send* posts your message and streams the next response. "
            "*Approve* sends `looks good — continue`. *Reject* prefixes your text "
            "with `Please revise:`. *End* closes the session cleanly."
        ).classes("text-xs text-gray-500")

        def _log(line: str) -> None:
            log.push(line)

        def _set_awaiting(yes: bool) -> None:
            state["awaiting"] = yes
            msg_input.props(remove="disable" if yes else None)
            if yes:
                msg_input.enable()
            send_btn.enable() if yes or state["session_id"] is None else send_btn.disable()
            (approve_btn.enable if yes else approve_btn.disable)()
            (reject_btn.enable if yes else reject_btn.disable)()
            (end_btn.enable if state["session_id"] else end_btn.disable)()

        async def _consume(skill_id: str, first_user_text: Optional[str]):
            """Background task: iterate the runner generator for the session."""
            state["asst_buf"] = []
            try:
                async for event in harness.run_skill(
                    skill_id=skill_id,
                    user_input=first_user_text,
                    project_id=project.id,
                    session_id=state["session_id"],
                ):
                    if isinstance(event, SkillStarted):
                        state["session_id"] = event.session_id
                        session_label.set_text(f"session={event.session_id[:8]}  skill={event.skill_id}")
                        _log(f"--- session {event.session_id[:8]} :: {event.skill_id} ---")
                    elif isinstance(event, ReasoningToken):
                        # deepseek-reasoner chain-of-thought — show in indicator
                        # not in main log
                        buf = state.setdefault("reasoning_chars", 0)
                        state["reasoning_chars"] = buf + len(event.token)
                        thinking_indicator.set_text(
                            f"thinking… ({state['reasoning_chars']} chars of reasoning)"
                        )
                    elif isinstance(event, StreamToken):
                        if not state["asst_buf"]:
                            _log("assistant>")
                            thinking_indicator.set_text("")
                            state["reasoning_chars"] = 0
                        state["asst_buf"].append(event.token)
                        # Stream tokens into the same log line group
                        _log(event.token)
                    elif isinstance(event, AwaitingInput):
                        state["asst_buf"] = []
                        _log("--- (assistant waiting) ---")
                        _set_awaiting(True)
                        thinking_indicator.set_text("")
                        state["reasoning_chars"] = 0
                    elif isinstance(event, ErrorEvent):
                        _log(f"[error] {event.message}")
                        _set_awaiting(False)
                        return
            except Exception as e:  # noqa: BLE001
                _log(f"[exception] {type(e).__name__}: {e}")
            finally:
                state["task"] = None

        async def send_message():
            text = (msg_input.value or "").strip()
            if not text:
                return
            msg_input.value = ""
            _log(f"you> {text}")

            # First message of a session — kick off the runner
            if state["session_id"] is None:
                if state["task"] is not None:
                    ui.notify("A session is already starting...")
                    return
                _set_awaiting(False)
                state["task"] = asyncio.create_task(
                    _consume(skill_picker.value, text)
                )
            else:
                if not state["awaiting"]:
                    ui.notify("Wait for the assistant to finish first.")
                    return
                _set_awaiting(False)
                await harness.provide_input(state["session_id"], text)

        async def click_approve():
            if not state["awaiting"] or state["session_id"] is None:
                return
            text = "looks good — please continue."
            _log(f"you> [approve] {text}")
            _set_awaiting(False)
            await harness.provide_input(state["session_id"], text)

        async def click_reject():
            if not state["awaiting"] or state["session_id"] is None:
                return
            fb = (msg_input.value or "").strip() or "needs revision"
            msg_input.value = ""
            text = f"Please revise: {fb}"
            _log(f"you> [reject] {text}")
            _set_awaiting(False)
            await harness.provide_input(state["session_id"], text)

        async def click_end():
            if state["session_id"] is None:
                return
            _log("--- ending session ---")
            await harness.end_session(state["session_id"])
            state["session_id"] = None
            session_label.set_text("(no session)")
            _set_awaiting(False)

        send_btn.on_click(send_message)
        approve_btn.on_click(click_approve)
        reject_btn.on_click(click_reject)
        end_btn.on_click(click_end)

        # initial button states
        approve_btn.disable()
        reject_btn.disable()
        end_btn.disable()
