from __future__ import annotations

import asyncio
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


# The BMAD install ships story-automator as a Python package under the
# .claude/skills tree (NOT under _bmad/automator/ — that path in older
# specs is wrong for 6.7.0).
_AUTOMATOR_SUBPATH = Path(".claude") / "skills" / "bmad-story-automator"
_COMPLEXITY_RULES_SUBPATH = _AUTOMATOR_SUBPATH / "data" / "complexity-rules.json"


class BmadScriptError(RuntimeError):
    """Raised when a BMAD script exits non-zero or returns invalid JSON."""

    def __init__(self, message: str, *, exit_code: int = -1,
                 stdout: str = "", stderr: str = ""):
        super().__init__(message)
        self.exit_code = exit_code
        self.stdout = stdout
        self.stderr = stderr


@dataclass
class ScriptResult:
    exit_code: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        return self.exit_code == 0


class BmadScripts:
    """Thin async wrapper around the BMAD story-automator Python package.

    Each method runs the corresponding `python -m story_automator <subcommand>`
    invocation in a subprocess with PYTHONPATH pointing at the package's src/
    dir, captures stdout, and parses it as JSON.

    Reuses BMAD's own implementation — zero reimplementation in Python here."""

    def __init__(self, bmad_install_path: Path,
                 python_executable: Optional[str] = None):
        self.install = Path(bmad_install_path).resolve()
        self.automator_root = self.install / _AUTOMATOR_SUBPATH
        self.src_path = self.automator_root / "src"
        self.complexity_rules = self.install / _COMPLEXITY_RULES_SUBPATH
        self.python = python_executable or sys.executable

        if not (self.src_path / "story_automator").is_dir():
            raise FileNotFoundError(
                f"BMAD story-automator package not found under {self.src_path}. "
                f"Expected at: {self.src_path / 'story_automator'}"
            )

    # ---- public API ----

    async def parse_epic(self, epic_path: str | Path) -> dict:
        """Parse an epic markdown file and return its story list."""
        result = await self._run("parse-epic", "--file", str(epic_path))
        return self._json_or_raise(result, "parse-epic")

    async def parse_story_complexity(
        self,
        epic_path: str | Path,
        story_id: str,
        rules_path: Optional[str | Path] = None,
    ) -> dict:
        """Score a story's complexity. Reads the story by its ID
        (e.g. "1.2") inside *epic_path*. Uses the install's default
        complexity-rules.json unless *rules_path* is supplied."""
        rules = Path(rules_path) if rules_path else self.complexity_rules
        if not Path(rules).is_file():
            raise FileNotFoundError(f"complexity rules not found at {rules}")
        result = await self._run(
            "parse-story",
            "--epic", str(epic_path),
            "--story", story_id,
            "--rules", str(rules),
        )
        return self._json_or_raise(result, "parse-story")

    async def state_latest_incomplete(self, output_folder: str | Path) -> dict:
        """Find the most recent state document that is not yet complete."""
        result = await self._run(
            "orchestrator-helper",
            "state-latest-incomplete",
            str(output_folder),
        )
        return self._json_or_raise(result, "orchestrator-helper state-latest-incomplete")

    async def epic_complete(self, epic_path: str | Path,
                            range_csv: str = "") -> dict:
        result = await self._run(
            "epic-complete", "--epic", str(epic_path),
            *(["--range", range_csv] if range_csv else []),
        )
        return self._json_or_raise(result, "epic-complete")

    async def run_raw(self, *args: str) -> ScriptResult:
        """Escape hatch: run an arbitrary story-automator subcommand and get
        the raw ScriptResult (no JSON parsing). Useful for diagnostics or
        commands whose output is not JSON."""
        return await self._run(*args)

    # ---- internals ----

    async def _run(self, *args: str) -> ScriptResult:
        env = os.environ.copy()
        existing = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = (
            f"{self.src_path}{os.pathsep}{existing}" if existing else str(self.src_path)
        )
        proc = await asyncio.create_subprocess_exec(
            self.python, "-m", "story_automator", *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        stdout_b, stderr_b = await proc.communicate()
        return ScriptResult(
            exit_code=proc.returncode or 0,
            stdout=stdout_b.decode("utf-8", errors="replace"),
            stderr=stderr_b.decode("utf-8", errors="replace"),
        )

    @staticmethod
    def _json_or_raise(result: ScriptResult, command: str) -> dict:
        text = result.stdout.strip()
        try:
            payload = json.loads(text) if text else {}
        except json.JSONDecodeError as e:
            raise BmadScriptError(
                f"{command} did not return valid JSON: {e.msg}",
                exit_code=result.exit_code,
                stdout=result.stdout,
                stderr=result.stderr,
            )
        if result.exit_code != 0 or (isinstance(payload, dict) and payload.get("ok") is False):
            raise BmadScriptError(
                f"{command} failed: {payload.get('error') if isinstance(payload, dict) else 'unknown'}",
                exit_code=result.exit_code,
                stdout=result.stdout,
                stderr=result.stderr,
            )
        return payload
