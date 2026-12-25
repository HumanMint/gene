import datetime as dt
import itertools
import os
import subprocess
import sys
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

import discord
import pytest

from tests.controller import client, store  # noqa: F401 - fixtures; goes with Gene's own controller


def pytest_cmdline_main(config):
    """GENE_JOBS=n runs this run's tests in n processes side by side, each with its own share."""
    jobs = int(os.environ.get('GENE_JOBS') or 1)
    if jobs == 1:
        return None
    index, count = (int(part) for part in (os.environ.get('GENE_SHARD') or '0/1').split('/'))
    running = [subprocess.Popen(
        [sys.executable, '-m', 'pytest', *config.invocation_params.args],
        env={**os.environ, 'GENE_JOBS': '1', 'GENE_SHARD': f'{index + count * job}/{count * jobs}'}) for job in range(jobs)]
    codes = [process.wait() for process in running]
    failed = [code for code in codes if code not in (0, 5)]  # 5: a share without tests, as in a run of one small file.
    return failed[0] if failed else min(codes)


def pytest_collection_modifyitems(config, items):
    """GENE_SHARD=i/n keeps every n-th test function from the i-th, sorted because each process may collect in another
    order. A function's cases stay together: they share what the first one works out (the note bounds' answers)."""
    spec = os.environ.get('GENE_SHARD', '')
    if not spec:
        return
    try:
        index, count = (int(part) for part in spec.split('/'))
    except ValueError:
        index = count = 0
    if not 0 <= index < count:
        raise pytest.UsageError(f'GENE_SHARD must be i/n with 0 <= i < n, not {spec!r}')

    def function(item):
        return item.nodeid.split('[')[0]
    shard = set(sorted({function(item) for item in items})[index::count])
    config.hook.pytest_deselected(items=[item for item in items if function(item) not in shard])
    items[:] = [item for item in items if function(item) in shard]


gene_test_config = TemporaryDirectory(prefix='gene-test-config-')
os.environ['XDG_CONFIG_HOME'] = gene_test_config.name
# Tomorrow's window, not a fixed date: gene #65 allows one deployment per local day, counted from rows the store
# dates with the real clock. Real rows always fall on an earlier day than the window, so a test's own deployments
# never use up that day (a fixed date broke every test with two deployments once it arrived).
def inside_window():
    """Tomorrow's 04:05, worked out on every call, so a run that crosses midnight still dates its rows the day before."""
    zone = ZoneInfo('America/Los_Angeles')
    return dt.datetime.combine(dt.datetime.now(zone).date()+dt.timedelta(days=1), dt.time(4, 5), zone).timestamp()


@pytest.fixture(autouse=True)
def inside_maintenance_window(monkeypatch):
    """Deployments start only in the production window; tests not about the window run inside it."""
    monkeypatch.setattr('gene.maintenance.clock', inside_window)


# Distinct synthetic events made in the same millisecond get distinct IDs, as Discord's own sequence bits do: two
# sources sharing an ID are one message to Gene (its owner check refuses another member's press with it, #232).
SEQUENCE = itertools.count(1)


def control_body(**changes):
    event_id = str(discord.utils.time_snowflake(dt.datetime.now(dt.timezone.utc))+next(SEQUENCE) % (1 << 22))
    body = {'guild_id': '123', 'user_id': '20', 'channel_id': '1', 'conversation_id': 'public:1',
            'source': {'kind': 'discord_message', 'id': event_id, 'user_id': '20', 'display_name': 'Nova',
                       'channel_id': '1', 'guild_id': '123'},
            'request_text': 'fri play Sad Machine', 'target_channel_id': '1',
            'action': 'play', 'argument': 'Porter Robinson Sad Machine', 'revision': 0}
    return {**body, **changes}
