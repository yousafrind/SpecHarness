"""Web research utility — uses ddgs (DuckDuckGo) to fetch live results.

No API key required. The agent uses this for research-grade docs
(market_research, domain_research) so reports cite real sources."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import List


@dataclass
class SearchHit:
    title: str
    url: str
    snippet: str


def _search_sync(query: str, max_results: int) -> List[SearchHit]:
    from ddgs import DDGS
    out: List[SearchHit] = []
    try:
        with DDGS() as d:
            for r in d.text(query, max_results=max_results):
                out.append(SearchHit(
                    title=(r.get("title") or "").strip(),
                    url=(r.get("href") or "").strip(),
                    snippet=(r.get("body") or "").strip(),
                ))
    except Exception:
        pass
    return out


async def web_search(query: str, max_results: int = 6) -> List[SearchHit]:
    """Run a web search off the event loop."""
    return await asyncio.to_thread(_search_sync, query, max_results)


def hits_to_markdown(query: str, hits: List[SearchHit]) -> str:
    if not hits:
        return f"### Search: {query}\n\n*(no results)*\n"
    out = [f"### Search: {query}\n"]
    for i, h in enumerate(hits, 1):
        out.append(
            f"{i}. **{h.title}** — {h.url}\n   {h.snippet}\n"
        )
    return "\n".join(out)


async def research_brief(
    queries: list[str], per_query: int = 5,
) -> str:
    """Run several searches and return a combined markdown brief."""
    sections: list[str] = []
    for q in queries:
        hits = await web_search(q, max_results=per_query)
        sections.append(hits_to_markdown(q, hits))
    return "\n".join(sections)
