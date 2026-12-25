from unittest.mock import Mock

import pytest

from tests import conftest


def test_shards_run_each_test_once_whatever_order_each_collects_in(monkeypatch):
    ran = []
    for index, order in enumerate(('abcdefg', 'gfedcba', 'dgacfbe')):
        monkeypatch.setenv('GENE_SHARD', f'{index}/3')
        items = [Mock(nodeid=name) for name in order]
        conftest.pytest_collection_modifyitems(Mock(), items)
        ran += (kept := [item.nodeid for item in items])
        assert kept == sorted(kept, key=order.index)
    assert sorted(ran) == list('abcdefg')
    with pytest.raises(pytest.UsageError, match='a repeats'):
        conftest.pytest_collection_modifyitems(Mock(), [Mock(nodeid='a'), Mock(nodeid='a')])
