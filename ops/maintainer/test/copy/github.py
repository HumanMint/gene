"""GitHub on the copy: the few answers the installer and the release script read, and the test repository over HTTPS.

It listens on this machine only. The copy points the real names here, so no product code knows. Its answers about pull
requests and checks are in github.json, which cases.py writes."""

import json
import re
import ssl
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

HOME = Path(sys.argv[1])


def git(*args):
    return subprocess.run(['git', '-C', str(HOME/'gene.git'), *args], capture_output=True).returncode == 0


def answer(path, query):
    state = json.loads((HOME/'github.json').read_text())
    if found := re.fullmatch(r'/repos/HumanMint/gene/pulls/(\d+)', path):
        return state['pulls'].get(found[1])
    if path == '/repos/HumanMint/gene/actions/runs':
        return {'workflow_runs': [run for run in state['runs'] if run['head_sha'] == query['head_sha'][0]]}
    if found := re.fullmatch(r'/repos/HumanMint/gene/compare/([0-9a-f]{40})\.\.\.([0-9a-f]{40})', path):
        old, new = found.groups()
        ahead, behind = git('merge-base', '--is-ancestor', old, new), git('merge-base', '--is-ancestor', new, old)
        return {'status': 'identical' if ahead and behind else 'ahead' if ahead else 'behind' if behind else 'diverged'}


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'  # Every answer has a length: git refuses one that only ends with the connection.

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path.startswith('/HumanMint/gene.git/'):
            return self.repository(url)
        found = answer(url.path, parse_qs(url.query)) if self.headers['Host'] == 'api.github.com' else None
        body = json.dumps(found or {'message': 'Not Found'}).encode()
        self.send_response(200 if found else 404)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        self.repository(urlsplit(self.path))

    def repository(self, url):
        length = self.headers.get('Content-Length') or '0'
        result = subprocess.run(['git', 'http-backend'], input=self.rfile.read(int(length)), capture_output=True, env={
            'PATH': '/usr/bin:/bin', 'GIT_PROJECT_ROOT': str(HOME), 'GIT_HTTP_EXPORT_ALL': '1', 'REQUEST_METHOD': self.command,
            'PATH_INFO': url.path.removeprefix('/HumanMint'), 'QUERY_STRING': url.query, 'CONTENT_LENGTH': length,
            'CONTENT_TYPE': self.headers.get('Content-Type') or '', 'GIT_PROTOCOL': self.headers.get('Git-Protocol') or '',
            'HTTP_CONTENT_ENCODING': self.headers.get('Content-Encoding') or ''})
        head, _, body = result.stdout.partition(b'\r\n\r\n')
        headers = dict(line.split(': ', 1) for line in head.decode().splitlines())
        self.send_response(int(headers.pop('Status', '200').split()[0]))
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


server = ThreadingHTTPServer(('127.0.0.1', 443), Handler)
context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
context.load_cert_chain(HOME/'github.crt', HOME/'github.key')
server.socket = context.wrap_socket(server.socket, server_side=True)
server.serve_forever()
