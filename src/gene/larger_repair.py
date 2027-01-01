"""The wider rule for a repair that only the owner may put live. It checks scope and is no sandbox."""

import ast
import builtins
import copy
import difflib
import re
from collections import Counter

from .policy import git, validate_checkout, validate_commit
from .repair_policy import PROTECTED, environment_reads, original, validate_sources

# This repository's own part of the rule. The places are policy.CODE.
OPEN_END = ('src/gene/runtime_controls.py', 'ControlRunner', 'execute', '/start')  # Open after the line that posts this.
RUN = ast.dump(ast.parse('await self.bot.invoke(ctx)').body[0])  # The line in that end which runs the command.
MODULES = set('asyncio collections contextlib contextvars datetime functools itertools json math '
              're time typing .runtime_audio .runtime_controls'.split())
HOOKS = ('on_', 'cog_', 'bot_', '__')  # The framework and Python call these by name.
# Running commands and their checks; registering; Python's internals; files and processes; connections and secrets.
SENSITIVE = re.compile(r'''(?xs)(re)?invoke | can_run | call_\w+_hooks | process_commands | get_context | callback | COMMANDS
    | (get|all|walk)_commands? | permissions_for | (hybrid_)?command | Command | (hybrid_g|G)roup | listener | register_\w+
    | (add|remove|load)_(command|cog|listener|check|extension) | \w*(before|after)_invoke\w* | \* | type | property | eval | exec
    | [gs]etattr | delattr | globals | vars | locals | __(?!name__)\w+__ | open | _*(os|sys) | system
    | (create_)?subprocess\w* | update_wrapper | wraps | total_ordering | (make_)?dataclass\w* | enum | _reconstruct
    | Path | File | httpx? | aiohttp | AsyncClient | \w+_(connection|server) | token | Config | .*://.*''')


def words(node, *, bound=False):
    """The names and strings in a node itself, or only the names it gives a meaning."""
    only_read = bound and isinstance(getattr(node, 'ctx', node), (ast.Load, ast.Constant, ast.keyword, ast.ImportFrom))
    return [word for _, value in ast.iter_fields(node) for word in (value if isinstance(value, list) else [value])
            if isinstance(word, str) and not only_read]


def entries(body, path, place=()):
    """The statements of a module, its classes and the open end: where each stands, itself without inner ones, what stays."""
    for node in body:
        fixed, inside = copy.copy(node), []
        if hasattr(node, 'decorator_list'):  # A function or a class.
            at = [n for n, step in enumerate(node.body, 1) for part in ast.walk(step) if OPEN_END[3] in words(part)]
            if (path, *place, node.name) == OPEN_END[:3] and len(at) == 1 and isinstance(node.body[at[0]-1], ast.Expr):
                fixed.body, inside = node.body[:at[0]], node.body[at[0]:]
            elif node.name not in PROTECTED:
                fixed.body, inside = [], node.body if isinstance(node, ast.ClassDef) else []
                fixed.args = node.args if node.decorator_list and not isinstance(node, ast.ClassDef) else None
        yield place, fixed if inside else node, fixed
        yield from entries(inside, path, (*place, getattr(node, 'name', None)))


def reach(rows, text, watched):
    """How often the code does what a repair may not do more often than before."""
    found = Counter((read,) for read in environment_reads(text))
    for place, row, _ in rows:
        for node in ast.walk(row):
            kind, scope = type(node).__name__, (*place, getattr(row, 'name', None))
            found.update((kind, word) for word in words(node) if SENSITIVE.fullmatch(word))
            found.update((scope, kind, name) for name in words(node, bound=True) if name in watched or name.startswith(HOOKS))
            if isinstance(getattr(node, 'ctx', None), ast.Load):  # Counted down: to drop such a use is growth.
                found.subtract((scope, 'use of', word) for word in words(node) if word in PROTECTED)
            elif kind == 'Call' and isinstance(node.func, ast.Name) and node.func.id == 'getattr':
                plain = [words(part) for part in node.args[:2] if not isinstance(part, ast.Starred)]
                found['Name', 'getattr'] -= len(plain) == 2 and plain[1] != [] and isinstance(node.args[1], ast.Constant)
            elif kind in ('Import', 'ImportFrom'):
                source = '.'*getattr(node, 'level', 0)+(getattr(node, 'module', '') or '')
                names = {(source or name.name, name.name) for name in node.names if (source or name.name) not in MODULES}
                found.update(names-found.keys())
            elif kind in ('Attribute', 'Global', 'Nonlocal', 'NamedExpr', 'ClassDef') or getattr(node, 'decorator_list', None):
                found[kind, 'new value on '+ast.unparse(node.value) if kind == 'Attribute' else 'new'] += 1  # Or a `del` of it.
    return found


def compare(path, before, after):
    """Refuse a file unless everything it had is still there, in order, and everything new only stands beside it."""
    old, new = (list(entries(ast.parse(text).body, path)) for text in (before, after))
    rest, end, ran = [(place, ast.dump(fixed)) for place, _, fixed in old], OPEN_END[1:3], False
    tail = [text for place, text in rest if place == end]
    known = {word for _, row, _ in old for node in ast.walk(row) for word in words(node)}
    used = {word for place, row, _ in old if (*place, getattr(row, 'name', None))[:2] == end
            for node in ast.walk(row) for word in words(node)}
    watched = PROTECTED | {getattr(row, 'name', None) for place, row, _ in old if not place}
    wrong = [key[-1] for key in reach(new, after, watched)-reach(old, before, watched)]
    for place, row, fixed in new:
        if rest and rest[0] == (place, ast.dump(fixed)):
            ran |= rest.pop(0) == (end, RUN)
            continue
        parts = list(ast.walk(fixed))
        names = {name for part in parts for name in words(part, bound=True)}
        if place == end and not ran:  # Before the command runs, only a context variable new to `execute` is reset.
            fits = (reset := re.fullmatch(r'([A-Z_]+)\.set\(None\)', ast.unparse(row))) and reset[1] not in used
        elif place == end:
            fits = not any(isinstance(part, (ast.Attribute, ast.Subscript)) and not isinstance(part.ctx, ast.Load) or
                           isinstance(part, (ast.Yield, ast.YieldFrom)) or hasattr(part, 'decorator_list') or
                           ast.dump(part) in tail for part in parts)
        elif hasattr(fixed, 'decorator_list'):  # A method with a leading underscore may be one the framework calls.
            fits = not (fixed.decorator_list or isinstance(fixed, ast.ClassDef) or place and fixed.name.startswith('_'))
        else:  # A call or a lookup here could name an object whose `set` runs anything.
            made = {ast.unparse(getattr(part, 'func', part)) for part in parts if isinstance(part, (ast.Call, ast.Subscript))}
            fits = not (place or made-{'contextvars.ContextVar'} or 'contextvars' in names and ast.unparse(fixed) != 'import contextvars') and (
                isinstance(fixed, (ast.Import, ast.ImportFrom, ast.Assign)) and {*map(type, getattr(fixed, 'targets', []))} <= {ast.Name})
        if not fits or any(name in known or hasattr(builtins, name) or name.startswith(HOOKS) for name in names):
            wrong.append(ast.unparse(row)[:200])
        known |= names
    if wrong or rest:
        raise ValueError(f'{path}: only a maintainer may change, add or drop this: {wrong or rest[0]}')


def validate_larger_repair(root, base, sha, test_path, test_hash):
    """Hold the exact commit, or the checkout without one, to the wider rule."""
    lines = []

    def read(path):  # Today's rule then sees the old code unchanged: it checks the files and the frozen test.
        after = git(root, 'show', f'{sha}:{path}', raw=True) if sha else (root/path).read_bytes()
        if path == test_path:
            return after
        before = original(root, base, path)
        compared = difflib.unified_diff(*(text.decode('latin-1').splitlines() for text in (before, after)), n=0)
        lines.extend(line for line in list(compared)[2:] if line[0] in '+-')
        if len(after) > 100000 or len(lines) > 150:
            raise ValueError('A larger repair changes at most 150 lines, in files of up to 100000 bytes')
        compare(path, before, after)
        return before
    paths = validate_commit(root, base, sha) if sha else validate_checkout(root)
    return validate_sources(root, base, paths, read, test_path, test_hash)
