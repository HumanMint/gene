"""Puts a proven repair of Gene live after Fri's own yes to its exact commit, and takes it back when Gene breaks
(since 2026-12-31). A root timer starts it; docs/operations.md says how to install, stop and undo it.

It runs from its own folder with its own copies of batch-release.sh and the scope rules, so no fix changes what checks
it. Unfinished work comes before every rule that could delay it. It prints one line per decision, no member content."""

import contextlib
import datetime as dt
import fcntl
import json
import os
import re
import shutil
import subprocess
import time
import urllib.request
from pathlib import Path

from gene.policy import SHA, git
from gene.privacy import source_has_credentials
from gene.repair_policy import authorized, digest, environment_reads, validate_repair_commit

HERE, STATE = Path(__file__).resolve().parent, Path('/var/lib/gene-installer')
ROOT, FRI_ROOT = Path('/srv/gene'), Path('/srv/fri')
REPO, RED = 'HumanMint/gene', 'gene-red-1'
# settings.json beside this file must name the backup's services (an unknown one holds every switch) and may change the
# rest. Times are in seconds.
DEFAULTS = {'backup_units': ['not-named.service'], 'closed_hours': ['04:00', '05:30'], 'free_gb': 20, 'foreign_batch': 6*3600,
            'watch': 600, 'sample': 30, 'rollback_again': 1800}
CHECKS_ON = 'reply checks are not off'  # verify-off's words
SANDBOX = ['docker', 'run', '--rm', '--network=none', '--read-only', '--cap-drop=ALL', '--security-opt=no-new-privileges']
# The coding worker's marks of a real failure and a real pass: exit code, what pytest must say, what it may not say.
FAILED = 1, r'\b[1-9][0-9]* failed\b', r'\b[0-9]+ errors?\b|no tests ran|ERROR collecting'
PASSED = 0, r'\b[1-9][0-9]* passed\b', r'\b[0-9]+ (skipped|xfailed|xpassed)\b'
# Both run as the database's owner in a container, so no root SQLite client leaves files the controller can't open.
READ = '''import json, sqlite3
with sqlite3.connect('file:/data/gene.sqlite3?mode=ro', uri=True, timeout=30) as db:
    db.row_factory = sqlite3.Row
    def one(query, *values):
        row = db.execute(query, values).fetchone()
        return dict(row) if row else {}
    rows = db.execute("SELECT * FROM repair_decisions WHERE state='yes' ORDER BY at").fetchall() if one(
        "SELECT 1 FROM sqlite_master WHERE name='repair_decisions'") else []
    print(json.dumps({'rows': [{'row': dict(row), 'job': one('SELECT * FROM jobs WHERE id=?', row['job_id']),
                                'record': one('SELECT * FROM repair_jobs WHERE job_id=?', row['job_id'])} for row in rows],
        'reply_checks': one("SELECT 1 WHERE EXISTS (SELECT 1 FROM agent_state WHERE key='config' AND "  # As verify-off asks.
                            "json_extract(value,'$.reply_check_enabled')) OR EXISTS "
                            "(SELECT 1 FROM fri_reply_check_runs WHERE model IS NOT 'look back')"),
        **{row['key']: row['value'] for row in db.execute("SELECT key,value FROM settings "
           "WHERE key IN ('active_sha','paused','release_hold')")}}))'''
WRITE = '''import json, sqlite3, sys, time
new = json.loads(sys.argv[1])
db = sqlite3.connect('/data/gene.sqlite3', timeout=30, isolation_level=None)
db.execute('BEGIN IMMEDIATE')
was = db.execute('SELECT state FROM repair_decisions WHERE job_id=? AND sha IS ?', (new['job'], new['sha'])).fetchone()
if was == (new['state'],) or new['state'] == 'refused' and was != ('yes',):
    sys.exit()  # Written before, or Fri ended it.
db.execute('UPDATE repair_decisions SET state=:state,reason=COALESCE(:reason,reason),restart_s=:seconds '
           'WHERE job_id=:job AND sha IS :sha', new)
if new['state'] == 'taken_back':
    db.execute("INSERT INTO settings VALUES ('paused','true') ON CONFLICT(key) DO UPDATE SET value=excluded.value")
db.execute('INSERT INTO audit(at,actor,action,target,detail) VALUES (?,?,?,?,?)',
           (time.time(), 'installer', 'repair_'+new['state'], new['job'], new['sha'] or ''))
db.execute('COMMIT')'''


class Wait(Exception):
    """Not now. The next run looks again."""


class Refuse(Exception):
    """It won't go live by itself. The text is for the owner."""


def settings():
    try:
        return DEFAULTS | json.loads((HERE/'settings.json').read_text())
    except (OSError, ValueError):
        return DEFAULTS  # Enough for a way back. A new switch needs the backup's services.


def run(*args, timeout=120, **options):
    return subprocess.run([str(arg) for arg in args], capture_output=True, text=True, errors='replace', timeout=timeout,
                          **(options if 'input' in options else options | {'stdin': subprocess.DEVNULL}))


def save(state):
    (STATE/'state.tmp').write_text(json.dumps(state))
    run('sync', STATE/'state.tmp', check=True)
    os.replace(STATE/'state.tmp', STATE/'state.json')
    run('sync', STATE, check=True)


def pin(path, key):
    return dict(line.split('=', 1) for line in path.read_text().splitlines() if '=' in line)[key]


def database(code, *args):
    data = ROOT/'data/controller'
    owner = data.stat()  # Its own container could put a link in the file's place, but not in the folder's.
    result = run(*SANDBOX, '-i', '--tmpfs=/tmp', f'--user={owner.st_uid}:{owner.st_gid}', '-v', f'{data}:/data',
                 pin(ROOT/'release.env', 'GENE_RUNTIME_IMAGE'), 'python', '-', *args, input=code)
    if result.returncode:
        raise Wait("Fri's database gave no answer")
    return result.stdout


def write(state, job, sha, reason=None, seconds=None):
    database(WRITE, json.dumps({'state': state, 'job': job, 'sha': sha, 'reason': reason, 'seconds': seconds}))
    print(f'Fix {job}: {state}'+(f' ({reason})' if reason else ''))


@contextlib.contextmanager
def locked(path, busy='another release command is running'):
    with open(path, 'a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Wait(busy) from None
        yield


def step(a, phase, **options):
    """One phase of the release script. Only `playing` ends with 3. A fix that can't be built or rehearsed is refused."""
    with locked(ROOT/'batch-release.lock'):
        pass  # Busy is no failure of this phase.
    result = run('bash', HERE/'batch-release.sh', phase, a['sha'], a['fri'], timeout=None, env=os.environ | {
        'BATCH_TRIGGER': 'fri-fix', 'BATCH_ATTEMPT': str(a['number'])} | options)
    if result.returncode:
        said = [line for line in result.stderr.splitlines() if line.startswith(('FAIL: ', 'REFUSED: ', CHECKS_ON))]
        text = f'{phase} did not finish. '+' '.join(said[-1:])
        if phase in ('stage', 'rehearse') and 'another batch-release command' not in text:
            print(text)
            raise Refuse("it couldn't be built and tried out.")
        raise Wait('a song is playing' if result.returncode == 3 else text)


def stage(a):
    return ROOT/'staging'/f'batch-{a["sha"]}-{a["fri"]}-{a["number"]}'


def journal(folder):
    return (folder/'journal').read_text().splitlines() if (folder/'journal').exists() else []


def remove(folder):
    with locked(ROOT/'batch-release.lock'), contextlib.suppress(FileNotFoundError):
        shutil.rmtree(folder)


def red():
    shown = run('docker', 'inspect', '-f', '{{json .}}', RED)
    return json.loads(shown.stdout) if shown.returncode == 0 else {'State': {}}


def switch_seconds(a):
    """How long the switch took Gene away, from the release script's action log. The log never decides anything."""
    try:
        rows = [json.loads(line) for line in (ROOT/'production-actions.jsonl').read_text().splitlines()]
        return [row['restart_s'] for row in rows if row.get('stage') == stage(a).name and
                row['action'] == 'batch-release gene'][-1]
    except (OSError, ValueError, LookupError):
        return None


def finish(state, a, marks):
    """Close a fix that passed its ten minutes. False when it can't be closed and has to be taken back."""
    if 'resumed' not in marks:
        step(a, 'fri')
        step(a, 'evals')
        try:
            step(a, 'verify-off')
        except Wait as reason:
            if CHECKS_ON not in str(reason):
                raise
            a['passed'] = False
            save(state)
            return False
    step(a, 'resume')
    write('live', a['job'], a['sha'], seconds=switch_seconds(a))
    step(a, 'cleanup')
    return True


def take_back(a, marks):
    if 'gene_rolled_back' not in marks:
        old, gene = json.loads((stage(a)/'manifest.json').read_text())['old'], red()
        # Each try notes this mark again, and may restart Gene. The switch's own way back counts too.
        tried = (stage(a)/'journal').stat().st_mtime if 'intent:rollback' in marks else 0
        if (gene['State'].get('Running') and gene['Image'] == old['runtime']['id'] and
                0 <= time.time()-tried < settings()['rollback_again']):
            raise Wait("the old Gene runs, but isn't called healthy yet")
        step(a, 'rollback-gene')
    if 'intent:red_stop' in marks:  # Otherwise a song started and Gene never stopped.
        write('taken_back', a['job'], a['sha'])  # Coding goes off before the hold is freed: nothing starts in between.


def recover(state):
    """Bring the recorded attempt to its end. The release script's journal says how far it came."""
    a = state.get('attempt')
    if not a:
        return
    marks = journal(stage(a))
    if 'intent:pause' not in marks:
        remove(stage(a))
    elif not (a.get('passed') and finish(state, a, marks)):
        if 'gene_attempted' in marks:
            take_back(a, marks)
        step(a, 'resume-old')
        step(a, 'cleanup')
        if pin(ROOT/'release.env', 'GENE_RELEASE_SHA') != a['sha']:
            remove(ROOT/'releases'/a['sha'])
    state.update(attempt=None, switches=state.get('switches', [])[-9:]+[time.time()]*('intent:red_stop' in marks))
    save(state)


def quiet(state, seen, a):
    """Raise Wait unless this is a moment for a switch. The song comes last: asking starts a container."""
    limits, now, own = settings(), time.time(), stage(a).name
    if seen.get('paused') == 'true' or seen.get('release_hold') not in (None, '', own) or seen['reply_checks']:
        raise Wait("coding is off or held by a release, or Fri's reply checks are on")  # Those would block the closing.
    from zoneinfo import ZoneInfo
    clock = f'{dt.datetime.fromtimestamp(now, ZoneInfo("America/Los_Angeles")):%H:%M}'
    if limits['closed_hours'][0] <= clock < limits['closed_hours'][1]:
        raise Wait('it is close to the daily backup')
    shown = run('systemctl', 'show', '-p', 'LoadState', '-p', 'ActiveState', '--value', *limits['backup_units'])
    if not limits['backup_units'] or shown.returncode or not set(shown.stdout.split()) <= {'loaded', 'inactive', 'failed'}:
        raise Wait('a backup is running, or its service is unknown')
    for folder in (ROOT/'staging').glob('batch-*'):
        ends = [mark for mark in journal(folder) if mark in ('intent:pause', 'intent:rollback', 'resumed', 'resumed_old')]
        touched = max(path.stat().st_mtime for path in (folder, folder/'journal') if path.exists())
        if folder.name != own and ends[-1:] not in (['resumed'], ['resumed_old']) and now-touched < limits['foreign_batch']:
            raise Wait('another release is open')
    if sum(now-at < 86400 for at in state.get('switches', [])) >= 2:
        raise Wait('two fixes were switched in the last 24 hours')
    docker = run('docker', 'info', '-f', '{{.DockerRootDir}}')
    if docker.returncode or min(shutil.disk_usage(path).free for path in (ROOT, docker.stdout.strip())) < limits['free_gb']*2**30:
        raise Wait('there is too little free disk space')
    step(a | {'sha': pin(ROOT/'release.env', 'GENE_RELEASE_SHA')}, 'playing')


def fits(found, live):
    """Refuse unless the row, its job and the evidence say what the handover with Fri says."""
    row, job = found['row'], found['job']
    try:
        change = json.loads(job['proposal'])
        if not (job['kind'] == 'repair' and job['state'] == 'review' and SHA.fullmatch(row['sha']) and
                change['sha'] == row['sha'] and SHA.fullmatch(row['base_sha']) and change['base_sha'] == row['base_sha'] and
                change['branch'] == 'codex/request-'+job['id'] and type(change['pr']) is int and
                authorized(job, found['record'] | {'base_sha': change['base_sha']}, change)):
            raise ValueError
        if row['base_sha'] != live:
            raise Refuse('gene was updated after my yes.')
        if time.time()-row['at'] > 23*3600:
            raise Refuse("it couldn't go live within a day.")
        return change
    except (LookupError, TypeError, ValueError, AttributeError):
        raise Refuse('the request or its checks changed after my yes.') from None


def ask(path):
    try:
        with urllib.request.urlopen(f'https://api.github.com/repos/{REPO}/{path}', timeout=30) as answer:
            return json.load(answer)
    except (OSError, ValueError):
        raise Wait('GitHub gives no answer') from None


def proposed(change):
    """Refuse unless its own pull request still offers this commit and the hosted checks passed, also merged with main."""
    pull, sha, branch = ask(f'pulls/{change["pr"]}'), change['sha'], change['branch']
    if (pull['state'], pull['head']['sha'], pull['head']['ref'], (pull['head']['repo'] or {}).get('full_name'),
            pull['base']['ref']) != ('open', sha, branch, REPO, 'main'):
        raise Refuse('its pull request was changed or closed.')
    runs = [each for each in ask(f'actions/runs?head_sha={sha}&per_page=100')['workflow_runs']
            if each['head_sha'] == sha and (each['head_repository'] or {}).get('full_name') == REPO]
    if any(each['status'] == 'completed' and each['conclusion'] not in ('success', 'neutral', 'skipped') for each in runs):
        raise Refuse("github's checks failed.")
    green = {each['event'] for each in runs if each['path'] == '.github/workflows/checks.yml' and
             each['head_branch'] == branch and each['conclusion'] == 'success'}
    if not {'push', 'pull_request'} <= green or any(each['status'] != 'completed' for each in runs):
        raise Wait("GitHub's checks aren't done")


def scope(repo, change):
    """Fetch the commit and hold it to the rules for repairs. Returns the changed files and the new test."""
    sha, base, evidence = change['sha'], change['base_sha'], change['repair_verification']
    try:
        git(STATE, 'init', '-q', '--bare', str(repo))
        git(repo, 'fetch', '-q', '--no-tags', '--no-auto-gc', f'https://github.com/{REPO}.git', base, sha)
    except subprocess.SubprocessError:
        raise Wait('GitHub gives no answer') from None
    if git(repo, 'rev-list', '--parents', '-n', '1', sha) != f'{sha} {base}':
        raise Refuse("it isn't exactly one change on the live gene.")
    try:
        paths = validate_repair_commit(repo, base, sha, evidence['regression_path'], evidence['regression_hash'])
        test = git(repo, 'show', f'{sha}:{evidence["regression_path"]}', raw=True)
        if source_has_credentials(test.decode()) or environment_reads(test):
            raise ValueError
        return paths, test
    except (ValueError, SyntaxError, RecursionError, MemoryError, subprocess.CalledProcessError):
        raise Refuse('it changes more than a fix may change by itself.') from None


def tested(wanted, image, path, *mount):
    """Whether the new test really failed or passed in this image."""
    result = run(*SANDBOX, '--init', '--pids-limit=256', '--memory=2g', '--memory-swap=2g', '--cpus=1.5', '--user=10001:10001',
                 '--tmpfs=/tmp:rw,nosuid,size=512m', '-e', 'HOME=/tmp', '-e', 'XDG_CONFIG_HOME=/tmp/config', '-e',
                 'PYTEST_DISABLE_PLUGIN_AUTOLOAD=1', '-e', 'PYTHONPATH=/app/src:/app', '--workdir=/app', *mount, image,
                 'timeout', '-s', 'KILL', '300', 'python', '-m', 'pytest', '-q', '-p', 'no:cacheprovider', '--tb=short',
                 '--color=no', path, timeout=600)
    if result.returncode in (125, 126, 127):
        raise Wait('the new test could not be started')
    output, (code, needed, spoiled) = result.stdout+result.stderr, wanted
    return result.returncode == code and re.search(needed, output) and not re.search(spoiled, output)


def sample(a, trace):
    """'good', 'bad' (one may be a hiccup) or 'broken' for one look at the new Gene."""
    try:
        gene = red()
        started = gene['State']['StartedAt']
        if a.setdefault('started', started) != started or gene['RestartCount']:
            return 'broken'
        logs = run('docker', 'logs', RED)
        text = logs.stdout+logs.stderr
        if 'Traceback (most recent call last)' in text and trace.search(text):
            return 'broken'  # The text itself is never printed or kept.
        with open(os.open(ROOT/'data/red/gene-health.json', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)) as file:
            health = json.load(file)
        good = (gene['State']['Running'] and logs.returncode == 0 and health['sha'] == a['sha'] and
                health['guild_connected'] is True and health['controls_running'] is True and time.time()-health['at'] < 25)
        return 'good' if good else 'bad'
    except (OSError, subprocess.SubprocessError, LookupError, TypeError, ValueError):
        return 'bad'


def watch(state, a, paths):
    limits, last = settings(), 'good'
    # As the container names them: /app/cogs/..., and /gene/... wherever the package is installed.
    names = '|'.join(re.escape(path.removeprefix('src')) if path.startswith('src/') else re.escape('/app/'+path)
                     for path in paths if not path.startswith('tests/'))
    trace, until = re.compile(rf'(?:{names})(?:", line |:\d+ in )'), time.monotonic()+limits['watch']
    while time.monotonic() < until or last == 'bad':
        time.sleep(limits['sample'])
        before, last = last, sample(a, trace)
        if last == 'broken' or before == last == 'bad':
            raise Wait("Gene didn't take the fix well, so it goes back")
    a['passed'] = True
    save(state)


def attempt(state, found):
    row, a = found['row'], {'job': found['row']['job_id'], 'sha': found['row']['sha'], 'base': found['row']['base_sha'],
                            'fri': pin(FRI_ROOT/'release.env', 'FRI_RELEASE_SHA'), 'number': int(time.time())}

    def check():
        seen = json.loads(database(READ))
        now = next((each for each in seen['rows'] if each['row'] == row), None)
        if not now:
            raise Wait("Fri's yes is gone")
        quiet(state, seen, a)
        change = fits(now, seen.get('active_sha'))
        proposed(change)
        return change

    change = check()
    repo, path = STATE/'gene.git', change['repair_verification']['regression_path']
    paths, test = scope(repo, change)
    (STATE/'test.py').write_bytes(test)
    (STATE/'test.py').chmod(0o644)
    if not tested(FAILED, 'gene-worker:'+a['base'], path, '-v', f'{STATE}/test.py:/app/{path}:ro'):
        raise Refuse("its new test doesn't show the fault on the live gene.")
    state['attempt'] = a
    save(state)
    print(f'Fix {a["job"]}: preparing {a["sha"][:7]}')
    step(a, 'baseline')
    archive = stage(a)/'gene.tar'
    git(repo, 'archive', '--format=tar', '-o', str(archive), a['sha'])
    (stage(a)/'gene.tar.sha256').write_text(digest(archive.read_bytes())+'  gene.tar\n')
    step(a, 'stage')
    if not tested(PASSED, 'gene-worker:'+a['sha'], path):
        raise Refuse("its new test doesn't pass on the fixed gene.")
    step(a, 'rehearse')
    step(a, 'drain')
    check()  # Only now: drain may wait half an hour for running work.
    step(a, 'gene', WAIT_WINDOW='0')
    print(f'Fix {a["job"]}: switched, watching')
    watch(state, a, paths)


def main():
    os.umask(0o077)
    STATE.mkdir(mode=0o700, exist_ok=True)
    with locked(STATE/'lock', 'the installer is already running'):
        data = ROOT/'data/controller'  # Fri's container can write here, so no link is followed.
        try:
            mark = os.open(data/'fix-installer.seen', os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK, 0o644)
            os.utime(mark)
            os.close(mark)
        except OSError as error:
            print(f'The mark for Fri could not be refreshed ({type(error).__name__})')
        state = json.loads((STATE/'state.json').read_text()) if (STATE/'state.json').exists() else {}
        recover(state)
        while os.path.lexists(data/'fix-request'):
            rows = json.loads(database(READ))['rows']
            if not rows:
                os.unlink(data/'fix-request')
                return
            try:
                attempt(state, rows[0])
            except Refuse as refusal:
                write('refused', rows[0]['row']['job_id'], rows[0]['row']['sha'], reason=str(refusal))
            except Wait as reason:
                print(f'Fix {rows[0]["row"]["job_id"]}: not now, {reason}')
                recover(state)
                return
            recover(state)


if __name__ == '__main__':
    try:
        main()
    except Wait as reason:
        print(f'Waiting: {reason}')
