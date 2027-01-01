"""Runs the real coding worker on a throwaway copy of Gene: a local bare repository, a stand-in for GitHub's API and
one for Fri's controller. The agent is scripted, the tests and lint are real."""

import io
import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from frozen_cases import CASES

from gene.github_app import REQUIRED, GitHubApp

ROOT = Path(__file__).resolve().parent.parent
AGENT = ROOT/'tests/scripted_agent.py'
TOKEN = 'plan-sign-in-for-tests-only'
# The cases plant their faults in this Gene, so a later change to the real one never breaks them.
BASE = '726e1cc4b9036c86f73279c6525966d1c5911e09'
run = subprocess.run


def git(root, *arguments):
    return run(['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', '-c', 'init.defaultBranch=main',
                *arguments], cwd=root, check=True, capture_output=True, text=True).stdout.strip()


def repository(folder, plant=None, extra=None, base=BASE):
    """A bare repository with Gene as of `base`, and one planted fault: an edit, or a list of them."""
    source = folder/'source'
    source.mkdir()
    archive = run(['git', 'archive', base, 'cogs', 'src', 'tests/features', 'tests/__init__.py', 'tests/conftest.py',
                   'tests/controller.py', 'pyproject.toml', 'uv.lock', '.gitignore'], cwd=ROOT, capture_output=True)
    if archive.returncode and not os.environ.get('CI'):  # The hosted checks fetch it, so there it must run.
        pytest.skip(f'{base} is not in this checkout')
    with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
        tar.extractall(source, filter='data')
    for name, text in {'ops/Dockerfile': 'FROM scratch\n', 'AGENTS.md': '# Rules\n', **(extra or {})}.items():
        (source/name).parent.mkdir(exist_ok=True)
        (source/name).write_text(text)
    git(source, 'init', '-q')
    for path, good, bad in [plant] if isinstance(plant, tuple) else plant or []:
        text = (source/path).read_text()
        assert text.count(good) == 1, (path, good)
        (source/path).write_text(text.replace(good, bad))
    git(source, 'add', '-A')
    git(source, 'commit', '-q', '-m', 'Gene')
    git(folder, 'clone', '-q', '--bare', str(source), 'gene.git')
    return folder/'gene.git', git(source, 'rev-parse', 'HEAD')


class GitHub(GitHubApp):
    """The App helper with GitHub's API played from the bare repository. `checks` is what the hosted checks answer, in
    order: True, False, None while they run, or an error."""

    def __init__(self, bare):
        self.bare, self.pulls, self.checks, self.live, self.repo = bare, {}, [True], False, 'HumanMint/gene'

    def git_environment(self):
        return {}

    def add(self, number, branch, sha, body='codex_verdict: pending', title='', **changes):
        self.pulls[number] = {
            'number': number, 'title': title, 'body': body, 'state': 'open', 'merged': False, 'mergeable': True,
            'merge_commit_sha': 'c'*40, 'head': {'ref': branch, 'sha': sha}, 'base': {'ref': 'main'},
            'user': {'type': 'Bot'}, 'html_url': f'https://github.com/HumanMint/gene/pull/{number}', **changes}
        return self.pulls[number]

    def call(self, method, path, data=None):
        path, _, query = path.partition('?')
        kind, _, rest = path.partition('/')
        if kind == 'compare':
            return {'status': 'ahead' if self.live else 'diverged'}
        if kind == 'commits':
            passed = self.checks.pop(0) if len(self.checks) > 1 else self.checks[0]
            if isinstance(passed, Exception):
                raise passed
            return {'check_runs': [{'name': name, 'status': 'queued' if passed is None else 'completed',
                                    'conclusion': 'success' if passed else 'failure', 'check_suite': {'id': suite}}
                                   for name in REQUIRED for suite in (1, 2)]}  # The branch's run, the pull request's.
        if method == 'POST':
            return self.add(max([6, *self.pulls])+1, data['head'], git(self.bare, 'rev-parse', data['head']), data['body'], data['title'])
        if not rest:
            assert 'state=open' in query
            return [pull for pull in self.pulls.values() if pull['state'] == 'open']
        self.pulls[int(rest)].update(data or {})
        return self.pulls[int(rest)]


class Controller:
    """Fri's side of the worker's routes, as far as one job needs it."""

    def __init__(self, live, job):
        self.live, self.job, self.jobs, self.posts = live, job, [], []

    def post(self, path, data=None, patience=0):
        self.posts.append((path, json.loads(json.dumps(data or {}))))
        if path == '/worker/open':
            return {'active_sha': self.live, 'claimable': self.job is not None, 'jobs': self.jobs}
        if path == '/worker/claim':
            if data != {'active_sha': self.live}:
                return None
            job, self.job = self.job, None
            return job
        if path.endswith('/finish') and (proposal := (data or {}).get('proposal')):
            self.jobs.append({'id': 'a1b2c3d4e5f6', 'state': 'review', 'sha': proposal['sha'], 'pr': proposal['pr']})
        return {'ok': True}

    def lose(self, route, *, taken=True, answer=None):
        """From here on one route fails: no answer at all, or that HTTP status. `taken`: Fri acted on it anyway."""
        post = self.post

        def failing(path, data=None, patience=0):
            if not path.endswith('/'+route):
                return post(path, data, patience)
            if taken:
                post(path, data, patience)
            request = httpx.Request('POST', 'http://controller'+path)
            if answer is None:
                raise httpx.ReadTimeout('no answer', request=request)
            raise httpx.HTTPStatusError('refused', request=request, response=httpx.Response(answer, request=request))
        self.post = failing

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
    job = {'id': 'a1b2c3d4e5f6', 'lease': 'lease', 'kind': case['kind'], 'body': case['report'], 'recent': [],
           'cost_micros': 0}
    return {**job, 'repair': {'request_ref': 'c'*64}} if case['kind'] == 'repair' else job


def make_worker(folder, monkeypatch, name, *, docker=None, extra=None):
    """A worker for one frozen case; docker=None runs the containers' commands locally."""
    from gene import policy
    from gene import worker as module
    bare, live = repository(folder, CASES[name]['plant'], extra, CASES[name].get('base', BASE))

    def wrapped(root, *arguments, **options):  # The worker's own git refuses local repositories.
        if arguments[0] in ('clone', 'fetch', 'push'):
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
    worker.docker, worker.clock, worker.rest = docker, clock, 0.0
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
