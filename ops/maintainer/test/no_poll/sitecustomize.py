"""Loaded by Python itself for MOCK_FRI_NO_POLL: a Fri whose outside listener lacks the route Red polls."""
from fri.state import serve

serve.Allowlist.__init__.__defaults__ = (tuple(p for p in serve.RED_ROUTES if p != '/runtime/controls/poll'),)
