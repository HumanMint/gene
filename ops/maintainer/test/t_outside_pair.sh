# shellcheck shell=bash
# Live state outside the recorded pair (a third Gene release appeared): rollback refuses and changes
# nothing: Fri and Red keep running (docker.json). A batch that only drained refuses to switch or to close, and goes on
# once the old release is back.
. "$(dirname "$0")/common.sh"
third_gene() { sed -i "s/^GENE_RELEASE_SHA=.*/GENE_RELEASE_SHA=$(printf 'a%.0s' {1..40})/" "$BATCH_ROOT/release.env"; }
prep
refuses() {  # text: the drained batch neither switches nor closes
  run 1 gene 1; output_has "$1"; journal_lacks gene_attempted
  run 1 resume-old 1; output_has "$1"; journal_lacks intent:services_old; journal_lacks resumed_old
}
cp -p "$BATCH_ROOT/release.env" "$MOCK/gene.env"; third_gene
refuses 'embedded topology check failed'
cp -p "$MOCK/gene.env" "$BATCH_ROOT/release.env"
cp -p "$BATCH_FRI_ROOT/release.env" "$MOCK/fri.env"  # the same Gene, with another Fri pinned
sed -i "s/^FRI_RELEASE_SHA=.*/FRI_RELEASE_SHA=$(printf 'a%.0s' {1..40})/" "$BATCH_FRI_ROOT/release.env"
refuses fri_env
cp -p "$MOCK/fri.env" "$BATCH_FRI_ROOT/release.env"
run 0 gene 1
third_gene
before=$(cd "$MOCK" && sha256sum docker.json units srv/gene/release.env srv/gene/secrets/worker.env srv/fri/release.env srv/fri/release.json)
run 1 rollback-gene 1
output_has 'outside the recorded old/new pair (release.env)'
after=$(cd "$MOCK" && sha256sum docker.json units srv/gene/release.env srv/gene/secrets/worker.env srv/fri/release.env srv/fri/release.json)
[[ $before == "$after" ]] || fail 'the refused rollback changed something'
journal_lacks gene_rolled_back; journal_lacks intent:rollback
finish
