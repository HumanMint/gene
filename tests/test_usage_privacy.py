import json

import pytest

from gene.privacy import redact
from gene.usage import parse_usage


def test_codex_usage_counts_turn_deltas_and_cached_subset():
    lines = [json.dumps({'type': 'turn.completed', 'usage': {'input_tokens': 100,
             'cached_input_tokens': 80, 'output_tokens': 12, 'reasoning_output_tokens': 4}})] * 2
    result = parse_usage(lines)
    assert result.input_tokens == 200
    assert result.cached_input_tokens == 160
    assert result.output_tokens == 24
    assert result.reasoning_output_tokens == 8
    assert result.turns == 2


def test_partial_usage_remains_unknown():
    result = parse_usage(['not json', '{}', '{"type":"turn.failed"}',
                          '{"type":"turn.completed","usage":{"output_tokens":3}}'])
    assert result.input_tokens is None
    assert result.output_tokens == 3
    assert parse_usage([]).output_tokens is None


@pytest.mark.parametrize('secret', ['ghp_' + 'A' * 36, 'sk-' + 'x' * 32,
    'password=supersecret', 'Authorization: Bot mysecrettoken',
    '-----BEGIN PRIVATE KEY-----\nsecret\n-----END PRIVATE KEY-----'])
def test_redacts_common_secret_formats(secret):
    assert secret not in redact('please use ' + secret)
