# bmad_harness_v2.md — BMAD Harness Platform Complete Spec

## The One-Line Description

A Python harness that wraps a full BMAD install, routes any of its 120 skills
to DeepSeek / Anthropic / OpenAI, manages per-project state in SQLite, replaces
the story automator's tmux sessions with Python asyncio tasks, and surfaces
everything in a NiceGUI local web UI — built multi-tenant-ready from day one.

---

## What This Is Not

- Not a reimplementation of BMAD logic in Python (v1 mistake)
- Not a fork of BMAD (BMAD install lives in the repo, untouched)
- Not tightly coupled to one LLM provider
- Not a CLI tool that grew into a platform — it is a platform from day one

---

## Repository Layout

```
bmad-harness/
│
├── bmad_install/                      ← FULL BMAD install copied here ONCE
│   ├── .claude/skills/                ← 120 skill folders (read-only at runtime)
│   └── _bmad/                         ← config, manifests, module sources, scripts
│       ├── _config/
│       │   ├── skill-manifest.csv     ← THE registry (120 rows)
│       │   └── manifest.yaml          ← module versions
│       ├── config.toml                ← global defaults
│       ├── config.user.toml           ← user overrides
│       ├── custom/                    ← per-skill overrides
│       ├── scripts/                   ← resolve_customization.py, resolve_config.py
│       ├── core/, bmm/, tea/          ← module source files
│       ├── automator/                 ← story automator + scripts (REUSED via subprocess)
│       │   └── bmad-story-automator/
│       │       ├── scripts/           ← parse-epic, parse-story, orchestrator-helper
│       │       └── steps-c/           ← step files (REUSED as LLM prompts)
│       └── [bmb/, cis/, gds/, wds/]  ← other modules
│
├── storage/                           ← runtime data (gitignored)
│   └── projects/
│       └── {project_id}/
│           ├── source/                ← user's actual codebase
│           ├── _bmad-output/          ← BMAD artifacts (briefs, PRDs, stories)
│           │   ├── planning-artifacts/
│           │   └── implementation-artifacts/
│           ├── custom/                ← per-project BMAD overrides
│           └── sandboxes/             ← coding sandboxes (copy-on-write)
│
├── src/
│   └── bmad_harness/
│       ├── __init__.py                ← exports Harness
│       ├── harness.py                 ← top-level entry point
│       │
│       ├── db/
│       │   ├── models.py              ← all tables (multi-tenant-ready)
│       │   └── repositories.py        ← one repo class per table
│       │
│       ├── bmad/
│       │   ├── registry.py            ← parse skill-manifest.csv → SkillInfo dict
│       │   ├── config.py              ← read _bmad/config.toml, resolve {variables}
│       │   └── scripts.py             ← thin wrappers around _bmad/automator/scripts/
│       │
│       ├── llm/
│       │   ├── base.py                ← LLMProvider ABC
│       │   ├── router.py              ← skill_id → tier → model
│       │   ├── deepseek.py            ← default provider
│       │   ├── anthropic.py
│       │   └── openai_provider.py
│       │
│       ├── session/
│       │   ├── manager.py             ← ProjectSessionManager: state machine
│       │   ├── runner.py              ← SkillRunner: thin 20-line conversation loop
│       │   └── context.py             ← assemble what goes into each LLM call
│       │
│       ├── automator/
│       │   ├── orchestrator.py        ← replaces tmux: asyncio tasks per story
│       │   ├── sandbox.py             ← VenvSandbox (copy-on-write)
│       │   └── story_runner.py        ← one story: dev → qa → review → retro
│       │
│       ├── artifacts/
│       │   └── watcher.py             ← watch _bmad-output/ for new/changed files
│       │
│       └── ui/
│           ├── app.py                 ← NiceGUI entry point, localhost:8080
│           ├── pages/
│           │   ├── chat.py            ← main skill conversation panel
│           │   ├── sprint_board.py    ← kanban: story cards
│           │   ├── agent_feed.py      ← live automator task stream
│           │   └── decisions.py       ← approval/rejection modals
│           └── widgets/
│               ├── skill_picker.py    ← searchable skill selector (all 120)
│               └── provider_selector.py
│
├── tests/
│   ├── unit/
│   └── integration/
│
├── pyproject.toml
├── alembic.ini
├── migrations/versions/
└── .env.example
```

---

## The DB Schema (Multi-Tenant-Ready From Day One)

`tenant_id` is on every table. Nullable now (single-user local). Non-nullable
when the SaaS layer adds auth. No migration needed at that point — just add
NOT NULL constraint and backfill.

```python
# src/bmad_harness/db/models.py

class Tenant(Base):
    """Placeholder for SaaS. One row for local use: id='local'."""
    __tablename__ = "tenants"
    id: UUID
    name: str                          # 'local' for single-user
    created_at: datetime


class Project(Base):
    """One row per user project. Isolated storage path."""
    __tablename__ = "projects"
    id: UUID
    tenant_id: UUID | None             # FK → tenants.id (nullable now)
    name: str
    description: str | None
    source_path: str                   # absolute path to user's codebase
    output_path: str                   # absolute path to _bmad-output/
    bmad_install_path: str             # absolute path to bmad_install/
    default_provider: str              # 'deepseek' | 'anthropic' | 'openai'
    default_model_tier: str            # 'auto' | 'heavy' | 'medium' | 'code'
    created_at: datetime
    updated_at: datetime


class SkillSession(Base):
    """One conversation with one skill (any of the 120)."""
    __tablename__ = "skill_sessions"
    id: UUID
    tenant_id: UUID | None
    project_id: UUID
    skill_id: str                      # canonicalId from skill-manifest.csv
    skill_name: str                    # human name
    provider: str                      # which LLM provider was used
    model: str                         # which specific model
    status: str                        # 'active'|'suspended'|'complete'|'error'
    suspended_reason: str | None       # 'awaiting_approval'|'awaiting_input'
    pending_question: str | None
    artifact_path: str | None          # path to output file if skill produced one
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None


class ConversationTurn(Base):
    """One message in a skill session."""
    __tablename__ = "conversation_turns"
    id: UUID
    tenant_id: UUID | None
    session_id: UUID
    role: str                          # 'system'|'user'|'assistant'
    content: str
    token_count: int | None
    created_at: datetime


class Artifact(Base):
    """Any file produced by a skill (brief, PRD, story, etc.)."""
    __tablename__ = "artifacts"
    id: UUID
    tenant_id: UUID | None
    project_id: UUID
    session_id: UUID | None
    artifact_type: str                 # 'brief'|'prd'|'architecture'|'story'|
                                       # 'epic'|'tech-spec'|'test-plan'|etc.
    name: str
    file_path: str                     # absolute path on disk
    version: int                       # increments on edit
    status: str                        # 'draft'|'approved'|'stale'
    approved_at: datetime | None
    created_at: datetime
    updated_at: datetime


class ImplementationRun(Base):
    """One story automator run (replaces tmux session)."""
    __tablename__ = "implementation_runs"
    id: UUID
    tenant_id: UUID | None
    project_id: UUID
    epic_name: str
    status: str                        # 'queued'|'running'|'paused'|
                                       # 'complete'|'failed'
    stories_total: int
    stories_complete: int
    stories_failed: int
    provider: str
    model_tier: str
    sandbox_path: str | None
    started_at: datetime | None
    completed_at: datetime | None
    error_message: str | None
    created_at: datetime
    updated_at: datetime


class StoryRun(Base):
    """One story within an ImplementationRun."""
    __tablename__ = "story_runs"
    id: UUID
    tenant_id: UUID | None
    run_id: UUID
    story_file: str                    # path to story .md file
    story_title: str
    complexity: str                    # 'small'|'medium'|'large' (from BMAD scripts)
    complexity_score: int
    current_phase: str                 # 'create'|'dev'|'qa'|'review'|'retro'
    status: str                        # 'queued'|'running'|'complete'|'failed'
    review_attempts: int               # auto-fix retry count
    branch_name: str | None
    commit_hash: str | None
    started_at: datetime | None
    completed_at: datetime | None
    error_message: str | None
    created_at: datetime


class StoryPhaseLog(Base):
    """Log of each phase's LLM output for a story run."""
    __tablename__ = "story_phase_logs"
    id: UUID
    tenant_id: UUID | None
    story_run_id: UUID
    phase: str                         # 'create'|'dev'|'qa'|'review'|'retro'
    provider: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    output_summary: str                # first 500 chars of LLM output
    status: str                        # 'complete'|'failed'|'auto_fixed'
    duration_ms: int
    created_at: datetime


class Decision(Base):
    """A point where the automator paused for user input."""
    __tablename__ = "decisions"
    id: UUID
    tenant_id: UUID | None
    run_id: UUID
    story_run_id: UUID | None
    question: str
    options: list[str]                 # JSON
    context: str
    chosen_option: str | None
    resolved_at: datetime | None
    created_at: datetime
```

**Total: 9 tables.** Lean. No duplication of BMAD's own artifact files — we track
metadata and file paths, BMAD writes the actual content.

---

## The BMAD Registry (One CSV Parse)

```python
# src/bmad_harness/bmad/registry.py

import csv
from dataclasses import dataclass
from pathlib import Path

@dataclass
class SkillInfo:
    canonical_id: str
    name: str
    description: str
    module: str
    skill_md_path: Path              # absolute path to SKILL.md
    has_workflow: bool               # workflow.md present?
    has_steps: bool                  # steps/ directory present?
    has_agents: bool                 # agents/ directory present?
    skill_root: Path                 # parent directory of SKILL.md

class BmadRegistry:
    """Loads once at startup. Source of truth for all 120 skills."""

    def __init__(self, bmad_install_path: Path):
        self.install = bmad_install_path
        self._skills: dict[str, SkillInfo] = {}

    def load(self) -> None:
        csv_path = self.install / "_bmad/_config/skill-manifest.csv"
        with open(csv_path, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                skill_md = self.install / row["path"]
                skill_root = skill_md.parent
                self._skills[row["canonicalId"]] = SkillInfo(
                    canonical_id=row["canonicalId"],
                    name=row["name"],
                    description=row["description"],
                    module=row["module"],
                    skill_md_path=skill_md,
                    has_workflow=(skill_root / "workflow.md").exists(),
                    has_steps=(skill_root / "steps").exists(),
                    has_agents=(skill_root / "agents").exists(),
                    skill_root=skill_root,
                )

    def get(self, skill_id: str) -> SkillInfo | None:
        return self._skills.get(skill_id)

    def list_all(self) -> list[SkillInfo]:
        return list(self._skills.values())

    def list_by_module(self, module: str) -> list[SkillInfo]:
        return [s for s in self._skills.values() if s.module == module]

    def search(self, query: str) -> list[SkillInfo]:
        """Search by name or description (for skill picker UI)."""
        q = query.lower()
        return [s for s in self._skills.values()
                if q in s.name.lower() or q in s.description.lower()]
```

---

## The Thin Skill Runner

```python
# src/bmad_harness/session/runner.py

class SkillRunner:
    """
    Runs any of the 120 BMAD skills against any LLM provider.
    
    The LLM reads the SKILL.md and follows its instructions natively.
    No step parsing. No stage detection. No handler zoo.
    Python manages the loop; the LLM IS the runtime.
    """

    def __init__(self, registry: BmadRegistry, db, config: BmadConfig):
        self.registry = registry
        self.db = db
        self.config = config

    async def run(
        self,
        skill_id: str,
        project: Project,
        provider: LLMProvider,
        initial_input: str | None = None,
        session_id: UUID | None = None,
    ) -> AsyncIterator[HarnessEvent]:

        skill = self.registry.get(skill_id)
        if not skill:
            yield ErrorEvent(message=f"Unknown skill: {skill_id}")
            return

        # Load skill content
        skill_md = skill.skill_md_path.read_text(encoding="utf-8")

        # If skill delegates to workflow.md, load that instead
        if skill.has_workflow:
            workflow_md = (skill.skill_root / "workflow.md").read_text("utf-8")
            skill_md = skill_md + "\n\n---\n\n" + workflow_md

        # Resolve {variables} — project name, output folder, etc.
        skill_md = self.config.resolve_variables(skill_md, project)

        # Load or create session
        session = await self._get_or_create_session(
            skill_id, skill.name, project, provider, session_id
        )

        # Build conversation history from DB
        history = await ConversationTurnRepository(self.db).list_for_session(session.id)
        messages = [{"role": t.role, "content": t.content} for t in history]

        # First call: system prompt is the skill
        if not messages:
            messages = [{"role": "system", "content": skill_md}]
            if initial_input:
                messages.append({"role": "user", "content": initial_input})
                await ConversationTurnRepository(self.db).add(
                    session.id, "user", initial_input
                )

        # Conversation loop
        while True:
            response_chunks = []
            async for chunk in provider.stream(messages):
                response_chunks.append(chunk)
                yield StreamToken(session_id=str(session.id), token=chunk)

            response = "".join(response_chunks)
            messages.append({"role": "assistant", "content": response})
            await ConversationTurnRepository(self.db).add(session.id, "assistant", response)

            # Check if skill produced an artifact (file written to _bmad-output/)
            await self._sync_artifacts(project, session)

            # Suspend: surface to UI for user reply
            session.status = "suspended"
            session.suspended_reason = "awaiting_input"
            await SkillSessionRepository(self.db).save(session)
            yield AwaitingInput(session_id=str(session.id), last_response=response)

            # Wait for user reply (provided via session.provide_input())
            user_input = await self._wait_for_input(session.id)
            if user_input is None:
                break

            messages.append({"role": "user", "content": user_input})
            await ConversationTurnRepository(self.db).add(session.id, "user", user_input)
            session.status = "active"
            await SkillSessionRepository(self.db).save(session)
```

---

## The LLM Providers

```python
# src/bmad_harness/llm/base.py

from abc import ABC, abstractmethod

SKILL_TIERS = {
    # Heavy reasoning
    "bmad-prd": "heavy",
    "bmad-create-architecture": "heavy",
    "bmad-product-brief": "heavy",
    "bmad-prfaq": "heavy",
    "gds-gdd": "heavy",
    "wds-4-ux-design": "heavy",

    # Code generation
    "bmad-dev-story": "code",
    "bmad-quick-dev": "code",
    "gds-dev-story": "code",
    "gds-quick-dev": "code",

    # Default: medium (covers ~110 of 120 skills)
    "_default": "medium",
}

class LLMProvider(ABC):
    name: str
    models: dict[str, str]           # tier → model name

    @abstractmethod
    async def stream(
        self,
        messages: list[dict],
        model: str | None = None,
        temperature: float = 0.7,
    ) -> AsyncIterator[str]: ...

    def model_for_skill(self, skill_id: str) -> str:
        tier = SKILL_TIERS.get(skill_id, SKILL_TIERS["_default"])
        return self.models[tier]


# src/bmad_harness/llm/deepseek.py
class DeepSeekProvider(LLMProvider):
    name = "deepseek"
    models = {
        "heavy":  "deepseek-reasoner",
        "medium": "deepseek-chat",
        "code":   "deepseek-chat",
    }
    base_url = "https://api.deepseek.com/v1"

    def __init__(self, api_key: str):
        self._client = AsyncOpenAI(api_key=api_key, base_url=self.base_url)

    async def stream(self, messages, model=None, temperature=0.7):
        m = model or self.models["medium"]
        response = await self._client.chat.completions.create(
            model=m, messages=messages,
            stream=True, temperature=temperature,
        )
        async for chunk in response:
            delta = chunk.choices[0].delta.content
            if delta:
                yield delta


# src/bmad_harness/llm/anthropic.py
class AnthropicProvider(LLMProvider):
    name = "anthropic"
    models = {
        "heavy":  "claude-sonnet-4-5",
        "medium": "claude-haiku-3-5",
        "code":   "claude-sonnet-4-5",
    }
    # Uses anthropic SDK directly (not OpenAI-compatible)


# src/bmad_harness/llm/openai_provider.py
class OpenAIProvider(LLMProvider):
    name = "openai"
    models = {
        "heavy":  "o3-mini",
        "medium": "gpt-4o-mini",
        "code":   "gpt-4o",
    }
    # Uses OpenAI SDK, base_url = default OpenAI
```

---

## The Automator: tmux → asyncio

```python
# src/bmad_harness/automator/orchestrator.py

class AutomatorOrchestrator:
    """
    Replaces the tmux-based story-automator.
    
    Instead of spawning tmux windows, we spawn asyncio tasks.
    Instead of terminal output, we emit events to the NiceGUI feed.
    The BMAD step files and scripts are REUSED directly.
    """

    def __init__(self, registry, provider, db, config):
        self.registry = registry
        self.provider = provider
        self.db = db
        self.config = config
        self._scripts = BmadScripts(config.bmad_install_path)

    async def run_epic(
        self,
        epic_path: Path,
        project: Project,
        run_id: UUID,
    ) -> AsyncIterator[HarnessEvent]:

        # Step 1: Parse epic using BMAD's own script (reused via subprocess)
        epic_data = await self._scripts.parse_epic(str(epic_path))
        stories = epic_data["stories"]

        # Step 2: Score complexity for each story (BMAD script, reused)
        for story in stories:
            complexity = await self._scripts.parse_story_complexity(story["path"])
            story["complexity"] = complexity["level"]    # small/medium/large
            story["score"] = complexity["score"]

        yield ComplexityMatrixReady(stories=stories)

        # Step 3: Run stories — sequentially by default, parallel if configured
        for story in stories:
            story_run = await StoryRunRepository(self.db).create(
                run_id=run_id,
                story_file=story["path"],
                story_title=story["title"],
                complexity=story["complexity"],
                complexity_score=story["score"],
            )

            yield StoryStarted(story_run_id=str(story_run.id), title=story["title"])

            async for event in self._run_one_story(story_run, project):
                yield event

            # Check if all stories in epic are done → trigger retrospective
            if await self._all_stories_done(run_id):
                async for event in self._run_retrospective(epic_path, project, run_id):
                    yield event

    async def _run_one_story(
        self, story_run: StoryRun, project: Project
    ) -> AsyncIterator[HarnessEvent]:
        """
        Runs the full BMAD build cycle for one story:
        create-story → dev-story → qa-generate-e2e-tests → code-review → (retro)
        
        Each phase = one SkillRunner call against the appropriate BMAD skill.
        """
        phases = [
            ("bmad-create-story",          "create"),
            ("bmad-dev-story",             "dev"),
            ("bmad-qa-generate-e2e-tests", "qa"),
            ("bmad-code-review",           "review"),
        ]

        for skill_id, phase_name in phases:
            story_run.current_phase = phase_name
            await StoryRunRepository(self.db).save(story_run)

            yield PhaseStarted(
                story_run_id=str(story_run.id),
                phase=phase_name,
                skill_id=skill_id,
            )

            runner = SkillRunner(self.registry, self.db, self.config)
            initial_prompt = self._build_phase_prompt(phase_name, story_run, project)

            async for event in runner.run(
                skill_id=skill_id,
                project=project,
                provider=self.provider,
                initial_input=initial_prompt,
            ):
                yield event  # stream tokens + events to UI

                if isinstance(event, AwaitingInput):
                    # Automator drives itself — provide the "continue" signal
                    # unless it's a genuine decision that needs the user
                    if self._needs_user_decision(event.last_response):
                        decision = await self._create_decision(story_run, event)
                        yield DecisionRequired(decision_id=str(decision.id),
                                               question=event.last_response)
                        user_choice = await self._wait_for_decision(decision.id)
                        await runner.provide_input(user_choice)
                    else:
                        await runner.provide_input("continue")

            # code-review: auto-fix loop (max 3 attempts)
            if phase_name == "review":
                async for event in self._auto_fix_loop(story_run, project):
                    yield event

        story_run.status = "complete"
        await StoryRunRepository(self.db).save(story_run)
        yield StoryComplete(story_run_id=str(story_run.id))
```

```python
# src/bmad_harness/bmad/scripts.py

class BmadScripts:
    """
    Thin wrappers around _bmad/automator/bmad-story-automator/scripts/.
    BMAD owns these scripts. We call them via subprocess. Zero reimplementation.
    """

    def __init__(self, bmad_install_path: Path):
        self.scripts_dir = (
            bmad_install_path
            / "_bmad/automator/bmad-story-automator/scripts"
        )

    async def parse_epic(self, epic_path: str) -> dict:
        return await self._run("parse-epic", epic_path)

    async def parse_story_complexity(self, story_path: str) -> dict:
        return await self._run("parse-story", "--rules", story_path)

    async def state_latest_incomplete(self, output_folder: str) -> dict:
        return await self._run("orchestrator-helper",
                               "state-latest-incomplete", output_folder)

    async def _run(self, *args) -> dict:
        script = self.scripts_dir / "story-automator"
        proc = await asyncio.create_subprocess_exec(
            "python", str(script), *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await proc.communicate()
        if proc.returncode != 0:
            raise RuntimeError(
                f"BMAD script failed: {stderr.decode()}"
            )
        return json.loads(stdout)
```

---

## The Sandbox (VenvSandbox — Copy-on-Write)

```python
# src/bmad_harness/automator/sandbox.py

class VenvSandbox:
    """
    Isolates coding agent work from the real project.
    
    setup():    shutil.copytree(source_path, sandbox_dir)
                git init + initial commit inside sandbox_dir
                git checkout -b story/{slug}
    run():      asyncio.create_subprocess_exec inside sandbox_dir
    commit():   git add -A && git commit -m "{message}"
    teardown(): delete sandbox on success, preserve on failure
    """

    def __init__(self, sandboxes_root: Path):
        self.sandboxes_root = sandboxes_root
        self._sandbox_dir: Path | None = None

    async def setup(self, source_path: Path, branch_name: str) -> Path:
        sandbox_dir = self.sandboxes_root / f"{branch_name}-{int(time.time())}"
        shutil.copytree(
            source_path, sandbox_dir,
            ignore=shutil.ignore_patterns(
                ".git", "__pycache__", "*.pyc",
                ".venv", "venv", "node_modules",
            )
        )
        env = {
            "GIT_AUTHOR_NAME": "bmad-harness",
            "GIT_AUTHOR_EMAIL": "harness@bmad.local",
            "GIT_COMMITTER_NAME": "bmad-harness",
            "GIT_COMMITTER_EMAIL": "harness@bmad.local",
        }
        await self._exec(["git", "init"], sandbox_dir)
        await self._exec(["git", "add", "-A"], sandbox_dir, env=env)
        await self._exec(["git", "commit", "-m", "sandbox-init"], sandbox_dir, env=env)
        await self._exec(["git", "checkout", "-b", branch_name], sandbox_dir)
        self._sandbox_dir = sandbox_dir
        return sandbox_dir

    async def run_command(
        self, command: list[str], timeout: int = 60
    ) -> tuple[int, str, str]:
        return await self._exec(command, self._sandbox_dir, timeout=timeout)

    async def commit(self, message: str, env: dict) -> str:
        await self._exec(["git", "add", "-A"], self._sandbox_dir, env=env)
        await self._exec(["git", "commit", "-m", message], self._sandbox_dir, env=env)
        rc, hash_, _ = await self._exec(
            ["git", "rev-parse", "HEAD"], self._sandbox_dir
        )
        return hash_.strip()

    async def teardown(self, success: bool) -> None:
        if self._sandbox_dir and self._sandbox_dir.exists():
            if success:
                shutil.rmtree(self._sandbox_dir, ignore_errors=True)
            # On failure: preserve for inspection

    async def _exec(
        self, cmd: list[str], cwd: Path,
        env: dict | None = None, timeout: int = 60
    ) -> tuple[int, str, str]:
        proc = await asyncio.create_subprocess_exec(
            *cmd, cwd=str(cwd),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        stdout, stderr = await asyncio.wait_for(
            proc.communicate(), timeout=timeout
        )
        return (
            proc.returncode or 0,
            stdout.decode("utf-8", errors="replace"),
            stderr.decode("utf-8", errors="replace"),
        )
```

---

## The Session Manager (Full Lifecycle State Machine)

```python
# src/bmad_harness/session/manager.py

from enum import Enum

class ProjectState(Enum):
    INCEPTION      = "inception"       # user describes idea
    SPECIFICATION  = "specification"   # brief → PRD → architecture
    DECOMPOSITION  = "decomposition"   # epics → stories
    IMPLEMENTATION = "implementation"  # automator runs

@dataclass
class StepResult:
    status: Literal["pending_approval", "awaiting_input", "complete", "error"]
    artifact: str                      # generated text, plan, diff
    artifact_type: str                 # 'brief'|'prd'|'plan'|'code_diff'|etc.
    prompt_for_user: str               # what to show in the UI
    session_id: str | None = None
    run_id: str | None = None

class ProjectSessionManager:
    """
    Manages the full project lifecycle.
    Pauses after every major output and waits for explicit user approval.
    
    No manual edits: user provides feedback → skill reruns with that feedback.
    No autonomous advancement: every state transition requires user approval.
    """

    def __init__(self, project: Project, runner: SkillRunner,
                 orchestrator: AutomatorOrchestrator, db):
        self.project = project
        self.runner = runner
        self.orchestrator = orchestrator
        self.db = db
        self._state = ProjectState.INCEPTION
        self._context: dict = {}        # accumulates artifacts across states

    async def step(
        self,
        user_input: str,
        feedback: str | None = None,
    ) -> StepResult:
        """
        Advance the project by one step.
        feedback=None: fresh input
        feedback="too technical": retry last skill with this correction
        """
        match self._state:
            case ProjectState.INCEPTION:
                return await self._run_inception(user_input, feedback)
            case ProjectState.SPECIFICATION:
                return await self._run_specification(user_input, feedback)
            case ProjectState.DECOMPOSITION:
                return await self._run_decomposition(user_input, feedback)
            case ProjectState.IMPLEMENTATION:
                return await self._run_implementation(user_input, feedback)

    async def approve(self) -> StepResult:
        """User approved the last artifact. Advance state."""
        transitions = {
            ProjectState.INCEPTION:      ProjectState.SPECIFICATION,
            ProjectState.SPECIFICATION:  ProjectState.DECOMPOSITION,
            ProjectState.DECOMPOSITION:  ProjectState.IMPLEMENTATION,
            ProjectState.IMPLEMENTATION: ProjectState.IMPLEMENTATION,
        }
        self._state = transitions[self._state]
        return StepResult(
            status="awaiting_input",
            artifact="",
            artifact_type="state_change",
            prompt_for_user=f"Ready for {self._state.value}. What would you like to do?",
        )

    async def reject(self, feedback: str) -> StepResult:
        """User rejected the last artifact. Retry with feedback."""
        return await self.step(user_input=feedback, feedback=feedback)
```

---

## The NiceGUI UI

```python
# src/bmad_harness/ui/app.py

from nicegui import ui

def create_app(harness: "Harness") -> None:

    @ui.page("/")
    def index():
        with ui.header().classes("bg-gray-900 text-white"):
            ui.label("BMAD Harness").classes("text-xl font-bold")
            ui.space()
            with ui.row():
                ui.label("Provider:").classes("self-center")
                ui.select(
                    ["deepseek", "anthropic", "openai"],
                    value=harness.active_project.default_provider
                    if harness.active_project else "deepseek",
                    on_change=lambda e: harness.set_provider(e.value),
                ).classes("w-32")

        with ui.tabs().classes("w-full") as tabs:
            chat_tab    = ui.tab("Chat")
            board_tab   = ui.tab("Sprint Board")
            feed_tab    = ui.tab("Agent Feed")

        with ui.tab_panels(tabs, value=chat_tab).classes("w-full h-screen"):
            with ui.tab_panel(chat_tab):
                _chat_page(harness)
            with ui.tab_panel(board_tab):
                _sprint_board(harness)
            with ui.tab_panel(feed_tab):
                _agent_feed(harness)


def _chat_page(harness):
    """
    Main interaction panel.
    Top: skill picker (searchable dropdown of all 120 skills)
    Middle: conversation log
    Bottom: input box + Approve / Reject buttons
    """
    state = {"session_id": None}

    with ui.column().classes("w-full h-full p-4 gap-4"):
        # Skill picker
        skills = harness.registry.list_all()
        skill_options = {s.canonical_id: f"[{s.module}] {s.name}" for s in skills}
        selected_skill = ui.select(
            skill_options,
            label="Select skill (or type to search)",
            with_input=True,
        ).classes("w-full")

        # Conversation log
        log = ui.log(max_lines=200).classes("w-full flex-1 font-mono text-sm")

        # Approve / Reject buttons (shown when pending_approval)
        approval_row = ui.row().classes("w-full gap-2")
        with approval_row:
            ui.button("✅ Approve", on_click=lambda: harness.approve(state["session_id"])
                      ).classes("bg-green-600 text-white")
            feedback_input = ui.input(placeholder="Rejection reason...").classes("flex-1")
            ui.button("❌ Reject", on_click=lambda: harness.reject(
                state["session_id"], feedback_input.value)
                      ).classes("bg-red-600 text-white")

        # Input
        with ui.row().classes("w-full gap-2"):
            msg_input = ui.input(placeholder="Type here...").classes("flex-1")
            async def send():
                text = msg_input.value
                msg_input.value = ""
                log.push(f"[You] {text}")
                async for event in harness.send_message(
                    selected_skill.value, text, state["session_id"]
                ):
                    if hasattr(event, "token"):
                        log.push(event.token)
            ui.button("Send", on_click=send).classes("bg-blue-600 text-white")


def _sprint_board(harness):
    """Kanban columns by story status. 'Run Automator' button per epic."""
    if not harness.active_project:
        ui.label("No project selected.")
        return

    output_path = Path(harness.active_project.output_path)
    epics_dir = output_path / "implementation-artifacts" / "epics"

    with ui.row().classes("w-full gap-4 overflow-x-auto"):
        for status in ["queued", "running", "complete", "failed"]:
            with ui.column().classes("min-w-48 bg-gray-100 p-2 rounded"):
                ui.label(status.title()).classes("font-bold text-sm mb-2")
                runs = harness.db.list_story_runs(
                    harness.active_project.id, status=status
                )
                for run in runs:
                    with ui.card().classes("w-full mb-2 p-2"):
                        ui.label(run.story_title).classes("text-xs font-semibold")
                        ui.label(f"Phase: {run.current_phase}").classes("text-xs")
                        ui.badge(run.complexity).classes("text-xs")

    # Epic runner buttons
    ui.separator()
    ui.label("Run Automator").classes("font-bold mt-4")
    if epics_dir.exists():
        for epic_file in sorted(epics_dir.glob("*.md")):
            with ui.row().classes("gap-2 items-center"):
                ui.label(epic_file.stem).classes("text-sm")
                ui.button(
                    "▶ Run",
                    on_click=lambda f=epic_file: asyncio.create_task(
                        harness.run_automator(f)
                    )
                ).classes("bg-blue-500 text-white text-xs")


def _agent_feed(harness):
    """Live streaming log of automator events."""
    log = ui.log(max_lines=1000).classes("w-full h-96 font-mono text-xs bg-black text-green-400")
    harness.on_event(lambda e: log.push(
        f"[{getattr(e, 'phase', '')}] {getattr(e, 'token', str(e))}"
    ))
```

---

## The Harness Entry Point

```python
# src/bmad_harness/harness.py

class Harness:
    def __init__(
        self,
        bmad_install_path: str,
        storage_path: str,
        default_provider: str = "deepseek",
        api_keys: dict | None = None,
        ui_port: int = 8080,
    ):
        self.bmad_install = Path(bmad_install_path)
        self.storage = Path(storage_path)
        self.storage.mkdir(parents=True, exist_ok=True)

        # Registry: parse skill-manifest.csv once
        self.registry = BmadRegistry(self.bmad_install)
        self.registry.load()           # 120 skills in memory

        # Config: read _bmad/config.toml
        self.config = BmadConfig(self.bmad_install)
        self.config.load()

        # DB
        self._engine = create_async_engine(f"sqlite+aiosqlite:///{self.storage}/harness.db")
        self._db_session_factory = async_sessionmaker(self._engine)

        # LLM providers
        keys = api_keys or {}
        self._providers = {}
        if keys.get("deepseek"):
            self._providers["deepseek"] = DeepSeekProvider(keys["deepseek"])
        if keys.get("anthropic"):
            self._providers["anthropic"] = AnthropicProvider(keys["anthropic"])
        if keys.get("openai"):
            self._providers["openai"] = OpenAIProvider(keys["openai"])

        self._default_provider = default_provider
        self._event_handlers: list[callable] = []
        self.active_project: Project | None = None
        self._ui_port = ui_port

    async def create_project(
        self,
        name: str,
        source_path: str,
        description: str | None = None,
        provider: str | None = None,
    ) -> Project:
        project_storage = self.storage / "projects" / name.lower().replace(" ", "-")
        output_path = project_storage / "_bmad-output"
        output_path.mkdir(parents=True, exist_ok=True)

        async with self._db_session_factory() as db:
            project = await ProjectRepository(db).create(
                name=name,
                description=description,
                source_path=source_path,
                output_path=str(output_path),
                bmad_install_path=str(self.bmad_install),
                default_provider=provider or self._default_provider,
            )
        return project

    async def run_skill(
        self,
        skill_id: str,
        user_input: str,
        project_id: UUID | None = None,
        session_id: UUID | None = None,
    ) -> AsyncIterator[HarnessEvent]:
        project = await self._get_project(project_id)
        provider = self._providers[project.default_provider]

        async with self._db_session_factory() as db:
            runner = SkillRunner(self.registry, db, self.config)
            async for event in runner.run(
                skill_id, project, provider, user_input, session_id
            ):
                self._emit(event)
                yield event

    async def run_automator(self, epic_path: Path) -> None:
        project = self.active_project
        provider = self._providers[project.default_provider]

        async with self._db_session_factory() as db:
            run = await ImplementationRunRepository(db).create(
                project_id=project.id,
                epic_name=epic_path.stem,
                provider=provider.name,
            )
            orchestrator = AutomatorOrchestrator(
                self.registry, provider, db, self.config
            )
            async for event in orchestrator.run_epic(epic_path, project, run.id):
                self._emit(event)

    def start_ui(self) -> None:
        from .ui.app import create_app
        create_app(self)
        from nicegui import ui
        ui.run(port=self._ui_port, show=True, reload=False)

    def on_event(self, handler: callable) -> None:
        self._event_handlers.append(handler)

    def _emit(self, event) -> None:
        for h in self._event_handlers:
            h(event)
```

---

## pyproject.toml

```toml
[project]
name = "bmad-harness"
version = "0.1.0"
description = "BMAD Harness — multi-LLM driver for all 120 BMAD skills"
requires-python = ">=3.12"
license = { text = "Proprietary" }

dependencies = [
    "sqlalchemy[asyncio]>=2.0",
    "aiosqlite>=0.20",
    "alembic>=1.13",
    "openai>=1.50",          # used by DeepSeek + OpenAI providers
    "anthropic>=0.30",       # Anthropic native SDK
    "pyyaml>=6.0",
    "tomllib>=1.0",          # stdlib 3.11+ but explicit is fine
    "pydantic>=2.7",
    "typer>=0.12",
    "rich>=13.7",
    "nicegui>=1.4",
    "python-dotenv>=1.0",
]

[dependency-groups]
dev = [
    "pytest>=8.0",
    "pytest-asyncio>=0.23",
]

[project.scripts]
bmad-harness = "bmad_harness.cli.main:app"

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["src/bmad_harness"]

[tool.pytest.ini_options]
asyncio_mode = "auto"
testpaths = ["tests"]
pythonpath = ["src"]
```

---

## Build Phases

### Phase 1 — Foundation (1.5 days)
- `pyproject.toml`, `alembic.ini`
- DB models (9 tables) + migration
- `BmadRegistry.load()` — parse skill-manifest.csv
- `BmadConfig.load()` — read config.toml, resolve {variables}
- `Harness.__init__()` + `create_project()`
- CLI: `bmad-harness init`, `bmad-harness project create/list`

**Smoke test:**
```bash
bmad-harness init --bmad-install D:\bmad_harness\bmad_install --storage D:\bmad_harness\storage
bmad-harness project create "my-app" --source D:\my-app
```
Confirm: 9 tables in SQLite. `registry.list_all()` returns 120 skills.

---

### Phase 2 — LLM Providers (1 day)
- `LLMProvider` ABC
- `DeepSeekProvider`, `AnthropicProvider`, `OpenAIProvider`
- `SKILL_TIERS` routing dict
- Provider selection in Harness

**Smoke test:** Stream 10 tokens from each provider with a simple "say hello" message.
Confirm all three work and the tier→model mapping is correct.

---

### Phase 3 — Skill Runner (1.5 days)
- `SkillRunner.run()` — the thin 20-line conversation loop
- `ConversationTurnRepository`, `SkillSessionRepository`
- Variable substitution in skill content
- Session resume (load history from DB)
- CLI: `bmad-harness skill run <skill-id>`

**Smoke test:**
```bash
bmad-harness skill run bmad-brainstorming --project my-app
```
Mary's skill activates. First response streamed. Session row in DB.
Provide a reply. Second turn stored. Ctrl+C, resume — history reloaded correctly.

---

### Phase 4 — Session Manager + Approval Flow (1 day)
- `ProjectSessionManager` with `ProjectState` enum
- `StepResult` dataclass
- `step()`, `approve()`, `reject(feedback)` methods
- Full lifecycle: INCEPTION → SPECIFICATION → DECOMPOSITION → IMPLEMENTATION

**Smoke test:** Drive a full lifecycle via Python script (no UI):
```python
mgr = ProjectSessionManager(...)
result = await mgr.step("I want to build a fitness app")
assert result.status == "pending_approval"
await mgr.approve()
result = await mgr.step("let's write the PRD")
```

---

### Phase 5 — NiceGUI UI (2 days)
- `app.py` — layout, tabs, header
- `chat.py` — skill picker, conversation log, approve/reject buttons
- `sprint_board.py` — kanban, epic runner buttons
- `agent_feed.py` — streaming log
- Wire harness events to UI updates

**Smoke test:**
```bash
bmad-harness ui --project my-app
```
Browser opens. All three tabs render. Select `bmad-brainstorming` from skill picker.
Type a message. Tokens stream into the log. Approve/Reject buttons appear.

---

### Phase 6 — BMAD Scripts Integration (1 day)
- `BmadScripts` wrappers — `parse_epic`, `parse_story_complexity`,
  `state_latest_incomplete`
- Wire into `AutomatorOrchestrator`
- `VenvSandbox` — copy-on-write, git init, run_command, commit, teardown

**Smoke test:**
```python
scripts = BmadScripts(Path("bmad_install"))
epic = await scripts.parse_epic("storage/projects/my-app/_bmad-output/epics/epic-1.md")
print(epic)   # dict with stories list
```
Confirm scripts execute via subprocess and return parsed JSON.

---

### Phase 7 — Automator Orchestrator (2 days)
- `AutomatorOrchestrator.run_epic()` — full story cycle
- `StoryRunner._run_one_story()` — create → dev → qa → review
- Auto-fix loop for code review (max 3 attempts)
- Decision creation + waiting
- Wire into `Harness.run_automator()`
- Sprint board "▶ Run" button triggers this

**Smoke test:** With a real epic file and stories, click "▶ Run" in the UI.
Watch agent feed: `[create] ...`, `[dev] ...`, `[qa] ...`, `[review] ...`.
Confirm `story_runs` and `story_phase_logs` rows populated.
Confirm sandbox created under `storage/projects/my-app/sandboxes/`.

---

### Phase 8 — Polish + Multi-Tenant Prep (1 day)
- `tenant_id` on all tables confirmed nullable
- `sandboxes prune` CLI command (remove old successful sandboxes)
- Error handling on all paths
- `.env.example` with all three provider keys
- README

**Smoke test:** Full run from `bmad-harness ui`. Idea → PRD → Stories → Automator.
All events visible. Decisions surfaced. Session resumes after restart.

**Total: ~11 days.**

---

## What Was Thrown Away vs What's New

| Thrown Away | Why |
|-------------|-----|
| 15 handler files (step_workflow, stage_workflow, etc.) | LLM follows SKILL.md natively |
| Parser (menu/halt detection) | Not needed |
| ManifestRegistry (directory walking) | Replaced by CSV parse |
| npx provisioner | BMAD bundled in repo |
| Hardcoded skill names in router | Registry has all 120 |
| `bmad-manifest.json` parsing | Removed in BMAD 6.7.0 |

| New | Why |
|-----|-----|
| Multi-LLM providers (3) | Core requirement |
| `BmadRegistry` (CSV-based) | Correct for 6.7.0 |
| `ProjectSessionManager` | Full lifecycle state machine |
| `AutomatorOrchestrator` | Replaces tmux |
| `BmadScripts` (subprocess wrappers) | Reuse BMAD scripts without reimplementing |
| `VenvSandbox` | Coding isolation |
| NiceGUI UI | Replaces terminal output |
| Multi-tenant schema | Scale to SaaS without migration |

---

## Claude Code Prompt

```
# BMAD Harness v2 — Build Request

## What you have
- `bmad_harness_v2.md` — the complete spec. Read it fully before writing code.
- `bmad_install/` — full BMAD 6.7.0 install already in this repo (read-only)
  - `bmad_install/_bmad/_config/skill-manifest.csv` — 120 skills, this is the registry
  - `bmad_install/.claude/skills/{skill-id}/SKILL.md` — skill prompts
  - `bmad_install/_bmad/automator/bmad-story-automator/scripts/` — reuse via subprocess

## Key constraints
1. SKILL.md is fed to the LLM as-is. No parsing, no step detection, no handler zoo.
   The LLM reads it and follows it. Python manages the loop around it.
2. skill-manifest.csv is the ONLY registry. Do not walk directories.
3. BMAD scripts are called via asyncio subprocess. Do not reimplement them.
4. tenant_id is nullable on every table. Not used now, required for SaaS later.
5. Three LLM providers: DeepSeek (default), Anthropic, OpenAI. One ABC, three impls.
6. BMAD 6.7.0 breaking changes vs older specs:
   - steps-c/ is now steps/
   - bmad-manifest.json is gone
   - bmad-prd replaces bmad-create-prd/edit-prd/validate-prd (those are shims)
   - Some skills use workflow.md alongside SKILL.md

## Build Phase 1 only, then stop
1. pyproject.toml
2. Alembic migration — 9 tables from the spec
3. BmadRegistry — parse skill-manifest.csv
4. BmadConfig — read config.toml, resolve {variables}
5. Harness skeleton — __init__, create_project, get_project
6. CLI — `bmad-harness init` and `bmad-harness project create/list`

Smoke test: `bmad-harness init` creates harness.db with 9 tables.
`registry.list_all()` returns 120 skills. Stop and confirm before Phase 2.
```
