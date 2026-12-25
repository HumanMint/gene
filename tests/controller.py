"""Fixtures and helpers for tests of Gene's own controller. They go when it does; nothing else may use them."""
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from gene.api import create_app
from gene.config import Settings
from gene.reviews import request_reference
from gene.store import Store


def ready_store(path):
    """A controller database that can take jobs: a live release, a chosen model, development unpaused."""
    result = Store(path)
    result.bootstrap('a' * 40)
    result.update_models([{'id': 'gpt-6-astra', 'name': 'GPT-6 Astra',
                           'efforts': ['medium', 'high'], 'default_effort': 'medium'}])
    result.select_model('gpt-6-astra', 'medium', 'owner')
    result.set_paused(False, 'owner')
    return result


@pytest.fixture
def store(tmp_path):
    return ready_store(tmp_path / 'gene.sqlite3')


@pytest.fixture
def client(tmp_path):
    settings = Settings(Path(tmp_path / 'api.sqlite3'), 'guild', 'owner',
                        'runtime-' + 'x' * 32, 'worker-' + 'x' * 32, 'deploy-' + 'x' * 32,
                        workshop_channel_id='workshop', fri_token='fri-' + 'x' * 32)
    return TestClient(create_app(settings))


def request(store, user='member', source='message-1'):
    job = store.request('guild', user, source, 'https://discord.com/channels/1/2/3',
                        'Add a useful feature for our server')
    if job['state'] == 'awaiting_owner':
        store.review_decision(job['id'], 'intake', request_reference(job), 'approve', 'owner')
    return store.get(job['id'])


def proposed(store, sha='b' * 40, source='message-1'):
    request(store, source=source)
    job = store.claim()
    store.finish_build(job['id'], job['lease'], {
        'sha': sha, 'base_sha': job['base_sha'], 'branch': 'codex/test',
        'tests_passed': True, 'summary': 'A tested change'})
    return store.get(job['id'])
