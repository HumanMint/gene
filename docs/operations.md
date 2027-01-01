# Operations

> **`v1.1.0` status:** production runs Fri's embedded controller. Fri uses
> `ops/fri-compose.yml` plus `ops/fri-embedded.yml`; Gene's Red container uses
> `ops/compose.yml` plus `ops/red-embedded.yml`, with
> `GENE_CONTROLLER_URL=http://embedded-controller:8787`. `gene-worker.service` and
> `gene-deployer.service` are masked.
> Audio, the download relay, the Red playback adapter, maintainer releases, recovery and
> privacy below are live. The image retention tool isn't installed on the live host yet; its section
> describes how it works once it is. The rest is the historical separate-controller runbook.

For a new installation, start with [setup](setup.md). Fri runs from
[its own repository](https://github.com/HumanMint/fri).

## Hosts and credentials

The trusted checkout and service files live under `/srv/gene` on the live host. Docker
containers run as UID 10001. The coding worker has its own user and service,
without root. It is part of
the control plane, never editable by its own jobs. Other applications
on the live host are separate and aren't managed by this project.

- `source/`: installed control plane; update deliberately as a maintainer.
- `secrets/{controller,runtime,fri,worker,deployer}.env`: separate service credentials.
- `data/controller/`: SQLite requests, approved context, audit, releases, usage.
- `data/red/`: Red settings, playlists, highlight IDs, runtime heartbeat.
- `releases/<full-sha>/cogs/`: immutable feature releases.
- `backups/<job-id>/`: controller snapshot and stopped Red state before a release.

Use the GitHub CLI for repository management. `gh auth status` verifies its OAuth
connection; `ssh -T git@github.com` verifies Git transport independently. Credentials
are never included in repository files, tool output, or Discord messages.

Compose command prefix on the live host:

```bash
sudo docker compose --project-name gene --env-file /srv/gene/release.env \
  -f /srv/gene/source/ops/compose.yml -f /srv/gene/source/ops/red-embedded.yml
```

Add `ps`, `up -d red`, `logs --tail 60 red`, or `stop red` as needed. Only `red` is started from it,
never `controller`: a bare `up -d` would start Gene's retired controller container. Logs can contain
request details or source-service errors; inspect privately and never paste secrets.
The controller listens only on host loopback port 8787 and its private Docker network.

## Audio on the live host; the relay as backup

The live host runs the pinned Red-compatible Lavalink `3.7.13+red.5` and the separate Gene
source plugin. Red remains an upstream package; its commands, player, queue, and
metadata cache are unchanged. Red's `audioset cache` manages metadata, not downloaded
music files ([upstream documentation](https://docs.discord.red/en/stable/cog_guides/audio.html#owner-only-audioset-commands)).
The downloaded-file cache below therefore belongs to the external audio service.

The resolver on the live host searches and downloads itself, without personal cookies. The
backup relay, on another connection, is asked only when that fails, for example when YouTube
wants the host to prove it isn't a bot. The Mac runs that relay. A song takes this way:

1. Red asks its private Lavalink node to play a YouTube ID.
2. The resolver checks `/srv/gene/data/audio/media` for a complete cached file.
3. On a miss it downloads the audio with yt-dlp, without transcoding, into a temporary folder,
   over IPv6 if that is [switched on](#songs-over-ipv6), and over IPv4 if IPv6 fails. Each has two ways:
   first the fast way, without a JavaScript runtime, which takes about 2 seconds but is refused for
   some songs; then with Deno, which takes longer because YouTube asks that way to wait. A file
   within the limits and as long as announced is moved into the cache atomically.
4. If all of that fails, the relay downloads the song and transfers the complete file over the private
   network, Tailscale. The resolver verifies the byte count and SHA-256 before it publishes the file.
   Partial or mismatched transfers cannot play.
5. The relay deletes its temporary transfer directory after a completed or interrupted send.
   Failed downloads are also removed; process-crash debris is removed when the relay restarts.
6. Lavalink reads the local cached file and sends Discord voice packets.

**Limits.** The whole answer counts from the arrival of the request, waiting for another download
included; the relay gets what the tries on the live host leave.

| | Tries on the live host | Whole answer |
| --- | --- | --- |
| Download | 30 s, of which the fast way at most 10 s | 90 s (Red gives up at 95 s) |
| Search or link lookup | 15 s | 55 s (the audio node gives up at 60 s) |

The tries over IPv6 and IPv4 share these limits: IPv4 gets the time that IPv6 leaves.
A try that reaches its limit is dropped: it ends by itself and its result is ignored.

**What a failure on the live host means.** After the fast way, only a refusal (the first two rows)
or a block (the 30-minute row) counts. Anything else, a missing audio stream included, goes on
to Deno without a pause.

| Failure | After IPv6, IPv4 is tried | Relay asked | Next song |
| --- | --- | --- | --- |
| Too long, too large, live or unsupported | no | no | no pause |
| Private, removed, members-only, terminated account or age-restricted | no | no, refused as `unsupported` | no pause |
| Not available, also "in your country" | no | yes | no pause |
| Bot check, captcha, rate limit, HTTP 429 or a blocked address | yes | if IPv4 fails too | that connection paused for 30 minutes |
| The resolver is busy | no | yes | no pause |
| Time limit, network fault, HTTP 403, the IPv6 proxy down or anything else | yes | if IPv4 fails too | that connection paused for 2 minutes |

IPv6 and IPv4 have separate pauses: a failure of one never pauses the other. That is also why
IPv4 isn't paused when it reaches the time limit after IPv6 used part of the time.
With IPv6 switched on, a try that only waited in line behind a dropped one is logged as `busy` and
pauses nothing either.

HTTP 429 also counts when yt-dlp only warns of it and then fails with other words. A pause never
gets shorter through a later failure. When the relay's machine doesn't answer the connection within
5 seconds, the request fails instead of keeping the next song waiting.

While both are paused, or IPv4 without IPv6 switched on, every request goes straight to the relay.
A restart of the resolver ends the pauses.

Some downloads need a JavaScript runtime. The resolver image holds a pinned Deno, and nothing is
fetched at run time. One run needs over 300 MB beside Python, so the resolver has a 640 MB
memory limit and runs one Deno download at a time. Lookups and the fast way run without Deno.

The resolver logs one line for each song it fetches, naming only the way: `Song fetched: fast`,
`deno` or `relay`, with ` IPv6` added for a song that came over IPv6: `Song fetched: fast IPv6`.
When every way fails, one line gives a fixed reason for each, for example
`Song failed: fast IPv6 blocked, fast blocked, relay status 502`. A search or link lookup starts with
`Search failed:` and names its way `lookup`. The reasons are `paused`, `blocked`, `timeout`, `busy`,
`unavailable` (YouTube's answer about the song) and `error`, for the relay also `unreachable` and
`status <number>`. A block or pause ends the tries over that connection, so the ways after it aren't
named. A refusal is an answer and logs nothing. No line holds titles, links, IDs or addresses.

The resolver image and its limits are deployed separately from a Gene release: pin the image in
`GENE_AUDIO_RESOLVER_SHA` and recreate only the resolver (`up -d --no-deps resolver`). The audio
node and Red keep running. To go back to relay-only, pin the previous resolver image the same way;
it asks the relay for everything. Without `GENE_RELAY_URL` there is no backup: the resolver only
tries the live host, without these limits and pauses.

#### Songs over IPv6

YouTube may block the live host over IPv4 but not over IPv6, and the audio containers have IPv4
only. The Compose service `ipv6` is a small proxy (`gene.audio_ipv6_proxy`) on the host's network
that takes the resolver's connections to YouTube over IPv6. It serves only `youtube.com`,
`googlevideo.com` and names below them on port 443, connects only to public IPv6 addresses, refuses
the host itself and logs nothing about connections. Both settings go in `audio-release.env`:

| Setting | Value |
| --- | --- |
| `GENE_SONG_PROXY_LISTEN` | `<IPv4 address>%<interface>`: the host's own address on the Docker network of the audio containers, and that network's interface. The proxy listens only there, on port 2336. |
| `GENE_SONG_PROXY` | `http://<the same IPv4 address>:2336`. Empty or missing: the resolver doesn't use IPv6. |

The service has the profile `ipv6`, so a plain `up -d` leaves it out. Start it with
`--profile ipv6 up -d --no-deps ipv6`, then recreate the resolver so that it reads its setting. A
host firewall must let the containers reach that port. The proxy needs the resolver image of a
release that includes it. The IPv6 tries need the backup relay to be configured.

To turn it off, empty `GENE_SONG_PROXY`, recreate the resolver (`up -d --no-deps resolver`), then
stop the proxy (`--profile ipv6 stop ipv6`). Songs then take IPv4 and the relay as before. If the
proxy is only stopped, songs still play: IPv6 fails at once and is paused for 2 minutes each time.

#### The relay on the Mac

Only the download relay runs on the Mac. It runs at background priority and is idle
between requests. Its server waits for socket events instead of running Uvicorn's normal
10 Hz housekeeping timer; termination signals still wake shutdown immediately. The relay
has no request-count limit, supervisor heartbeat, or periodically refreshed Date header.
Its independently pinned release is recorded in `.audio/relay-release.json`.
There is no Java audio process, continuous audio stream, or voice connection on the Mac. Existing
Cobalt agents, ports, and cookies remain independent.

### Cache policy

The live host's persistent cache survives audio and bot releases. A play refreshes the
track's seven-day lifetime. Hourly cleanup and request-time cleanup remove expired idle
tracks. At capacity, the least recently played unleased tracks are evicted first. Playback
leases persist across resolver restarts and are released by the source plugin; orphaned
leases expire after two hours. No unrelated files or Red metadata are managed here.

`GENE_AUDIO_CACHE_BYTES` is set at installation to 10% of then-free space on the cache
filesystem, not a preallocated reservation.
`GENE_AUDIO_RESERVE_BYTES=2147483648` preserves at least 2 GiB of free space. Admissions
include incomplete downloads and metadata; low space fails closed rather than filling
the disk. Per-track limits remain 64 MiB and 30 minutes. Downloads are serialized and
identical cache misses coalesce. Limits and the seven-day TTL are explicit in the private
`/srv/gene/secrets/audio-resolver.env` file.

Cached display metadata contains only the video ID, title, artist, duration, and canonical
YouTube link. A cached link plays without YouTube or the relay, and its lookup is answered while
another song downloads. Red may also answer previously cached metadata lookups itself.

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

Stage the backup relay using:

```sh
uv run --no-sync python scripts/install_download_relay.py --stage .audio/relay-stage
```

The ignored `.env.local` supplies `GENE_RELAY_TOKEN`, `GENE_RELAY_BIND` (Mac Tailscale IP),
`GENE_RELAY_PEER` (the live host's Tailscale IP), and optional `GENE_RELAY_PORT` (2335 by default).
Install a clean committed release with `--release-sha <full-sha>`. Its immutable source
and environment live in `.audio/relay-releases/<sha>`, served by
`local.dan.gene.download-relay`. The relay binds only the configured Tailscale address,
rejects other source IPs, requires its token, and disables forwarded-IP trust.

Before switching Red, test the candidate's complete download on the live host, the relay's answer
when that download fails, cache reuse with the relay unavailable, native decoding/seek, and sender timing. Back up the runtime/audio configuration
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
through the removed deployer is followed the same way (`store.rollback`). A feature deploy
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
flight (drained or holding coding without resuming, or mid-rollback), a running batch command, a Gene build
or deployment, a Docker build, a pending deployment receipt or another retention run skip the run
instead (exit 4): nothing changes and the next run tries again.

**The batch lock.** A run, plan or apply, takes `batch-release.sh`'s own lock, `/srv/gene/batch-release.lock`
(`flock` exclusive, non-blocking), and holds it from discovery through the last removal. If a batch
command holds it, the run skips. While retention holds it, a batch command that starts, recovery
included, stops at its lock check (`another batch-release command ... still is running`, exit 1,
logged `failed: exit 1`) before it reads or changes anything; `fuser -v` shows the holder, and the
command is repeated once retention finishes. So nothing a batch stages can name an image mid-removal.
To keep that wait short, a run gives the lock back within 10 minutes of taking it, measured on a
monotonic clock. Every command it starts, discovery and planning included, times out at the time left;
when that runs out it stops without saving a plan and skips (exit 4). A removal starts only with two
minutes left, so the rest wait for the next run (`deferred`). The service's 20-minute timeout bounds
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

**Schedule.** The timer starts the service daily at 07:10 America/Los_Angeles, clear of the daily backup, with up to
five minutes' delay and no catch-up (`Persistent=false`). A plan run takes `batch-release.lock` and writes the plan and
status files, so it is a production action too. Removal needs both `--apply` (the service
passes it) and `"apply_enabled": true` in the policy. Without the policy flag every run only plans,
so a newly installed or repaired tool removes nothing until a maintainer has reviewed its plan.

**Health.** Each run updates `image-retention-status.json`: the last run (mode,
outcome `ok`, `skipped` or `failed`, detail), the last success with its exact plan and removals, and
the failures since. `gene_image_retention.py --status` is read-only (no lock, no writes, no
container). It combines that record with the timer's and service's
systemd state and reports `status`: `ok`, `failing` (the last service run failed, or a run failed since the last success: a skip clears nothing),
`disabled` (the timer is not enabled and active), `never-run`, `stale` (no success for 50 hours, two
missed runs) or `unknown`, with `healthy`, `reasons` and `last_success_at`. It exits 0 only when
healthy. An enabled timer whose service keeps failing reads as failing, not healthy.

**Production-action log.** Every run, skipped, failed or successful, appends one line to
`/srv/gene/production-actions.jsonl` beside `batch-release.sh`'s: local time and
zone, actor, trigger, `image-retention plan|apply`, reason, live Gene/Fri SHAs (unchanged by this
tool), duration, outcome, the maintenance release, and the exact planned and removed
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

**Install or update.** Install the reviewed script in an immutable directory
`/srv/gene/maintenance/releases/<maintenance-sha>/gene_image_retention.py` and point `current` to it;
record the maintenance SHA separately from the running bot SHA. Install the two unit files, then
check them: `systemd-analyze verify` and `systemd-analyze calendar '*-*-* 07:10 America/Los_Angeles'`
(a zone in `OnCalendar` needs systemd 235 or later), then `systemctl daemon-reload`. Run a plan:

```sh
sudo python3 /srv/gene/maintenance/current/gene_image_retention.py
```

It takes `batch-release.lock` for its run, writes `image-retention-plan.json` and
`image-retention-status.json`, and appends one action-log line. It reads Docker metadata, the
controller DB read-only and the staging records; it starts no container and removes nothing.
Review the plan; only then set `"apply_enabled": true` in the policy, and log it.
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
runtime keep their existing names and UID 10001. CI checks the installed runtime and worker image
and compares actual image layers after a source-only rebuild. A dependency or base-image change
can still add a large layer set: check filesystem headroom before staging, then check retention
health after cleanup. These cache changes do not authorize deletion of existing unclassified images.

### Maintainer releases

Releases follow [the batch-release guide](../ops/maintainer/batch-release.md).

### The coding worker

The worker's service has been running since 2026-12-31, with coding off: it takes no work until the owner turns
coding on. It needs its own user and service and three sign-ins of its own: a Claude
plan token, a GitHub App for this repository, and a key for Fri's controller. It always uses Claude
Opus 5.6 at high effort; the coding model saved in Fri's settings has no effect on it. There is no API key
route and no other provider: when the plan's limit is used up, the job goes back to the queue. Without a
worker nothing is coded, and Fri says so.

`ops/gene-worker.service` belongs to the earlier worker and stays masked. Don't start it: the current program
stops at once without its settings. Keep the rollback-managed `worker.env` byte-for-byte intact; the
release script still reads its image pin.

Fri's models, failover and usage are in
[Fri's operations guide](https://github.com/HumanMint/fri/blob/main/docs/operations.md).

### Connect Fri

Install Fri from [its own guide](https://github.com/HumanMint/fri/blob/main/docs/operations.md#new-installations).

### Discord requests: approve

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
the owner reviews the complete stored request and taps **Build it**. The controller
binds that decision to a hash of the request and its source; changed requests and stale
buttons fail closed. Existing queued requests without intake approval are held during
migration. Intake approval never authorizes a live release.

Fri sends the configured owner a DM with an untrusted-text preview and the full request
as a text attachment. Once a tested proposal is ready, a new DM with the code link and
complete SHA for release approval replaces that one; so does every outcome, while progress
edits the last DM. Notifications use persisted message IDs,
short delivery leases, and ten-minute retries when DMs are unavailable. The configured workshop's
**Requests** panel remains a fallback. Delivery never grants approval. Only owner clicks
on Fri-authored review components can approve work from DMs. Verified members can have
bounded support conversations there, but other users' clicks, forged references, and stale
approvals remain rejected.

Without a coding worker, a maintainer builds an allowed request. With one, it becomes a pull request, as
[below](#fixes-and-features-by-the-coding-worker). Fri then asks about that pull request's full
40-character SHA; approving another SHA, or approving as a member, fails.

What the owner approved goes live only in a maintainer release. Fri's own yes to a repair goes to
[the installer](#fris-own-fixes-the-installer).

**Turn coding off** in Fri’s owner settings stops new work; a running job is allowed to finish. The release
script waits while a `deploy-result.json` exists; one can only be left from the removed deployer. Inspect it
privately instead of deleting it. Never manually mark an unknown runtime healthy.

A deployment that stopped Red and then failed without any release proving healthy, its
restore included, was reported with `runtime_unknown`. Only the removed deployer sent that, but the
controller still keeps what it recorded. It keeps `active_sha` as the
last release a health check proved and records the runtime as unknown: `/status` shows
`runtime_unknown` (the job, the release it tried, the one it tried to restore and since
when). Until it's cleared, the reporter reply for a shipped repair refuses. Once a maintainer has
the release `active_sha` names running with a fresh healthy heartbeat, they clear it on the host,
which writes an audit row:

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
release it recorded.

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

Fri can use `play`, `pause`, `resume`, `skip`, `stop`, `volume` (1–100), `queue`,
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
cold download. The resolver downloads on the live host first and asks the relay when that fails
([limits and pauses](#audio-on-the-live-host-the-relay-as-backup)). `/prepare` uses the existing
authenticated resolver, which answers within 90 seconds, a 100-second client bound and a
three-minute cache handoff pin. Stop, skip,
disconnect, pause and seek still apply while preparation is pending. A failed preparation
uses Red's existing track-error handling; it never sends a play operation. The adapter
dispatches a Lavalink track exception through red-lavalink, which parses its severity as
`ExceptionSeverity` (uppercase values only). Red's Audio cog then posts the message as a
"Track Error" embed in the command's channel and skips to the next queued track. Red and
Lavalink's installed package files remain unchanged.

A resolver refusal names its reason only as a fixed code in the `X-Gene-Refusal` header:
`too_long` (over 30 minutes), `too_large` (over 64 MiB) or `unsupported` (live, private, removed,
members-only, age-restricted or not an ordinary public stream). The live host's resolver forwards only
a known code from the Mac relay, never YouTube's or the relay's text, and the runtime maps it to a
fixed member line. Any other failure shows the generic line. The three parts deploy separately: a feature release updates only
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
and the member's readable receipts, then Sol at high diagnoses when warranted.
Unconfirmed commands also take this path. It has no shell, logs, restart or deployment
access and must not invent an outage cause. A proposed repair survives the action
response as a real **Review request** preview when automatic verification is unavailable.
While a coding worker is set up and the coding switch is on, the harness can submit Fri's own neutral
assessment to `/repairs`; an accepted receipt means an attempt was queued, not that a defect was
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
Erasure removes these receipts.

## Fixes and features by the coding worker

Once a worker is set up, an attempt at a fault in an existing feature (`existing-features-v1`) may start by
itself while the coding switch is on, two a day at most. Everything else, and a "fault" that turns out to be a new
feature, starts only after the owner's tap. Discord messages and Fri's voice preferences can't change either.

A member's current report or a fresh Gene error may queue an attempt after Fri's diagnosis. The controller
requires a fresh Discord message and checks member, channel scope and erasure revision; the same event sent
again returns its existing job. The worker gets Fri's own assessment, not the member's message. Fri is told to
leave out names and quotes; an assessment with a mention, ID or Discord link goes to the owner, and so does a
report nobody took within six hours.

A repair starts from the live version, so its pull request is one commit on top of it and carries no unreleased
work. While the files in `.github/workflows` differ between the live version and `main`, it starts from `main`,
like every feature: GitHub may refuse the App's push otherwise. If the live version can't be fetched, or `main`
has other packages, the worker takes no job and looks again after ten minutes.

For an attempt that started by itself, the worker first:

1. Runs the unchanged feature tests and lint.
2. Asks an agent for one new regression test and nothing else. The test must fail on the unchanged code.
3. Has a separate fresh agent with a read-only checkout confirm, from the source, that an existing feature is
   really broken.
4. Freezes the test. The coding agent should then change only the bodies of existing functions in `cogs/`,
   `src/gene/runtime_controls.py` and `src/gene/runtime_audio.py`. Imports, globals, signatures, commands, class
   structure, authorization helpers, new files and other tests are protected. Since 2026-12-31 a change that
   goes further is held to a wider rule (`src/gene/larger_repair.py`) instead of being thrown away at once: in
   the same files, up to 150 changed lines, it may add helper functions, constants, parameters and imports of
   harmless standard modules or the two runtime files, and statements in `ControlRunner.execute` after the line that runs the command.
   Everything else at the top of a file or class stays as it is and in order: imports, constants, classes,
   decorators, protected functions, and the name and parameters of a decorated function, such as a command or
   listener. Whatever is added needs a name the file does not use yet, so no addition takes an existing name. A new
   method may not start with an underscore, because the framework may call it. Between the `/start` line and the
   command, `execute` only takes `SOME_NAME.set(None)`, which resets a context variable it does not use yet. The
   value of a new constant may call nothing but `contextvars.ContextVar` and look nothing up with `[...]`, so a
   new `re.compile(...)` at the top of a file is refused. The repair may not set or delete attributes in more
   places than before, not even on `self`, so it cannot store new state there. Nor may it run commands, open
   files or connections, or read the environment in more places than before. The rule counts such uses, so it
   can miss one that is swapped for another of the same kind, or an unusual library helper that changes existing
   code from outside; the known ones are refused. Nor can it see a permission check that stays in
   the code without really being used, so the reviewing agent is asked about that each time. The owner decides
   after it. All other checks are the same. The finished repair is marked `owner_only`: only the owner can say
   yes, and the installer refuses it. These structural checks supplement review; they do not prove arbitrary
   Python is safe.

Then, for every job:

5. The change gets two tries. It must pass the scope check, the feature tests and lint, and a separate fresh
   agent's review of the exact commit. After a second refusal it is thrown away.
6. The worker opens a pull request from `codex/request-<id>` and waits for the hosted checks, which run the full
   suite. A repair of the live version needs them green twice: for its branch, which is what goes live, and for the
   pull request, which is the repair merged with `main`. If they fail, the pull request is closed.
7. Since 2026-12-31 a proven repair of an existing feature may go live after Fri's own yes to the exact commit,
   through the installer. Features, larger repairs and everything Fri is unsure of need the owner's yes: Fri asks
   about the exact commit. After a yes the pull request names that commit as approved, for the
   normal merge and a maintainer release. After a no it is closed. If the pull request or `main` changed so that
   it no longer fits, the owner hears that instead.

Each run of a job has 25 minutes. Tests and lint run in containers without network or credentials. The agents
have no shell, no web access and no GitHub, Discord or controller credentials, and never run the code they write.
The pull request's text is a fixed template. What an agent wrote about a job goes to the owner, to the member who
asked and, unless it points at a person or a message, to later checks that look for the same fault. It never goes
to GitHub.

The owner hears why a job ended without a change, for example not a bug, already reported, a new feature, tests
that still failed, or work for a maintainer. Faults in protected code and changes to dependencies, infrastructure,
permissions or deployment always are a maintainer's work.

The worker releases nothing. What the owner approved goes live in a maintainer release. Health
alone does not prove audible music or every Discord UI path; the failing-then-passing functional
regression provides the feature evidence. Problems that need live credentials, external-service
changes or cannot be reproduced safely are deliberately escalated rather than guessed at.

### Fri's own fixes: the installer

Since 2026-12-31 a proven repair of an existing feature may go live after Fri's own yes to the exact commit,
through the installer. Features, larger repairs and everything Fri is unsure of need the owner's yes.

The installer is `ops/maintainer/fix_installer.py`, started every five minutes by a root timer. It checks the yes,
the evidence, the pull request, its hosted checks and the scope rules again by itself, runs the new test against the
live version and the fixed one, and then uses the release script. It switches only while no song plays, away from the
daily backup, with no other release open, and twice in 24 hours at most. For ten minutes after the switch it watches
Gene. If Gene restarts, stays unhealthy or logs an error in a changed file, it puts the old version back and turns
coding off; Fri tells the owner. It never merges: the coding worker's pull request is still merged as usual, and the
next release has to contain the live fix, or `baseline` refuses it.

**Install it**, as root, from a reviewed release that is already live:

```sh
cd /srv/gene/source
install -d -m 0700 /opt/gene-installer /opt/gene-installer/gene
install -m 0600 ops/maintainer/fix_installer.py ops/maintainer/batch-release.sh /opt/gene-installer/
install -m 0600 src/gene/{__init__,policy,privacy,repair_policy,reviews}.py /opt/gene-installer/gene/
install -m 0644 ops/maintainer/fix-installer.service ops/maintainer/fix-installer.timer /etc/systemd/system/
systemctl daemon-reload
```

Write its settings file (below), then `systemctl enable --now fix-installer.timer`. From its first run on, Fri
decides about a finished repair before the owner is asked. It uses only these copies, so no fix can change what
checks it, and no release updates them: repeat the steps after a release that changes one of these files. First run
`systemctl stop fix-installer.timer` and wait until `systemctl is-active fix-installer.service` says `inactive`, so no
run starts with half of the new files; afterwards `systemctl start fix-installer.timer`.

**Settings:** `/opt/gene-installer/settings.json`, root only (0600). `backup_units` must name the services of the
host's backup, for example `{"backup_units": ["my-backup.service"]}`: with none, or one that systemd doesn't know,
nothing is switched. The others have defaults, at the top of the program: `closed_hours` (04:00 to 05:30
America/Los_Angeles), `free_gb` (20), and in seconds `foreign_batch`, `watch`, `sample` and `rollback_again`.

**Stop it:** turn coding off in Fri's owner settings; then nothing new is switched, and a fix that is under way still
comes to its end. To take it out of service, run `systemctl disable --now fix-installer.timer` too. After fifteen
minutes Fri asks the owner about every repair again. Don't stop `fix-installer.service` while it runs: Gene may be
half switched. If that happened, or the host went down, start the service again; it first finishes or takes back what
it had begun.

**What it logs:** one line per decision, in `journalctl -u fix-installer.service`: the job, what it did or why it
waits. It never logs member content. The release script's action log has its phases with the trigger `fri-fix`, and
the folder `staging/batch-<fix>-<fri>-<number>` keeps the journal. Its own record is in `/var/lib/gene-installer`.

**Undo a fix that stayed live**, as long as no later release followed it:

1. Turn coding off, so nothing starts in between. Run `systemctl stop fix-installer.timer` and wait until
   `systemctl is-active fix-installer.service` says `inactive`.
2. Take the full commits and the number from the folder's name. Run
   `BATCH_ATTEMPT=<number> bash /opt/gene-installer/batch-release.sh rollback-gene <fix> <fri>`, then the same with
   `resume-old`.
3. Close the fix's pull request, or revert it on `main` if it is already merged. Otherwise the fix comes back with
   the next release. Fri still calls the fix live; tell the owner that it isn't.
4. Run `systemctl start fix-installer.timer`.

After a later release, undo it like any other change, with a new release.

`.github/workflows/fix-copy.yml` tries all this on throwaway machines with the real release script and images, and
made-up data (`ops/maintainer/test/copy`).

### Telling the reporter

How Fri's **Tell reporter** button works is in
[Fri's operations guide](https://github.com/HumanMint/fri/blob/main/docs/operations.md#when-gene-gets-fixed) and
[its limits](https://github.com/HumanMint/fri/blob/main/docs/limits.md#telling-the-reporter).

Older controllers lack the table and the `requester-notices` capability, and Fri then shows no
button. A downgrade leaves the table in place, unread. An older controller that finds an `invalidated` mark
refuses another claim for that job, as it does for an unconfirmed one.
