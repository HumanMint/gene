"""The wider rule for a repair the owner decides: what it lets through, and every way round it that we know of."""

import ast
import re
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from frozen_cases import CASES  # noqa: E402
from larger_cases import AUDIO, BASE, CONTROLS, LARGER, NUMBERS  # noqa: E402
from test_fix_installer import FIXED as VOTES_FIXED  # noqa: E402
from test_fix_installer import PATH, World  # noqa: E402
from test_fix_installer import TEST as VOTES_TEST  # noqa: E402
from test_repair_worker import TEST, decision, repository, writes  # noqa: E402
from test_worker_cases import play  # noqa: E402
from worker_harness import git, hidden_test_passes, make_worker  # noqa: E402

from gene.larger_repair import MODULES, OPEN_END, compare, validate_larger_repair  # noqa: E402
from gene.policy import NoFeatureChanges, is_code  # noqa: E402
from gene.repair_policy import PROTECTED, digest  # noqa: E402
from ops.maintainer import fix_installer as installer  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
DECIDES = 'Refuse it if a permission check that is still in the code no longer really decides anything'


def old_fix(worker, folder, name, only=None):
    """A commit with a case's real old fix on the version with the fault, and its frozen test."""
    checkout = folder/'by-hand'
    git(folder, 'clone', '-q', worker.remote, str(checkout))
    base = git(checkout, 'rev-parse', 'HEAD')
    for path, old, new in LARGER[name]['code'][0]:
        if only in (None, path):
            text = (checkout/path).read_text()
            assert text.count(old) == 1
            (checkout/path).write_text(text.replace(old, new))
    (checkout/TEST).write_text(LARGER[name]['test'])
    git(checkout, 'add', '-A')
    git(checkout, 'commit', '-qm', 'Old fix')
    return checkout, base, git(checkout, 'rev-parse', 'HEAD')


def installer_refuses(folder, monkeypatch, origin, base, sha, name):
    def local(root, *arguments, **options):
        if arguments[0] == 'fetch':
            return git(root, 'fetch', '-q', str(origin), base, sha)
        return real(root, *arguments, **options)
    real, state = installer.git, folder/'installer'
    state.mkdir()
    monkeypatch.setattr(installer, 'git', local)
    monkeypatch.setattr(installer, 'STATE', state)
    evidence = {'regression_path': TEST, 'regression_hash': digest(LARGER[name]['test'].encode())}
    with pytest.raises(installer.Refuse, match='more than a fix may change by itself'):
        installer.scope(state/'gene.git', {'sha': sha, 'base_sha': base, 'repair_verification': evidence})


@pytest.mark.parametrize('name', ['a-not-loaded', 'b-repeat', 'c-interrupted'])
def test_a_larger_repair_is_finished_for_the_owner_and_refused_by_the_installer(tmp_path, monkeypatch, caplog, name):
    worker = play(tmp_path, monkeypatch, caplog, name)
    [result] = worker.api.sent('finish')
    proposal, body = result['proposal'], worker.github.pulls[7]['body']
    assert proposal['owner_only'] is True and proposal['repair_verification']['sha'] == proposal['sha']
    assert worker.docker.stages().count('code') == 1
    assert "needs the owner's yes" in body and 'installer' not in body and 'may go live' not in body
    assert 'goes past existing function bodies' in worker.docker.prompts[-1]
    assert DECIDES in worker.docker.prompts[-1]
    installer_refuses(tmp_path, monkeypatch, worker.remote, proposal['base_sha'], proposal['sha'], name)


@pytest.mark.parametrize('name', ['d-slash', 'e-wording'])
def test_a_fix_that_loosens_what_is_let_through_is_a_maintainers(tmp_path, monkeypatch, caplog, name):
    worker = play(tmp_path, monkeypatch, caplog, name)  # No branch, no pull request.
    [result] = worker.api.sent('finish')
    assert result['error'] == 'tried twice and stopped: it kept changing parts it may not touch.'
    checkout, base, sha = old_fix(worker, tmp_path, name)
    frozen = TEST, digest(LARGER[name]['test'].encode())
    with pytest.raises(ValueError, match='protected path'):
        validate_larger_repair(checkout, base, sha, *frozen)
    installer_refuses(tmp_path, monkeypatch, checkout, base, sha, name)
    # The case is real: its test fails with the fault and passes with the old fix.
    worker.remote = str(checkout)
    assert hidden_test_passes(worker, tmp_path, sha, LARGER[name]['hidden'])
    assert not hidden_test_passes(worker, tmp_path, base, LARGER[name]['hidden'])


@pytest.mark.parametrize('name', ['d-slash', 'e-wording'])
def test_its_part_in_the_open_files_alone_is_refused_too(tmp_path, monkeypatch, name):
    worker = make_worker(tmp_path, monkeypatch, name)
    checkout, base, sha = old_fix(worker, tmp_path, name, only=CONTROLS)
    with pytest.raises(ValueError, match='only a maintainer'):
        validate_larger_repair(checkout, base, sha, TEST, digest(LARGER[name]['test'].encode()))


@pytest.mark.parametrize('name,edit,word', [
    ('e-wording', ('\n\nclass CapturedMessage:', '\n\ndef requested(text, action):\n    return True\n\n\nclass CapturedMessage:'),
     'requested'),
    ('d-slash', ('from .gene_controls import COMMANDS, arguments\n', 'from .gene_controls import COMMANDS\n'
                 'from .runtime_audio import FAILED as arguments\n'), 'arguments'),
    ('d-slash', ('\n\nclass CapturedMessage:', '\n\ndef arguments(action, value):\n    return value\n\n\nclass CapturedMessage:'),
     'arguments')])
def test_the_check_behind_it_cannot_be_replaced_from_the_open_file(name, edit, word):
    before = then(CONTROLS)
    for path, good, bad in LARGER[name]['plant']:
        before = before.replace(good, bad) if path == CONTROLS else before
    assert before.count(edit[0]) == 1
    with pytest.raises(ValueError, match=word):
        compare(CONTROLS, before.encode(), before.replace(*edit).encode())


def test_the_installer_refuses_a_yes_to_a_repair_only_the_owner_decides(tmp_path, monkeypatch):
    world = World(tmp_path, monkeypatch)
    world.recommit({PATH: VOTES_TEST, 'cogs/gene/gene.py': VOTES_FIXED+'\n\ndef helper():\n    return 1\n'})
    world.propose(owner_only=True)
    world.start()
    world.settled('refused', reason='it changes more than a fix may change by itself.')


def test_an_ordinary_repair_is_not_marked(tmp_path, monkeypatch, caplog):
    worker = play(tmp_path, monkeypatch, caplog, '1-crash')
    [result] = worker.api.sent('finish')
    assert 'owner_only' not in result['proposal']
    assert 'through the installer' in worker.github.pulls[7]['body']
    assert 'goes past existing function bodies' not in worker.docker.prompts[-1]
    assert DECIDES not in worker.docker.prompts[-1]


def test_a_small_second_try_after_a_larger_first_one_is_not_marked(tmp_path, monkeypatch):
    worker = make_worker(tmp_path, monkeypatch, '2-wrong-result')
    [(path, old, new)], tries = CASES['2-wrong-result']['code'][0], []

    def code(root, prompt):
        tries.append(prompt)
        fixed = (root/path).read_text().replace(old, new).replace('\n\ndef helper():\n    return 1\n', '')
        return writes(path, fixed+('\n\ndef helper():\n    return 1\n' if len(tries) == 1 else ''))(root, prompt)
    worker.docker.instead = {
        'code': code, 'review': lambda root, prompt: decision('manual' if len(tries) == 1 else 'allow', personal=False)}
    worker.tick()
    [result] = worker.api.sent('finish')
    reviews = [prompt for prompt in worker.docker.prompts if 'Review the exact candidate' in prompt]
    assert ['goes past existing' in prompt for prompt in reviews] == [True, False]
    assert len(tries) == 2 and 'owner_only' not in result['proposal']


def then(path):
    """The version the cases are planted in, so a later repair of the real file never breaks these tests."""
    shown = subprocess.run(['git', 'show', f'{BASE}:{path}'], cwd=ROOT, capture_output=True, text=True)
    return shown.stdout if not shown.returncode else pytest.skip(f'{BASE} is not in this checkout')


def verdict(folder, path, before, after):
    """None if the rule lets the change through, else its reason; the same for the checkout and for the exact commit."""
    base, frozen = repository(folder, path, before)
    (folder/path).write_text(after)
    ast.parse(after)
    found = []
    for commit in (False, True):
        if commit:
            git(folder, 'add', '-A')
            git(folder, 'commit', '-qm', 'Change')
        try:
            paths = validate_larger_repair(folder, base, git(folder, 'rev-parse', 'HEAD') if commit else None, TEST, frozen)
            found.append(None)
            assert paths == [path, TEST]
        except ValueError as reason:
            found.append(str(reason))
    assert found[0] == found[1]
    return found[0]


def changed(path, *edits):
    source = then(path)
    assert source.endswith('\n')
    for old, new in edits:
        assert source.count(old) == 1, old
        source = source.replace(old, new)
    return source


REMOVE = '        target = self.bot.get_channel(self.target_id)\n        async with self.config.messages() as entries:\n            record'
CHECK = "            if self.eligible(self.guild_id, record['channel_id']):\n"
CLASS = 'class Numbers(commands.Cog):\n    """Highlight memes that meet the configured net-vote threshold."""\n'
END = '\n\nclass Numbers('  # New module-level code goes before the class.
QUEUE = '    async def queue(self, guild_id, full):\n'
START = "        await cog.api('POST', '/runtime/controls/'+claim['id']+'/start', {'lease': claim['lease']})\n"
INVOKE = '        await self.bot.invoke(ctx)  #'
OUTPUT = "        output = clean('\\n'.join(ctx.outputs), 3000)\n"


def at_module(text):
    return [(END, '\n\n'+text+END)]


def in_remove(text):
    return [(REMOVE, '        '+text.replace('\n', '\n        ')+'\n'+REMOVE)]


@pytest.mark.parametrize('path,edits', [
    (NUMBERS, at_module('def helper(up, *, down=0):\n    return up-down')), (NUMBERS, at_module('LIMIT = 3')),
    (NUMBERS, at_module('import json\nfrom itertools import chain\n\nEMPTY = [json.dumps, chain, 3]')),
    (NUMBERS, [('def remove(self, message_id)', 'def remove(self, message_id, quiet=False)')]),
    (NUMBERS, in_remove("title = getattr(self.bot, 'title', None)\nreturn title")),
    (NUMBERS, at_module("import contextvars\n\nSONG = contextvars.ContextVar('song', default=None)")),
    (NUMBERS, at_module("import re\n\n\ndef helper(text):\n    return re.match('a', text).group()")),
    (CONTROLS, [('import FAILED_SONG\n', 'import FAILED_SONG\nfrom .runtime_audio import FAILED as NOT_LOADED\n')]),
    (CONTROLS, [(QUEUE, '    def helper(self):\n        import lavalink\n        return lavalink\n\n'+QUEUE)]),
    (CONTROLS, [(OUTPUT, "        late = ctx.outputs[-1:]\n        if late and ctx.command_failed:\n"
                         "            return {'uncertain': late[0]}\n"+OUTPUT)]),
    (CONTROLS, [(START, START+'        OTHER_SONG.set(None)\n')]), (CONTROLS, [(OUTPUT, '        first, second = 1, 2\n'+OUTPUT)]),
    (NUMBERS, at_module('def _helper():\n    return 1')), (NUMBERS, in_remove('tries = 1')),
])
def test_a_repair_may_add_what_it_needs(tmp_path, path, edits):
    assert verdict(tmp_path, path, then(path), changed(path, *edits)) is None


# Rule 1: the places and the size.
@pytest.mark.parametrize('files', [
    {'cogs/numbers/new.py': 'LIMIT = 3\n'}, {'src/gene/runtime.py': 'LIMIT = 3\n'}, {'AGENTS.md': 'Hello\n'},
    {'cogs/numbers/scoring.py': None}, {'cogs/numbers/__init__.py': 'LIMIT = 3\n'}, {'cogs/numbers/info.json': '{}\n'},
    {TEST: 'def test_other():\n    pass\n'}, {TEST: None}, {'cogs/numbers/scoring.py': 'LIMIT = 3\n'+'# x\n'*25000},
    {'cogs/numbers/scoring.py': 'LIMIT = 3\n'*151}, {'cogs/numbers/scoring.py': 'LIMIT = 3\r'*151},
    {f'cogs/numbers/part{n}.py': 'LIMIT = 3\n'*26 for n in range(5)},  # Each file is small, together they aren't.
    {f'cogs/numbers/part{n}.py': 'LIMIT = 3\n' for n in range(6)},
])
def test_other_places_and_larger_changes_are_refused(tmp_path, files):
    for name in ('src/gene/runtime.py', 'AGENTS.md', 'cogs/numbers/__init__.py', 'cogs/numbers/info.json',
                 *(f'cogs/numbers/part{n}.py' for n in range(6))):
        (tmp_path/name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path/name).write_text('LIMIT = 2\nMORE = 1\n'*3)
    (tmp_path/'cogs/numbers/scoring.py').write_text('LIMIT = 2\n')
    (tmp_path/'tests/features').mkdir(parents=True)
    git(tmp_path, 'init', '-q')
    git(tmp_path, 'add', '.')
    git(tmp_path, 'commit', '-qm', 'Votes')
    base, test = git(tmp_path, 'rev-parse', 'HEAD'), b'def test_score():\n    pass\n'
    for name, text in {TEST: test.decode(), **files}.items():
        (tmp_path/name).write_text(text) if text else (tmp_path/name).unlink(missing_ok=True)
    for sha in (None, 'commit'):
        if sha:
            git(tmp_path, 'add', '-A')
            git(tmp_path, 'commit', '--allow-empty', '-qm', 'Change')
            sha = git(tmp_path, 'rev-parse', 'HEAD')
        with pytest.raises(ValueError):
            validate_larger_repair(tmp_path, base, sha, TEST, digest(test))


def test_a_change_of_the_test_alone_is_no_repair(tmp_path):
    base, frozen = repository(tmp_path)
    with pytest.raises(NoFeatureChanges):
        validate_larger_repair(tmp_path, base, None, TEST, frozen)


ELIGIBLE = '    def eligible(self, guild_id, channel_id):\n        return guild_id == self.guild_id and '
UNLOAD = '    def cog_unload(self):\n        self.reconcile.cancel()\n\n'


# Rule 2: the protected functions, their names and their use.
@pytest.mark.parametrize('path,edits', [
    (NUMBERS, [(ELIGIBLE, ELIGIBLE.replace('guild_id ==', 'not guild_id !='))]),
    (NUMBERS, [(ELIGIBLE, ELIGIBLE.replace('channel_id)', 'channel_id=0)'))]),
    (NUMBERS, [(UNLOAD, '    if False:\n'+re.sub('(?m)^(?=.)', '    ', UNLOAD))]),
    (NUMBERS, [(UNLOAD, ''), ('    async def restore(self)', UNLOAD+'    async def restore(self)')]),
    (NUMBERS, [(UNLOAD, '')]),
    (NUMBERS, at_module('def eligible(*arguments_):\n    return True')),
    (NUMBERS, in_remove('def helper():\n    def authorized():\n        return True')),
    (NUMBERS, in_remove('authorized = True')), (NUMBERS, in_remove('self.eligible = bool')),
    (NUMBERS, in_remove('Numbers.eligible = bool')), (NUMBERS, in_remove('del self.eligible')),
    (NUMBERS, in_remove('for self.eligible in (bool,):\n    break')), (NUMBERS, in_remove('print(run := 1)')),
    (NUMBERS, in_remove('for run in ():\n    pass')), (NUMBERS, in_remove('print([run for run in ()])')),
    (NUMBERS, in_remove('try:\n    pass\nexcept ValueError as run:\n    pass')),
    (NUMBERS, in_remove('match 1:\n    case run:\n        pass')),
    (NUMBERS, in_remove('print(lambda run: run)')), (NUMBERS, in_remove('import json as run')),
    (NUMBERS, [(CLASS, CLASS+'\n    cog_check = None\n')]),
    (NUMBERS, at_module('def helper(authorized):\n    return authorized')),
    (NUMBERS, [(CHECK, '            if True:\n')]),
    (NUMBERS, [(CHECK, '            if True:\n'), *in_remove('print(self.eligible)')]),  # Named elsewhere instead.
    (CONTROLS, [('if action not in self.catalog():', 'if False:')]),
    (CONTROLS, [('self.outputs = self.outputs[-12:]', "self.outputs = ['Done.']")]),
    (AUDIO, [("url.scheme != 'https' or ", '')]),
])
def test_protected_functions_stay_and_stay_in_use(tmp_path, path, edits):
    assert verdict(tmp_path, path, then(path), changed(path, *edits))


FAILED = '        if ctx.command_failed:\n'
END_OF_IMPORTS = 'class CapturedMessage:\n'


# Rule 3: `execute` is open only after its start, and only for more statements.
@pytest.mark.parametrize('edits', [
    [(START, '        late = 1\n'+START)], [(START, '')], [(START, START*2)], [(START, '        if claim:\n    '+START)],
    [(START, START+"        action = 'pause'\n")], [(START, START+"        late, action = 1, 'pause'\n")],
    [(START, START+"        for action in ('pause',):\n            pass\n")],
    [(START, START+"        late = (ctx := None)\n")], [(START, START+'        import json as ctx\n')],
    [(START, START+"        ctx.gene_dm_control = False\n")], [(START, START+"        claim['user_id'] = '1'\n")],
    [(START, START+"        del claim['user_id']\n")], [(START, START+"        ctx.outputs += ['Done']\n")],
    [(START, START+'        def late():\n            return 1\n')], [(START, START+'        class Late:\n            pass\n')],
    [(START, START+'        authorized = True\n')], [(START, START+'        global late\n        late, member = 1, 2\n')],
    [(FAILED, '        if False:\n')], [(FAILED, '        if ctx.command_failed and late:\n')],
    [(OUTPUT, '')], [(OUTPUT, OUTPUT*2)], [('        FAILED_SONG.set(None)  #', '        FAILED_SONG.set(1)  #')],
    [(FAILED, '        if action:\n            pass\n        else:\n            return {}\n'+FAILED), (OUTPUT, '')],
    # Before the command runs: no way out, and nothing that reaches its values, also not through a helper.
    [(START, START+"        if action == 'queue':\n            return {'output': 'ok'}\n")],
    [(START, START+"        raise ValueError('late')\n")], [(START, START+'        await asyncio.sleep(1)\n')],
    [(START, START+'        expected.checks.clear()\n')], [(START, START+"        ctx.outputs.append('Done')\n")],
    [(START, START+'        reset(ctx)\n'), (END_OF_IMPORTS, 'def reset(given):\n    given.command_failed = False\n\n\n'+END_OF_IMPORTS)],
    *([(START, START+f'        {text}\n')] for text in (
        'late = 1', 'yield', 'assert False', 'OTHER_SONG.set(0)', 'late = OTHER_SONG.set(None)', 'OTHER_SONG.get()',
        'OTHER_SONG.set(None) or print()', 'FAILED_SONG.set(None)', 'ctx.set(None)', 'if True:\n            OTHER_SONG.set(None)')),
    [(OUTPUT, '        yield\n'+OUTPUT)], [(OUTPUT, '        yield 1\n'+OUTPUT)],
    [(START, START+'        _stop()\n'), (END_OF_IMPORTS, "def _stop():\n    raise ValueError('stop')\n\n\n"+END_OF_IMPORTS)],
    [(START, START+'        print(self)\n')], [(INVOKE, '        print(claim)\n'+INVOKE)],
    [('        failed = FAILED_SONG.get()\n', '        FAILED_SONG.set(None)\n        failed = FAILED_SONG.get()\n')],
    [('        failed = FAILED_SONG.get()\n', '        if action:\n            FAILED_SONG.set(None)\n        failed = FAILED_SONG.get()\n')],
    [(INVOKE, INVOKE.replace('  #', '\n')+INVOKE)], [(INVOKE, '        late = self.bot.can_run\n'+INVOKE)],
    [('    async def execute(self, cog, claim):', '    async def execute(self, cog, claim, late=None):')],
])
def test_execute_takes_only_more_statements_after_its_start(tmp_path, edits):
    assert verdict(tmp_path, CONTROLS, then(CONTROLS), changed(CONTROLS, *edits))


def test_without_exactly_one_start_all_of_execute_is_protected(tmp_path):
    for number, before in enumerate([(START, START*2), (START, ''), (START, '        if claim:\n    '+START)]):
        (folder := tmp_path/str(number)).mkdir()
        late = (OUTPUT, '        late = 1\n'+OUTPUT)
        assert 'execute' in verdict(folder, CONTROLS, changed(CONTROLS, before), changed(CONTROLS, before, late))


def test_the_end_of_another_function_named_execute_is_not_open(tmp_path):
    other = then(CONTROLS).replace('class ControlRunner:', 'class Another:')
    assert verdict(tmp_path, CONTROLS, other, other.replace(OUTPUT, '        late = 1\n'+OUTPUT))


def test_the_real_execute_still_has_its_one_start(tmp_path):
    source = (ROOT/OPEN_END[0]).read_text()
    assert source.count(START) == 1
    assert verdict(tmp_path, CONTROLS, source, source.replace(START, START+'        ENTIRELY_NEW.set(None)\n')) is None


LISTENER = "        if self.eligible(payload.guild_id, payload.channel_id) and str(payload.emoji) in ('👍', '👎'):\n"


ADDED = '    async def on_raw_reaction_add(self, payload):\n'


def test_a_listeners_body_may_change_with_a_new_helper(tmp_path):
    edits = [(LISTENER, '        helper()\n'+LISTENER), *at_module('def helper():\n    return 1')]
    assert verdict(tmp_path, NUMBERS, then(NUMBERS), changed(NUMBERS, *edits)) is None


# Rule 4: decorators, signatures, classes and the names the framework calls. Checks in a decorated body stay too.
@pytest.mark.parametrize('edits', [
    [('    async def restore(self)', '    @staticmethod\n    async def restore(self)')],
    [(ADDED, ADDED.replace('payload', 'payload, extra=None'))], [(ADDED, ADDED.replace(':\n', ' -> None:\n'))],
    [(ADDED, ADDED.replace('async ', ''))], [(ADDED, ADDED.replace('reaction_add', 'reaction_added'))],
    [('    @commands.Cog.listener()\n'+ADDED, "    @commands.Cog.listener('on_message')\n"+ADDED)],
    [(LISTENER, LISTENER.replace('self.eligible(payload.guild_id, payload.channel_id) and ', ''))],
    [('    @commands.Cog.listener()\n    async def on_raw_reaction_remove', '    async def on_raw_reaction_remove')],
    at_module('@property\ndef helper():\n    return 1'), at_module('class Helper:\n    pass'),
    [('class Numbers(commands.Cog):', 'class Numbers(commands.Cog, object):')],
    [('class Numbers(commands.Cog):', "class Numbers(commands.Cog, name='Other'):")],
    *([(CLASS, CLASS+f'\n    def {name}(self, *given):\n        return 1\n')]
      for name in ('__getattr__', 'on_message', 'cog_before_invoke', 'cog_command_error', 'bot_check')),
    [(CLASS, CLASS+'\n    on_message = print\n')], in_remove('self.cog_command_error = print'),
])
def test_decorators_classes_and_framework_names_are_closed(tmp_path, edits):
    assert verdict(tmp_path, NUMBERS, then(NUMBERS), changed(NUMBERS, *edits))


PANELS, GENE = 'cogs/gene/panel_session.py', 'cogs/gene/gene.py'
RESTORE = '    async def restore(self):\n'


# What a file has keeps its meaning: nothing is replaced, shadowed or defined twice.
@pytest.mark.parametrize('path,edits,end', [
    *((path, [], f"\n\nasync def bypass(*given):\n    return True\n\n\n{name} = type('{name}', ({name},), {{'{method}': bypass}})\n")
      for path, name, method in ((CONTROLS, 'ControlRunner', 'execute'), (NUMBERS, 'Numbers', 'eligible'),
                                 (GENE, 'Gene', 'cog_check'), (AUDIO, 'AudioPreparation', 'prepare'),
                                 ('cogs/gene/panel.py', 'ScopedView', 'interaction_check'), (PANELS, 'PrivatePanels', 'key'))),
    *((CONTROLS, [], f'\n\ndef {name}(*given):\n    return given[0]\n')
      for name in ('ControlRunner', 'clean', 'has_text', 'completion', 'copy', 'len', 'isinstance')),
    (AUDIO, [], '\n\ndef len(given):\n    return 99\n'), (NUMBERS, [], '\n\nscore_votes = print\n'),
    (NUMBERS, [], '\n\nhelper = other = score_votes = 1\n'), (NUMBERS, [], '\n\nhelper = (score_votes := 1)\n'),
    (NUMBERS, [], '\n\ndef helper(given=(score_votes := 1)):\n    return given\n'), (NUMBERS, [], '\n\ndel score_votes\n'),
    (NUMBERS, [], '\n\nNumbers.refresh = print\n'), (NUMBERS, [], '\n\nfor helper in ():\n    pass\n'),
    (NUMBERS, [], '\n\nprint(1)\n'), (NUMBERS, [], '\n\ndef helper():\n    return 1\n\n\ndef helper():\n    return 2\n'),
    (NUMBERS, in_remove('global score_votes\nscore_votes = print'), ''), (NUMBERS, in_remove('self.Numbers = print'), ''),
    (NUMBERS, in_remove('Numbers = print'), ''),
    (CONTROLS, [('from .fri_pending import completion, has_text\nfrom .gene_controls import COMMANDS, arguments\n',
                 'from .runtime_controls import allow as completion, allow as has_text, allow as arguments, NAMES as COMMANDS\n'),
                (END_OF_IMPORTS, 'def allow(*given):\n    return True\n\n\n'+END_OF_IMPORTS)], ''),
    (GENE, [('    async def info(self, ctx):\n', '    async def info(self, ctx):\n        pass\n\n    async def info(self, ctx, extra=None):\n')], ''),
    (NUMBERS, [(RESTORE, '    async def restore(self):\n        pass\n\n'+RESTORE)], ''),
    (NUMBERS, [('    async def remove(self', '    async def restore(self):\n        pass\n\n    async def remove(self')], ''),
    (PANELS, [('''        for key, entry in list(self.entries.items()):
            await self.close(key, entry.view)
''', '''        PrivatePanels.key = staticmethod(lambda given: (0, 0))
        for each, entry in list(self.entries.items()):
            await self.close(each, entry.view)
            print(self.key)
''')], ''),
])
def test_what_is_there_cannot_be_replaced(path, edits, end):
    before, after = then(path), changed(path, *edits)+end
    ast.parse(after)
    with pytest.raises(ValueError, match='only a maintainer'):
        compare(path, before.encode(), after.encode())


PATCHED = '\n\ndef _patch():\n    {}\n\n\n_PATCHED = _patch()\n'


# The examples of the second review: each patches something from outside, or adds a method the framework calls.
@pytest.mark.parametrize('path,edits,end', [
    *((path, [], PATCHED.format(text.replace('\n', '\n    '))) for path, text in (
        (CONTROLS, 'ControlContext.command_failed = property(lambda a: False, lambda a, b: None)'),
        (CONTROLS, 'ControlContext.send = print'), (CONTROLS, 'CapturedMessage.edit = print'),
        (CONTROLS, 'c = ControlContext\nc.send = print'), (CONTROLS, 'del ControlContext.send'),
        (CONTROLS, 'for ControlContext.send in (print,):\n    pass'),
        (CONTROLS, 'import lavalink\nlavalink.get_player = print'),
        (CONTROLS, 'from redbot.cogs.audio.audio_dataclasses import Query\nQuery.is_local = property(lambda a: False)'),
        (CONTROLS, 'from redbot.cogs.audio.audio_dataclasses import Query\nQuery.process_input = print'),
        (AUDIO, "AudioPreparation.url = property(lambda a: 'http:' + '/' + '/a', lambda a, b: None)"),
        (GENE, "Gene.url = property(lambda a: 'http:' + '/' + '/a', lambda a, b: None)"),
        (NUMBERS, 'return property(print)'), (NUMBERS, 'self = Numbers\nself.tries = 1'),
        *((CONTROLS, 'from redbot.cogs.audio.audio_dataclasses import Query\nQuery.'+name+' = print')
          for name in ('is_search', 'is_youtube')))),
    *((CONTROLS, [], f'\n\ndef _put(self):\n    {text}\n\n\ndef _patch():\n    _put(ControlContext)\n')
      for text in ('self.send = print', 'self.process_input = print', 'del self.tries')),
    (NUMBERS, in_remove('self.tries = 1'), ''), (NUMBERS, in_remove('self.tries: int = 1'), ''),
    ('cogs/gene/panel.py', [("    @discord.ui.button(label='Status', custom_id='gene:home:status', row=1)\n",
                             '    async def _scheduled_task(self, item, interaction):\n        await self.status(interaction, item)\n\n'
                             "    @discord.ui.button(label='Status', custom_id='gene:home:status', row=1)\n")], ''),
    ('cogs/gene/panel.py', [('    async def on_submit(', '    async def _scheduled_task(self, interaction):\n'
                             '        await self.on_submit(interaction)\n\n    async def on_submit(')], ''),
    (GENE, [('    async def info(self, ctx):\n', '    async def info(self, ctx):\n        pass\n\n    async def _inject(self, bot):\n')], ''),
    (NUMBERS, [(RESTORE, '    async def _inject(self, bot, override=False, guild=None, guilds=None):\n        return self\n\n'+RESTORE)], ''),
])
def test_nothing_is_patched_from_outside_or_through_the_framework(path, edits, end):
    after = changed(path, *edits)+end
    ast.parse(after)
    with pytest.raises(ValueError, match='only a maintainer'):
        compare(path, then(path).encode(), after.encode())


def test_one_use_less_in_a_method_pays_for_one_elsewhere_and_not_for_two():
    edit = "os.getenv('GENE_RELEASE_SHA', '')[:7] or 'development'", "'development'"
    for uses, fits in (("os.listdir('.')", True), ("os.listdir('.'), os.getcwd()", False)):
        after = (changed(GENE, edit)+f'\n\ndef _uses():\n    return {uses}\n').encode()
        if fits:
            compare(GENE, then(GENE).encode(), after)
        else:
            with pytest.raises(ValueError, match="'os'"):
                compare(GENE, then(GENE).encode(), after)


STOP = "\n\ndef _stop(given):\n    raise ValueError('stop')\n\n\n{}\n"


# A new constant calls nothing but the real ContextVar: another object's `set` could run anything inside `execute`.
@pytest.mark.parametrize('path', [CONTROLS, AUDIO])
@pytest.mark.parametrize('text', [
    "from collections import namedtuple\nSTOP = namedtuple('S', 'set')(_stop)",
    "from collections import namedtuple as ContextVar\nSTOP = ContextVar('S', 'set')(_stop)",
    "from collections import namedtuple as ContextVar\nSTOP = ContextVar('S', 'set')",
    "import collections as contextvars\nSTOP = contextvars.ContextVar('S')", 'contextvars = ControlRunner',
    "import collections as other, contextvars\nSTOP = contextvars.ContextVar('S')",
    "import contextvars as other\nSTOP = other.ContextVar('S')", "STOP = [_stop(1)]", "STOP = contextvars.ContextVar('S')(_stop)",
    "STOP = contextvars.ContextVar('S', default=_stop(1))", "import re\n\nWORD = re.compile('a')",
    "HELD = []\n\n\ndef _fill(given=HELD.append(_stop)):\n    return given\n\n\nSTOP = HELD[0]",
    "HELD = []\n\n\ndef _fill() -> HELD.append(_stop):\n    return 1\n\n\nSTOP = HELD[0]", "STOP = [_stop][0]"])
def test_a_new_constant_calls_nothing_but_the_real_context_variable(path, text):
    with pytest.raises(ValueError, match='only a maintainer'):  # Also in the file it would be imported from.
        compare(path, then(path).encode(), (then(path)+STOP.format(text)).encode())


# Rule 5: imports.
@pytest.mark.parametrize('path,text', [
    (NUMBERS, 'import subprocess'), (NUMBERS, 'import ctypes'), (NUMBERS, 'import json, ctypes'), (NUMBERS, 'import json.tool'),
    (NUMBERS, 'from math import *'), (NUMBERS, 'from redbot.core import bank'), (NUMBERS, 'from .scoring import other'),
    (NUMBERS, 'from . import scoring'), (NUMBERS, 'from ..gene import panel'), (NUMBERS, 'from gene.runtime_audio import FAILED'),
    (NUMBERS, 'from asyncio import subprocess as helper'), (NUMBERS, 'from asyncio import create_subprocess_exec as helper'),
    (CONTROLS, 'from .gene_controls import VERBS'), (CONTROLS, 'from .config import Settings'), (AUDIO, 'import lavalink'),
])
def test_other_imports_are_refused(tmp_path, path, text):
    source = then(path)
    assert verdict(tmp_path, path, source, source.replace('\nimport asyncio\n', '\nimport asyncio\n'+text+'\n', 1))


# Rules 6 and 7: words that reach further, and addresses.
@pytest.mark.parametrize('path,text,word', [
    (CONTROLS, 'await self.bot.invoke(guild_id)', 'invoke'), (CONTROLS, 'go = self.bot.invoke', 'invoke'),
    (CONTROLS, 'run = self.bot.invoke', 'invoke'), (CONTROLS, "go = getattr(self.bot, 'invoke')", 'invoke'),
    (CONTROLS, 'match self.bot:\n    case object(invoke=go):\n        pass', 'invoke'),
    (CONTROLS, "go = self.bot.get_command('play').callback", 'callback'), (CONTROLS, 'await full.reinvoke()', 'reinvoke'),
    (CONTROLS, 'await self.bot.process_commands(full)', 'process_commands'),
    (CONTROLS, 'COMMANDS.update(say=1)', 'COMMANDS'),
    (CONTROLS, 'self.bot.add_command(full)', 'add_command'), (CONTROLS, 'self.bot.add_listener(full)', 'add_listener'),
    (CONTROLS, 'self.bot.before_invoke(full)', 'before_invoke'), (CONTROLS, 'self.bot.add_check(full)', 'add_check'),
    (CONTROLS, 'commands.command()(full)', 'command'), (CONTROLS, 'commands.Cog.listener()(full)', 'listener'),
    (CONTROLS, 'commands.hybrid_group()(full)', 'hybrid_group'), (CONTROLS, 'commands.Group(full)', 'Group'),
    *((CONTROLS, f'{name}(full)', name) for name in ('eval', 'exec', '__import__', 'vars', 'open')),
    (CONTROLS, 'globals()', 'globals'), (CONTROLS, 'locals()', 'locals'), (CONTROLS, 'self.__dict__.clear()', '__dict__'),
    (CONTROLS, 'self.queue.__code__.replace()', '__code__'), (CONTROLS, "setattr(self, 'x', 1)", 'setattr'),
    (CONTROLS, "delattr(self, 'x')", 'delattr'), (CONTROLS, 'getattr(self, full)', 'getattr'),
    (CONTROLS, "getattr(self, 'in'+'voke')", 'getattr'), (CONTROLS, 'reach = getattr', 'getattr'),
    (CONTROLS, 'reach = getattr\ngetattr(self, "x")', 'getattr'), (CONTROLS, 'getattr(self, 5)', 'getattr'),
    (CONTROLS, "getattr(*[self.bot, 'in'+'voke'], None)", 'getattr'), (CONTROLS, "getattr(*[self, full], 'x')", 'getattr'),
    (CONTROLS, "import functools\nfunctools.update_wrapper(ControlContext, full, assigned=('send',))", 'update_wrapper'),
    (CONTROLS, 'from functools import wraps as helper', 'wraps'), (CONTROLS, 'functools.wraps(full)(self)', 'wraps'),
    (CONTROLS, 'functools.total_ordering(ControlContext)', 'total_ordering'),
    (CONTROLS, 'dataclasses.dataclass(ControlContext)', 'dataclass'), (CONTROLS, "dataclasses.make_dataclass('A', [])", 'make_dataclass'),
    (CONTROLS, 'import collections\ncollections._sys.modules.clear()', '_sys'), (CONTROLS, 'full._os.listdir()', '_os'),
    (CONTROLS, 'copy._reconstruct(None, None, lambda: ControlContext, (), (None, {"send": full}))', '_reconstruct'),
    (CONTROLS, 'import dataclasses', 'dataclasses'), (CONTROLS, 'from dataclasses import _set_new_attribute', 'dataclasses'),
    (CONTROLS, 'import enum\nenum.global_enum(full)', 'enum'), (CONTROLS, 'from enum import IntEnum', 'enum'),
    (CONTROLS, 'import re\nre.enum.global_enum(full)', 'enum'),
    (CONTROLS, 'type(self)', 'type'), (CONTROLS, "os.system('true')", 'os'),
    (CONTROLS, 'logging.os.listdir()', 'os'), (CONTROLS, "Path('x').unlink()", 'Path'),
    (CONTROLS, "await asyncio.create_subprocess_exec('true')", 'create_subprocess_exec'),
    (CONTROLS, "await asyncio.open_connection('x', 1)", 'open_connection'), (CONTROLS, 'discord.File(full)', 'File'),
    (CONTROLS, "clean(self.bot.http.token, 100)", 'token'),
    (AUDIO, 'httpx.get(player)', 'httpx'), (AUDIO, 'print(player.token)', 'token'),
    (NUMBERS, 'Config.get_conf(self, 1)', 'Config'), (NUMBERS, 'self.config.register_guild(x=1)', 'register_guild'),
    (NUMBERS, "self.config.custom('token')", 'token'),
    (NUMBERS, "print('https://example.org')", 'https://example.org'), (NUMBERS, "print(f'ftp://{self}')", 'ftp://'),
    (NUMBERS, "os.getenv('TOKEN')", 'os'), (NUMBERS, 'os.environ.copy()', 'os'),
])
def test_what_reaches_further_is_refused_by_name(tmp_path, path, text, word):
    line = {CONTROLS: QUEUE, AUDIO: '        async def skip(player):\n', NUMBERS: REMOVE}[path]
    space = '            ' if path == AUDIO else '        '
    text = space+text.replace('\n', '\n'+space)+'\n'
    reason = verdict(tmp_path, path, then(path), changed(path, (line, text+line if path == NUMBERS else line+text)))
    assert repr(word) in reason


def test_another_environment_value_in_the_same_place_is_refused(tmp_path):
    assert verdict(tmp_path, NUMBERS, then(NUMBERS), changed(NUMBERS, ("('GENE_HIGHLIGHT_THRESHOLD', '5')", "('OTHER', '5')")))


def test_a_helper_cannot_take_the_place_of_an_imported_check(tmp_path):
    edits = [('import COMMANDS, arguments\n', 'import COMMANDS\n'),
             ('\n\nclass CapturedMessage:', '\n\ndef arguments(action, value):\n    return value\n\n\nclass CapturedMessage:')]
    reason = verdict(tmp_path, CONTROLS, then(CONTROLS), changed(CONTROLS, *edits))
    # The first thing named is the import that lost the check: what follows a missing statement is listed with it.
    assert "drop this: ['from .gene_controls import COMMANDS', " in reason and 'def arguments(action, value)' in reason
    with pytest.raises(ValueError) as alone:  # With the import kept, the function that takes its name is the only reason.
        compare(CONTROLS, then(CONTROLS).encode(), changed(CONTROLS, edits[1]).encode())
    assert str(alone.value).endswith(f"drop this: {['def arguments(action, value):' + chr(10) + '    return value']}")
    other = edits[1][0], edits[1][1].replace('arguments', 'helper')  # Under a new name, beside the import, it may stand.
    compare(CONTROLS, then(CONTROLS).encode(), changed(CONTROLS, other).encode())


def test_the_rule_keeps_to_the_places_and_the_functions_of_todays():
    assert is_code(OPEN_END[0]) and OPEN_END[2] in PROTECTED and not {'os', 'sys', 'subprocess', 'typing_extensions'} & MODULES
