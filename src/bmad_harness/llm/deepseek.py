from __future__ import annotations

from typing import AsyncIterator, Optional

from openai import AsyncOpenAI

from .base import LLMProvider, TokenChunk


class DeepSeekProvider(LLMProvider):
    """DeepSeek via OpenAI-compatible API."""

    name = "deepseek"
    models = {
        "heavy":  "deepseek-reasoner",
        "medium": "deepseek-chat",
        "code":   "deepseek-chat",
    }
    base_url = "https://api.deepseek.com/v1"

    def __init__(self, api_key: str, base_url: Optional[str] = None):
        self._client = AsyncOpenAI(api_key=api_key, base_url=base_url or self.base_url)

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
            delta = chunk.choices[0].delta
            # deepseek-reasoner emits private chain-of-thought before content.
            reasoning = getattr(delta, "reasoning_content", None)
            if reasoning:
                yield TokenChunk(text=reasoning, kind="reasoning")
            if delta.content:
                yield TokenChunk(text=delta.content, kind="content")
