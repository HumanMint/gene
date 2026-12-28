# shellcheck shell=bash
# A dependency change: stage builds a new host environment beside the live one, gene switches to it, fri runs in it, and a
# rollback puts the old one back. It uses the uv in Gene's own tools folder, never another one.
. "$(dirname "$0")/common.sh"
run 0 baseline 0; upload
# A candidate lock different from live; the archive itself remains an exact git archive.
echo '# old lock' >> "$BATCH_ROOT/source/uv.lock"
old_python=$(sha256sum "$BATCH_ROOT/venv/bin/python")
# There is a uv on PATH, but not the host's own.
mv "$BATCH_ROOT/tools/uv" "$MOCK/uv"; mkdir "$BATCH_ROOT/tools/uv"
command -v uv > /dev/null || fail 'the mock has no uv on PATH'
for missing in 'a folder' nothing; do
  run 1 stage 1; output_has "dependency updates need $BATCH_ROOT/tools/uv, which is missing"
  [[ ! -e $MOCK/uv.log && ! -e $BATCH_ROOT/host-venvs/${ST##*/} ]] || fail "$missing at tools/uv, and stage used another uv"
  ! grep -q '^build ' "$MOCK/docker.log" || fail "$missing at tools/uv, and stage built an image"
  rm -df "$BATCH_ROOT/tools/uv"
done
mv "$MOCK/uv" "$BATCH_ROOT/tools/uv"
MOCK_UV_FAIL=1 run 1 stage 2
journal_lacks staged
[[ $(sha256sum "$BATCH_ROOT/venv/bin/python") == "$old_python" ]] || fail 'stage changed live venv'
run 0 stage 2
journal_has host_venv_built
[[ $(wc -l < "$MOCK/uv.log") == 2 ]] || fail 'retry did not rebuild'
[[ $(cat "$BATCH_ROOT/host-venvs/${ST##*/}/lib/python3.11/site-packages/_editable_impl_gene_control.pth") == "$BATCH_ROOT/source/src" ]] || fail 'editable points at staging'
run 0 rehearse 0; run 0 drain 0; run 0 gene 2
[[ $(readlink "$BATCH_ROOT/venv") == "$BATCH_ROOT/host-venvs/${ST##*/}" ]] || fail 'venv not switched'
# Prove fri executes this interpreter, rather than the old stub.
sed -i '/^import os/i open(__import__("os").environ["MOCK"]+"/new-venv-used", "w").close()' "$BATCH_ROOT/host-venvs/${ST##*/}/bin/python"
run 0 fri 2
[[ -f $MOCK/new-venv-used ]] || fail 'fri did not use new venv'
run 0 rollback-gene 2
[[ ! -L $BATCH_ROOT/venv && $(sha256sum "$BATCH_ROOT/venv/bin/python") == "$old_python" ]] || fail 'old venv not restored'
expect old
run 0 rollback-gene 0
run 0 resume-old 0; run 0 cleanup 0
[[ ! -e $BATCH_ROOT/host-venvs/${ST##*/} ]] || fail 'cleanup kept an unused rolled-back environment'
finish
