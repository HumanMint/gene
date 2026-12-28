"""Independent runtime contract."""

import json

from gene.fri_protocol import PROTOCOL, contract
from gene.fri_release import FriRelease
from tests.test_api import headers


def test_contract_requires_fri_identity_and_unknown_version_blocks_before_work(client):
    assert client.get('/fri/contract').status_code == 401
    for identity in ('runtime', 'worker', 'deploy'):
        assert client.get('/fri/contract', headers=headers(identity)).status_code == 401
    assert client.get('/fri/contract', headers=headers('fri')).json() == contract()
    assert client.get('/agent/state', headers={**headers('fri'), 'X-Fri-Contract': 'gene-fri/99'}).status_code == 409
    assert client.get('/agent/state', headers={**headers('fri'), 'X-Fri-Contract': PROTOCOL}).status_code == 200
    assert client.get('/agent/state', headers=headers('fri')).status_code == 200  # Existing companion rollback.


def test_an_older_release_script_still_finds_every_fri_helper_it_calls(tmp_path):
    """The script that installs this Gene can be the one from the release before (8d3e4d4), and so can its rollback's."""
    (tmp_path/'install.json').write_text(json.dumps(dict.fromkeys(('env_file', 'data_dir', 'auth_dir'), str(tmp_path))
        | {'network': 'gene', 'controller_url': 'http://controller:8787', 'legacy_container': ''}))
    release = FriRelease(tmp_path, tmp_path)
    release.w5_load(str(tmp_path/'staging/batch'))
    for name in ('embedded_input', 'containers', 'w5_isolated', 'w5_url', 'run', 'environment', 'write', 'sync'):
        assert callable(getattr(release, name))
    assert release.NAMES == ('gene-controller-1', 'gene-red-1', 'fri-runtime-1')
    assert (release.NEW_URL, release.env, release.record) == (
        'http://embedded-controller:8787', tmp_path/'release.env', tmp_path/'release.json')
