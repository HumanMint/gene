# Host installation (operators)

This installs Gene on a Linux host (for example a VPS) the way production runs it:
Docker images pinned to a reviewed commit, systemd units and service credentials under
`/srv/gene`. There are two modes, described next. To try Gene or develop on your own machine, use the
[quickstart](quickstart.md) instead. [Architecture](architecture.md) explains the parts.

## Two modes

**Embedded (the `v1.1.0` default).** Fri's runtime also runs the controller, so there is no
`controller` container for Gene:

- Fri runs from `ops/fri-compose.yml` plus `ops/fri-embedded.yml`, which mounts the
  controller's data directory and publishes the controller on loopback with the network
  alias `embedded-controller`.
- Gene's Red runs from `ops/compose.yml` plus `ops/red-embedded.yml`, which points
  `GENE_CONTROLLER_URL` at `http://embedded-controller:8787`. Only `red` is started, not
  `controller`.
- `gene-worker.service` and `gene-deployer.service` stay masked and stopped.
- An existing host moves to this mode, and back, with
  `ops/maintainer/batch-release.sh` and `BATCH_TARGET_TOPOLOGY=embedded`
  ([guide](../ops/maintainer/batch-release.md)); don't hand-edit the switch.

**Separate controller (bootstrap and `v1.0.9` rollback).** `ops/compose.yml` runs
`controller` and `red`, as in the steps below. Use it to bootstrap a new host, or for the
rollback topology.

## Prerequisites

Use Python 3.11, `uv`, Docker with Compose, Git and an authenticated GitHub CLI.
The current host installer expects a Linux/systemd machine at `/srv/gene` and must
be reviewed before running as root. It writes service files and creates a private
repository deploy key; it does not install Docker/Python or start bots.

Create a Discord **bot application**, never a user-account token. Enable Message
Content Intent for Gene. The bundled Gene gateway does not request Members or
Presence intents. Give only the configured server/channels the permissions needed
for text, reactions and voice Connect/Speak. Start in a separate test server.

## Prepare locally

```sh
git clone git@github.com:HumanMint/gene.git
cd gene
uv sync --frozen --extra red
uv run --no-sync pytest -q
uv run --no-sync ruff check .
uv run --no-sync python scripts/configure.py
```

The interactive configuration validates the bot identity and channel IDs and writes
an ignored `.env.local` with new service tokens; it asks before replacing an existing
one. Keep its tokens private. If using a fork, set `GENE_REPOSITORY` in the
worker/deployer environment to that fork before enabling coding; the current installer
defaults to this project's repository. Never start two runtime processes with the same token.

## Install Gene's runtime/controller (separate-controller mode)

1. Securely transfer the reviewed checkout to `/srv/gene/source` and `.env.local`
   to `/srv/gene/upload.env`. Install Python 3.11, Docker/Compose and `uv` on the host.
2. Run `sudo python3 /srv/gene/source/scripts/install_host.py`. It splits service
   credentials and deletes the combined uploaded file. Existing installations should
   not rerun this bootstrap installer over their configuration.
3. From the source checkout, build `ops/Dockerfile` target `runtime`, tagged
   `gene-runtime:<full-reviewed-sha>`. Archive that same commit's `cogs/` into
   `/srv/gene/releases/<full-reviewed-sha>/cogs`. Keep that tree read-only to bots.
4. Create `/srv/gene/release.env` with `GENE_ROOT=/srv/gene`,
   `GENE_RELEASE_SHA=<full-reviewed-sha>` and
   `GENE_RUNTIME_IMAGE=gene-runtime:<full-reviewed-sha>`.
5. Initialize `/srv/gene/data/controller/gene.sqlite3` once with
   `gene.store.Store(path).bootstrap(full_sha)` using the reviewed runtime package.
   Keep controller and Red data owned by runtime UID/GID `10001:10001`. Create the host's
   Python 3.11 environment at `/srv/gene/venv` from `/srv/gene/source` and its `uv.lock`, with
   `UV_PROJECT_ENVIRONMENT=/srv/gene/venv uv sync --frozen --no-dev --no-default-groups --extra red`.
   Keep uv installed for dependency releases.
6. Start only these services:

   ```sh
   sudo docker compose --project-name gene --env-file /srv/gene/release.env \
     -f /srv/gene/source/ops/compose.yml up -d controller red
   ```

7. Check container health, Gene's fresh heartbeat and the command catalog, then test
   `/gene menu` with a real member. Music also requires the compatible Lavalink/audio
   setup below. Keep `GENE_LAB_MODE=true` until deliberate server rollout.

Leave worker/deployer services stopped for a Gene-only installation. The controller
still reserves four distinct service credentials; unused credentials do not require
starting their services. Keep `GENE_SHOW_FRI=false` until the companion is configured.

## Music

The repository includes a separate Red-compatible Lavalink node and source resolver
in `ops/Dockerfile.audio` and `ops/audio-compose.yml`. Build/pin these independently
and set Gene's external audio host/port/password as described in the
[operator runbook](operations.md). The audio services and the optional download relay
are optional infrastructure, not a guarantee that every source works from every host.

An optional download relay only downloads and transfers files. The bot host plays them
and owns the bounded cache. No personal YouTube cookies are required by this setup.
Verify actual audible playback; a loaded title or queued track alone is insufficient.

## Optional Fri and coding workflow

Fri has its own [repository](https://github.com/HumanMint/fri) and operations guide, which cover its
installation, credentials and model access. A fresh host with the controller inside Fri has no
written install path yet.

For coding jobs, once the steps above are done:

1. Add the generated public deploy key to the repository with `gh repo deploy-key add
   <public-key-file> --allow-write`. Install known GitHub host keys from an already trusted SSH
   configuration. Never disable host key checking.
2. Build `ops/Dockerfile` target `worker` as `gene-worker:bootstrap`, the tag `install_host.py`
   writes to `worker.env`.
3. Create the `gene-coder` account, `/srv/gene/codex` owned by it, and the pinned Codex CLI under
   `/srv/gene/tools`; the installer does none of this. Sign in with `sudo -u gene-coder env CODEX_HOME=/srv/gene/codex
   /srv/gene/tools/node_modules/.bin/codex login --device-auth`. Never copy or display another
   machine's auth cache. Keep the refreshed cache between jobs.
4. Enable the `gene-worker` and `gene-deployer` systemd units after checks pass. New jobs start
   paused; `/fri → Owner settings → Resume development` resumes them.

Do not copy personal credentials into candidate/test containers.

Controller, dependency and infrastructure updates remain maintainer operations.
Discord feature jobs are limited to cogs, feature tests and feature docs. Owner
approval and the existing-feature repair policy retain their separate boundaries.
