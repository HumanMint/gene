# shellcheck shell=bash
# cleanup keeps every image the live release pins, also when a newer release went live after this one and its
# idle worker has no container to protect its image.
. "$(dirname "$0")/common.sh"
release
expect new false up
# A newer release went live after this one; its worker is idle, so no container holds its image.
N=$(printf '4%.0s' {1..40})
python3 - "$MOCK/docker.json" "$N" <<'PY'
import json, sys
path, n = sys.argv[1:3]
d = json.load(open(path))
for repo in ('gene-runtime', 'gene-worker', 'fri-runtime'):
    d['images'][repo+':'+n] = {'id': 'sha256:newer'+repo, 'label': n, 'size': 1000}
json.dump(d, open(path, 'w'))
PY
sed -i "s|^GENE_RUNTIME_IMAGE=.*|GENE_RUNTIME_IMAGE=gene-runtime:$N|" "$BATCH_ROOT/release.env"
sed -i "s|^GENE_WORKER_IMAGE=.*|GENE_WORKER_IMAGE=gene-worker:$N|" "$BATCH_ROOT/secrets/worker.env"
sed -i "s|^FRI_RUNTIME_IMAGE=.*|FRI_RUNTIME_IMAGE=fri-runtime:$N|" "$BATCH_FRI_ROOT/release.env"
run 0 cleanup 4
images=$(python3 -c 'import json, sys; print(" ".join(sorted(json.load(open(sys.argv[1]))["images"])))' "$MOCK/docker.json")
for tag in "gene-runtime:$N" "gene-worker:$N" "fri-runtime:$N"; do
  [[ " $images " == *" $tag "* ]] || fail "cleanup removed $tag, which the live release pins"
done
finish
