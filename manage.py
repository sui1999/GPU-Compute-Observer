#!/usr/bin/env python3
"""Small standard-library CLI for GPU Compute Observer deployments."""
import argparse
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
RUNTIME = ROOT / 'runtime'
ENV_FILE = ROOT / 'observer' / '.env'
ID_PATTERN = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}')


def write_private(path, text, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as stream:
        stream.write(text)


def validate_nodes(data):
    nodes = data.get('servers') if isinstance(data, dict) else None
    if not isinstance(nodes, list) or not nodes:
        raise ValueError('Expected a nonempty servers array')
    seen = set()
    for item in nodes:
        if not isinstance(item, dict):
            raise ValueError('Every server must be an object')
        server_id = item.get('id', '')
        if not isinstance(server_id, str) or not ID_PATTERN.fullmatch(server_id) or server_id == 'all' or server_id in seen:
            raise ValueError('Server IDs must be unique safe identifiers; all is reserved')
        seen.add(server_id)
        if not isinstance(item.get('name'), str) or not item['name'].strip():
            raise ValueError('Every server needs a display name')
        count = item.get('gpu_count', 0)
        if type(count) is not int or count < 0:
            raise ValueError('gpu_count must be a nonnegative integer')
    return nodes


def validate_endpoint(base):
    url = urlsplit(base)
    if url.scheme not in {'http', 'https'} or not url.hostname or url.username or url.password:
        raise ValueError('Endpoint must be an http(s) URL without credentials')
    if url.query or url.fragment or url.path.rstrip('/'):
        raise ValueError('Use an origin URL, for example https://monitor.example.org')
    # Force port parsing now, before writing any files.
    url.port
    return base.rstrip('/') + '/api/v1/ingest'


def initialize(nodes_file, base, username, password, root=ROOT):
    if not re.fullmatch(r'[A-Za-z0-9._-]+', username):
        raise ValueError('Use a simple username without spaces or a colon')
    kinds = sum((any(c.islower() for c in password), any(c.isupper() for c in password),
                 any(c.isdigit() for c in password), any(not c.isalnum() and not c.isspace() for c in password)))
    if len(password) < 12 or kinds < 3:
        raise ValueError('Password needs at least 12 characters and three character classes')
    nodes = validate_nodes(json.loads(Path(nodes_file).read_text(encoding='utf-8')))
    endpoint = validate_endpoint(base)
    runtime = root / 'runtime'
    env_file = root / 'observer' / '.env'
    if runtime.exists() or env_file.exists():
        raise ValueError('Existing runtime/ or observer/.env found; refusing to replace credentials')
    directory_mode = 0o777 if os.name == 'nt' else 0o700
    runtime.mkdir(mode=directory_mode, parents=True)
    (runtime / 'agents').mkdir(mode=directory_mode)
    (runtime / 'postgres').mkdir(mode=directory_mode)
    hashes = {}
    for node in nodes:
        token = secrets.token_urlsafe(32)
        hashes[node['id']] = hashlib.sha256(token.encode()).hexdigest()
        config = dict(server_id=node['id'], endpoint=endpoint, token=token,
                      interval_seconds=5, network_login_enabled=False,
                      network_login_interval_seconds=30, idle_memory_threshold_mb=50,
                      disk_mount='/')
        write_private(runtime / 'agents' / (node['id'] + '.json'), json.dumps(config, indent=2) + '\n')
    write_private(runtime / 'agent_tokens.json', json.dumps(hashes, indent=2) + '\n', 0o644)
    write_private(runtime / 'servers.json', json.dumps({'servers': nodes}, ensure_ascii=False, indent=2) + '\n', 0o644)
    values = {
        'POSTGRES_PASSWORD': secrets.token_urlsafe(36),
        'VIEWER_USERNAME': username,
        'VIEWER_PASSWORD_SHA256': hashlib.sha256(password.encode()).hexdigest(),
        'MONITOR_BIND_ADDRESS': '127.0.0.1', 'MONITOR_PORT': '12780',
        'REPORT_TIMEZONE': 'UTC', 'IP_REPORT_URL': '',
    }
    write_private(env_file, ''.join(f'{key}={value}\n' for key, value in values.items()))
    return runtime


def compose(arguments):
    if not ENV_FILE.is_file():
        raise SystemExit('Run python3 manage.py init first')
    docker = shutil.which('docker')
    if not docker:
        raise SystemExit('Install Docker Engine and Compose v2 first')
    command = [docker, 'compose', '-p', 'gpu-compute-observer', '--env-file', str(ENV_FILE),
               '-f', str(ROOT / 'observer' / 'docker-compose.yml'), *arguments]
    if os.name != 'nt' and hasattr(os, 'geteuid') and os.geteuid() != 0:
        # Prefer a working rootless daemon/context; otherwise request only Docker sudo.
        usable = subprocess.run([docker, 'info'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
        if not usable:
            if not shutil.which('sudo'):
                raise SystemExit('Docker is inaccessible; ask an administrator to run the compose command')
            command = ['sudo', *command]
    return subprocess.call(command, cwd=ROOT)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    init = commands.add_parser('init', help='Generate local configuration; never overwrite existing secrets')
    init.add_argument('--nodes', type=Path, default=ROOT / 'examples' / 'servers.json')
    init.add_argument('--endpoint', help='Public origin reachable from agents; prompted if omitted')
    init.add_argument('--username', default='gpu-viewer')
    commands.add_parser('up', help='Build and start the center')
    commands.add_parser('stop', help='Stop containers without deleting data')
    commands.add_parser('status', help='Show containers')
    commands.add_parser('logs', help='Follow application logs')
    install = commands.add_parser('install-agent', help='Install locally as an ordinary Linux user')
    install.add_argument('--config', required=True, type=Path)
    install.add_argument('--directory', type=Path, default=Path.home() / 'gpu-observer')
    commands.add_parser('deploy', help='Deploy remotely; use deploy --help for options')
    # Preserve all deploy options for the dedicated SSH parser.
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw and raw[0] == 'deploy':
        return subprocess.call([sys.executable, str(ROOT / 'observer' / 'tools' / 'deploy_agents.py'), *raw[1:]])
    args = parser.parse_args(raw)
    if args.command == 'init':
        if hasattr(os, 'geteuid') and os.geteuid() == 0:
            raise SystemExit('Run init without sudo; only container operations may require Docker sudo')
        if RUNTIME.exists() or ENV_FILE.exists():
            raise SystemExit('Existing runtime/ or observer/.env found; no files changed')
        base = args.endpoint or input('Center origin reachable from agents (http[s]://host:port): ').strip()
        password = getpass.getpass('New dashboard password (12+ characters): ')
        if password != getpass.getpass('Confirm password: '):
            raise SystemExit('Passwords did not match; no files changed')
        try:
            initialize(args.nodes, base, args.username, password)
        except (ValueError, OSError) as exc:
            raise SystemExit(str(exc)) from exc
        print('Created local runtime/ and observer/.env. Never commit or share their contents.')
        print('Next: python3 manage.py up')
        return 0
    if args.command == 'install-agent':
        if sys.platform != 'linux':
            raise SystemExit('The agent installer requires Linux')
        config = args.config.resolve()
        if not config.is_file():
            raise SystemExit('Agent config does not exist')
        environment = os.environ.copy()
        environment['GPU_OBSERVER_HOME'] = str(args.directory.expanduser().resolve())
        return subprocess.call(['sh', str(ROOT / 'observer/agent/install_user_agent.sh'),
                                str(ROOT / 'observer/agent/gpu_observer_agent.py'), str(config)], env=environment)
    return compose({'up': ['up', '-d', '--build', '--force-recreate', 'app'], 'stop': ['stop'],
                    'status': ['ps'], 'logs': ['logs', '-f', '--tail=100', 'app']}[args.command])


if __name__ == '__main__':
    raise SystemExit(main())
