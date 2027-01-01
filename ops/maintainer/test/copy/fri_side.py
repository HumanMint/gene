"""One step on Fri's side, with Fri's own code on the copy's database. It runs inside Fri's image: cases.py sends it the
step's name and values, and reads one line of JSON. Steps marked `edit` write what Fri itself never would."""

import json
import sys
import time
from pathlib import Path

from fri.state import repair_policy, repair_store
from fri.state.repair_decisions import decide, undecided
from fri.state.store import Store

step, given = sys.argv[1], json.loads(sys.argv[2])
store = Store(Path('/controller-data/gene.sqlite3'))


def report(member):
    """A member's report, taken by the coding worker. The day's limit on reports is no part of the copy."""
    source = str(int((time.time()*1000-1420070400000)) << 22)
    with store.connection() as db:
        db.execute('UPDATE jobs SET created=created-2*86400')
    answer = repair_store.request(store, {
        'guild_id': '100', 'user_id': member, 'conversation_id': 'public:300', 'revision': 0,
        'body': 'Assessment: the vote counter has no lower end.', 'source': {
            'kind': 'discord_message', 'id': source, 'user_id': member, 'display_name': 'test-member', 'channel_id': '300',
            'guild_id': '100'}})
    assert answer['accepted'], answer
    job = store.claim(store.status()['active_sha'])
    assert job and job['id'] == answer['id'], 'the worker got another job'
    return {'id': job['id'], 'lease': job['lease'], 'ref': job['repair']['request_ref']}


def finish(job, sha, base, pr, digest, yes=True):
    """The worker's finished change, and Fri's answer to it."""
    verdict = {'decision': 'allow', 'reason': 'It only fixes that.', 'model': repair_policy.REVIEW_MODEL,
               'effort': repair_policy.REVIEW_EFFORT}
    store.finish_build(job['id'], job['lease'], {
        'sha': sha, 'base_sha': base, 'branch': 'codex/request-'+job['id'], 'pr': pr, 'tests_passed': True,
        'url': f'https://github.com/HumanMint/gene/pull/{pr}', 'summary': 'A test change', 'repair_verification': {
            'policy': repair_policy.POLICY, 'sha': sha, 'base_sha': base, 'request_ref': job['ref'], 'baseline_passed': True,
            'base_failed': True, 'candidate_passed': True, 'regression_hash': digest,
            'regression_path': repair_policy.regression_path(job['id']), 'verification': verdict, 'review': verdict}})
    waiting = undecided(store)
    assert waiting and waiting['id'] == job['id'], 'Fri has nothing to decide'
    return decide(store, job['id'], sha, yes, 'it only fixes that.', 'votes had no lower end.', 'votes')


def edit(job, row=None, change=None, proof=None):
    with store.connection() as db:
        proposal = json.loads(db.execute('SELECT proposal FROM jobs WHERE id=?', (job,)).fetchone()[0])
        proposal.update(change or {})
        proposal['repair_verification'].update(proof or {})
        db.execute('UPDATE jobs SET proposal=? WHERE id=?', (json.dumps(proposal), job))
        for name, value in (row or {}).items():
            db.execute(f'UPDATE repair_decisions SET {name}=? WHERE job_id=?', (value, job))


def feature(job):
    with store.connection() as db:
        repair_store.escalate(store, db, job, 'it is a new feature.')


def look(job=None):
    if given.get('settle'):
        undecided(store)
    with store.connection() as db:
        def one(query, *values):
            row = db.execute(query, values).fetchone()
            return dict(row) if row else {}
        return {'settings': {row['key']: row['value'] for row in db.execute('SELECT key,value FROM settings')},
                'row': one('SELECT * FROM repair_decisions WHERE job_id=?', job),
                'job': one('SELECT state,approved_by,approved_sha FROM jobs WHERE id=?', job)}


steps = {'report': report, 'finish': finish, 'edit': edit, 'feature': feature,
         'look': lambda job=None, settle=False: look(job),
         'coding': lambda on: store.set_paused(not on, 'test-owner'),
         'withdraw': lambda job: store.reject(job, 'test-owner'),
         'erase': lambda member: store.erase_user(member)}
print(json.dumps(steps[step](**given), default=str))
