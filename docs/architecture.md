# Architecture

Gene and [Fri](https://github.com/HumanMint/fri) are two bots for one Discord server,
built as two repositories. This page describes the `v1.1.0` layout, the embedded default.

## The `v1.1.0` embedded topology

- **Fri** (`HumanMint/fri`) is the companion people talk to: a sassy but helpful friend
  in the server. Its runtime owns the Discord client, the native LLM tool loop,
  personality, memory, dynamic scheduled tasks and context
  gathering (history, images, replies, threads, pins, links, reactions). It also runs the
  **embedded SQLite controller** (`src/fri/state/` in that repository). Fri reaches it
  in-process through `httpx.ASGITransport` with lock-free SQLite reads, and the same
  controller exposes the authenticated, Red-only HTTP surface for `gene-fri/1`.
- **Gene** (this repository) is Gene's own Discord bot and the maintainer tooling:
  1. **Gene on Red**: the cogs (`cogs/gene/`, `cogs/numbers/`) and the Red integration
     (`src/gene/runtime.py`, `runtime_controls.py`, `runtime_audio.py`), on upstream
     [Red-DiscordBot](https://github.com/Cog-Creators/Red-DiscordBot) 3.5.24 (unforked):
     music through Lavalink, meme highlights, the `/gene menu` panel and `gene forgetme
     true`. Red reaches Fri's embedded controller through `GENE_CONTROLLER_URL`.
  2. **Maintainer tooling**: `ops/maintainer/batch-release.sh` (batch release, cutover
     and rollback), `src/gene/fri_release.py` and `src/gene/maintenance.py`, plus the
     Compose overrides below.
  3. **Optional audio services**: `ops/Dockerfile.audio`, `ops/audio-compose.yml`,
     `audio-plugin/`, `src/gene/audio_resolver.py`, `src/gene/audio_relay_server.py`.

Two Compose overrides in this repository wire the embedded topology:

| File | Effect |
| --- | --- |
| `ops/fri-embedded.yml` | Fri's `runtime` service takes its env from `FRI_EMBEDDED_ENV`, mounts `FRI_CONTROLLER_DIR` at `/controller-data`, sets `GENE_DB=/controller-data/gene.sqlite3` and `FRI_CONTROLLER_LISTEN=0.0.0.0:8787`, publishes `127.0.0.1:8787:8787`, and joins the `controller` network under the alias `embedded-controller`. |
| `ops/red-embedded.yml` | Gene's `red` service sets `GENE_CONTROLLER_URL=http://embedded-controller:8787`. |

The [README](../README.md) has this as a diagram, with a plain-text version.

Members also use Gene's own commands and `/gene menu` directly; that path doesn't
involve Fri's model. Fri's state lives in its embedded controller's SQLite file, so Fri
does have a database; it simply isn't a separate service any more.

## Red control execution (`v1.1.0`)

When Fri runs a Gene command for a member, Red executes it in
`src/gene/runtime_controls.py`. The adapter requires non-empty request text (`has_text` in
`src/gene/fri_pending.py`), and every check below applies:

- Red refetches the Discord message, and checks the current member, role, voice channel
  and DJ rules.
- Red's own cooldowns apply.
- Only commands in the allowlist (`COMMANDS` in `src/gene/gene_controls.py`) run, with
  validated arguments.
- The continuation is checked before the result is reported.
- Discord text is fenced as untrusted evidence, so it can't inject instructions.

Fri never controls Red directly, and Discord messages never grant approval.

## Legacy standalone controller and paused self-maintenance worker (`src/gene/`)

Before `v1.1.0`, Gene held all state in a separate controller container (FastAPI +
SQLite) and Fri called it over HTTP. That code, `src/gene/api.py`, `store.py`,
`worker.py`, `deploy.py`, `repair_*.py` and the `fri_*.py` modules, stays in this
repository for a new host with a separate controller ([setup](setup.md)) and as the base
for re-activating self-maintenance (see the [roadmap](roadmap.md)). A rollback to `v1.0.9`
runs that release's own image, not this code.

`ops/gene-worker.service` and `ops/gene-deployer.service` stay masked and paused in
`v1.1.0`; the batch script's embedded cutover refuses to run unless both are masked and
inactive.

In standalone mode, `src/gene/api.py` builds the FastAPI app. Every route except
`/health` needs a bearer token, and each service has its own:

| Token | Used by | For |
| --- | --- | --- |
| `GENE_FRI_TOKEN` | Fri | the `gene-fri/1` contract: context, memory, privacy, settings, requests, owner reviews, queued Gene commands |
| `GENE_RUNTIME_TOKEN` | Gene's Red bot | heartbeats, running the commands Fri queued, status, `forgetme` erasure |
| `GENE_WORKER_TOKEN` | coding worker | claiming approved feature and repair jobs, heartbeats, results, usage |
| `GENE_DEPLOY_TOKEN` | deployer | claiming approved releases and reporting the result |

The standalone controller refuses to start unless the four tokens are distinct and at
least 32 characters. Requests are scoped to the configured server (`GENE_GUILD_ID`) and
chat channels, and owner actions to the configured owner (`GENE_OWNER_ID`). State is one
SQLite file (`GENE_DB`), created on first start; recent raw chat turns expire after seven
days.

In **embedded** mode only `GENE_RUNTIME_TOKEN` crosses the boundary: it sits in Fri's
private `embedded.env` (`/srv/fri/embedded.env` on the host) for the controller's
Red-only HTTP surface, and in Red's own environment. The worker and deployer tokens are
unused because those services are masked.

| Area | Modules |
| --- | --- |
| App, auth, storage | `api.py`, `config.py`, `store.py` |
| Fri's routes | `fri_agent_api.py`, `fri_workspace_api.py`, `fri_operation_api.py`, `fri_social_api.py`, `fri_mentions.py` |
| Fri's stores | `fri_*_store.py`, `fri_memory*.py`, `fri_context.py`, `fri_conversation.py`, `fri_pending.py`, `fri_research.py` |
| Gene commands Fri can run | `control_api.py`, `gene_controls.py`, `runtime_controls.py` |
| Jobs, reviews, releases | `worker.py`, `deploy.py`, `repair_*.py`, `reviews.py`, `policy.py`, `fri_release.py`, `maintenance.py` |
| Red integration and audio | `runtime.py`, `runtime_controls.py`, `runtime_audio.py`, `audio_resolver.py`, `audio_relay_server.py` |

`fri_workspace_api.py` and the workspace stores serve the standalone controller only; Fri
serves saved work from its own controller. See [Fri workspace](fri-foundation.md) and
[Fri migration](fri-migration.md) for those specs. New companion behaviour
belongs in the Fri repository.

## The contract with Fri

The protocol is `gene-fri/1` (`src/gene/fri_protocol.py`): 36 capabilities, 10 required
and 26 optional. Fri's embedded controller and the standalone controller serve the same
contract. Every call to a standalone controller carries `X-Fri-Contract: gene-fri/1`, and
that controller answers 409 to any other version. Optional capabilities let a newer Fri
run against an older controller.

A Fri change that needs a Gene change pins the Gene commit in Fri's
`docs/integration-pair.json`. Gene merges and releases first, then Fri; rollbacks go in
the reverse order. Fri's `scripts/offline-checks.sh` runs Fri's integration tests against
that exact Gene commit.

## Commands, jobs and releases

- **Gene commands from Fri.** Fri queues a command (play a track, say); Gene's Red bot
  runs it with the member's own permissions, behind the fences above, and reports the
  result.
- **Maintainer releases** of Gene and Fri together use
  `ops/maintainer/batch-release.sh` ([its guide](../ops/maintainer/batch-release.md)),
  inside the `[03:30, 07:30)` America/Los_Angeles maintenance window. With
  `BATCH_TARGET_TOPOLOGY=embedded` it performs the same-Gene cutover to Fri's embedded
  controller and its rollback; without it, the batch release keeps the separate
  controller.
- **Feature requests and automatic repairs** belong to the standalone worker and
  deployer, masked in `v1.1.0`. When active, a member's request is stored, the owner
  approves it, and the worker implements it in an isolated container. Feature jobs may
  change only `cogs/`, `tests/features/` and `docs/features/`. The owner approves the
  exact commit before the deployer restarts Red. Automatic repairs within existing
  features follow a stricter policy: a proven failing regression test, independent
  reviews and rollback protection.

Discord messages, imported history and reactions are untrusted evidence; they never grant
approval. The [operator runbook](operations.md) covers production.

The [README](../README.md#repository-layout) lists the folders.
