"""Release scope checks executed by the trusted wrapper, outside candidate code."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

# The code the coding worker may change: a name ending in / is a folder, any other one exact file. The owner
# decides this list. A file outside cogs/ is held to its existing, unprotected functions (repair_policy).
CODE = ('cogs/', 'src/gene/runtime_controls.py', 'src/gene/runtime_audio.py')
SHA = re.compile(r'^[a-f0-9]{40}$')


class NoFeatureChanges(ValueError):
    pass


def git(root: Path, *args: str, raw=False, extra: dict | None = None):
    # Disable hooks, file protocols and user-supplied Git configuration.
    environment = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    environment.update({'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null',
                        'GIT_TERMINAL_PROMPT': '0', **(extra or {})})
    result = subprocess.run(['git', '-c', f'safe.directory={root}',
                             '-c', 'core.hooksPath=/dev/null', '-c', 'core.fsmonitor=false',
                             '-c', 'protocol.file.allow=never', '-c', 'core.sshCommand=' +
                             os.getenv('GENE_GIT_SSH_COMMAND', 'ssh -oBatchMode=yes'),
                             *args], cwd=root, env=environment, capture_output=True, text=not raw, check=True, timeout=600)
    return result.stdout if raw else result.stdout.strip()


def listed(root: Path, *args: str):
    """The names a `-z` listing holds, exactly as they are."""
    return [name for name in os.fsdecode(git(root, *args, raw=True)).split('\0') if name]


def is_code(path: str):
    return any(path.startswith(name) if name.endswith('/') else path == name for name in CODE)


def validate_paths(paths: list[str]):
    if not paths:
        raise NoFeatureChanges('No feature changes were produced')
    for path in paths:
        allowed = is_code(path) or path.startswith(('tests/features/', 'docs/features/'))
        # A conftest.py could turn failed tests into passed ones. The characters: names go to GitHub as they are.
        if not allowed or any(p in ('.git', '..', 'conftest.py') for p in Path(path).parts) or not re.fullmatch(
                r'[\w./-]+', path, re.ASCII):
            raise ValueError(f'Feature job changed a protected path: {path}')
        if Path(path).suffix not in ('.py', '.json', '.md', '.txt'):
            raise ValueError(f'Unsupported feature file: {path}')


def validate_checkout(root: Path):
    paths = sorted({*listed(root, 'diff', '--name-only', '-z', 'HEAD'),
                    *listed(root, 'ls-files', '--others', '-z')})  # Ignored files too: nothing may hide.
    validate_paths(paths)
    for name in paths:
        path = root / name
        # Reject symlinks anywhere in the path, including deleted files' parents.
        for item in (path, *path.parents):
            if item == root:
                break
            if item.is_symlink():
                raise ValueError(f'Symlinks are not allowed in feature releases: {name}')
        if path.exists() and (not path.is_file() or path.stat().st_size > 1_000_000):
            raise ValueError(f'Unsupported or oversized feature file: {name}')
        if path.exists():
            from .privacy import redact, source_has_credentials
            text = path.read_text()
            has_credentials = source_has_credentials(text) if path.suffix == '.py' else redact(text) != text
            if has_credentials:
                raise ValueError(f'Potential credentials found in candidate file: {name}')
    return paths


def validate_commit(root: Path, base: str, sha: str):
    if not SHA.fullmatch(base) or not SHA.fullmatch(sha):
        raise ValueError('Invalid release SHA')
    git(root, 'merge-base', '--is-ancestor', base, sha)
    names = listed(root, 'diff', '--name-only', '-z', base, sha)
    validate_paths(names)
    # Git mode 120000 is a symlink, 160000 a submodule. Only ordinary files ship.
    for record in git(root, 'ls-tree', '-r', sha).splitlines():
        mode, _, rest = record.partition(' ')
        if mode not in ('100644', '100755'):
            raise ValueError(f'Unsupported Git object in release: {rest}')
    return names
