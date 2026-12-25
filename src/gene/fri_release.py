"""Fri's installed files and containers, as the maintainer's release script reads, checks and writes them
(ops/maintainer/batch-release.sh). It releases nothing itself, and no Discord endpoint invokes it."""

import json
import os
import re
import stat
import subprocess
from pathlib import Path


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
        self.record = self.root / 'release.json'
        self.run = self._run

    @staticmethod
    def _run(args):
        result = subprocess.run(args, capture_output=True, text=True, timeout=120)
        if result.returncode:
            raise RuntimeError('Fri release command failed: '+args[0])
        return result.stdout.strip()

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

    # The controller runs inside Fri's own process.
    NAMES = ('gene-controller-1', 'gene-red-1', 'fri-runtime-1')
    OLD_URL, NEW_URL = 'http://controller:8787', 'http://embedded-controller:8787'
    KEYS = {'GENE_RUNTIME_TOKEN', 'GENE_GUILD_ID', 'GENE_OWNER_ID', 'GENE_WORKSHOP_CHANNEL_ID', 'GENE_HISTORY_CHANNEL_ID',
            'GENE_RUNTIME_GUILD_ID', 'FRI_CHANNEL_IDS', 'FRI_HISTORY_CHANNEL_IDS', 'FRI_LEARNING_ROLE_ID',
            'FRI_TEST_GUILD_ID', 'FRI_TEST_CHANNEL_ID', 'GENE_COMMAND_CHANNEL_ID', 'FRI_MEME_CHANNEL_IDS',
            'FRI_STATUS_CONTEXT_CHANNEL_IDS', 'FRI_WEB_SEARCH_ENABLED'}

    def w5_load(self, stage):
        """Nothing to load any more. Release scripts up to the one live in December 2026 (8d3e4d4) call this before
        `embedded_input`, in a Fri switch and its rollback, on whichever Gene source is installed."""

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

    def containers(self):
        """Every container as `docker inspect` shows it, by name."""
        ids = self.run(['docker', 'ps', '-a', '-q', '--no-trunc']).split()
        rows = self.run(['docker', 'inspect', '-f', '{{json .}}', *ids]).splitlines() if ids else []
        return {c['Name'].lstrip('/'): c for c in map(json.loads, rows)}

    def w5_isolated(self, c, kind):
        """Exact mounts and network, and for Fri (`embedded`) the loopback port and the embedded alias."""
        data, auth, controller = ((str(p.resolve()), True) for p in (self.data, Path(self.config['auth_dir']), self.db.parent))
        want = {'embedded': {'/data': data, '/auth': auth, '/controller-data': controller},
                'red': {'/data': (str((self.gene/'data/red').resolve()), True),
                        '/app/cogs': (str((self.gene/'releases'/self.pins['gene']/'cogs').resolve()), False)}}[kind]
        networks, listen = c['NetworkSettings']['Networks'], [{'HostIp': '127.0.0.1', 'HostPort': '8787'}]
        if ({m['Destination']: (m['Source'], m['RW']) for m in c['Mounts']} != want
                or set(networks) != {self.config['network']}
                or (kind == 'embedded' and (
                    'embedded-controller' not in (networks[self.config['network']].get('Aliases') or [])
                    or (c['State']['Running'] and (c['NetworkSettings']['Ports'] or {}).get('8787/tcp') != listen)
                    or c['HostConfig']['PortBindings'] != {'8787/tcp': listen}))):
            raise ValueError('Container isolation changed: '+kind)

    def w5_url(self, red):
        urls = [e.partition('=')[2] for e in red['Config']['Env'] if e.startswith('GENE_CONTROLLER_URL=')]
        if len(urls) != 1 or urls[0] not in (self.OLD_URL, self.NEW_URL) or red['Config']['Cmd'] != ['python', '-m', 'gene.runtime']:
            raise ValueError('Red role changed')
        return urls[0]


if __name__ == '__main__':  # Older docs still name this as the way to release Fri.
    raise SystemExit('Release Fri with ops/maintainer/batch-release.sh')
