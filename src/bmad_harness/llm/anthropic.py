from __future__ import annotations

from typing import AsyncIterator, Optional

from anthropic import AsyncAnthropic

from .base import LLMProvider, TokenChunk


class AnthropicProvider(LLMProvider):
    """Anthropic via the native SDK. System prompts are passed as a top-level
    `system` field, not as a role='system' message."""

    name = "anthropic"
    models = {
        "heavy":  "claude-sonnet-4-5",
        "medium": "claude-haiku-4-5",
        "code":   "claude-sonnet-4-5",
    }

    def __init__(self, api_key: str):
        self._client = AsyncAnthropic(api_key=api_key)

    async def stream(
        self,
        messages: list[dict],
        model: Optional[str] = None,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
    ) -> AsyncIterator[str]:
        m = model or self.models["medium"]

        # Split out any system messages — Anthropic wants them at the top level.
        system_parts: list[str] = []
        conv: list[dict] = []
        for msg in messages:
            if msg.get("role") == "system":
                system_parts.append(msg.get("content", ""))
            else:
                conv.append({"role": msg["role"], "content": msg["content"]})

        kwargs: dict = {
            "model": m,
            "messages": conv,
            "temperature": temperature,
            "max_tokens": max_tokens or 4096,
        }
        if system_parts:
            kwargs["system"] = "\n\n".join(system_parts)

        async with self._client.messages.stream(**kwargs) as stream:
            async for text in stream.text_stream:
                if text:
                    yield TokenChunk(text=text, kind="content")
