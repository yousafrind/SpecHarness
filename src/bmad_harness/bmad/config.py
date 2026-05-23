from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import Any, Optional


class BmadConfig:
    """Reads _bmad/config.toml (+ optional config.user.toml overlay)
    and resolves {variable} tokens in skill content."""

    _VAR_RE = re.compile(r"\{([a-zA-Z0-9_\-]+)\}")

    def __init__(self, bmad_install_path: Path):
        self.install = Path(bmad_install_path)
        self.raw: dict[str, Any] = {}
        self.user_raw: dict[str, Any] = {}

    def load(self) -> None:
        config_path = self.install / "_bmad" / "config.toml"
        if not config_path.exists():
            raise FileNotFoundError(f"config.toml not found at {config_path}")
        with open(config_path, "rb") as f:
            self.raw = tomllib.load(f)

        user_path = self.install / "_bmad" / "config.user.toml"
        if user_path.exists():
            with open(user_path, "rb") as f:
                self.user_raw = tomllib.load(f)

    @property
    def core(self) -> dict[str, Any]:
        merged = dict(self.raw.get("core", {}))
        merged.update(self.user_raw.get("core", {}))
        return merged

    def variables(self, project: Optional[Any] = None) -> dict[str, str]:
        core = self.core
        project_root = (
            str(Path(project.source_path)) if project is not None
            else str(self.install)
        )
        vars_: dict[str, str] = {
            "project-root": project_root,
            "project_root": project_root,
            "project_name": (
                project.name if project is not None else core.get("project_name", "project")
            ),
            "project-name": (
                project.name if project is not None else core.get("project_name", "project")
            ),
            "output_folder": core.get("output_folder", f"{project_root}/_bmad-output"),
            "user_name": core.get("user_name", ""),
            "communication_language": core.get("communication_language", "English"),
            "document_output_language": core.get("document_output_language", "English"),
        }
        # Resolve nested {project-root} references in values
        resolved: dict[str, str] = {}
        for k, v in vars_.items():
            resolved[k] = self._sub(str(v), vars_, _depth=0)
        return resolved

    def resolve_variables(self, text: str, project: Optional[Any] = None) -> str:
        return self._sub(text, self.variables(project), _depth=0)

    def _sub(self, text: str, vars_: dict[str, str], _depth: int) -> str:
        if _depth > 5:
            return text

        def repl(m: re.Match) -> str:
            key = m.group(1)
            if key in vars_:
                return vars_[key]
            return m.group(0)

        new_text = self._VAR_RE.sub(repl, text)
        if new_text == text:
            return new_text
        return self._sub(new_text, vars_, _depth + 1)
