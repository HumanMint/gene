"""Runs the real coding worker on a throwaway copy of Gene: a local bare repository, a stand-in for GitHub's API and
one for Fri's controller. The agent is scripted, the tests and lint are real."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from frozen_cases import CASES

ROOT = Path(__file__).resolve().parent.parent
AGENT = ROOT/'tests/scripted_agent.py'
TOKEN = 'plan-sign-in-for-tests-only'
run = subprocess.run


def git(root, *arguments):
    return run(['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', '-c', 'init.defaultBranch=main',
                *arguments], cwd=root, check=True, capture_output=True, text=True).stdout.strip()


def repository(folder, plant=None, extra=None):
    """A bare copy of this checkout's Gene, with one planted fault."""
    source = folder/'source'
    for part in ('cogs', 'src', 'tests/features'):
        shutil.copytree(ROOT/part, source/part, ignore=shutil.ignore_patterns('__pycache__'))
    for name in ('pyproject.toml', 'uv.lock', 'tests/__init__.py', 'tests/conftest.py', 'tests/controller.py'):
        shutil.copy(ROOT/name, source/name)
    (source/'ops').mkdir()
    (source/'ops/Dockerfile').write_text('FROM scratch\n')
    (source/'AGENTS.md').write_text('# Rules\n')
    (source/'.gitignore').write_text('__pycache__/\n')
    for name, text in (extra or {}).items():
        (source/name).write_text(text)
    git(source, 'init', '-q')
    if plant:
        path, good, bad = plant
        text = (source/path).read_text()
        assert text.count(good) == 1, plant
        (source/path).write_text(text.replace(good, bad))
    git(source, 'add', '-A')
    git(source, 'commit', '-q', '-m', 'Gene')
    git(folder, 'clone', '-q', '--bare', str(source), 'gene.git')
    return folder/'gene.git', git(source, 'rev-parse', 'HEAD')


class GitHub:
    """What the App helper does, on the bare repository. `checks` is what the hosted checks answer, in order."""

    def __init__(self, bare):
        self.bare, self.pulls, self.checks, self.live = bare, {}, [True], False

    def git_environment(self):
        return {}

    def open(self, branch, title, body):
        self.pulls[7] = {'number': 7, 'title': title, 'body': body, 'state': 'open', 'merged': False, 'mergeable': True,
                         'merge_commit_sha': 'c'*40, 'head': {'ref': branch, 'sha': git(self.bare, 'rev-parse', branch)},
                         'html_url': 'https://github.com/HumanMint/gene/pull/7'}
        return self.pulls[7]

    def pull(self, number):
        return self.pulls[number]

    def close(self, number):
        self.pulls[number]['state'] = 'closed'

    def approve(self, pull, sha):
        from gene.github_app import PENDING
        pull['body'] = pull['body'].replace(PENDING, 'codex_verdict: no-blocking @ '+sha)

    def checked(self, sha):
        return self.checks.pop(0) if len(self.checks) > 1 else self.checks[0]

    def contains(self, live, merged):
        return self.live


class Controller:
    """Fri's side of the worker's routes, as far as one job needs it."""

    def __init__(self, live, job):
        self.live, self.job, self.jobs, self.posts = live, job, [], []

    def post(self, path, data=None, patience=0):
        self.posts.append((path, json.loads(json.dumps(data or {}))))
        if path == '/worker/open':
            return {'active_sha': self.live, 'claimable': self.job is not None, 'jobs': self.jobs}
        if path == '/worker/claim':
            job, self.job = self.job, None
            return job
        return {'ok': True}

    def sent(self, route):
        return [data for path, data in self.posts if path.endswith('/'+route)]


class LocalDocker:
    """Runs a `docker run` command straight in the checkout, with only the environment the container would get."""

    def __init__(self):
        self.calls, self.prompts = [], []
        self.instead = {}  # stage: a function (checkout, prompt) that answers for the agent with (events, exit code).

    def __call__(self, arguments, **options):
        if arguments[0] != 'docker':
            return run(arguments, **options)
        if arguments[1] != 'run':
            return subprocess.CompletedProcess(arguments, 0, '', '')
        self.calls.append(arguments)
        image = next(n for n, word in enumerate(arguments) if word.startswith('gene-coding:'))
        program, *rest = arguments[image+1:]
        root = next(word for word in arguments if ',dst=/workspace' in word).split('src=')[1].split(',')[0]
        given = options.pop('env', None) or {}
        names = [arguments[n+1] for n in range(image) if arguments[n] == '-e']
        environment = {name.split('=')[0]: name.split('=', 1)[1] if '=' in name else given[name] for name in names}
        environment.update(PATH=os.environ['PATH'], PYTHONPATH=f'{root}/src:{root}')
        if program == 'claude':
            self.prompts.append(options['input'].decode())
            if answer := self.instead.get(self.stages()[-1]):
                events, code = answer(Path(root), self.prompts[-1])
                options['stdout'].write('\n'.join(map(json.dumps, events)).encode())
                options['stdout'].flush()
                return subprocess.CompletedProcess(arguments, code)
        command = {'claude': [sys.executable, str(AGENT)], 'python': [sys.executable],
                   'ruff': [str(Path(sys.executable).parent/'ruff')]}[program]
        return run([*command, *rest], cwd=root, env=environment, **options)

    def stages(self):
        return [call[call.index('--name')+1].split('-')[1] for call in self.calls]


def answered(cost=0.25, **fields):
    """The CLI's closing event."""
    return {'type': 'result', 'subtype': 'success', 'is_error': False, 'num_turns': 3, 'result': 'Changed what was asked.',
            'total_cost_usd': cost, 'usage': {'input_tokens': 10, 'cache_creation_input_tokens': 20,
            'cache_read_input_tokens': 70, 'output_tokens': 5, 'output_tokens_details': {'thinking_tokens': 2}}, **fields}


def make_job(name):
    case = CASES[name]
    job = {'id': 'a1b2c3d4e5f6', 'lease': 'lease', 'kind': case['kind'], 'body': case['report'], 'recent': []}
    return {**job, 'repair': {'request_ref': 'c'*64}} if case['kind'] == 'repair' else job


def make_worker(folder, monkeypatch, name, *, docker=None, extra=None):
    """A worker for one frozen case; docker=None runs the containers' commands locally."""
    from gene import policy
    from gene import worker as module
    bare, live = repository(folder, CASES[name]['plant'], extra)

    def wrapped(root, *arguments, **options):  # The worker's own git refuses local repositories.
        if arguments[0] in ('clone', 'push'):
            return git(root, *arguments)
        return policy.git(root, *arguments, **options)
    monkeypatch.setattr(module, 'git', wrapped)
    docker = docker or LocalDocker()
    monkeypatch.setattr(module.subprocess, 'run', docker)
    # The worker's own clock only: subprocess waits with the real one.
    clock = SimpleNamespace(now=0.0, monotonic=lambda: clock.now)
    clock.sleep = lambda seconds: setattr(clock, 'now', clock.now+seconds)
    monkeypatch.setattr(module, 'time', clock)
    worker = module.Worker.__new__(module.Worker)
    worker.root, worker.remote = folder/'work', str(bare)
    worker.root.mkdir()
    worker.token_file = folder/'token'
    worker.token_file.write_text(TOKEN+'\n')
    worker.api, worker.github = Controller(live, make_job(name)), GitHub(bare)
    worker.docker, worker.clock = docker, clock
    return worker


def hidden_test_passes(worker, folder, sha, text):
    """Whether a finished commit holds the case's hidden test."""
    checkout = folder/('hidden-'+sha[:7])
    git(folder, 'clone', '-q', worker.remote, str(checkout))
    git(checkout, 'checkout', '-q', sha)
    (checkout/'tests/features/test_hidden.py').write_text(text)
    result = run([sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider', 'tests/features'], cwd=checkout,
                 env={'PATH': os.environ['PATH'], 'HOME': str(folder), 'PYTHONPATH': f'{checkout}/src:{checkout}',
                      'PYTEST_DISABLE_PLUGIN_AUTOLOAD': '1', 'PYTHONDONTWRITEBYTECODE': '1'}, capture_output=True, text=True)
    return result.returncode == 0
