from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Optional

import typer
from alembic import command
from alembic.config import Config as AlembicConfig
from dotenv import load_dotenv
from rich.console import Console
from rich.table import Table

from ..harness import Harness
from ..llm.base import SKILL_TIERS, tier_for_skill

# Load .env from cwd if present — picks up provider API keys.
load_dotenv()

app = typer.Typer(no_args_is_help=True, add_completion=False, help="BMAD Harness CLI")
project_app = typer.Typer(no_args_is_help=True, help="Project management")
provider_app = typer.Typer(no_args_is_help=True, help="LLM provider management")
skill_app = typer.Typer(no_args_is_help=True, help="Skill commands (list / run)")
session_app = typer.Typer(no_args_is_help=True, help="Skill sessions (list / resume)")
manager_app = typer.Typer(no_args_is_help=True, help="Project session manager (guided workflow)")
app.add_typer(project_app, name="project")
app.add_typer(provider_app, name="provider")
app.add_typer(skill_app, name="skill")
app.add_typer(session_app, name="session")
app.add_typer(manager_app, name="manager")

console = Console()


def _alembic_config(storage: Path) -> AlembicConfig:
    repo_root = Path(__file__).resolve().parents[3]
    ini = repo_root / "alembic.ini"
    cfg = AlembicConfig(str(ini))
    cfg.set_main_option("script_location", str(repo_root / "migrations"))
    db_url = f"sqlite:///{(storage / 'harness.db').as_posix()}"
    cfg.set_main_option("sqlalchemy.url", db_url)
    return cfg


@app.command("init")
def init_cmd(
    bmad: Path = typer.Option(..., "--bmad", help="Path to a BMAD install root (contains _bmad/)"),
    storage: Path = typer.Option(..., "--storage", help="Path to harness storage directory"),
    provider: str = typer.Option("deepseek", "--provider", help="Default LLM provider"),
):
    """Initialize the harness: create storage dir, write config, apply schema."""
    bmad = bmad.resolve()
    storage = storage.resolve()

    if not (bmad / "_bmad" / "_config" / "skill-manifest.csv").exists():
        console.print(f"[red]Invalid BMAD install:[/red] missing _bmad/_config/skill-manifest.csv at {bmad}")
        raise typer.Exit(code=1)

    storage.mkdir(parents=True, exist_ok=True)
    cfg_path = Harness.write_harness_config(storage, bmad, default_provider=provider)
    console.print(f"[green]wrote[/green] {cfg_path}")

    alembic_cfg = _alembic_config(storage)
    command.upgrade(alembic_cfg, "head")
    console.print(f"[green]db ready[/green] {storage / 'harness.db'}")

    # quick registry sanity check
    h = Harness(str(bmad), str(storage), default_provider=provider)
    console.print(f"[green]registry loaded[/green] {len(h.registry)} skills")


def _load_harness() -> Harness:
    # Try to find storage from cwd or env. Simplest: require --storage on commands
    # that need it, OR look for ./storage/harness.json. For now, search common spots.
    candidates = [Path.cwd() / "storage", Path.cwd()]
    for c in candidates:
        if (c / "harness.json").exists():
            cfg = Harness.read_harness_config(c)
            return Harness(cfg["bmad_install_path"], cfg["storage_path"],
                           default_provider=cfg.get("default_provider", "deepseek"))
    raise typer.BadParameter(
        "Could not locate harness.json. Run `bmad-harness init --bmad ... --storage ...` first, "
        "and run subsequent commands from the parent of the storage directory."
    )


@project_app.command("create")
def project_create(
    name: str = typer.Argument(..., help="Project name"),
    source: Path = typer.Option(..., "--source", help="Path to user's source codebase"),
    description: Optional[str] = typer.Option(None, "--description"),
    provider: Optional[str] = typer.Option(None, "--provider"),
):
    """Create a new project."""
    h = _load_harness()
    project = asyncio.run(h.create_project(
        name=name,
        source_path=str(source),
        description=description,
        provider=provider,
    ))
    console.print(f"[green]created project[/green] {project.name} (id={project.id})")
    console.print(f"  source: {project.source_path}")
    console.print(f"  output: {project.output_path}")


@project_app.command("list")
def project_list():
    """List all projects."""
    h = _load_harness()
    projects = asyncio.run(h.list_projects())
    if not projects:
        console.print("[yellow]No projects yet.[/yellow]")
        return
    table = Table("name", "id", "provider", "source", "created")
    for p in projects:
        table.add_row(p.name, p.id, p.default_provider, p.source_path,
                      p.created_at.isoformat(timespec="seconds"))
    console.print(table)


@project_app.command("show")
def project_show(name: str = typer.Argument(...)):
    """Show project details."""
    h = _load_harness()
    project = asyncio.run(h.get_project(name))
    if project is None:
        console.print(f"[red]Not found:[/red] {name}")
        raise typer.Exit(code=1)
    console.print(f"[bold]{project.name}[/bold]  id={project.id}")
    console.print(f"  description:       {project.description or '-'}")
    console.print(f"  source_path:       {project.source_path}")
    console.print(f"  output_path:       {project.output_path}")
    console.print(f"  bmad_install_path: {project.bmad_install_path}")
    console.print(f"  default_provider:  {project.default_provider}")
    console.print(f"  created_at:        {project.created_at.isoformat(timespec='seconds')}")


@provider_app.command("list")
def provider_list():
    """Show which providers have API keys configured and their tier->model mapping."""
    h = _load_harness()
    table = Table("provider", "configured", "heavy", "medium", "code", "default")
    for name in ("deepseek", "anthropic", "openai"):
        from ..llm.deepseek import DeepSeekProvider
        from ..llm.anthropic import AnthropicProvider
        from ..llm.openai_provider import OpenAIProvider
        cls = {"deepseek": DeepSeekProvider, "anthropic": AnthropicProvider,
               "openai": OpenAIProvider}[name]
        configured = "yes" if name in h.available_providers else "no"
        is_default = "*" if name == h._default_provider else ""
        table.add_row(name, configured, cls.models["heavy"], cls.models["medium"],
                      cls.models["code"], is_default)
    console.print(table)
    console.print(f"\nDefault provider: [bold]{h._default_provider}[/bold]")


@provider_app.command("test")
def provider_test(
    provider: Optional[str] = typer.Option(None, "--provider",
                                           help="Provider name. Omit to test all configured."),
    tier: str = typer.Option("medium", "--tier", help="heavy | medium | code"),
    max_tokens: int = typer.Option(40, "--max-tokens",
                                   help="Cap response length for the smoke test."),
):
    """Smoke test: stream tokens from each configured provider."""
    h = _load_harness()
    targets = [provider] if provider else h.available_providers
    if not targets:
        console.print("[red]No providers configured.[/red] "
                      "Set DEEPSEEK_API_KEY / ANTHROPIC_API_KEY / OPENAI_API_KEY in .env")
        raise typer.Exit(code=1)

    async def _run_one(name: str):
        try:
            p = h.get_provider(name)
        except KeyError as e:
            console.print(f"[red]{name}:[/red] {e}")
            return
        model = p.model_for_tier(tier)
        console.print(f"\n[bold cyan]{name}[/bold cyan] / tier=[yellow]{tier}[/yellow] / model=[magenta]{model}[/magenta]")
        messages = [
            {"role": "system", "content": "You are a terse assistant. Reply in one short sentence."},
            {"role": "user", "content": "Say hello and name yourself."},
        ]
        n_tokens = 0
        n_reasoning = 0
        try:
            async for chunk in p.stream(messages, model=model, max_tokens=max_tokens):
                # backward-compat: tolerate string-yielding providers
                if isinstance(chunk, str):
                    text, kind = chunk, "content"
                else:
                    text, kind = chunk.text, chunk.kind
                if kind == "reasoning":
                    n_reasoning += 1
                    # Render reasoning dimmed (don't pollute the final answer view)
                    console.print(f"[dim]{text}[/dim]", end="")
                else:
                    n_tokens += 1
                    console.print(text, end="")
            console.print(
                f"\n[dim]({n_tokens} content chunks"
                f"{f', {n_reasoning} reasoning' if n_reasoning else ''})[/dim]"
            )
        except Exception as e:
            console.print(f"\n[red]ERROR:[/red] {type(e).__name__}: {e}")

    async def _run_all():
        for name in targets:
            await _run_one(name)

    asyncio.run(_run_all())


@skill_app.command("list")
def skill_list(
    module: Optional[str] = typer.Option(None, "--module"),
    search: Optional[str] = typer.Option(None, "--search"),
    show_tier: bool = typer.Option(False, "--tiers", help="Show LLM tier for each skill"),
):
    """List skills loaded from the registry."""
    h = _load_harness()
    skills = h.registry.list_all()
    if module:
        skills = [s for s in skills if s.module == module]
    if search:
        q = search.lower()
        skills = [s for s in skills if q in s.canonical_id.lower()
                  or q in s.name.lower() or q in s.description.lower()]
    if show_tier:
        table = Table("id", "module", "tier", "workflow", "steps")
        for s in skills:
            table.add_row(s.canonical_id, s.module, tier_for_skill(s.canonical_id),
                          "y" if s.has_workflow else "", "y" if s.has_steps else "")
    else:
        table = Table("id", "module", "name")
        for s in skills:
            table.add_row(s.canonical_id, s.module, s.name)
    console.print(table)
    console.print(f"\nTotal: [bold]{len(skills)}[/bold] of {len(h.registry)} skills")


@skill_app.command("run")
def skill_run(
    skill_id: str = typer.Argument(..., help="canonical_id of the skill"),
    project: Optional[str] = typer.Option(None, "--project", help="Project name"),
    resume: Optional[str] = typer.Option(None, "--resume", help="Session id to resume"),
    provider: Optional[str] = typer.Option(None, "--provider"),
    initial: Optional[str] = typer.Option(None, "--input",
                                          help="Initial user message. Omit to prompt."),
):
    """Run a skill interactively. Streams tokens; suspends for input each turn.
    Ctrl+C marks the session as suspended and exits cleanly."""
    h = _load_harness()

    if not resume and not project:
        console.print("[red]Provide --project or --resume[/red]")
        raise typer.Exit(code=1)
    if h.registry.get(skill_id) is None:
        console.print(f"[red]Unknown skill:[/red] {skill_id}")
        raise typer.Exit(code=1)

    initial_input = initial
    if not resume and initial_input is None:
        initial_input = typer.prompt("you")

    asyncio.run(_run_skill_session(h, skill_id, project, resume, initial_input, provider))


@session_app.command("list")
def session_list(project: Optional[str] = typer.Option(None, "--project")):
    """List skill sessions."""
    h = _load_harness()
    sessions = asyncio.run(h.list_sessions(project_name=project))
    if not sessions:
        console.print("[yellow]No sessions yet.[/yellow]")
        return
    table = Table("id", "skill", "provider", "model", "status", "updated")
    for s in sessions:
        table.add_row(s.id, s.skill_id, s.provider, s.model, s.status,
                      s.updated_at.isoformat(timespec="seconds"))
    console.print(table)


@session_app.command("resume")
def session_resume(
    session_id: str = typer.Argument(...),
    provider: Optional[str] = typer.Option(None, "--provider"),
):
    """Resume a suspended skill session — conversation history loaded from DB."""
    h = _load_harness()
    session = asyncio.run(h.get_session(session_id))
    if session is None:
        console.print(f"[red]Session not found:[/red] {session_id}")
        raise typer.Exit(code=1)
    asyncio.run(_run_skill_session(
        h, session.skill_id, None, session_id, None, provider or session.provider,
    ))


async def _run_skill_session(
    h, skill_id: str, project_name: Optional[str],
    resume_id: Optional[str], initial_input: Optional[str],
    provider_name: Optional[str],
):
    from ..events import AwaitingInput, ErrorEvent, SkillStarted, StreamToken

    current_session_id: Optional[str] = resume_id
    stream_open = False

    def _begin_line():
        # Newline + prompt before stream starts
        nonlocal stream_open
        if not stream_open:
            console.print("[bold]assistant[/bold] ", end="")
            stream_open = True

    def _end_line():
        nonlocal stream_open
        if stream_open:
            console.print()
            stream_open = False

    try:
        gen = h.run_skill(
            skill_id=skill_id,
            user_input=initial_input,
            project_name=project_name,
            session_id=resume_id,
            provider_name=provider_name,
        )
        async for event in gen:
            if isinstance(event, SkillStarted):
                current_session_id = event.session_id
                console.print(f"[dim]session={event.session_id}  skill={event.skill_name}[/dim]")
            elif isinstance(event, StreamToken):
                _begin_line()
                console.print(event.token, end="")
            elif isinstance(event, AwaitingInput):
                _end_line()
                try:
                    user_text = await asyncio.to_thread(input, "you> ")
                except EOFError:
                    user_text = ""
                if user_text.strip() in ("/quit", "/exit", "/done"):
                    await h.end_session(event.session_id)
                    continue
                if user_text == "":
                    await h.end_session(event.session_id)
                    continue
                await h.provide_input(event.session_id, user_text)
            elif isinstance(event, ErrorEvent):
                _end_line()
                console.print(f"[red]error:[/red] {event.message}")
                if current_session_id:
                    await h.end_session(current_session_id)
                return
    except (KeyboardInterrupt, asyncio.CancelledError):
        _end_line()
        console.print("\n[yellow]Ctrl+C — suspending session[/yellow]")
        if current_session_id:
            await h.end_session(current_session_id)
    finally:
        _end_line()
        if current_session_id:
            session = await h.get_session(current_session_id)
            if session:
                console.print(
                    f"\n[dim]session {session.id} status={session.status}[/dim]"
                )


@manager_app.command("run")
def manager_run(
    project: str = typer.Option(..., "--project", help="Project name"),
):
    """Guided workflow REPL: inception -> specification -> decomposition -> implementation."""
    h = _load_harness()
    asyncio.run(_run_manager(h, project))


async def _run_manager(h: "Harness", project_name: str) -> None:
    from ..session.manager import ProjectState

    project_obj = await h.get_project(project_name)
    if project_obj is None:
        console.print(f"[red]Project not found:[/red] {project_name}")
        return

    mgr = await h.get_session_manager(project_obj.id)

    console.print(f"\n[bold green]BMAD Manager[/bold green] — project: [cyan]{project_name}[/cyan]")

    while True:
        console.print(f"\n[bold]State:[/bold] [yellow]{mgr._state.value.upper()}[/yellow]")

        try:
            raw = await asyncio.to_thread(input, "your input (or 'quit'): ")
        except (EOFError, KeyboardInterrupt):
            console.print("\n[yellow]Exiting manager.[/yellow]")
            break

        if raw.strip().lower() in ("quit", "exit", "/quit", "/exit"):
            console.print("[yellow]Exiting manager.[/yellow]")
            break

        console.print("[dim]Running skill…[/dim]")
        try:
            result = await mgr.step(raw)
        except Exception as exc:
            console.print(f"[red]Error:[/red] {exc}")
            break

        # Print artifact (truncated)
        if result.artifact:
            display = result.artifact[:2000]
            if len(result.artifact) > 2000:
                display += f"\n[dim]… ({len(result.artifact) - 2000} more chars)[/dim]"
            console.print(f"\n[bold]Artifact ({result.artifact_type}):[/bold]\n{display}")

        console.print(f"\n[italic]{result.prompt_for_user}[/italic]")

        if result.status in ("complete", "error"):
            break

        # Approval loop
        while True:
            try:
                decision = await asyncio.to_thread(
                    input, "Approve? [y / n <feedback>]: "
                )
            except (EOFError, KeyboardInterrupt):
                console.print("\n[yellow]Exiting manager.[/yellow]")
                return

            decision = decision.strip()

            if decision.lower() == "y":
                advance = await mgr.approve()
                console.print(
                    f"[green]Approved.[/green] {advance.prompt_for_user}"
                )
                if mgr._state == ProjectState.IMPLEMENTATION:
                    console.print("[bold green]Implementation phase active. Done.[/bold green]")
                    return
                break  # back to outer while for next state

            elif decision.lower().startswith("n "):
                feedback = decision[2:].strip()
                console.print(f"[yellow]Rejecting with feedback:[/yellow] {feedback}")
                try:
                    result = await mgr.reject(feedback)
                except Exception as exc:
                    console.print(f"[red]Error:[/red] {exc}")
                    return

                if result.artifact:
                    display = result.artifact[:2000]
                    if len(result.artifact) > 2000:
                        display += f"\n[dim]… ({len(result.artifact) - 2000} more chars)[/dim]"
                    console.print(f"\n[bold]Revised artifact ({result.artifact_type}):[/bold]\n{display}")
                console.print(f"\n[italic]{result.prompt_for_user}[/italic]")
                # stay in approval loop to ask again
            else:
                console.print('[dim]Enter "y" to approve or "n <feedback>" to reject.[/dim]')


sandboxes_app = typer.Typer(no_args_is_help=True, help="Sandbox housekeeping")
app.add_typer(sandboxes_app, name="sandboxes")


@sandboxes_app.command("list")
def sandboxes_list(project: Optional[str] = typer.Option(None, "--project")):
    """List sandbox directories for a project (or all projects)."""
    h = _load_harness()
    projects = asyncio.run(h.list_projects())
    if project:
        projects = [p for p in projects if p.name == project]
    if not projects:
        console.print("[yellow]No projects.[/yellow]")
        return
    from pathlib import Path
    table = Table("project", "sandbox", "bytes")
    total = 0
    for p in projects:
        root = Path(p.output_path).parent / "sandboxes"
        if not root.exists():
            continue
        for sb in sorted(root.iterdir()):
            if sb.is_dir():
                size = sum(f.stat().st_size for f in sb.rglob("*") if f.is_file())
                total += size
                table.add_row(p.name, str(sb), f"{size:,}")
    console.print(table)
    console.print(f"Total: {total:,} bytes")


@sandboxes_app.command("prune")
def sandboxes_prune(
    project: Optional[str] = typer.Option(None, "--project",
                                          help="Limit to one project. Omit for all."),
    keep_failed: bool = typer.Option(
        True, "--keep-failed/--prune-failed",
        help="Keep sandboxes whose StoryRun is status=failed (default).",
    ),
    dry_run: bool = typer.Option(False, "--dry-run"),
):
    """Remove sandbox dirs left behind from completed story runs.

    By default we keep failed sandboxes so the user can inspect them; pass
    --prune-failed to wipe everything."""
    h = _load_harness()
    asyncio.run(_sandboxes_prune(h, project, keep_failed, dry_run))


async def _sandboxes_prune(h, project_name, keep_failed: bool, dry_run: bool):
    from pathlib import Path
    from ..automator.sandbox import _rmtree_force, _prune_empty_parents

    projects = await h.list_projects()
    if project_name:
        projects = [p for p in projects if p.name == project_name]
    if not projects:
        console.print("[yellow]No projects to prune.[/yellow]")
        return

    total_removed = 0
    total_bytes = 0
    for p in projects:
        root = Path(p.output_path).parent / "sandboxes"
        if not root.exists():
            continue

        # Build a set of branch names whose story-run is 'failed' (to keep).
        keep_branches: set[str] = set()
        if keep_failed:
            story_runs = await h.list_story_runs(p.id)
            keep_branches = {
                sr.branch_name for sr in story_runs
                if sr.status == "failed" and sr.branch_name
            }

        for sb in list(root.rglob("*")):
            if not sb.is_dir():
                continue
            # only remove leaf dirs that match the "<branch>-<epoch>" pattern
            # (i.e. they contain a .git/ dir, marking them as a sandbox).
            if not (sb / ".git").is_dir():
                continue
            # decide if we should keep
            sb_name = sb.name  # e.g. "1.1-greet-the-user-1779345820"
            branch_guess = "story/" + "-".join(sb_name.split("-")[:-1])
            if branch_guess in keep_branches:
                console.print(f"  [yellow]keep[/yellow]    {sb}  (failed run)")
                continue

            size = sum(f.stat().st_size for f in sb.rglob("*") if f.is_file())
            total_bytes += size
            total_removed += 1
            if dry_run:
                console.print(f"  [dim]would remove[/dim]  {sb}  ({size:,} bytes)")
            else:
                console.print(f"  [red]remove[/red]  {sb}  ({size:,} bytes)")
                _rmtree_force(sb)
                _prune_empty_parents(sb.parent, root)

    verb = "would remove" if dry_run else "removed"
    console.print(
        f"\n{verb} {total_removed} sandbox(es), {total_bytes:,} bytes total."
    )


@app.command("ui")
def ui_cmd(
    project: Optional[str] = typer.Option(None, "--project",
                                          help="Project name to open. Defaults to first."),
    port: int = typer.Option(8080, "--port"),
    no_browser: bool = typer.Option(False, "--no-browser",
                                    help="Do not auto-open the browser."),
):
    """Launch the NiceGUI app at http://localhost:<port>/."""
    h = _load_harness()
    h._ui_port = port
    # Patch the browser-open setting if needed by passing through start_ui.
    if no_browser:
        # Hijack: monkey-patch nicegui.ui.run via env, simplest is to call
        # the underlying create_app + ui.run with show=False ourselves.
        from ..ui.app import create_app
        from nicegui import ui as _ui
        create_app(h, project_name=project)
        _ui.run(port=port, show=False, reload=False, title="BMAD Harness")
        return
    h.start_ui(project_name=project)


if __name__ == "__main__":
    app()
