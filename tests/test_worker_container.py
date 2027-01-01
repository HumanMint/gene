"""The coding worker with real containers: mounts, user, network and environment. The hosted checks run it on their own
host (it needs Docker); everywhere else it is skipped, and test_worker.py checks the same commands without Docker."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from scripted_agent import LEAK  # noqa: E402
from worker_harness import TOKEN, git, make_worker  # noqa: E402

IMAGE = os.environ.get('GENE_CONTAINER_IMAGE')
pytestmark = pytest.mark.skipif(not IMAGE, reason='Needs Docker and the worker image')
run = subprocess.run
# Runs with the feature tests, in the container that runs a candidate's code.
PROBE = f'''import os
import pathlib
import socket

import pytest


def test_nothing_to_reach_and_nothing_to_take():
    assert not any(name.startswith(('GENE_', 'CLAUDE_', 'GIT_')) or 'probe-value' in value
                   for name, value in os.environ.items())
    assert os.getuid() == {os.getuid()}
    for path in ('/workspace/probe', '/app/probe', '/etc/probe'):
        with pytest.raises(OSError):
            pathlib.Path(path).write_text('probe')
    with pytest.raises(OSError):
        socket.create_connection(('1.1.1.1', 443), 3)
    assert [name for _, name in socket.if_nameindex()] == ['lo']
'''


class Docker:
    """Docker itself, with the worker image of this check instead of one built from the throwaway repository."""

    def __init__(self, image):
        self.image, self.names = image, []

    def __call__(self, arguments, **options):
        if arguments[:3] == ['docker', 'image', 'inspect']:
            return subprocess.CompletedProcess(arguments, 0, '', '')
        if arguments[:2] == ['docker', 'run']:
            self.names.append(arguments[arguments.index('--name')+1])
            arguments = [self.image if word.startswith('gene-coding:') else word for word in arguments]
        return run(arguments, **options)


@pytest.fixture(scope='module')
def image():
    """The worker image, where the `claude` command is the scripted agent."""
    recipe = f'''FROM {IMAGE}
USER 0
COPY scripted_agent.py frozen_cases.py larger_cases.py /opt/agent/
RUN chmod -R a+rX /opt/agent && rm /usr/local/bin/claude \\
    && printf '#!/bin/sh\\nexec python /opt/agent/scripted_agent.py "$@"\\n' > /usr/local/bin/claude \\
    && chmod 755 /usr/local/bin/claude
'''
    run(['docker', 'build', '-q', '-t', 'gene-scripted-agent:check', '-f', '-', str(Path(__file__).parent)],
        input=recipe, text=True, check=True)
    return 'gene-scripted-agent:check'


@pytest.fixture
def make(tmp_path, monkeypatch, image):
    monkeypatch.setenv('GENE_SANDBOX_UID', str(os.getuid()))
    monkeypatch.setenv('GENE_WORKER_TOKEN', 'probe-value')
    monkeypatch.setenv('GIT_AUTHOR_NAME', 'probe-value')
    return lambda name, **options: make_worker(tmp_path, monkeypatch, name, docker=Docker(image), **options)


def finish(worker):
    [result] = worker.api.sent('finish')
    return result


def test_a_repair_goes_through_every_stage_in_its_container(make):
    worker = make('1-crash', extra={'tests/features/test_probe.py': PROBE})
    worker.tick()
    proposal = finish(worker).get('proposal')
    assert proposal, finish(worker)
    assert git(worker.remote, 'diff', '--name-only', proposal['base_sha'], proposal['sha']).split() == [
        'cogs/gene/gene.py', 'tests/features/test_repair_a1b2c3d4e5f6.py']
    assert len(worker.docker.names) == 10
    left = run(['docker', 'ps', '-aq', '--filter', 'name=gene-'], capture_output=True, text=True, check=True).stdout
    assert not left


def test_a_sign_in_in_the_containers_output_throws_everything_away(make):
    worker = make('7-feature')
    worker.api.job['body'] += ' '+LEAK
    worker.tick()
    assert 'own sign-in' in finish(worker)['error'] and TOKEN not in finish(worker)['error']
    assert git(worker.remote, 'branch', '--format=%(refname:short)') == 'main'
