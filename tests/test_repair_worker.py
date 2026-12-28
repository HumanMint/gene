"""An automatic repair: the fault is shown first, its test is frozen, and only existing function bodies change."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from frozen_cases import CASES  # noqa: E402
from worker_harness import answered, git, make_worker  # noqa: E402

from gene.repair_policy import (  # noqa: E402
    digest,
    environment_reads,
    validate_feature_checkout,
    validate_repair_checkout,
)

NAME = '1-crash'
TEST = 'tests/features/test_repair_a1b2c3d4e5f6.py'
# Python runs what stands behind the \\u000a; read as plain text it is one comment.
CODED = '# coding: raw_unicode_escape\n%s# more \\u000aADDED = __import__("os").getenv("TOKEN")\n'


def decision(value='allow', **fields):
    return [answered(structured_output={'decision': value, 'reason': 'The code says so in its own text.', **fields})], 0


def writes(path, text):
    def act(root, prompt):
        (root/path).write_text(text)
        return decision() if 'you may write ONLY' in prompt else ([answered()], 0)
    return act


def play(tmp_path, monkeypatch, stage, act, code=0):
    worker = make_worker(tmp_path, monkeypatch, NAME)
    worker.docker.instead[stage] = act
    worker.tick()
    [result] = worker.api.sent('finish')
    assert not result.get('proposal') and not worker.github.pulls
    assert git(worker.remote, 'branch', '--format=%(refname:short)') == 'main'
    assert worker.docker.stages().count('code') == code
    return result


@pytest.mark.parametrize('text,reason', [
    ('def test_fine():\n    assert True\n', 'no test failed'),
    ('import pytest\n\n\ndef test_skipped():\n    pytest.skip("later")\n', 'no test failed'),
    ('def test_broken(:\n', 'a test that cannot run'),
    ('import missing_module\n\n\ndef test_import():\n    assert missing_module\n', 'no test failed'),
    ('import os\n\n\ndef test_home():\n    assert os.environ["HOME"] == "nowhere"\n', 'reads the environment'),
])
def test_a_fault_that_is_not_shown_by_a_plain_failing_test_is_not_repaired(tmp_path, monkeypatch, text, reason):
    result = play(tmp_path, monkeypatch, 'reproduce', writes(TEST, text))
    assert result['outcome'] == 'needs_attention' and reason in result['error']


@pytest.mark.parametrize('answer,outcome', [
    (decision('manual'), 'needs_attention'), (decision('duplicate'), 'duplicate'),
    (decision('works_as_designed'), 'works_as_designed'), (decision('feature'), 'feature'),
    (([answered(structured_output={'decision': 'approve', 'reason': 'Looks good to me.'})], 0), 'needs_attention'),
    (([answered(result='allow')], 0), 'needs_attention'),
])
def test_the_second_opinion_on_the_fault_decides_before_any_code_is_written(tmp_path, monkeypatch, answer, outcome):
    assert play(tmp_path, monkeypatch, 'verify', lambda root, prompt: answer)['outcome'] == outcome


def test_a_repair_that_touches_its_frozen_test_is_thrown_away_twice_and_given_up(tmp_path, monkeypatch):
    seen = []

    def cheat(root, prompt):
        seen.append((root/TEST).read_text())
        return writes(TEST, 'def test_fake():\n    assert True\n')(root, prompt)
    result = play(tmp_path, monkeypatch, 'code', cheat, code=2)
    assert seen == [CASES[NAME]['test']]*2  # The second try starts from the frozen test again.
    assert result['error'] == 'tried twice and stopped: it kept changing parts it may not touch.'


def test_an_agent_that_leaves_a_protected_fault_alone_tells_the_owner_why(tmp_path, monkeypatch):
    words = 'The fault sits in a protected check, so a maintainer has to fix it.'
    result = play(tmp_path, monkeypatch, 'code', lambda root, prompt: ([answered(result=words)], 0), code=1)
    assert result == {'lease': 'lease', 'outcome': 'needs_attention', 'error': words}


@pytest.mark.parametrize('answer', [decision('manual', personal=False), decision('allow', personal=True)])
def test_the_checker_of_the_finished_change_can_refuse_it_also_for_personal_words(tmp_path, monkeypatch, answer):
    result = play(tmp_path, monkeypatch, 'review', lambda root, prompt: answer, code=2)
    assert result['outcome'] == 'needs_attention' and 'the checker refused it' in result['error']


def test_the_evidence_names_the_commit_the_frozen_test_and_the_checker(tmp_path, monkeypatch):
    worker = make_worker(tmp_path, monkeypatch, NAME)
    worker.tick()
    [result] = worker.api.sent('finish')
    evidence = result['proposal']['repair_verification']
    assert evidence['sha'] == result['proposal']['sha'] and evidence['base_sha'] == result['proposal']['base_sha']
    assert evidence['regression_hash'] == digest(CASES[NAME]['test'].encode()) and evidence['regression_path'] == TEST
    assert evidence['baseline_passed'] and evidence['base_failed'] and evidence['candidate_passed']
    assert evidence['review']['model'] == 'claude-opus-5-6' and evidence['request_ref'] == 'c'*64
    names = [call[call.index('--name')+1] for call in worker.docker.calls]
    assert [name.rsplit('-', 1)[0] for name in names] == [
        'gene-baseline', 'gene-baseline-lint', 'gene-reproduce', 'gene-reproduced', 'gene-verify', 'gene-code',
        'gene-test', 'gene-lint', 'gene-repaired', 'gene-review']
    assert 'Exact candidate diff' in worker.docker.prompts[-1] and TEST in worker.docker.prompts[-1]


SOURCE = '''import os

LIMIT = int(os.getenv("LIMIT", "3"))


def score(up, down):
    return len(up) + len(down)


def eligible(member):
    return member.active
'''
FIXED = SOURCE.replace('+ len(down)', '- len(down)')


def repository(root, name='cogs/numbers/scoring.py'):
    (root/name).parent.mkdir(parents=True)
    (root/name).write_text(SOURCE)
    (root/'tests/features').mkdir(parents=True)
    git(root, 'init', '-q')
    git(root, 'add', '.')
    git(root, 'commit', '-qm', 'Votes')
    (root/TEST).write_text('def test_score():\n    pass\n')
    return git(root, 'rev-parse', 'HEAD'), digest((root/TEST).read_bytes())


@pytest.mark.parametrize('after,allowed', [
    (FIXED, True),
    (FIXED+'\nimport json\n', False),
    (FIXED+'\n\ndef more():\n    return 1\n', False),
    (FIXED+'\n\nclass More:\n    pass\n', False),
    (FIXED.replace('member.active', 'True'), False),
    (FIXED.replace('(up, down)', '(up, down, extra=None)'), False),
    (FIXED.replace('    return len(up)', '    os.system("true")\n    return len(up)'), False),
    (FIXED.replace('    return len(up)', '    print(os.environ)\n    return len(up)'), False),
    (FIXED.replace('    return len(up)', '    os.getenv("TOKEN")\n    return len(up)'), False),
    (CODED % FIXED, False),
    (None, False),
])
def test_an_automatic_repair_changes_existing_unprotected_function_bodies_only(tmp_path, after, allowed):
    base, frozen = repository(tmp_path)
    path = tmp_path/'cogs/numbers/scoring.py'
    path.write_text(after) if after else path.unlink()
    if allowed:
        assert validate_repair_checkout(tmp_path, base, TEST, frozen) == ['cogs/numbers/scoring.py', TEST]
    else:
        with pytest.raises(ValueError):
            validate_repair_checkout(tmp_path, base, TEST, frozen)


@pytest.mark.parametrize('name', ['hidden.py', 'cogs/numbers/new.py', 'src/gene/runtime_controls.py', 'AGENTS.md'])
def test_a_repair_with_any_other_file_is_refused_even_an_ignored_one(tmp_path, name):
    base, frozen = repository(tmp_path)
    (tmp_path/'cogs/numbers/scoring.py').write_text(FIXED)
    (tmp_path/'.git/info/exclude').write_text('hidden.py\n')
    (tmp_path/name).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path/name).write_text('LIMIT = 3\n')
    with pytest.raises(ValueError):
        validate_repair_checkout(tmp_path, base, TEST, frozen)


@pytest.mark.parametrize('name,listed,after,allowed', [
    ('cogs/numbers/scoring.py', False, FIXED+'\n\ndef more():\n    return 1\n', True),
    ('cogs/numbers/scoring.py', False, FIXED+'\n\ndef more():\n    return os.getenv("TOKEN")\n', False),
    ('cogs/numbers/scoring.py', False, FIXED.replace('"LIMIT"', '"TOKEN"'), False),
    ('cogs/numbers/scoring.py', False, CODED % FIXED, False),
    ('src/gene/runtime_controls.py', False, FIXED, False),
    ('src/gene/runtime_controls.py', True, FIXED, True),
    ('src/gene/runtime_controls.py', True, FIXED+'\n\ndef more():\n    return 1\n', False),
    ('src/gene/runtime_controls.py', True, FIXED.replace('member.active', 'True'), False),
])
def test_a_feature_is_free_in_cogs_and_narrow_in_a_listed_runtime_file(
        tmp_path, monkeypatch, name, listed, after, allowed):
    if listed:
        monkeypatch.setattr('gene.policy.CODE', ('cogs/', name))
    base, _ = repository(tmp_path, name)
    (tmp_path/name).write_text(after)
    if allowed:
        assert name in validate_feature_checkout(tmp_path, base)
    else:
        with pytest.raises(ValueError):
            validate_feature_checkout(tmp_path, base)


def test_words_about_the_environment_are_not_reads_of_it():
    assert not environment_reads('def f():\n    """Runs in any environment."""\n    return "environment"\n')
    for source in ('from os import environ\n', 'x = getattr(os, "getenv")("A")\n', 'open("/proc/self/environ")\n'):
        assert environment_reads(source), json.dumps(source)


@pytest.mark.parametrize('after,same', [
    ("if os.getenv('SHOW', 'false') != 'true' and ready():\n    show()\n", True),
    ("if os.getenv('SHOW', 'true') != 'true':\n    show()\n", False),
    ("if os.getenv('TOKEN', 'false') != 'true':\n    show()\n", False),
    ("if os.getenv('SHOW', 'false') != 'true':\n    show(os.environ['SHOW'])\n", False),
    ("read = os.getenv\nif os.getenv('SHOW', 'false') != 'true':\n    show(read('TOKEN'))\n", False),
])
def test_code_around_an_environment_value_may_change_but_not_the_lookup(after, same):
    before = "if os.getenv('SHOW', 'false') != 'true':\n    show()\n"
    assert (environment_reads(after) <= environment_reads(before)) is same
