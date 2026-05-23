# Power-user notes

The end-user surface is `studio` (see [README.md](README.md)). This document
covers the lower-level `bmad-harness` CLI and the internal architecture for
contributors.

## Architecture

```
src/bmad_harness/
  studio/                       <- end-user-facing layer
    orchestrator.py             single-chat brain that auto-advances brief/PRD/arch/stories
    documents.py                Document/Section/SectionRef repos + dependency graph
    sections.py                 markdown heading -> stable slug extractor
    cli.py                      the `studio` entrypoint
    ui/                         NiceGUI page: Specs / Graph / Build tabs
  harness.py                    Harness facade (combines everything below)
  bmad/                         BMAD install adapter
    registry.py                 loads .claude/skills/{id}/SKILL.md for all 118 skills
    config.py                   reads _bmad/config.toml, resolves {variables}
    scripts.py                  subprocess wrappers for story-automator scripts
  llm/                          provider ABC + 3 implementations
    base.py                     LLMProvider + TokenChunk + SKILL_TIERS routing
    deepseek.py                 deepseek-chat / deepseek-reasoner
    anthropic.py                claude-haiku-4-5 / claude-sonnet-4-5
    openai_provider.py          gpt-4o-mini / gpt-4o / o3-mini
  session/
    runner.py                   per-skill conversation loop with pause/resume queue
    manager.py                  legacy state-machine REPL (superseded by studio.orchestrator)
  automator/
    orchestrator.py             4-phase story cycle (create/dev/qa/review)
    sandbox.py                  copy-on-write per-story git workspace
  ui/                           legacy BMAD-branded UI (still works via start_ui())
  cli/main.py                   the `bmad-harness` CLI
  db/                           9+3 SQLAlchemy tables, multi-tenant-ready
```

The BMAD install (`_bmad/`, `.claude/skills/`) lives in the same repo and is
treated as read-only at runtime.

## DB schema

| Table | Owner | Purpose |
|---|---|---|
| `tenants`, `projects` | shared | multi-tenant ready (tenant_id nullable today) |
| `skill_sessions`, `conversation_turns` | runner | a single skill conversation |
| `artifacts` | runner | files on disk produced by skills |
| `documents`, `sections`, `section_refs` | studio | structured doc graph |
| `implementation_runs`, `story_runs`, `story_phase_logs` | automator | build pipeline |
| `decisions` | automator | pause-for-decision (wired but unused in v1) |

## CLI surface (power user)

```bash
bmad-harness init --bmad . --storage ./storage
bmad-harness project create my-app --source /path/to/code
bmad-harness project list

bmad-harness skill list [--module X] [--search X] [--tiers]
bmad-harness skill run <skill-id> --project <p>

bmad-harness session list [--project X]
bmad-harness session resume <session-id>

bmad-harness manager run --project <name>      # legacy REPL inception->spec->decomp->impl

bmad-harness provider list
bmad-harness provider test --provider deepseek --tier medium

bmad-harness sandboxes list
bmad-harness sandboxes prune [--project X] [--prune-failed] [--dry-run]

bmad-harness ui --project <name>               # legacy BMAD-branded UI
```

## LLM tier routing

Each of the 118 BMAD skills is tagged `heavy`, `medium`, or `code`:

| Provider | heavy | medium | code |
|---|---|---|---|
| `deepseek` (default) | `deepseek-reasoner` | `deepseek-chat` | `deepseek-chat` |
| `anthropic` | `claude-sonnet-4-5` | `claude-haiku-4-5` | `claude-sonnet-4-5` |
| `openai` | `o3-mini` | `gpt-4o-mini` | `gpt-4o` |

`deepseek-reasoner` exposes chain-of-thought as `reasoning_content`. The
harness surfaces this via `ReasoningToken` events (separate from
`StreamToken`) — the chat UI renders a "thinking…" indicator while reasoning
streams. Content is what actually gets persisted.

## Studio orchestrator state model

```
        +------------+
        | brief      |
        +------+-----+
               |
               v
        +------+-----+
        |   PRD      |
        +------+-----+
               |
       +-------+--------+
       v                v
  +----+------+   +-----+------+
  |architectu.|   | stories    |
  +-----------+   +------------+
```

The orchestrator picks the next missing doc, gathers its upstream context,
and asks the appropriate BMAD skill to produce it. Stale documents are
*not* auto-rebuilt — those need an explicit user trigger via the Specs tab
"Rebuild downstream" button, which captures the user's intent for why
things changed.

Question detection is heuristic: any `?` or "tell me / which / would you /
could you" pattern in the last 800 chars of an LLM turn = pause for user
reply. False positives are OK (one extra round); false negatives wreck
the doc by persisting a question as the artifact.

## Known v1 limits

- **LLM code application** — the `bmad-dev-story` skill emits plans, not
  patches. The sandbox + per-story branch are in place; v2 can layer
  patch application on top.
- **Decision table is wired but unused** — the automator handles review
  failures via the auto-fix loop autonomously.
- **Section refs are computed via heading substring match** — works for
  short, distinctive headings ("Authentication", "Payment flow"). For
  long or generic ones (e.g. "Overview" appears in every doc), the v2
  path is to ask the LLM to emit explicit cross-refs.
- **Studio orchestrator is per-project, in-memory** — restarting the
  server drops in-flight stage state. Persisted documents survive
  (they're in the DB). On restart Studio picks back up where it left off.
