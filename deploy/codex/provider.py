"""One request per private systemd socket. Only the relay sees CC Switch credentials."""
from http.client import HTTPSConnection
from http.server import BaseHTTPRequestHandler
import hashlib
import json
from pathlib import Path
import re
import socket
import sqlite3
import sys
import tomllib
from urllib.parse import urlsplit

# Explicitly configured third-party endpoints only. No official account or login fallback.
HOSTS = {'api.xingchiapi.com', 'agentrouter.org'}


def profile(home):
    db = home / '.cc-switch/cc-switch.db'
    with sqlite3.connect(f'file:{db}?mode=ro', uri=True, timeout=2) as con:
        rows = con.execute("SELECT id,category,settings_config FROM providers WHERE app_type='codex' AND is_current=1").fetchall()
    if len(rows) != 1 or rows[0][1] == 'official':
        raise ValueError('no API profile')
    ident, _, raw = rows[0]
    saved = json.loads(raw)
    config = tomllib.loads(saved['config'])
    provider = config['model_providers'][config['model_provider']]
    url = urlsplit(provider['base_url'].rstrip('/'))
    if (url.scheme != 'https' or url.hostname not in HOSTS or url.port not in (None, 443)
            or url.username or url.password or url.query or url.fragment or provider.get('wire_api') != 'responses'):
        raise ValueError('unsupported API endpoint')
    key = saved['auth']['OPENAI_API_KEY']
    if not key or not isinstance(key, str) or not key.isascii() or any(c.isspace() for c in key):
        raise ValueError('missing API key')
    model = config.get('model')
    # CC Switch can persist the latest model to live TOML before updating its saved profile.
    live = home / '.codex/config.toml'
    if live.is_file():
        cfg = tomllib.loads(live.read_text())
        active = cfg.get('model_providers', {}).get(cfg.get('model_provider'), {})
        if (active.get('base_url','').rstrip('/') == url.geturl()
                and active.get('experimental_bearer_token', key) == key and cfg.get('model')):
            model = cfg['model']
    if not isinstance(model, str) or not re.fullmatch(r'[a-zA-Z0-9._/-]{1,96}', model):
        raise ValueError('bad model')
    tag = hashlib.sha256((ident + url.geturl() + model).encode()).hexdigest()[:20]
    return url, key, {'model':model, 'tag':tag}


class Request(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path != '/profile':
            return self.send_error(404)
        try:
            _, _, info = profile(Path.home())
        except Exception:
            return self.send_error(503)
        self.send_response(200)
        self.send_header('Content-Type','application/json')
        self.end_headers()
        self.wfile.write(json.dumps(info).encode())

    def do_POST(self):
        try:
            url, key, info = profile(Path.home())
            if self.path != '/' + info['tag'] + '/v1/responses':
                return self.send_error(409)
            size = int(self.headers.get('Content-Length', 0))
            if not 0 < size <= 8_000_000 or self.headers.get('Transfer-Encoding'):
                return self.send_error(400)
            data = self.rfile.read(size)
            if json.loads(data).get('model') != info['model']:
                return self.send_error(400)
            conn = HTTPSConnection(url.hostname, timeout=300)
            conn.request('POST', url.path+'/responses', body=data, headers={
                'Authorization':'Bearer '+key, 'Content-Type':'application/json',
                'Accept':'text/event-stream','User-Agent':'codex-cli'})
            response = conn.getresponse()
        except Exception as exc:
            print(type(exc).__name__, file=sys.stderr)
            return self.send_error(502)
        try:
            if response.status != 200:
                print('provider HTTP', response.status, file=sys.stderr)
                return self.send_error(429 if response.status == 429 else 502)
            self.send_response(200)
            self.send_header('Content-Type',response.getheader('Content-Type','text/event-stream'))
            self.end_headers()
            while chunk := response.read1(65536):
                self.wfile.write(chunk)
        finally:
            conn.close()


if __name__ == '__main__':
    with socket.socket(fileno=0) as client:
        client.settimeout(30)
        try:
            Request(client, ('localhost', 0), None)
        except (BrokenPipeError, OSError):
            pass
