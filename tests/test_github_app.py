"""The coding worker's GitHub App against a stand-in for GitHub's API. No request leaves the machine."""

import base64
import json
import subprocess

import httpx
import pytest

from gene.github_app import PENDING, GitHubApp, describe

SHA = 'a'*40


@pytest.fixture(scope='module')
def key(tmp_path_factory):
    path = tmp_path_factory.mktemp('key')/'app.pem'
    subprocess.run(['openssl', 'genrsa', '-out', str(path), '2048'], check=True, capture_output=True)
    return path


def app(key, answers):
    asked = []

    def answer(request):
        asked.append(request)
        if request.url.path == '/app/installations/2/access_tokens':
            return httpx.Response(201, json={'token': 'installation-token'})
        return httpx.Response(200, json=answers(request))
    return GitHubApp('HumanMint/gene', '1', '2', key, transport=httpx.MockTransport(answer)), asked


def test_it_signs_in_as_the_app_once_an_hour_for_one_repository_and_three_permissions(key, tmp_path):
    github, asked = app(key, lambda request: {'number': 7})
    github.pull(7)
    github.pull(7)
    assert [request.url.path for request in asked] == ['/app/installations/2/access_tokens'] + [
        '/repos/HumanMint/gene/pulls/7']*2
    assert json.loads(asked[0].content) == {'repositories': ['gene'], 'permissions': {
        'contents': 'write', 'pull_requests': 'write', 'checks': 'read'}}
    head, claims, signature = asked[0].headers['authorization'].removeprefix('Bearer ').split('.')

    def decode(part):
        return base64.urlsafe_b64decode(part+'='*(-len(part) % 4))
    claims_read = json.loads(decode(claims))
    assert claims_read['iss'] == '1' and 0 < claims_read['exp']-claims_read['iat'] <= 600
    (tmp_path/'signature').write_bytes(decode(signature))
    public = subprocess.run(['openssl', 'rsa', '-in', str(key), '-pubout'], check=True, capture_output=True).stdout
    (tmp_path/'public').write_bytes(public)
    subprocess.run(['openssl', 'dgst', '-sha256', '-verify', str(tmp_path/'public'), '-signature',
                    str(tmp_path/'signature')], input=f'{head}.{claims}'.encode(), check=True, capture_output=True)
    assert asked[1].headers['authorization'] == 'Bearer installation-token'
    github.until = 0
    github.pull(7)
    assert asked[3].url.path == '/app/installations/2/access_tokens'


def test_a_push_carries_the_token_in_its_environment_only(key):
    github, _ = app(key, lambda request: {})
    environment = github.git_environment()
    assert environment['GIT_CONFIG_KEY_0'] == 'http.https://github.com/.extraheader'
    value = environment['GIT_CONFIG_VALUE_0'].removeprefix('Authorization: Basic ')
    assert base64.b64decode(value) == b'x-access-token:installation-token'


@pytest.mark.parametrize('runs,passed', [
    ([], None),
    ([('images', 'completed', 'success')], None),
    ([('images', 'completed', 'success'), ('tests', 'in_progress', None)], None),
    ([('images', 'completed', 'success'), ('tests', 'completed', 'success'), ('other', 'queued', None)], None),
    ([('images', 'completed', 'success'), ('tests', 'completed', 'success'), ('other', 'completed', 'skipped')], True),
    ([('images', 'completed', 'failure'), ('tests', 'in_progress', None)], False),
    ([('images', 'completed', 'success'), ('tests', 'completed', 'cancelled')], False),
    ([('images', 'completed', 'success'), ('tests', 'completed', 'skipped')], None),
])
def test_the_hosted_checks_pass_only_when_both_required_ones_did(key, runs, passed):
    github, _ = app(key, lambda request: {'check_runs': [
        {**dict(zip(('name', 'status', 'conclusion'), run)), 'check_suite': {'id': 1}} for run in runs]})
    assert github.checked(SHA) is passed


GREEN = [('images', 'completed', 'success'), ('tests', 'completed', 'success')]


@pytest.mark.parametrize('second,passed', [
    ([], None),
    ([('images', 'completed', 'success')], None),
    ([('images', 'completed', 'success'), ('tests', 'queued', None)], None),
    ([('images', 'completed', 'success'), ('tests', 'completed', 'skipped')], None),
    ([('images', 'completed', 'success'), ('tests', 'completed', 'failure')], False),
    (GREEN, True),
])
def test_a_repair_of_the_live_version_needs_both_runs_green(key, second, passed):
    def runs(suites):
        return {'check_runs': [{'name': name, 'status': status, 'conclusion': conclusion, 'check_suite': {'id': suite}}
                               for suite, rows in suites for name, status, conclusion in rows]}
    github, _ = app(key, lambda request: runs([(1, GREEN), (2, second)]))
    assert github.checked(SHA, 2) is passed
    github, _ = app(key, lambda request: runs([(1, GREEN), (1, GREEN)]))
    assert github.checked(SHA, 2) is None  # The same run counted twice proves nothing more.


def test_an_approval_names_the_exact_commit_once(key):
    github, asked = app(key, lambda request: {})
    pull = {'number': 7, 'body': describe({'id': 'job'}, ['cogs/a.py'])[1]}
    assert github.approve(pull, SHA)
    [change] = [request for request in asked if request.method == 'PATCH']
    body = json.loads(change.content)['body']
    assert 'codex_verdict: no-blocking @ '+SHA in body and PENDING not in body
    assert github.approve({'number': 7, 'body': body}, SHA)
    for changed in (None, '', 'no block', PENDING+'\n'+PENDING, 'codex_verdict: no-blocking @ '+'b'*40):
        assert not github.approve({'number': 7, 'body': changed}, SHA)
    assert len([request for request in asked if request.method == 'PATCH']) == 1


def test_only_open_pull_requests_of_the_worker_count_as_ours(key):
    def pull(number, branch, author='Bot'):
        return {'number': number, 'head': {'ref': branch}, 'user': {'type': author}}
    github, asked = app(key, lambda request: [pull(1, 'codex/request-a'), pull(2, 'claude/request-a'),
                                              pull(3, 'codex/request-b', 'User')])
    assert [found['number'] for found in github.ours()] == [1]
    assert asked[-1].url.params['state'] == 'open' and asked[-1].url.params['per_page'] == '100'


@pytest.mark.parametrize('status,live', [('ahead', True), ('identical', True), ('behind', False), ('diverged', False)])
def test_a_merged_change_is_live_only_inside_the_running_commit(key, status, live):
    github, asked = app(key, lambda request: {'status': status})
    assert github.contains('b'*40, SHA) is live
    assert asked[-1].url.path.endswith(f'/compare/{SHA}...{"b"*40}')


def test_the_text_on_github_is_a_template_of_names_and_checks():
    title, body = describe({'id': 'a1b2c3d4e5f6', 'body': 'words of a report'}, ['cogs/a.py', 'tests/features/t.py'],
                           'tests/features/t.py')
    assert title == 'Automatic repair a1b2c3d4e5f6' and 'words of a report' not in body
    assert body.count('`cogs/a.py`') == 1 and '`tests/features/t.py` fails on the unchanged code' in body
    assert body.rstrip().endswith('-->') and 'type: fix' in body and PENDING in body
    feature = describe({'id': 'x'}, ['cogs/a.py'])[1]
    assert 'type: feature' in feature and feature.splitlines()[0] == body.splitlines()[0]
    assert 'Since 2026-12-31 a proven repair' in body and "need the owner's yes." in body
