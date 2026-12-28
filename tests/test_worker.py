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


@pytest.mark.parametrize('event', [answered(3.01), answered(None), answered(2.0, subtype='error_max_budget_usd', is_error=True)])
def test_a_reached_or_unknown_cost_stops_the_job_without_another_try(tmp_path, monkeypatch, event):
    worker = make_worker(tmp_path, monkeypatch, FEATURE)
    worker.docker.instead['code'] = lambda root, prompt: ([event], 1 if event['is_error'] else 0)
    worker.tick()
    assert finish(worker)['outcome'] == 'needs_attention' and 'spending cap' in finish(worker)['error']
    assert worker.docker.stages() == ['code'] and len(worker.api.sent('usage')) == 1 and not published(worker)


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
    assert worker.tick() is (outcome == 'waiting')
    assert finish(worker)['outcome'] == outcome and worker.docker.stages() == ['code']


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
    assert worker.github.pulls[7]['state'] == 'closed'


@pytest.mark.parametrize('checks,state', [([None, None, True], 'open'), ([None, False], 'closed')])
def test_the_owner_hears_only_after_the_hosted_checks(tmp_path, monkeypatch, checks, state):
    worker = make_worker(tmp_path, monkeypatch, FEATURE)
    worker.github.checks = checks
    worker.tick()
    assert worker.github.pulls[7]['state'] == state and bool(finish(worker).get('proposal')) is (state == 'open')


@pytest.mark.parametrize('route', ['heartbeat', 'finish'])
def test_a_job_withdrawn_while_building_leaves_no_checkout(tmp_path, monkeypatch, route):
    worker = make_worker(tmp_path, monkeypatch, FEATURE)
    post = worker.api.post

    def withdrawn(path, data=None, patience=0):
        if path.endswith('/finish') or (route == 'heartbeat' and path.endswith('/heartbeat')):
            request = httpx.Request('POST', 'http://controller'+path)
            raise httpx.HTTPStatusError('gone', request=request, response=httpx.Response(409, request=request))
        return post(path, data, patience)
    worker.api.post = withdrawn
    assert worker.tick() is False
    assert not (worker.root/'checkout').exists()
    assert [pull['state'] for pull in worker.github.pulls.values()] == (['closed'] if route == 'finish' else [])


def test_it_waits_while_main_has_other_packages_than_the_live_bot(tmp_path, monkeypatch):
    worker = make_worker(tmp_path, monkeypatch, REPAIR)
    source = tmp_path/'source'
    (source/'uv.lock').write_text('other packages\n')
    git(source, 'commit', '-qam', 'Update packages')
    git(source, 'push', '-q', worker.remote, 'main')
    assert worker.tick() is False
    assert worker.api.job is not None and not worker.docker.calls  # Nothing claimed, so nothing is lost.
    worker.api.live = git(source, 'rev-parse', 'HEAD')
    worker.tick()
    assert finish(worker)['proposal']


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
    assert worker.tick() is False and [path for path, _ in worker.api.posts] == ['/worker/open']


@pytest.mark.parametrize('job_state,change,live,outcome,state', [
    ('approved', {}, False, None, 'open'),
    ('approved', {'merged': True, 'state': 'closed'}, False, None, 'closed'),
    ('approved', {'merged': True, 'state': 'closed'}, True, 'live', 'closed'),
    ('approved', {'mergeable': False}, False, 'changed', 'open'),
    ('approved', {'mergeable': None}, False, None, 'open'),
    ('approved', {'state': 'closed'}, False, 'changed', 'closed'),
    ('approved', {'head': {'sha': 'f'*40}}, False, 'changed', 'open'),
    ('rejected', {}, False, 'closed', 'closed'),
])
def test_the_owners_answer_reaches_the_pull_request(tmp_path, monkeypatch, job_state, change, live, outcome, state):
    worker = make_worker(tmp_path, monkeypatch, FEATURE)
    worker.api.job, worker.github.live = None, live
    pull = {'number': 7, 'body': 'codex_verdict: pending', 'state': 'open', 'merged': False, 'mergeable': True,
            'merge_commit_sha': 'c'*40, 'head': {'sha': 'b'*40}, **change}
    worker.github.pulls = {7: pull}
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
    assert ('no-blocking @ '+'b'*40 in pull['body']) is marked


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
