#!/usr/bin/env python3
"""Stands in for /srv/gene/venv/bin/python on the mock host: runs the release script's own steps with the
installed source's code."""
import os
import sys

assert sys.argv[1:2] == ['-'], sys.argv
os.execv(os.environ['GENE_PY'], [os.environ['GENE_PY'], *sys.argv[1:]])
