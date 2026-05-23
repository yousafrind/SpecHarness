"""Entity extraction — turns a document into typed entities + traces.

One LLM pass per doc save (gated by content_hash so unchanged docs are
no-ops), plus a regex pass to catch explicit ID references the LLM missed."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import List, Optional, Sequence


# Entity kinds the system supports — keep this list tight.
KIND_MARKET_FINDING = "market_finding"
KIND_COMPETITOR    = "competitor"
KIND_SEGMENT       = "segment"
KIND_PERSONA       = "persona"
KIND_REQUIREMENT   = "requirement"      # functional + non-functional
KIND_FEATURE       = "feature"
KIND_DECISION      = "decision"
KIND_COMPONENT     = "component"
KIND_DATA_FLOW     = "data_flow"
KIND_UX_FLOW       = "ux_flow"
KIND_EPIC          = "epic"
KIND_STORY         = "story"
KIND_RISK          = "risk"
KIND_OPEN_QUESTION = "open_question"

ALL_KINDS = (
    KIND_MARKET_FINDING, KIND_COMPETITOR, KIND_SEGMENT, KIND_PERSONA,
    KIND_REQUIREMENT, KIND_FEATURE, KIND_DECISION, KIND_COMPONENT,
    KIND_DATA_FLOW, KIND_UX_FLOW, KIND_EPIC, KIND_STORY, KIND_RISK,
    KIND_OPEN_QUESTION,
)

# Doc kind -> the set of entity kinds typically found there.
# Used to ground the LLM extractor and to bias the regex pass.
DOC_TO_LIKELY_KINDS: dict[str, tuple[str, ...]] = {
    "market_research":  (KIND_MARKET_FINDING, KIND_COMPETITOR, KIND_SEGMENT),
    "domain_research":  (KIND_MARKET_FINDING, KIND_DECISION, KIND_RISK),
    "product_brief":    (KIND_PERSONA, KIND_FEATURE, KIND_REQUIREMENT, KIND_OPEN_QUESTION),
    "prd":              (KIND_REQUIREMENT, KIND_FEATURE, KIND_PERSONA, KIND_DECISION),
    "architecture":     (KIND_COMPONENT, KIND_DATA_FLOW, KIND_DECISION),
    "ux_design":        (KIND_UX_FLOW, KIND_PERSONA),
    "epics_stories":    (KIND_EPIC, KIND_STORY),
    "story_definition": (KIND_STORY,),
    "test_plan":        (KIND_STORY,),
    "code_review":      (KIND_DECISION,),
}

# Trace kinds (verbs).
TRACE_KINDS = (
    "implements", "traces_to", "depends_on", "derived_from",
    "addresses", "decomposes_to", "references",
)


@dataclass
class ExtractedEntity:
    stable_id: str
    kind: str
    label: str
    description: str


@dataclass
class ExtractedTrace:
    source_stable_id: str
    target_stable_id: str
    kind: str
    source: str = "llm"  # llm | id_match


def content_hash(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()[:32]


_EXTRACTION_PROMPT = """You are building a project-wide traceability graph.

Read the document below and return BOTH:
  1. A flat list of entities, each with a stable_id (e.g. FR-007, NFR-003,
     STORY-2.1, COMP-Notifier, MARKET-FINDING-3). If the doc already uses
     IDs (FR-001 etc.), reuse them VERBATIM. If not, invent stable, short,
     project-unique ids using the prefixes below.
  2. A list of traces (edges) FROM entities defined in THIS doc TO
     entities defined ANYWHERE in the project. Use the existing-entity
     IDs we list below when applicable.

ENTITY KINDS (prefix conventions you may use when inventing ids):
  market_finding   MF-NNN     a quantified market observation, statistic, cited trend
  competitor       COMP-Name  a named competing product / company
  segment          SEG-NNN    a target market segment
  persona          PER-Name   a user persona
  requirement      FR-NNN or NFR-NNN  functional / non-functional requirement
  feature          FEAT-NNN   a discrete feature
  decision         DEC-NNN    an architectural / product decision
  component        COMP-Name  a system component or service
  data_flow        DF-NNN     a data flow between components
  ux_flow          UX-NNN     a user-facing flow / screen sequence
  epic             EPIC-N     a top-level epic
  story            STORY-N.M  a user story (use the existing X.Y numbering)
  risk             RISK-NNN   a flagged risk

TRACE KINDS (verbs):
  implements      story implements a requirement
  traces_to       requirement traces back to a market_finding
  derived_from    feature derived from persona / segment / finding
  decomposes_to   epic decomposes into stories
  depends_on      component depends on another
  addresses       story / feature addresses a risk
  references      generic loose reference

OUTPUT STRICTLY AS JSON, no markdown fences, no commentary, like:
{{
  "entities": [
    {{"stable_id": "FR-001", "kind": "requirement", "label": "User can log in via OAuth", "description": "..."}},
    ...
  ],
  "traces": [
    {{"from": "STORY-2.1", "to": "FR-007", "kind": "implements"}},
    {{"from": "FR-007", "to": "MF-3", "kind": "traces_to"}},
    ...
  ]
}}

DOC KIND: {doc_kind}
DOC TITLE: {doc_title}

LIKELY ENTITY KINDS FOR THIS DOC (use these unless the doc clearly calls
for something else): {likely_kinds}

EXISTING ENTITIES IN THE PROJECT (so you can emit cross-doc traces):
{existing_entities}

DOCUMENT CONTENT:
{content}
"""


async def extract_entities_and_traces(
    provider,
    doc_kind: str,
    doc_title: str,
    content: str,
    existing_entities: Sequence,  # iterable of objects with .stable_id, .kind, .label
    max_content_chars: int = 12_000,
) -> tuple[list[ExtractedEntity], list[ExtractedTrace]]:
    """One LLM call. Returns (entities, traces). On any failure returns ([], [])."""
    if not content or not content.strip():
        return [], []

    likely = ", ".join(DOC_TO_LIKELY_KINDS.get(doc_kind, ALL_KINDS))
    existing_lines = []
    for e in list(existing_entities)[:60]:  # cap to keep prompt small
        existing_lines.append(f"  {e.stable_id} [{e.kind}] {e.label[:80]}")
    existing_str = "\n".join(existing_lines) or "  (none yet)"

    prompt = _EXTRACTION_PROMPT.format(
        doc_kind=doc_kind,
        doc_title=doc_title,
        likely_kinds=likely,
        existing_entities=existing_str,
        content=content[:max_content_chars],
    )

    try:
        chunks: list[str] = []
        async for tok in provider.stream(
            [{"role": "user", "content": prompt}],
            model=provider.model_for_tier("medium"),
            max_tokens=2000,
            temperature=0.2,
        ):
            if isinstance(tok, str):
                chunks.append(tok)
            elif tok.kind == "content":
                chunks.append(tok.text)
        text = "".join(chunks).strip()
    except Exception:
        return [], []

    payload = _try_parse(text)
    if payload is None:
        m = re.search(r"\{.*\}", text, re.DOTALL)
        if m:
            payload = _try_parse(m.group(0))
    if not isinstance(payload, dict):
        return [], []

    raw_entities = payload.get("entities") or []
    raw_traces = payload.get("traces") or []

    entities: list[ExtractedEntity] = []
    seen_ids: set[str] = set()
    for r in raw_entities:
        if not isinstance(r, dict):
            continue
        sid = (r.get("stable_id") or "").strip()
        kind = (r.get("kind") or "").strip().lower()
        label = (r.get("label") or "").strip()
        desc = (r.get("description") or "").strip()
        if not sid or not kind or kind not in ALL_KINDS or not label:
            continue
        if sid in seen_ids:
            continue
        seen_ids.add(sid)
        entities.append(ExtractedEntity(
            stable_id=sid, kind=kind, label=label[:400], description=desc[:2000],
        ))

    traces: list[ExtractedTrace] = []
    seen_triples: set[tuple[str, str, str]] = set()
    for r in raw_traces:
        if not isinstance(r, dict):
            continue
        src = (r.get("from") or "").strip()
        tgt = (r.get("to") or "").strip()
        kind = (r.get("kind") or "").strip().lower()
        if not src or not tgt or kind not in TRACE_KINDS or src == tgt:
            continue
        triple = (src, tgt, kind)
        if triple in seen_triples:
            continue
        seen_triples.add(triple)
        traces.append(ExtractedTrace(
            source_stable_id=src, target_stable_id=tgt, kind=kind, source="llm",
        ))

    return entities, traces


# Regex for IDs like FR-001 / NFR-002 / EPIC-3 / STORY-2.1 / MF-7 / COMP-Foo
_ID_RE = re.compile(
    r"\b((?:FR|NFR|FEAT|EPIC|STORY|MF|UX|DF|DEC|RISK|SEG|PER|COMP)"
    r"-(?:[A-Za-z0-9]+(?:\.[0-9]+)?))\b"
)


def find_id_references_in_text(text: str) -> set[str]:
    """Return every stable-id-style token that appears in *text*."""
    if not text:
        return set()
    return set(_ID_RE.findall(text))


def _try_parse(text: str):
    try:
        return json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return None
