from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import AsyncIterator, Optional

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from .bmad.config import BmadConfig
from .bmad.registry import BmadRegistry
from .db.models import Project, SkillSession
from .automator.orchestrator import AutomatorOrchestrator
from .bmad.scripts import BmadScripts
from .db.repositories import (
    ImplementationRunRepository,
    ProjectRepository,
    SkillSessionRepository,
    StoryRunRepository,
    TenantRepository,
)
from .events import HarnessEvent
from .llm.base import LLMProvider
from .llm.deepseek import DeepSeekProvider
from .llm.anthropic import AnthropicProvider
from .llm.openai_provider import OpenAIProvider
from .session.runner import END_SENTINEL, SkillRunner
from .session.manager import ProjectSessionManager, ProjectState, StepResult


HARNESS_DB_NAME = "harness.db"
HARNESS_CONFIG_NAME = "harness.json"


class Harness:
    def __init__(
        self,
        bmad_install_path: str,
        storage_path: str,
        default_provider: str = "deepseek",
        api_keys: Optional[dict] = None,
        ui_port: int = 8080,
    ):
        self.bmad_install = Path(bmad_install_path).resolve()
        self.storage = Path(storage_path).resolve()
        self.storage.mkdir(parents=True, exist_ok=True)

        self.registry = BmadRegistry(self.bmad_install)
        self.registry.load()

        self.config = BmadConfig(self.bmad_install)
        self.config.load()

        db_url = f"sqlite+aiosqlite:///{(self.storage / HARNESS_DB_NAME).as_posix()}"
        self._engine = create_async_engine(db_url, future=True)
        self._db_session_factory = async_sessionmaker(self._engine, expire_on_commit=False)

        self._default_provider = default_provider
        self._api_keys = self._resolve_api_keys(api_keys)
        self._providers: dict[str, LLMProvider] = self._build_providers(self._api_keys)
        self._ui_port = ui_port
        self.active_project: Optional[Project] = None

        # Per-session input queues for paused SkillRunner generators.
        self._input_queues: dict[str, asyncio.Queue] = {}

        # Per-project session managers (keyed by project id).
        self._managers: dict[str, ProjectSessionManager] = {}

        # Per-project Studio services (the user-facing layer).
        self._studios: dict = {}

        # Subscribers to harness-wide event stream (used by UI agent feed).
        self._event_handlers: list = []

    # ---- providers ----
    @staticmethod
    def _resolve_api_keys(api_keys: Optional[dict]) -> dict:
        import os
        keys = dict(api_keys or {})
        keys.setdefault("deepseek", os.environ.get("DEEPSEEK_API_KEY"))
        keys.setdefault("anthropic", os.environ.get("ANTHROPIC_API_KEY"))
        keys.setdefault("openai", os.environ.get("OPENAI_API_KEY"))
        return {k: v for k, v in keys.items() if v}

    @staticmethod
    def _build_providers(api_keys: dict) -> dict[str, LLMProvider]:
        providers: dict[str, LLMProvider] = {}
        if api_keys.get("deepseek"):
            providers["deepseek"] = DeepSeekProvider(api_keys["deepseek"])
        if api_keys.get("anthropic"):
            providers["anthropic"] = AnthropicProvider(api_keys["anthropic"])
        if api_keys.get("openai"):
            providers["openai"] = OpenAIProvider(api_keys["openai"])
        return providers

    def get_provider(self, name: Optional[str] = None) -> LLMProvider:
        target = name or self._default_provider
        if target not in self._providers:
            available = list(self._providers) or ["<none configured>"]
            raise KeyError(
                f"Provider '{target}' not configured. Available: {available}. "
                f"Set the corresponding API key in env or pass api_keys=..."
            )
        return self._providers[target]

    @property
    def available_providers(self) -> list[str]:
        return list(self._providers)

    # ---- session factory ----
    def session(self):
        return self._db_session_factory()

    # ---- project ops ----
    async def create_project(
        self,
        name: str,
        source_path: str,
        description: Optional[str] = None,
        provider: Optional[str] = None,
    ) -> Project:
        project_storage = self.storage / "projects" / name.lower().replace(" ", "-")
        output_path = project_storage / "_bmad-output"
        output_path.mkdir(parents=True, exist_ok=True)
        (project_storage / "sandboxes").mkdir(parents=True, exist_ok=True)

        async with self._db_session_factory() as db:
            tenant = await TenantRepository(db).get_or_create_local()
            project = await ProjectRepository(db).create(
                name=name,
                source_path=str(Path(source_path).resolve()),
                output_path=str(output_path),
                bmad_install_path=str(self.bmad_install),
                description=description,
                default_provider=provider or self._default_provider,
                tenant_id=tenant.id,
            )
        return project

    async def get_project(self, name_or_id: str) -> Optional[Project]:
        async with self._db_session_factory() as db:
            repo = ProjectRepository(db)
            project = await repo.get_by_name(name_or_id)
            if project is None:
                project = await repo.get_by_id(name_or_id)
            return project

    async def list_projects(self) -> list[Project]:
        async with self._db_session_factory() as db:
            projects = await ProjectRepository(db).list_all()
            return list(projects)

    # ---- skill / session ops ----

    async def run_skill(
        self,
        skill_id: str,
        user_input: Optional[str],
        project_id: Optional[str] = None,
        project_name: Optional[str] = None,
        session_id: Optional[str] = None,
        provider_name: Optional[str] = None,
    ) -> AsyncIterator[HarnessEvent]:
        project = await self._resolve_project(project_id, project_name, session_id)
        provider = self.get_provider(provider_name or project.default_provider)
        runner = SkillRunner(
            self.registry, self.config, self._db_session_factory, self._input_queues
        )
        async for event in runner.run(
            skill_id=skill_id,
            project=project,
            provider=provider,
            initial_input=user_input,
            session_id=session_id,
        ):
            self._emit(event)
            yield event

    async def provide_input(self, session_id: str, text: str) -> None:
        queue = self._input_queues.get(session_id)
        if queue is None:
            raise KeyError(f"No active runner for session {session_id}")
        await queue.put(text)

    async def end_session(self, session_id: str) -> None:
        """Signal the runner to exit cleanly (used on Ctrl+C / done)."""
        queue = self._input_queues.get(session_id)
        if queue is not None:
            await queue.put(END_SENTINEL)

    # ---- automator ----

    async def run_automator(
        self,
        epic_path: str,
        project_name: Optional[str] = None,
        project_id: Optional[str] = None,
        max_stories: Optional[int] = None,
        provider_name: Optional[str] = None,
    ) -> AsyncIterator[HarnessEvent]:
        """Run an epic through the full 4-phase automator. Yields events
        (StoryStarted, PhaseStarted, ...). Also broadcasts via _emit."""
        project = await self._resolve_project(project_id, project_name, None)
        provider = self.get_provider(provider_name or project.default_provider)
        scripts = BmadScripts(self.bmad_install)

        async with self._db_session_factory() as db:
            run = await ImplementationRunRepository(db).create(
                project_id=project.id,
                epic_name=Path(epic_path).stem,
                provider=provider.name,
            )

        orchestrator = AutomatorOrchestrator(
            registry=self.registry,
            provider=provider,
            config=self.config,
            db_session_factory=self._db_session_factory,
            scripts=scripts,
            input_queues=self._input_queues,
            sandboxes_root=Path(project.output_path).parent / "sandboxes",
            emit=self._emit,
        )
        async for event in orchestrator.run_epic(
            epic_path=Path(epic_path), project=project, run_id=run.id,
            max_stories=max_stories,
        ):
            yield event

    async def list_implementation_runs(self, project_id: str) -> list:
        async with self._db_session_factory() as db:
            rows = await ImplementationRunRepository(db).list_for_project(project_id)
            return list(rows)

    async def list_story_runs(
        self, project_id: str, status: Optional[str] = None,
    ) -> list:
        async with self._db_session_factory() as db:
            rows = await StoryRunRepository(db).list_for_project(project_id, status=status)
            return list(rows)

    # ---- event broadcasting (for UI subscribers) ----

    def on_event(self, handler) -> None:
        """Register a callable that will receive every HarnessEvent."""
        self._event_handlers.append(handler)

    def off_event(self, handler) -> None:
        if handler in self._event_handlers:
            self._event_handlers.remove(handler)

    def _emit(self, event) -> None:
        for h in list(self._event_handlers):
            try:
                h(event)
            except Exception:
                # never let a bad subscriber break the stream
                pass

    def start_ui(self, project_name: Optional[str] = None) -> None:
        """[Power-user] Launch the legacy BMAD-branded UI. Blocks until stopped.
        End users should call start_studio() instead."""
        from .ui.app import create_app
        from nicegui import ui as _ui
        create_app(self, project_name=project_name)
        _ui.run(port=self._ui_port, show=True, reload=False,
                title="BMAD Harness", favicon="🧬")

    def start_studio(
        self,
        project_name: Optional[str] = None,
        port: Optional[int] = None,
        show_browser: bool = True,
    ) -> None:
        """Launch the Studio UI. Blocks until the server is stopped."""
        from .studio.ui import create_studio_app
        from nicegui import ui as _ui
        create_studio_app(self, project_name=project_name)
        _ui.run(
            port=port or self._ui_port,
            show=show_browser,
            reload=False,
            title="Studio",
            favicon="🎨",
        )

    async def get_studio(self, project_id: str):
        """Return (or create) the StudioService for a project."""
        from .studio.service import StudioService
        if project_id not in self._studios:
            project = await self._resolve_project(project_id, None, None)
            provider = self.get_provider(project.default_provider)
            self._studios[project_id] = StudioService(
                project=project,
                registry=self.registry,
                config=self.config,
                provider=provider,
                db_session_factory=self._db_session_factory,
                input_queues=self._input_queues,
                emit=self._emit,
            )
        return self._studios[project_id]

    async def get_session_manager(self, project_id: str) -> ProjectSessionManager:
        """Return (or create) the ProjectSessionManager for *project_id*."""
        if project_id not in self._managers:
            project = await self._resolve_project(project_id, None, None)
            runner = SkillRunner(
                self.registry,
                self.config,
                self._db_session_factory,
                self._input_queues,
            )
            provider = self.get_provider(project.default_provider)
            self._managers[project_id] = ProjectSessionManager(
                project=project,
                runner=runner,
                db=self._db_session_factory,
                provider=provider,
                end_session=self.end_session,
            )
        return self._managers[project_id]

    async def approve(self, project_id: str) -> StepResult:
        mgr = await self.get_session_manager(project_id)
        return await mgr.approve()

    async def reject(self, project_id: str, feedback: str) -> StepResult:
        mgr = await self.get_session_manager(project_id)
        return await mgr.reject(feedback)

    async def list_sessions(
        self, project_id: Optional[str] = None, project_name: Optional[str] = None
    ) -> list[SkillSession]:
        async with self._db_session_factory() as db:
            repo = SkillSessionRepository(db)
            if project_name or project_id:
                project = await self._resolve_project(project_id, project_name, None)
                rows = await repo.list_for_project(project.id)
            else:
                rows = await repo.list_all()
            return list(rows)

    async def get_session(self, session_id: str) -> Optional[SkillSession]:
        async with self._db_session_factory() as db:
            return await SkillSessionRepository(db).get(session_id)

    async def _resolve_project(
        self,
        project_id: Optional[str],
        project_name: Optional[str],
        session_id: Optional[str],
    ) -> Project:
        if session_id:
            session = await self.get_session(session_id)
            if session is None:
                raise KeyError(f"Session not found: {session_id}")
            async with self._db_session_factory() as db:
                project = await ProjectRepository(db).get_by_id(session.project_id)
            if project is None:
                raise KeyError(f"Project for session {session_id} missing")
            return project
        if project_id:
            async with self._db_session_factory() as db:
                project = await ProjectRepository(db).get_by_id(project_id)
            if project is None:
                raise KeyError(f"Project id not found: {project_id}")
            return project
        if project_name:
            async with self._db_session_factory() as db:
                project = await ProjectRepository(db).get_by_name(project_name)
            if project is None:
                raise KeyError(f"Project not found: {project_name}")
            return project
        raise ValueError("Must supply project_id, project_name, or session_id")

    # ---- harness-level config persistence ----
    @staticmethod
    def write_harness_config(storage_path: Path, bmad_install_path: Path,
                             default_provider: str = "deepseek") -> Path:
        storage_path.mkdir(parents=True, exist_ok=True)
        cfg_path = storage_path / HARNESS_CONFIG_NAME
        cfg_path.write_text(
            json.dumps(
                {
                    "bmad_install_path": str(bmad_install_path.resolve()),
                    "storage_path": str(storage_path.resolve()),
                    "default_provider": default_provider,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        return cfg_path

    @staticmethod
    def read_harness_config(storage_path: Path) -> dict:
        cfg_path = storage_path / HARNESS_CONFIG_NAME
        if not cfg_path.exists():
            raise FileNotFoundError(
                f"Harness not initialized at {storage_path}. Run `bmad-harness init` first."
            )
        return json.loads(cfg_path.read_text(encoding="utf-8"))
