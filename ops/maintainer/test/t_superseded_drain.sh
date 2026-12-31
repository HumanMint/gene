# shellcheck shell=bash
# A batch stops during its drain and nobody closes it. Another batch can't drain: it names the one that holds
# coding and leaves no trace. Once resume-old has closed that one, it goes on. Then the live release turns unhealthy while a
# third batch has drained, which now can't close: the rollback takes the hold over. The third batch then goes no
# further, but it still closes. Once the live release is rolled back, its rollback takes no other batch's hold over.
export MOCK_OLD_F=F
. "$(dirname "$0")/common.sh"
newer=$G live_fri=$F
at_batch() { G=$1 F=$2 ST=$BATCH_ROOT/staging/batch-$1-$2; JOURNAL=$ST/journal; }
at_batch "$(git -C "$REPO" rev-parse HEAD~1)" "$live_fri"; stopped=$G
run 0 baseline 0; upload; run 0 stage 0; run 0 rehearse 0
job_in_flight job-t building
run 1 drain 1; output_has 'still building or deploying'; journal_lacks drained
job_fails job-t
at_batch "$newer" "$live_fri"
run 0 baseline 0; upload; run 0 stage 0; run 0 rehearse 0
refuses drain "coding is held by another batch, batch-$stopped-$live_fri"; hold_is "batch-$stopped-$live_fri"
at_batch "$stopped" "$live_fri"
run 0 resume-old 1
journal_has resumed_old; hold_is ''
at_batch "$newer" "$live_fri"
for phase in drain gene fri evals verify-off resume; do run 0 "$phase" 0; done
expect new
at_batch "$stopped" "$live_fri"; run 0 cleanup 0

next_fri=1111111111111111111111111111111111111111
at_batch "$newer" "$next_fri"; run 0 baseline 0; OLD_G=$newer upload
for phase in stage rehearse drain; do run 0 "$phase" 0; done
third=${ST##*/}
sed -i 's/"guild_connected": true/"guild_connected": false/' "$BATCH_ROOT/data/red/gene-health.json"
refuses resume-old 'old release is not consistent: gene_health'; hold_is "$third"
at_batch "$newer" "$live_fri"; live=${ST##*/}
MOCK_KILL_HOLD='before hold' run 137 rollback-gene 0; journal_has intent:rollback; hold_is "$third"  # a repeat finishes it
run 0 rollback-gene 0; output_has "coding_held $live taken over from $third"; hold_is "$live"
[[ $(as_owner "$GENE_PY" -c 'import sqlite3, sys
print(sqlite3.connect(sys.argv[1]).execute("SELECT count(*) FROM audit WHERE action=\"coding_held\" AND target=? AND detail=?",
      (sys.argv[2], "taken over from "+sys.argv[3])).fetchone()[0])' "$BATCH_ROOT/data/controller/gene.sqlite3" "$live" "$third") == 1 ]] ||
  fail 'no audit row names both batches'
run 0 resume-old 0; hold_is ''
containers=$(sha256sum < "$MOCK/docker.json")
at_batch "$newer" "$next_fri"; refuses gene 'embedded topology check failed'; hold_is ''
run 0 resume-old 1; journal_has resumed_old; hold_is ''
[[ $containers == "$(sha256sum < "$MOCK/docker.json")" ]] || fail 'closing the overtaken batch changed a container'
at_batch "$newer" "$live_fri"; expect old
at_batch "$OLD_G" 2222222222222222222222222222222222222222; prep; fourth=${ST##*/}
at_batch "$newer" "$live_fri"; refuses rollback-gene "coding is held by another batch, $fourth"; hold_is "$fourth"
not_closed_beside_another_fri; hold_is "$fourth"
finish
