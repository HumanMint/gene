"""The coding worker's GitHub App. It pushes a branch and opens a pull request; a rule on main keeps it from merging.

The repository is public, so what goes there is a fixed template: the kind of job, its own random id, file names, the
test's name and check results. Never the request, the assessment, a Discord id or anything an agent wrote."""

import base64
import json
import subprocess
import time

import httpx

BRANCH = 'codex/request-'  # Then the job's id. Only this worker's App uses it.
REQUIRED = {'images', 'tests'}  # The hosted checks that must have passed, by name.
PENDING = 'codex_verdict: pending'


def encode(data: bytes):
    return base64.urlsafe_b64encode(data).rstrip(b'=')


def describe(job, paths, test_path=None):
    """Title and body for a job's pull request."""
    repair = test_path is not None
    title = ('Automatic repair ' if repair else 'Approved feature ')+job['id']
    checks = ['`tests/features` and lint pass', 'A second agent checked this exact commit']
    if repair:
        checks.insert(0, f'`{test_path}` fails on the unchanged code and passes here')
    return title, '\n'.join([
        'Prepared by the coding worker. '+('It goes past the bodies of existing functions, so it needs the owner\'s yes.'
        if job.get('owner_only') else 'Since 2026-12-31 a proven repair of an existing feature may go live after Fri\'s '
        'own yes to the exact commit, through the installer. Features, and everything Fri is unsure of, need the '
        'owner\'s yes.'), '',
        '## Changed files', *(f'- `{path}`' for path in paths), '', '## Checks', *('- '+line for line in checks), '',
        '<!-- release-notes', 'type: '+('fix' if repair else 'feature'), 'roadmap: none', 'codex_rounds: 1', PENDING,
        'items: 1', 'summary: '+title, '-->'])


class GitHubApp:
    def __init__(self, repo, app_id, installation, key, *, transport=None):
        self.repo, self.app_id, self.installation, self.key = repo, app_id, installation, key
        self.client = httpx.Client(base_url='https://api.github.com', timeout=30, trust_env=False, transport=transport,
                                   headers={'Accept': 'application/vnd.github+json'})
        self.token, self.until = '', 0.0

    def sign(self, now):
        claims = {'iat': now-60, 'exp': now+540, 'iss': self.app_id}
        text = b'.'.join(encode(json.dumps(part).encode()) for part in ({'alg': 'RS256', 'typ': 'JWT'}, claims))
        signed = subprocess.run(['openssl', 'dgst', '-sha256', '-sign', str(self.key)], input=text,
                                capture_output=True, check=True, timeout=30).stdout
        return (text+b'.'+encode(signed)).decode()

    def authorization(self):
        if time.time() >= self.until:
            response = self.client.post(f'/app/installations/{self.installation}/access_tokens',
                headers={'Authorization': 'Bearer '+self.sign(int(time.time()))},
                json={'repositories': [self.repo.split('/')[1]],
                      'permissions': {'contents': 'write', 'pull_requests': 'write', 'checks': 'read'}})
            response.raise_for_status()
            self.token, self.until = response.json()['token'], time.time()+3000  # It lasts an hour.
        return self.token

    def call(self, method, path, data=None):
        response = self.client.request(method, f'/repos/{self.repo}/{path}', json=data,
                                       headers={'Authorization': 'Bearer '+self.authorization()})
        response.raise_for_status()
        return response.json()

    def git_environment(self):
        """Lets one `git push` sign in without the token in an argument or a file."""
        basic = base64.b64encode(('x-access-token:'+self.authorization()).encode()).decode()
        return {'GIT_CONFIG_COUNT': '1', 'GIT_CONFIG_KEY_0': 'http.https://github.com/.extraheader',
                'GIT_CONFIG_VALUE_0': 'Authorization: Basic '+basic}

    def open(self, branch, title, body):
        return self.call('POST', 'pulls', {'title': title, 'body': body, 'head': branch, 'base': 'main'})

    def ours(self):
        """The worker's open pull requests, whatever it remembers of them."""
        return [pull for pull in self.call('GET', 'pulls?state=open&per_page=100')
                if pull['head']['ref'].startswith(BRANCH) and pull['user']['type'] == 'Bot']

    def pull(self, number):
        return self.call('GET', f'pulls/{int(number)}')

    def close(self, number):
        self.call('PATCH', f'pulls/{int(number)}', {'state': 'closed'})

    def approve(self, pull, sha):
        """Name the approved commit in the block the merge sweep reads. False when someone changed that block."""
        body, verdict = pull['body'] or '', 'codex_verdict: no-blocking @ '+sha
        if body.count('codex_verdict:') != 1 or not (PENDING in body or verdict in body):
            return False
        if PENDING in body:
            self.call('PATCH', f'pulls/{pull["number"]}', {'body': body.replace(PENDING, verdict)})
        return True

    def checked(self, sha, times=1):
        """True once the hosted checks passed in that many separate runs, False when one failed, None until then."""
        runs = self.call('GET', f'commits/{sha}/check-runs?per_page=100')['check_runs']
        if any(run['status'] == 'completed' and run['conclusion'] not in ('success', 'neutral', 'skipped') for run in runs):
            return False
        passed = {(run['name'], run['check_suite']['id']) for run in runs if run['conclusion'] == 'success'}
        return True if all(sum(name == required for name, _ in passed) >= times for required in REQUIRED) and all(
            run['status'] == 'completed' for run in runs) else None

    def contains(self, live, merged):
        """Whether the live commit includes the merged one."""
        return self.call('GET', f'compare/{merged}...{live}')['status'] in ('ahead', 'identical')
