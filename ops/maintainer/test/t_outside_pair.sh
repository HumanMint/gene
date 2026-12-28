# shellcheck shell=bash
# Live state outside the recorded pair (a third Gene release appeared): rollback refuses and changes
# nothing: Fri and Red keep running (docker.json). A batch that only drained refuses to switch or to close, and goes on
# once the old release is back.
. "$(dirname "$0")/common.sh"
third_gene() { sed -i "s/^GENE_RELEASE_SHA=.*/GENE_RELEASE_SHA=$(printf 'a%.0s' {1..40})/" "$BATCH_ROOT/release.env"; }
prep
cp -p "$BATCH_ROOT/release.env" "$MOCK/release.env"; third_gene
run 1 gene 1; journal_lacks gene_attempted
run 1 resume-old 1
journal_lacks intent:services_old; journal_lacks resumed_old
cp -p "$MOCK/release.env" "$BATCH_ROOT/release.env"
run 0 gene 1
third_gene
before=$(cd "$MOCK" && sha256sum docker.json units srv/gene/release.env srv/gene/secrets/worker.env srv/fri/release.env srv/fri/release.json)
run 1 rollback-gene 1
output_has 'outside the recorded old/new pair (release.env)'
after=$(cd "$MOCK" && sha256sum docker.json units srv/gene/release.env srv/gene/secrets/worker.env srv/fri/release.env srv/fri/release.json)
[[ $before == "$after" ]] || fail 'the refused rollback changed something'
journal_lacks gene_rolled_back; journal_lacks intent:rollback
finish
