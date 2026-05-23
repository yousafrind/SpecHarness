"""LLM extraction of open questions / unresolved items from documents.

Runs a single medium-tier LLM call after a document is drafted or edited.
Output is a JSON array of short strings — each one a discrete open question,
TBD, assumption-needing-confirmation, or pending decision."""

from __future__ import annotations

import json
import re
from typing import List


_EXTRACTION_PROMPT = """You are reviewing a spec document. Your job is to extract the UNRESOLVED items — things that need a decision, confirmation, or research before the document is final.

What counts as an unresolved item:
- Items in an "Open Questions" / "TBD" / "Pending Decisions" section
- Assumptions explicitly flagged for confirmation
- Inline TBD / TODO / ??? markers
- Items the document defers ("to be decided", "needs research", "depends on X")

What does NOT count:
- Closed/decided items
- Background commentary
- Implementation details that are part of the spec itself

Output ONLY a JSON array of short strings, each one a single open question phrased clearly. Keep each item under 25 words. If there are no open items, output exactly `[]`.

Do not include any commentary, no markdown fences, no preamble. Only the JSON array.

DOCUMENT TITLE: {title}

DOCUMENT CONTENT:
{content}
"""


async def extract_open_questions(
    provider, title: str, content: str, max_items: int = 12,
) -> List[str]:
    """Run a single LLM call to extract unresolved items.
    Returns up to *max_items* short strings. Returns [] on parse failure."""
    if not content or not content.strip():
        return []
    # Cap content size to keep cost predictable
    snippet = content[:8000]
    prompt = _EXTRACTION_PROMPT.format(title=title, content=snippet)
    try:
        chunks: list[str] = []
        async for tok in provider.stream(
            [{"role": "user", "content": prompt}],
            model=provider.model_for_tier("medium"),
            max_tokens=600,
            temperature=0.2,
        ):
            # Skip reasoning tokens; only collect content text
            if isinstance(tok, str):
                chunks.append(tok)
            else:
                if tok.kind == "content":
                    chunks.append(tok.text)
        text = "".join(chunks).strip()
    except Exception:
        return []

    # Try direct JSON parse
    items = _try_parse_json(text)
    if items is None:
        # Try to find a JSON array embedded in the text
        m = re.search(r"\[.*\]", text, re.DOTALL)
        if m:
            items = _try_parse_json(m.group(0))
    if items is None:
        return []
    # Coerce + cap
    out: list[str] = []
    for raw in items[:max_items]:
        if isinstance(raw, str):
            s = raw.strip()
            if 5 < len(s) < 400:
                out.append(s)
    return out


def _try_parse_json(text: str) -> list | None:
    try:
        v = json.loads(text)
        return v if isinstance(v, list) else None
    except (json.JSONDecodeError, TypeError):
        return None
