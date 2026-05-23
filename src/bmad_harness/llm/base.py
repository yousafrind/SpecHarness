from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import AsyncIterator, Optional


@dataclass
class TokenChunk:
    """A single streaming chunk from an LLM provider.

    `kind="content"` is the model's normal response text.
    `kind="reasoning"` is private chain-of-thought (deepseek-reasoner only —
        other providers always emit content). Callers can choose to display
        these differently (e.g. behind a 'thinking...' indicator) or ignore
        them entirely.
    """
    text: str
    kind: str = "content"  # 'content' | 'reasoning'


# Tier routing: skill_id → tier ('heavy' | 'medium' | 'code')
# Most of the 118 skills default to 'medium'. Only call out the ones that
# genuinely need deeper reasoning or are code-generation focused.
SKILL_TIERS: dict[str, str] = {
    # Heavy reasoning — strategy, architecture, PRDs, design synthesis
    "bmad-prd": "heavy",
    "bmad-create-prd": "heavy",
    "bmad-create-architecture": "heavy",
    "bmad-product-brief": "heavy",
    "bmad-prfaq": "heavy",
    "bmad-validate-prd": "heavy",
    "bmad-edit-prd": "heavy",
    "bmad-create-epics-and-stories": "heavy",
    "bmad-create-ux-design": "heavy",
    "bmad-check-implementation-readiness": "heavy",
    "gds-gdd": "heavy",
    "gds-prd": "heavy",
    "gds-game-architecture": "heavy",
    "gds-create-narrative": "heavy",
    "wds-4-ux-design": "heavy",
    "wds-2-trigger-mapping": "heavy",

    # Code generation — story implementation, quick dev, code review fixes
    "bmad-dev-story": "code",
    "bmad-quick-dev": "code",
    "bmad-code-review": "code",
    "bmad-qa-generate-e2e-tests": "code",
    "bmad-testarch-automate": "code",
    "gds-dev-story": "code",
    "gds-quick-dev": "code",
    "gds-code-review": "code",
    "gds-test-automate": "code",
    "gds-e2e-scaffold": "code",

    # Default: medium — covers the remaining ~90 skills
    "_default": "medium",
}


def tier_for_skill(skill_id: str) -> str:
    return SKILL_TIERS.get(skill_id, SKILL_TIERS["_default"])


class LLMProvider(ABC):
    """Abstract base for LLM providers. Implementations stream tokens."""

    name: str
    models: dict[str, str]  # tier → concrete model name

    @abstractmethod
    async def stream(
        self,
        messages: list[dict],
        model: Optional[str] = None,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
    ) -> AsyncIterator["TokenChunk | str"]:
        """Yield TokenChunk objects (or, for backward compatibility, plain
        strings — treated as kind='content'). Implementations should yield
        TokenChunk(kind='reasoning', text=...) for chain-of-thought chunks
        from models that expose them, and TokenChunk(kind='content', ...)
        for the final response."""
        ...

    def model_for_skill(self, skill_id: str) -> str:
        return self.models[tier_for_skill(skill_id)]

    def model_for_tier(self, tier: str) -> str:
        if tier not in self.models:
            raise KeyError(f"Provider {self.name} has no model for tier '{tier}'. "
                           f"Available: {list(self.models)}")
        return self.models[tier]
