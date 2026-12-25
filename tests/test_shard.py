from unittest.mock import Mock

import pytest

from tests import conftest


def test_shards_run_each_test_once_whatever_order_each_collects_in(monkeypatch):
    ran = []
    for index, order in enumerate(('a[1] a[2] b c d e f g', 'g f e d c b a[2] a[1]', 'd g a[2] c f b a[1] e')):
        monkeypatch.setenv('GENE_SHARD', f'{index}/3')
        items = [Mock(nodeid=name) for name in order.split()]
        conftest.pytest_collection_modifyitems(Mock(), items)
        ran += (kept := [item.nodeid for item in items])
        assert kept == sorted(kept, key=order.split().index)
        assert len({'a[1]', 'a[2]'} & set(kept)) != 1  # One function's cases stay together.
    assert sorted(ran) == ['a[1]', 'a[2]', 'b', 'c', 'd', 'e', 'f', 'g']


@pytest.mark.parametrize('body, code', [('pass', 0), ('assert False', 1)])
def test_a_run_over_several_processes_passes_only_when_each_does(monkeypatch, tmp_path, body, code):
    monkeypatch.setenv('GENE_JOBS', '2')
    path = tmp_path / 'test_one.py'
    path.write_text(f'def test_one():\n    {body}\n')
    args = ('-q', '-p', 'no:cacheprovider', str(path))
    assert conftest.pytest_cmdline_main(Mock(invocation_params=Mock(args=args))) == code
