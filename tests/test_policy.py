import pytest

from gene.policy import git, validate_checkout, validate_paths


@pytest.mark.parametrize('path', ['src/gene/api.py', 'ops/compose.yml', '.github/workflows/ci.yml',
                                 'pyproject.toml', 'AGENTS.md', 'tests/test_api.py',
                                 'cogs/../src/gene/api.py', 'cogs/x/.git/config', 'cogs/bin.exe',
                                 'tests/features/conftest.py', 'cogs/@everyone.py', 'cogs/a`b.py', 'cogs/a\nb.py'])
def test_feature_jobs_cannot_change_control_plane(path):
    with pytest.raises(ValueError):
        validate_paths([path])


def test_a_name_with_a_leading_space_is_not_read_as_another_files(tmp_path):
    for name in ('cogs/b.py', ' cogs/b.py'):
        (tmp_path/name).parent.mkdir()
        (tmp_path/name).write_text('VALUE = 1\n')
    git(tmp_path, 'init', '-q')
    git(tmp_path, 'add', 'cogs/b.py')
    git(tmp_path, '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'One')
    (tmp_path/'cogs/b.py').write_text('VALUE = 2\n')
    with pytest.raises(ValueError, match='protected path:  cogs/b.py'):
        validate_checkout(tmp_path)


def test_feature_code_and_feature_tests_are_allowed():
    validate_paths(['cogs/ping/ping.py', 'tests/features/test_ping.py', 'docs/features/ping.md'])


@pytest.mark.parametrize('source', [
    "self.token = os.getenv('GENE_RUNTIME_TOKEN', '')",
    "token = config.runtime_token",
    "headers = {'Authorization': f'Bearer {self.token}'}",
])
def test_environment_secret_references_are_not_hardcoded_credentials(tmp_path, monkeypatch, source):
    path = tmp_path / 'cogs' / 'feature.py'
    path.parent.mkdir()
    path.write_text(source)
    monkeypatch.setattr('gene.policy.git', lambda *args, **options: b'cogs/feature.py\0')
    assert validate_checkout(tmp_path) == ['cogs/feature.py']


@pytest.mark.parametrize('source', [
    "token = 'example-secret-value'",
    "token: str = 'example-secret-value'",
    "config = {'password': 'example-secret-value'}",
    "secret = 'example{secret}value'",
    "value = 'ghp_" + 'A' * 36 + "'",
])
def test_hardcoded_credentials_still_block_feature_publication(tmp_path, monkeypatch, source):
    path = tmp_path / 'cogs' / 'feature.py'
    path.parent.mkdir()
    path.write_text(source)
    monkeypatch.setattr('gene.policy.git', lambda *args, **options: b'cogs/feature.py\0')
    with pytest.raises(ValueError, match='Potential credentials'):
        validate_checkout(tmp_path)
