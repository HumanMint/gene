"""The wider rule for a repair that only the owner may put live. It checks scope and is no sandbox."""

import ast
import difflib
import re
from collections import Counter

from .policy import git, validate_checkout, validate_commit
from .repair_policy import PROTECTED, environment_reads, original, validate_sources

# This repository's own part of the rule. The places are policy.CODE.
OPEN_END = ('src/gene/runtime_controls.py', 'ControlRunner', 'execute', '/start')  # Open after the line that posts this.
MODULES = set('asyncio collections contextlib contextvars copy dataclasses datetime enum functools itertools json math '
              're time typing .runtime_audio .runtime_controls'.split())
HOOKS = ('on_', 'cog_', 'bot_')  # The framework calls these by name.
# Running commands and their checks; registering; Python's internals; files and processes; connections and secrets.
SENSITIVE = re.compile(r'''(?xs)(re)?invoke | can_run | call_\w+_hooks | process_commands | get_context | callback | COMMANDS
    | (get|all|walk)_commands? | arguments | has_text | completion | permissions_for | (hybrid_)?command | Command | (hybrid_g|G)roup
    | listener | (add|remove|load)_(command|cog|listener|check|extension) | \w*(before|after)_invoke\w* | register_\w+ | \*
    | eval | exec | [gs]etattr | delattr | globals | vars | locals | __(?!name__)\w+__ | open | os | sys | system
    | (create_)?subprocess\w* | Path | File | httpx? | aiohttp | AsyncClient | \w+_(connection|server) | token | Config | .*://.*''')


def words(node, *, bound=False):
    """The names and strings a node holds itself, or only the names it gives a meaning."""
    only_read = bound and isinstance(getattr(node, 'ctx', node), (ast.Load, ast.Constant, ast.keyword, ast.ImportFrom))
    return [word for _, value in ast.iter_fields(node) for word in (value if isinstance(value, list) else [value])
            if isinstance(word, str) and not only_read]


def shape(path, text):
    """What must stay as it is, what may not grow, and the open end of `execute` with every word of that function."""
    fixed, capped, end, taken = [], Counter((read,) for read in environment_reads(text)), [], set()

    def visit(node, scope, blocks):
        inside, kind = list(ast.iter_child_nodes(node)), type(node).__name__
        capped.update((kind, word) for word in words(node) if SENSITIVE.fullmatch(word))
        capped.update((scope, name) for name in words(node, bound=True) if name in PROTECTED or name.startswith(HOOKS))
        if isinstance(getattr(node, 'ctx', None), ast.Load):  # Counted down: to drop such a use is growth.
            capped.subtract((scope, 'use of', word) for word in words(node) if word in PROTECTED)
        elif kind == 'Call' and len(node.args) > 1 and isinstance(node.args[1], ast.Constant):
            capped[type(node.func).__name__, 'getattr'] -= 'getattr' in words(node.func)  # With a literal name.
        elif kind in ('Import', 'ImportFrom'):
            source = '.'*getattr(node, 'level', 0)+(getattr(node, 'module', '') or '')
            names = {(source or name.name, name.name) for name in node.names if (source or name.name) not in MODULES}
            capped.update(names-capped.keys())
        elif hasattr(node, 'decorator_list'):  # A function or a class.
            at = [n for n, step in enumerate(node.body, 1) for part in ast.walk(step) if OPEN_END[3] in words(part)]
            if (path, *scope, node.name) == OPEN_END[:3] and len(at) == 1 and isinstance(node.body[at[0]-1], ast.Expr):
                taken.update(word for part in ast.walk(node) for word in words(part))
                end[:], node.body = node.body[at[0]:], node.body[:at[0]]
            if kind == 'ClassDef' or node.name in PROTECTED or node.decorator_list:
                node.body = node.body if node.name in PROTECTED else []  # Otherwise only its head is fixed.
                fixed.append((scope, blocks, ast.dump(node)))
            scope = (*scope, node.name)
        for child in inside:
            visit(child, scope, (*blocks, kind))
    visit(ast.parse(text), (), ())
    return fixed, capped, end, taken


def validate_larger_repair(root, base, sha, test_path, test_hash):
    """Hold the exact commit, or the checkout without one, to the wider rule."""
    lines = []

    def read(path):  # Today's rule then sees the old code unchanged: it checks the files and the frozen test.
        after = git(root, 'show', f'{sha}:{path}', raw=True) if sha else (root/path).read_bytes()
        if path == test_path or len(after) > 100000:
            return after
        before = original(root, base, path)
        (fixed, capped, end, taken), (now_fixed, now_capped, now_end, _) = shape(path, before), shape(path, after)
        rest = [ast.dump(step) for step in end]
        added = [part for step in now_end if not (rest and ast.dump(step) == rest[0] and rest.pop(0))
                 for part in ast.walk(step)]
        more = [key[-1] for key in now_capped-capped]
        compared = difflib.unified_diff(*(text.decode('latin-1').splitlines() for text in (before, after)), n=0)
        lines.extend(line for line in list(compared)[2:] if line[0] in '+-')
        if len(lines) > 150 or fixed != now_fixed or more or rest or any(
                hasattr(part, 'decorator_list') or taken.intersection(words(part, bound=True)) or
                isinstance(part, (ast.Attribute, ast.Subscript)) and not isinstance(part.ctx, ast.Load) for part in added):
            raise ValueError(f'{path}: over 150 lines, a changed class, decorator, signature or protected function, or new or lost: {more}')
        return before
    paths = validate_commit(root, base, sha) if sha else validate_checkout(root)
    return validate_sources(root, base, paths, read, test_path, test_hash)
