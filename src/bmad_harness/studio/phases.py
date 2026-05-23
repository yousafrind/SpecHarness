"""BMAD phases — the 4-phase, 10-document model the reference frontend uses.

This is the source of truth for which BMAD skills back which user-facing
document types. The user sees `label` (e.g. "Product Brief"); internally
we route to the matching skill (e.g. `bmad-product-brief`)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class DocTypeDefinition:
    type: str       # internal id, used in DB rows + API calls
    label: str      # human label shown in the UI


@dataclass(frozen=True)
class BmadPhase:
    id: str
    label: str
    short_label: str
    agent: str           # internal id: 'analyst' / 'pm' / 'architect' / 'dev'
    agent_title: str     # human label
    agent_icon: str      # emoji
    color: str           # 'blue' / 'purple' / 'amber' / 'green'
    documents: tuple[DocTypeDefinition, ...]


BMAD_PHASES: tuple[BmadPhase, ...] = (
    BmadPhase(
        id="analysis",
        label="Phase 1: Analysis",
        short_label="Analysis",
        agent="analyst",
        agent_title="Business Analyst",
        agent_icon="📊",
        color="blue",
        documents=(
            DocTypeDefinition("market_research", "Market Research Report"),
            DocTypeDefinition("domain_research", "Domain Research Report"),
            DocTypeDefinition("product_brief",   "Product Brief"),
        ),
    ),
    BmadPhase(
        id="planning",
        label="Phase 2: Planning",
        short_label="Planning",
        agent="pm",
        agent_title="Product Manager",
        agent_icon="📋",
        color="purple",
        documents=(
            DocTypeDefinition("prd",            "PRD"),
            DocTypeDefinition("epics_stories",  "Epics & Stories"),
        ),
    ),
    BmadPhase(
        id="solutioning",
        label="Phase 3: Solutioning",
        short_label="Solutioning",
        agent="architect",
        agent_title="System Architect",
        agent_icon="🏗️",
        color="amber",
        documents=(
            DocTypeDefinition("architecture", "Architecture Document"),
            DocTypeDefinition("ux_design",    "UX Design Document"),
        ),
    ),
    BmadPhase(
        id="implementation",
        label="Phase 4: Implementation",
        short_label="Implementation",
        agent="dev",
        agent_title="Senior Developer",
        agent_icon="💻",
        color="green",
        documents=(
            DocTypeDefinition("story_definition", "Story Definitions"),
            DocTypeDefinition("test_plan",        "Test Plan"),
            DocTypeDefinition("code_review",      "Code Review Report"),
        ),
    ),
)


ALL_DOC_TYPES: tuple[DocTypeDefinition, ...] = tuple(
    d for p in BMAD_PHASES for d in p.documents
)


def get_phase_by_id(phase_id: str) -> BmadPhase | None:
    for p in BMAD_PHASES:
        if p.id == phase_id:
            return p
    return None


def get_phase_for_doc_type(doc_type: str) -> BmadPhase | None:
    for p in BMAD_PHASES:
        for d in p.documents:
            if d.type == doc_type:
                return p
    return None


def get_doc_def(doc_type: str) -> DocTypeDefinition | None:
    for d in ALL_DOC_TYPES:
        if d.type == doc_type:
            return d
    return None


# Map doc_type -> BMAD skill canonical_id.
# These are the skills the reference frontend's backend would route to.
DOC_TYPE_TO_SKILL: dict[str, str] = {
    "market_research":  "bmad-market-research",
    "domain_research":  "bmad-domain-research",
    "product_brief":    "bmad-product-brief",
    "prd":              "bmad-prd",
    "epics_stories":    "bmad-create-epics-and-stories",
    "architecture":     "bmad-create-architecture",
    "ux_design":        "bmad-create-ux-design",
    "story_definition": "bmad-create-story",
    "test_plan":        "bmad-qa-generate-e2e-tests",
    "code_review":      "bmad-code-review",
}


# Which doc_types should be considered upstream context for each doc_type.
# Used when an upstream doc is edited (downstream marked `needs_revision`)
# and when generating a downstream doc (upstream content prepended to prompt).
UPSTREAM_DEPS: dict[str, list[str]] = {
    "market_research":  [],
    "domain_research":  [],
    "product_brief":    ["market_research", "domain_research"],
    "prd":              ["product_brief"],
    "epics_stories":    ["prd"],
    "architecture":     ["prd"],
    "ux_design":        ["prd"],
    "story_definition": ["epics_stories", "architecture"],
    "test_plan":        ["epics_stories", "architecture"],
    "code_review":      ["story_definition"],
}
