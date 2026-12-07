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
        self.run = self._run
        self.restart_s = None
        self.permitted = lambda: True  # main() checks the maintenance window here, right before the switch

    @staticmethod
    def _run(args):
        result = subprocess.run(args, capture_output=True, text=True, timeout=120)
        if result.returncode:
            raise RuntimeError('Fri release command failed: '+args[0])
        return result.stdout.strip()

    def compose(self, *args, image=None):
        command = ['docker', 'compose', '--project-name', 'fri', '--env-file', str(self.env),
                   '-f', str(self.compose_file), *args]
        if image is not None:
            command = ['env', f'FRI_RUNTIME_IMAGE={image}', *command]
        return self.run(command)

    def inventory(self):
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
        return names, ids

    def writer_state(self, name, image_id, container_id=None, *, allow_absent=False):
        """Check a journal-bound writer immediately before a destructive transition."""
        if (not isinstance(name, str) or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]*', name)
                or not isinstance(image_id, str) or not re.fullmatch(r'sha256:[a-f0-9]{64}', image_id)
                or (container_id is not None and (not isinstance(container_id, str)
                    or not re.fullmatch(r'[a-f0-9]{64}', container_id)))
                or type(allow_absent) is not bool):
            raise ValueError('Invalid writer identity')
        names, ids = self.inventory()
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

    def prepare_original(self, path, name, image_id, old_fri, expected_digest=None, fri_image=None, active_slot=None):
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
        identities = {}
        for container, image in (('gene-red-1', image_id), ('fri-runtime-1', fri_image)):
            state, container_id = self.writer_state(container, image)
            if state != 'running':
                raise ValueError('Original container is not running')
            identities[container] = container_id
        bundle = {'files': {key: base64.b64encode(value).decode() for key, value in content.items()},
                  'writer': {'name': name, 'image': image_id, 'id': ident}, 'identities': identities,
                  'fri_image': fri_image, 'active_slot': active_slot}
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

    def w5_record(self, bundle, pins, stage, at, mode, allow_new):
        old = base64.b64decode(bundle['files']['fri_record'], validate=True)
        new = json.dumps({'sha': pins['fri'], 'previous': pins['old_fri'], 'legacy_sha': None, 'backup': str(stage), 'at': at}).encode()
        current = self.record.read_bytes()
        if (mode not in ('check', 'new', 'old', 'require_new') or type(allow_new) is not bool or (mode == 'new' and not allow_new)
                or current not in ((new,) if mode == 'require_new' else (old, new) if allow_new else (old,))):
            raise ValueError('Fri receipt changed')
        target = new if mode == 'new' else old
        if mode not in ('check', 'require_new') and current != target:
            self.write(self.record, target)
            directory = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)

    def w5_inputs(self, bundle, pins, stage, at, allow_receipt, allow_env):
        files = {key: base64.b64decode(value, validate=True) for key, value in bundle['files'].items()}
        unchanged = {'gene_compose': self.gene/'source/ops/compose.yml', 'fri_compose': self.compose_file,
                     'gene_env': self.gene/'release.env', 'fri_install': self.root/'install.json'}
        if any(path.read_bytes() != files[key] for key, path in unchanged.items()):
            raise ValueError('Original configuration changed')
        env = (files['fri_env'], self.environment(pins['fri'])) if allow_env else (files['fri_env'],)
        if self.env.read_bytes() not in env:
            raise ValueError('Fri pins changed')
        self.w5_record(bundle, pins, stage, at, 'check', allow_receipt)

    def w5_restore_env(self, bundle, pins):
        old = base64.b64decode(bundle['files']['fri_env'], validate=True)
        current = self.env.read_bytes()
        if current not in (old, self.environment(pins['fri'])):
            raise ValueError('Fri pins changed')
        if current != old:
            self.write(self.env, old)
            directory = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)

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

    def embedded_isolation(self, ident, *, running=True):
        fmt = '[{{json .Mounts}},{{json .NetworkSettings.Networks}},{{json .NetworkSettings.Ports}}]'
        mounts, networks, ports = json.loads(self.run(['docker', 'inspect', '-f', fmt, ident]))
        expected = {'/data': str(self.data.resolve()), '/auth': str(Path(self.config['auth_dir']).resolve()),
                    '/controller-data': str((self.gene/'data/controller').resolve())}
        if (not isinstance(mounts, list) or len(mounts) != len(expected)
                or {m.get('Destination'): m.get('Source') for m in mounts} != expected
                or not all(m.get('RW') is True for m in mounts)
                or not isinstance(networks, dict) or set(networks) != {self.config['network']}
                or 'embedded-controller' not in (networks[self.config['network']].get('Aliases') or [])
                or (running and ports.get('8787/tcp') != [{'HostIp': '127.0.0.1', 'HostPort': '8787'}])):
            raise ValueError('Embedded Fri isolation changed')

    def embedded_healthy(self, sha, image_id, after):
        state, ident = self.writer_state('fri-runtime-1', image_id)
        if state != 'running':
            raise ValueError('Embedded Fri is not running')
        self.embedded_isolation(ident)
        if not self.healthy(sha, after):
            raise ValueError('Embedded Fri health failed')
        self.run(['curl', '-fsS', '-o', '/dev/null', '-m', '5', 'http://127.0.0.1:8787/health'])
        if self.writer_state('fri-runtime-1', image_id, ident) != ('running', ident):
            raise ValueError('Embedded Fri identity changed')
        return ident

    def red_state(self, pins, urls, ident=None):
        state, ident = self.writer_state('gene-red-1', pins['old']['runtime']['id'], ident)
        fmt = ('[{{json .Config.Cmd}},{{json .Mounts}},{{json .NetworkSettings.Networks}},'
               '{{json (index .Config.Labels "com.docker.compose.project")}},'
               '{{json (index .Config.Labels "com.docker.compose.service")}},'
               '{{json (index .Config.Labels "com.docker.compose.project.config_files")}}]')
        command, mounts, networks, project, service, files = json.loads(self.run(['docker', 'inspect', '-f', fmt, ident]))
        expected = {'/data': str((self.gene/'data/red').resolve()),
                    '/app/cogs': str((self.gene/'releases'/pins['gene']/'cogs').resolve())}
        env = '{{range .Config.Env}}{{if eq (index (split . "=") 0) "GENE_CONTROLLER_URL"}}{{println .}}{{end}}{{end}}'
        selected = self.run(['docker', 'inspect', '-f', env, ident]).splitlines()
        base = str((self.gene/'source/ops/compose.yml').resolve())
        overlay = str((self.gene/'source/ops/red-embedded.yml').resolve())
        url = selected[0].removeprefix('GENE_CONTROLLER_URL=') if len(selected) == 1 else None
        allowed_files = {base, base+','+overlay} if url == 'http://controller:8787' else {base+','+overlay}
        if (command != ['python', '-m', 'gene.runtime'] or (project, service) != ('gene', 'red')
                or not isinstance(mounts, list) or {m.get('Destination'): m.get('Source') for m in mounts} != expected
                or {m.get('Destination'): m.get('RW') for m in mounts} != {'/data': True, '/app/cogs': False}
                or not isinstance(networks, dict) or set(networks) != {self.config['network']}
                or url not in urls or selected != ['GENE_CONTROLLER_URL='+str(url)] or files not in allowed_files):
            raise ValueError('Red role or isolation changed')
        return state, ident, url

    def recovery_classify(self, bundle, pins, allow_new, new_id=None, *, old_start=False, allow_red=False,
                          red_id=None, restore_red=False, restored_id=None):
        names, ids = self.inventory()
        original = {'gene-controller-1': bundle['writer']['id'], **bundle['identities']}
        old_image, fri_image = pins['old']['runtime']['id'], pins['old']['fri']['id']
        for name, ident in original.items():
            if ident in ids and names.get(name) != ident:
                raise ValueError('Original container was renamed')
        if new_id and new_id in ids and names.get('fri-runtime-1') != new_id:
            raise ValueError('Embedded writer was renamed')
        if red_id and red_id in ids and names.get('gene-red-1') != red_id:
            raise ValueError('Rebound Red was renamed')
        if restored_id and names.get('gene-red-1') != restored_id:
            raise ValueError('Restored Red is absent or changed')
        fmt = ('[{{json .Image}},{{json (index .Config.Labels "com.docker.compose.project")}},'
               '{{json (index .Config.Labels "com.docker.compose.service")}},{{json .Mounts}}]')
        controller_dir = self.db.parent.resolve()
        metadata = {}
        for name, ident in names.items():
            image, project, service, mounts = json.loads(self.run(['docker', 'inspect', '-f', fmt, ident]))
            if (not isinstance(image, str) or not re.fullmatch(r'sha256:[a-f0-9]{64}', image)
                    or not all(value is None or isinstance(value, str) for value in (project, service))
                    or not isinstance(mounts, list)):
                raise ValueError('Invalid container metadata')
            metadata[name] = (image, project, service)
            if (image == pins['new']['fri']['id'] or (project, service) == ('fri', 'runtime')) and name != 'fri-runtime-1':
                raise ValueError('Additional plausible Fri writer')
            if (project, service) == ('gene', 'red') and name != 'gene-red-1':
                raise ValueError('Additional plausible Red')
            known = (name == 'gene-controller-1' and ident == original[name]
                     or name == 'fri-runtime-1' and allow_new and image == pins['new']['fri']['id'])
            for mount in mounts:
                if not isinstance(mount, dict) or type(mount.get('RW')) is not bool:
                    raise ValueError('Invalid container mount')
                if mount.get('Type') == 'tmpfs':
                    continue
                source = mount.get('Source')
                if mount.get('Type') not in ('bind', 'volume') or not isinstance(source, str) or not Path(source).is_absolute():
                    raise ValueError('Invalid container mount source')
                path = Path(source).resolve()
                if not known and mount['RW'] and (path.is_relative_to(controller_dir) or controller_dir.is_relative_to(path)):
                    raise ValueError('Unclassified writer has access to the controller database')
        result = {}
        for name in ('gene-controller-1', 'gene-red-1', 'fri-runtime-1'):
            ident = names.get(name)
            if ident is None:
                if not ((name == 'fri-runtime-1' and allow_new)
                        or (name == 'gene-red-1' and not restored_id
                            and ((allow_red and red_id is None) or (old_start and restore_red)))):
                    raise ValueError('Original container is absent or renamed')
                result[name] = ('absent', None, None)
                continue
            if ident == original[name]:
                image = fri_image if name == 'fri-runtime-1' else old_image
            elif (name == 'gene-red-1' and allow_red and
                  (ident == red_id or (not old_start and red_id is None)
                   or (old_start and restore_red and (restored_id is None or ident == restored_id)))):
                image = old_image
            elif (name == 'fri-runtime-1' and allow_new and metadata[name][0] == pins['new']['fri']['id']
                  and (new_id is None or ident == new_id)):
                image = pins['new']['fri']['id']
            elif name == 'fri-runtime-1' and old_start:
                image = fri_image
            else:
                raise ValueError('Unexpected container identity')
            state, checked = self.writer_state(name, image, ident)
            if name == 'gene-controller-1':
                if metadata[name] != (image, 'gene', 'controller'):
                    raise ValueError('Old controller service identity changed')
                self.recovery_controller_isolation(checked, running=state == 'running')
            elif name == 'gene-red-1':
                urls = {'http://controller:8787'}
                if allow_red and checked != original[name]:
                    urls = ({'http://controller:8787'} if old_start and
                            (checked == restored_id or (restore_red and checked != red_id))
                            else {'http://embedded-controller:8787'})
                _, _, url = self.red_state(pins, urls, checked)
                if old_start and url == 'http://embedded-controller:8787' and state != 'stopped':
                    raise ValueError('Rebound Red is running after old-start intent')
            elif image == pins['new']['fri']['id']:
                if metadata[name] != (image, 'fri', 'runtime'):
                    raise ValueError('Embedded Fri service identity changed')
                if old_start and new_id is None:
                    raise ValueError('Unrecorded embedded writer after old-start intent')
                self.embedded_isolation(checked, running=state == 'running')
                if old_start and state != 'stopped':
                    raise ValueError('Embedded writer is running after old-start intent')
            elif name == 'fri-runtime-1' and checked != original[name]:
                if metadata[name][1:] != ('fri', 'runtime'):
                    raise ValueError('Old Fri service identity changed')
                mounts = json.loads(self.run(['docker', 'inspect', '-f', '{{json .Mounts}}', checked]))
                expected = {'/data': str(self.data.resolve()), '/auth': str(Path(self.config['auth_dir']).resolve())}
                if not isinstance(mounts, list) or {m.get('Destination'): m.get('Source') for m in mounts} != expected:
                    raise ValueError('Old Fri mounts changed')
            result[name] = (state, checked, image)
        return result

    def recovery_quiesce(self, bundle, pins, allow_new, new_id=None, journal=None, allow_red=False, red_id=None):
        observed = self.recovery_classify(bundle, pins, allow_new, new_id, allow_red=allow_red, red_id=red_id)
        state, ident, image = observed['fri-runtime-1']
        if ident and image == pins['new']['fri']['id'] and not new_id:
            with open(journal, 'a') as output:
                output.write('w5:embedded:'+ident+'\n')
                output.flush()
                os.fsync(output.fileno())
            new_id = ident
        red = observed['gene-red-1'][1]
        if red is not None and red != bundle['identities']['gene-red-1'] and not red_id:
            with open(journal, 'a') as output:
                output.write('w5:red:'+red+'\n')
                output.flush()
                os.fsync(output.fileno())
            red_id = red
        for name, (state, checked, image) in observed.items():
            if state == 'absent':
                continue
            if state == 'running':
                self.run(['docker', 'stop', checked])
            if self.writer_state(name, image, checked) != ('stopped', checked):
                raise ValueError('Container did not stop')
        controller = bundle['writer']['id']
        if self.writer_state('gene-controller-1', pins['old']['runtime']['id'], controller) != ('stopped', controller):
            raise ValueError('Old writer is not stopped')
        if any(value[0] not in ('stopped', 'absent') for value in
               self.recovery_classify(bundle, pins, allow_new, new_id, allow_red=allow_red, red_id=red_id).values()):
            raise ValueError('A writer is still running')

    def recovery_controller_isolation(self, ident, *, running):
        fmt = '[{{json .Mounts}},{{json .HostConfig.PortBindings}},{{json .NetworkSettings.Ports}}]'
        mounts, configured, effective = json.loads(self.run(['docker', 'inspect', '-f', fmt, ident]))
        expected = str(self.db.parent.resolve())
        ports = {'8787/tcp': [{'HostIp': '127.0.0.1', 'HostPort': '8787'}]}
        if (not isinstance(mounts, list) or len(mounts) != 1 or not isinstance(mounts[0], dict)
                or mounts[0].get('Destination') != '/data'
                or mounts[0].get('Type') != 'bind' or mounts[0].get('Source') != expected or mounts[0].get('RW') is not True
                or configured != ports or (running and effective != ports)):
            raise ValueError('Old controller isolation changed')

    def recovery_controller_health(self, image, ident):
        self.recovery_controller_isolation(ident, running=True)
        observed, deadline = time.time(), time.monotonic()+120
        fmt = ('[{{json .State.Health.Status}},[{{range $i, $sample := .State.Health.Log}}{{if $i}},{{end}}'
               '[{{json $sample.ExitCode}},{{json $sample.End}}]{{end}}]]')
        while time.monotonic() < deadline:
            if self.writer_state('gene-controller-1', image, ident) != ('running', ident):
                raise ValueError('Old controller identity changed')
            status, samples = json.loads(self.run(['docker', 'inspect', '-f', fmt, ident]))
            if not isinstance(samples, list):
                raise ValueError('Invalid controller health log')
            if samples:
                code, ended = samples[-1]
                if type(code) is not int or not isinstance(ended, str):
                    raise ValueError('Invalid controller health sample')
                end = datetime.datetime.fromisoformat(ended)
                if end.utcoffset() is None:
                    raise ValueError('Invalid controller health sample')
                if status == 'healthy' and code == 0 and observed < end.timestamp() <= time.time():
                    self.run(['curl', '-fsS', '-o', '/dev/null', '-m', '5', 'http://127.0.0.1:8787/health'])
                    if self.writer_state('gene-controller-1', image, ident) == ('running', ident):
                        return
            time.sleep(2)
        raise ValueError('No fresh controller health sample')

    def recovery_restore(self, bundle, pins, after, allow_new, new_id=None, allow_red=False, red_id=None, journal=None, step='red'):
        if step not in ('controller', 'fri', 'red'):
            raise ValueError('Invalid recovery step')
        lines = Path(journal).read_text().splitlines()
        restore_red = 'intent:w5_red_restore' in lines
        restored = [line.removeprefix('w5:red_restored:') for line in lines if line.startswith('w5:red_restored:')]
        if len(restored) > 1 or (restored and not restore_red):
            raise ValueError('Invalid restored Red checkpoint')
        restored_id = restored[0] if restored else None
        self.recovery_classify(bundle, pins, allow_new, new_id, old_start=True, allow_red=allow_red, red_id=red_id,
                               restore_red=restore_red, restored_id=restored_id)
        files = {key: base64.b64decode(value, validate=True) for key, value in bundle['files'].items()}
        unchanged = {'gene_compose': self.gene/'source/ops/compose.yml', 'fri_compose': self.compose_file,
                     'gene_env': self.gene/'release.env', 'fri_record': self.record, 'fri_install': self.root/'install.json'}
        if any(path.read_bytes() != files[key] for key, path in unchanged.items()):
            raise ValueError('Original configuration changed')
        if self.env.read_bytes() != files['fri_env']:
            raise ValueError('Fri pins changed')
        for name, ident in (('gene-controller-1', bundle['writer']['id']),):
            state, _ = self.writer_state(name, pins['old']['runtime']['id'], ident)
            if state == 'stopped':
                if step != 'controller':
                    raise ValueError('Old controller needs recovery first')
                self.run(['docker', 'start', ident])
            if self.writer_state(name, pins['old']['runtime']['id'], ident) != ('running', ident):
                raise ValueError('Old controller did not start')
            self.recovery_controller_health(pins['old']['runtime']['id'], ident)
        if step == 'controller':
            return
        names, _ = self.inventory()
        ident = names.get('fri-runtime-1')
        if ident is not None:
            old_id = bundle['identities']['fri-runtime-1']
            if ident == old_id:
                state, _ = self.writer_state('fri-runtime-1', pins['old']['fri']['id'], old_id)
                if state == 'stopped':
                    if step != 'fri':
                        raise ValueError('Old Fri needs recovery first')
                    self.run(['docker', 'start', old_id])
            else:
                image = self.run(['docker', 'inspect', '-f', '{{.Image}}', ident])
                if image == pins['new']['fri']['id']:
                    state, _ = self.writer_state('fri-runtime-1', image, ident)
                    if state != 'stopped':
                        raise ValueError('New Fri is not stopped')
                    self.embedded_isolation(ident, running=False)
                    ident = None
                elif image == pins['old']['fri']['id']:
                    state, _ = self.writer_state('fri-runtime-1', image, ident)
                    mounts = json.loads(self.run(['docker', 'inspect', '-f', '{{json .Mounts}}', ident]))
                    expected = {'/data': str(self.data.resolve()), '/auth': str(Path(self.config['auth_dir']).resolve())}
                    if (not isinstance(mounts, list) or {m.get('Destination'): m.get('Source') for m in mounts} != expected
                            or not all(m.get('RW') is True for m in mounts)):
                        raise ValueError('Old Fri mounts changed')
                    if state == 'stopped':
                        if step != 'fri':
                            raise ValueError('Old Fri needs recovery first')
                        self.run(['docker', 'start', ident])
                else:
                    raise ValueError('Unexpected Fri image')
        if ident is None:
            if step != 'fri':
                raise ValueError('Old Fri needs recovery first')
            if self.run(['docker', 'image', 'inspect', '-f', '{{.Id}}', pins['old']['fri']['tag']]) != pins['old']['fri']['id']:
                raise ValueError('Old Fri image tag changed')
            self.compose('up', '-d', '--no-deps', '--pull', 'never', '--force-recreate', 'runtime',
                         image=pins['old']['fri']['id'])
        state, ident = self.writer_state('fri-runtime-1', pins['old']['fri']['id'])
        if state != 'running' or not self.healthy(pins['old_fri'], after):
            raise ValueError('Old Fri health failed')
        if step == 'fri':
            return
        observed = self.recovery_classify(bundle, pins, allow_new, new_id, old_start=True, allow_red=allow_red,
                                          red_id=red_id, restore_red=restore_red, restored_id=restored_id)
        state, red, _ = observed['gene-red-1']
        url = None
        if state != 'absent':
            checked_state, checked_red, url = self.red_state(
                pins, {'http://controller:8787', 'http://embedded-controller:8787'}, red)
            if (checked_state, checked_red) != (state, red):
                raise ValueError('Red changed during recovery')
        if state == 'absent' or url == 'http://embedded-controller:8787':
            if not allow_red or restored_id or (state != 'absent' and state != 'stopped'):
                raise ValueError('Rebound Red is not stopped')
            if not restore_red:
                with open(journal, 'a') as output:
                    output.write('intent:w5_red_restore\n')
                    output.flush()
                    os.fsync(output.fileno())
            if self.run(['docker', 'image', 'inspect', '-f', '{{.Id}}', pins['old']['runtime']['tag']]) != pins['old']['runtime']['id']:
                raise ValueError('Old Gene image tag changed')
            self.run(['env', 'GENE_RUNTIME_IMAGE='+pins['old']['runtime']['id'],
                      'docker', 'compose', '--project-name', 'gene', '--env-file', str(self.gene/'release.env'),
                      '-f', str(self.gene/'source/ops/compose.yml'), 'up', '-d', '--no-deps', '--pull', 'never',
                      '--force-recreate', 'red'])
            state, red, _ = self.red_state(pins, {'http://controller:8787'})
        if red != bundle['identities']['gene-red-1'] and journal:
            lines = Path(journal).read_text().splitlines()
            if 'intent:w5_red_restore' not in lines:
                raise ValueError('Red replacement lacks restore intent')
            marker = 'w5:red_restored:'+red
            previous = [line for line in lines if line.startswith('w5:red_restored:')]
            if previous and previous != [marker]:
                raise ValueError('Restored Red identity changed')
            if not previous:
                with open(journal, 'a') as output:
                    output.write(marker+'\n')
                    output.flush()
                    os.fsync(output.fileno())
        if state == 'stopped':
            self.run(['docker', 'start', red])
        if self.red_state(pins, {'http://controller:8787'}, red)[0] != 'running':
            raise ValueError('Old Red did not start')
        self.recovery_check(bundle, pins, allow_red=allow_red, red_id=red)

    def recovery_check(self, bundle, pins, *, allow_red=False, red_id=None):
        restored_id = red_id if red_id != bundle['identities']['gene-red-1'] else None
        self.recovery_classify(bundle, pins, True, old_start=True, allow_red=allow_red, red_id=red_id,
                               restore_red=allow_red, restored_id=restored_id)
        for name, image, ident in (('gene-controller-1', pins['old']['runtime']['id'], bundle['writer']['id']),
                                   ('gene-red-1', pins['old']['runtime']['id'], red_id or bundle['identities']['gene-red-1']),
                                   ('fri-runtime-1', pins['old']['fri']['id'], None)):
            state, current = self.writer_state(name, image, ident)
            if state != 'running':
                raise ValueError('Old container is not running')
            if name == 'fri-runtime-1' and current != bundle['identities'][name]:
                mounts = json.loads(self.run(['docker', 'inspect', '-f', '{{json .Mounts}}', current]))
                expected = {'/data': str(self.data.resolve()), '/auth': str(Path(self.config['auth_dir']).resolve())}
                if not isinstance(mounts, list) or {m.get('Destination'): m.get('Source') for m in mounts} != expected:
                    raise ValueError('Old Fri mounts changed')
        self.red_state(pins, {'http://controller:8787'}, red_id)
        self.recovery_controller_health(pins['old']['runtime']['id'], bundle['writer']['id'])
        if not self.healthy(pins['old_fri'], 0):
            raise ValueError('Old Fri health failed')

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
