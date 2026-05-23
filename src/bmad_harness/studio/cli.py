"""User-facing CLI: `studio`.

Just opens the UI. All settings auto-detected; first run auto-inits."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Optional

import typer
from alembic import command
from alembic.config import Config as AlembicConfig
from dotenv import load_dotenv
from rich.console import Console

from ..harness import Harness


console = Console()
app = typer.Typer(add_completion=False, help="Studio — your AI product workspace.")


def _alembic_config(storage: Path) -> AlembicConfig:
    repo_root = Path(__file__).resolve().parents[3]
    cfg = AlembicConfig(str(repo_root / "alembic.ini"))
    cfg.set_main_option("script_location", str(repo_root / "migrations"))
    cfg.set_main_option(
        "sqlalchemy.url",
        f"sqlite:///{(storage / 'harness.db').as_posix()}",
    )
    return cfg


def _ensure_init(storage: Path, library: Path) -> None:
    storage.mkdir(parents=True, exist_ok=True)
    if not (storage / "harness.json").exists():
        Harness.write_harness_config(storage, library)
    command.upgrade(_alembic_config(storage), "head")


@app.callback(invoke_without_command=True)
def main(
    ctx: typer.Context,
    project: Optional[str] = typer.Option(None, "--project", "-p"),
    port: int = typer.Option(8080, "--port"),
    no_browser: bool = typer.Option(False, "--no-browser"),
    storage: Optional[Path] = typer.Option(None, "--storage"),
):
    """Open Studio in your browser. First launch sets things up."""
    if ctx.invoked_subcommand is not None:
        return
    load_dotenv()

    repo_root = Path(__file__).resolve().parents[3]
    library = repo_root
    storage_path = (storage or (Path.cwd() / "storage")).resolve()

    if not (library / "_bmad" / "_config" / "skill-manifest.csv").exists():
        console.print(f"[red]Library not found at[/red] {library}")
        raise typer.Exit(1)

    _ensure_init(storage_path, library)

    cfg = Harness.read_harness_config(storage_path)
    h = Harness(
        cfg["bmad_install_path"], cfg["storage_path"],
        default_provider=cfg.get("default_provider", "deepseek"),
    )
    if not h.available_providers:
        console.print(
            "[yellow]No AI provider configured.[/yellow] "
            "Drop one of DEEPSEEK_API_KEY / ANTHROPIC_API_KEY / OPENAI_API_KEY "
            "in a .env next to your CWD and try again."
        )
        raise typer.Exit(1)

    console.print(f"[green]Studio[/green] http://localhost:{port}")
    h.start_studio(project_name=project, port=port, show_browser=not no_browser)


@app.command("doctor")
def doctor():
    """Print diagnostics."""
    load_dotenv()
    repo_root = Path(__file__).resolve().parents[3]
    library = repo_root
    storage_path = (Path.cwd() / "storage").resolve()
    if not (library / "_bmad" / "_config" / "skill-manifest.csv").exists():
        console.print(f"[red]Library not found at[/red] {library}")
        raise typer.Exit(1)
    _ensure_init(storage_path, library)

    cfg = Harness.read_harness_config(storage_path)
    h = Harness(cfg["bmad_install_path"], cfg["storage_path"])
    console.print(f"storage:   {h.storage}")
    console.print(f"library:   {h.bmad_install}")
    console.print(f"models:    {len(h.registry)} prompts available")
    console.print(f"providers: {h.available_providers or '<none>'}")
    projects = asyncio.run(h.list_projects())
    console.print(f"projects:  {[p.name for p in projects]}")


if __name__ == "__main__":
    app()
