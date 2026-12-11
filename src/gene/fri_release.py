"""Maintainer-only Fri release coordinator. No Discord endpoint invokes this module.

Only Fri code/config changes on rollback. Current controller state, delivery
receipts and subscription identity are never restored from an older snapshot.
"""

import argparse
import base64
import contextlib
import datetime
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
        self.previous_compose = None
        self.run = self._run
        self.restart_s = None
        self.permitted = lambda: True  # main() checks the maintenance window here, right before the switch

    @staticmethod
    def _run(args):
        result = subprocess.run(args, capture_output=True, text=True, timeout=120)
        if result.returncode:
            raise RuntimeError('Fri release command failed: '+args[0])
        return result.stdout.strip()

    def compose(self, *args, file=None):
        return self.run(['docker', 'compose', '--project-name', 'fri', '--env-file', str(self.env),
                         '-f', str(file or self.compose_file), *args])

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

    # Embedded controller switch (W5): same Gene, and the controller moves into Fri's own process. The batch
    # script journals each step and calls these through its `w5` helper; each is safe to repeat.
    NAMES = ('gene-controller-1', 'gene-red-1', 'fri-runtime-1')
    OLD_URL, NEW_URL = 'http://controller:8787', 'http://embedded-controller:8787'
    FORWARD = ('intent:w5_prepare', 'intent:w5_first_stop', 'done:w5_old_stopped', 'intent:w5_embedded_start',
               'done:w5_embedded_healthy', 'intent:w5_red_rebind', 'done:w5_red_healthy', 'intent:w5_receipt',
               'done:w5_receipt')
    KEYS = {'GENE_RUNTIME_TOKEN', 'GENE_GUILD_ID', 'GENE_OWNER_ID', 'GENE_WORKSHOP_CHANNEL_ID', 'GENE_HISTORY_CHANNEL_ID',
            'GENE_RUNTIME_GUILD_ID', 'FRI_CHANNEL_IDS', 'FRI_HISTORY_CHANNEL_IDS', 'FRI_LEARNING_ROLE_ID',
            'FRI_TEST_GUILD_ID', 'FRI_TEST_CHANNEL_ID', 'GENE_COMMAND_CHANNEL_ID', 'FRI_MEME_CHANNEL_IDS',
            'FRI_STATUS_CONTEXT_CHANNEL_IDS', 'FRI_WEB_SEARCH_ENABLED'}

    def sync(self, path):
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def embedded_input(self):
        """The private embedded.env holds exactly the approved controller settings and the Red token, nothing else."""
        def read(path, keys, private=False):
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW)) as source:
                info = os.fstat(source.fileno())
                if not stat.S_ISREG(info.st_mode) or (private and (info.st_mode & 0o077 or info.st_uid != (self.root/'install.json').stat().st_uid)):
                    raise ValueError('Invalid embedded input permissions')
                values = {}
                for line in source.read().splitlines():
                    key, sep, value = line.partition('=')
                    if not line or line.startswith('#'):
                        continue
                    if key in keys:
                        if not sep or key in values or not re.fullmatch(r'[A-Za-z0-9_.,:/@+\-]*', value):
                            raise ValueError('Invalid embedded input')
                        values[key] = value
                    elif private:
                        raise ValueError('Invalid embedded input key')
                return values
        candidate = read(self.root/'embedded.env', self.KEYS, True)
        controller = read(self.gene/'secrets/controller.env', self.KEYS)
        red = read(self.gene/'secrets/runtime.env', {'GENE_RUNTIME_TOKEN'})
        fri = read(Path(self.config['env_file']), {'GENE_FRI_TOKEN'})
        if (set(candidate) != self.KEYS or any(candidate[k] != controller.get(k, '') for k in self.KEYS)
                or candidate['GENE_RUNTIME_TOKEN'] != red.get('GENE_RUNTIME_TOKEN')
                or len(candidate['GENE_RUNTIME_TOKEN']) < 32 or len(fri.get('GENE_FRI_TOKEN', '')) < 32
                or candidate['GENE_RUNTIME_TOKEN'] == fri['GENE_FRI_TOKEN']):
            raise ValueError('Embedded input does not match approved settings')

    def w5_load(self, stage):
        self.stage = Path(stage).resolve(strict=True)
        self.pins = json.loads((self.stage/'manifest.json').read_bytes())
        self.lines = (self.stage/'journal').read_text().splitlines()
        bundle = self.stage/'w5-original.json'
        self.bundle = json.loads(bundle.read_bytes()) if bundle.is_file() else None

    def w5_authority(self, g, f):
        """The owner file names this exact stage and bundle, and the journal is one forward run, then at most a rollback."""
        owner, bundle = self.root/'w5-owner.json', self.stage/'w5-original.json'
        if any(p.is_symlink() or not p.is_file() for p in (owner, bundle, self.stage/'journal', self.stage/'manifest.json')):
            raise ValueError('Invalid topology owner')
        info, p, lines = owner.stat(), self.pins, self.lines
        digest = hashlib.sha256(bundle.read_bytes()).hexdigest()
        seen = [step for step in self.FORWARD if step in lines]
        stop = lines.index('intent:w5_old_start') if 'intent:w5_old_start' in lines else len(lines)
        if (info.st_mode & 0o077 or info.st_uid != (self.root/'install.json').stat().st_uid
                or json.loads(owner.read_text()) != {'stage': str(self.stage), 'manifest': str(self.stage/'manifest.json'), 'bundle': digest}
                or p.get('w5_original') != digest or p.get('target_topology') != 'embedded'
                or (p['gene'], p['fri'], p['old_gene']) != (g, f, g) or p['old_fri'] == f
                or seen != list(self.FORWARD[:len(seen)]) or not seen or any(lines.count(s) > 1 for s in seen)
                or any(lines.index(s) > stop for s in seen)):
            raise ValueError('Foreign or invalid topology owner')

    def w5_claim(self):
        owner = self.root/'w5-owner.json'
        if os.path.lexists(owner):
            raise ValueError('Topology already owned')
        private_json(owner, {'stage': str(self.stage), 'manifest': str(self.stage/'manifest.json'), 'bundle': self.pins['w5_original']})
        self.sync(self.root)

    def containers(self):
        """Every container as `docker inspect` shows it, by name."""
        ids = self.run(['docker', 'ps', '-a', '-q', '--no-trunc']).split()
        rows = self.run(['docker', 'inspect', '-f', '{{json .}}', *ids]).splitlines() if ids else []
        return {c['Name'].lstrip('/'): c for c in map(json.loads, rows)}

    def w5_scan(self, allow_restarting=False):
        """The three named containers (None when absent). Each is the original or built from a manifest image, and no
        other container may write the controller directory."""
        old, new, ctrl = self.pins['old'], self.pins['new']['fri']['id'], self.bundle['ids']['gene-controller-1']
        rules = {'gene-controller-1': lambda c: (c['Id'], c['Image']) == (ctrl, old['runtime']['id']),
                 'gene-red-1': lambda c: c['Image'] == old['runtime']['id'],
                 'fri-runtime-1': lambda c: c['Image'] in (old['fri']['id'], new)}
        directory, found = self.db.parent.resolve(), self.containers()
        for name, c in found.items():
            writes = any(m['RW'] and m.get('Type') in ('bind', 'volume') and (Path(m['Source']).resolve().is_relative_to(directory)
                         or directory.is_relative_to(Path(m['Source']).resolve())) for m in c['Mounts'])
            if (name in rules and (not rules[name](c) or (c['State']['Restarting'] and not allow_restarting))) or (
                    writes and (name, c['Image']) not in (('gene-controller-1', old['runtime']['id']), ('fri-runtime-1', new))):
                raise ValueError('Unexpected or unclassified container '+name)
        return {name: found.get(name) for name in self.NAMES}

    def w5_isolated(self, c, kind):
        """Exact mounts, and for the controller and embedded Fri the loopback port (and the embedded alias)."""
        data, auth, controller = ((str(p.resolve()), True) for p in (self.data, Path(self.config['auth_dir']), self.db.parent))
        want = {'controller': {'/data': controller}, 'fri': {'/data': data, '/auth': auth},
                'embedded': {'/data': data, '/auth': auth, '/controller-data': controller},
                'red': {'/data': (str((self.gene/'data/red').resolve()), True),
                        '/app/cogs': (str((self.gene/'releases'/self.pins['gene']/'cogs').resolve()), False)}}[kind]
        networks, listen = c['NetworkSettings']['Networks'], [{'HostIp': '127.0.0.1', 'HostPort': '8787'}]
        if ({m['Destination']: (m['Source'], m['RW']) for m in c['Mounts']} != want
                or (kind in ('red', 'embedded') and set(networks) != {self.config['network']})
                or (kind == 'embedded' and 'embedded-controller' not in (networks[self.config['network']].get('Aliases') or []))
                or (kind in ('controller', 'embedded') and c['State']['Running']
                    and (c['NetworkSettings']['Ports'] or {}).get('8787/tcp') != listen)
                or (kind in ('controller', 'embedded') and c['HostConfig']['PortBindings'] != {'8787/tcp': listen})):
            raise ValueError('Container isolation changed: '+kind)

    def w5_url(self, red):
        urls = [e.partition('=')[2] for e in red['Config']['Env'] if e.startswith('GENE_CONTROLLER_URL=')]
        if len(urls) != 1 or urls[0] not in (self.OLD_URL, self.NEW_URL) or red['Config']['Cmd'] != ['python', '-m', 'gene.runtime']:
            raise ValueError('Red role changed')
        return urls[0]

    def w5_prepare(self, live):
        """Capture, or recheck on a retry, the original files, container IDs and Fri slot; the digest pins the bundle."""
        path, p = self.stage/'w5-original.json', self.pins
        settings, base = json.loads(live)['settings'], json.loads((self.stage/'baseline.json').read_bytes())['settings']
        slot = {'present': 'fri_active_sha' in settings, 'value': settings.get('fri_active_sha')}
        if slot != {'present': 'fri_active_sha' in base, 'value': base.get('fri_active_sha')} or (slot['present'] and slot['value'] != p['old_fri']):
            raise ValueError('Active Fri slot changed since baseline')
        inputs = {'gene_compose': self.gene/'source/ops/compose.yml', 'fri_compose': self.compose_file, 'gene_env': self.gene/'release.env',
                  'fri_env': self.env, 'fri_record': self.record, 'fri_install': self.root/'install.json'}
        files = {key: base64.b64encode(file.read_bytes()).decode() for key, file in inputs.items()}
        if self.env.read_bytes() != self.environment(p['old_fri']) or json.loads(self.root.joinpath('install.json').read_bytes()) != self.config:
            raise ValueError('Original Fri configuration changed')
        self.bundle = {'files': files, 'slot': slot, 'ids': {n: c['Id'] for n, c in self.containers().items() if n in self.NAMES}}
        self.w5_settled()
        expected = p.get('w5_original')
        if path.is_symlink() or (expected is not None and not path.exists()):
            raise ValueError('Original bundle is missing or not a regular file')
        if not path.exists():
            private_json(path, self.bundle)  # Never replaced on a retry.
        elif json.loads(path.read_bytes()) != self.bundle:
            raise ValueError('Original bundle or live state changed')
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if expected not in (None, digest):
            raise ValueError('Recorded original bundle changed')
        self.sync(self.stage)
        return digest

    def w5_files(self):
        """The original files from the bundle, and what the switch writes."""
        files = {key: base64.b64decode(value, validate=True) for key, value in self.bundle['files'].items()}
        at = next((line.rpartition(':')[2] for line in self.lines if line.startswith('w5:receipt_at:')), None)
        new = {'fri_env': self.environment(self.pins['fri']), 'fri_record': at and json.dumps(
            {'sha': self.pins['fri'], 'previous': self.pins['old_fri'], 'legacy_sha': None, 'backup': str(self.stage), 'at': int(at)}).encode()}
        return files, new

    def w5_slot(self):
        slot = self.bundle['slot']
        return slot['value'] if slot['present'] else '-'

    def w5_check(self, live, strict=''):
        """Nothing outside the recorded old/new pair has changed (strict: all of it is the new pair)."""
        files, new = self.w5_files()
        for key, path in (('gene_compose', self.gene/'source/ops/compose.yml'), ('fri_compose', self.compose_file),
                          ('gene_env', self.gene/'release.env'), ('fri_install', self.root/'install.json')):
            if path.read_bytes() != files[key]:
                raise ValueError('Original configuration changed')
        settings = json.loads(live)['settings']
        slot = self.bundle['slot']
        allowed = [(True, self.pins['fri'])] if strict else [(slot['present'], slot['value']), (True, self.pins['fri'])]
        for key, path in (('fri_env', self.env), ('fri_record', self.record)):
            if path.read_bytes() not in ([new[key]] if strict else [files[key], new[key]]):
                raise ValueError('Fri files changed')
        if ('fri_active_sha' in settings, settings.get('fri_active_sha')) not in allowed:
            raise ValueError('Fri active slot changed')

    def w5_put(self, what, which):
        """Write the original (old) or switched (new) Fri pins or receipt, once the current ones are one of the two."""
        files, new = self.w5_files()
        for key, path in (('fri_env', self.env), ('fri_record', self.record)):
            if what in (key, 'all'):
                target = files[key] if which == 'old' else new[key]
                if path.read_bytes() not in (files[key], new[key]):
                    raise ValueError('Fri files changed')
                if path.read_bytes() != target:
                    self.write(path, target)
                    self.sync(self.root)

    def w5_up(self, role):
        """Recreate one service on its pinned image: the embedded Fri, Red on the embedded URL, or the old Fri or Red."""
        ops, fri = self.gene/'source/ops', role in ('embedded', 'fri')
        old = self.pins['old']
        image = self.pins['new']['fri']['id'] if role == 'embedded' else old['fri' if fri else 'runtime']['id']
        env = {('FRI' if fri else 'GENE')+'_RUNTIME_IMAGE': image}
        if role == 'embedded':
            env |= {'FRI_EMBEDDED_ENV': str(self.root/'embedded.env'), 'FRI_CONTROLLER_DIR': str(self.db.parent)}
        files = {'embedded': ('fri-compose.yml', 'fri-embedded.yml'), 'fri': ('fri-compose.yml',),
                 'red': ('compose.yml', 'red-embedded.yml'), 'old_red': ('compose.yml',)}[role]
        self.run(['env', *(f'{k}={v}' for k, v in env.items()), 'docker', 'compose', '--project-name', 'fri' if fri else 'gene',
                  '--env-file', str(self.env if fri else self.gene/'release.env'), *(a for f in files for a in ('-f', str(ops/f))),
                  'up', '-d', '--no-deps', '--pull', 'never', '--force-recreate', 'runtime' if fri else 'red'])

    def w5_quiesce(self):
        """Stop every writer (Red and Fri, then the controller) and confirm that none still runs."""
        found = self.w5_scan(allow_restarting=True)
        for name in ('gene-red-1', 'fri-runtime-1', 'gene-controller-1'):
            if found[name] and (found[name]['State']['Running'] or found[name]['State']['Restarting']):
                self.run(['docker', 'stop', found[name]['Id']])
        if any(c and (c['State']['Running'] or c['State']['Restarting']) for c in self.w5_scan().values()):
            raise ValueError('A writer is still running')

    def w5_settled(self):
        """The original pair, or one restored by rollback, is running on the standalone controller."""
        ctrl, red, fri = self.w5_scan().values()
        if not all(c and c['State']['Running'] for c in (ctrl, red, fri)) or fri['Image'] != self.pins['old']['fri']['id'] or self.w5_url(red) != self.OLD_URL:
            raise ValueError('The old pair is not running')
        for c, kind in ((ctrl, 'controller'), (red, 'red'), (fri, 'fri')):
            self.w5_isolated(c, kind)

    def w5_embedded(self, part):
        """The embedded Fri (part 'fri') and Red on its URL (part 'full') run in exactly the manifest's shape."""
        ctrl, red, fri = self.w5_scan().values()
        if not ctrl or ctrl['State']['Running'] or not fri or fri['Image'] != self.pins['new']['fri']['id'] or not fri['State']['Running']:
            raise ValueError('Embedded topology changed')
        self.w5_isolated(fri, 'embedded')
        if part == 'full':
            if not red or not red['State']['Running'] or self.w5_url(red) != self.NEW_URL:
                raise ValueError('Red is not on the embedded controller')
            self.w5_isolated(red, 'red')
        self.run(['curl', '-fsS', '-o', '/dev/null', '-m', '5', 'http://127.0.0.1:8787/health'])

    def w5_restore(self, step, after):
        """One step of putting the old pair back (controller, then Fri, then Red); each waits for its own health."""
        after, old = float(after), self.pins['old']
        ctrl, red, fri = self.w5_scan().values()
        if fri and fri['Image'] == self.pins['new']['fri']['id'] and fri['State']['Running']:
            raise ValueError('The embedded Fri is still running')
        if not ctrl:
            raise ValueError('Old controller is absent')
        if step == 'controller':
            if not ctrl['State']['Running']:
                self.run(['docker', 'start', ctrl['Id']])
            self.w5_isolated(self.container(ctrl['Id']), 'controller')
            return self.w5_controller_health(ctrl['Id'], after)
        if not ctrl['State']['Running']:
            raise ValueError('Old controller needs recovery first')
        if step == 'fri':
            if fri is None or fri['Image'] != old['fri']['id']:
                self.w5_up('fri')
            elif not fri['State']['Running']:
                self.run(['docker', 'start', fri['Id']])
            fri = self.w5_scan()['fri-runtime-1']
            if not fri or not fri['State']['Running'] or fri['Image'] != old['fri']['id']:
                raise ValueError('Old Fri did not start')
            self.w5_isolated(fri, 'fri')
            if not self.healthy(self.pins['old_fri'], after):
                raise ValueError('Old Fri health failed')
            return
        if not fri or not fri['State']['Running'] or fri['Image'] != old['fri']['id']:
            raise ValueError('Old Fri needs recovery first')
        if red is None or self.w5_url(red) == self.NEW_URL:
            if red and red['State']['Running']:
                raise ValueError('Rebound Red is running')
            self.w5_up('old_red')
        elif not red['State']['Running']:
            self.run(['docker', 'start', red['Id']])
        self.w5_settled()

    def container(self, ident):
        return json.loads(self.run(['docker', 'inspect', '-f', '{{json .}}', ident]))

    def w5_controller_health(self, ident, after):
        """A fresh passing health sample since the restore began, and the loopback endpoint answering."""
        deadline = time.monotonic()+120
        while time.monotonic() < deadline:
            c = self.container(ident)
            log = c['State']['Health'].get('Log') or []
            if (c['State']['Running'] and c['State']['Health']['Status'] == 'healthy' and log and log[-1]['ExitCode'] == 0
                    and datetime.datetime.fromisoformat(log[-1]['End']).timestamp() > after):
                return self.run(['curl', '-fsS', '-o', '/dev/null', '-m', '5', 'http://127.0.0.1:8787/health'])
            time.sleep(2)
        raise ValueError('No fresh controller health sample')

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
        # A batch supplies the source it moved aside; standalone releases still
        # have the deployed Gene source in place. Read it before stopping anything.
        previous_compose = Path(self.previous_compose or (before or {}).get('compose') or self.compose_file)
        try:
            old_compose = previous_compose.read_bytes()
        except OSError as exc:
            raise ValueError('Previous Compose missing; restore installed-source/ops/fri-compose.yml '
                             'and pass --previous-compose before retrying; Fri was not stopped') from exc
        target_compose = self.compose_file
        if before and before.get('previous') == sha:
            target_compose = Path(before['backup'])/'installed-source/ops/fri-compose.yml'
            if not target_compose.is_file():
                raise ValueError('Rollback Compose missing; restore installed-source/ops/fri-compose.yml '
                                 'before retrying; Fri was not stopped')
        content = self.environment(sha)
        backup = self.root/'backups'/(str(time.time_ns())+'-'+sha)
        backup.mkdir(parents=True, mode=0o700)
        saved_compose = backup/'installed-source/ops/fri-compose.yml'
        saved_compose.parent.mkdir(parents=True)
        self.write(saved_compose, old_compose)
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
            self.compose('up', '-d', '--no-deps', '--force-recreate', 'runtime', file=target_compose)
            if not self.healthy(sha, started):
                raise RuntimeError('New Fri failed its health checks')
            self.restart_s = time.time() - started
            self.audit(sha, 'deployed')
            private_json(self.record, {'sha': sha, 'previous': before['sha'] if before else None,
                'legacy_sha': legacy_sha, 'backup': str(backup), 'compose': str(target_compose), 'at': time.time()})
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
                    self.compose('up', '-d', '--no-deps', '--force-recreate', 'runtime', file=saved_compose)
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
    parser.add_argument('--previous-compose', type=Path, help='previously deployed Compose from the batch backup')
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
    release.previous_compose = args.previous_compose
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
