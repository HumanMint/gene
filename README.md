# Gene

Gene is the Discord bot and maintainer tooling behind
[Fri](https://github.com/HumanMint/fri), a companion bot for one friend server. As of
`v1.1.0` it has three parts:

- **Red cogs** (`cogs/`): Gene's own bot on upstream
  [Red-DiscordBot](https://github.com/Cog-Creators/Red-DiscordBot) 3.5.24, with music
  through Lavalink, meme highlights and the `/gene menu` panel. Red itself isn't forked.
  `src/gene/runtime*.py` connects it to Fri's controller.
- **Maintainer release tooling** (`ops/`, `src/gene/fri_release.py`): the batch release
  script, the reversible cutover to Fri's embedded controller and rollback, the
  maintenance window and image retention.
- **The legacy standalone controller** (`src/gene/`, FastAPI + SQLite) and its masked,
  paused self-maintenance worker and deployer. They stay maintained for `v1.0.9`
  separate-controller rollback compatibility, offline contract and integration tests, and
  for re-activating the worker later.

In production, **Fri's embedded SQLite controller** (in the
[Fri repository](https://github.com/HumanMint/fri)) holds conversations, memory, privacy
state and settings, and Gene's Red bot talks to it over the `gene-fri/1` contract.

**Try it:** the [quickstart](docs/quickstart.md) runs the standalone controller locally
in a few commands, with no Discord account needed, then pairs it with a local Fri.

```mermaid
flowchart TB
    members(["Discord members"])
    fri["Fri runtime (HumanMint/fri): Discord client, native LLM tool loop, persona, memory, local FTS5 archive search, scheduled tasks"]
    controller[("Fri's embedded SQLite controller: conversations, memory, privacy, settings")]
    red["Gene on Red (this repo): cogs, music, /gene menu, runtime and runtime_controls"]
    audio["Lavalink node and audio resolver (optional)"]
    ops["Maintainer batch-release, cutover and rollback tooling (ops/)"]

    members <--> fri
    members <--> red
    fri <-->|"in-process, lock-free SQLite reads"| controller
    controller <-->|"authenticated Red-only HTTP surface, gene-fri/1"| red
    red --> audio
    ops -.->|"releases Gene and Fri"| red
    ops -.->|"releases Gene and Fri"| fri
```

<details>
<summary>Plain-text version</summary>

```
Discord members <-> Fri runtime (HumanMint/fri): Discord client, native LLM tool loop,
                    persona, memory, local FTS5 archive search, scheduled tasks
Discord members <-> Gene on Red (this repo): cogs, music, /gene menu, runtime and runtime_controls
Fri runtime     <-> Fri's embedded SQLite controller: conversations, memory, privacy, settings
                    (in-process, lock-free SQLite reads)
Embedded controller <-> Gene on Red: authenticated Red-only HTTP surface, gene-fri/1
Gene on Red      -> Lavalink node and audio resolver (optional)
Maintainer batch-release, cutover and rollback tooling (ops/) -> releases Gene and Fri
```

</details>

The previous layout, a separate Gene controller container that Fri reached over HTTP, is
still supported for rollback to `v1.0.9`: the same `gene-fri/1` contract, served by
`src/gene/` instead of Fri's process. Fri checks the controller's `/fri/contract` and its
capabilities at startup. A Fri change that needs Gene changes pins the Gene commit in
Fri's `docs/integration-pair.json`; Gene merges and releases first, then Fri.
[Architecture](docs/architecture.md) has the details.

## Quickstart

You need `git` and [uv](https://docs.astral.sh/uv/getting-started/installation/), which
fetches Python 3.11 if needed. `scripts/dev.py` runs the legacy **standalone controller**
locally, for controller and contract development or to pair with a local Fri in
separate-controller mode. Production runs Fri's embedded controller instead.

```sh
git clone https://github.com/HumanMint/gene.git
cd gene
uv sync --frozen
uv run python scripts/dev.py init        # .env.local from the template
uv run python scripts/dev.py token       # run once per service token and paste each into .env.local
uv run python scripts/dev.py check       # validate it and dry-run the controller, offline
uv run python scripts/dev.py controller  # http://127.0.0.1:8787
```

Then, in [the quickstart](docs/quickstart.md):

- **Pair with a local Fri**: add your test server's IDs to `.env.local` and give Fri the
  same values (`dev.py fri-env` prints them).
- **Add Gene's Red bot** (optional): `uv sync --frozen --extra red`, a bot token, then
  `dev.py red`. It runs against the local standalone controller, or against a local Fri's
  embedded controller if you point `GENE_CONTROLLER_URL` at it and set `GENE_RUNTIME_TOKEN`
  to the token that Fri's controller uses for Red.
- **Music** (advanced) needs a Red-compatible Lavalink node.

Real credentials come in only at those steps: a Discord bot token for each bot, and Fri's
model access on the Fri side. Installing on a server is [host installation](docs/setup.md).

## Features

- `/gene menu`: music and server tools with one private, reusable panel per member.
- Red's normal playback, queue, permissions, DJ checks and cooldowns.
- Meme voting and highlights with unique voters, self-vote exclusion and persistent IDs.
- Fri can run Gene's existing non-admin commands for a member, in natural phrasing. Red
  still refetches the Discord message and checks the current member, role, voice channel
  and DJ rules, applies its cooldowns and the command allowlist, validates the arguments,
  confirms the continuation and fences injected text (`src/gene/runtime_controls.py`). For
  music, join a voice channel before queuing a track.
- Maintainer batch releases of Gene and Fri together with backups, evals and rollback,
  including the reversible cutover to Fri's embedded controller, inside a
  `[03:30, 07:30)` America/Los_Angeles maintenance window.
- Owner-reviewed feature requests, isolated development, exact-commit releases and
  verified automatic repairs stay in the legacy standalone worker and deployer, which are
  masked and paused in `v1.1.0`.
- Optional audio services and an optional download relay. The relay only downloads and
  transfers files, then deletes its temporary copies; playback and the bounded media
  cache stay on the bot host.

## Repository layout

| Path | What |
| --- | --- |
| `cogs/` | Red extensions: the Gene panel and commands, meme highlights |
| `src/gene/` | Red integration (`runtime*.py`), release helpers, audio adapters, and the legacy standalone controller, worker and deployer |
| `scripts/` | local development (`dev.py`), configuration, host install, audio and history tools |
| `ops/` | Dockerfiles, Compose files (including `fri-embedded.yml` and `red-embedded.yml`), systemd units, the maintainer release script |
| `audio-plugin/` | the Lavalink source plugin and playback probes |
| `tests/` | state, authorization, persistence, failure-recovery and feature tests |
| `docs/` | guides, listed below |

## Documentation

| Guide | For |
| --- | --- |
| [Quickstart](docs/quickstart.md) | running Gene locally, pairing with Fri, adding Red |
| [Architecture](docs/architecture.md) | the `v1.1.0` topology, Red controls, the legacy controller, the Fri contract, releases |
| [Host installation](docs/setup.md) | operators: a production-style Linux install |
| [Operator runbook](docs/operations.md) | operators: production operations, audio, releases, recovery, privacy |
| [Maintainer release](ops/maintainer/batch-release.md) | operators: the Gene + Fri batch release script |
| [Fri migration](docs/fri-migration.md) | historical: the first split, when Gene held all database state |
| [Fri workspace](docs/fri-foundation.md) | historical: the standalone controller's workspace, reminders and plans spec, kept for `v1.0.9` rollback |
| [Fri tool results](docs/fri-reliability.md), [saved answer IDs](docs/saved-answer-ids.md) | tool-result reliability and the optional saved-answer capability |
| [Feature notes](docs/features/) | notes for individual features |
| [Direction](docs/roadmap.md) | where the project is headed |
| [AGENTS.md](AGENTS.md) | rules for maintainers and coding agents |

## Development

```sh
uv sync --frozen --extra red
uv run --no-sync pytest -q
uv run --no-sync ruff check .
```

Tests run without credentials or network access. CI runs the same checks on pull
requests that change code.

The (currently masked) feature worker may change only `cogs/`, `tests/features/` and
`docs/features/`. It cannot change its own approvals, controller, dependencies or
deployment code. New
Discord feature requests still need owner intake approval and exact-commit release
approval. The controller's existing-feature repair policy requires a proven baseline
failure, a frozen regression and independent reviews. Discord messages, imported history
and reactions never grant authority. User-facing success must be verified separately
from a healthy process or a queued track.

## Fri boundary

The protocol is `gene-fri/1` (`src/gene/fri_protocol.py`, 10 required and 26 optional
capabilities), exposed only to authenticated callers at `/fri/contract`. In `v1.1.0` Fri
serves it from its embedded controller; the standalone controller in `src/gene/` serves
the same contract for rollback. Fri uses a separate release file and a maintainer-only
coordinator, `gene.fri_release`. The masked deployer would only restart Red.

New companion behaviour belongs in the Fri repository. The `fri_*` modules here are the
standalone controller's contracts and persistence, retained for rollback compatibility and
tests. See [ownership and migration](docs/fri-migration.md) for the original boundary.

## Privacy

Tokens, auth sessions, raw history, databases and private context stay in ignored
private paths (`.env.local`, `.secrets/`, `.state/`) and never in Git. `gene forgetme
true` erases stored user context and cancels pending proposals; existing Discord and
GitHub messages, code and backups are separate records.

## Credits

Gene is maintained by [HumanMint](https://github.com/HumanMint). Its bot framework,
core command system and music features come from
[Red-DiscordBot](https://github.com/Cog-Creators/Red-DiscordBot), maintained by
[Cog Creators and Red's contributors](https://github.com/Cog-Creators/Red-DiscordBot/graphs/contributors).
Gene adds project-specific cogs, adapters and the trusted controller around the
upstream package.

Early implementation was developed with [OpenAI Codex](https://openai.com/codex/),
using GPT-6 Astra and GPT-6.1 Sol. Development continues with **Gemini**, **Claude** and
**Codex**: Gemini leads architecture, planning, coordination and independent code
reviews; Claude handles implementation and integration; Codex contributes code, tests and
reviews.

## License

Gene is licensed under the [GNU General Public License v3.0](LICENSE) (GPL-3.0-only).
Its cogs run on Red-DiscordBot, which is also GPL-3.0.
