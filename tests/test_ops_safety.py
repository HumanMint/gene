"""Portable checks of the release script's trust checks; full mocks run on Linux."""
import io
import subprocess
import tarfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1]/'ops/maintainer/batch-release.sh'


@pytest.mark.parametrize('commit', ['a'*40, 'b'*40, None])
def test_embedded_archive_identity(tmp_path, commit):
    body = SCRIPT.read_text().split("<<'PYARCHIVE'\n")[1].split('\nPYARCHIVE')[0]
    archive = tmp_path/'source.tar'
    with tarfile.open(archive, 'w', format=tarfile.PAX_FORMAT,
                      pax_headers={'comment': commit} if commit else {}) as tar:
        item = tarfile.TarInfo('synthetic')
        item.size = 1
        tar.addfile(item, io.BytesIO(b'x'))
    result = subprocess.run(['python3', '-c', body, str(archive), 'a'*40], capture_output=True)
    assert (result.returncode == 0) == (commit == 'a'*40)


@pytest.mark.parametrize('units, status', [('ActiveState=inactive UnitFileState=masked', 0),
                                          ('ActiveState=active UnitFileState=masked', 90),
                                          ('ActiveState=inactive UnitFileState=enabled', 90)])
def test_resume_needs_masked_services_and_never_starts_one(units, status):
    text = SCRIPT.read_text()
    functions = ''.join(text[text.index(name+'()'):].split('\n}\n')[0]+'\n}\n' for name in ('w5_masked', 'stay_masked'))
    # Without any service, Docker or database access.
    harness = f'''
log() {{ :; }}
die() {{ exit 90; }}
systemctl() {{
  case $1 in
    show) echo {units} ;;
    *) exit 91 ;;
  esac
}}
'''
    result = subprocess.run(['bash', '-c', harness+functions+'stay_masked'], capture_output=True, text=True)
    assert result.returncode == status, result.stderr
