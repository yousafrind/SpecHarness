from __future__ import annotations

from typing import AsyncIterator, Optional

from openai import AsyncOpenAI

from .base import LLMProvider, TokenChunk


class OpenAIProvider(LLMProvider):
    """OpenAI via the native SDK."""

    name = "openai"
    models = {
        "heavy":  "o3-mini",
        "medium": "gpt-4o-mini",
        "code":   "gpt-4o",
    }

    def __init__(self, api_key: str, base_url: Optional[str] = None):
        kwargs = {"api_key": api_key}
        if base_url:
            kwargs["base_url"] = base_url
        self._client = AsyncOpenAI(**kwargs)

    async def stream(
        self,
        messages: list[dict],
        model: Optional[str] = None,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
    ) -> AsyncIterator[str]:
        m = model or self.models["medium"]
        kwargs: dict = {
            "model": m,
            "messages": messages,
            "stream": True,
            "temperature": temperature,
        }
        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens

        response = await self._client.chat.completions.create(**kwargs)
        async for chunk in response:
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta.content
            if delta:
                yield TokenChunk(text=delta, kind="content")
