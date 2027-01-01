"""An automatic repair: the fault is shown first, its test is frozen, and only existing function bodies change."""

import ast
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from frozen_cases import CASES  # noqa: E402
from worker_harness import answered, git, make_worker  # noqa: E402

from gene import repair_worker  # noqa: E402
from gene.privacy import PATTERNS  # noqa: E402
from gene.repair_policy import (  # noqa: E402
    digest,
    environment_reads,
    surface,
    validate_feature_checkout,
    validate_repair_checkout,
)
from gene.worker import agent_summary  # noqa: E402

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


@pytest.mark.parametrize('reason,kept', [
    ('x'*2500, 'x'*2000), ('"'*3500, '"'*2000),
    ('The helper sets token = os.getenv("X") and then reads it.', 'The helper sets [REDACTED]"X") and then reads it.'),
    ('It sends Authorization: Bearer abcdef', 'It sends [REDACTED]'),
    ('It sets token="abcdef" there.', 'It sets [REDACTED]" there.'),
])
def test_a_valid_answer_is_kept_however_long_it_is_and_whatever_it_quotes(tmp_path, monkeypatch, reason, kept):
    worker = make_worker(tmp_path, monkeypatch, NAME)
    worker.docker.instead['verify'] = lambda root, prompt: decision(reason=reason)
    worker.tick()
    [result] = worker.api.sent('finish')
    assert result['proposal']['repair_verification']['verification']['reason'] == kept


@pytest.mark.parametrize('output', [
    {'decision': 'allow'}, {'decision': 'allow', 'reason': 'Too short'}, {'decision': 'allow', 'reason': ['x'*20]},
    {'decision': 'allow', 'reason': 'x'*20, 'more': 1}, ['allow', 'x'*20], 'allow', {}, {'decision': 'allow', 'reason': 5},
    {'decision': ' allow ', 'reason': 'x'*20}, {'decision': 'al\x00low', 'reason': 'x'*20}, {'decision': ['allow'], 'reason': 'x'*20},
    {'decision': 'allow', 'reason': 'Short'+' '*2995+'tail'}, {'decision': 'allow', 'reason': '\x00'+' '*10+'\x00'},
    {'decision': 'allow', 'reason': {'token': 'ghp_'+'a'*20}}, {'decision': 'allow', 'reason': 'x'*20, 'ghp_'+'a'*20: 'x'},
])
def test_an_answer_that_is_not_valid_is_still_refused(tmp_path, monkeypatch, output):
    result = play(tmp_path, monkeypatch, 'verify', lambda root, prompt: ([answered(structured_output=output)], 0))
    assert result == {'lease': 'lease', 'outcome': 'needs_attention', 'error': 'a checking agent gave no valid answer.'}


@pytest.mark.parametrize('pattern,text', [
    *enumerate(['mfa.'+'a'*24, 'ghp_'+'a'*20, 'sk-'+'a'*20, 'Authorization: Bearer abcdef',
                '-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----', 'password = "hunter22"'])])
def test_every_kind_of_secret_is_taken_out_of_an_answer(monkeypatch, pattern, text):
    assert len(PATTERNS) == 6 and PATTERNS[pattern].search(text)
    answer = {'decision': 'manual', 'reason': f'Before {text} after', 'personal': False}
    monkeypatch.setattr(repair_worker, 'run_agent', lambda *a, schema, **o: (0, agent_summary({'structured_output': answer}, schema)))
    checked = repair_worker.Work(None, None, None).infer('review', '', personal=True)['reason']
    for summary in (checked, agent_summary({'result': answer['reason']})):
        assert '[REDACTED]' in summary and text not in summary and json.dumps(text)[1:-1] not in summary
    assert agent_summary({'structured_output': {'a': ['ghp_'+'a'*20]}}) == '{"a": ["[REDACTED]"]}'  # No schema: as before.
    assert agent_summary({'result': 'x'*3500}) == 'x'*3000 and not agent_summary({'is_error': True, 'result': 'x'})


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


def repository(root, name='cogs/numbers/scoring.py', source=SOURCE):
    (root/name).parent.mkdir(parents=True)
    (root/name).write_text(source)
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


@pytest.mark.parametrize('name', ['hidden.py', 'cogs/numbers/new.py', 'src/gene/runtime.py', 'AGENTS.md'])
def test_a_repair_with_any_other_file_is_refused_even_an_ignored_one(tmp_path, name):
    base, frozen = repository(tmp_path)
    (tmp_path/'cogs/numbers/scoring.py').write_text(FIXED)
    (tmp_path/'.git/info/exclude').write_text('hidden.py\n')
    (tmp_path/name).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path/name).write_text('LIMIT = 3\n')
    with pytest.raises(ValueError):
        validate_repair_checkout(tmp_path, base, TEST, frozen)


@pytest.mark.parametrize('name,after,allowed', [
    ('cogs/numbers/scoring.py', FIXED+'\n\ndef more():\n    return 1\n', True),
    ('cogs/numbers/scoring.py', FIXED+'\n\ndef more():\n    return os.getenv("TOKEN")\n', False),
    ('cogs/numbers/scoring.py', FIXED.replace('"LIMIT"', '"TOKEN"'), False),
    ('cogs/numbers/scoring.py', CODED % FIXED, False),
    ('src/gene/runtime.py', FIXED, False),
])
def test_a_feature_is_free_in_cogs_and_nowhere_else(tmp_path, name, after, allowed):
    base, _ = repository(tmp_path, name)
    (tmp_path/name).write_text(after)
    if allowed:
        assert name in validate_feature_checkout(tmp_path, base)
    else:
        with pytest.raises(ValueError):
            validate_feature_checkout(tmp_path, base)


CONTROLS, AUDIO = 'src/gene/runtime_controls.py', 'src/gene/runtime_audio.py'
ROOT = Path(__file__).resolve().parents[1]
QUEUE, SKIP = '    async def queue(self, guild_id, full):\n', '        async def skip(player):\n'


@pytest.mark.parametrize('name,old,new,allowed', [
    (CONTROLS, QUEUE, QUEUE+"        guild_id = int(guild_id)\n", True),
    (AUDIO, SKIP, SKIP+"            newer = None\n", True),
    (CONTROLS, "if action not in self.catalog():", "if False:", False),
    (CONTROLS, "self.outputs = self.outputs[-12:]", "self.outputs = ['Done.']", False),
    (CONTROLS, QUEUE, QUEUE.replace('full', 'full, extra=None'), False),
    (CONTROLS, "import time\n", "import time\nimport json\n", False),
    (CONTROLS, QUEUE, QUEUE+"        import json\n", False),
    (AUDIO, SKIP, SKIP.replace('player', 'player, extra=None'), False),
    (AUDIO, SKIP, SKIP.replace('async ', ''), False),
    (AUDIO, SKIP, SKIP.replace(')', ') -> None'), False),
    (CONTROLS, QUEUE, "    async def more(self):\n        return 1\n\n"+QUEUE, False),
    (AUDIO, "url.scheme != 'https' or ", "", False),
    (AUDIO, ".get('ready') is not True", ".get('ready') is False", False),
])
def test_in_the_music_files_only_open_function_bodies_may_change(tmp_path, name, old, new, allowed):
    # Every `old` stands where the worker can't change it, so its own fixes never break this test.
    source = (ROOT/name).read_text()
    assert source.count(old) == 1
    base, frozen = repository(tmp_path, name, source)
    (tmp_path/name).write_text(source.replace(old, new))
    for check in (lambda: validate_repair_checkout(tmp_path, base, TEST, frozen),
                  lambda: validate_feature_checkout(tmp_path, base)):
        if allowed:
            assert check() == [name, TEST]
        else:
            with pytest.raises(ValueError):
                check()


@pytest.mark.parametrize('name,open_functions', [
    (CONTROLS, {'start', 'close', 'queue'}), (AUDIO, {'report_failure', 'install', 'send', 'play', 'skip'})])
def test_the_open_functions_of_the_music_files_are_exactly_these(name, open_functions):
    source, found = (ROOT/name).read_text(), set()
    for number, node in enumerate(ast.walk(ast.parse(source))):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            tree = ast.parse(source)
            list(ast.walk(tree))[number].body.insert(0, ast.Pass())
            if surface(ast.unparse(tree))[0] == surface(source)[0]:
                found.add(node.name)
    assert found == open_functions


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
