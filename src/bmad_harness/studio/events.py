"""Studio-specific events that the UI subscribes to.

These align with the reference frontend's WebSocket message types.
The UI listens for these and updates: doc tree refresh, chat banners, etc."""

from __future__ import annotations

from dataclasses import dataclass


class StudioEvent:
    """Marker base. Concrete subclasses are simple dataclasses."""


@dataclass
class DocGenerating(StudioEvent):
    doc_id: str
    doc_type: str
    title: str


@dataclass
class DocStreamToken(StudioEvent):
    doc_id: str
    token: str


@dataclass
class DocReady(StudioEvent):
    doc_id: str
    doc_type: str
    title: str


@dataclass
class DocError(StudioEvent):
    doc_id: str
    doc_type: str
    title: str
    message: str


@dataclass
class DocEdited(StudioEvent):
    doc_id: str
    doc_type: str
    title: str


@dataclass
class DocNeedsRevision(StudioEvent):
    """A downstream doc needs revision because upstream changed."""
    doc_id: str
    doc_type: str
    title: str
    upstream_doc_type: str
    upstream_title: str


@dataclass
class ChatMessage(StudioEvent):
    role: str
    content: str
    agent_persona: str | None = None


@dataclass
class ChatThinking(StudioEvent):
    chars: int


@dataclass
class DraftActiveChanged(StudioEvent):
    """The active multi-turn drafting session changed.
    `doc_id`/`doc_type`/`title` are None when no draft is active."""
    doc_id: str | None
    doc_type: str | None
    title: str | None
