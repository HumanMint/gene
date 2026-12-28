"""Trusted boundaries for the owner's standing authorization of existing-feature repairs."""

import ast
import hashlib
import re
import subprocess

from .policy import NoFeatureChanges, git, is_code, validate_checkout, validate_commit
from .reviews import request_reference

POLICY = 'existing-features-v1'
ACTOR = 'policy:' + POLICY
REVIEW_MODEL, REVIEW_EFFORT = 'claude-opus-5-6', 'high'
REVIEWERS = {(REVIEW_MODEL, REVIEW_EFFORT)}
PROTECTED = {'__init__', 'cog_check', 'interaction_check', 'authorized', 'eligible', 'api',
             'actor', 'health', 'before_health', 'red_delete_data_for_user', 'forgetme',
             'music_command', 'cog_load', 'cog_unload', 'is_private', 'key',
             # runtime_controls.py: who may run which command, and what of its answer counts as confirmed.
             'execute', 'run', 'catalog', 'ControlContext', 'CapturedMessage',
             # runtime_audio.py: addresses, the service token and what counts as prepared.
             'youtube_id', 'prepare', 'install_audio_preparation'}
ENVIRONMENT = re.compile(r'\b(?:environb?|getenvb?)\b|/proc/')


def regression_path(job_id):
    if not re.fullmatch(r'[a-f0-9]{12}', job_id):
        raise ValueError('Invalid repair identifier')
    return f'tests/features/test_repair_{job_id}.py'


def digest(data):
    return hashlib.sha256(data).hexdigest()


def authorized(job, record, proposal):
    """Only the trusted worker's complete, commit-bound evidence can use this policy."""
    evidence = proposal.get('repair_verification') or {}
    if not isinstance(evidence, dict):
        return False
    return bool(record and record['policy'] == POLICY and
        record['request_ref'] == request_reference(job) and
        record['base_sha'] == proposal.get('base_sha') and
        evidence.get('policy') == POLICY and evidence.get('sha') == proposal.get('sha') and
        evidence.get('base_sha') == record['base_sha'] and
        evidence.get('request_ref') == record['request_ref'] and
        evidence.get('regression_path') == regression_path(job['id']) and
        isinstance(evidence.get('regression_hash'), str) and
        re.fullmatch(r'[a-f0-9]{64}', evidence['regression_hash']) and
        all(evidence.get(k) is True for k in ('baseline_passed', 'base_failed', 'candidate_passed')) and
        all(isinstance(evidence.get(k), dict) and evidence[k].get('decision') == 'allow' and
            all(isinstance(evidence[k].get(field), str) for field in ('model', 'effort')) and
            (evidence[k].get('model'), evidence[k].get('effort')) in REVIEWERS and
            isinstance(evidence[k].get('reason'), str) and 10 <= len(evidence[k]['reason']) <= 2000
            for k in ('verification', 'review')))


def surface(source):
    """Freeze imports, globals, signatures, decorators, classes and authorization helpers.

    This is an additional conservative scope check, not a Python security sandbox.
    An independent reviewer still assesses the changed function bodies.
    """
    tree = ast.parse(source)
    calls = {ast.dump(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
    imports = [ast.dump(n) for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))]
    definitions = [(type(n), n.name, ast.dump(n.args), n.returns and ast.dump(n.returns), [ast.dump(d) for d in n.decorator_list])
                   for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    protected = [ast.dump(n) for n in ast.walk(tree)
                 if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.name in PROTECTED]
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name not in PROTECTED:
            node.body = [ast.Pass()]
    return (ast.dump(tree), imports, definitions, protected), calls


def environment_reads(source):
    """Each lookup in the process environment, as written. A candidate may not add or change one."""
    found = set()

    def visit(node, lookup):  # lookup: the whole call or index this name starts, such as os.getenv('A', 'b').
        words = [getattr(node, field, None) for field in ('id', 'attr', 'name', 'module', 'value')]
        if any(isinstance(word, str) and ENVIRONMENT.search(word) for word in words):
            found.add(ast.dump(lookup))
        for child in ast.iter_child_nodes(node):
            starts = (isinstance(node, (ast.Attribute, ast.Subscript)) and child is node.value or
                      isinstance(node, ast.Call) and child is node.func)
            visit(child, lookup if starts else child)
    tree = ast.parse(source)
    visit(tree, tree)
    return found


def original(root, base, name):
    """Bytes, like the candidate: Python follows a file's own coding line, and text would hide what that makes of it."""
    try:
        return git(root, 'show', f'{base}:{name}', raw=True)
    except subprocess.CalledProcessError:
        return None  # A new file.


def validate_repair_commit(root, base, sha, test_path, test_hash):
    paths = validate_commit(root, base, sha)
    return validate_sources(root, base, paths, lambda name: git(root, 'show', f'{sha}:{name}', raw=True),
                            test_path, test_hash)


def validate_repair_checkout(root, base, test_path, test_hash):
    paths = validate_checkout(root)
    return validate_sources(root, base, paths, lambda name: (root/name).read_bytes(), test_path, test_hash)


def validate_feature_checkout(root, base):
    """An approved feature is free inside cogs/. In a listed runtime file it may only change existing, unprotected
    functions, and it reads no new environment value anywhere."""
    paths = validate_checkout(root)
    for name in paths:
        if not name.endswith('.py'):
            continue
        before, path = original(root, base, name), root/name
        after = path.read_bytes() if path.is_file() else b''
        if not environment_reads(after) <= environment_reads(before or b''):
            raise ValueError('The change reads another environment value: '+name)
        if is_code(name) and not name.startswith('cogs/') and (
                before is None or surface(before)[0] != surface(after)[0]):
            raise ValueError('The change goes past the bodies of existing, unprotected functions: '+name)
    return paths


def validate_sources(root, base, paths, read, test_path, test_hash):
    if test_path not in paths or len(paths) > 6:
        raise ValueError('A small repair and its frozen regression test are required')
    changed_code = False
    for name in paths:
        if name == test_path:
            if digest(read(name)) != test_hash:
                raise ValueError('The verified regression test changed')
            continue
        before = original(root, base, name)
        if not is_code(name) or not name.endswith('.py') or name.endswith('/__init__.py') or before is None:
            raise ValueError('Automatic repairs only modify existing Python functions and their one new regression test')
        try:
            after = read(name)
        except (OSError, subprocess.CalledProcessError):
            raise ValueError('Automatic repairs cannot delete a file: '+name) from None
        old_surface, old_calls = surface(before)
        new_surface, new_calls = surface(after)
        if (old_surface != new_surface or not new_calls <= old_calls or
                not environment_reads(after) <= environment_reads(before)):
            raise ValueError('Repair changes protected structure, permissions or capabilities; owner review required')
        if len(before) > 100000 or len(after) > 100000:
            raise ValueError('Repair file is too large for automatic review')
        changed_code = True
    if not changed_code:
        raise NoFeatureChanges('No existing feature was repaired')
    return paths
