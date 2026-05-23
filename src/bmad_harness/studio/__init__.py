"""Studio — the user-facing layer.

Models the BMAD method as 4 phases with named agents and 10 specific
document types. Generation is user-driven (per-document), not
auto-cascading."""

from .phases import (
    BMAD_PHASES,
    ALL_DOC_TYPES,
    DocTypeDefinition,
    BmadPhase,
    get_phase_by_id,
    get_phase_for_doc_type,
    DOC_TYPE_TO_SKILL,
)

__all__ = [
    "BMAD_PHASES",
    "ALL_DOC_TYPES",
    "DocTypeDefinition",
    "BmadPhase",
    "get_phase_by_id",
    "get_phase_for_doc_type",
    "DOC_TYPE_TO_SKILL",
]
