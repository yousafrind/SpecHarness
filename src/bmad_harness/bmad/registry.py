from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


@dataclass
class SkillInfo:
    canonical_id: str
    name: str
    description: str
    module: str
    skill_md_path: Path
    has_workflow: bool
    has_steps: bool
    has_agents: bool
    skill_root: Path


class BmadRegistry:
    """Loads once at startup. Source of truth for all BMAD skills."""

    def __init__(self, bmad_install_path: Path):
        self.install = Path(bmad_install_path)
        self._skills: dict[str, SkillInfo] = {}

    def load(self) -> None:
        """Index from skill-manifest.csv. Resolve all runtime paths from
        .claude/skills/{canonical_id}/. The CSV `path` column is source
        layout (only populated for `core`) and is ignored at runtime."""
        csv_path = self.install / "_bmad" / "_config" / "skill-manifest.csv"
        if not csv_path.exists():
            raise FileNotFoundError(f"skill-manifest.csv not found at {csv_path}")
        skills_root = self.install / ".claude" / "skills"
        if not skills_root.exists():
            raise FileNotFoundError(f".claude/skills not found at {skills_root}")

        with open(csv_path, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                canonical_id = row["canonicalId"]
                skill_root = skills_root / canonical_id
                skill_md = skill_root / "SKILL.md"
                self._skills[canonical_id] = SkillInfo(
                    canonical_id=canonical_id,
                    name=row["name"],
                    description=row["description"],
                    module=row["module"],
                    skill_md_path=skill_md,
                    has_workflow=(skill_root / "workflow.md").exists(),
                    has_steps=(skill_root / "steps").exists(),
                    has_agents=(skill_root / "agents").exists(),
                    skill_root=skill_root,
                )

    def get(self, skill_id: str) -> Optional[SkillInfo]:
        return self._skills.get(skill_id)

    def list_all(self) -> list[SkillInfo]:
        return list(self._skills.values())

    def list_by_module(self, module: str) -> list[SkillInfo]:
        return [s for s in self._skills.values() if s.module == module]

    def search(self, query: str) -> list[SkillInfo]:
        q = query.lower()
        return [
            s for s in self._skills.values()
            if q in s.name.lower() or q in s.description.lower()
        ]

    def __len__(self) -> int:
        return len(self._skills)
