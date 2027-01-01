"""The copy's cases: the real installer, release script, images and Fri controller on a throwaway machine (world.py).

    cases.py <group>

Every group starts on a fresh copy and stops at its first failed case, since the next one would start from an unknown
state. One line per case goes to the job summary."""

import fcntl
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

from world import FRI_ROOT, HERE, INSTALLER, REPO, ROOT, TEST, commit, fresh, run, show, wait

SERVICE, HOLD, STATE = 'fix-installer.service', TEST/'hold', Path('/var/lib/gene-installer/state.json')
SCORING, NUMBERS, CONTROLS = 'cogs/numbers/scoring.py', 'cogs/numbers/numbers.py', 'src/gene/runtime_controls.py'
RED, FRI = 'gene-red-1', 'fri-runtime-1'
# What the copy sets differently. Free space and the backup's service belong to the machine; the closed hours would make a
# run depend on the time of day. `quick` also shortens the ten minutes and the half hour between two ways back.
SETTINGS = {'backup_units': ['test-backup.service'], 'closed_hours': ['00:00', '00:00'], 'free_gb': 3}
QUICK = SETTINGS | {'watch': 40, 'sample': 5, 'rollback_again': 45}


class Failed(Exception):
    pass


def must(true, text):
    if not true:
        raise Failed(text)


def pin(path, key):
    return dict(line.split('=', 1) for line in path.read_text().splitlines() if '=' in line)[key]


def live():
    return pin(ROOT/'release.env', 'GENE_RELEASE_SHA')


def fri(step, **given):
    """Fri's own code on the copy's database, also while Fri is stopped."""
    return json.loads(run('docker', 'run', '--rm', '-i', '--network', 'none', '--user', '10001:10001', '-v',
                          f'{ROOT}/data/controller:/controller-data', pin(FRI_ROOT/'release.env', 'FRI_RUNTIME_IMAGE'),
                          'python', '-', step, json.dumps(given), input=(HERE/'fri_side.py').read_text()).splitlines()[-1])


# The change and its pull request.
count = 0


def scoring(number):
    head = show(REPO, 'main', SCORING).split('    return len(')[0]
    return (f'{head}    score = len(up - down - excluded) - len(down - up - excluded)\n'
            f'    return score if score > -{number} else -{number}\n')


def test(number):
    return ('from cogs.numbers.scoring import score_votes\n\n\n'
            f'def test_a_score_stops_at_minus_{number}():\n'
            f'    assert score_votes(set(), set(range(2, 200)), author_id=1) == -{number}\n')


class Fix:
    """A member's report, the worker's fix of it as a pull request with green checks, and Fri's yes."""

    def __init__(self, files=None, tests=None, base=None, yes=True, twice=False):
        global count
        count += 1
        self.number, self.member, self.base = 10+count, str(1000+count), base or live()
        self.job = fri('report', member=self.member)
        self.id, self.path = self.job['id'], f'tests/features/test_repair_{self.job["id"]}.py'
        self.tests = tests if tests is not None else test(self.number)
        self.files = {SCORING: scoring(self.number), self.path: self.tests} | (files or {})
        first = commit(REPO, self.base, {SCORING: scoring(999)}) if twice else self.base
        self.sha = commit(REPO, first, self.files)
        self.offer()
        said = fri('finish', job=self.job, sha=self.sha, base=self.base, pr=self.number, yes=yes,
                   digest=hashlib.sha256(self.tests.encode()).hexdigest())
        must(said == ('yes' if yes else 'no'), f'Fri says {said}')

    def offer(self, checks=(('push', 'completed', 'success'), ('pull_request', 'completed', 'success')), **pull):
        """What GitHub answers about this pull request."""
        branch = f'codex/request-{self.id}'
        github({'pulls': {str(self.number): {'state': 'open', 'base': {'ref': 'main'}, 'head': {
            'sha': self.sha, 'ref': branch, 'repo': {'full_name': 'HumanMint/gene'}}} | pull},
            'runs': [{'path': '.github/workflows/checks.yml', 'event': event, 'status': status, 'conclusion': conclusion,
                      'head_sha': self.sha, 'head_branch': branch, 'head_repository': {'full_name': 'HumanMint/gene'}}
                     for event, status, conclusion in checks]})

    def look(self, **options):
        return fri('look', job=self.id, **options)


def github(state):
    (TEST/'github.tmp').write_text(json.dumps(state))
    (TEST/'github.tmp').rename(TEST/'github.json')


# The machine.
def settings(values):
    (INSTALLER/'settings.json').write_text(json.dumps(values))


def players(there, playing):
    (TEST/'players').write_text(f'{there} {playing}\n')


def machine(unit, on):
    run('systemctl', 'start' if on else 'stop', '--no-block', unit)
    states = ('active', 'activating') if on else ('inactive', 'failed')
    wait(unit, lambda: run('systemctl', 'show', '-p', 'ActiveState', '--value', unit) in states)


def fri_up():
    """A way back may be starting Fri itself just now, so this asks until it runs."""
    wait('Fri', lambda: subprocess.run(['docker', 'start', FRI], capture_output=True).returncode == 0)
    wait("Fri's health", lambda: fresh(ROOT/'data/fri/fri-health.json') and subprocess.run(
        ['docker', 'inspect', '-f', '{{.State.Health.Status}}', FRI], capture_output=True, text=True).stdout == 'healthy\n')


def github_up():
    machine('test-github', on=True)
    def answers():
        with socket.socket() as probe:
            return probe.connect_ex(('127.0.0.1', 443)) == 0
    wait('GitHub', answers)


def container():
    return run('docker', 'inspect', '-f', '{{.Id}} {{.State.StartedAt}}', RED)


# The installer's service.
def active():
    """Also while it waits for its restart after a crash."""
    return bool(asked and asked.poll() is None) or run('systemctl', 'show', '-p', 'ActiveState', '--value', SERVICE) in ('activating', 'active', 'deactivating')


def log():
    run('journalctl', '--sync')
    return run('journalctl', '-u', SERVICE, '-o', 'cat', '--since', f'@{int(since)}', '--no-pager')


since, asked = time.time(), None


def start():
    global since, asked
    since = time.time()
    # A start per case may be more than systemd allows in ten seconds. It forgets an idle unit, and then there is no count.
    subprocess.run(['systemctl', 'reset-failed', SERVICE], capture_output=True)
    asked = subprocess.Popen(['systemctl', 'start', SERVICE], stderr=subprocess.DEVNULL)  # Lasts as long as the service.


def ended(seconds=900):
    """Until the service has nothing left to do, its restart after a crash included."""
    until = time.monotonic()+seconds
    while active():
        must(time.monotonic() < until, f'the installer still runs after {seconds} seconds')
        time.sleep(0.5)
    return log()


def once():
    start()
    return ended()


def at(point):
    (HOLD/'at').write_text(point+'\n')


def held(point, seconds=600):
    until = time.monotonic()+seconds
    while not (HOLD/'held').exists():
        must(active(), f'the installer ended before "{point}"')
        must(time.monotonic() < until, f'the installer did not come to "{point}"')
        time.sleep(0.1)
    must((HOLD/'held').read_text() == point+'\n', 'held at another point')


def go(then=None):
    if then:
        at(then)
    (HOLD/'go').touch()
    wait('the end of the hold', lambda: not (HOLD/'go').exists())


def kill(then=None):
    """Everything the service started dies at once. systemd starts it again ten seconds later."""
    run('systemctl', 'kill', '--signal=KILL', SERVICE)
    for path in HOLD.iterdir():
        path.unlink()
    if then:
        at(then)


# What must be true afterwards.
def closed():
    return not STATE.exists() or json.loads(STATE.read_text())['attempt'] is None


def settled(version, paused):
    """Gene runs this version, healthy, nothing holds coding, and no release is left open."""
    wait("Gene's health", lambda: fresh(ROOT/'data/red/gene-health.json'), 60)
    health, seen = json.loads((ROOT/'data/red/gene-health.json').read_text()), fri('look')['settings']
    image = run('docker', 'inspect', '-f', '{{.Config.Image}}', RED)
    must(health['sha'] == live() == seen['active_sha'] == version and image == 'gene-runtime:'+version and
         health['controls_running'], 'Gene is not the version it should be')
    mark = ROOT/'source/.release-sha'  # Only the release script writes it, so the first version has none.
    must((mark.read_text().strip() if mark.exists() else FIRST) == version, 'the source is of another version')
    must(pin(ROOT/'secrets/worker.env', 'GENE_WORKER_IMAGE') == 'gene-worker:'+version, "the worker's image is another one")
    must(not seen.get('release_hold'), 'coding is still held')
    must((seen['paused'] == 'true') == paused, f'coding is {"on" if paused else "off"}')
    must(closed(), 'an attempt is still open')
    for folder in (ROOT/'staging').glob('batch-*'):
        ends = (folder/'journal').read_text().splitlines()[-1:]
        must(ends in (['resumed'], ['resumed_old']), f'a release is still open at {ends}')


def went_live(fix):
    seen = fix.look()
    must(seen['row']['state'] == 'live', f'the row says {seen["row"]["state"]}')
    must(isinstance(seen['row']['restart_s'], int), 'the row has no downtime')
    settled(fix.sha, paused=False)
    done = fix.look(settle=True)['job']  # Fri's own next step: the job moves, so the worker marks the pull request.
    must((done['state'], done['approved_by'], done['approved_sha']) == ('approved', 'policy:existing-features-v1', fix.sha),
         'Fri did not take it as live')


def went_back(fix):
    seen = fix.look()
    must(seen['row']['state'] == 'taken_back' and seen['row']['restart_s'] is None, f'the row says {seen["row"]}')
    settled(fix.base, paused=True)
    must(not (ROOT/'releases'/fix.sha).exists(), "the fix's commands are still there")
    must(fix.look(settle=True)['job']['state'] == 'rejected', 'Fri did not take it as taken back')


def clean():
    """Made-up time passes: the owner turns coding on again, and the day's two switches are over."""
    fri('coding', on=True)
    if STATE.exists():
        STATE.write_text(json.dumps(json.loads(STATE.read_text()) | {'switches': []}))


def untouched(before, fix, state, words):
    """Nothing happened to Gene, coding stays on, and the row and the log say why."""
    said, row = log(), fix.look()['row']
    must(row['state'] == state, f'the row says {row["state"]}')
    must(words in (row['reason'] if state == 'refused' else said), f'not said: {words}')
    must(container() == before, 'Gene was restarted')
    must(not (ROOT/'releases'/fix.sha).exists(), "the fix's commands are there")
    settled(fix.base, paused=False)


# The cases. Each is one line in the summary.
def refused(words, change=None, **options):
    before, fix = container(), Fix(**options)
    if change:
        change(fix)
    once()
    untouched(before, fix, 'refused', words)


CHANGED = 'the request or its checks changed after my yes.'
TOO_MUCH = 'it changes more than a fix may change by itself.'
NO_FAULT = "its new test doesn't show the fault on the live gene."
CLOSED = 'its pull request was changed or closed.'


def no_yes():
    before, fix = container(), Fix(yes=False)
    must(not (ROOT/'data/controller/fix-request').exists(), 'Fri knocked without a yes')
    (ROOT/'data/controller/fix-request').touch()
    once()
    must(not (ROOT/'data/controller/fix-request').exists(), 'the knock was not removed')
    untouched(before, fix, 'no', '')


def older_base():
    old = commit(REPO, FIRST+'~1', {SCORING: scoring(500)})
    def change(fix):
        fix.sha = commit(REPO, old, fix.files)
        both = {'sha': fix.sha, 'base_sha': old}
        fri('edit', job=fix.id, row=both, change=both, proof=both)
        fix.offer()
    refused('gene was updated after my yes.', change)


def while_waiting(step, **given):
    """The answer changes while the fix is built and the running work ends."""
    before, fix = container(), Fix()
    at('mark drained')
    start()
    held('mark drained')
    fri(step, **{key: getattr(fix, value) for key, value in given.items()})
    go()
    ended()
    if step == 'erase':  # Fri's words in the row are gone too, so this run only stops. The next one refuses.
        untouched(before, fix, 'yes', "Fri's yes is gone")
        once()
    untouched(before, fix, 'refused', CHANGED)


def checks():
    before, fix, good = container(), Fix(), ('completed', 'success')
    waiting = "GitHub's checks aren't done"
    for runs in ((), (('push', 'in_progress', None), ('pull_request', *good)), (('pull_request', *good),)):
        fix.offer(checks=runs)
        once()
        untouched(before, fix, 'yes', waiting)
    fix.offer(checks=(('push', 'completed', 'failure'), ('pull_request', *good)))
    once()
    untouched(before, fix, 'refused', "github's checks failed.")


REFUSED = [
    ('4', 'Fri says no', no_yes),
    ('4', 'the yes is for another commit', lambda: refused(CHANGED, lambda fix: fri('edit', job=fix.id, row={'sha': 'a'*40}))),
    ('4', 'the yes is for an older Gene', older_base),
    ('4', 'the yes is older than 23 hours', lambda: refused(
        "it couldn't go live within a day.", lambda fix: fri('edit', job=fix.id, row={'at': time.time()-23.5*3600}))),
    ('4', 'the request was withdrawn', lambda: refused(CHANGED, lambda fix: fri('withdraw', job=fix.id))),
    ('4', 'the request was erased', lambda: refused(CHANGED, lambda fix: fri('erase', member=fix.member))),
    ('4', 'the request became a feature', lambda: refused(CHANGED, lambda fix: fri('feature', job=fix.id))),
    ('5', 'the evidence is not complete', lambda: refused(
        CHANGED, lambda fix: fri('edit', job=fix.id, proof={'base_failed': False}))),
    ('5', 'the test passes without the fix', lambda: refused(NO_FAULT, tests='def test_nothing():\n    assert True\n')),
    ('5', 'the test skips', lambda: refused(
        NO_FAULT, tests="import pytest\n\n\ndef test_nothing():\n    pytest.skip('later')\n")),
    ('5', "the test can't load", lambda: refused(
        NO_FAULT, tests='import not_there\n\n\ndef test_nothing():\n    assert not_there\n')),
    ('6', 'the pull request has a newer commit', lambda: refused(CLOSED, lambda fix: fix.offer(head={
        'sha': 'b'*40, 'ref': f'codex/request-{fix.id}', 'repo': {'full_name': 'HumanMint/gene'}}))),
    ('6', 'two commits', lambda: refused("it isn't exactly one change on the live gene.", twice=True)),
    ('6', 'another repository', lambda: refused(CLOSED, lambda fix: fix.offer(head={
        'sha': fix.sha, 'ref': f'codex/request-{fix.id}', 'repo': {'full_name': 'test/gene'}}))),
    ('6', 'the pull request is closed', lambda: refused(CLOSED, lambda fix: fix.offer(state='closed'))),
    ('7', 'checks missing, running, or green only for the merge with main: waits; red: refused', checks),
    ('8', 'a file outside the list', lambda: refused(TOO_MUCH, files={'src/gene/api.py': '"""Nothing."""\n'})),
    ('8', 'a protected function', lambda: refused(TOO_MUCH, files={CONTROLS: show(REPO, FIRST, CONTROLS).replace(
        '    def catalog(self):\n        result = []\n', '    def catalog(self):\n        result = [None]\n')})),
    ('8', 'a new import', lambda: refused(TOO_MUCH, files={SCORING: 'import os\n'+show(REPO, FIRST, SCORING)+'\n\nos\n'}))]
WAITING = [
    ('5', "the test still fails on the fixed Gene", lambda: refused(
        "its new test doesn't pass on the fixed gene.", tests=test(1000))),
    ('4', 'erased while the installer waits', lambda: while_waiting('erase', member='member')),
    ('4', 'withdrawn while the installer waits', lambda: while_waiting('withdraw', job='id')),
    ('4', 'became a feature while the installer waits', lambda: while_waiting('feature', job='id'))]


def watched(fix, switched, seconds):
    """It may call the watching over only after the whole time, and the row says yes until then. The hold's own time
    counts, so nothing the installer does afterwards can hide a watch that ended early."""
    while not (HOLD/'held').exists():
        must(active(), 'it ended without the end of the watching')
        must(time.time() < switched+seconds+300, 'the watching never ended')
        must(fix.look()['row']['state'] == 'yes', 'called live while it was watched')
        time.sleep(2)
    held('saved passed')
    took = (HOLD/'held').stat().st_ctime-switched
    must(took >= seconds, f'watched for {took:.0f} seconds, not {seconds}')


def goes_live(real=False):
    """With `real`, nothing is shortened: the shipped timer starts it, and the ten minutes are ten minutes."""
    global since
    fix = Fix()
    at('mark gene_recorded')
    if real:
        since = time.time()
        run('systemctl', 'start', 'fix-installer.timer')
        wait('the timer', active, 400)
    else:
        start()
    held('mark gene_recorded')
    must(f'Fix {fix.id}: preparing' in log(), 'its log stays empty while it works')
    switched = time.time()
    go(then='saved passed')
    watched(fix, switched, 600 if real else QUICK['watch'])
    go()
    ended()
    if real:
        run('systemctl', 'stop', 'fix-installer.timer')
    went_live(fix)
    return fix


def next_release():
    """A maintainer's next release has to hold the live fix."""
    behind, ahead = commit(REPO, FIRST, {NUMBERS: show(REPO, FIRST, NUMBERS)+'\n# Next.\n'}), commit(
        REPO, live(), {NUMBERS: show(REPO, FIRST, NUMBERS)+'\n# Next.\n'})
    without, with_it = release('baseline', behind), release('baseline', ahead)
    must(without.returncode and 'is not shown to contain the live' in without.stderr, 'a release without the fix was let in')
    must(with_it.returncode == 0, 'a release with the fix was not let in')
    shutil.rmtree(ROOT/'staging'/f'batch-{ahead}-{pin(FRI_ROOT/"release.env", "FRI_RELEASE_SHA")}')


def undone():
    """The steps in docs/operations.md for a fix that stayed live."""
    fixed = live()
    folder = next((ROOT/'staging').glob(f'batch-{fixed}-*'))
    fri('coding', on=False)
    for phase in ('rollback-gene', 'resume-old'):
        done = release(phase, fixed, INSTALLER, BATCH_ATTEMPT=folder.name.split('-')[-1])
        must(done.returncode == 0, f'{phase}: {done.stderr[-300:]}')
    settled(FIRST, paused=True)


def release(phase, sha, folder=ROOT/'source/ops/maintainer', **options):
    return subprocess.run(['bash', folder/'batch-release.sh', phase, sha,
                           pin(FRI_ROOT/'release.env', 'FRI_RELEASE_SHA')], env=os.environ | options, capture_output=True, text=True)


def breaks_at_start():
    controls = show(REPO, live(), CONTROLS)
    broken = controls.replace('        self.task = asyncio.create_task(self.run())\n', '        self.task = self.missing\n')
    must(broken != controls, 'nothing was broken')
    fix = Fix(files={CONTROLS: broken})
    once()
    went_back(fix)
    clean()


def broken_later():
    numbers = show(REPO, live(), NUMBERS)
    line = '    async def refresh(self, channel_id, message_id):\n'
    must(line in numbers, 'nothing was broken')
    return Fix(files={NUMBERS: numbers.replace(line, line+'        await self.missing\n')})


def react():
    (ROOT/'data/red/test-reaction').touch()  # Gene's user reads it; the first reaction reaches the broken function.


def breaks_in_minute_five():
    fix = broken_later()
    at('mark gene_recorded')
    start()
    held('mark gene_recorded')
    go()
    time.sleep(300)
    must(active() and fix.look()['row']['state'] == 'yes', 'it ended before minute five')
    react()
    ended()
    went_back(fix)
    clean()


def way_back_comes_first():
    """Everything that holds a switch at once: none of it may hold a way back, nor one that a fresh start has to finish."""
    fix = broken_later()
    at('watching')
    start()
    held('watching')
    foreign = ROOT/'staging'/f'batch-{"c"*40}-{"d"*40}'
    foreign.mkdir()
    own = next((ROOT/'staging').glob(f'batch-{fix.sha}-*'))
    shutil.copy(own/'manifest.json', foreign)
    (foreign/'journal').write_text('baseline\nintent:pause\n')
    settings(QUICK | {'closed_hours': ['00:00', '24:00'], 'free_gb': 100000})
    machine('test-backup', on=True)
    machine('test-github', on=False)
    players(1, 1)
    fri('coding', on=False)
    STATE.write_text(json.dumps(json.loads(STATE.read_text()) | {'switches': [time.time()]*2}))
    react()
    go(then='mark intent:rollback')
    held('mark intent:rollback')
    kill()
    ended()
    shutil.rmtree(foreign)
    settings(QUICK)
    machine('test-backup', on=False)
    github_up()
    players(0, 0)
    went_back(fix)
    clean()


def song():
    """A song at every moment before Gene stops; then it ends, and Gene, idle in voice, gets the fix."""
    before, fix = container(), Fix()
    players(1, 1)
    once()
    untouched(before, fix, 'yes', 'a song is playing')
    players(0, 0)
    at('mark staged')  # It starts during the build.
    start()
    held('mark staged')
    players(1, 1)
    go()
    ended()
    untouched(before, fix, 'yes', 'a song is playing')
    players(0, 0)
    at('mark drained')  # It starts after the last look, at the switch itself.
    start()
    held('mark drained')
    go(then='mark intent:pause')
    held('mark intent:pause')
    players(1, 1)
    go()
    ended()
    untouched(before, fix, 'yes', 'gene did not finish')
    players(0, 0)
    at('moved cogs')  # It starts in the last second, with the switch under way.
    start()
    held('moved cogs')
    players(1, 1)
    go()
    ended()
    untouched(before, fix, 'yes', 'gene did not finish')
    players(1, 0)
    once()
    went_live(fix)
    players(0, 0)


def holds():
    """Every reason to wait, one after another, on the same yes."""
    before, fix = container(), Fix()

    def waits(words):
        once()
        must(words in log(), f'not said: {words}')
        must(fix.look()['row']['state'] == 'yes' and container() == before, 'it did not wait')
    other = commit(REPO, live(), {NUMBERS: show(REPO, live(), NUMBERS)+'\n# Next.\n'})
    with open(ROOT/'batch-release.lock', 'a') as lock:  # A release command at work.
        fcntl.flock(lock, fcntl.LOCK_EX)
        waits('another release command is running')
    must(release('baseline', other).returncode == 0, 'the other release did not start')
    waits('another release is open')
    must(release('drain', other).returncode == 0, 'the other release did not drain')
    waits('coding is off or held by a release')
    must(release('resume-old', other).returncode == 0, 'the other release did not close')
    settings(QUICK | {'closed_hours': ['00:00', '24:00']})
    waits('it is close to the daily backup')
    settings(QUICK | {'backup_units': ['test-unknown.service']})
    waits('a backup is running, or its service is unknown')
    settings(QUICK)
    machine('test-backup', on=True)
    waits('a backup is running, or its service is unknown')
    machine('test-backup', on=False)
    fri('coding', on=False)
    waits('coding is off or held by a release')
    fri('coding', on=True)
    settings(QUICK | {'free_gb': 100000})
    waits('there is too little free disk space')
    settings(QUICK)
    machine('test-github', on=False)
    waits('GitHub gives no answer')
    github_up()
    once()
    went_live(fix)


def third_switch():
    goes_live()
    before, fix = container(), Fix()
    once()
    untouched(before, fix, 'yes', 'two fixes were switched in the last 24 hours')


# Case 11: killed at every point where something was just recorded or moved.
BEFORE = ['saved started', 'mark baseline', 'built an image', 'mark staged', 'mark rehearsed', 'mark intent:pause',
          'mark drained', 'mark gene_attempted', 'mark intent:embedded_claim', 'mark intent:cogs', 'moved cogs']
SWITCH = ['mark intent:red_stop', 'mark intent:source_swap', 'moved installed-source', 'moved source', 'mark intent:env',
          'mark intent:worker', 'mark intent:start_new', 'started Gene', 'mark intent:record', 'mark gene_recorded', 'watching']
CLOSING = ['saved passed', 'mark fri_switched', 'mark evals_started', 'mark evaluated', 'mark verified_off',
           'mark intent:services', 'mark resumed', 'wrote live', 'saved closed']
WAY_BACK = ['mark intent:rollback', 'mark done:downgrade', 'moved failed-source', 'moved source', 'started Gene',
            'mark gene_rolled_back', 'wrote taken_back', 'mark intent:services_old', 'mark resumed_old', 'saved closed']


def recovered(point, down):
    """Kill it there, and wait until the recorded attempt is at its end. GitHub is gone meanwhile: no way back may need it,
    and the next try waits for it. With `down` Fri is gone too, until the installer has looked once."""
    held(point)
    kill()
    machine('test-github', on=False)
    if down:
        run('docker', 'stop', FRI)
    ended()
    if down:
        fri_up()
        for _ in range(4):
            if not closed():
                time.sleep(QUICK['rollback_again']/2)
                once()
    must(closed(), 'the attempt never ended')


def killed_before(points, down):
    """Gene never stopped: the yes stays, and the next try starts from the beginning."""
    before, fix = container(), Fix()
    for point in points:
        def one():
            at(point)
            start()
            recovered(point, down)
            untouched(before, fix, 'yes', '')
            github_up()
        case('11', f'killed at "{point}"'+', Fri and GitHub down'*down, one)
    case('11', 'after all that it goes live', lambda: (once(), went_live(fix)))


def killed_in_switch(points, down):
    """Gene had stopped, or was new for less than ten minutes: the fix is taken back."""
    for point in points:
        def one():
            fix = Fix()
            at(point)
            start()
            recovered(point, down)
            went_back(fix)
            clean()
            github_up()
        case('11', f'killed at "{point}"'+', Fri and GitHub down'*down, one)


def killed_on_the_way(points, down, back):
    """One attempt, killed at each step of its closing or its way back. It still comes to the same end. With `down` Fri is
    gone after every kill until the installer has looked, and GitHub from the first kill until all is over."""
    fix = Fix()
    at('watching' if back else points[0])
    start()
    if back:
        held('watching')
        kill(then=points[0])
        if down:
            machine('test-github', on=False)
    for point, following in zip(points, [*points[1:], None]):
        def one():
            held(point)
            kill(then=following)
            if down:
                machine('test-github', on=False)
                run('docker', 'stop', FRI)
                time.sleep(15)  # The restarted installer finds both gone.
                fri_up()
            if following:
                until = time.monotonic()+600
                while not (HOLD/'held').exists():
                    if not active():  # It waits for the timer's next run.
                        time.sleep(5)
                        start()
                    must(time.monotonic() < until, f'it never came to "{following}"')
                    time.sleep(0.2)
            else:
                ended()
                (went_back if back else went_live)(fix)
        case('11', f'{"way back" if back else "closing"} killed at "{point}"'+', Fri and GitHub down'*down, one)
    clean()
    github_up()


def each(cases):
    for number, name, run_it in cases:
        case(number, name, run_it)


GROUPS = {
    'live': lambda: (settings(SETTINGS), case('1', 'a good fix, with the real timer and ten minutes', lambda: goes_live(True)),
                     case('14', 'the next release without the live fix is refused, with it let in', next_release),
                     case('1', 'the fix is undone by hand, as the docs say', undone)),
    'minute-five': lambda: (settings(SETTINGS), case('3', 'breaks in minute five of ten', breaks_in_minute_five)),
    'breaks': lambda: (case('2', 'breaks at start', breaks_at_start),
                       case('10', 'nothing holds a way back', way_back_comes_first)),
    'refused': lambda: each(REFUSED),
    'waiting': lambda: each(WAITING),
    'song': lambda: case('9', 'a song before, during the build and at the switch waits; idle in voice goes ahead', song),
    'holds': lambda: (case('10', 'release running or open, backup, coding off, disk, GitHub: waits', holds),
                      case('10', 'the third switch in a day waits', third_switch)),
    'kill-closing': lambda: killed_on_the_way(CLOSING, False, back=False),
    'kill-closing-down': lambda: killed_on_the_way(CLOSING, True, back=False),
    'kill-back': lambda: killed_on_the_way(WAY_BACK, False, back=True),
    'kill-back-down': lambda: killed_on_the_way(WAY_BACK, True, back=True)}
for down in (False, True):
    for index in range(2):
        GROUPS[f'kill-before-{index+1}{"-down"*down}'] = lambda index=index, down=down: killed_before(BEFORE[index::2], down)
    for index in range(3):
        GROUPS[f'kill-switch-{index+1}{"-down"*down}'] = lambda index=index, down=down: killed_in_switch(SWITCH[index::3], down)


def case(number, name, run_it):
    began, at_clock = time.monotonic(), int(time.time())
    try:
        run_it()
        result = 'passed'
    except (Failed, SystemExit, OSError, LookupError, ValueError) as error:
        result = f'FAILED: {type(error).__name__}: {error}'
    line = f'| {number} | {name} | {result.splitlines()[0][:200]} | {time.monotonic()-began:.0f} s |'
    print(line, flush=True)
    with open(os.environ.get('GITHUB_STEP_SUMMARY', '/dev/null'), 'a') as summary:
        summary.write(line+'\n')
    said = run('journalctl', '-u', SERVICE, '-o', 'cat', '--since', f'@{at_clock}', '--no-pager').splitlines()
    print('\n'.join('    '+text for text in said if text.startswith(('Fix ', 'Waiting: ')) or 'Killing' in text or 'killed' in text))
    if result != 'passed':
        print(result)
        diagnose()
        sys.exit(1)


def diagnose():
    """All of it made up: the installer's lines, how each release command ended, and Gene's last words."""
    print('--- installer\n'+run('journalctl', '-u', SERVICE, '-o', 'short-iso', '--no-hostname', '-n', '60', '--no-pager'))
    print('--- GitHub was asked\n'+run('journalctl', '-u', 'test-github', '-o', 'cat', '-n', '20', '--no-pager'))
    asked_now = subprocess.run(['git', 'ls-remote', 'https://github.com/HumanMint/gene.git', 'HEAD'], capture_output=True, text=True)
    print(f'--- and says to git now\n{asked_now.stdout}{asked_now.stderr}')
    actions = ROOT/'production-actions.jsonl'
    for line in actions.read_text().splitlines()[-12:] if actions.exists() else []:
        row = json.loads(line)
        print(row['at'], row['action'], row['outcome'], row['duration_s'])
    for journal in sorted((ROOT/'staging').glob('batch-*/journal'), key=lambda path: path.stat().st_mtime)[-2:]:
        print('--- journal\n'+' '.join(journal.read_text().split()))
    for name in (RED, FRI):
        shown = subprocess.run(['docker', 'logs', '--tail', '30', name], capture_output=True, text=True)
        print(f'--- {name}\n{shown.stdout[-3000:]}{shown.stderr[-3000:]}')


if __name__ == '__main__':
    FIRST = live()
    settings(QUICK)
    fri('coding', on=True)  # A new installation starts with it off.
    # Fri asks the installer only if its mark is there; it renews that on every run.
    once()
    with open(os.environ.get('GITHUB_STEP_SUMMARY', '/dev/null'), 'a') as summary:
        summary.write(f'### {sys.argv[1]}\n\n| Case | What happens | Result | Time |\n|---|---|---|---|\n')
    GROUPS[sys.argv[1]]()
