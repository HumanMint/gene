#!/usr/bin/env python3
"""Set up a new host with the controller inside Fri. Run as root, twice; docs/setup.md has the whole order.

    install_host.py                         write the private files from /srv/gene/upload.env
    install_host.py record <gene> <fri>     once both releases' images are built: create the controller
                                            database and record the two as the live release

It starts no service. An installed host is updated by ops/maintainer/batch-release.sh, never by this.
"""

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from gene.fri_release import FriRelease  # noqa: E402
from gene.private_files import private_json  # noqa: E402

ROOT, FRI_ROOT = Path('/srv/gene'), Path('/srv/fri')
UNITS = ('gene-worker', 'gene-deployer')
RUNTIME_KEYS = ('GENE_GUILD_ID', 'GENE_OWNER_ID', 'GENE_WORKSHOP_CHANNEL_ID', 'GENE_HISTORY_CHANNEL_ID', 'DISCORD_TOKEN',
                'GENE_RUNTIME_TOKEN', 'GENE_HIGHLIGHT_CHANNEL_ID', 'GENE_MEME_SOURCE_CHANNEL_IDS',
                'GENE_HIGHLIGHT_THRESHOLD', 'GENE_PREFIX', 'GENE_AUDIO_HOST', 'GENE_AUDIO_PORT', 'GENE_AUDIO_PASSWORD')
# Runs in the Fri image as the database's owner, so Fri's own code makes the tables.
CREATE_DB = '''
import sqlite3, sys, time
from fri.state.api import create_app
from fri.state.embed import settings_from_env
gene, fri = sys.argv[1:]
settings = settings_from_env()
create_app(settings)
with sqlite3.connect(settings.db) as db:
    if db.execute("SELECT value FROM settings WHERE key='active_sha'").fetchone() != ('',):
        raise SystemExit('this database is not a new one')
    # The first release has none before it, so it is its own previous one.
    db.execute("UPDATE settings SET value=? WHERE key IN ('active_sha','previous_sha')", (gene,))
    db.execute("INSERT INTO settings VALUES ('fri_active_sha', ?)", (fri,))
    db.execute('INSERT INTO audit(at,actor,action,target,detail) VALUES (?,?,?,?,?)',
               (time.time(), 'installer', 'bootstrap', gene, 'first release, with Fri '+fri))
'''


def run(*args):
    result = subprocess.run(args, capture_output=True, text=True)
    if result.returncode:
        raise SystemExit(f'{args[0]} {args[1]} failed:\n{result.stderr.strip()}')
    return result.stdout.strip()


def write(path, text):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as output:
        output.write(text)


def configure():
    upload = ROOT / 'upload.env'
    if (FRI_ROOT / 'install.json').exists():
        raise SystemExit('This host is already installed')
    env = dict(line.split('=', 1) for line in upload.read_text().splitlines()
               if line and not line.startswith('#') and '=' in line)
    if not all(env.get(key) for key in ('GENE_GUILD_ID', 'DISCORD_TOKEN', 'GENE_BOT_ID')):
        raise SystemExit('Complete scripts/configure.py first')
    # Checked before anything is written: embedded_input() takes no other values.
    wrong = [key for key in sorted(FriRelease.KEYS) if not re.fullmatch(r'[A-Za-z0-9_.,:/@+\-]*', env.get(key, ''))]
    if len(env.get('GENE_RUNTIME_TOKEN', '')) < 32 or env['GENE_RUNTIME_TOKEN'] == env.get('GENE_FRI_TOKEN'):
        wrong.append('GENE_RUNTIME_TOKEN')
    if len(env.get('GENE_FRI_TOKEN', '')) < 32:
        wrong.append('GENE_FRI_TOKEN')
    if wrong:
        raise SystemExit('Correct these in upload.env, without spaces or quotes: '+', '.join(wrong)+'. Nothing was written.')
    if any(c in value for value in env.values() for c in ('\r', '\x00')):
        raise ValueError('Environment values must be single lines')
    for relative in ('secrets', 'backups', 'staging'):
        (ROOT / relative).mkdir(exist_ok=True, mode=0o700)
    for relative in ('data/controller', 'data/red', 'data/fri', 'secrets/fri-chatgpt'):
        (ROOT / relative).mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chown(ROOT / relative, 10001, 10001)
    (ROOT / 'releases').mkdir(exist_ok=True)
    (FRI_ROOT / 'backups').mkdir(parents=True, exist_ok=True, mode=0o700)

    def lines(keys):
        return ''.join(f"{key}={env.get(key, '')}\n" for key in keys)
    controller = lines(sorted(FriRelease.KEYS))
    # Fri's controller reads embedded.env; the release script checks it against controller.env.
    write(FRI_ROOT / 'embedded.env', controller)
    write(ROOT / 'secrets/controller.env', controller)
    write(ROOT / 'secrets/runtime.env', lines(RUNTIME_KEYS))
    write(ROOT / 'secrets/worker.env', 'GENE_WORKER_IMAGE=gene-worker:bootstrap\n')
    write(ROOT / 'secrets/fri.env', lines(('GENE_FRI_TOKEN', 'GENE_GUILD_ID', 'GENE_OWNER_ID', 'GENE_WORKSHOP_CHANNEL_ID',
                                               'GENE_BOT_ID', 'GENE_PREFIX'))
          + 'FRI_PRESENCE=invisible\nDISCORD_TOKEN=\n')
    # The old self-maintenance services can't run beside an embedded controller; releases refuse unless both are masked.
    run('systemctl', 'mask', *UNITS)
    write(FRI_ROOT / 'install.json', json.dumps({
        'env_file': str(ROOT / 'secrets/fri.env'), 'data_dir': str(ROOT / 'data/fri'),
        'auth_dir': str(ROOT / 'secrets/fri-chatgpt'), 'network': 'gene_default',
        'controller_url': FriRelease.NEW_URL, 'legacy_container': ''}))
    FriRelease(FRI_ROOT, ROOT).embedded_input()
    upload.unlink()
    print("Private files written. Next: Fri's bot token in secrets/fri.env, model access, and the images.")


def record(gene, fri):
    if not all(re.fullmatch('[0-9a-f]{40}', sha) for sha in (gene, fri)):
        raise SystemExit('Name both releases by their full commit')
    if (FRI_ROOT / 'w5-owner.json').exists():
        raise SystemExit('This host already has a release')
    if (ROOT / 'data/controller/gene.sqlite3').exists():
        raise SystemExit('This host already has a controller database')
    release = FriRelease(FRI_ROOT, ROOT)
    images = {}
    for role, tag, sha in (('runtime', 'gene-runtime:'+gene, gene), ('worker', 'gene-worker:'+gene, gene), ('fri', 'fri-runtime:'+fri, fri)):
        found, label = run('docker', 'image', 'inspect', '-f',
                           '{{.Id}} {{index .Config.Labels "org.opencontainers.image.revision"}}', tag).split(' ', 1)
        if label != sha:
            raise SystemExit(f'{tag} was not built from that commit')
        images[role] = {'tag': tag, 'id': found}
    if not (ROOT / 'releases' / gene / 'cogs').is_dir():
        raise SystemExit("Gene's cogs for this release are missing")
    run('docker', 'run', '--rm', '--network', 'none', '--read-only', '--tmpfs', '/tmp', '--cap-drop', 'ALL',
        '--security-opt', 'no-new-privileges:true', '--env-file', str(ROOT / 'secrets/fri.env'),
        '--env-file', str(FRI_ROOT / 'embedded.env'), '-e', 'GENE_DB=/controller-data/gene.sqlite3',
        '-v', f"{ROOT / 'data/controller'}:/controller-data", images['fri']['id'], 'python', '-c', CREATE_DB, gene, fri)
    release.write(ROOT / 'release.env', f'GENE_ROOT={ROOT}\nGENE_RELEASE_SHA={gene}\nGENE_RUNTIME_IMAGE=gene-runtime:{gene}\n'.encode())
    release.write(ROOT / 'secrets/worker.env', f'GENE_WORKER_IMAGE=gene-worker:{gene}\n'.encode())
    release.write(release.env, release.environment(fri))
    release.write(release.record, json.dumps({'sha': fri, 'previous': None, 'legacy_sha': None, 'backup': None, 'at': time.time()}).encode())
    # The release script finds out where the controller runs from the last batch, so the installation is recorded as one.
    stage = ROOT / f'staging/batch-{gene}-{fri}'
    stage.parent.mkdir(exist_ok=True, mode=0o700)
    stage.mkdir(mode=0o700)
    private_json(stage / 'manifest.json', {'gene': gene, 'fri': fri, 'old_gene': gene, 'old_fri': fri, 'source_topology': 'embedded',
                                           'target_topology': 'embedded', 'old': images, 'new': images})
    write(stage / 'journal', 'intent:embedded_claim\nresumed\n')
    private_json(FRI_ROOT / 'w5-owner.json', {'topology': 'embedded', 'stage': str(stage)})
    print(f'Recorded Gene {gene[:7]} and Fri {fri[:7]} as the live release. Nothing has been started.')


def main(args):
    if os.geteuid() != 0:
        raise SystemExit('Run this installer with sudo on the new host')
    if not args:
        configure()
    elif len(args) == 3 and args[0] == 'record':
        record(*args[1:])
    else:
        raise SystemExit(__doc__)


if __name__ == '__main__':
    main(sys.argv[1:])
