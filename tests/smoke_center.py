"""Exercise the real running center in CI. No real GPU is required."""
import base64
from datetime import datetime, timezone
import json
from pathlib import Path
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
BASE = 'http://127.0.0.1:12780'


def request(path, expected, data=None, authorization=None):
    headers = {}
    if authorization:
        headers['Authorization'] = authorization
    if data is not None:
        headers['Content-Type'] = 'application/json'
    req = Request(BASE + path, data=json.dumps(data).encode() if data is not None else None, headers=headers)
    try:
        response = urlopen(req, timeout=10)
    except HTTPError as exc:
        response = exc
    with response:
        assert response.code == expected, (path, response.code, expected)
        raw = response.read()
        return json.loads(raw) if 'application/json' in response.headers.get('Content-Type', '') else None


for _ in range(90):
    try:
        request('/healthz', 200)
        break
    except (AssertionError, URLError):
        time.sleep(2)
else:
    raise SystemExit('Center did not become healthy')

config = json.loads((ROOT / 'runtime/agents/node-1.json').read_text())
payload = dict(server_id='node-1', hostname='synthetic-node', agent_version='smoke',
               observed_at=datetime.now(timezone.utc).isoformat(), gpus=[])
request('/api/v1/dashboard', 401)
request('/api/v1/ingest', 401, payload)
request('/api/v1/ingest', 403, payload, 'Bearer invalid-test-token')
request('/api/v1/ingest', 202, payload, 'Bearer ' + config['token'])
auth = 'Basic ' + base64.b64encode(b'gpu-viewer:CI-Only-Test-Password-123!').decode()
dashboard = request('/api/v1/dashboard', 200, authorization=auth)
node = next(server for server in dashboard['servers'] if server['id'] == 'node-1')
assert node['online'] is True
print('Real database health, authentication, ingestion and dashboard passed')
