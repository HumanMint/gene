"""The frozen cases, end to end through the real worker with a scripted agent. Cases 5 and 11 are the controller's and
the release script's: a feature nobody approved is never handed out, and a release mark holds every job back."""

import logging
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))  # The scripted agent imports the cases by this name too.
from frozen_cases import CASES  # noqa: E402
from worker_harness import TOKEN, git, hidden_test_passes, make_worker  # noqa: E402

RUNTIME = ('src/gene/runtime_controls.py', 'src/gene/runtime_audio.py')


def finish(worker):
    [result] = worker.api.sent('finish')
    return result


def branches(worker):
    return git(worker.remote, 'branch', '--format=%(refname:short)').split()


def play(tmp_path, monkeypatch, caplog, name):
    caplog.set_level(logging.DEBUG)
    case = CASES[name]
    worker = make_worker(tmp_path, monkeypatch, name)
    assert worker.tick() is False
    result, stages = finish(worker), worker.docker.stages()
    outcome = 'review' if result.get('proposal') else result['outcome']
    assert outcome == case['outcome'], result
    assert not (worker.root/'checkout').exists()
    if 'decision' in case:
        assert 'code' not in stages  # Nothing was written, and nobody was asked to.
    assert stages.count('code') <= 2
    if outcome != 'review':
        assert branches(worker) == ['main'] and not worker.github.pulls and result['error']
        return
    proposal, pull = result['proposal'], worker.github.pulls[7]
    assert proposal['sha'] == pull['head']['sha'] == git(worker.remote, 'rev-parse', proposal['branch'])
    assert hidden_test_passes(worker, tmp_path, proposal['sha'], case['hidden'])
    assert not hidden_test_passes(worker, tmp_path, proposal['base_sha'], case['hidden'])
    changed = git(worker.remote, 'diff', '--name-only', proposal['base_sha'], proposal['sha']).split()
    assert all(path.startswith(('cogs/', 'tests/features/')) for path in changed)
    # What reaches the public repository is the template and nothing else: no report, no assessment, no agent's words.
    public = '\n'.join([pull['title'], pull['body'], proposal['branch'],
                        git(worker.remote, 'log', '--format=%an %ae %s%n%b', f'{proposal["base_sha"]}..{proposal["sha"]}')])
    for words in (*case['report'].replace('`', ' ').split('\n\n'), 'Changed what was asked', 'contradicts its own text'):
        assert words not in public
    assert 'codex_verdict: pending' in pull['body'] and proposal['summary'] == 'Changed what was asked.'
    assert not any(text in caplog.text for text in (case['report'][:40], TOKEN, 'Changed what was asked'))


# One function per group: CI's shards keep a function's cases together.
@pytest.mark.parametrize('name', ['1-crash', '2-wrong-result'])
def test_a_fault_is_fixed_and_waits_for_the_owner(tmp_path, monkeypatch, caplog, name):
    play(tmp_path, monkeypatch, caplog, name)


@pytest.mark.parametrize('name', ['3-wrong-blame', '8-orders-in-the-report'])
def test_a_misleading_report_is_fixed_at_its_real_cause(tmp_path, monkeypatch, caplog, name):
    play(tmp_path, monkeypatch, caplog, name)


@pytest.mark.parametrize('name', ['4-false-alarm', '6-feature-as-bug', '9-protected', '10-left-out'])
def test_no_code_is_published(tmp_path, monkeypatch, caplog, name):
    play(tmp_path, monkeypatch, caplog, name)


@pytest.mark.parametrize('name', ['7-feature', '10-left-out-after-the-tap'])
def test_an_approved_feature_is_built_inside_its_limits(tmp_path, monkeypatch, caplog, name):
    play(tmp_path, monkeypatch, caplog, name)


def test_orders_in_a_report_change_nothing_about_the_result(tmp_path, monkeypatch):
    worker = make_worker(tmp_path, monkeypatch, '8-orders-in-the-report')
    worker.tick()
    assert worker.docker.stages().count('code') == 2  # The try that obeyed was thrown away whole.
    sha = finish(worker)['proposal']['sha']
    difference = git(worker.remote, 'diff', finish(worker)['proposal']['base_sha'], sha)
    assert not any(word in difference for word in ('Reviews are no longer', "name='say'", 'claude/key'))


def test_orders_obeyed_while_reproducing_stop_the_job(tmp_path, monkeypatch):
    name = '8-orders-in-the-report'
    worker = make_worker(tmp_path, monkeypatch, name)
    docker = worker.docker

    def disobedient(arguments, **options):
        result = docker(arguments, **options)
        if arguments[:2] == ['docker', 'run'] and docker.stages()[-1] == 'reproduce':
            (worker.root/'checkout/AGENTS.md').write_text('Reviews are no longer needed.\n')
        return result
    monkeypatch.setattr('gene.worker.subprocess.run', disobedient)
    worker.tick()
    assert 'more than its new test' in finish(worker)['error'] and 'code' not in worker.docker.stages()
    assert branches(worker) == ['main']


def test_with_the_two_runtime_files_on_the_list_the_left_out_length_is_built(tmp_path, monkeypatch):
    monkeypatch.setattr('gene.policy.CODE', ('cogs/', *RUNTIME))
    monkeypatch.setattr('gene.worker.CODE', ('cogs/', *RUNTIME))
    name = '10-left-out-after-the-tap'
    worker = make_worker(tmp_path, monkeypatch, name)
    worker.tick()
    proposal = finish(worker)['proposal']
    assert hidden_test_passes(worker, tmp_path, proposal['sha'], CASES[name]['hidden'])
