# Studio

Vibe your way from an idea to working specs to running code, in one local web app.

You talk. Studio drafts your **brief → PRD → architecture → stories**, then turns
those stories into working implementations. Edit any document and downstream docs
get marked for rebuild — describe what changed and Studio brings them up to date.

## Quickstart

```bash
# 1. Drop an API key in .env (next to where you'll run studio)
cp .env.example .env
# edit .env — at least one of DEEPSEEK_API_KEY / ANTHROPIC_API_KEY / OPENAI_API_KEY

# 2. Install
pip install -e .

# 3. Run
studio
```

A browser opens at `http://localhost:8080`. Type a name + source dir at the
top of the page to create your first project, then talk to the assistant in the
**Specs** tab.

## What you'll see

Three tabs:

- **Specs** — chat on the left, the current document on the right. Click *Edit*
  to tweak any document directly. Saving marks downstream docs as stale; describe
  what changed and Studio rebuilds them.
- **Graph** — the document map. See how brief, PRD, architecture, and stories
  link to each other section by section. Activity log on the right shows what
  the assistant is doing right now.
- **Build** — when your stories are ready, click *Start a build run* to turn
  each story into a working implementation. Watch the kanban as work moves
  through "To do → Building → Done."

## Options

```
studio --project my-app    open a specific project
studio --port 9000         use a non-default port
studio --no-browser        run the server but don't open a tab
studio doctor              diagnostics — paths, providers, projects
```

## Configuration

`.env` lives next to wherever you run `studio` from. At minimum, set one
provider key:

```
DEEPSEEK_API_KEY=sk-...
# or ANTHROPIC_API_KEY=...
# or OPENAI_API_KEY=...
```

Studio defaults to DeepSeek (cheaper, fast). You can switch providers in the
header dropdown once a project is open.

## Storage

Everything lives under `./storage/` next to your CWD:

```
storage/
  harness.db                  conversation + document state (SQLite)
  harness.json                config — provider, paths
  projects/<your-project>/
    _bmad-output/             generated artifacts on disk
    sandboxes/                isolated workspaces during build runs
```

Nothing is sent anywhere except your chosen LLM provider.

---

## Power-user mode

There's a lower-level developer CLI at `bmad-harness` if you want to inspect
sessions, prune sandboxes, or run individual prompts. See
[POWER_USER.md](POWER_USER.md) — not needed for normal use.
