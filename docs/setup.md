# Host installation (operators)

This installs Gene and Fri on a Linux host (for example a VPS) the way production runs them:
Docker images pinned to a reviewed commit and private settings under `/srv/gene` and `/srv/fri`. To try Gene or
develop on your own machine, use the [quickstart](quickstart.md) instead. [Architecture](architecture.md)
explains the parts.

Fri's process also runs the controller, so Gene has no container for one:

- Fri runs from `ops/fri-compose.yml` plus `ops/fri-embedded.yml`, which mounts the controller's data directory
  and publishes the controller on loopback with the network alias `embedded-controller`.
- Gene's Red runs from `ops/compose.yml` plus `ops/red-embedded.yml`, which points `GENE_CONTROLLER_URL` at
  `http://embedded-controller:8787`. Only `red` is started from it, never `controller`.
- `gene-worker.service` and `gene-deployer.service` stay masked and stopped, so there is no coding workflow.

The [release script](../ops/maintainer/batch-release.md) works only on a host like this, not on an older one with
Gene's own controller.

## Prerequisites

Use Python 3.11, `uv`, Docker with Compose, Git and an authenticated GitHub CLI.
The host installer expects a Linux/systemd machine and must be reviewed before running
as root. It does not install Docker/Python or start bots.

Create two Discord **bot applications**, one for Gene and one for Fri, never a user-account token. Enable
Message Content Intent for both. Neither requests Members or Presence intents. Give only the configured
server/channels the permissions needed; Gene needs text, reactions and voice Connect/Speak, and
[Fri's quickstart](https://github.com/HumanMint/fri/blob/main/docs/quickstart.md) lists Fri's. Start in a
separate test server.

## Prepare locally

```sh
git clone git@github.com:HumanMint/gene.git
cd gene
uv sync --frozen --extra red
uv run --no-sync pytest -q
uv run --no-sync ruff check .
uv run --no-sync python scripts/configure.py
```

The interactive configuration asks for Gene's bot token, validates the bot identity and channel IDs and writes
an ignored `.env.local` with new service tokens; it asks before replacing an existing
one. Keep its tokens private. Channels Fri may chat in besides the workshop go in a line `FRI_CHANNEL_IDS=`
([.env.example](../.env.example) has the other optional settings). Never start two runtime processes with the
same token.

## Install

Run step 1 on your machine, in the folder that holds both checkouts, and the rest on the host, as root. `GENE_SHA`
and `FRI_SHA` are the full reviewed commits, `SERVER` the host's address.

1. Copy both commits and the private configuration to the host. Don't copy the folders themselves: Gene's also
   holds `.env.local`.

   ```sh
   git -C gene archive $GENE_SHA | ssh root@$SERVER 'mkdir -p /srv/gene/source && tar -x -C /srv/gene/source'
   git -C fri archive $FRI_SHA | ssh root@$SERVER 'mkdir -p /srv/fri/source && tar -x -C /srv/fri/source'
   scp gene/.env.local root@$SERVER:/srv/gene/upload.env
   ```

2. Write the private files. This splits the credentials between Gene, the controller and Fri, masks the two old
   units and deletes the uploaded file. It refuses on a host that is already installed.

   ```sh
   python3 /srv/gene/source/scripts/install_host.py
   ```

3. Put Fri's own bot token in the empty `DISCORD_TOKEN=` line of `/srv/gene/secrets/fri.env`, and Fri's model access
   in `/srv/gene/secrets/fri-chatgpt` as
   [Fri's guide](https://github.com/HumanMint/fri/blob/main/docs/operations.md#new-installations) describes: the
   Anthropic key as `anthropic-key`, or the ChatGPT session, with mode `0600` and owner `10001:10001`.
4. Build the images and lay out this release's cogs, which stay read-only to the bots. The release script still
   expects a worker image, though nothing runs it.

   ```sh
   for target in runtime worker; do
     docker build -f /srv/gene/source/ops/Dockerfile --target $target \
       --label org.opencontainers.image.revision=$GENE_SHA -t gene-$target:$GENE_SHA /srv/gene/source
   done
   docker build -f /srv/fri/source/ops/Dockerfile --build-arg FRI_RELEASE_SHA=$FRI_SHA \
     -t fri-runtime:$FRI_SHA /srv/fri/source
   mkdir -p /srv/gene/releases/$GENE_SHA
   cp -r /srv/gene/source/cogs /srv/gene/releases/$GENE_SHA/cogs
   ```

5. Copy uv 0.11.30, the version the hosted checks use, to `/srv/gene/tools/uv`, owned by root and writable by nobody
   else, folder included. Later releases run it from there; the release script never downloads it. Then create the
   host's Python environment, which the release tools use.

   ```sh
   install -d -o root -g root -m 0755 /srv/gene/tools
   install -o root -g root -m 0755 "$(command -v uv)" /srv/gene/tools/uv
   /srv/gene/tools/uv --version  # must be 0.11.30
   cd /srv/gene/source
   UV_PROJECT_ENVIRONMENT=/srv/gene/venv /srv/gene/tools/uv sync --frozen --no-dev --no-default-groups --extra red
   ```

6. Create the controller's database, with Fri's code, and record both as the live release. The
   [release script](../ops/maintainer/batch-release.md) starts from this record.

   ```sh
   /srv/gene/venv/bin/python /srv/gene/source/scripts/install_host.py record $GENE_SHA $FRI_SHA
   ```

7. Create Red's container and its network, start Fri, then start Red.

   ```sh
   gene() { docker compose --project-name gene --env-file /srv/gene/release.env -f /srv/gene/source/ops/compose.yml \
     -f /srv/gene/source/ops/red-embedded.yml "$@"; }
   fri() { FRI_EMBEDDED_ENV=/srv/fri/embedded.env FRI_CONTROLLER_DIR=/srv/gene/data/controller \
     docker compose --project-name fri --env-file /srv/fri/release.env -f /srv/gene/source/ops/fri-compose.yml \
     -f /srv/gene/source/ops/fri-embedded.yml "$@"; }
   gene create red
   fri up -d runtime
   gene up -d red
   ```

8. Check that both containers are healthy (`docker ps`), then test `/gene menu` with a real member. Fri starts
   switched off: say `fri change your settings: turn yourself on` in the workshop and press **Apply**. Music also
   requires the compatible Lavalink/audio setup below.

Once Fri is on, `GENE_SHOW_FRI=true` in `/srv/gene/secrets/runtime.env` adds Fri to Gene's menu. Later versions are
installed with the release script.

If a step stops halfway, remove what it wrote before repeating it. This is only for a host that has never run.

- **Step 2:** `/srv/gene/secrets`, `/srv/fri/embedded.env` and `/srv/fri/install.json`. If it asks for a correction in
  `upload.env`, it has written nothing yet.
- **Step 6:** `/srv/gene/data/controller/*`, `/srv/gene/staging` and `/srv/fri/w5-owner.json`.

## Music

The repository includes a separate Red-compatible Lavalink node and source resolver
in `ops/Dockerfile.audio` and `ops/audio-compose.yml`. Build/pin these independently
and set Gene's external audio host/port/password as described in the
[operator runbook](operations.md). The audio services and the optional download relay
are optional infrastructure, not a guarantee that every source works from every host.

The resolver downloads on the bot host, which plays the files and owns the bounded cache; it needs
640 MB of memory for that. An optional relay on another connection is the backup: it only downloads
and transfers a file when the bot host's own try fails. No personal YouTube cookies are required
by this setup.
Verify actual audible playback; a loaded title or queued track alone is insufficient.
