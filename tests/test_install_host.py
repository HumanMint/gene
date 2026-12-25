"""scripts/install_host.py sets up a host that the release script accepts. Synthetic paths, no Docker."""
import json
import os
import subprocess
from types import SimpleNamespace

import pytest

from gene.fri_release import FriRelease
from scripts import gene_image_retention as retention
from scripts import install_host
from tests.test_maintenance import functions

G, F = 'a' * 40, 'b' * 40
UPLOAD = {'GENE_GUILD_ID': '444', 'GENE_OWNER_ID': '555', 'GENE_WORKSHOP_CHANNEL_ID': '777', 'DISCORD_TOKEN': 'gene-bot',
          'GENE_RUNTIME_TOKEN': 'r' * 48, 'GENE_FRI_TOKEN': 'f' * 48, 'GENE_WORKER_TOKEN': 'w' * 48}


@pytest.fixture
def host(tmp_path, monkeypatch):
    root, fri = tmp_path / 'gene', tmp_path / 'fri'
    root.mkdir()
    (root / 'upload.env').write_text('# local\n' + ''.join(f'{k}={v}\n' for k, v in UPLOAD.items()))
    ran, labels = [], {'gene-runtime:' + G: G, 'gene-worker:' + G: G, 'fri-runtime:' + F: F}

    def run(*args):
        ran.append(args)
        return f'sha256:{len(ran):064x} {labels[args[-1]]}' if args[:3] == ('docker', 'image', 'inspect') else ''
    monkeypatch.setattr(install_host, 'ROOT', root)
    monkeypatch.setattr(install_host, 'FRI_ROOT', fri)
    monkeypatch.setattr(install_host, 'run', run)
    monkeypatch.setattr(install_host.os, 'chown', lambda *_: None)
    monkeypatch.setattr(install_host.os, 'geteuid', lambda: 0)
    install_host.main([])
    (root / 'releases' / G / 'cogs').mkdir(parents=True)
    return SimpleNamespace(root=root, fri=fri, ran=ran, labels=labels)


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


def test_a_recorded_first_release_is_one_the_release_script_and_retention_accept(host):
    install_host.main(['record', G, F])
    assert topology(host).stdout == 'embedded_settled\n'
    release = FriRelease(host.fri, host.root)
    release.embedded_input()
    assert release.env.read_bytes() == release.environment(F)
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
