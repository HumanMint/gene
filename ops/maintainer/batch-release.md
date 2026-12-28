# Maintainer release

> **The host.** The controller runs inside Fri, as [setup](../../docs/setup.md) installs it: `w5-owner.json` exists,
> and `gene-worker.service` and `gene-deployer.service` are masked and inactive. `baseline` refuses any other host, one
> with Gene's own controller included. The script never starts either service or `gene-controller-1`.
> - Gene releases recreate only Red (with `ops/red-embedded.yml`); Fri releases recreate Fri with `ops/fri-embedded.yml`,
>   which reads the private `/srv/fri/embedded.env`. `src/gene/fri_release.py` holds the helpers for Fri's files.
> - `w5-owner.json` names the batch that last switched the pair: `{"topology": "embedded", "stage": <stage>}`, with
>   `intent:embedded_claim` in that batch's journal. While another batch's claim is unfinished, every phase refuses. The
>   batch that holds it accepts only `fri`, `evals`, `accept-evals`, `verify-off`, `resume`, `rollback-gene`,
>   `rollback-fri`, `resume-old`, `free-hold` and `status`, before anything touches Docker, and `verify-off` and `resume` follow the
>   latest eval decision.
> - Image retention checks the owner file and the chain of releases before it plans any removal.

`batch-release.sh` installs a reviewed Gene main (control plane plus cogs) and then a reviewed Fri main on the host, one phase at a time. It is the daily release's tool. Run it as root:

```sh
batch-release.sh <phase> <full gene sha G> <full fri sha F>
```

It upgrades from whatever is live. Before `baseline` that is read from `release.env` (Gene) and `/srv/fri/release.env` (Fri). `baseline` checks the live pair is healthy and consistent and records it in the manifest, and every later phase uses that record. When G is already live, the release changes only Fri; when F is already live, only Gene. Both live is refused. The modes:
- **Gene and Fri.** Every phase as described below.
- **Fri only** (G live). Only `fri.tar` is uploaded. `stage` builds only the Fri image and checks its controller contract. `rehearse` opens a copy of the live DB with both Fri versions (see the phase table). `gene` re-runs the fence and checks the old Gene, nothing more. `fri` first backs up Fri's pins and record. Red, the controller and the cogs are never touched. Roll back with `rollback-fri`, never `rollback-gene`.
- **Gene only** (F live). Only `gene.tar` is uploaded. `fri` probes the live Fri against the new Gene and doesn't restart it.

Only one batch command runs at a time on the host: each takes `/srv/gene/batch-release.lock` (except `status`), and every command it starts inherits the lock. So if a batch shell is killed, anything it left running keeps the lock until it ends, and a rollback refuses rather than racing it. `fuser -v /srv/gene/batch-release.lock` shows the holder.

It never prints secrets: env files are passed to Docker, copied or compared, never echoed. Fri runs in its separate Compose project.

## Maintenance window
Owner policy, 2026-10-27, widened 2026-10-28: production changes start only in [03:30, 07:30) America/Los_Angeles, following daylight saving, with no daily limit since 2026-12-25: releases may follow one another once the one before is resumed or rolled back and healthy. The script checks before anything else, so a refused command takes no lock, creates no staging dir and writes nothing but its log line. It exits 4 and names the batch's safe path.
- **Inside the window only:** `baseline`, `stage`, `rehearse`, `drain`, `gene`, `fri`, `evals`, `cleanup`.
- **At any hour:**
  - `rollback-gene`, `rollback-fri`, `resume-old` and `free-hold`. `resume-old` also closes a batch whose `drain` held coding but stopped before `drained`.
  - `status`, once this batch has begun to hold coding, and `verify-off`, once the last `evals` run passed (`evaluated`). Each starts a throwaway read-only DB container. `verify-off` records `verified_off`.
  - `accept-evals`, once `evals` has run. With `EVALS_ACCEPTED='<why>'` it records the eval rule's decision to keep a release whose suites had failures.
  - `resume`, once the last `evals` run passed (`evaluated`, from a clean run or `accept-evals`) and `verify-off` passed after it (`verified_off`). Each `evals` run starts over (`evals_started`), so a failed rerun cancels an earlier pass.
- **A batch that has resumed the old release** doesn't go forward again.
- **Waits that cross 07:30:** the script checks again before each switch, image build, and every container `stage` and `rehearse` start (checks and DB copies), before each eval suite, and after the drain's wait.
  - Before `drained` or a switch, a closed window means `drain`, `gene` and `fri` switch nothing and take the safe path themselves: `resume-old`, or `rollback-gene` then `resume-old` once Gene switched.
  - A closed window stops `evals` before its next suite. The release is rolled back and the old one resumed.
  - A closed window stops `stage` or `rehearse` before its next build or container. Production is untouched, so the phase is repeated in a later window: `stage` removes the trees an interrupted stage left (never after `staged`), and `rehearse` never leaves its DB copies. Until `staged`, the manifest's new image records are provisional: one a cut-off stage rebuilt after recording it doesn't stop the retry, which builds, records and checks every new image again. The old images, and the new ones from `staged` on, must still match their records exactly.

  Each of these then exits 1.
- **Unknown clock or zone** counts as closed for forward phases: a clock before 2026-10-27, an unreadable clock, or no zone database. Recovery never reads the clock to decide, and its health probes time out on bash's `SECONDS`, so a failing `date` can't stop a rollback.
- **Exception:** `MAINTENANCE_EXCEPTION='<who, when, why>'` lets a refused phase run outside the window. Set it only on the owner's explicit words for that change. The log records it.
- **Action log:** `/srv/gene/production-actions.jsonl` (root, 0600). Each command appends one line, except `status`: local time and zone, `local_date`, actor (`SUDO_USER`), trigger (`BATCH_TRIGGER`, default `maintainer`), action, reason, staging dir, live Gene/Fri SHAs before and after, duration, the `gene`/`fri` restart time, outcome (`ok`, `failed: exit N` or `refused: …`), exception, and a `note` that the worker and deployer stay masked. It holds no secrets or member content. Past 1 MiB it keeps its newest half.

The controller's `/deploy/claim`, which nothing calls since the deployer was removed, still hands out approved feature and repair jobs only in [03:30, 07:20). `src/gene/maintenance.py` holds the window for it. This script and `scripts/gene_image_retention.py` run without that package, so each keeps its own copy (`WINDOW_OPENS`, `WINDOW_CLOSES`); `tests/test_maintenance.py` keeps every copy, and every window these docs name, equal to it.

## Before running
Run `baseline` only once the batch before has resumed, or resumed the old release, and its `cleanup` has run. The script itself refuses a new batch from the claim of a switch or rollback until that resume, and a new batch's `drain` while another one holds coding. The rest is up to you:
- **The batch before drained but hasn't switched:** run `resume-old` on it first. It still holds coding, so the next batch's `drain` refuses and names it. A rollback of the live release takes the hold over instead, and `resume-old` still closes the batch it was taken from. If one of that batch's phases is still running and waiting, it has the batch lock: the rollback can't start until that one process is stopped, by its own process ID. If its `resume-old` refuses for good, see `free-hold` below.
- **A batch prepared before another one shipped:** don't drain it. Start again with a new batch. For the same G and F, set `BATCH_ATTEMPT` (see below). The abandoned batch can't be closed, because `resume-old` refuses one that never drained, and its images stay until its staging folder is removed. Removing a staging folder on the server is a live change that needs its own yes.
- **`cleanup` comes before the next `stage`,** since it removes a host environment that a later batch has staged but not switched to.

1. Fetch both repos. Confirm G and F are the reviewed mains, and that CI is green on both.
2. Read F's `docs/integration-pair.json` and get `verified_controller_commit`. It must be an ancestor of G.
3. Run `baseline`, which creates `/srv/gene/staging/batch-$G-$F/` (root, 0700). Upload the inputs there, for each half that changes:
   - `git archive --format=tar` of the commit, as `gene.tar` or `fri.tar`
   - `sha256sum gene.tar > gene.tar.sha256`, and the same for `fri.tar`
4. Upload the script itself to a root-owned path.
5. Before `stage`, check that the live host has at least 20 GB free (`df -h`). The script checks the room it needs itself, but on a shared host it can't see what else is building.

Retrying the same G and F after a rollback is a new batch, which can run in the same window. It needs a fresh staging dir and result file: set `BATCH_ATTEMPT=2` (any number) on every phase, and, when the failed attempt changed Gene, move its `releases/$G` aside first. A Fri-only attempt never created `releases/$G`: that tree is the running Gene's cogs, so leave it in place. The retry stages in `batch-$G-$F-2` and writes `maintainer-$G-$F-2-result.json`.

If Gene deployed a member's request since the last maintainer release, `release.env` names that request's SHA while the runtime image and worker pin still carry the maintainer release, and `baseline` refuses (`runtime_label`, `worker_pin`). Make sure the request is in G, then reconcile by hand.

## Phases
| Phase | Member impact | What it does |
|---|---|---|
| `baseline` | none | Requires the tools it uses, a controller DB whose directory and journal files share its owner, and a healthy live pair at OLD_G / OLD_F: settings, pins, images, labels, a source tree that is unmarked or marked with the old release, fresh heartbeats with a presence, controls, connections. Records it, plus the exact running image IDs, in `baseline.json` and `manifest.json`. |
| `stage` | none | Walks a probe directory through staging, `releases/`, the source tree's parent and the backups dir by plain `rename(2)`, and refuses if any hop fails. A matching device number isn't enough, since a bind mount shares one and still refuses renames. It also reads the kernel's mount table and refuses a mount point at or under the source tree or either staged tree, since a bind mount there looks like a plain directory. Every tree move in the switch and its rollback is then a single rename that fails rather than copying. Disk admission on every filesystem it will write: Docker (the unpacked size of each old image it replaces), staging, both backup dirs, `releases/` and the source tree. Checks the archive hashes and extracts into fresh dirs. A changed `uv.lock` or install-relevant project dependencies, extras, version, scripts or dev group builds a new host venv before downtime (see below). Unsupported Python, build-system, packaging or uv configuration changes still refuse; malformed TOML and ops diffs refuse too (`ALLOW_OPS_DIFF=1` after review). Metadata changes alone reuse the existing venv byte for byte. Prepares the immutable cog tree and records its hash. Builds the labelled images and records their IDs. Runs isolated import checks, a check that Fri accepts the contract of the controller it carries, and a test of the audio player snapshot. |
| `rehearse` | none | Opens a copy of the live DB with the Fri that will be live, then with the one a rollback returns to, Gene-only releases included. Through the outside listener each must answer every call Red makes (`/status`, `/runtime/health`, `/runtime/controls/…`, `/privacy/erase`) and hide the worker and deploy routes, or the release stops here. |
| `drain` | coding waits | The fence: hold coding under this batch's name (audited), wait for building/deploying work and `deploy-result.json` to clear, make sure gene-worker and gene-deployer are stopped, recheck. It refuses, journaling and holding nothing, while another batch holds coding (it names that batch) or once the old pair is no longer live and healthy; `gene` and `fri` check the same before they fence. |
| `gene` | Red ~1 min | Re-runs the fence, verifies the old pair and the cog, rename and disk checks (a size it can't measure stops it, or once the attempt is journaled rolls back), then waits until the audio node reports zero players. Players left idle in voice are a stop: ask the owner. It verifies the old pair again and writes a complete backup into a unique dir: a DB copy, Red's data, and the four pin files with their modes kept. Only then does it journal the attempt. It renames the cogs into place, takes a fresh player snapshot, stops Red, swaps the source, and pins `release.env` and the worker image. It starts Red, probes health against the baseline guild and presence, then records `active_sha` / `previous_sha` plus an audit row in one guarded transaction. Any failure after the attempt is journaled runs `rollback-gene`. |
| `fri` | Fri ~1 min | Recreates Fri at F, probes it and records it. A Fri-only release backs up Fri's pins and record first; otherwise the `gene` phase already did. If it fails, `status` shows the state, and `rollback-gene` (`rollback-fri` for a Fri-only release) puts the old Fri back from any partial state. The workers stay stopped. |
| `evals` | none | Live `requests`, `sass` and `controls` suites inside `fri-runtime-1`, then Fri's heartbeat stages (failing ones by exception class) and its rejected usage receipt count. Exits nonzero if any suite failed, after reporting all of them. Never rolls back by itself: that is a call to make with the owner. |
| `verify-off` | none | Reply checks are off and have no runs. |
| `resume` | none | Full consistency check: images, pins, source, records, settings, health and idle. Then it checks that both development units are still masked and inactive, writes `/srv/gene/maintainer-G-F-result.json` (`maintainer-G-F-N-result.json` with `BATCH_ATTEMPT=N`) and frees coding. Safe to repeat after a crash: the result file is written in full to a temporary of its own and then linked into place, and a repeat accepts its own result. A repeat after it finished checks the new release and the masked units again before it says so, and frees coding again if a rollback refused after its fence. |
| `cleanup` | none | Removes the staged sources and tars. Removes `gene-runtime`, `gene-worker` and `fri-runtime` images tagged with a release SHA nothing recent needs, never forced, so one a container uses stays (`KEEP_IMAGES=1` skips this). It keeps this release's old and new images, the images the live `release.env` files and worker pin name (whichever release set them, so repeating an older release's cleanup is safe), and the old and new images in the manifests of the `KEEP_RELEASES` (default 2) most recent Gene rollback levels among resumed, non-reverted batches. The live Gene-changing batch counts as level one; Fri-only batches above a kept level are also kept and do not consume a slot. Keep `KEEP_RELEASES` at least 2 to preserve the retention timer's two complete rollback levels. Reverted attempts do not consume these levels, even when they resumed before rolling back. It also keeps every image of a release that isn't back in service yet (staged, drained, switching or mid-rollback), however old. An older release's rollback refuses at its image check once its images are gone. Rebuilding the same commit leaves the image it replaced untagged, and `cleanup` doesn't remove that one: the live host's Docker is shared, so no phase prunes. Keeps the journal, manifest, baseline, evals and backups, and reports how many backups each backups dir holds: they hold member data, so removing them is the owner's call. |
| `rollback-gene` | yes | Not for a Fri-only release. Reconciles from actual state, so it is safe to repeat at any point. It first checks that every live piece is from the recorded old or new release, and refuses without changing anything otherwise. Then it fences, takes Fri's release lock (`/srv/fri/release.lock`) for the rest of the run, and checks again, since something may have changed while the fence waited. A Gene or Fri changed by hand then stops it with development fenced, for the operator to reconcile. Then: put the old Fri back, stop Red, restore pins and source, start the exact old image, probe Gene, reverse the settings (a no-op if already old), probe Fri, verify. It never restores a DB snapshot; that stays an operator decision. Once it has started, `gene`, `fri` and `resume` refuse: a rollback that was interrupted is finished by repeating it, then `resume-old`. |
| `rollback-fri` | Fri ~1 min | Fri-only releases. Reconciles from actual state, so it is safe to repeat, through the backup of Fri's pins and record the `fri` phase took before its first attempt (a retry never retakes it). It refuses without changes unless live Fri is from the recorded old or new release and Gene is still exactly G (settings, `release.env`, worker pin, source and images: after any other change the old pair no longer exists, so reconcile by hand). It fences, takes Fri's release lock and checks both again, and stops with Fri untouched if either moved during the fence. Then it puts the old Fri back as `rollback-gene` does, probes it and verifies the old pair. After a `fri` phase that failed and recovered by itself, `resume-old` alone is enough: it verifies the old pair first. |
| `resume-old` | none | Closes the batch at the old release: after a rollback, or after a batch that stopped once it had held coding and before it switched anything. It checks that both development units are masked and inactive, and frees coding. The old pair must verify, except for a batch that switched nothing and either never drained or lost its hold to a rollback: that one can also be closed once its old pair is gone. |
| `free-hold` | none | The last resort after `resume-old`, for a hold whose batch can't be closed any more: its `resume-old` refuses for good, or its staging folder is gone. See [Hold](#how-it-touches-state). It refuses unless `release_hold` is exactly this batch's name, both development units are masked and inactive, and the live pair passes `baseline`'s health check; with a manifest that pair must be the batch's old one. It also refuses while `resume-old` would still pass. Then it empties the hold and, if the batch has a journal, closes the batch (`resumed_old`). It starts, stops and switches nothing. |
| `status` | none | Read-only state plus the journal. |

## How it touches state
- **Controller DB.** Every read and write runs as the DB's owner in a throwaway container of the old runtime image, with only the data dir mounted. So no root SQLite client leaves journal files the controller can't open, and holding coding, recording and checking work while the controller is down. SQLite normally hands new journal files to the DB owner anyway, but every DB access first gives back any it didn't. The diagnostics go to stderr, so captured output stays clean. The read-only `baseline` and `status` only report them. Every state read that decides something, such as who holds coding, has to succeed.
- **Hold.** While a batch works, the controller's `release_hold` setting carries its name (its staging folder's), and coding waits. The journal line `intent:pause` comes first, then the hold, in one transaction. The forward phases check that the batch's old pair is live before they hold, and refuse another batch's hold; `rollback-gene` and `rollback-fri` take it over while a Gene or Fri their batch installed is still live, and the log and the audit row name both batches. `resume` and `resume-old` mark the batch closed and then empty it, only where it is still their own batch's; if either is killed in between, a repeat empties it. Each change adds an audit row that names the batch (`coding_held`, `coding_freed`). The owner's own switch for coding, `paused`, is never changed and decides nothing here: `status` only shows it. A Fri that doesn't know `release_hold` ignores it.
- **A hold that is stuck.** Read its name first: a person runs `status` and looks at `release_hold` (outside the window `status` runs only for a batch that has begun to hold coding). Then run `resume-old` for that batch, with its G, its F and its `BATCH_ATTEMPT`. If the batch had resumed and its rollback stopped after its fence, repeat its `resume` or finish the rollback instead. Only if none of these can close it, or the staging folder is gone, run `free-hold` the same way. It is not for a batch whose `rollback-gene` can still run: finish that first. A missing or invalid staging folder of the batch named in `w5-owner.json` refuses every phase, `free-hold` too: that stays a repair by hand. So does a live pair that someone repaired by hand to something other than the holding batch's old pair: no phase frees the hold then.
- **Fri on rollback.** The rollback holds Fri's release lock before it looks at Fri, so a Fri switch that outlived a killed batch shell makes it stop instead of racing it. If the old Fri's pins, record and image are not all in place, it works through the switch backup. It restores `release.env` and `release.json` byte for byte, sets `fri_active_sha` with an audit row, and starts the old runtime. This covers a clean new Fri and an interrupted Fri release alike, and needs no healthy controller. Fri's health is probed once Gene is back.

## Compatibility boundary
A rollback never restores a DB snapshot: the old release runs on the migrated DB, and nothing is downgraded. `rehearse` opens a migrated copy with the old Fri, so a schema change it can't run on stops there. Data it would run on but misread is the feature's job.

**A rollback goes back one release.** The script goes back only to the release that was live before the batch. Going back further isn't supported.

Data an older release would keep serving after its own change to what the data depends on needs no downgrade step when the database can act for it: triggers it runs itself. gene #160's retire what names a member when their privacy revision moves, and gene #147's retire replies, drafts and reminders depending on a member summary the moment it goes, so a rollback to a release that has member summaries but not their dependencies (`34dbbb3`, say) runs none. gene #176's refuse a post or reminder about to be claimed or sent while a member summary it depends on has lapsed with nothing pruning it, and retire what depends on that summary at the next of the frequent writes every controller makes, for a release that never checks either.

**A member's cutoffs across a rollback (gene #219).** An older release keeps its own clock's times: its erasure deletes the member's note removals and stamps its own time, and its note removal writes its own time over an earlier one's. With its clock behind, either can be earlier than what the newer release kept. The database keeps the later time, whoever writes: a removal deleted within its 90 days, or moved back, is kept in `personal_cutoff_floors`, and an erasure's stamp is never moved back. At its next start the newer release puts each kept removal back, and carries deleted ones into the member's erasure, before it serves anything. While it runs, the older release reads its removals as it wrote them (putting one back at once would refuse its own replacement of a note, which it doesn't check), so in that window a message sent just before a removal can still be kept, as before this change.

## Offline tests
`FRI_REPO=<fri checkout> ops/maintainer/test/run.sh [t_name ...]` runs the script against mock hosts: stub docker, systemctl and curl, and a controller DB created by Fri's code as uid 10001. The host is like the live server: the controller runs inside Fri, and the worker and deployer are masked. Each `docker run` executes the real command with the image's code: an export of OLD_G, this checkout for G, and FRI_REPO for F. The live release defaults to `8d3e4d4`; tests set `MOCK_OLD_G` / `MOCK_OLD_F` for others. It runs as the requested user and refuses anything it does not model. Every phase's exit code and the resulting state are asserted. Each `t_*.sh` says at its top what it covers.

## After the release
- The owner can DM Fri "fri health" and should see the watch running, the controller up at G, and a fresh Gene heartbeat.
- Requests in review from before the release get stale notices, as after any deployment. Completing them needs a rebuild.

## Maintainer releases only

During the maintenance window, with no coding job or deployment in flight, disable
both unattended services on the live host. The deployer is no longer in this repository,
but its unit can still be on the host. Masking is persistent across reboots and
refuses explicit starts too. Release resume preserves both masks and frees only its
own hold on coding. Do not mask just one service.

```bash
sudo systemctl disable --now gene-worker.service gene-deployer.service
# Locally installed unit files must be moved aside before systemd can mask them.
for unit in gene-worker.service gene-deployer.service; do
  path=/etc/systemd/system/$unit
  if sudo test -f "$path" && ! sudo test -L "$path"; then
    sudo mv --no-clobber "$path" "$path.maintainer-disabled"
  fi
done
sudo systemctl daemon-reload
sudo systemctl mask --now gene-worker.service gene-deployer.service
sudo systemctl is-enabled gene-worker.service gene-deployer.service
sudo systemctl is-active gene-worker.service gene-deployer.service
```

Verify both report `masked` and both report `inactive` (these checks return nonzero
for those expected states). No coding container may remain: verify
the following prints no containers (it includes older worker image pins):

```bash
sudo docker ps --format '{{.Image}} {{.Names}}' | awk '$1 ~ /^gene-worker:/ {print}'
```
If a job is still running, wait for it to finish before disabling; stopping the
worker process alone does not prove its child container has stopped.

To re-enable the worker, in the window (the deployer can't be: its command is gone):

```bash
sudo systemctl unmask gene-worker.service
path=/etc/systemd/system/gene-worker.service
if sudo test -f "$path.maintainer-disabled"; then
  sudo mv --no-clobber "$path.maintainer-disabled" "$path"
fi
sudo systemctl daemon-reload
sudo systemctl enable --now gene-worker.service
sudo systemctl is-active gene-worker.service
```

It must report `active`. If development remains paused, the owner uses the
existing Resume control after reviewing queued requests. Masking does not clear
queued work. No controller feature flag is needed: without the worker no coding runs.

## Host dependency plan

The host install uses Python 3.11, the `red` extra and no dependency groups. `red` follows the
runtime Dockerfile and setup instructions. `audio` is not selected.

When installation inputs change, stage checks lock freshness with `uv lock --check`,
then runs `uv sync --frozen --no-dev --no-default-groups --extra red --no-cache`,
both with the existing host environment's interpreter. uv checks downloaded registry artifacts against
the lock hashes; the plan refuses unhashed artifacts and non-registry dependency
sources. Python requirements, build-system and
packaging/uv configuration changes need a separate plan and still refuse.

Stage runs `/srv/gene/tools/uv` and no other, and refuses when it isn't there. A maintainer
puts uv 0.11.30 there, the version the hosted checks use, owned by root and writable by
nobody else, folder included ([setup](../../docs/setup.md), step 5). The script never
downloads it.

Each environment has a stable path under `host-venvs/batch-<G>-<F>[-attempt]`.
Stage admits twice the current venv size together with the remaining stage costs,
summed per filesystem with the normal 2 GiB reserve. A retry removes its interrupted
build before measuring free space, then rebuilds it. Hatch's editable
path and direct-url metadata are checked and rewritten to the final `source/src`
and `source` locations. The project imports from the switched source, and script
shebangs keep the stable venv path. Stage never changes the live venv.

Under the existing development fence, Gene renames source as before, journals
`intent:venv_swap`, renames the old venv entry into `installed-venv` in the backup,
and creates the live `venv` symlink. Every failure or interrupted switch recovers
both entries before restarting old services. Fri runs through the live alias.
The first switch supports the original plain venv directory; later backups retain
symlinks to earlier stable environments. Workers must remain fenced during recovery.

Cleanup removes abandoned environments while retaining the live target, the old
and new targets of the latest `KEEP_RELEASES` resumed, non-reverted batches (this
host-environment count is independent of the image rollback levels), and every
target referenced by a retained backup. Backups remain until the owner removes them. Image retention
removes only Docker images and checks that a planned rollback's saved environment
is available. Do not manually remove these targets while a live or backup alias
references them. Unchanged install inputs create no environment and preserve the
existing venv bytes and switch behavior.
