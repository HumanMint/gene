#!/usr/bin/env python3
"""Stands in for /srv/gene/venv/bin/python on the mock host: runs the release script's own steps with the
installed source's code."""
import os
import sys

assert sys.argv[1:2] == ['-'], sys.argv
# The host's venv has no gene of its own, only the path of the installed source.
assert os.path.isdir(os.environ['PYTHONPATH']), 'no gene source at '+os.environ['PYTHONPATH']
os.execv(os.environ['GENE_PY'], [os.environ['GENE_PY'], *sys.argv[1:]])
