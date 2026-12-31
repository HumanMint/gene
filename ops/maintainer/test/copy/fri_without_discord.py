"""The starter of the copy's Fri: the real controller on the real port and database, and a health file like Fri's.

It goes into the test version of Fri that the copy installs (world.py). Fri's chat, its model and Discord are left out:
the installer and the release script use only what is here."""

import asyncio
import os
import signal
import time
from pathlib import Path

from .private_files import private_json
from .state.embed import Controller


async def serve():
    stop, controller = asyncio.Event(), await Controller.start()
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stop.set)
    while not stop.is_set():
        private_json(Path(os.environ['FRI_DATA'])/'fri-health.json', {
            'at': time.time(), 'sha': os.environ['FRI_RELEASE_SHA'], 'guild_id': int(os.environ['GENE_GUILD_ID']),
            'guild_connected': True, 'presence': 'invisible', 'rejected_usage': 0,
            'agent_heartbeat': {'running': True, 'failed': False, 'stages': {}}})
        try:
            await asyncio.wait_for(stop.wait(), 5)
        except TimeoutError:
            pass
    await controller.stop()


def main():
    asyncio.run(serve())
