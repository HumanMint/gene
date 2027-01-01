"""The program that puts Fri's own yes live: every reason to wait or refuse, and the way out from every point it can
die at. The release script, Docker and GitHub are small fakes; the database, Git and the scope rules are real."""

import datetime as dt
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from gene.repair_policy import POLICY, REVIEW_EFFORT, REVIEW_MODEL, regression_path
from gene.reviews import request_reference
from ops.maintainer import fix_installer as installer

JOB, FRI, OLD_IMAGE = 'a1b2c3d4e5f6', 'f'*40, 'sha256:old'
PATH, BRANCH = regression_path(JOB), 'codex/request-'+JOB
SOURCE = 'import os\n\n\ndef score(votes):\n    return len(votes)\n\n\ndef eligible(member):\n    return bool(member)\n'
FIXED = SOURCE.replace('len(votes)', 'len(votes[1:])')
TEST = 'def test_votes():\n    assert True\n'
KEEP = object()


class Killed(BaseException):
    """The program died here."""


class Clock:
    """Time passes only in sleep()."""

    def __init__(self):
        self.now = time.time()

    def time(self):
        return self.now

    monotonic = time

    def sleep(self, seconds):
        self.now += seconds


class World:
    def __init__(self, root, monkeypatch):
        self.root, self.patch, self.clock = root, monkeypatch, Clock()
        self.gene, self.fri, self.state = root/'gene', root/'fri', root/'state'
        self.data, self.origin = self.gene/'data/controller', root/'origin'
        self.playing, self.song_at, self.kill, self.fail, self.calls = 0, None, None, {}, []
        self.results = {'live': (1, '1 failed in 0.1s'), 'fixed': (0, '1 passed in 0.1s')}
        self.units, self.docker, self.log, self.healthy = 'loaded\ninactive\n', 0, '', True
        self.container, self.at_sample = {'Image': OLD_IMAGE, 'RestartCount': 0,
                                          'State': {'Running': True, 'StartedAt': 'first'}}, {}
        self.samples, self.github_down, self.silent, self.after = 0, False, (), None
        for folder in (self.data, self.gene/'data/red', self.gene/'staging', self.gene/'releases', self.fri):
            folder.mkdir(parents=True)
        self.commits()
        self.pins(self.base)
        (self.fri/'release.env').write_text(f'FRI_RELEASE_SHA={FRI}\n')
        (self.gene/'production-actions.jsonl').write_text(json.dumps({'action': 'another tool'})+'\n')
        self.settings(backup_units=['test-backup.service'], closed_hours=['99', '99'])
        self.database()
        self.runs = [self.hosted('push'), self.hosted('pull_request')]
        self.pull = {'state': 'open', 'head': {'sha': self.sha, 'ref': BRANCH, 'repo': {'full_name': installer.REPO}},
                     'base': {'ref': 'main'}}
        monkeypatch.setattr(shutil, 'disk_usage', lambda path: SimpleNamespace(free=21*2**30))
        for name, value in {'ROOT': self.gene, 'FRI_ROOT': self.fri, 'STATE': self.state, 'HERE': root,
                            'time': self.clock, 'run': self.command, 'git': self.git, 'ask': self.ask}.items():
            monkeypatch.setattr(installer, name, value)

    # What the program finds.

    def commits(self, files=None, parent=None):
        def git(*args):
            return subprocess.run(['git', '-c', 'user.name=test', '-c', 'user.email=test@example.org', *args],
                                  cwd=self.origin, capture_output=True, text=True, check=True).stdout.strip()
        if parent is None:
            (self.origin/'cogs/gene').mkdir(parents=True)
            (self.origin/'cogs/gene/gene.py').write_text(SOURCE)
            git('init', '-q')
            git('add', '-A')
            git('commit', '-qm', 'live')
            self.base = parent = git('rev-parse', 'HEAD')
        git('checkout', '-qf', parent)
        for name, text in (files or {'cogs/gene/gene.py': FIXED, PATH: TEST}).items():
            path = self.origin/name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        git('add', '-A')
        git('commit', '-qm', 'fix')
        self.sha = git('rev-parse', 'HEAD')
        self.test_text = (files or {}).get(PATH, TEST)

    def pins(self, sha):
        (self.gene/'release.env').write_text(f'GENE_RELEASE_SHA={sha}\nGENE_RUNTIME_IMAGE=gene-runtime:{sha}\n')

    def settings(self, **values):
        (self.root/'settings.json').write_text(json.dumps(values))

    def sql(self, query, *values):
        db = sqlite3.connect(self.data/'gene.sqlite3')
        with db:
            rows = db.execute(query, values).fetchall()
        db.close()
        return rows

    def database(self):
        for query in ('CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)',
                      'CREATE TABLE audit (id INTEGER PRIMARY KEY, at REAL, actor TEXT, action TEXT, target TEXT, detail TEXT)',
                      'CREATE TABLE agent_state (key TEXT PRIMARY KEY, value TEXT)',
                      'CREATE TABLE fri_reply_check_runs (id TEXT, model TEXT)',
                      'CREATE TABLE jobs (id TEXT PRIMARY KEY, guild_id TEXT, user_id TEXT, source_id TEXT, source_url TEXT,'
                      ' body TEXT, state TEXT, kind TEXT, proposal TEXT)',
                      'CREATE TABLE repair_jobs (job_id TEXT PRIMARY KEY, base_sha TEXT, policy TEXT, request_ref TEXT)',
                      'CREATE TABLE repair_decisions (job_id TEXT PRIMARY KEY, sha TEXT, base_sha TEXT, state TEXT, reason TEXT,'
                      ' wrong TEXT, works TEXT, at REAL, restart_s INTEGER)'):
            self.sql(query)
        for key, value in (('active_sha', self.base), ('paused', 'false'), ('release_hold', '')):
            self.sql('INSERT INTO settings VALUES (?,?)', key, value)
        self.yes()

    def yes(self):
        """Fri's yes to the commit in self.sha."""
        job = {'id': JOB, 'guild_id': '1', 'user_id': '2', 'source_id': 'repair:3', 'source_url': 'https://example.org',
               'body': 'Assessment: self votes are counted.'}
        verdict = {'decision': 'allow', 'reason': 'The contract leaves self votes out.', 'model': REVIEW_MODEL,
                   'effort': REVIEW_EFFORT}
        self.proposal = {'sha': self.sha, 'base_sha': self.base, 'branch': BRANCH, 'pr': 7, 'repair_verification': {
            'policy': POLICY, 'sha': self.sha, 'base_sha': self.base, 'request_ref': request_reference(job),
            'regression_path': PATH, 'regression_hash': hashlib.sha256(self.test_text.encode()).hexdigest(),
            'baseline_passed': True, 'base_failed': True, 'candidate_passed': True, 'verification': verdict, 'review': verdict}}
        self.sql('DELETE FROM repair_decisions')
        self.sql('DELETE FROM repair_jobs')
        self.sql('DELETE FROM jobs')
        self.sql('INSERT INTO jobs VALUES (?,?,?,?,?,?,"review","repair",?)', *job.values(), json.dumps(self.proposal))
        # The report came in on an older version; the proposal's base counts.
        self.sql('INSERT INTO repair_jobs VALUES (?,?,?,?)', JOB, '0'*40, POLICY, request_reference(job))
        self.sql('INSERT INTO repair_decisions VALUES (?,?,?,"yes","it is small","votes","votes",?,NULL)', JOB, self.sha,
                 self.base, self.clock.now-60)
        (self.data/'fix-request').touch()

    def propose(self, **changes):
        self.sql('UPDATE jobs SET proposal=?', json.dumps(self.proposal | changes))

    def recommit(self, files, parent=None):
        self.commits(files, parent or self.base)
        self.yes()
        self.pull['head']['sha'] = self.sha
        self.runs = [self.hosted('push'), self.hosted('pull_request')]

    def hosted(self, event, **changes):
        return {'event': event, 'path': '.github/workflows/checks.yml', 'head_branch': BRANCH, 'head_sha': self.sha,
                'head_repository': {'full_name': installer.REPO}, 'status': 'completed', 'conclusion': 'success'} | changes

    # What it calls.

    def ask(self, path):
        if self.github_down:
            raise installer.Wait('GitHub gives no answer')
        return self.pull if path == 'pulls/7' else {'workflow_runs': self.runs}

    def git(self, root, *args, **options):
        if args[0] == 'fetch':
            if self.github_down:
                raise subprocess.CalledProcessError(128, 'git')
            assert args[-3:] == (f'https://github.com/{installer.REPO}.git', self.base, self.sha)
            subprocess.run(['git', 'fetch', '-q', str(self.origin), '+HEAD:refs/heads/test'], cwd=root, check=True)
            return ''
        return self.real_git(root, *args, **options)

    real_git = staticmethod(installer.git)

    def command(self, *args, timeout=120, **options):
        args = [str(arg) for arg in args]
        done = SimpleNamespace(returncode=0, stdout='', stderr='')
        if args[0] == 'bash':
            assert options['env']['BATCH_TRIGGER'] == 'fri-fix' and args[1] == str(self.root/'batch-release.sh')
            done.returncode, done.stderr = self.release(args[2], args[3], args[4], options['env'])
        elif args[0] == 'sync':
            assert options['check'] and Path(args[1]).exists()
        elif args[0] == 'systemctl':
            units = args[args.index('--value')+1:]
            done.stdout = 'not-found\ninactive\n' if 'not-named.service' in units else self.units if units else ''
        elif args[1] == 'info':
            done.returncode, done.stdout = self.docker, str(self.root)
        elif args[1] == 'inspect':
            self.look()
            done.returncode, done.stdout = (1, '') if self.samples in self.silent else (0, json.dumps(self.container))
        elif args[1] == 'logs':
            done.stderr = self.log
        elif args[1] == 'run' and '-' in args:
            assert '--network=none' in args and f'--user={os.getuid()}:{os.getgid()}' in args
            code = options['input'].replace('/data/gene.sqlite3', str(self.data/'gene.sqlite3'))
            result = subprocess.run([sys.executable, '-', *args[args.index('-')+1:]], input=code, capture_output=True, text=True)
            assert result.returncode == 0, result.stderr
            done.stdout = result.stdout
        elif args[1] == 'run':
            assert {'--network=none', '--read-only', '--cap-drop=ALL', '--user=10001:10001', '--memory=2g'} <= set(args)
            live = 'gene-worker:'+self.base in args
            assert live or 'gene-worker:'+self.sha in args
            result = self.results['live' if live else 'fixed']
            done.returncode, done.stdout = result
        return done

    def look(self):
        """Gene's health file as the new Gene writes it, and what this sample brings."""
        if (self.gene/'release.env').read_text().startswith('GENE_RELEASE_SHA='+self.sha):
            self.samples += 1
            self.at_sample.get(self.samples, lambda: None)()
            if self.after and self.clock.now-self.switched > self.after[0]:
                self.after[1]()
        (self.gene/'data/red/gene-health.json').write_text(json.dumps({
            'sha': installer.pin(self.gene/'release.env', 'GENE_RELEASE_SHA'), 'guild_connected': self.healthy,
            'controls_running': True, 'at': self.clock.now}))

    # The release script, as far as its journal and the live state show it.

    def release(self, phase, sha, fri, env):
        self.calls.append(phase)
        if phase == 'playing':
            return self.playing, ''
        folder = self.gene/'staging'/f'batch-{sha}-{fri}-{env["BATCH_ATTEMPT"]}'

        def mark(name):
            with open(folder/'journal', 'a') as out:
                out.write(name+'\n')
            os.utime(folder/'journal', (self.clock.now,)*2)
            if self.kill == name:
                self.kill = None
                raise Killed
        if self.fail.get(phase):
            self.fail[phase] -= 1
            if phase == 'rollback-gene':
                mark('intent:rollback')
            return 1, self.fail.get('says', 'FAIL: it did not work')
        if phase == 'baseline':
            folder.mkdir()
            (folder/'manifest.json').write_text(json.dumps({'old': {'runtime': {'id': OLD_IMAGE}}}))
            mark('baseline')
        elif phase == 'stage':
            digest = hashlib.sha256((folder/'gene.tar').read_bytes()).hexdigest()
            assert (folder/'gene.tar.sha256').read_text() == digest+'  gene.tar\n'
            assert not (self.gene/'releases'/sha).exists()
            mark('staged')
        elif phase == 'rehearse':
            mark('rehearsed')
        elif phase == 'drain':
            mark('intent:pause')
            self.sql("UPDATE settings SET value=? WHERE key='release_hold'", folder.name)
            mark('drained')
        elif phase == 'gene':
            return self.switch(folder, sha, env, mark)
        elif phase == 'rollback-gene':
            assert 'gene_attempted' in installer.journal(folder)
            self.rollback(mark)
        elif phase == 'resume-old':
            marks = installer.journal(folder)
            assert 'gene_attempted' not in marks or 'gene_rolled_back' in marks
            self.paused_at_resume = self.setting('paused')
            mark('resumed_old')
            self.free()
        elif phase == 'resume':
            assert installer.journal(folder)[-1] in ('verified_off', 'resumed')
            mark('resumed')
            self.free()
        elif phase in ('fri', 'evals', 'verify-off'):
            mark({'fri': 'fri_switched', 'evals': 'evaluated', 'verify-off': 'verified_off'}[phase])
        elif phase == 'cleanup':
            assert installer.journal(folder)[-1] in ('resumed', 'resumed_old')
        return 0, ''

    def free(self):
        self.sql("UPDATE settings SET value='' WHERE key='release_hold'")

    def switch(self, folder, sha, env, mark):
        assert env['WAIT_WINDOW'] == '0'
        if self.song_at == 'before':
            return 1, 'FAIL: the audio node is still playing'
        manifest = json.loads((folder/'manifest.json').read_text())
        manifest['backup'] = f'/backups/maintainer-batch-{sha}-{int(self.clock.now)}'
        (folder/'manifest.json').write_text(json.dumps(manifest))
        mark('gene_attempted')
        (self.gene/'releases'/sha).mkdir()
        if self.song_at == 'inside':
            self.rollback(mark)
            return 1, 'FAIL: the audio node is still playing'
        mark('intent:red_stop')
        self.pins(sha)
        self.container = {'Image': 'sha256:new', 'RestartCount': 0, 'State': {'Running': True, 'StartedAt': 'second'}}
        self.clock.sleep(40)
        self.switched = self.clock.now
        if self.song_at == 'broken':
            self.rollback(mark)
            return 1, 'FAIL: Gene unhealthy'
        if self.song_at == 'stuck':  # Its own way back starts the old Gene but can't call it healthy.
            mark('intent:rollback')
            self.container = {'Image': OLD_IMAGE, 'State': {'Running': True, 'StartedAt': 'third'}}
            return 1, 'FAIL: Gene unhealthy'
        self.sql("UPDATE settings SET value=? WHERE key='active_sha'", sha)
        mark('gene_recorded')
        with open(self.gene/'production-actions.jsonl', 'a') as log:
            log.write(json.dumps({'action': 'batch-release gene', 'stage': folder.name, 'restart_s': 40})+'\n')
        return 0, ''

    def rollback(self, mark):
        mark('intent:rollback')
        self.clock.sleep(30)
        self.pins(self.base)
        self.container = {'Image': OLD_IMAGE, 'State': {'Running': True, 'StartedAt': 'third'}}
        self.sql("UPDATE settings SET value=? WHERE key='active_sha'", self.base)
        mark('gene_rolled_back')

    # What it leaves.

    def start(self):
        """One start by the timer."""
        try:
            installer.main()
        except installer.Wait as reason:
            print(f'Waiting: {reason}')

    def setting(self, key):
        return self.sql('SELECT value FROM settings WHERE key=?', key)[0][0]

    @property
    def row(self):
        return self.sql('SELECT state,reason,restart_s FROM repair_decisions')[0]

    def settled(self, state, *, live=False, paused=False, reason=KEEP):
        """The right row, the right Gene, nothing held and nothing left over."""
        assert self.row[0] == state
        assert reason is KEEP or self.row[1] == reason
        assert installer.pin(self.gene/'release.env', 'GENE_RELEASE_SHA') == (self.sha if live else self.base)
        assert self.setting('release_hold') == '' and self.setting('paused') == ('true' if paused else 'false')
        assert (self.gene/'releases'/self.sha).exists() == live
        saved = self.state/'state.json'
        assert not saved.exists() or json.loads(saved.read_text())['attempt'] is None


@pytest.fixture
def world(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


def test_a_good_fix_goes_live_after_its_ten_minutes(world, capsys):
    began = world.clock.now
    world.start()
    world.settled('live', live=True, reason='it is small')
    assert world.row[2] == 40 and world.clock.now-began >= 640
    assert world.calls == ['playing', 'baseline', 'stage', 'rehearse', 'drain', 'playing', 'gene', 'fri', 'evals',
                           'verify-off', 'resume', 'cleanup']
    assert world.sql('SELECT actor,action,target,detail FROM audit') == [('installer', 'repair_live', JOB, world.sha)]
    assert not (world.data/'fix-request').exists()
    said = capsys.readouterr().out
    assert 'Assessment' not in said and 'votes' not in said


def test_it_leaves_its_mark_without_following_a_link(world, capsys):
    (world.data/'fix-request').unlink()
    world.start()
    mark = world.data/'fix-installer.seen'
    assert mark.is_file() and world.calls == []
    os.utime(mark, (1, 1))
    world.start()
    assert mark.stat().st_mtime > time.time()-60
    mark.unlink()
    target = world.root/'elsewhere'
    mark.symlink_to(target)
    world.start()
    assert not target.exists() and 'could not be refreshed' in capsys.readouterr().out


def test_without_fris_table_there_is_nothing_to_do(world):
    world.sql('DROP TABLE repair_decisions')
    world.start()
    assert world.calls == [] and not (world.data/'fix-request').exists()


def other_batch(world, *marks, age=0):
    folder = world.gene/'staging'/f'batch-{"1"*40}-{FRI}'
    folder.mkdir()
    (folder/'journal').write_text(''.join(mark+'\n' for mark in marks))
    for path in (folder/'journal', folder):
        os.utime(path, (time.time()-age,)*2)


def hold_lock(world):
    import fcntl
    world.held = open(world.gene/'batch-release.lock', 'a')
    fcntl.flock(world.held, fcntl.LOCK_EX)


def switches(world, *ages):
    world.state.mkdir()
    (world.state/'state.json').write_text(json.dumps({'switches': [world.clock.now-age for age in ages]}))


WAITS = {
    'coding is off': lambda w: w.sql("UPDATE settings SET value='true' WHERE key='paused'"),
    'a release holds coding': lambda w: w.sql("UPDATE settings SET value='batch-other' WHERE key='release_hold'"),
    'reply checks are on': lambda w: w.sql("INSERT INTO agent_state VALUES ('config','{\"reply_check_enabled\": true}')"),
    'a reply check ran': lambda w: w.sql("INSERT INTO fri_reply_check_runs VALUES ('1','test-model')"),
    'a reply check without a model ran': lambda w: w.sql("INSERT INTO fri_reply_check_runs VALUES ('1',NULL)"),
    'a song plays': lambda w: setattr(w, 'playing', 3),
    'no answer about a song': lambda w: setattr(w, 'playing', 1),
    'backup hours': lambda w: w.settings(backup_units=['test-backup.service'], closed_hours=['00:00', '24:00']),
    'the backup runs': lambda w: setattr(w, 'units', 'loaded\nactivating\n'),
    'an unknown backup service': lambda w: setattr(w, 'units', 'not-found\ninactive\n'),
    'no backup service named': lambda w: w.settings(closed_hours=['99', '99']),
    'an empty list of backup services': lambda w: w.settings(backup_units=[], closed_hours=['99', '99']),
    'no settings': lambda w: (w.root/'settings.json').unlink(),
    'another open batch': lambda w: other_batch(w, 'baseline', 'intent:pause', age=5*3600),
    'another way back unfinished': lambda w: other_batch(w, 'resumed', 'intent:rollback'),
    'another command runs': hold_lock,
    'two switches today': lambda w: switches(w, 3600, 86000),
    'little space': lambda w: w.patch.setattr(shutil, 'disk_usage', lambda path: SimpleNamespace(free=19*2**30)),
    'Docker is silent': lambda w: setattr(w, 'docker', 1),
    'GitHub is silent': lambda w: setattr(w, 'github_down', True),
    'a check still runs': lambda w: w.runs[0].update(status='in_progress', conclusion=None),
    'no run on the branch': lambda w: w.runs.pop(0),
    'no run of the pull request': lambda w: w.runs.pop(1),
    'the branch run is on another branch': lambda w: w.runs[0].update(head_branch='main'),
    'another workflow is no substitute': lambda w: w.runs[0].update(path='.github/workflows/other.yml'),
    'another repository is no substitute': lambda w: w.runs[0].update(head_repository={'full_name': 'test/gene'}),
}


@pytest.mark.parametrize('name', WAITS)
def test_it_waits(world, name):
    WAITS[name](world)
    world.start()
    assert world.row == ('yes', 'it is small', None) and not {'baseline', 'drain', 'gene'} & set(world.calls)
    assert (world.data/'fix-request').exists()
    assert installer.pin(world.gene/'release.env', 'GENE_RELEASE_SHA') == world.base


@pytest.mark.parametrize('ready', [
    lambda w: other_batch(w, 'intent:pause', 'resumed_old'), lambda w: other_batch(w, 'intent:pause', age=7*3600),
    lambda w: switches(w, 3600, 90000), lambda w: w.sql("INSERT INTO fri_reply_check_runs VALUES ('1','look back')")],
    ids=['closed batch', 'old batch', 'one switch today', 'a look back'])
def test_what_is_over_holds_nothing(world, ready):
    ready(world)
    world.start()
    world.settled('live', live=True)


def pacific(world, clock, *, renew=True):
    """Move to the next such time in Los Angeles. renew: with a fresh yes, too."""
    hour, minute = map(int, clock.split(':'))
    now = dt.datetime.fromtimestamp(world.clock.now, ZoneInfo('America/Los_Angeles'))
    then = now.replace(hour=hour, minute=minute, second=0)
    world.clock.now = (then if then > now else then+dt.timedelta(days=1)).timestamp()
    world.settings(backup_units=['test-backup.service'])
    if renew:
        world.sql('UPDATE repair_decisions SET at=?', world.clock.now-60)


@pytest.mark.parametrize('clock,free', [('03:59', True), ('04:00', False), ('05:29', False), ('05:30', True)])
def test_the_hours_around_the_backup_are_pacific(world, clock, free):
    pacific(world, clock)
    world.start()
    world.settled('live' if free else 'yes', live=free)


def test_the_database_container_never_runs_as_a_links_owner(world, monkeypatch):
    (world.data/'gene.sqlite3').unlink()
    (world.data/'gene.sqlite3').symlink_to('/etc/passwd')
    asked = []
    monkeypatch.setattr(installer, 'run', lambda *args, **options: asked.extend(args) or SimpleNamespace(returncode=1))
    with pytest.raises(installer.Wait):
        installer.database(installer.READ)
    assert f'--user={os.getuid()}:{os.getgid()}' in asked and '--user=0:0' not in asked


def test_the_limits_are_the_agreed_ones():
    assert installer.DEFAULTS == {'backup_units': ['not-named.service'], 'closed_hours': ['04:00', '05:30'], 'free_gb': 20,
                                  'foreign_batch': 21600, 'watch': 600, 'sample': 30, 'rollback_again': 1800}


CHANGED = 'the request or its checks changed after my yes.'
REFUSALS = {
    'withdrawn': (lambda w: w.sql("UPDATE jobs SET state='rejected'"), CHANGED),
    'a feature now': (lambda w: w.sql("UPDATE jobs SET kind='feature'"), CHANGED),
    'erased': (lambda w: w.propose(repair_verification=None), CHANGED),
    'the report changed': (lambda w: w.sql("UPDATE jobs SET body='something else'"), CHANGED),
    'the job is gone': (lambda w: w.sql('DELETE FROM jobs'), CHANGED),
    'no repair record': (lambda w: w.sql('DELETE FROM repair_jobs'), CHANGED),
    'a yes for another commit': (lambda w: w.sql('UPDATE repair_decisions SET sha=?', 'c'*40), CHANGED),
    'a yes without a commit': (lambda w: w.sql('UPDATE repair_decisions SET sha=NULL'), CHANGED),
    'a yes for another base': (lambda w: w.sql('UPDATE repair_decisions SET base_sha=?', 'c'*40), CHANGED),
    'another branch': (lambda w: w.propose(branch='codex/request-other'), CHANGED),
    'incomplete evidence': (lambda w: w.propose(repair_verification=w.proposal['repair_verification'] | {
        'base_failed': False}), CHANGED),
    'an older base': (lambda w: w.sql("UPDATE settings SET value=? WHERE key='active_sha'", 'c'*40),
                      'gene was updated after my yes.'),
    'an old yes': (lambda w: w.sql('UPDATE repair_decisions SET at=?', w.clock.now-23*3600-1),
                   "it couldn't go live within a day."),
    'closed': (lambda w: w.pull.update(state='closed'), 'its pull request was changed or closed.'),
    'moved': (lambda w: w.pull['head'].update(sha='c'*40), 'its pull request was changed or closed.'),
    'another repository': (lambda w: w.pull['head'].update(repo={'full_name': 'test/gene'}),
                           'its pull request was changed or closed.'),
    'a deleted repository': (lambda w: w.pull['head'].update(repo=None), 'its pull request was changed or closed.'),
    'not towards main': (lambda w: w.pull['base'].update(ref='other'), 'its pull request was changed or closed.'),
    'a red check': (lambda w: w.runs[1].update(conclusion='failure'), "github's checks failed."),
    'another red workflow': (lambda w: w.runs.append(w.hosted('pull_request', path='other.yml', conclusion='timed_out')),
                             "github's checks failed."),
    'two commits': (lambda w: w.recommit({'cogs/gene/gene.py': FIXED+'\n'}, w.sha),
                    "it isn't exactly one change on the live gene."),
}
FAULT, PROOF = "its new test doesn't show the fault on the live gene.", "its new test doesn't pass on the fixed gene."
RESULTS = {'fails': (1, '1 failed'), 'passes': (0, '1 passed'), 'skips': (0, '1 skipped'), 'is empty': (5, 'no tests ran'),
           'cannot load': (2, 'ERROR collecting test\n1 error'), 'fails with an error': (1, '1 failed, 1 error'),
           'passes in part': (0, '1 passed, 1 xfailed'), 'is killed, as for its time': (137, '1 failed')}
for where, right, words in (('live', 'fails', FAULT), ('fixed', 'passes', PROOF)):
    for name, result in RESULTS.items():
        if name != right:
            REFUSALS[f'on the {where} Gene the test {name}'] = (
                lambda w, where=where, result=result: w.results.update({where: result}), words)
for name, files in {
        'a file outside the list': {'src/gene/api.py': 'x = 1\n'},
        'a protected function': {'cogs/gene/gene.py': SOURCE.replace('bool(member)', 'True')},
        'a new import': {'cogs/gene/gene.py': 'import sys\n'+FIXED},
        'an environment read': {'cogs/gene/gene.py': SOURCE.replace('len(votes)', 'len(os.environ)')},
        'no code': {},
        'a test that reads the environment': {'cogs/gene/gene.py': FIXED, PATH: 'import os\nHOME = os.environ["HOME"]\n'},
        'a test with a credential': {'cogs/gene/gene.py': FIXED, PATH: 'token = "made-up-value"\n'},
        'a test that is no Python': {'cogs/gene/gene.py': FIXED, PATH: 'def (\n'}}.items():
    REFUSALS[name] = (lambda w, files=files: w.recommit({PATH: TEST} | files), 'it changes more than a fix may change by itself.')


@pytest.mark.parametrize('name', REFUSALS)
def test_it_refuses(world, name):
    change, reason = REFUSALS[name]
    change(world)
    world.start()
    world.settled('refused', reason=reason)
    assert 'drain' not in world.calls and not list((world.gene/'staging').iterdir())
    assert not (world.data/'fix-request').exists()


def test_a_missing_worker_image_is_no_verdict(world):
    world.results['live'] = (125, '')
    world.start()
    world.settled('yes')


@pytest.mark.parametrize('change,state,why', [
    (lambda w: setattr(w, 'playing', 3), 'yes', 'a song is playing'),
    (lambda w: setattr(w, 'github_down', True), 'yes', 'GitHub gives no answer'),
    (lambda w: w.sql("UPDATE settings SET value='true' WHERE key='paused'"), 'yes', 'coding is off'),
    (lambda w: w.sql("UPDATE repair_decisions SET state='no'"), 'no', "Fri's yes is gone"),
    (lambda w: w.sql("UPDATE jobs SET state='rejected'"), 'refused', 'the request or its checks changed'),
    (lambda w: w.pull.update(state='closed'), 'refused', 'its pull request was changed or closed'),
    (lambda w: pacific(w, '04:00', renew=False), 'yes', 'it is close to the daily backup'),
    (lambda w: setattr(w, 'units', 'loaded\nactive\n'), 'yes', 'a backup is running')],
    ids=['song', 'GitHub', 'coding off', 'no yes any more', 'withdrawn', 'closed', 'backup hours', 'the backup runs'])
def test_everything_is_checked_again_after_running_work_ended(world, capsys, change, state, why):
    release = world.release

    def changed(phase, *args):
        result = release(phase, *args)
        if phase == 'drain':  # It waited, and meanwhile this happened.
            change(world)
        return result
    world.release = changed
    world.start()
    assert world.row[0] == state and 'gene' not in world.calls and world.calls[-2:] == ['resume-old', 'cleanup']
    assert why in capsys.readouterr().out  # Each stops for its own reason, not another one's.
    assert world.setting('release_hold') == '' and world.setting('active_sha') == world.base
    assert json.loads((world.state/'state.json').read_text()) == {'attempt': None, 'switches': []}


@pytest.mark.parametrize('phase', ['stage', 'rehearse'])
def test_a_fix_that_cannot_be_prepared_goes_to_the_owner(world, phase):
    world.fail[phase] = 1
    world.start()
    world.settled('refused', reason="it couldn't be built and tried out.")
    assert not list((world.gene/'staging').iterdir()) and world.calls[-1] == phase


@pytest.mark.parametrize('phase', ['baseline', 'drain', 'stage', 'rehearse'])
def test_a_busy_or_unready_host_is_no_verdict(world, phase):
    world.fail[phase] = 1
    if phase in ('stage', 'rehearse'):  # Someone took the lock between the look at it and the phase.
        world.fail['says'] = 'FAIL: another batch-release command, or one a killed run left behind, still is running'
    world.start()
    world.settled('yes')
    world.clock.sleep(300)
    world.start()
    world.settled('live', live=True)


@pytest.mark.parametrize('moment', ['before', 'inside'])
def test_a_song_that_starts_is_no_failure(world, moment):
    world.song_at = moment
    world.start()
    world.settled('yes')
    assert json.loads((world.state/'state.json').read_text())['switches'] == []
    world.song_at = None
    world.clock.sleep(300)
    world.start()
    world.settled('live', live=True)


def test_a_fix_gene_cannot_start_with_is_taken_back(world):
    world.song_at = 'broken'
    world.start()
    world.settled('taken_back', paused=True)
    assert world.paused_at_resume == 'true' and world.row[2] is None
    assert world.calls.count('rollback-gene') == 0  # The release script did it itself.
    assert world.sql('SELECT action FROM audit') == [('repair_taken_back',)]


FAULTS = {
    'restarted': (lambda w: w.container['State'].update(StartedAt='again'), 1),
    'restart counted': (lambda w: w.container.update(RestartCount=1), 1),
    'traceback in the cog': (lambda w: setattr(w, 'log', 'Traceback (most recent call last):\n  File '
                                                        '"/app/cogs/gene/gene.py", line 5, in score\n'), 1),
    'not connected': (lambda w: setattr(w, 'healthy', False), 2),
    'stopped': (lambda w: w.container['State'].update(Running=False), 2),
}


@pytest.mark.parametrize('name', FAULTS)
def test_a_fault_within_the_ten_minutes_takes_it_back(world, name):
    change, looks = FAULTS[name]
    world.at_sample[10] = lambda: change(world)
    world.start()
    world.settled('taken_back', paused=True)
    # The way back looks once too.
    assert world.samples == 10+looks and world.paused_at_resume == 'true'
    assert world.calls[-3:] == ['rollback-gene', 'resume-old', 'cleanup']


@pytest.mark.parametrize('log', ['ValueError in /app/cogs/gene/gene.py', 'Traceback (most recent call last):\n  File '
                                 '"/app/cogs/other/other.py", line 5, in run\n'], ids=['no traceback', 'another file'])
def test_an_error_elsewhere_is_not_the_fixs(world, log):
    world.log = log
    world.start()
    world.settled('live', live=True)


def test_one_bad_look_is_a_hiccup(world):
    def flip():
        world.healthy = not world.healthy
    world.at_sample |= {5: flip, 6: flip}
    world.start()
    world.settled('live', live=True)


def test_a_bad_last_look_is_looked_at_again(world):
    world.at_sample[20] = lambda: setattr(world, 'healthy', False)
    world.start()
    world.settled('taken_back', paused=True)
    assert world.samples == 22


@pytest.mark.parametrize('name', ['restarted', 'restart counted', 'traceback in the cog'])
def test_a_fault_in_the_last_half_minute_counts(world, name):
    world.after = (580, lambda: FAULTS[name][0](world))
    world.start()
    world.settled('taken_back', paused=True)


def test_a_silent_docker_at_the_first_look_is_a_hiccup(world):
    world.silent = (1,)
    world.start()
    world.settled('live', live=True)


def test_a_changed_runtime_file_is_named_as_in_the_container():
    trace = []

    def compiled(pattern):
        trace.append(pattern)
        raise Killed
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(installer, 're', SimpleNamespace(compile=compiled, escape=installer.re.escape))
        with pytest.raises(Killed):
            installer.watch({}, {}, ['src/gene/runtime_controls.py', PATH])
    import re
    for place in ('/app/src', '/app/.venv/lib/python3.11/site-packages'):
        assert re.search(trace[0], f'  File "{place}/gene/runtime_controls.py", line 9, in run')
    assert re.search(trace[0], '/app/src/gene/runtime_controls.py:9 in run')
    assert not re.search(trace[0], '  File "/app/src/gene/runtime.py", line 9, in main')


BEFORE = ['baseline', 'staged', 'rehearsed']
HELD = ['intent:pause', 'drained']
SWITCHING = ['intent:red_stop', 'gene_recorded']
CLOSING = ['fri_switched', 'evaluated', 'verified_off', 'resumed']


@pytest.mark.parametrize('mark', [*BEFORE, *HELD, 'gene_attempted', *SWITCHING, *CLOSING])
@pytest.mark.parametrize('trouble', ['', 'GitHub down', 'a rule that waits'])
def test_killed_at_every_mark(world, mark, trouble):
    world.kill = mark
    with pytest.raises(Killed):
        installer.main()
    if trouble == 'GitHub down':
        world.github_down = True
    elif trouble:  # None of these may hold a way back or a closing.
        world.settings(closed_hours=['00:00', '24:00'])
        world.playing, world.units = 3, 'loaded\nactive\n'
        saved = json.loads((world.state/'state.json').read_text())
        (world.state/'state.json').write_text(json.dumps(saved | {'switches': [world.clock.now]*2}))
    world.clock.sleep(10)
    world.start()
    if mark in CLOSING:
        world.settled('live', live=True)
    elif mark in SWITCHING:
        world.settled('taken_back', paused=True)
        assert world.paused_at_resume == 'true'
    elif trouble:  # Nothing changed: it is closed, and waits.
        world.settled('yes')
    else:  # Closed, then started anew at once.
        world.settled('live', live=True)


@pytest.mark.parametrize('mark', ['intent:rollback', 'gene_rolled_back', 'resumed_old'])
def test_killed_during_the_way_back(world, mark):
    world.at_sample[3] = lambda: setattr(world, 'log', 'Traceback (most recent call last):\n  File '
                                                      '"/app/cogs/gene/gene.py", line 5, in score\n')
    world.kill = mark
    with pytest.raises(Killed):
        installer.main()
    world.clock.sleep(10)  # The new Gene may still run, so the way back starts at once.
    world.start()
    world.settled('taken_back', paused=True)
    assert len(world.sql('SELECT * FROM audit')) == 1


def test_killed_in_the_ten_minutes(world):
    def die():
        raise Killed
    world.at_sample[8] = die
    with pytest.raises(Killed):
        installer.main()
    world.start()
    world.settled('taken_back', paused=True)


def test_the_owner_may_turn_coding_on_while_the_closing_repeats(world):
    world.song_at = 'broken'
    world.fail['resume-old'] = 1
    world.start()
    assert world.row[0] == 'taken_back' and world.setting('release_hold')
    world.sql("UPDATE settings SET value='false' WHERE key='paused'")
    world.start()
    world.settled('taken_back')


def test_a_running_old_gene_is_restarted_only_every_half_hour(world):
    world.song_at = 'stuck'
    world.fail['rollback-gene'] = 1
    world.start()
    world.clock.sleep(1700)
    world.start()
    assert 'rollback-gene' not in world.calls and world.row[0] == 'yes'
    world.clock.sleep(200)
    world.start()
    world.clock.sleep(300)
    world.start()
    assert world.calls.count('rollback-gene') == 1
    world.clock.sleep(1600)
    world.start()
    world.settled('taken_back', paused=True)


def test_a_gene_that_is_down_is_brought_back_at_every_start(world):
    world.song_at = 'stuck'
    world.fail['rollback-gene'] = 2
    world.start()
    world.container['State']['Running'] = False
    for _ in range(3):
        world.clock.sleep(300)
        world.start()
    assert world.calls.count('rollback-gene') == 3
    world.settled('taken_back', paused=True)


def test_a_busy_lock_is_no_failed_way_back(world):
    world.kill = 'gene_recorded'
    with pytest.raises(Killed):
        installer.main()
    hold_lock(world)
    world.start()
    assert 'rollback-gene' not in world.calls
    world.held.close()
    world.start()
    world.settled('taken_back', paused=True)


def test_reply_checks_switched_on_meanwhile_take_it_back(world):
    world.fail |= {'verify-off': 1, 'says': 'reply checks are not off'}
    world.start()
    world.settled('taken_back', paused=True)


@pytest.mark.parametrize('phase', ['fri', 'evals', 'verify-off', 'resume', 'cleanup'])
def test_any_other_trouble_while_closing_is_retried(world, phase):
    world.fail[phase] = 2
    world.start()
    world.start()
    assert installer.pin(world.gene/'release.env', 'GENE_RELEASE_SHA') == world.sha
    world.start()
    world.settled('live', live=True)
    assert 'rollback-gene' not in world.calls and len(world.sql('SELECT * FROM audit')) == 1


@pytest.mark.parametrize('broken,state', [(False, 'live'), (True, 'taken_back')])
def test_the_result_counts_even_when_fri_ended_the_yes(world, broken, state):
    world.at_sample[5] = lambda: world.sql("UPDATE repair_decisions SET state='no'")
    if broken:
        world.at_sample[6] = lambda: world.container.update(RestartCount=1)
    world.start()
    world.settled(state, live=not broken, paused=broken)


def test_a_refused_fix_makes_room_for_the_next(world):
    world.sql("INSERT INTO repair_decisions VALUES ('000000000000',?,?,'yes','','','',0,NULL)", 'c'*40, world.base)
    world.start()
    assert dict(world.sql('SELECT job_id,state FROM repair_decisions')) == {'000000000000': 'refused', JOB: 'live'}


def test_a_second_start_leaves_the_first_alone(world):
    import fcntl
    world.state.mkdir()
    with open(world.state/'lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        world.start()
    assert world.calls == [] and world.row[0] == 'yes'
