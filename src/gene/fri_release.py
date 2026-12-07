"""Maintainer-only Fri release coordinator. No Discord endpoint invokes this module.

Only Fri code/config changes on rollback. Current controller state, delivery
receipts and subscription identity are never restored from an older snapshot.
"""

import argparse
import base64
import contextlib
import fcntl
import hashlib
import json
import os
import re
import sqlite3
import stat
import subprocess
import tarfile
import time
from pathlib import Path

from . import maintenance
from .private_files import private_json


class FriRelease:
    def __init__(self, root=Path('/srv/fri'), gene=Path('/srv/gene')):
        self.root, self.gene = Path(root), Path(gene)
        self.config = json.loads((self.root / 'install.json').read_text())
        required = {'env_file', 'data_dir', 'auth_dir', 'network', 'controller_url', 'legacy_container'}
        if set(self.config) != required or not all(isinstance(v, str) and '\n' not in v and '\r' not in v for v in self.config.values()):
            raise ValueError('Invalid Fri installation configuration')
        for key in ('env_file', 'data_dir', 'auth_dir'):
            if not Path(self.config[key]).is_absolute() or not Path(self.config[key]).exists():
                raise ValueError('Missing private Fri installation path')
        self.data = Path(self.config['data_dir'])
        self.env = self.root / 'release.env'
        self.db = self.gene / 'data/controller/gene.sqlite3'
        self.compose_file = self.gene / 'source/ops/fri-compose.yml'
        self.record = self.root / 'release.json'
        self.run = self._run
        self.restart_s = None
        self.permitted = lambda: True  # main() checks the maintenance window here, right before the switch

    @staticmethod
    def _run(args):
        result = subprocess.run(args, capture_output=True, text=True, timeout=120)
        if result.returncode:
            raise RuntimeError('Fri release command failed: '+args[0])
        return result.stdout.strip()

    def compose(self, *args):
        return self.run(['docker', 'compose', '--project-name', 'fri', '--env-file', str(self.env),
                         '-f', str(self.compose_file), *args])

    def writer_state(self, name, image_id, container_id=None, *, allow_absent=False):
        """Check a journal-bound writer immediately before a destructive transition."""
        if (not isinstance(name, str) or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]*', name)
                or not isinstance(image_id, str) or not re.fullmatch(r'sha256:[a-f0-9]{64}', image_id)
                or (container_id is not None and (not isinstance(container_id, str)
                    or not re.fullmatch(r'[a-f0-9]{64}', container_id)))
                or type(allow_absent) is not bool):
            raise ValueError('Invalid writer identity')
        inventory = self.run(['docker', 'ps', '-a', '--no-trunc', '--format', '[{{json .ID}},{{json .Names}}]'])
        names, ids = {}, set()
        for line in inventory.splitlines():
            row = json.loads(line)
            if not isinstance(row, list) or len(row) != 2:
                raise ValueError('Invalid container inventory')
            ident, recorded_name = row
            if (not isinstance(ident, str) or not re.fullmatch(r'[a-f0-9]{64}', ident)
                    or not isinstance(recorded_name, str)
                    or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]*', recorded_name)
                    or ident in ids or recorded_name in names):
                raise ValueError('Invalid container inventory')
            names[recorded_name] = ident
            ids.add(ident)
        ident = names.get(name)
        if ident is None:
            if allow_absent and container_id not in ids:
                return 'absent'
            raise ValueError('Writer absent or identity changed')
        if container_id is not None and ident != container_id:
            raise ValueError('Writer identity changed')
        fmt = '[{{json .Id}},{{json .Name}},{{json .Image}},{{json .State.Status}},{{json .State.Running}},{{json .State.Restarting}}]'
        state = json.loads(self.run(['docker', 'inspect', '-f', fmt, ident]))
        if (not isinstance(state, list) or len(state) != 6 or state[:3] != [ident, '/'+name, image_id]
                or type(state[4]) is not bool or type(state[5]) is not bool):
            raise ValueError('Invalid or changed writer identity')
        if state[3:] == ['running', True, False]:
            return 'running', ident
        if state[3:] == ['exited', False, False]:
            return 'stopped', ident
        raise ValueError('Writer state is not safe to classify')

    def prepare_original(self, path, name, image_id, old_fri, expected_digest=None):
        """Capture or revalidate the original inputs while both release locks are held."""
        path = Path(path)
        inputs = {'gene_compose': self.gene/'source/ops/compose.yml',
                  'fri_compose': self.compose_file, 'gene_env': self.gene/'release.env',
                  'fri_env': self.env, 'fri_record': self.record, 'fri_install': self.root/'install.json'}
        content = {key: file.read_bytes() for key, file in inputs.items()}
        if (content['fri_env'] != self.environment(old_fri)
                or json.loads(content['fri_install']) != self.config):
            raise ValueError('Original Fri configuration changed')
        state, ident = self.writer_state(name, image_id)
        if state != 'running':
            raise ValueError('Original writer is not running')
        bundle = {'files': {key: base64.b64encode(value).decode() for key, value in content.items()},
                  'writer': {'name': name, 'image': image_id, 'id': ident}}
        if path.is_symlink():
            raise ValueError('Original bundle is not a regular file')
        try:
            original = path.read_bytes()
        except FileNotFoundError:
            if expected_digest is not None:
                raise ValueError('Recorded original bundle is missing') from None
            private_json(path, bundle)  # The caller holds both locks; never replace an existing bundle.
            original = path.read_bytes()
        else:
            if json.loads(original) != bundle:
                raise ValueError('Original bundle or live state changed')
        digest = hashlib.sha256(original).hexdigest()
        if expected_digest is not None and digest != expected_digest:
            raise ValueError('Recorded original bundle changed')
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        return digest

    def embedded_input(self):
        allowed = {'GENE_RUNTIME_TOKEN', 'GENE_GUILD_ID', 'GENE_OWNER_ID', 'GENE_WORKSHOP_CHANNEL_ID',
                   'GENE_HISTORY_CHANNEL_ID', 'GENE_RUNTIME_GUILD_ID', 'FRI_CHANNEL_IDS', 'FRI_HISTORY_CHANNEL_IDS',
                   'FRI_LEARNING_ROLE_ID', 'FRI_TEST_GUILD_ID', 'FRI_TEST_CHANNEL_ID', 'GENE_COMMAND_CHANNEL_ID',
                   'FRI_MEME_CHANNEL_IDS', 'FRI_STATUS_CONTEXT_CHANNEL_IDS'}
        def read(path, keys, private=False):
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd) as source:
                info = os.fstat(source.fileno())
                if not stat.S_ISREG(info.st_mode) or (private and (info.st_mode & 0o077 or info.st_uid != (self.root/'install.json').stat().st_uid)):
                    raise ValueError('Invalid embedded input permissions')
                values = {}
                for line in source:
                    line = line.rstrip('\n')
                    if not line or line.startswith('#'):
                        continue
                    key, sep, value = line.partition('=')
                    if key in keys:
                        if not sep or key in values or not re.fullmatch(r'[A-Za-z0-9_.,:/@+\-]*', value):
                            raise ValueError('Invalid embedded input')
                        values[key] = value
                    elif private:
                        raise ValueError('Invalid embedded input key')
                return values
        candidate = read(self.root/'embedded.env', allowed, True)
        controller = read(self.gene/'secrets/controller.env', allowed)
        red = read(self.gene/'secrets/runtime.env', {'GENE_RUNTIME_TOKEN'})
        fri = read(Path(self.config['env_file']), {'GENE_FRI_TOKEN'})
        if (set(candidate) != allowed or any(candidate[k] != controller.get(k, '') for k in allowed)
                or candidate['GENE_RUNTIME_TOKEN'] != red.get('GENE_RUNTIME_TOKEN')
                or len(candidate['GENE_RUNTIME_TOKEN']) < 32 or len(fri.get('GENE_FRI_TOKEN', '')) < 32
                or candidate['GENE_RUNTIME_TOKEN'] == fri['GENE_FRI_TOKEN']):
            raise ValueError('Embedded input does not match approved settings')

    def environment(self, sha):
        values = {'FRI_RELEASE_SHA': sha, 'FRI_RUNTIME_IMAGE': 'fri-runtime:'+sha,
            'FRI_ENV_FILE': self.config['env_file'], 'FRI_DATA_DIR': self.config['data_dir'],
            'FRI_AUTH_DIR': self.config['auth_dir'], 'FRI_NETWORK': self.config['network'],
            'FRI_CONTROLLER_URL': self.config['controller_url']}
        # Compose interpolation values are never shell instructions. Reject syntax
        # that could be interpreted as additional dotenv values or expansions.
        if any(not re.fullmatch(r'[A-Za-z0-9_./:@+\-]+', value) for value in values.values()):
            raise ValueError('Invalid Fri release environment')
        return ''.join(key+'='+value+'\n' for key, value in values.items()).encode()

    @staticmethod
    def write(path, data):
        temporary = path.with_name(path.name+'.tmp')
        with temporary.open('wb') as output:
            os.fchmod(output.fileno(), 0o600)
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        temporary.replace(path)

    def healthy(self, sha, after, container='fri-runtime-1'):
        deadline, good = time.monotonic()+180, 0
        env = dict(line.split('=', 1) for line in Path(self.config['env_file']).read_text().splitlines()
                   if '=' in line and not line.startswith('#'))
        while time.monotonic() < deadline:
            try:
                value = json.loads((self.data/'fri-health.json').read_text())
                state = json.loads(self.run(['docker', 'inspect', '-f', '{{json .State}}', container]))
                loop = value['agent_heartbeat']
                valid = (value['sha'] == sha and value['at'] > after and time.time()-value['at'] < 30
                    and str(value['guild_id']) == env['GENE_GUILD_ID'] and value['guild_connected']
                    and loop['running'] and not loop['failed'] and state['Running']
                    and state['Health']['Status'] == 'healthy')
            except (OSError, ValueError, KeyError, RuntimeError):
                valid = False
            good = good+1 if valid else 0
            if good >= 4:
                return True
            time.sleep(5)
        return False

    def audit(self, sha, outcome, *, rollback_to=None):
        with sqlite3.connect(self.db, timeout=30) as db:
            db.execute('INSERT INTO audit(at,actor,action,target,detail) VALUES (?,?,?,?,?)',
                (time.time(), 'maintainer:codex', 'fri_release', sha, outcome))
            if outcome == 'deployed':
                db.execute('INSERT INTO settings VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                           ('fri_active_sha', sha))
            elif rollback_to:
                db.execute('INSERT INTO settings VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                           ('fri_active_sha', rollback_to))
            else:
                db.execute("DELETE FROM settings WHERE key='fri_active_sha'")

    def deploy(self, sha):
        if not re.fullmatch('[a-f0-9]{40}', sha):
            raise ValueError('A full reviewed Fri commit is required')
        self.root.mkdir(parents=True, exist_ok=True)
        with (self.root/'release.lock').open('a') as lock:
            os.fchmod(lock.fileno(), 0o600)
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if os.path.lexists(self.root/'w5-owner.json'):
                raise ValueError('Fri topology requires journal-owned recovery')
            return self._deploy(sha)

    def _deploy(self, sha):
        expected = self.run(['docker', 'image', 'inspect', '-f',
            '{{index .Config.Labels "org.opencontainers.image.revision"}}', 'fri-runtime:'+sha])
        if expected != sha:
            raise ValueError('Fri image does not match the reviewed commit')
        before = json.loads(self.record.read_text()) if self.record.exists() else None
        if before is not None and (not isinstance(before, dict)
                or not re.fullmatch('[a-f0-9]{40}', str(before.get('sha', '')))):
            raise ValueError('Invalid Fri release record; reconcile before continuing')
        if before and before['sha'] == sha:
            raise ValueError('This Fri release is already active')
        old_env = self.env.read_bytes() if self.env.exists() else None
        if (before is None) != (old_env is None):
            raise ValueError('Inconsistent Fri release state; reconcile before continuing')
        if before and old_env != self.environment(before['sha']):
            # A killed coordinator can leave the new env beside the previous
            # record. Never turn that partial state into a rollback baseline.
            raise ValueError('Inconsistent Fri release pins; reconcile before continuing')
        content = self.environment(sha)
        backup = self.root/'backups'/(str(time.time_ns())+'-'+sha)
        backup.mkdir(parents=True, mode=0o700)
        private_json(backup/'before.json', before)
        if old_env:
            self.write(backup/'release.env', old_env)
        # Require a valid existing controller; never create a new empty database.
        if not self.db.is_file():
            raise ValueError('Controller database is missing')
        with sqlite3.connect('file:'+str(self.db)+'?mode=ro', uri=True) as db:
            if db.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                raise ValueError('Controller database needs attention')
            active = db.execute("SELECT value FROM settings WHERE key='fri_active_sha'").fetchone()
            if (active[0] if active else None) != (before['sha'] if before else None):
                raise ValueError('Inconsistent controller Fri release; reconcile before continuing')
        legacy = self.config['legacy_container']
        legacy_sha = None
        if not before and legacy:
            health = json.loads((self.data/'fri-health.json').read_text())
            legacy_sha = health['sha']
        if not self.permitted():
            raise RuntimeError('The maintenance window closed before the Fri switch; nothing was changed')
        stopped = False
        try:
            stopped = True  # Even a partially failed stop needs recovery.
            if before:
                self.compose('stop', 'runtime')
            elif legacy:
                self.run(['docker', 'update', '--restart=no', legacy])
                self.run(['docker', 'stop', legacy])
            # Snapshot current receipts for disaster recovery only, never automatic restore.
            with tarfile.open(backup/'fri-data.tar.gz', 'w:gz') as archive:
                archive.add(self.data, arcname='fri')
            (backup/'fri-data.tar.gz').chmod(0o600)
            with sqlite3.connect('file:'+str(self.db)+'?mode=ro', uri=True) as db:
                with sqlite3.connect(backup/'controller.sqlite3') as snapshot:
                    db.backup(snapshot)
            (backup/'controller.sqlite3').chmod(0o600)
            self.write(self.env, content)
            started = time.time()
            self.compose('up', '-d', '--no-deps', '--force-recreate', 'runtime')
            if not self.healthy(sha, started):
                raise RuntimeError('New Fri failed its health checks')
            self.restart_s = time.time() - started
            self.audit(sha, 'deployed')
            private_json(self.record, {'sha': sha, 'previous': before['sha'] if before else None,
                'legacy_sha': legacy_sha, 'backup': str(backup), 'at': time.time()})
            return {'sha': sha, 'backup': str(backup), 'success': True}
        except BaseException:
            recovered = not stopped
            if stopped:
                # Stop a possibly started new singleton before starting the previous one.
                with contextlib.suppress(Exception):
                    self.compose('stop', 'runtime')
                restored = time.time()
                if old_env:
                    self.write(self.env, old_env)
                    self.compose('up', '-d', '--no-deps', '--force-recreate', 'runtime')
                    recovered = self.healthy(before['sha'], restored)
                elif legacy:
                    self.env.unlink(missing_ok=True)
                    self.run(['docker', 'update', '--restart=unless-stopped', legacy])
                    self.run(['docker', 'start', legacy])
                    recovered = self.healthy(legacy_sha, restored, legacy)
                else:
                    self.env.unlink(missing_ok=True)
                    recovered = True  # First installation had no bot to restore.
            self.audit(sha, 'failed; current state preserved; recovered='+str(recovered),
                       rollback_to=before['sha'] if before else None)
            private_json(backup/'failure.json', {'recovered': recovered, 'state_restored': False})
            raise


def recorded(root):
    try:
        return json.loads((Path(root)/'release.json').read_text())
    except (OSError, ValueError):
        return None


def permitted(sha, root, exception):
    """Inside the maintenance window, a rollback to the Fri this one replaced, or the owner's exception."""
    before = recorded(root)
    return (maintenance.is_open() or bool(exception)
            or (isinstance(before, dict) and before.get('previous') == sha))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('sha', help='full maintainer-reviewed Fri commit; earlier compatible SHAs can roll back')
    parser.add_argument('--root', type=Path, default=Path('/srv/fri'))
    parser.add_argument('--gene-root', type=Path, default=Path('/srv/gene'))
    args = parser.parse_args()
    exception = os.environ.get('MAINTENANCE_EXCEPTION', '').strip()
    previous = recorded(args.root)
    before = previous.get('sha') if isinstance(previous, dict) else None
    log = dict(actor=os.environ.get('SUDO_USER') or 'root', trigger='gene.fri_release', reason='Fri release '+args.sha,
               before={'fri': before}, exception=exception)
    if not permitted(args.sha, args.root, exception):
        maintenance.record(args.gene_root/'production-actions.jsonl', 'fri_release', outcome='refused: outside the window',
                           after={'fri': before}, **log)
        raise SystemExit(f'Outside the maintenance window {maintenance.WINDOW}; nothing was changed. '
                         'Only a rollback to the previous Fri runs at any hour.')
    release, started, outcome = FriRelease(args.root, args.gene_root), time.time(), 'failed'
    release.permitted = lambda: permitted(args.sha, args.root, exception)
    try:
        result = release.deploy(args.sha)
        outcome = 'ok'
    finally:
        with contextlib.suppress(Exception):  # The record never decides the release's outcome.
            maintenance.record(args.gene_root/'production-actions.jsonl', 'fri_release', outcome=outcome,
                               after={'fri': (recorded(args.root) or {}).get('sha')}, started=started,
                               restart_s=release.restart_s, **log)
    print(json.dumps(result))


if __name__ == '__main__':
    main()
