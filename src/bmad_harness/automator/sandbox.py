from __future__ import annotations

import asyncio
import os
import shutil
import stat
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


def _prune_empty_parents(start: Path, stop_at: Path) -> None:
    """Remove empty directories upward from *start* until we hit *stop_at*.
    *stop_at* itself is never removed."""
    start = start.resolve()
    stop_at = stop_at.resolve()
    if start == stop_at:
        return
    current = start
    while current != stop_at and stop_at in current.parents:
        try:
            if current.is_dir() and not any(current.iterdir()):
                current.rmdir()
            else:
                return
        except OSError:
            return
        current = current.parent


def _rmtree_force(path: Path) -> None:
    """rmtree that copes with Windows-style read-only files (.git/objects/pack)."""
    def _on_error(func, p, _exc_info):
        try:
            os.chmod(p, stat.S_IWRITE)
            func(p)
        except Exception:
            pass
    # onexc replaced onerror in Python 3.12; pass both for compat.
    try:
        shutil.rmtree(str(path), onexc=_on_error)
    except TypeError:
        shutil.rmtree(str(path), onerror=_on_error)


_GIT_AUTHOR_ENV = {
    "GIT_AUTHOR_NAME": "bmad-harness",
    "GIT_AUTHOR_EMAIL": "harness@bmad.local",
    "GIT_COMMITTER_NAME": "bmad-harness",
    "GIT_COMMITTER_EMAIL": "harness@bmad.local",
}

_DEFAULT_IGNORES = (
    ".git",
    "__pycache__",
    "*.pyc",
    ".venv",
    "venv",
    "node_modules",
    ".tox",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "dist",
    "build",
)


@dataclass
class CommandOutput:
    exit_code: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        return self.exit_code == 0


class VenvSandbox:
    """Copy-on-write coding sandbox for the AutomatorOrchestrator.

    setup():    shutil.copytree the source codebase into a fresh dir,
                git init + initial commit, then create the story branch.
    run():      execute a command inside the sandbox dir.
    commit():   stage + commit changes; returns commit hash.
    teardown(): remove the sandbox on success, preserve on failure.

    Sandboxes live under <sandboxes_root>/<branch_name>-<epoch>/ to keep
    multiple runs of the same story isolated from each other."""

    def __init__(self, sandboxes_root: Path,
                 ignore_patterns: Optional[tuple[str, ...]] = None):
        self.sandboxes_root = Path(sandboxes_root)
        self.sandboxes_root.mkdir(parents=True, exist_ok=True)
        self._ignores = ignore_patterns or _DEFAULT_IGNORES
        self._sandbox_dir: Optional[Path] = None
        self._branch_name: Optional[str] = None

    @property
    def path(self) -> Optional[Path]:
        return self._sandbox_dir

    @property
    def branch(self) -> Optional[str]:
        return self._branch_name

    async def setup(self, source_path: Path, branch_name: str) -> Path:
        """Copy *source_path* into a fresh sandbox dir and git-init it.
        Returns the absolute path to the sandbox."""
        source_path = Path(source_path).resolve()
        if not source_path.is_dir():
            raise FileNotFoundError(f"source_path does not exist: {source_path}")

        sandbox_dir = self.sandboxes_root / f"{branch_name}-{int(time.time())}"
        if sandbox_dir.exists():
            shutil.rmtree(sandbox_dir, ignore_errors=True)
        # copytree must NOT be called inside the executor with ignore_dangling_symlinks
        # because Windows symlinks are funky. Run it on the event loop's executor.
        await asyncio.to_thread(
            shutil.copytree,
            str(source_path),
            str(sandbox_dir),
            ignore=shutil.ignore_patterns(*self._ignores),
        )

        # git init + initial commit + branch
        await self._exec_or_raise(["git", "init", "-q"], sandbox_dir)
        await self._exec_or_raise(["git", "add", "-A"], sandbox_dir, env=_GIT_AUTHOR_ENV)
        # Allow empty commit so we can still branch off if the source was empty.
        await self._exec_or_raise(
            ["git", "commit", "-q", "--allow-empty", "-m", "sandbox-init"],
            sandbox_dir, env=_GIT_AUTHOR_ENV,
        )
        await self._exec_or_raise(
            ["git", "checkout", "-q", "-b", branch_name], sandbox_dir
        )

        self._sandbox_dir = sandbox_dir
        self._branch_name = branch_name
        return sandbox_dir

    async def run_command(
        self,
        command: list[str],
        timeout: int = 120,
        env: Optional[dict] = None,
        cwd_relative: Optional[str] = None,
    ) -> CommandOutput:
        if self._sandbox_dir is None:
            raise RuntimeError("Sandbox not set up — call setup() first.")
        cwd = self._sandbox_dir
        if cwd_relative:
            cwd = cwd / cwd_relative
        return await self._exec(command, cwd, env=env, timeout=timeout)

    async def commit(self, message: str) -> str:
        """Stage every change and commit. Returns the new commit hash.
        Raises if there's nothing to commit."""
        if self._sandbox_dir is None:
            raise RuntimeError("Sandbox not set up.")
        # Stage and check there are changes
        await self._exec_or_raise(
            ["git", "add", "-A"], self._sandbox_dir, env=_GIT_AUTHOR_ENV,
        )
        diff_check = await self._exec(
            ["git", "diff", "--cached", "--quiet"], self._sandbox_dir,
        )
        # exit 0 = no changes, exit 1 = changes staged
        if diff_check.exit_code == 0:
            raise RuntimeError("Nothing staged to commit.")

        await self._exec_or_raise(
            ["git", "commit", "-q", "-m", message], self._sandbox_dir,
            env=_GIT_AUTHOR_ENV,
        )
        rev = await self._exec_or_raise(
            ["git", "rev-parse", "HEAD"], self._sandbox_dir,
        )
        return rev.stdout.strip()

    async def current_head(self) -> str:
        if self._sandbox_dir is None:
            raise RuntimeError("Sandbox not set up.")
        rev = await self._exec_or_raise(
            ["git", "rev-parse", "HEAD"], self._sandbox_dir,
        )
        return rev.stdout.strip()

    async def teardown(self, success: bool) -> None:
        """Delete the sandbox on success; keep it for inspection on failure."""
        if self._sandbox_dir is None:
            return
        if success and self._sandbox_dir.exists():
            # On Windows .git ships read-only pack files that block rmtree.
            await asyncio.to_thread(_rmtree_force, self._sandbox_dir)
            # Branch names like "story/1.2-..." create parent dirs (story/);
            # prune empty ones back up to sandboxes_root so we don't leave
            # orphaned skeletons.
            await asyncio.to_thread(
                _prune_empty_parents,
                self._sandbox_dir.parent,
                self.sandboxes_root,
            )
            self._sandbox_dir = None
            self._branch_name = None
        # On failure: leave on disk so the user can inspect.

    # ---- internals ----

    async def _exec(
        self,
        cmd: list[str],
        cwd: Path,
        env: Optional[dict] = None,
        timeout: int = 120,
    ) -> CommandOutput:
        merged_env = None
        if env:
            import os
            merged_env = os.environ.copy()
            merged_env.update(env)
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=str(cwd),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=merged_env,
        )
        try:
            stdout_b, stderr_b = await asyncio.wait_for(
                proc.communicate(), timeout=timeout
            )
        except asyncio.TimeoutError:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            return CommandOutput(
                exit_code=124,
                stdout="",
                stderr=f"timeout after {timeout}s",
            )
        return CommandOutput(
            exit_code=proc.returncode or 0,
            stdout=stdout_b.decode("utf-8", errors="replace"),
            stderr=stderr_b.decode("utf-8", errors="replace"),
        )

    async def _exec_or_raise(
        self,
        cmd: list[str],
        cwd: Path,
        env: Optional[dict] = None,
        timeout: int = 120,
    ) -> CommandOutput:
        result = await self._exec(cmd, cwd, env=env, timeout=timeout)
        if not result.ok:
            raise RuntimeError(
                f"command failed (exit {result.exit_code}): "
                f"{' '.join(cmd)}\n"
                f"stdout: {result.stdout}\nstderr: {result.stderr}"
            )
        return result
