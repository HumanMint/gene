# Maintainer release

> **`v1.1.0` embedded cutover and rollback.** With `BATCH_TARGET_TOPOLOGY=embedded` the
> script performs a same-Gene switch of Fri to its embedded controller: G must already be
> live and F must differ. It uses `ops/fri-embedded.yml` and `ops/red-embedded.yml`, reads
> the private `/srv/fri/embedded.env`, and records ownership in `w5-owner.json` while the
> batch holds the topology. It requires `gene-worker.service` and `gene-deployer.service`
> to be masked and inactive, and never starts either. The step helpers are in
> `src/gene/fri_release.py`. Without the variable the modes below apply unchanged.
>
> **Steady-state embedded releases.** Once the host is embedded (`w5-owner.json` exists),
> `baseline` records `source_topology` and `target_topology` in the manifest, both
> `embedded` (`separate` when absent; `embedded` back to `separate` is refused). The
> Gene-only, Fri-only and combined modes then work as below, but the controller is Fri's:
> Gene releases recreate only Red (overlay `ops/red-embedded.yml`) and never start
> `gene-controller-1`, and Fri releases recreate Fri with `ops/fri-embedded.yml`. Rehearsal
> reopens the migrated database copy with the old Fri image. `rollback-gene` and `rollback-fri`
> restore the old pair the same way. `w5-owner.json` stays for as long as the host is
> embedded, which keeps `gene.fri_release` from deploying over it. During a steady release it
> holds `{"topology": "embedded", "stage": <stage>}` and the journal's `intent:embedded_claim`
> mark. While another stage holds an unfinished claim every phase refuses. The stage that holds it accepts only `fri`, `evals`, `accept-evals`, `verify-off`, `resume`, `rollback-gene`, `rollback-fri`, `resume-old` and `status`, and `verify-off` and `resume` follow the latest eval decision, as in a cutover (a W5 cutover's own stage: `rollback-fri`, the closing phases and `cleanup`), before anything touches Docker.
> Image retention checks the owner file, the topology chain and the cutover's `w5-original.json` before it plans any removal, and refuses once a later embedded release has taken the owner file.

`batch-release.sh` installs a reviewed Gene main (control plane plus cogs) and then a reviewed Fri main on the host, one phase at a time. It is the daily release's tool. Run it as root:

```sh
batch-release.sh <phase> <full gene sha G> <full fri sha F>
```

It upgrades from whatever is live. Before `baseline` that is read from `release.env` (Gene) and `/srv/fri/release.env` (Fri). `baseline` checks the live pair is healthy and consistent and records it in the manifest, and every later phase uses that record. When G is already live, the release changes only Fri; when F is already live, only Gene. Both live is refused. The modes:
- **Gene and Fri.** Every phase as described below.
- **Fri only** (G live). Only `fri.tar` is uploaded. `stage` builds only the Fri image and checks it against the live controller's contract. `rehearse` has nothing to migrate. `gene` re-runs the fence and checks the old Gene, nothing more. `fri` first backs up Fri's pins and record. Red, the controller and the cogs are never touched. Roll back with `rollback-fri`, never `rollback-gene`.
- **Gene only** (F live). Only `gene.tar` is uploaded. `stage` checks the live Fri against the new contract. `fri` probes the live Fri against the new Gene and doesn't restart it.

Only one batch command runs at a time on the host: each takes `/srv/gene/batch-release.lock` (except `status`), and every command it starts inherits the lock. So if a batch shell is killed, anything it left running keeps the lock until it ends, and a rollback refuses rather than racing it. `fuser -v /srv/gene/batch-release.lock` shows the holder.

It never prints secrets: env files are passed to Docker, copied or compared, never echoed. Fri runs in its separate Compose project.

## Maintenance window
Owner policy, 2026-10-27, widened 2026-10-28: production changes start only in [03:30, 07:30) America/Los_Angeles, following daylight saving, and one production batch runs per local calendar day across both routes: a batch that drains here, or one approved automatic feature or repair deployment, which counts once the controller claims it, whatever its outcome. Whichever comes first uses the day. The script checks before anything else, so a refused command takes no lock, creates no staging dir and writes nothing but its log line. It exits 4 and names the batch's safe path.
- **Inside the window only:** `baseline`, `stage`, `rehearse`, `drain`, `gene`, `fri`, `evals`, `cleanup`. `baseline`, `stage`, `rehearse` and `drain` also refuse once today's batch is used: another batch drained today, or an automatic feature or repair deployment was claimed today. Deployments come from the controller's own record, its `deployments` rows since local midnight counted as `/deploy/claim` counts them (whatever the outcome, also one whose job is gone or one dated later; rollbacks never count), plus any `deploy feature job` or `deploy repair job` line dated today in the action log. Drains come from the batches' journals, dated by the action log; a batch from before the log is dated by its journal's last change. An unreadable clock or history counts as used, and so does a missing or unreadable controller DB: the phase holds with exit 4. This check runs before anything else, so it reads the DB on the host, read-only: a read-only connection creates no journal file, and SQLite gives a shared-memory file it creates as root to the DB owner. A retry after a rollback is a new batch, so it waits a day.
- **The drain checks again after its fence,** since the fence waits out a deployment the controller claimed before the pause. If that deployment used today's batch, the drain starts the worker and deployer again, unpauses if its own pause is still the latest (see **Pause** below), and stops (exit 1) without draining: the deployment may have moved Gene, so it doesn't make `resume-old`'s old-pair check. It journals that stop (`intent:abort`) before it restores anything, so if starting the units or unpausing fails, the forward phases refuse and `resume-old` replays the stop at any hour, at whatever Gene the deployment left. The batch doesn't go forward again. A drained batch records a `batch_drained` audit row in the controller DB before its journal line, which holds the controller's automatic claims for the rest of the day.
- **Critical fix:** `CRITICAL_FIX='<P0 reason>'` lets a batch past the daily cap when the fix is for a crash, data loss, a privacy leak or a broken rollback. It never lifts the window. The log records it as the exception (`critical fix: <reason>`). A critical batch that drains still uses the day, so the controller holds automatic claims after it.
- **At any hour:**
  - `rollback-gene`, `rollback-fri` and `resume-old`. `resume-old` also restores service after a `drain` that paused but timed out before `drained`, and after a fence that died once it had stopped the worker and deployer, even under someone else's pause. When such a batch's Gene has moved since (a deployment the fence gave up waiting for landed later), or a stop after a fence didn't finish restoring, it resumes development as it is, without the old-pair check: the batch changed nothing but its fence. A repeat after that stays as it is, at the live Gene, until a rollback runs again.
  - `status` and `verify-off`, once this batch has paused development. Each starts a throwaway read-only DB container. `verify-off` records `verified_off`.
  - `accept-evals`, once `evals` has run. With `EVALS_ACCEPTED='<why>'` it records the eval rule's decision to keep a release whose suites had failures.
  - `resume`, once the last `evals` run passed (`evaluated`, from a clean run or `accept-evals`) and `verify-off` passed (`verified_off`). Each `evals` run starts over (`evals_started`), so a failed rerun cancels an earlier pass.
- **A batch that has resumed the old release** doesn't go forward again.
- **Waits that cross 07:30:** the script checks again before each switch, image build, and every container `stage` and `rehearse` start (checks, module probes, DB copies, migrations, downgrades), before each eval suite, and after the drain's wait.
  - Before `drained` or a switch, a closed window means `drain`, `gene` and `fri` switch nothing and take the safe path themselves: `resume-old`, or `rollback-gene` then `resume-old` once Gene switched.
  - A closed window stops `evals` before its next suite. The release is rolled back and the old one resumed.
  - A closed window stops `stage` or `rehearse` before its next build or container. Production is untouched, so the phase is repeated in a later window: `stage` removes the trees an interrupted stage left (never after `staged`), and `rehearse` never leaves its DB copies. Until `staged`, the manifest's new image records are provisional: one a cut-off stage rebuilt after recording it doesn't stop the retry, which builds, records and checks every new image again. The old images, and the new ones from `staged` on, must still match their records exactly.

  Each of these then exits 1.
- **Unknown clock or zone** counts as closed for forward phases: a clock before 2026-10-27, an unreadable clock, or no zone database. Recovery never reads the clock to decide, and its health probes time out on bash's `SECONDS`, so a failing `date` can't stop a rollback.
- **Exception:** `MAINTENANCE_EXCEPTION='<who, when, why>'` lets a refused phase run, outside the window or past the daily cap. Set it only on the owner's explicit words for that change. The log records it.
- **Action log:** `/srv/gene/production-actions.jsonl` (root, 0600). Each command appends one line, except `status`: local time and zone, `local_date`, actor (`SUDO_USER`), trigger (`BATCH_TRIGGER`, default `maintainer`), action, reason, staging dir, live Gene/Fri SHAs before and after, duration, the `gene`/`fri` restart time, outcome (`ok`, `failed: exit N` or `refused: …`), exception, and a `note` when development was left as someone else set it. It holds no secrets or member content. Past 1 MiB it keeps its newest half. `gene.fri_release` and the automatic deployer append to the same file.

The controller holds automatic deployments to the same window and cap. `/deploy/claim` hands out approved feature and repair jobs only in [03:30, 07:20): claims stop ten minutes before the close, so a claimed switch can start in time. It hands them out only while today's batch is unused: no feature or repair deployment claimed since local midnight and no `batch_drained` audit row from a maintainer drain. An unknown clock, zone or history counts as used, and a held job stays `approved`, untouched, for a later day. An owner's rollback is claimed at any hour and never counts. A critical fix is exempt from the cap, not the window: on the owner's explicit words, mark an approved feature or repair job with `sudo -n /srv/gene/venv/bin/python -m gene.maintenance critical <job id> --reason '<P0 reason>'`. It refuses any other job and an empty reason, holds only for the commit the job was approved at, writes an audit row and a production-action log line with the reason as the exception, and keeps the mark in its own `critical_fixes` table, which an older controller ignores. `python -m gene.maintenance critical-list` shows the marks read-only. A critical deployment still uses the day if it comes first. The deployer checks again before preparing and right before the switch. If preparing ran past the close, it removes the cogs it just installed and fails the job unswitched, and the job needs approving again. `gene.fri_release` checks at start and right before stopping Fri, and refuses outside the window except for a rollback to the Fri the live one replaced or a `MAINTENANCE_EXCEPTION`. `src/gene/maintenance.py` holds the window for both. This script and `scripts/gene_image_retention.py` run without that package, so each keeps its own copy (`WINDOW_OPENS`, `WINDOW_CLOSES`); `tests/test_maintenance.py` keeps every copy, and every window these docs name, equal to it.

## Before running
1. Fetch both repos. Confirm G and F are the reviewed mains, and that CI is green on both.
2. Read F's `docs/integration-pair.json` and get `verified_controller_commit`. It must be an ancestor of G.
3. Run `baseline`, which creates `/srv/gene/staging/batch-$G-$F/` (root, 0700). Upload the inputs there, for each half that changes:
   - `git archive --format=tar` of the commit, as `gene.tar` or `fri.tar`
   - `sha256sum gene.tar > gene.tar.sha256`, and the same for `fri.tar`
4. Upload the script itself to a root-owned path.

Retrying the same G and F after a rollback is a new batch, so it waits for a later day's window. It needs a fresh staging dir and result file: set `BATCH_ATTEMPT=2` (any number) on every phase, and, when the failed attempt changed Gene, move its `releases/$G` aside first. A Fri-only attempt never created `releases/$G`: that tree is the running Gene's cogs, so leave it in place. The retry stages in `batch-$G-$F-2` and writes `maintainer-$G-$F-2-result.json`.

If Gene deployed a member's request since the last maintainer release, `release.env` names that request's SHA while the runtime image and worker pin still carry the maintainer release, and `baseline` refuses (`runtime_label`, `worker_pin`). Make sure the request is in G, then reconcile by hand.

## Phases
| Phase | Member impact | What it does |
|---|---|---|
| `baseline` | none | Requires the tools it uses, a controller DB whose directory and journal files share its owner, and a healthy live pair at OLD_G / OLD_F: settings, pins, images, labels, a source tree that is unmarked or marked with the old release, fresh heartbeats with a presence, controls, connections. Records it, plus the exact running image IDs, in `baseline.json` and `manifest.json`. |
| `stage` | none | Walks a probe directory through staging, `releases/`, the source tree's parent and the backups dir by plain `rename(2)`, and refuses if any hop fails. A matching device number isn't enough, since a bind mount shares one and still refuses renames. It also reads the kernel's mount table and refuses a mount point at or under the source tree or either staged tree, since a bind mount there looks like a plain directory. Every tree move in the switch and its rollback is then a single rename that fails rather than copying. Disk admission on every filesystem it will write: Docker, staging, both backup dirs, `releases/` and the source tree. Checks the archive hashes and extracts into fresh dirs. A changed `uv.lock` or install-relevant project dependencies, extras, version, scripts or dev group builds a new host venv before downtime (see below). Unsupported Python, build-system, packaging or uv configuration changes still refuse; malformed TOML and ops diffs refuse too (`ALLOW_OPS_DIFF=1` after review). Metadata changes alone reuse the existing venv byte for byte. Prepares the immutable cog tree and records its hash. Builds the labelled images and records their IDs. Runs isolated import checks, the controller contract on synthetic state, a check that Fri accepts that contract, and a test of the audio player snapshot. |
| `rehearse` | none | Works out which downgrades a rollback needs and records them in the manifest: each module in `DOWNGRADE_MODULES` that G has and the old release lacks. A feature the old release already has is never downgraded, since that would delete data it reads. Both images are asked with a probe that answers yes or no, so a container that fails to start stops the phase rather than skipping a step. Then it copies the live DB twice into a private dir that is always removed. Migrates one copy with G, starts the exact rollback image on it, and writes a request with old code. Migrates the other and runs the recorded downgrades with the controller's env. For `gene.profile_downgrade` the copy holds one profile removal, so a `controller.env` without the configured channels (which the downgrade needs to keep removals) stops here instead of halfway through a rollback. Then it starts the rollback image on it. |
| `drain` | development pauses | The fence: pause (audited), wait for building/deploying work and `deploy-result.json` to clear, stop gene-worker and gene-deployer, recheck. If someone else paused development before the batch touched it, the fence journals the stop before it happens (`intent:pause`, then `skipped:pause`, so the pause stays theirs): if the fence dies after the stop, `resume-old` starts the units again. |
| `gene` | Red ~1 min, controller seconds | Re-runs the fence, verifies the old pair and the cog, rename and disk checks (a size it can't measure stops it, or once the attempt is journaled rolls back), then waits until the audio node reports zero players. Players left idle in voice are a stop: ask the owner. It verifies the old pair again and writes a complete backup into a unique dir: a DB copy, Red's data, and the four pin files with their modes kept. Only then does it journal the attempt. It renames the cogs into place, takes a fresh player snapshot, stops Red, swaps the source, and pins `release.env` and the worker image. It starts controller and red, probes health against the baseline guild and presence, then records `active_sha` / `previous_sha` plus an audit row in one guarded transaction. Any failure after the attempt is journaled runs `rollback-gene`. |
| `fri` | Fri ~1 min | `gene.fri_release F` (G's coordinator), then a probe. On failure it prints the state; `rollback-gene` puts the old Fri back from any partial state. The workers stay stopped. |
| `evals` | none | Live `requests`, `sass` and `controls` suites inside `fri-runtime-1`, then Fri's heartbeat stages (failing ones by exception class) and its rejected usage receipt count. Exits nonzero if any suite failed, after reporting all of them. Never rolls back by itself: that is a call to make with the owner. |
| `verify-off` | none | Reply checks are off and have no runs. |
| `resume` | development resumes | Full consistency check: images, pins, source, records, settings, health and idle. Then starts the units, unpauses only if this release's pause is still the latest (see **Pause** below), records an audit row, and writes `/srv/gene/maintainer-G-F-result.json` (`maintainer-G-F-N-result.json` with `BATCH_ATTEMPT=N`). Safe to repeat after a crash: the result file is written in full to a temporary of its own and then linked into place, and a repeat accepts its own result. A repeat after it finished checks the new release and running units again before it says so. |
| `cleanup` | none | Removes the staged sources and tars. Removes `gene-runtime`, `gene-worker` and `fri-runtime` images tagged with a release SHA nothing recent needs, never forced, so one a container uses stays (`KEEP_IMAGES=1` skips this). It keeps this release's old and new images, the images the live `release.env` files and worker pin name (whichever release set them, so repeating an older release's cleanup is safe), and the old and new images in the manifests of the `KEEP_RELEASES` (default 2) most recent Gene rollback levels among resumed, non-reverted batches. The live Gene-changing batch counts as level one; Fri-only batches above a kept level are also kept and do not consume a slot. Keep `KEEP_RELEASES` at least 2 to preserve the retention timer's two complete rollback levels. Reverted attempts do not consume these levels, even when they resumed before rolling back. Then runs `docker image prune -f` to remove dangling images only, logging Docker's removal report; a failure logs a warning and cleanup continues. `KEEP_IMAGES=1` skips both image cleanup steps. It also keeps every image of a release that isn't back in service yet (staged, drained, switching or mid-rollback), however old. An older release's rollback refuses at its image check once its images are gone. Keeps the journal, manifest, baseline, evals and backups, and reports how many backups each backups dir holds: they hold member data, so removing them is the owner's call. |
| `rollback-gene` | yes | Not for a Fri-only release. Reconciles from actual state, so it is safe to repeat at any point. It first checks that every live piece is from the recorded old or new release, and refuses without changing anything otherwise. Then it fences, takes `gene.fri_release`'s lock for the rest of the run, and checks again, since the fence may have waited for a deployment that landed a third release. Gene counts as moved only when a deployment explains every change: `release.env` is exactly the file the deployer writes for a new SHA over one of the recorded releases (its runtime image and root inherited), the controller's `active_sha` / `previous_sha` and its latest deployment record say that deployment succeeded, its cogs are installed, the controller and Red still run that release's image, and nothing else is outside the pair. Then the rollback has changed nothing but its fence: it journals that stop first (`intent:abort`), starts the worker and deployer again, unpauses if its own pause is still the latest, and stops with nothing rolled back. If restoring fails, a repeat refuses and `resume-old` replays the stop. Any other change found then, a moved `release.env` no deployment explains or a deployment beside any other change, still stops it with development fenced, for the operator to reconcile. Once its checks pass it journals `intent:restore` and starts restoring. A repeat whose first check finds such a deployment, after an earlier run that only fenced (its fence timed out while the deployment ran, or it kept the fence for another change that has been put back since), resumes development as it is the same way rather than refusing with development paused. Then: put the old Fri back, stop the new containers and run the downgrades `rehearse` recorded with G's image, restore pins and source, start the exact old images, probe Gene, reverse the settings (a no-op if already old), probe Fri, verify. It never restores a DB snapshot; that stays an operator decision. Once it has started, `gene`, `fri` and `resume` refuse: a rollback that was interrupted is finished by repeating it, then `resume-old`. |
| `rollback-fri` | Fri ~1 min | Fri-only releases. Reconciles from actual state, so it is safe to repeat, through the backup of Fri's pins and record the `fri` phase took before its first attempt (a retry never retakes it). It refuses without changes unless live Fri is from the recorded old or new release and Gene is still exactly G (settings, `release.env`, worker pin, source and images: a member request deployed since means the old pair no longer exists, so reconcile by hand). It fences, takes `gene.fri_release`'s lock and checks both again; if Gene moved during the fence it starts the worker and deployer again, unpauses if its own pause is still the latest, and stops with Fri untouched, journaling that stop first as the drain does (`intent:abort`): if the restore fails, a repeat refuses and `resume-old` replays it. Then it puts the old Fri back as `rollback-gene` does, probes it and verifies the old pair. After a `fri` phase that failed and recovered by itself, `resume-old` alone is enough: it verifies the old pair first. |
| `resume-old` | development resumes | After a rollback once the old pair verifies, or after a `gene` phase that stopped before switching. After a stop after a fence whose restore failed (`intent:abort` with no `resumed_old` after it), including `rollback-gene`'s, or a batch that never drained whose Gene a deployment moved, it starts the units and lifts the batch's own pause at the live Gene instead, without the old-pair check. A repeat after such a stop stays as it is, at the live Gene, unless a rollback has run since (`intent:rollback`, journaled by every rollback run). The script before gene #121 journaled `intent:rollback` once per batch, so a later rollback it ran shows only in its restore steps (`intent:fri_restore`, `fri_restored`, `done:downgrade`, `gene_rolled_back`, `fri_rolled_back`), which count too: the old pair is checked again. |
| `status` | none | Read-only state plus the journal. |

## How it touches state
- **Controller DB.** Every read and write runs as the DB's owner in a throwaway container of the old runtime image, with only the data dir mounted, except the daily cap's read-only check (see **Maintenance window**). So no root SQLite client leaves journal files the controller can't open, and pausing, recording and checking work while the controller is down. `gene.fri_release` and `gene.maintenance critical` still open the DB as root. SQLite normally hands new journal files to the DB owner anyway, but every DB access first gives back any it didn't, so a crash in the middle of a Fri release can't lock the helpers out. The diagnostics go to stderr, so captured output stays clean. The read-only `baseline` and `status` only report them. Every state read that decides something, such as whether to take the pause, has to succeed.
- **Pause.** The journal line `intent:pause` is written before pausing. The pause checks, in its own transaction, that development is still unpaused: if someone paused it after the fence looked, the batch journals `skipped:pause` and takes no pause. The pause's audit row names the batch (its staging dir), and its id goes in the journal (`paused:<id>`). `resume`, `resume-old`, the drain's stop after the fence and `rollback-fri`'s stop unpause only while the journal's latest pause is this release's and that audit row is still the controller's latest pause or resume, checked and changed in one transaction. A pause killed before its id reached the journal is known by the batch its row names. A pause the script made before audit ids (`8deef14`) names no batch and has no id in the journal; it counts as the batch's own when it is by `maintainer:claude` and no older than the batch's `baseline.json`. So a pause the owner made through `/pause` during the batch stays, and so does a resume they made; the log, the action-log line's `note` and the exit message say so. A pause someone set before the release stays too, and so does one the batch skipped (`skipped:pause`, also journaled when the fence finds development already paused before the batch touched it): when the batch doesn't own the pause, resuming reads the setting and, if development is still paused, says so the same way without lifting it.
- **Fri on rollback.** The rollback holds `gene.fri_release`'s lock before it looks at Fri, so a coordinator that outlived a killed batch shell makes it stop instead of racing it. If the old Fri's pins, record and image are not all in place, it works through the switch backup. It restores `release.env` and `release.json` byte for byte, sets `fri_active_sha` with an audit row, and starts the old runtime. This covers a clean new Fri and an interrupted Fri release alike, and needs no healthy controller. Fri's health is probed once Gene is back.

## Compatibility boundary
A rollback never restores a DB snapshot: the old release runs on the migrated DB, after the downgrades for features it lacks. `rehearse` starts the old image on a migrated copy and writes with it, so a schema change it can't run on stops there. Data it would run on but misread is the feature's job: a Gene change whose data an older release would handle wrongly (dropping a privacy removal, say) ships a downgrade module, and gets an entry in `DOWNGRADE_MODULES` and `downgrade_step`. The ones so far, all added after `f667001`:
- `gene.fri_reply_checks purge` drops the reply-check tables and settings.
- `gene.profile_downgrade` deletes member-profile notes, copies their removals to every configured and known channel, and keeps conversation notes and exchanges. It never migrates, and it reads the channels from `FRI_CHANNEL_IDS` and `FRI_HISTORY_CHANNEL_IDS` in `controller.env`.
- `gene.fri_member_summary purge` drops Fri's member summaries and their daily call stamps, since an older controller could neither show, edit nor erase them.

`7d6e36a` has the first two features, so a rollback to it runs only the member-summary purge. Don't run `gene.provenance_downgrade` either: every release since `f667001` has turn provenance, and it would discard member continuity they support.

**Learning across a rollback: one release back is supported, and nothing older than v1.0.4.** The script rolls back only to the release that was live before the batch, so after a release on top of v1.0.5 (`4ffd668`) that's v1.0.5, and two back is v1.0.4 (`8f0ac36`). Both refuse a learning finish more than an hour after its claim (gene #180) and drop a note from a message withdrawn while its batch read it (gene #149), however the database was written. Older releases don't, and no trigger makes them, so a rollback that far keeps such a note:
- **v1.0.3 (`8aad087`) and older (gene #183):** a finish of a claim more than a week old keeps a note whose fence is past its week but not yet pruned. That's possible only between the fence's week ending and the next of the frequent writes that prune it (Gene's heartbeat every few seconds, a saved turn, an agent-state write), which also invalidate the claim.
- **v1.0.2 (`34dbbb3`) and older (gene #195):** its finish doesn't consult message fences, it writes none itself, and its notes name no messages, so any batch it runs keeps a note from a message withdrawn while the batch read it.
- **What triggers can't do here.** A trigger invalidating the batch in flight on every fence would also throw away the current release's batches, which drop only the fenced message's note, each time a member edits during one. A trigger deleting notes by message can't see v1.0.2's.

To roll back further than v1.0.4 anyway:
1. **Turn learning off first** (`learning_enabled`, which every release's claim checks). Keep it off for as long as the older release runs.
2. **Check that no batch is in flight,** read-only, in the controller's database (`sqlite3 -readonly`): `SELECT value FROM agent_state WHERE key='learning_claim';`. No row, or the JSON `null`, means drained. A JSON object is a batch in flight, or one that was abandoned. `/agent/state` doesn't show the claim.
3. **Hold the downgrade while an object remains.** Waiting alone doesn't clear an abandoned claim: with learning off, a new claim is refused before the stale-claim clean-up runs, and a finish more than an hour after its claim, one reporting an error included, is refused without clearing it. Start the older release only once the check above says drained.

Data an older release would keep serving after its own change to what the data depends on needs no downgrade step when the database can act for it: triggers it runs itself. gene #160's retire what names a member when their privacy revision moves, and gene #147's retire replies, drafts and reminders depending on a member summary the moment it goes, so a rollback to a release that has member summaries but not their dependencies (`34dbbb3`, say) runs none. gene #176's refuse a post or reminder about to be claimed or sent while a member summary it depends on has lapsed with nothing pruning it, and retire what depends on that summary at the next of the frequent writes every controller makes, for a release that never checks either.

**A member's cutoffs across a rollback (gene #219).** An older release keeps its own clock's times: its erasure deletes the member's note removals and stamps its own time, and its note removal writes its own time over an earlier one's. With its clock behind, either can be earlier than what the newer release kept. The database keeps the later time, whoever writes: a removal deleted within its 90 days, or moved back, is kept in `personal_cutoff_floors`, and an erasure's stamp is never moved back. At its next start the newer release puts each kept removal back, and carries deleted ones into the member's erasure, before it serves anything. While it runs, the older release reads its removals as it wrote them (putting one back at once would refuse its own replacement of a note, which it doesn't check), so in that window a message sent just before a removal can still be kept, as before this change.

## Offline tests
`FRI_REPO=<fri checkout> ops/maintainer/test/run.sh [t_name ...]` runs the script against mock hosts: stub docker, systemctl and curl, and a controller DB created by the old code as uid 10001. Each `docker run` executes the real command with the image's code: an export of OLD_G, this checkout for G, and FRI_REPO for F. The live release defaults to `f667001`; tests set `MOCK_OLD_G` / `MOCK_OLD_F` for others. It runs as the requested user and refuses anything it does not model. Every phase's exit code and the resulting state are asserted. Scenarios:
- the full release, with a failing eval suite, then repeats of resume and cleanup
- a failed health check with auto-rollback, a repeated rollback, then resume-old
- players on the audio node for the whole window: no switch, then resume-old
- the maintenance window: refusals outside it with no lock, staging or journal; the daylight-saving day; a drain, a Gene fence and a Fri-only fence whose waits cross 07:30 and resume the old release themselves; a drain that timed out after pausing, resumed after 07:30; a build, a check container and an eval suite cut off by the close; a stage cut off twice, the second time after rebuilding an image to a new ID; a failed eval rerun cancelling an earlier pass; a rollback with no readable clock; switched halves found after 07:30 rolled back at once; a passing release, and one kept by `accept-evals`, resumed after 07:30 once `verify-off` passed; one batch a day, the owner's exception, and the next day's retry; an automatic deployment that finishes during the drain's fence, which resumes development without draining, then a same-day retry refused until `CRITICAL_FIX`, whose drain is logged and leaves the controller's `batch_drained` hold; the same deployment recorded only in the controller DB, with no action-log line, which also stops the drain and refuses that day's retry. A fake `date` shifts only the window's clock (`TZ=UTC date +%s`); `tests/test_maintenance.py` covers the exact boundaries with a stopped clock.
- a player appearing mid-switch
- a failed Fri release that recovers itself, then rollback
- an interrupted Fri release, reconciled by rollback
- a rollback after resume, after a member removed a profile note, whose removal the downgrade keeps in the configured channel
- a rollback to a release with member summaries but not summary dependencies (`34dbbb3`), which runs no downgrade: the old controller withdraws a member's message, and the database's triggers retire another member's reply, pending question, draft and reminder depending on that member's summary there and then
- a controller env without the configured channels, which the rehearsal refuses
- `stage` planning dependency and lock changes, refusing unsupported Python/build configuration changes and a `pyproject.toml` it can't parse, each before building; a difference in metadata alone goes through to a full release. The mock's live source tree holds OLD_G's own `pyproject.toml` and `uv.lock`
- a downgrade probe that fails to run, which stops the rehearsal rather than skipping a downgrade; the rollback then runs the recorded list without probing
- a rollback after resume with the controller down
- a crash right after a mutation, then rollback
- a rollback killed after it stops the new Gene, where resume refuses and a repeated rollback finishes
- a live state outside the recorded pair, which rollback refuses without changes
- a deployment that lands a third release while the rollback fence waits, refused before Fri or Gene is touched: the rollback journals its stop and resumes development at that release, and a repeated `resume-old` stays there; when the worker and deployer then fail to start, a repeated rollback refuses and names `resume-old`, which after 07:30 restores development there, and a repeat of it is safe
- two changes during the rollback fence that no deployment explains, which keep the fence: `release.env` naming another runtime image under the same Gene, and a deployment beside a third Fri record. With the image put back, a repeated rollback after 07:30 finishes; with the Fri record put back, a repeated rollback resumes development at the deployed release, and a repeated `resume-old` stays there
- a rollback fence that gives up while a deployment is still deploying, which then lands another Gene: a repeated rollback after 07:30 resumes development there rather than refusing the moved release with development paused
- a Fri-only release rolled back and resumed, then a `rollback-fri` stopped by a moved Gene, then the script from before gene #121 running `rollback-fri` and killed once it stops Fri: `resume-old` checks the old pair rather than resuming as it is, and refuses with Fri stopped and development fenced; a repeated `rollback-fri` after 07:30 restores Fri, and `resume-old` resumes development
- a Fri coordinator still holding its lock, which rollback waits out
- a size `du` can't measure, which stops `stage` before it builds anything (every size `stage` and the switch read stops the phase on failure), and then the switch's own disk check after the attempt is journaled, which rolls back
- backups moved to another filesystem, refused before the switch
- backups bind-mounted on the same filesystem (same device number, renames refused), refused before the switch
- the source tree bind-mounted onto itself, refused before the switch with Red still running
- a killed batch shell whose Gene compose up keeps running, which rollback waits out
- an owner's pause from before the release, with root-owned journal files at drain, which the release leaves in place
- an owner's pause from before the release, then a drain fence that dies right after stopping the worker and deployer: `resume-old` after 07:30 starts them again, leaves the pause and says so
- an owner's pause made during the batch, which stays: during the drain's fence, before `resume-old`, and before `resume` after a full release
- an owner's pause between the fence's read of the setting and the batch's pause, which the batch never takes for its own, and which `resume-old` reports in its log, action-log `note` and exit message
- an automatic deployment that lands another Gene during the drain's fence and uses the day, after which the worker and deployer fail to start: the drain journals its stop first, a new drain refuses, and `resume-old` after 07:30 resumes development at the moved Gene; a repeat is safe
- a drain whose fence gives up while a deployment is still deploying, which then lands another Gene: `resume-old` after 07:30 resumes development there rather than refusing the moved release
- a batch drained by the script from before pause audit ids (`8deef14`) and finished by this one: `resume-old`, `resume` after a full release, and `rollback-fri`'s stop lift its pause, and an owner's pause after it stays
- root-owned DB journal files left by an interrupted Fri phase, recovered by rollback
- a crash right after the pause commits
- a resume repeated after an interrupted result write and after a complete one, and refused for a different result
- cleanup pruning older release images while keeping this release's, non-release tags and an image a container uses
- cleanup keeping the previous release's rollback images and, when repeated after a newer release went live, that release's pinned images, including an idle worker's
- a rollback after resume retried with `BATCH_ATTEMPT=2`, for a Gene release and a Fri-only one, through resume and cleanup
- a second-day release from `7d6e36a` (marked source, features already there), whose rollback keeps profile removals and reply-check findings and removes only member summaries
- a Fri-only release that never touches Gene, then `rollback-fri` after resume, and `resume-old`
- a Fri-only release whose `rollback-fri` finds Gene moved by a member request, before it starts and during its fence: it refuses with Fri untouched and development running; when the worker and deployer then fail to start, a repeat refuses and names `resume-old`, which restores development at the moved Gene; a repeated `resume-old` after either stays there
- cleanup, repeated for a finished release while another is staged and drained, keeping every image of the unfinished one
- a Fri-only coordinator crash mid-switch, a retry that doesn't retake the backup, then `rollback-fri` and a repeat of it
- a third Fri release after a Fri-only release, which `rollback-fri` refuses without changes
- a Gene-only release that never touches Fri, then a rollback that leaves Fri alone

## After the release
- The owner can DM Fri "fri health" and should see the watch running, the controller up at G, and a fresh Gene heartbeat.
- Requests in review from before the release get stale notices, as after any deployment. Completing them needs a rebuild.

## Maintainer releases only

During the maintenance window, with no coding job or deployment in flight, disable
both unattended services on the bot host. Masking is persistent across reboots and
refuses explicit starts too. Release resume preserves both masks and leaves its
development pause in place. Do not mask just one service.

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

To re-enable, in the window:

```bash
sudo systemctl unmask gene-worker.service gene-deployer.service
for unit in gene-worker.service gene-deployer.service; do
  path=/etc/systemd/system/$unit
  if sudo test -f "$path.maintainer-disabled"; then
    sudo mv --no-clobber "$path.maintainer-disabled" "$path"
  fi
done
sudo systemctl daemon-reload
sudo systemctl enable --now gene-worker.service gene-deployer.service
sudo systemctl is-active gene-worker.service gene-deployer.service
```

Both must report `active`. If development remains paused, the owner uses the
existing Resume control after reviewing queued requests. Masking does not clear
queued work. No controller feature flag is needed: without these services no
coding or automatic deployment runs.

## Host dependency plan

The host install uses Python 3.11, the `red` extra and no dependency groups. The
bootstrap operations instructions previously omitted extras; `red` follows the
runtime Dockerfile and setup instructions. `audio` is not selected.

When installation inputs change, stage checks lock freshness with `uv lock --check`,
then runs `uv sync --frozen --no-dev --no-default-groups --extra red --no-cache`
using the existing host interpreter. uv checks downloaded registry artifacts against
the lock hashes; the plan refuses unhashed artifacts and non-registry dependency
sources. This requires uv on the bot host. Python requirements, build-system and
packaging/uv configuration changes need a separate plan and still refuse.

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
