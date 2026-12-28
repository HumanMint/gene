from __future__ import annotations

import os
import time

import httpx

PATIENCE = 600  # Seconds to keep trying while Fri restarts.


class ControllerClient:
    def __init__(self, role: str):
        self.client = httpx.Client(
            base_url=os.getenv('GENE_CONTROLLER_URL', 'http://127.0.0.1:8787'),
            headers={'Authorization': 'Bearer ' + os.environ[f'GENE_{role.upper()}_TOKEN']},
            timeout=30,
        )

    def post(self, path, data=None, *, patience=0):
        """patience: keep trying this long while Fri doesn't answer or answers with a fault of its own (5xx). Never
        for a claim: its answer may be what was lost."""
        until = time.monotonic() + patience
        while True:
            try:
                response = self.client.post(path, json=data or {})
                if response.status_code < 500 or time.monotonic() >= until:
                    break
            except httpx.TransportError:
                if time.monotonic() >= until:
                    raise
            time.sleep(5)
        response.raise_for_status()
        return response.json()
