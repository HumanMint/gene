"""The coding worker around its agent: what it may see and spend, when it stops, and how it follows a pull request."""

import json
import logging
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from worker_harness import TOKEN, answered, git, make_worker  # noqa: E402

from gene.usage import parse_usage  # noqa: E402
from gene.worker import Lost  # noqa: E402

FEATURE, REPAIR = '7-feature', '1-crash'


def finish(worker):
    [result] = worker.api.sent('finish')
    return result


def published(worker):
    return git(worker.remote, 'branch', '--format=%(refname:short)').split() != ['main'] or bool(worker.github.pulls)


def test_the_agent_gets_the_worktree_and_its_sign_in_and_tests_get_neither_network_nor_sign_in(tmp_path, monkeypatch):
    monkeypatch.setenv('GENE_WORKER_TOKEN', 'controller-token')
    worker = make_worker(tmp_path, monkeypatch, REPAIR)
    worker.tick()
    assert finish(worker)['proposal']
    seen = set()
    for call, stage in zip(worker.docker.calls, worker.docker.stages()):
        command = call[next(n for n, word in enumerate(call) if word.startswith('gene-coding:'))+1:]
        assert not any(TOKEN in word or 'controller-token' in word for word in call)
        assert {'--cap-drop=ALL', '--security-opt=no-new-privileges', '--read-only', '--pids-limit=256'} <= set(call)
        mount = next(word for word in call if ',dst=/workspace' in word)
        if command[0] != 'claude':
            assert '--network=none' in call and 'CLAUDE_CODE_OAUTH_TOKEN' not in call and mount.endswith(',readonly')
            continue
        seen.add(stage)
        writes = stage in ('reproduce', 'code')
        assert '--network=none' not in call and mount.endswith(',readonly') is not writes
        assert any(word.endswith('.git,dst=/workspace/.git,readonly') for word in call)
        tools = command[command.index('--tools')+1]
        assert tools == command[command.index('--allowedTools')+1] == (
            'Read,Edit,Write,Glob,Grep' if writes else 'Read,Glob,Grep')
        assert command[command.index('--model')+1] == 'claude-opus-5-6' and command[command.index('--effort')+1] == 'high'
        assert command[command.index('--max-budget-usd')+1] == ('3.00' if stage == 'code' else '1.50')
        assert json.loads(command[command.index('--settings')+1])['permissions']['deny'] == [
            'Read(//proc/**)', 'Edit(//proc/**)']
    assert seen == {'reproduce', 'verify', 'code', 'review'}
    usage = worker.api.sent('usage')
    assert len(usage) == 4 and len({row['attempt_id'] for row in usage}) == 4
    assert all(row['provider'] == 'claude_plan' and row['cost_micros'] == 250_000 for row in usage)


def test_only_the_neutral_report_reaches_the_agent_whatever_else_a_job_carries(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    worker = make_worker(tmp_path, monkeypatch, REPAIR)
    worker.api.job.update(user_id='111122223333444455', guild_id='555544443333222211', source_id='repair:99887766',
                          source_url='https://discord.com/channels/1/2/3', memories=[{'body': 'a saved fact'}],
                          result='an older answer')
    worker.tick()
    pull = worker.github.pulls[7]
    log = git(worker.remote, 'log', '-1', '--format=%B', finish(worker)['proposal']['branch'])
    everything = '\n'.join([*worker.docker.prompts, pull['title'], pull['body'], log, caplog.text])
    for private in ('111122223333444455', '555544443333222211', '99887766', 'discord.com', 'a saved fact', 'an older answer'):
        assert private not in everything


@pytest.mark.parametrize('where', ['output', 'file'])
def test_a_sign_in_in_the_output_or_the_change_throws_everything_away(tmp_path, monkeypatch, where):
    worker = make_worker(tmp_path, monkeypatch, FEATURE)

    def leak(root, prompt):
        (root/'cogs/numbers/note.md').write_text(TOKEN if where == 'file' else 'fine')
        return [answered(result=TOKEN if where == 'output' else 'done')], 0
    worker.docker.instead['code'] = leak
    worker.tick()
    result = finish(worker)
    assert result['outcome'] == 'needs_attention' and 'sign-in' in result['error'] and TOKEN not in json.dumps(result)
    assert not published(worker) and worker.docker.stages() == ['code']


@pytest.mark.parametrize('event', [
    answered(3.01), answered(None), answered(2.0, subtype='error_max_budget_usd', is_error=True),
    answered(None, subtype='error_during_execution', is_error=True, api_error='rate_limit')])
def test_a_reached_or_unknown_cost_stops_the_job_without_another_try(tmp_path, monkeypatch, event):
    worker = make_worker(tmp_path, monkeypatch, FEATURE)
    worker.docker.instead['code'] = lambda root, prompt: ([event], 1 if event['is_error'] else 0)
    worker.tick()
    assert finish(worker)['outcome'] == 'needs_attention' and 'spending cap' in finish(worker)['error']
    assert worker.docker.stages() == ['code'] and len(worker.api.sent('usage')) == 1 and not published(worker)


@pytest.mark.parametrize('before,caps', [
    (0, ['1.50', '1.50', '3.00', '1.50']), (5_600_000, ['1.50', '1.50', '1.40', '1.15']), (7_000_000, ['0.50', '0.25']),
    (7_499_000, []), (9_000_000, [])])
def test_seven_and_a_half_dollars_cover_every_stage_and_return_to_the_queue(tmp_path, monkeypatch, before, caps):
    worker = make_worker(tmp_path, monkeypatch, REPAIR)
    worker.api.job['cost_micros'] = before  # Each scripted stage adds $0.25.
    worker.tick()
    assert caps == [call[call.index('--max-budget-usd')+1] for call in worker.docker.calls if '--max-budget-usd' in call]
    assert bool(finish(worker).get('proposal')) is (len(caps) == 4)
    assert len(caps) == 4 or 'spending cap for one job' in finish(worker)['error']


def test_the_cap_covers_both_tries(tmp_path, monkeypatch):
    worker = make_worker(tmp_path, monkeypatch, FEATURE)

    def broken(root, prompt):
        (root/'tests/features/test_new.py').write_text('def test_new():\n    assert False\n')
        return [answered(2.0)], 0
    worker.docker.instead['code'] = broken
    worker.tick()
    caps = [call[call.index('--max-budget-usd')+1] for call in worker.docker.calls if '--max-budget-usd' in call]
    assert caps == ['3.00', '1.00'] and 'spending cap' in finish(worker)['error']
    assert 'assert False' in worker.docker.prompts[1] and 'untrusted output' in worker.docker.prompts[1]


@pytest.mark.parametrize('error,outcome', [('rate_limit', 'waiting'), ('overloaded', 'waiting'),
                                           ('authentication_failed', 'needs_attention'), (None, 'needs_attention')])
def test_a_used_up_plan_puts_the_job_back_and_other_failures_reach_the_owner(tmp_path, monkeypatch, error, outcome):
    worker = make_worker(tmp_path, monkeypatch, FEATURE)
    event = answered(0, is_error=True, subtype='error_during_execution', **({'api_error': error} if error else {}))
    worker.docker.instead['code'] = lambda root, prompt: ([event], 1)
    worker.tick()
    assert finish(worker)['outcome'] == outcome and worker.docker.stages() == ['code']
    assert worker.rest == (1800 if outcome == 'waiting' else 0)


def test_with_the_plan_used_up_it_rests_half_an_hour_but_keeps_following_pull_requests(tmp_path, monkeypatch):
    worker = make_worker(tmp_path, monkeypatch, FEATURE)
    worker.rest = 1800
    pull = worker.github.add(7, 'codex/request-job', 'b'*40)
    worker.api.jobs = [{'id': 'job', 'state': 'rejected', 'sha': 'b'*40, 'pr': 7}]
    worker.tick()
    assert pull['state'] == 'closed' and not worker.api.sent('claim')
    worker.clock.now = 1800
    worker.tick()
    assert worker.api.sent('claim') and finish(worker)['proposal']


def test_an_agent_that_changes_nothing_explains_itself_to_the_owner(tmp_path, monkeypatch):
    worker = make_worker(tmp_path, monkeypatch, FEATURE)
    worker.docker.instead['code'] = lambda root, prompt: ([answered(result='This needs a maintainer.')], 0)
    worker.tick()
    assert finish(worker) == {'lease': 'lease', 'outcome': 'needs_attention', 'error': 'This needs a maintainer.'}


def test_after_25_minutes_the_job_stops_even_while_hosted_checks_run(tmp_path, monkeypatch):
    worker = make_worker(tmp_path, monkeypatch, FEATURE)
    worker.github.checks = [None]
    worker.tick()
    assert 1500 <= worker.clock.now <= 1520 and '25 minutes' in finish(worker)['error']


def test_checks_that_pass_after_25_minutes_are_too_late(tmp_path, monkeypatch):
    worker = make_worker(tmp_path, monkeypatch, FEATURE)
    worker.github.checks = [None]*75+[True]  # One look every 20 seconds.
    worker.tick()
    assert '25 minutes' in finish(worker)['error']


@pytest.mark.parametrize('checks,state', [([None, None, True], 'open'), ([None, False], 'closed')])
def test_the_owner_hears_only_after_the_hosted_checks(tmp_path, monkeypatch, checks, state):
    worker = make_worker(tmp_path, monkeypatch, FEATURE)
    worker.github.checks = checks
    worker.tick()
    assert bool(finish(worker).get('proposal')) is (state == 'open')
    worker.tick()
    assert worker.github.pulls[7]['state'] == state


def test_github_errors_while_the_checks_run_cost_nothing(tmp_path, monkeypatch):
    worker = make_worker(tmp_path, monkeypatch, FEATURE)
    worker.github.checks = [None, httpx.ConnectTimeout('slow'), httpx.HTTPError('502'), True]
    worker.tick()
    assert finish(worker)['proposal'] and worker.clock.now == 60


@pytest.mark.parametrize('fault,left', [('sign-in', 1), ('refused', 2), ('answer lost', 1), ('refused', 3)])
def test_github_faults_while_publishing_cost_no_finished_change_and_open_no_second_one(tmp_path, monkeypatch, fault, left):
    worker = make_worker(tmp_path, monkeypatch, FEATURE)
    faults, call = [httpx.HTTPError('502')]*left, worker.github.call

    def flaky(method, path, data=None):
        if method == 'POST' and faults:
            if fault == 'answer lost':
                call(method, path, data)
            raise faults.pop()
        return call(method, path, data)

    def sign_in():
        if fault == 'sign-in' and faults:
            raise faults.pop()
        return {}
    worker.github.call, worker.github.git_environment = flaky, sign_in
    worker.tick()
    assert bool(finish(worker).get('proposal')) is (left < 3) and list(worker.github.pulls) == ([7] if left < 3 else [])


def test_a_job_with_an_odd_field_is_answered_at_once(tmp_path, monkeypatch):
    worker = make_worker(tmp_path, monkeypatch, FEATURE)
    worker.api.job['cost_micros'] = None
    worker.tick()
    assert finish(worker)['outcome'] == 'failed' and not worker.docker.calls


def test_a_change_the_hosted_checks_never_run_for_goes_to_a_maintainer(tmp_path, monkeypatch):
    worker = make_worker(tmp_path, monkeypatch, FEATURE)

    def words(root, prompt):
        (root/'docs/features').mkdir(parents=True)
        (root/'docs/features/numbers.md').write_text('# Numbers\n')
        return [answered()], 0
    worker.docker.instead['code'] = words
    worker.tick()
    assert 'only changed documentation' in finish(worker)['error'] and worker.docker.stages() == ['code']


def test_a_file_that_hides_itself_or_the_diff_is_refused(tmp_path, monkeypatch):
    worker = make_worker(tmp_path, monkeypatch, FEATURE)

    def hide(root, prompt):
        (root/'cogs/numbers/extra.py').write_text('VALUE = 1\n')
        (root/'cogs/.gitignore').write_text('.gitignore\n.gitattributes\n')
        (root/'cogs/.gitattributes').write_text('*.py -diff\n')
        return [answered()], 0
    worker.docker.instead['code'] = hide
    worker.tick()
    assert 'parts it may not touch' in finish(worker)['error'] and 'review' not in worker.docker.stages()


def test_a_file_the_repository_ignores_is_published_with_the_rest(tmp_path, monkeypatch):
    worker = make_worker(tmp_path, monkeypatch, FEATURE)

    def words(root, prompt):
        (root/'cogs/numbers/build').mkdir()
        (root/'cogs/numbers/build/words.txt').write_text('one two\n')
        return [answered()], 0
    (tmp_path/'source/.gitignore').write_text('build/\n')
    git(tmp_path/'source', 'commit', '-qam', 'Ignore build')
    git(tmp_path/'source', 'push', '-q', worker.remote, 'main')
    worker.docker.instead['code'] = words
    worker.tick()
    assert git(worker.remote, 'show', '--format=', '--name-only', finish(worker)['proposal']['sha']) == (
        'cogs/numbers/build/words.txt')


@pytest.mark.parametrize('change', [{'state': 'closed'}, {'mergeable': False}, {'head': {'sha': 'f'*40}},
                                    {'base': {'ref': 'other'}}, {'mergeable': None}])
def test_a_pull_request_that_changed_during_the_hosted_checks_is_not_offered(tmp_path, monkeypatch, change):
    worker = make_worker(tmp_path, monkeypatch, FEATURE)
    add = worker.github.add
    worker.github.add = lambda *arguments, **changes: add(*arguments, **changes, **change)
    worker.tick()
    result = finish(worker)
    assert result['outcome'] == 'needs_attention'
    assert ('25 minutes' if change == {'mergeable': None} else 'changed') in result['error']


@pytest.mark.parametrize('route', ['heartbeat', 'finish'])
def test_a_job_withdrawn_while_building_leaves_no_checkout_and_no_open_pull_request(tmp_path, monkeypatch, route):
    worker = make_worker(tmp_path, monkeypatch, FEATURE)
    worker.api.lose('finish', taken=False, answer=409)
    if route == 'heartbeat':
        worker.api.lose('heartbeat', taken=False, answer=409)
    worker.tick()
    assert not (worker.root/'checkout').exists()
    worker.tick()
    assert [pull['state'] for pull in worker.github.pulls.values()] == (['closed'] if route == 'finish' else [])


@pytest.mark.parametrize('answer', [None, 502])
@pytest.mark.parametrize('taken', [True, False])
def test_a_lost_answer_is_settled_by_what_fri_really_took(tmp_path, monkeypatch, taken, answer):
    worker = make_worker(tmp_path, monkeypatch, FEATURE)
    post = worker.api.post
    worker.api.lose('finish', taken=taken, answer=answer)
    with pytest.raises(Lost):
        worker.tick()
    assert [set(data) for data in worker.api.sent('finish')] == [{'lease', 'proposal'}]*taken  # And never "it failed".
    assert worker.github.pulls[7]['state'] == 'open' and not (worker.root/'checkout').exists()
    worker.api.post = post
    worker.tick()
    assert worker.github.pulls[7]['state'] == ('open' if taken else 'closed')


def test_a_job_that_failed_after_its_push_can_be_published_again(tmp_path, monkeypatch):
    worker = make_worker(tmp_path, monkeypatch, FEATURE)
    job = dict(worker.api.job)
    worker.github.checks = [False]
    worker.tick()
    source = tmp_path/'source'
    (source/'docs').mkdir()
    (source/'docs/other.md').write_text('Main moved on.\n')
    git(source, 'add', '-A')
    git(source, 'commit', '-qm', 'Other work')
    git(source, 'push', '-q', worker.remote, 'main')
    worker.api.job, worker.github.checks = job, [True]  # The owner allowed it once more.
    worker.tick()
    first, second = worker.api.sent('finish')
    assert first['outcome'] == 'needs_attention' and second['proposal']['pr'] == 8
    assert second['proposal']['sha'] == git(worker.remote, 'rev-parse', second['proposal']['branch'])
    assert second['proposal']['base_sha'] == git(source, 'rev-parse', 'HEAD')
    assert [worker.github.pulls[number]['state'] for number in (7, 8)] == ['closed', 'open']


def test_a_pull_request_left_by_a_crash_is_closed_and_nobody_elses_is(tmp_path, monkeypatch):
    worker = make_worker(tmp_path, monkeypatch, FEATURE)
    worker.api.job = None
    pulls = [worker.github.add(3, 'codex/request-lost', 'a'*40), worker.github.add(4, 'codex/request-asked', 'b'*40),
             worker.github.add(5, 'claude/other', 'c'*40),
             worker.github.add(6, 'codex/request-person', 'd'*40, user={'type': 'User'})]
    worker.api.jobs = [{'id': 'asked', 'state': 'review', 'sha': 'b'*40, 'pr': 4}]
    worker.tick()
    assert [pull['state'] for pull in pulls] == ['closed', 'open', 'open', 'open']
    assert pulls[1]['body'] == 'codex_verdict: pending' and not worker.api.sent('settle')  # The owner hasn't answered.


def test_no_job_is_taken_when_another_release_went_live_meanwhile(tmp_path, monkeypatch):
    worker = make_worker(tmp_path, monkeypatch, FEATURE)
    prepare = worker.prepare

    def slow(live):
        worker.api.live = 'e'*40
        return prepare(live)
    worker.prepare = slow
    worker.tick()
    assert worker.api.job is not None and not worker.docker.calls and not worker.api.sent('finish')


def test_it_waits_while_main_has_other_packages_than_the_live_bot(tmp_path, monkeypatch):
    worker = make_worker(tmp_path, monkeypatch, REPAIR)
    source = tmp_path/'source'
    (source/'uv.lock').write_text('other packages\n')
    git(source, 'commit', '-qam', 'Update packages')
    git(source, 'push', '-q', worker.remote, 'main')
    worker.tick()
    assert worker.api.job is not None and not worker.docker.calls  # Nothing claimed, so nothing is lost.
    worker.api.live = git(source, 'rev-parse', 'HEAD')
    worker.tick()
    assert worker.api.job is not None  # It fetches Gene again after ten minutes, not every pass.
    worker.clock.now = 600
    worker.tick()
    assert finish(worker)['proposal']


def commit(worker, name, text='More.\n', to='main'):
    """One more commit in the repository on GitHub; returns its hash."""
    source = Path(worker.remote).parent/'source'
    (source/name).parent.mkdir(parents=True, exist_ok=True)
    (source/name).write_text(text)
    git(source, 'add', '-A')
    git(source, 'commit', '-qm', 'More work')
    git(source, 'push', '-q', worker.remote, f'HEAD:{to}')
    return git(source, 'rev-parse', 'HEAD')


def test_a_repair_is_one_commit_on_the_live_version_while_main_is_ahead(tmp_path, monkeypatch):
    worker = make_worker(tmp_path, monkeypatch, REPAIR)
    commit(worker, 'cogs/numbers/unreleased.py', 'VALUE = 1\n')
    worker.tick()
    proposal = finish(worker)['proposal']
    assert proposal['base_sha'] == proposal['repair_verification']['base_sha'] == worker.api.live
    assert git(worker.remote, 'log', '-1', '--format=%P', proposal['sha']) == worker.api.live
    assert git(worker.remote, 'show', '--format=', '--name-only', proposal['sha']).split() == [
        'cogs/gene/gene.py', 'tests/features/test_repair_a1b2c3d4e5f6.py']
    assert 'unreleased' not in git(worker.remote, 'ls-tree', '-r', '--name-only', proposal['sha'])


def test_a_feature_still_starts_from_main(tmp_path, monkeypatch):
    worker = make_worker(tmp_path, monkeypatch, FEATURE)
    main = commit(worker, 'cogs/numbers/unreleased.py', 'VALUE = 1\n')
    worker.tick()
    assert finish(worker)['proposal']['base_sha'] == main != worker.api.live


def test_a_repair_starts_from_main_while_the_workflow_files_differ(tmp_path, monkeypatch):
    worker = make_worker(tmp_path, monkeypatch, REPAIR)
    main = commit(worker, '.github/workflows/checks.yml', 'name: checks\n')
    asked, checked = [], worker.github.checked
    worker.github.checked = lambda sha, times: asked.append(times) or checked(sha, times)
    worker.tick()
    assert finish(worker)['proposal']['base_sha'] == main != worker.api.live
    assert asked == [1]  # Today's rule for the hosted checks too.


def test_a_repair_starts_from_a_live_fix_that_is_not_on_main_yet(tmp_path, monkeypatch):
    worker = make_worker(tmp_path, monkeypatch, REPAIR)
    # A clone doesn't fetch this kind of name, like the commit of an open pull request on GitHub.
    worker.api.live = commit(worker, 'cogs/numbers/earlier.py', 'VALUE = 1\n', to='refs/pull/6/head')
    worker.tick()
    proposal = finish(worker)['proposal']
    assert proposal['base_sha'] == worker.api.live
    assert git(worker.remote, 'log', '-1', '--format=%P', proposal['sha']) == worker.api.live


def test_it_waits_when_the_live_commit_cannot_be_fetched(tmp_path, monkeypatch):
    worker = make_worker(tmp_path, monkeypatch, REPAIR)
    worker.api.live = 'e'*40
    worker.tick()
    assert worker.rest == 600 and not worker.api.sent('claim') and not worker.docker.calls


@pytest.mark.parametrize('second', ['success', 'failure', None])
def test_a_repair_of_the_live_version_waits_for_its_second_hosted_run(tmp_path, monkeypatch, second):
    worker = make_worker(tmp_path, monkeypatch, REPAIR)
    call, looks = worker.github.call, []

    def one_first(method, path, data=None):
        if not path.startswith('commits/'):
            return call(method, path, data)
        looks.append(path)
        return {'check_runs': [
            {'name': name, 'status': 'completed', 'conclusion': conclusion, 'check_suite': {'id': suite}}
            for suite, conclusion in ((1, 'success'), (2, second)) for name in ('images', 'tests')
            if suite == 1 or second and len(looks) > 2]}
    worker.github.call = one_first
    worker.tick()
    result = finish(worker)
    assert bool(result.get('proposal')) is (second == 'success')
    assert len(looks) == 3 if second else '25 minutes' in result['error']
    assert second != 'failure' or 'test suite failed' in result['error']


def test_the_image_is_built_once_per_set_of_packages(tmp_path, monkeypatch):
    from gene import worker as module
    worker = make_worker(tmp_path, monkeypatch, REPAIR)
    built = []

    def docker(arguments, **options):
        if arguments[:3] == ['docker', 'image', 'inspect']:
            return subprocess.CompletedProcess(arguments, 0 if arguments[3] in built else 1, '', '')
        if arguments[:2] == ['docker', 'build']:
            built.append(arguments[arguments.index('-t')+1])
            return subprocess.CompletedProcess(arguments, 0, '', '')
        return worker.docker(arguments, **options)
    monkeypatch.setattr(module.subprocess, 'run', docker)
    for _ in range(2):
        worker.prepare(worker.api.live)
    assert built == [worker.image]


def test_nothing_is_fetched_when_no_job_may_start(tmp_path, monkeypatch):
    worker = make_worker(tmp_path, monkeypatch, FEATURE)
    worker.api.job = None
    monkeypatch.setattr(worker, 'prepare', lambda live: pytest.fail('It fetched Gene'))
    worker.tick()
    assert [path for path, _ in worker.api.posts] == ['/worker/open']


@pytest.mark.parametrize('job_state,change,live,outcome,state', [
    ('approved', {}, False, None, 'open'),
    ('approved', {'merged': True, 'state': 'closed'}, False, None, 'closed'),
    ('approved', {'merged': True, 'state': 'closed'}, True, 'live', 'closed'),
    ('approved', {'mergeable': False}, False, 'changed', 'open'),
    ('approved', {'mergeable': None}, False, None, 'open'),
    ('approved', {'state': 'closed'}, False, 'changed', 'closed'),
    ('approved', {'head': {'sha': 'f'*40}}, False, 'changed', 'open'),
    ('approved', {'head': {'sha': 'f'*40}, 'merged': True, 'state': 'closed'}, True, 'changed', 'closed'),
    ('approved', {'base': {'ref': 'other'}, 'merged': True, 'state': 'closed'}, True, 'changed', 'closed'),
    ('approved', {'body': None}, False, 'changed', 'open'),
    ('approved', {'body': 'codex_verdict: no-blocking @ '+'e'*40}, False, 'changed', 'open'),
    ('approved', {'body': 'An added note.\n\ncodex_verdict: pending'}, False, None, 'open'),
    ('rejected', {}, False, 'closed', 'closed'),
    ('rejected', {'merged': True, 'state': 'closed'}, False, 'changed', 'closed'),
    ('review', {}, False, None, 'open'),
    ('deploying', {'merged': True, 'state': 'closed'}, True, None, 'closed'),  # A state this worker doesn't know.
    ('needs_attention', {}, False, None, 'open'),
])
def test_the_owners_answer_reaches_the_pull_request(tmp_path, monkeypatch, job_state, change, live, outcome, state):
    worker = make_worker(tmp_path, monkeypatch, FEATURE)
    worker.api.job, worker.github.live = None, live
    pull = worker.github.add(7, 'codex/request-job', 'b'*40)
    pull.update(change)
    pull['head'].setdefault('ref', 'codex/request-job')
    worker.api.jobs = [{'id': 'lost', 'state': 'approved', 'sha': 'b'*40, 'pr': 6},
                       {'id': 'job', 'state': job_state, 'sha': 'b'*40, 'pr': 7}]
    found = worker.github.pull

    def lost(number):  # One pull request that can't be read must not hold up the next.
        if number == 6:
            raise httpx.ConnectError('no answer')
        return found(number)
    worker.github.pull = lost
    worker.tick()
    settled = [(path, data) for path, data in worker.api.posts if path.endswith('/settle')]
    assert settled == ([('/worker/job/settle', {'sha': 'b'*40, 'outcome': outcome})] if outcome else [])
    assert pull['state'] == state
    marked = job_state == 'approved' and not outcome and not pull['merged']
    assert ('no-blocking @ '+'b'*40 in (pull['body'] or '')) is marked


def test_the_client_waits_out_a_restart_but_never_repeats_a_claim(monkeypatch):
    from gene import client as module
    monkeypatch.setenv('GENE_WORKER_TOKEN', 'token')
    clock, asked = [0.0], []
    monkeypatch.setattr(module.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(module.time, 'sleep', lambda seconds: clock.__setitem__(0, clock[0]+seconds))

    def answer(request):
        asked.append(request.url.path)
        if clock[0] < 60:
            raise httpx.RemoteProtocolError('Fri is restarting')
        if clock[0] < 90:
            return httpx.Response(503)
        return httpx.Response(200, json={'ok': True})
    client = module.ControllerClient('worker')
    client.client = httpx.Client(transport=httpx.MockTransport(answer), base_url='http://controller')
    with pytest.raises(httpx.TransportError):
        client.post('/worker/claim')
    assert asked == ['/worker/claim']
    assert client.post('/worker/job/finish', {}, patience=600) == {'ok': True}
    clock[0] = -10_000.0
    with pytest.raises(httpx.TransportError):
        client.post('/worker/job/finish', {}, patience=600)
    assert -9_400 <= clock[0] <= -9_390


def test_usage_reads_the_closing_event():
    usage = parse_usage([json.dumps({'type': 'assistant'}), json.dumps(answered())])
    assert (usage.input_tokens, usage.cached_input_tokens, usage.output_tokens, usage.turns) == (100, 70, 5, 3)
    assert parse_usage([json.dumps({'type': 'result', 'usage': {'output_tokens': 1}})]).input_tokens is None
