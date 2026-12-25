# Operations

> **`v1.1.0` status:** production runs Fri's embedded controller. Fri uses
> `ops/fri-compose.yml` plus `ops/fri-embedded.yml`; Gene's Red container uses
> `ops/compose.yml` plus `ops/red-embedded.yml`, with
> `GENE_CONTROLLER_URL=http://embedded-controller:8787`. `gene-worker.service` and
> `gene-deployer.service` are masked. The cutover to this topology, and its rollback, run
> through `ops/maintainer/batch-release.sh` with `BATCH_TARGET_TOPOLOGY=embedded`. Image
> retention, audio, the download relay, the Red playback adapter, maintainer releases, recovery and
> privacy below are live; the rest is the historical separate-controller runbook, for the `v1.0.9` rollback topology.

For a new installation, start with [setup](setup.md). Fri runs from
[its own repository](https://github.com/HumanMint/fri).

## Hosts and credentials

The trusted checkout and service files live under `/srv/gene` on Hostinger. Docker
containers run as UID 10001. The small trusted worker/deployer wrappers run as root
to orchestrate isolated containers, backups, and release mounts. They are part of
the control plane, never editable by automated feature jobs. Existing Hostinger
applications and OpenClaw are separate and are not managed by this project.

- `source/`: installed control plane; update deliberately as a maintainer.
- `secrets/{controller,runtime,fri,worker,deployer}.env`: separate service credentials.
- `secrets/github_ed25519`: repository-specific deploy key for the trusted wrappers.
- `codex/`: dedicated subscription login owned by `gene-coder`; one worker at a time.
- `data/controller/`: SQLite requests, approved context, audit, releases, usage.
- `data/red/`: Red settings, playlists, highlight IDs, runtime heartbeat.
- `releases/<full-sha>/cogs/`: immutable feature releases.
- `work/`: private coding worktrees; successful raw event streams are deleted.
- `backups/<job-id>/`: controller snapshot and stopped Red state before a release.

Use the GitHub CLI for repository management. `gh auth status` verifies its OAuth
connection; `ssh -T git@github.com` verifies Git transport independently. Credentials
are never included in repository files, tool output, or Discord messages.

Compose command prefix on Hostinger:

```bash
sudo docker compose --project-name gene --env-file /srv/gene/release.env \
  -f /srv/gene/source/ops/compose.yml
```

Add `ps`, `up -d`, `logs --tail 60 red`, or `stop red` as needed. Logs can contain
request details or source-service errors; inspect privately and never paste secrets.
The controller listens only on host loopback port 8787 and its private Docker network.

## Audio on Hostinger; downloads through the Mac

Hostinger runs the pinned Red-compatible Lavalink `3.7.13+red.5` and the separate Gene
source plugin. Red remains an upstream package; its commands, player, queue, and
metadata cache are unchanged. Red's `audioset cache` manages metadata, not downloaded
music files ([upstream documentation](https://docs.discord.red/en/stable/cog_guides/audio.html#owner-only-audioset-commands)).
The downloaded-file cache below therefore belongs to the external audio service.

YouTube asks the Hostinger address to sign in or prove it isn't a bot, so downloads go through
the home connection instead, without personal cookies.

The private path is:

1. Red on Hostinger asks its private Lavalink node to play a YouTube ID.
2. Hostinger checks `/srv/gene/data/audio/media` for a complete cached file.
3. On a miss, the Mac downloads audio without transcoding, encoding, or voice playback.
4. The Mac transfers the complete file over Tailscale. Hostinger verifies the byte count
   and SHA-256, then atomically publishes the file. Partial or mismatched transfers cannot play.
5. The Mac deletes its temporary transfer directory after a completed or interrupted send.
   Failed downloads are also removed; process-crash debris is removed when the relay restarts.
6. Lavalink on Hostinger reads the local cached file and sends Discord voice packets.

Only the download relay remains on the Mac. It runs at background priority and is idle
between requests. Its server waits for socket events instead of running Uvicorn's normal
10 Hz housekeeping timer; termination signals still wake shutdown immediately. The relay
has no request-count limit, supervisor heartbeat, or periodically refreshed Date header.
Its independently pinned release is recorded in `.audio/relay-release.json`.
There is no Mac Java audio process, continuous audio stream, or voice
connection. Existing Cobalt agents, ports, and cookies remain independent.

### Cache policy

The persistent Hostinger cache survives audio and bot releases. A play refreshes the
track's seven-day lifetime. Hourly cleanup and request-time cleanup remove expired idle
tracks. At capacity, the least recently played unleased tracks are evicted first. Playback
leases persist across resolver restarts and are released by the source plugin; orphaned
leases expire after two hours. No unrelated files or Red metadata are managed here.

`GENE_AUDIO_CACHE_BYTES` is set at installation to 10% of then-free space on the cache
filesystem (approximately 6.5 GiB on the current VPS), not a preallocated reservation.
`GENE_AUDIO_RESERVE_BYTES=2147483648` preserves at least 2 GiB of free space. Admissions
include incomplete downloads and metadata; low space fails closed rather than filling
the disk. Per-track limits remain 64 MiB and 30 minutes. Downloads are serialized and
identical cache misses coalesce. Limits and the seven-day TTL are explicit in the private
`/srv/gene/secrets/audio-resolver.env` file.

Cached display metadata contains only the video ID, title, artist, duration, and canonical
YouTube link. A cached link can play with the Mac offline. New searches still require the
home connection; Red may also answer previously cached metadata lookups itself.

### Install and verify

Build `ops/Dockerfile.audio` targets `node` and `resolver` as `gene-audio:<full-sha>` and
`gene-audio-resolver:<full-sha>`. Audio has its own maintainer-controlled Compose project:

```sh
docker compose --env-file /srv/gene/audio-release.env \
  -f /srv/gene/source/ops/audio-compose.yml up -d
```

`GENE_AUDIO_SHA` pins that project independently of feature releases. Its node joins the
existing private `gene_default` network as `gene-audio`; no host/public port is published.
The resolver shares the node's network namespace and listens on port 2334 of that private
network: set `GENE_RESOLVER_BIND=0.0.0.0` in `audio-resolver.env`. Both containers
share only the dedicated media volume (read-only for Java). The node's password and
resolver token are separate; the Mac relay has another token.

Stage the home relay using:

```sh
uv run --no-sync python scripts/install_download_relay.py --stage .audio/relay-stage
```

The ignored `.env.local` supplies `GENE_RELAY_TOKEN`, `GENE_RELAY_BIND` (Mac Tailscale IP),
`GENE_RELAY_PEER` (VPS Tailscale IP), and optional `GENE_RELAY_PORT` (2335 by default).
Install a clean committed release with `--release-sha <full-sha>`. Its immutable source
and environment live in `.audio/relay-releases/<sha>`, served by
`local.dan.gene.download-relay`. The relay binds only the configured Tailscale address,
rejects other source IPs, requires its token, and disables forwarded-IP trust.

Before switching Red, test the candidate's complete download, cache reuse with the Mac
unavailable, native decoding/seek, and sender timing. Back up the runtime/audio configuration
and keep the previous image and source. A failed audio release restores its previous pinned audio
image and relay definition. Never claim
Discord voice playback is verified merely because a search or health endpoint succeeds.
The native `audio-plugin/test/PlaybackProbe.java` and `UdpTimingProbe.java` are included
in the audio image for decoding, seeking, and timed sender checks without a compiler.

## Releases and recovery

### Gene Docker image retention

`scripts/gene_image_retention.py` is a standalone, root-owned host maintenance tool.
It does not rebuild or restart Gene, change controller approvals, delete backup/source/data
directories, or touch another application's images, containers, volumes or build cache.
The only removable tags are `gene-runtime:<full-sha>` and `gene-worker:<full-sha>`.
Inactivity, age and an empty tag list are never retirement evidence.

**Release history.** Releases are recorded two ways, and the tool reads both:

- `batch-release.sh` (the daily release): `staging/batch-<G>-<F>[-N]/manifest.json` plus its
  `journal` (`staging/batch-<G>/` before `1ad1493`, whose manifest names no old pair). A batch is
  in service when its journal has `gene_recorded`, `fri_switched` and `resumed`, and neither
  `intent:rollback` nor `resumed_old`. A batch that changed Gene is one rollback level; a Fri-only
  batch moves no Gene. These releases write no controller `deployments` row.
- Older installs: the controller's successful `deployments` rows, with `backups/maintainer-<sha>`
  or, for cog-only feature/repair/rollback jobs, `backups/<job>`.

From the controller's `active_sha`, each step back is the latest earlier release of that SHA in
either record; two at the same time refuse as ambiguous. The tool keeps two complete rollback
levels behind the live release. Cog-only steps are traversed without counting. A batch level counts
only when everything its `rollback-gene` and `resume-old` read is present and consistent:

- the manifest's `old_gene`, `old_fri` and `downgrades` (a `batch-<G>` manifest has no old pair, so
  only the older script that made it could roll it back, and it never counts);
- the journal's `gene_attempted`, `drained`, `gene_recorded`, `fri_switched` and `resumed`;
- every manifest tag (old and new runtime, worker and Fri) still naming its recorded image ID;
- `baseline.json` for the old release: its `active_sha`, a `previous_sha` that is the next level's old
  Gene, a `source` of the old release or `unmarked`, and Gene's and Fri's guild and presence;
- the switch backup under `backups/`: `release.env`, `worker.env` and `fri-release.env` naming the
  manifest's old pair, `fri-release.json` for the old Fri, `db/controller.sqlite3`, and
  `installed-source/` marked as `baseline.json`'s source, with `ops/compose.yml` and
  `ops/fri-compose.yml`;
- `releases/<old Gene>/cogs`;
- on the first level, the controller's `previous_sha` naming its old Gene and the live runtime and
  worker pins naming its new images.

A Fri-only batch on top of a Gene level must be undone by `rollback-fri` before that level's
`rollback-gene` can start, since `pair_check` accepts only the level's own Fri. So every Fri-only batch
in service above a level, newest first, must also be complete before the level counts:

- the manifest's old pair, only its Fri changed, and every tag still naming its recorded image;
- the journal's `fri_backup`, `drained`, `gene_recorded`, `fri_switched` and `resumed`;
- `baseline.json` for its Gene, whose `previous_sha` and source are the Gene release it sits on's;
- its backup's `fri-release.env` and `fri-release.json` naming its old Fri;
- its Gene images being the ones that Gene release put in service.

The pair must continue down the chain: each Fri-only batch's Fri is the Fri rolled back to so far, and
each step's new images are the ones the release after it replaced. The live Fri pins must be the Fri
of the latest batch in service. The plan lists Fri-only steps in `lineage` with `fri_only`; they don't
count as levels.

Last, each recovery must pass the checks `batch-release.sh` makes before it changes anything, on the state
the recoveries above it leave. The tool starts from the live host (`release.env`, `secrets/worker.env`,
Fri's `release.env` and `release.json` as bytes, the controller's `active_sha`, `previous_sha` and
`fri_active_sha`, the source marker and the three service containers' images). It then evaluates
`pair_check` for each `rollback-gene` and `fri_pair_check` with `gene_unmoved` for each `rollback-fri`:
the same fields, the same byte comparisons, and the same exception that a restored record may be its
own saved bytes. After each check passes, it applies what that rollback restores: the backup's exact
bytes, the old images, settings and source. A saved Fri record whose `previous` doesn't match, for
example, refuses the level whose rollback reads it next. An owner's rollback of a cog-only release
through the deployer is followed the same way (`store.rollback`, `deploy.activate`). A feature deploy
above a batch therefore refuses: undoing it leaves `previous_sha` at the feature, which `pair_check`
rejects, and the batch tooling needs that reconciled by hand anyway (`baseline` refuses it too). A
legacy install's rollback has no script to mirror, so nothing below it is simulated. Bytes are only
compared, never printed or stored.

Every rollback is simulated to its end, including the source move and `verify old`, and a level that
would stop partway refuses. A legacy maintainer level is complete with
`installed-source/`, `controller.sqlite3`, `red.tar.gz`, `fri.tar.gz`, pins naming the previous
release, and its cogs. An incomplete level inside the two protected levels refuses and names what
is missing; levels beyond them are not consulted.

A malformed, unreadable or symlinked record, an unrecognized `staging/batch-*` directory, a missing
or retagged image, an incomplete backup, disagreeing pointers or pins, a live release whose batch
rolled back or never recorded its switch, and ambiguous history all refuse (exit 1). A batch in
flight (drained or paused without resuming, or mid-rollback), a running batch command, a Gene build
or deployment, a Docker build, a pending deployment receipt or another retention run skip the run
instead (exit 4): nothing changes and the next window tries again.

**The batch lock.** A run, plan or apply, takes `batch-release.sh`'s own lock, `/srv/gene/batch-release.lock`
(`flock` exclusive, non-blocking), and holds it from discovery through the last removal. If a batch
command holds it, the run skips. While retention holds it, a batch command that starts, recovery
included, stops at its lock check (`another batch-release command ... still is running`, exit 1,
logged `failed: exit 1`) before it reads or changes anything; `fuser -v` shows the holder, and the
command is repeated once retention finishes. So nothing a batch stages can name an image mid-removal.
To keep that wait short, a run gives the lock back within 10 minutes of taking it, measured on a
monotonic clock. Every command it starts, discovery and planning included, times out at the time left;
when that runs out it stops without saving a plan and skips (exit 4). A removal starts only with two
minutes left, so the rest wait for the next window (`deferred`). The service's 20-minute timeout bounds
anything else.

**What it keeps and what it removes.** It removes a release tag only with supersession evidence
past a 24-hour grace period: a successful deployment's backup, a batch in service (its old Gene
images retired when it resumed, dated by its journal), a configured version the tool saw replaced,
or an explicit `retired_images` entry. A batch is evidence only when its record checks out: its old
pair is that release's own `gene-runtime:<old>` and `gene-worker:<old>` tags, still naming the recorded
image IDs, and its switch backup's pins name the same pair. Otherwise it supersedes nothing. It always keeps container references (including stopped
containers), the current pins and running services' images, every image of both rollback levels,
pending proposal/approval versions, holds, configured references, audio and other repositories.
It also keeps every image in the manifests of the three most recently resumed batches and of any
unfinished batch. Separately, `batch-release.sh cleanup` keeps the old and new images of the
`KEEP_RELEASES` (default 2) most recent resumed, non-reverted Gene rollback levels, including
every Fri-only batch above a kept level without consuming a slot. The live Gene-changing batch
is level one; keep `KEEP_RELEASES` at least 2 to preserve the timer's two complete rollback levels.
Reactivation renews the grace period.

Ownership between the two cleanups (owner request, gene #76):

- `fri-runtime:<sha>` release tags belong to `batch-release.sh cleanup`. This tool never removes
  them; its plan lists them as kept, with that reason.
- `cleanup` removes release tags with a plain `docker image rm`, so Docker also prunes that image's
  unnamed parents. This tool removes with `--no-prune`, then only the exact unnamed ancestors it
  recorded from a retired Gene image before untagging it. Tagged ancestors stay. If Docker keeps a
  retired runtime object after its last managed tag for worker children, that recorded ID stays
  eligible for a later plan. Exact-ID removal intent is synced before invoking Docker.
- Untagged objects neither tool recorded (dangling rebuilds, intermediates of kept images) are never
  removed automatically. The plan names each one either the parent of a kept image or unclassified,
  for a maintainer to review separately rather than widening the deletion rule.
- There is no `docker system prune`, no forced removal, and no implicit parent prune. Docker's normal
  dependency checks keep any parent with remaining children or containers.

**The plan.** Every run writes `image-retention-plan.json` (version 2) before it removes anything:
`delete` (exact image IDs, their tags, evidence and retirement time), `delete_parents` (exact
unnamed ancestor IDs), `keep` (every image object `docker image ls -a` lists, with the reasons it
stays), `keep_summary` (counts by first reason), `lineage` (each rollback level and its record),
`live`, `deletion` (`enabled`, `disabled in the policy` or `plan only`) and `bytes`. A planned image
a kept image is built on carries `docker_keeps`. `bytes` is the layer bytes the removals free, each
shared layer counted once: between `lower_bytes` and `upper_bytes`, equal (`exact`) when every
layer's size is known. They assume every removal succeeds, and they are
Docker's uncompressed sizes: with the containerd image store, compressed blobs are freed too.
Measure `df` before and after. Docker's own reclaimable figure is not used.

**Schedule and the window.** The timer starts the service daily at 07:10 America/Los_Angeles, late in
the window so the day's batch has usually resumed, with up to five minutes' delay and no catch-up
(`Persistent=false`), so its hold on `batch-release.lock`, ten minutes at most, ends by the close.
Planning and removal both run only inside the maintenance window, [03:30, 07:30): a plan run takes
the tool's lock and writes the plan and status files, so it is a production action too. Outside the window a run takes no lock, writes
nothing but its log line and exits 4; `MAINTENANCE_EXCEPTION='<who, when, why>'`, on the owner's
explicit words, lets it run and is logged. The window is checked again right before each Docker removal, after
that image's inspection and recorded intent; at the close the rest wait for the next window (`deferred`). Removal needs both `--apply` (the service
passes it) and `"apply_enabled": true` in the policy. Without the policy flag every run only plans,
so a newly installed or repaired tool removes nothing until a maintainer has reviewed its plan.

**Health.** Each run inside the window updates `image-retention-status.json`: the last run (mode,
outcome `ok`, `skipped` or `failed`, detail), the last success with its exact plan and removals, and
the failures since. `gene_image_retention.py --status` is read-only (no lock, no writes, no
container), so it can run at any hour. It combines that record with the timer's and service's
systemd state and reports `status`: `ok`, `failing` (the last service run failed, or a run failed since the last success: a skip clears nothing),
`disabled` (the timer is not enabled and active), `never-run`, `stale` (no success for 50 hours, two
missed windows) or `unknown`, with `healthy`, `reasons` and `last_success_at`. It exits 0 only when
healthy. An enabled timer whose service keeps failing reads as failing, not healthy.

**Production-action log.** Every run, refused, skipped, failed or successful, appends one line to
`/srv/gene/production-actions.jsonl` beside `batch-release.sh`'s and the deployer's: local time and
zone, actor, trigger, `image-retention plan|apply`, reason, live Gene/Fri SHAs (unchanged by this
tool), duration, outcome, exception, the maintenance release, and the exact planned and removed
tags and IDs. It holds no secrets or member content. It only appends; the release tools trim it.

The maintenance policy and state live privately under `/srv/gene/maintenance/`:

- `image-retention-policy.json`: version 1, `keep_images` (explicit planned/on-demand image
  references or IDs), `retired_images` (exact image IDs with `tags`, `retired_at`, and
  `evidence`) and `apply_enabled` (default false).
- `image-retention-state.json`: previously configured versions, retirement evidence, removal intents
  and recorded ancestors. Only a removal run updates it.
- `image-retention-plan.json`, `image-retention-result.json` and `image-retention-status.json`: the
  latest plan, removals and health record. They contain image metadata, never environment
  credentials or conversation data.
- `image-retention.lock`: held across discovery and cleanup.

The hardened service allows controller-directory access for SQLite's WAL shared-memory and
locking files, and appends to the action log. Controller queries use `mode=ro` and `query_only`;
retention does not modify requests, approvals, usage, conversations or release records. Do not use
SQLite `immutable=1` or copy an active database without its WAL to work around reader access, since
that could hide current release references. Env files are read only for `*_IMAGE` and release SHA
lines, never printed.

The tool holds `batch-release.lock` for its whole run (above), skips while a batch is in flight, and
rechecks every reference, the staging journals included, before each removal. Before planning to reuse an old version, add its tag or exact image
ID to `keep_images`, and keep that hold until the function is retired. Never authorize image deletion
from Discord text, imported history, or a feature job.

**Install or update, in the window only.** Install the reviewed script in an immutable directory
`/srv/gene/maintenance/releases/<maintenance-sha>/gene_image_retention.py` and point `current` to it;
record the maintenance SHA separately from the running bot SHA. Install the two unit files, then
check them: `systemd-analyze verify` and `systemd-analyze calendar '*-*-* 07:10 America/Los_Angeles'`
(a zone in `OnCalendar` needs systemd 235 or later), then `systemctl daemon-reload`. Run a plan:

```sh
sudo python3 /srv/gene/maintenance/current/gene_image_retention.py
```

It takes `maintenance/image-retention.lock` and `batch-release.lock` for its run, writes `image-retention-plan.json` and
`image-retention-status.json`, and appends one action-log line. It reads Docker metadata, the
controller DB read-only and the staging records; it starts no container and removes nothing.
Review the plan; only then set `"apply_enabled": true` in the policy, in a window, and log it.
To disable retention, stop/disable only `gene-image-retention.timer` and wait for any current
oneshot service to finish. Preserve its policy and audit files. The bot's services and the
retained rollback bundles do not depend on this maintenance tool.

Bot releases never install or update this tool or its systemd units. Updating retention needs a
separate maintenance installation. Stop the old timer and wait for any active oneshot before
switching the script and matching units together; preserve the old selector, units, policy and
state for recovery. Keep `apply_enabled` false until the new installation's exact plan is reviewed.
Enabling it authorizes future daily deletion of proven retired images under the same protections;
it is not approval for a broader prune. Check `--status` alongside bot health after releases.

**Build storage.** The runtime Dockerfiles install frozen third-party dependencies before copying
source, so source-only releases reuse those layers. Build-time uv downloads use a temporary cache
instead of retaining a second copy in each image. Gene's runtime and worker targets and Fri's
runtime keep their existing names and UID 10001. CI checks the installed runtime and offline worker
and compares actual image layers after a source-only rebuild. A dependency or base-image change
can still add a large layer set: check filesystem headroom before staging, then check retention
health after cleanup. These cache changes do not authorize deletion of existing unclassified images.

### Maintainer releases

Releases follow [the batch-release guide](../ops/maintainer/batch-release.md).

The optional Claude worker key is configured only when the owner enables the worker. Supply
`GENE_CLAUDE_KEY_FILE` as a path using a systemd drop-in for `gene-worker.service`.
Keep the rollback-managed `worker.env` byte-for-byte intact. The key file itself is separate
and readable by the sandbox UID. While the worker and deployer remain masked, the release
does not enable either service.

### Models and subscription usage

A fresh install defaults new coding jobs to `gpt-6.2-sol`, high effort; an existing install keeps
its saved selection until the owner picks another **Coding model** in `/fri`. Its list refreshes from
Codex app-server `model/list` between jobs, even while paused, without an inference turn. Each job
keeps the model and effort it started with, and an unavailable selection fails visibly. Keep the
pinned Codex CLI updated deliberately. Fri's models, failover and usage are in
[Fri's operations guide](https://github.com/HumanMint/fri/blob/main/docs/operations.md).

### Connect Fri

Install Fri from [its own guide](https://github.com/HumanMint/fri/blob/main/docs/operations.md#new-installations).

### Discord requests: approve and deploy

Conversational request previews use message text, not embeds or downloadable files.
Long requests have Back/Next pages; submission is enabled after every page has been
shown. Cancel removes the controls without creating a request. The preview works
even when the original chat reply suppressed link embeds, including owner DMs.
In public channels, the detailed preview stays in the requester's private panel.

Owner personality changes use a separate, versioned settings preview with Apply
and Cancel. Fri can offer this from the current private conversation, including
short answers to a tone clarification. The action edits only voice preferences;
it does not create a feature job or alter authority. A changed settings version
invalidates an older preview. Settings text is paged and readable without JSON.

New Discord requests enter `awaiting_owner`. They cannot reach the coding worker until
the owner reviews the complete stored request and selects **Allow coding**. The controller
binds that decision to a hash of the request and its source; changed requests and stale
buttons fail closed. Existing queued requests without intake approval are held during
migration. Intake approval never authorizes a live release.

Fri sends the configured owner a DM with an untrusted-text preview and the full request
as a text attachment. Once a tested proposal is ready, it edits that same DM with the
code link and complete SHA for release approval. Notifications use persisted message IDs,
short delivery leases, and ten-minute retries when DMs are unavailable. The configured workshop's
**Requests** panel remains a fallback. Delivery never grants approval. Only owner clicks
on Fri-authored review components can approve work from DMs. Verified members can have
bounded support conversations there, but other users' clicks, forged references, and stale
approvals remain rejected.

An allowed request produces a `codex/request-<id>` branch. The wrapper checks changed paths,
rejects symlinks and likely secrets, and runs tests/lint without credentials or network.
Failed tests or lint are returned to the selected model for up to two repairs in the same worktree.
Every attempt records its usage. Scope or credential violations stop the job immediately;
three unsuccessful coding attempts leave a failed request and never publish a branch.
Inspect the GitHub diff in Fri’s Requests panel, then approve its full 40-character SHA.
An intervening deployment invalidates older proposals. Re-submit/rebuild those requests
against the new release. Approving another SHA or approving as a member fails.

The coordinator snapshots state, stops Red, mounts the approved code, and requires a
fresh heartbeat with the expected SHA and a live connection to the configured guild.
If that fails, it restores the preceding code and checks it again. Code rollback does
not undo state; ordinary feature changes must remain backward compatible. State restore
is a deliberate operator action from the stopped Red backup if needed.

After a deployment attempt completes, the coordinator atomically saves its result to
`/srv/gene/deploy-result.json` (0600) before reporting it. A connection failure or
coordinator restart retries that receipt before claiming new work. The controller
accepts an exact duplicate lease/outcome once and never reapplies an older release.
Changed outcomes or leases are rejected. Retrying a receipt never reruns deployment.
If the coordinator dies before recording a known result, the existing deployment
lease remains blocked for operator reconciliation; do not invent or replay its outcome.

Approved feature and repair jobs deploy only in the maintenance window, and only while the day's one
production batch is unused: an automatic deployment counts once claimed, whatever its outcome, and a
maintainer batch once it drains. A held job stays approved for a later day. A fix for a crash, data
loss, a privacy leak or a broken rollback can skip the cap, never the window: on the owner's explicit
words, mark it with `python -m gene.maintenance critical <job id> --reason '<P0 reason>'` on the host
(`critical-list` shows the marks). Rollbacks run at any hour and never count.

**Pause development** in Fri’s owner settings stops new work; an already-running job/release is allowed to finish.
For an emergency, stop `gene-worker` / `gene-deployer` through systemd. The existing bot
continues running. A deployment interrupted by a host crash remains `deploying`; it is
not automatically retried. Inspect `release.env`, the heartbeat SHA, and the job record;
restore a known healthy release or complete the matching deployment result using the
deployer credentials. Never manually mark an unknown runtime healthy.
Check for `deploy-result.json` when reconciling a stuck release. A valid pending result
will normally clear itself after controller connectivity returns. Preserve and inspect
an invalid or conflicting receipt privately instead of deleting it to unblock claims.

A deployment that stopped Red and then failed without any release proving healthy, its
restore included (or whose restore couldn't start), reports `runtime_unknown` with its
failure. While that result waits for the controller, `deploy-result.json` keeps the four
fields every deployer reads and `deploy-runtime.json` beside it names the same job and lease,
so a deployer downgraded below this change still finishes the receipt (without the runtime
state) and claims again; the next receipt replaces the leftover file. Treat an invalid
`deploy-runtime.json` like an invalid receipt. The controller keeps `active_sha` as the
last release a health check proved and records the runtime as unknown: `/status` shows
`runtime_unknown` (the job, the release it tried, the one it tried to restore and since
when). Until it's cleared, approved feature and repair jobs wait unclaimed, and the
reporter reply for a shipped repair refuses. An owner
rollback can still go out at any hour: it backs up, proves its release healthy or restores
the recorded one, as usual. A deployment that proves its release healthy makes the runtime
known again. Otherwise, once a maintainer has the release `active_sha` names running with a
fresh healthy heartbeat, they clear it on the host, which writes an audit row:

```sh
sudo /srv/gene/venv/bin/python -m gene.runtime_state status /srv/gene/data/controller/gene.sqlite3
sudo /srv/gene/venv/bin/python -m gene.runtime_state clear /srv/gene/data/controller/gene.sqlite3 \
  --sha <active_sha> --actor maintainer:<name> --reason '<what was checked>' \
  --health /srv/gene/data/red/gene-health.json --log /srv/gene/production-actions.jsonl
```

It refuses another SHA, a stale or unhealthy heartbeat, one written before the runtime
became unknown (or before a newer failure marked it again), or a deployment in flight. It
reads the heartbeat under the controller's write lock, so no failure lands between. If a
different release is what's running, record it through a maintainer release first.
`batch-release.sh` doesn't read or clear the state; after its `resume`, clear it with the
release it recorded. A deployer from before this change reports no runtime state, as before;
an older controller ignores the field, and a Gene rollback below it leaves the setting in
place, unread. Receipts compare on success and detail alone in every version, so a replay
crosses an upgrade or rollback either way. When an older controller committed a receipt
whose acknowledgement was lost, the upgraded one records the replay's `runtime_unknown`
once, unless a later claim, a maintainer clear or a recorded release has come since.

The trusted `gene` control cog should remain loadable. If a candidate breaks it, use
SSH for recovery; Discord commands are not the only recovery path.

Do not overwrite the `bootstrap` image tag with a new control plane.

Fri can hand ordinary Gene controls to public threads under approved FF channels.
The controller retains the actual thread as the destination; Gene rechecks its parent,
current member/bot thread permissions, source author, and original message before
execution. Private threads, a different parent, and redirected public requests fail
closed. Lab controls still cannot operate FF music, and Red's own command checks apply.

## Privacy

What Fri remembers, for how long, and how members see and erase it is in
[Fri's operations guide](https://github.com/HumanMint/fri/blob/main/docs/operations.md#member-profiles) and
[its limits](https://github.com/HumanMint/fri/blob/main/docs/limits.md#notes-and-summaries).
Saved chats are a member's last six exchanges per conversation, kept for seven days.

`gene forgetme true` removes the caller's request text, chats, personal notes, links and approved facts from
the active database, and cancels pending proposals. It cannot recall inputs already
sent to a running job or delete Discord/GitHub records. Raw failed-job logs/worktrees
and backups are private operator records; remove them when resolving erasure requests.
Keep at most 7 days of backups and failed-job diagnostics once the lab has stabilized.

## Primary references

- [Red audio](https://docs.discord.red/en/stable/cog_guides/audio.html)
- [Red-compatible Lavalink](https://github.com/Cog-Creators/Lavalink-Jars/releases/tag/3.7.13%2Bred.5)
- [Codex trusted private automation](https://learn.chatgpt.com/docs/auth/ci-cd-auth)
- [Codex noninteractive output and usage](https://learn.chatgpt.com/docs/non-interactive-mode)

## Fri attention and gradual learning

Fri's settings, channel lists and limits are in [Fri's limits](https://github.com/HumanMint/fri/blob/main/docs/limits.md).

Never fake owner messages for a live smoke test: use Fri's isolated evaluator, `python -m fri.fri_eval`.

For a second, chat-only testing room, set `FRI_TEST_GUILD_ID` and
`FRI_TEST_CHANNEL_ID` in controller.env. Fri reads this scope from the controller.
The current Lab room is `#tests_n_stuff`; no extra slash registration is needed.
It uses the same mentions, name addressing, two-minute follow-ups, and conservative
Luna attention as shared FF channels. Conversation turns and personal preferences
use the actual Lab guild ID, and Lab cooldowns have a separate allowance. FF facts,
reports, summaries, and history never enter Lab replies. Global voice preferences
still apply so the room tests the real personality. Lab is excluded from automatic
history learning, Gene error investigation, and feature/release requests. Owner
settings remain in FF or owner DMs. Privacy opt-out is global for that user.
The Fri health file includes Lab connection and view/send/history permission checks.

### Autonomous archive exploration

With `exploration_enabled=true`, learning passes actively investigate existing
human conversations instead of waiting for new posts. `exploration_days=365`
sets the owner-approved one-year boundary independently of the seven-day recent
context window. The channel allowlist, FF ADMEN eligibility, opt-outs, per-pass
reservation, daily allowance and report delivery gate still apply. No old Fri/bot
replies, private threads, DMs, or images enter this learning path.

Each pass refreshes the complete current FF ADMEN roster through Discord's
[List Guild Members endpoint](https://docs.discord.com/developers/resources/guild#list-guild-members).
This requires the application's Guild Members privileged intent to be enabled;
a failed/incomplete roster never falls back to a partial gateway cache. The
controller chooses a member from a persistent round shared across learning channels.
Every currently eligible, opted-in member gets a turn before anyone repeats.
Existing successfully read member history counts once toward the first round.
New role members join the current round; departed members and opt-outs do not block it.

A member with no previous readable history gets an author-only search, without
guessing a keyword or spending a planning call. Later passes use the summary model
(initially Luna/medium) to choose a short optional query and purpose for the assigned
member. The planner sees their own bounded, dated excerpts, query progress and current
nickname. It favors natural wording such as watched/playing or evidenced titles;
generic category labels and exhausted keyword queries fall back to broad conversation.
The controller binds the member and chooses a channel with unread history before the harness
uses Discord's documented [Search Guild Messages endpoint](https://docs.discord.com/developers/resources/message#search-guild-messages),
with one fixed approved channel, author/type filters and a hard date/result limit.
One plan, one search (at most one short indexing retry), and one summary are allowed
per pass; no general tools, shell, web search or administrative actions are offered.
Planner usage appears separately as `exploration_plan` when a planning call is needed.

Searches retain a cursor per channel/member/term/depth. Short result pages do not
mean exhaustion; an empty fully indexed page completes that query. Checked message
IDs are retained across searches and restarts, so overlaps are not summarized or
saved again. Failed/incomplete indexing or inference never advances coverage.
Reports show the focus, purpose, range, duplicate count, new historical notes and
round/turn count. A successful empty search advances the turn and tries the member's
other approved channel on a later round; it is explicitly reported as checked, not
learned. Failed passes do not finish the turn. A fully exhausted member uses no
additional model/search call during that day's remaining turns. An exhausted broad
query becomes eligible for a fresh head check after 24 hours, retaining checked IDs
so old matches do not generate duplicate observations.

Small per-member notes retain exact source excerpts, author IDs, source dates and
harmless topic labels. These describe historical discussion, not present-day
preferences or inferred personality. At most eight source messages per member and
channel are retained, expiring 90 days after learning. They are supplied only for
the current speaker in the same FF channel, or through a scoped private owner
overview. They never replace the current channel summary or enter Lab/DM chat
context. Memory opt-out erases their notes, member metadata and checked IDs, clears
derived query terms, and invalidates an in-flight archive pass. Coverage metadata
contains no raw message bodies; selected source excerpts remain private local data.

The separate Fri runtime defines this task's planning and summarization prompts.
The owner can guide future exploration through versioned `learning_notes` previews
without changing Fri's conversational voice or any authority boundary.

### Reply checks

What Fri checks, the settings and the limits are in
[Fri's operations guide](https://github.com/HumanMint/fri/blob/main/docs/operations.md#reply-checks) and
[its limits](https://github.com/HumanMint/fri/blob/main/docs/limits.md#reply-checks).
Maintainers read the anonymized digest on the host without starting anything:

```bash
sudo /srv/gene/venv/bin/python -m gene.fri_reply_checks export /srv/gene/data/controller/gene.sqlite3 7
```

It prints exact totals by category, severity and space, and recurring themes (category, topic, fix)
ranked by severity-weighted count with the last day seen. Before rolling the controller back to a
release without reply checks, stop it and run `python -m gene.fri_reply_checks purge <database>`:
older releases can't erase findings, and purge also removes the `reply_check_*` settings and state so
Fri stops asking for checks.

## Conversational Gene controls

Fri can use `play`, `pause`, `resume`, `skip`, `stop`, `volume` (0–100), `queue`,
`now_playing`, `status`, and `version` when Gene reports them available. Ordinary
existing functions do not need owner development approval. Commands outside this
audited catalog, including Red administration, configuration, shell, and deployment,
are not exposed to the model. New Discord feature/fix requests retain both approval gates.

Use “fri play Sad Machine by Porter Robinson”, “fri pause”, or “what’s queued?”.
A clear request to play an unidentified song may use one public web lookup followed
by one play action. Examples and capability questions do not execute. Every action
must originate in a fresh, verified Discord message. Gene re-fetches public messages,
checks current membership and text-channel permissions, and invokes the existing Red
command pipeline as that member. Voice/DJ checks, roles, cooldowns, hooks and the
existing audio download/cache/playback path still apply. Queue/now-playing return a
bounded read of the same player after Red access checks, without opening reaction menus.

Public actions stay in their configured source channel. Verified member DMs use a
readable approved FF channel, preferring the existing workshop. Joining the appropriate
FF voice channel is still required by Red. Lab chat cannot control FF, and panel-modal
conversations do not execute commands. The model cannot select the server, member,
source, destination channel, or arbitrary Red command string.

The controller stores a short-lived command receipt, polls through the separate runtime
credential, and claims each Discord message at most once. Unclaimed requests expire in
30 seconds; execution must start within 45 seconds. Claims are never replayed after
restart or uncertain delivery. Fri waits at most two minutes for a receipt, then reports uncertainty. The runtime
lets Red finish under its own timeouts and cleanup, and claims no further command
until it finishes. This avoids cancelling a download while Red holds its queue lock.
Clearing or forgetting chat redacts the request and cancels pending work; an action
already executed cannot be undone. Receipts expire after 24 hours. Fri reports the
actual result, distinguishing rejection, votes, enqueueing and confirmed completion.

`gene-health.json` reports `controls_running`; `/controls/catalog` (Fri credential)
is fresh for 20 seconds after the last runtime poll. Deployment checks both readiness
and the offered command catalog.

### Selected-track preparation and Fri request previews

Gene's trusted runtime adapter prepares only the selected YouTube file before sending
Lavalink's play operation. This avoids its ten-second stuck detector expiring during a
cold download. The Mac remains the temporary download relay; decoding, cached files
and voice transmission remain on Hostinger. `/prepare` uses the existing authenticated
resolver, a 100-second client bound and a three-minute cache handoff pin. Stop, skip,
disconnect, pause and seek still apply while preparation is pending. A failed preparation
uses Red's existing track-error handling; it never sends a play operation. The adapter
dispatches a Lavalink track exception through red-lavalink, which parses its severity as
`ExceptionSeverity` (uppercase values only). Red's Audio cog then posts the message as a
"Track Error" embed in the command's channel and skips to the next queued track. Red and
Lavalink's installed package files remain unchanged.

A resolver refusal names its reason only as a fixed code in the `X-Gene-Refusal` header:
`too_long` (over 30 minutes), `too_large` (over 64 MiB) or `unsupported` (live or not an
ordinary public stream). Hostinger's resolver forwards only a known code from the Mac relay,
never the relay's text, and the runtime maps it to a fixed member line. Any other failure
shows the generic line. The three parts deploy separately: a feature release updates only
the runtime, so the specific reason needs the resolver image (`GENE_AUDIO_RESOLVER_SHA`) and
the Mac relay to run a release that includes it. Until then members see the generic line.

Set `GENE_AUDIO_PREPARE_URL=http://gene-audio:2334` and `GENE_AUDIO_PREPARE_TOKEN` in
`runtime.env`. The latter is the resolver service credential, never a Discord token.
The resolver must bind `0.0.0.0` inside its Docker network namespace; do not publish
port 2334 on the host. Keep its token and namespace isolated. Build the resolver image
from the same tested SHA and pin it with `GENE_AUDIO_RESOLVER_SHA` in `audio-release.env`.
`GENE_AUDIO_SHA` continues to pin the unchanged audio node. Roll back the resolver
image/environment alongside the bot runtime.

Set `GENE_COMMAND_CHANNEL_ID` in controller configuration to the approved bot commands
channel. Fri sends member-DM controls there, with member/channel access rechecked.
Public controls stay in their original channel. For verified DM commands, a normal
Red before-invoke hook updates an existing player's notification destination after
permission checks pass. The development workshop is never an implicit DM fallback.
Red registers additive before-invoke hooks. Register only this adapter's callback and
remove it with `remove_before_invoke_hook` on close. Never call Red's `_before_invoke`
dispatcher from a registered hook: that recursively schedules itself for every command
and can exhaust the container's memory. The offline command tests use the installed
Red dispatcher as well as its command/permission pipeline.

### Silent Gene failures

Gene publishes a bounded runtime heartbeat to `/runtime/health` using its runtime
credential every ten seconds, independently of the command runner. The controller
stores only the latest start time, release, guild connection and runner state, with a
controller timestamp. Fri can read it through the scoped `/controls/health` endpoint
even when Gene's command catalog has expired. Fresh heartbeats and polls do not prove
audible playback; stale polls can also mean a command is busy. A new runtime start
ends an interrupted command wait as uncertain without replaying it or changing a
previously confirmed receipt.

For a current failure report, Fri can choose `gene_diagnose`. Luna triages the report
and the member's readable receipts, then Sol at xhigh diagnoses when warranted.
Unconfirmed commands also take this path. It has no shell, logs, restart or deployment
access and must not invent an outage cause. A proposed repair survives the action
response as a real **Review request** preview when automatic verification is unavailable.
With the standing repair policy enabled, the harness can submit the checked report to
`/repairs`; an accepted receipt means verification was queued, not that a defect was
confirmed or fixed. Current same-member, same-conversation repair receipts are available
on follow-up diagnoses. Failed acknowledgements remain uncertain and never claim success.

Fri's request draft has a **Review request** button in the current chat, including DMs.
The full preview offers **Submit & allow coding** only to the verified owner; other
members submit for owner review. The request is stored before the separate hashed
intake decision, and exact-commit release approval remains mandatory. Buttons check
the original member, Fri-authored message, server scope and current DM membership.
Automatic error requests identify Fri as reporter and Gene as error source. Older
reports are displayed correctly without rewriting their approved request hash.

Recent Gene command receipts are retained for at most 24 hours and scoped to the
same member and conversation, with current channel access rechecked. They distinguish
an earlier enqueue from a later denied attempt; they never prove audible playback.
Erasure removes these receipts. A proposal based on an older release gets an
informational notice with its saved diff, without an active approval button.

## Verified automatic repairs

The owner has authorized `existing-features-v1` for repairs of existing Gene extension
behavior. This is a controller setting (`settings.repair_policy`), disabled by default
for new installations and enabled only by a maintainer. Discord messages and Fri voice
preferences cannot change it. Owner **Pause development** stops new claims and releases.
New features and changes to Fri's controller, dependencies, infrastructure, permissions
or deployment remain on the normal owner-approved path.

A current member report or a fresh error from Gene may queue a verification job. Luna
only triages; Sol/xhigh diagnoses. The authenticated harness checks the live source,
member/channel scope and erasure revision. The controller requires a fresh source and
binds the request hash to the current release and policy. Retrying the same Discord
event returns its existing job; distinct reports remain separate. At most three
automatic verification jobs may start in a rolling day;
excess reports retain the normal review path. Old requests are never retroactively approved.

The trusted worker then:

1. Runs the unchanged base suite without credentials or network.
2. Asks Sol/xhigh to create only one isolated regression test for an existing cog fault.
   Feature source remains unchanged. The test must actually fail on that base.
3. Runs a separate fresh Sol/xhigh verifier with a read-only checkout. It must confirm
   the existing contract and reachable defect from source, not just the request's claim.
4. Freezes the regression file hash. The usual coding worker can repair only existing
   cog function bodies. Imports, globals, signatures, commands, class structure,
   authorization helpers, new files and unrelated tests are protected. These structural
   checks supplement review; they do not prove arbitrary Python is safe.
5. Requires the frozen test, full suite and lint to pass in credential-free, networkless
   containers, then obtains a separate fresh Sol/xhigh review of the exact candidate SHA.
6. Sends the complete evidence to the controller. Only the controller can authorize that
   exact SHA under the standing policy. Revoked policy, an edited/erased request, a changed
   live base or evidence older than six hours routes the work back to owner review.

Review model invocations use the existing subscription and record usage for every attempt.
They receive no GitHub, Discord, controller or deployment credentials. They do not execute
candidate code; tests run separately. The wrapper publishes a reviewable branch; repair
branches are not automatically merged into main. See the [official OpenAI repair-loop
example](https://developers.openai.com/cookbook/examples/codex/build_iterative_repair_loops_with_codex)
for the structured independent-review pattern; the release authority here is local code.

Unreproduced faults and protected changes stop for owner intake review. A tested candidate
that fails independent review remains a proposal requiring explicit owner SHA approval.
Automatic jobs use policy attribution, never a fabricated owner click. Owner DMs show
verification, progress and outcome without requiring an approval click on eligible repairs.
The same stored notices and workshop panel provide delivery recovery.

The deployer rechecks the restricted commit and frozen test hash, backs up state, switches
only the cog release, and requires a fresh guild connection and functioning control loop.
An unhealthy release restores the previous code. Health alone does not prove audible music
or every Discord UI path; the failing-then-passing functional regression provides the
feature evidence. Problems that need live credentials, external-service changes or cannot
be reproduced safely are deliberately escalated rather than guessed at.

### Telling the reporter

How Fri's **Tell reporter** button works is in
[Fri's operations guide](https://github.com/HumanMint/fri/blob/main/docs/operations.md#when-gene-gets-fixed) and
[its limits](https://github.com/HumanMint/fri/blob/main/docs/limits.md#telling-the-reporter).

Older controllers lack the table and the `requester-notices` capability, and Fri then shows no
button. A downgrade leaves the table in place, unread. An older controller that finds an `invalidated` mark
refuses another claim for that job, as it does for an unconfirmed one.
