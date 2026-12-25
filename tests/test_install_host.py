"""scripts/install_host.py sets up a host that the release script accepts. Synthetic paths, no Docker."""
import json
import os
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from gene.fri_release import FriRelease
from scripts import gene_image_retention as retention
from scripts import install_host
from tests.test_maintenance import functions

G, F = 'a' * 40, 'b' * 40
UPLOAD = {'GENE_GUILD_ID': '444', 'GENE_OWNER_ID': '555', 'GENE_WORKSHOP_CHANNEL_ID': '777', 'DISCORD_TOKEN': 'gene-bot',
          'GENE_BOT_ID': '888', 'GENE_PREFIX': '?',           'GENE_RUNTIME_TOKEN': 'r' * 48, 'GENE_FRI_TOKEN': 'f' * 48, 'GENE_WORKER_TOKEN': 'w' * 48}


@pytest.fixture
def new_host(tmp_path, monkeypatch):
    root, fri = tmp_path / 'gene', tmp_path / 'fri'
    root.mkdir()
    (root / 'upload.env').write_text('# local\n' + ''.join(f'{k}={v}\n' for k, v in UPLOAD.items()))
    ran, owned, labels = [], [], {'gene-runtime:' + G: G, 'gene-worker:' + G: G, 'fri-runtime:' + F: F}

    def run(*args):
        ran.append(args)
        return f'sha256:{len(ran):064x} {labels[args[-1]]}' if args[:3] == ('docker', 'image', 'inspect') else ''
    monkeypatch.setattr(install_host, 'ROOT', root)
    monkeypatch.setattr(install_host, 'FRI_ROOT', fri)
    monkeypatch.setattr(install_host, 'run', run)
    monkeypatch.setattr(install_host.os, 'chown', lambda path, *ids: owned.append((path.relative_to(root).as_posix(), *ids)))
    monkeypatch.setattr(install_host.os, 'geteuid', lambda: 0)
    return SimpleNamespace(root=root, fri=fri, ran=ran, owned=owned, labels=labels)


@pytest.fixture
def host(new_host):
    install_host.main([])
    (new_host.root / 'releases' / G / 'cogs').mkdir(parents=True)
    return new_host


def topology(host):
    script = functions('topology_state') + '\ntopology_state'
    return subprocess.run(['bash', '-c', script], capture_output=True, text=True,
                          env={**os.environ, 'ROOT': str(host.root), 'FRI_ROOT': str(host.fri), 'STAGE': str(host.root / 'staging/batch-next')})


def test_each_service_gets_only_its_own_credentials(host):
    files = {path.name: path.read_text() for path in [*(host.root / 'secrets').glob('*.env'), host.fri / 'embedded.env']}
    holds = {value: {name for name, text in files.items() if value in text}
             for value in (UPLOAD['DISCORD_TOKEN'], UPLOAD['GENE_RUNTIME_TOKEN'], UPLOAD['GENE_FRI_TOKEN'], UPLOAD['GENE_WORKER_TOKEN'])}
    assert list(holds.values()) == [{'runtime.env'}, {'runtime.env', 'controller.env', 'embedded.env'}, {'fri.env'}, set()]
    assert all(path.stat().st_mode & 0o077 == 0 for path in [*(host.root / 'secrets').iterdir(), *host.fri.iterdir()])
    assert not (host.root / 'upload.env').exists()
    assert ('systemctl', 'mask', 'gene-worker', 'gene-deployer') in host.ran
    assert host.owned == [(path, 10001, 10001) for path in ('data/controller', 'data/red', 'data/fri', 'secrets/fri-chatgpt')]
    assert {'GENE_BOT_ID=888', 'GENE_PREFIX=?'} <= set(files['fri.env'].splitlines())  # so Fri knows Gene's posts and commands


@pytest.mark.parametrize('value', ['FRI_CHANNEL_IDS=111, 222', 'FRI_CHANNEL_IDS="111,222"', 'GENE_FRI_TOKEN=short', 'GENE_BOT_ID='])
def test_a_value_the_release_script_refuses_is_corrected_before_anything_is_written(new_host, value):
    upload = new_host.root / 'upload.env'
    right = upload.read_text()
    upload.write_text(right + value + '\n')
    with pytest.raises(SystemExit, match='Correct these in upload.env|Complete scripts/configure.py'):
        install_host.main([])
    assert list(new_host.root.iterdir()) == [upload] and not new_host.fri.exists() and not new_host.ran
    upload.write_text(right)
    install_host.main([])


def test_a_recorded_first_release_is_one_the_release_script_and_retention_accept(host):
    install_host.main(['record', G, F])
    assert topology(host).stdout == 'embedded_settled\n'
    release = FriRelease(host.fri, host.root)
    release.embedded_input()
    assert release.env.read_bytes() == release.environment(F)
    assert (host.root / 'release.env').read_text() == (
        f'GENE_ROOT={host.root}\nGENE_RELEASE_SHA={G}\nGENE_RUNTIME_IMAGE=gene-runtime:{G}\n')
    assert (host.root / 'secrets/worker.env').read_text() == f'GENE_WORKER_IMAGE=gene-worker:{G}\n'
    record, = retention.batch_records(host.root)
    assert not retention.in_flight(record) and not retention.unfinished(record) and not record['live']
    assert json.loads((host.fri / 'release.json').read_text())['sha'] == F


def test_the_installer_never_replaces_an_installation(host):
    (host.root / 'upload.env').write_text('GENE_GUILD_ID=1\nDISCORD_TOKEN=2\n')
    with pytest.raises(SystemExit, match='already installed'):
        install_host.main([])
    install_host.main(['record', G, F])
    with pytest.raises(SystemExit, match='already has a release'):
        install_host.main(['record', G, F])


def test_an_image_from_another_commit_is_not_recorded(host):
    host.labels['fri-runtime:' + F] = 'c' * 40
    with pytest.raises(SystemExit, match='not built from that commit'):
        install_host.main(['record', G, F])
    assert not (host.root / 'release.env').exists() and topology(host).stdout == 'separate\n'


def test_a_record_that_stopped_halfway_can_be_repeated_as_the_guide_says(host, monkeypatch):
    def stop(*_):
        raise OSError('disk full')
    with monkeypatch.context() as patch, pytest.raises(OSError):
        patch.setattr(install_host, 'private_json', stop)
        install_host.main(['record', G, F])
    shutil.rmtree(host.root / 'staging')
    install_host.main(['record', G, F])
    assert topology(host).stdout == 'embedded_settled\n'


def test_a_host_with_a_controller_database_is_refused_before_a_container_opens_it(host):
    (host.root / 'data/controller/gene.sqlite3').touch()
    ran = len(host.ran)
    with pytest.raises(SystemExit, match='already has a controller database'):
        install_host.main(['record', G, F])
    assert len(host.ran) == ran


def test_a_failed_command_says_why(capfd):
    with pytest.raises(SystemExit, match='the reason'):
        install_host.run('sh', '-c', 'echo the reason >&2; exit 1')
