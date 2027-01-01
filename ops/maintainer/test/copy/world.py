"""Sets up the copy: Gene, Fri and the installer as docs/setup.md and docs/operations.md install them, on a throwaway
GitHub machine, with made-up data. It takes the real paths and ports, so it refuses to run anywhere else.

    world.py <Gene checkout> <Fri checkout>"""

import json
import os
import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE, TEST = Path(__file__).resolve().parent, Path('/srv/test')
ROOT, FRI_ROOT, INSTALLER = Path('/srv/gene'), Path('/srv/fri'), Path('/opt/gene-installer')
REPO = TEST/'gene.git'
IDENTITY = {f'GIT_{who}_{what}': value for who in ('AUTHOR', 'COMMITTER') for what, value in (
    ('NAME', 'test'), ('EMAIL', 'test@example.invalid'))}
END = "if __name__ == '__main__':\n    main()\n"


def run(*args, **options):
    result = subprocess.run([str(arg) for arg in args], **{'capture_output': True, 'text': True} | options)
    if result.returncode:
        raise SystemExit(f'{" ".join(map(str, args[:4]))} failed:\n{(result.stderr or "")[-3000:]}')
    return result.stdout.strip() if options.get('text', True) else result.stdout


def git(repo, *args, **options):
    return run('git', '-C', repo, *args, **options)


def show(repo, sha, path):
    return git(repo, 'show', f'{sha}:{path}', text=False).decode()


def commit(repo, base, files, message='A test change'):
    """One commit on `base` with these files changed, made without a checkout."""
    index = {'env': os.environ | IDENTITY | {'GIT_INDEX_FILE': str(TEST/'index')}}
    git(repo, 'read-tree', base, **index)
    for path, text in files.items():
        blob = git(repo, 'hash-object', '-w', '--stdin', input=text)
        git(repo, 'update-index', '--add', '--cacheinfo', f'100644,{blob},{path}', **index)
    sha = git(repo, 'commit-tree', git(repo, 'write-tree', **index), '-p', base, '-m', message, **index)
    git(repo, 'update-ref', f'refs/heads/test-{sha}', sha)  # GitHub keeps every commit of a pull request.
    return sha


def versions(gene, fri):
    """The two live versions: what is under test, plus the starters without Discord."""
    TEST.mkdir()
    for name, source in (('gene', gene), ('fri', fri)):
        run('git', 'init', '-q', '--bare', TEST/f'{name}.git')
        git(TEST/f'{name}.git', 'fetch', '-q', source, 'HEAD:refs/heads/main')
    runtime, main = show(REPO, 'main', 'src/gene/runtime.py'), show(TEST/'fri.git', 'main', 'src/fri/fri.py')
    if not (runtime.endswith(END) and main.endswith(END)):
        raise SystemExit("Gene or Fri starts another way now; the copy's starters no longer fit")
    return commit(REPO, 'main', {
        'src/gene/without_discord.py': (HERE/'without_discord.py').read_text(),
        'src/gene/runtime.py': runtime.removesuffix(END)+END.replace(
            '    main()', '    from .without_discord import start\n    start(main)')}), commit(TEST/'fri.git', 'main', {
        'src/fri/without_discord.py': (HERE/'fri_without_discord.py').read_text(),
        'src/fri/fri.py': main+'from .without_discord import main  # noqa: E402, F811\n'})


def compose(project, *args):
    source, extra = ROOT/'source/ops', {}
    files = ('compose.yml', 'red-embedded.yml') if project == 'gene' else ('fri-compose.yml', 'fri-embedded.yml')
    if project == 'fri':
        extra = {'FRI_EMBEDDED_ENV': str(FRI_ROOT/'embedded.env'), 'FRI_CONTROLLER_DIR': str(ROOT/'data/controller')}
    env = (ROOT if project == 'gene' else FRI_ROOT)/'release.env'
    run('docker', 'compose', '--project-name', project, '--env-file', env, '-f', source/files[0], '-f', source/files[1],
        *args, env=os.environ | extra)


def wait(what, ready, seconds=180):
    until = time.monotonic()+seconds
    while not ready():
        if time.monotonic() > until:
            raise SystemExit(f'{what} did not come in {seconds} seconds')
        time.sleep(1)


def fresh(path):
    try:
        health = json.loads(path.read_text())
        return time.time()-health['at'] < 15 and health['guild_connected']
    except (OSError, ValueError):
        return False


def install(live, fri_live):
    for root, repo, sha in ((ROOT, REPO, live), (FRI_ROOT, TEST/'fri.git', fri_live)):
        (root/'source').mkdir(parents=True)
        run('tar', '-x', '-C', root/'source', input=git(repo, 'archive', sha, text=False), text=False)
    tokens = {name: 'test-'+secrets.token_hex(24) for name in ('GENE_RUNTIME_TOKEN', 'GENE_FRI_TOKEN', 'FRI_WORKER_TOKEN')}
    settings = {'GENE_GUILD_ID': '100', 'GENE_OWNER_ID': '200', 'GENE_BOT_ID': '400', 'GENE_WORKSHOP_CHANNEL_ID': '300',
                'GENE_HIGHLIGHT_CHANNEL_ID': '301', 'GENE_MEME_SOURCE_CHANNEL_IDS': '300', 'GENE_HIGHLIGHT_THRESHOLD': '5',
                'GENE_PREFIX': '!', 'DISCORD_TOKEN': 'test-not-a-token'} | tokens
    (ROOT/'upload.env').write_text(''.join(f'{key}={value}\n' for key, value in settings.items()))
    run('python3', ROOT/'source/scripts/install_host.py')
    with (ROOT/'secrets/fri.env').open('a') as env:
        env.write(f'FRI_WORKER_TOKEN={tokens["FRI_WORKER_TOKEN"]}\n')  # The coding worker's; the copy has none running.
    (ROOT/'secrets/audio.yml').write_text(json.dumps({'server': {'port': 2333}, 'lavalink': {'server': {'password': 'test'}}}))
    for path in (ROOT/'secrets/audio.yml', ROOT/'secrets/fri.env'):
        path.chmod(0o600)
    # Three images and the host's own Python environment, side by side.
    (ROOT/'tools').mkdir(mode=0o755)
    shutil.copy(shutil.which('uv'), ROOT/'tools/uv')
    build = ['docker', 'build', '-q', '-f']
    jobs = [subprocess.Popen(list(map(str, args)), **options) for args, options in (
        *(([*build, ROOT/'source/ops/Dockerfile', '--target', target, '--label', f'org.opencontainers.image.revision={live}',
            '-t', f'gene-{target}:{live}', ROOT/'source'], {}) for target in ('runtime', 'worker')),
        ([*build, FRI_ROOT/'source/ops/Dockerfile', '--build-arg', f'FRI_RELEASE_SHA={fri_live}',
          '-t', f'fri-runtime:{fri_live}', FRI_ROOT/'source'], {}),
        ([ROOT/'tools/uv', 'sync', '-q', '--frozen', '--no-dev', '--no-default-groups', '--extra', 'red'],
         {'cwd': ROOT/'source', 'env': os.environ | {'UV_PROJECT_ENVIRONMENT': str(ROOT/'venv')}}))]
    if any([job.wait() for job in jobs]):
        raise SystemExit('a build failed')
    shutil.copytree(ROOT/'source/cogs', ROOT/'releases'/live/'cogs')
    run(ROOT/'venv/bin/python', ROOT/'source/scripts/install_host.py', 'record', live, fri_live)
    (TEST/'players').write_text('0 0\n')
    run('docker', 'tag', f'gene-runtime:{live}', 'test-audio:1')
    run('docker', 'run', '-d', '--name', 'gene-audio-node-1', '--network', 'none', '-v', f'{TEST}/players:/test/players:ro',
        '-v', f'{HERE}/audio.py:/audio.py:ro', 'test-audio:1', 'python', '/audio.py')
    compose('gene', 'create', 'red')
    compose('fri', 'up', '-d', 'runtime')
    wait("Fri's health", lambda: fresh(ROOT/'data/fri/fri-health.json'))
    compose('gene', 'up', '-d', 'red')
    wait("Gene's health", lambda: fresh(ROOT/'data/red/gene-health.json'))


def install_installer():
    """As docs/operations.md says, with a folder in front of the service's path that lets a case hold it (hold.sh)."""
    source = ROOT/'source'
    (INSTALLER/'gene').mkdir(parents=True)
    for name in ('fix_installer.py', 'batch-release.sh'):
        shutil.copy(source/'ops/maintainer'/name, INSTALLER)
    for name in ('__init__', 'policy', 'privacy', 'repair_policy', 'reviews'):
        shutil.copy(source/f'src/gene/{name}.py', INSTALLER/'gene')
    units = Path('/etc/systemd/system')
    for name in ('fix-installer.service', 'fix-installer.timer'):
        shutil.copy(source/'ops/maintainer'/name, units)
    (units/'test-backup.service').write_text('[Service]\nType=oneshot\nExecStart=/usr/bin/sleep 3600\n')
    (units/'fix-installer.service.d').mkdir()
    (units/'fix-installer.service.d/test.conf').write_text(
        f'[Service]\nEnvironment=PATH={TEST}/bin:/usr/sbin:/usr/bin:/sbin:/bin PROBE_WINDOW=120\n')
    (TEST/'bin').mkdir()
    (TEST/'hold').mkdir()
    for name in ('docker', 'python3', 'sync'):
        shutil.copy(HERE/'hold.sh', TEST/'bin'/name)
    run('systemctl', 'daemon-reload')


def install_github():
    """The real names lead to github.py from here on, and this machine trusts its certificate."""
    run('openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '2', '-subj', '/CN=test-github', '-addext',
        'subjectAltName=DNS:github.com,DNS:api.github.com', '-keyout', TEST/'github.key', '-out', TEST/'github.crt')
    shutil.copy(TEST/'github.crt', '/usr/local/share/ca-certificates/test-github.crt')
    run('update-ca-certificates')
    (TEST/'github.json').write_text('{"pulls": {}, "runs": []}')
    with open('/etc/hosts', 'a') as hosts:
        hosts.write('127.0.0.1 github.com api.github.com\n')
    Path('/etc/systemd/system/test-github.service').write_text(
        f'[Service]\nExecStart=/usr/bin/python3 {HERE}/github.py {TEST}\n')
    run('systemctl', 'daemon-reload')
    run('systemctl', 'start', 'test-github')


if __name__ == '__main__':
    if os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted' or ROOT.exists():
        raise SystemExit('Only a fresh GitHub-hosted machine may become the copy')
    live, fri_live = versions(*sys.argv[1:3])
    install(live, fri_live)
    install_installer()
    install_github()
    print(f'The copy runs Gene {live[:7]} and Fri {fri_live[:7]}')
