#!/usr/bin/env python3
"""Deploy an agent over verified SSH as a non-privileged user."""
import argparse
import base64
import errno
import getpass
import hashlib
import os
import re
import secrets
import shlex
import stat
import sys
from pathlib import Path
from ip_report import fetch_ip_report, is_stale
try:
    import paramiko
except ImportError:
    raise SystemExit("Install deployment dependencies: python3 -m pip install -r observer/tools/requirements.txt")

OBSERVER_DIR = Path(__file__).resolve().parents[1]
PROJECT_DIR = OBSERVER_DIR.parent
class ConfirmNewHostKey(paramiko.MissingHostKeyPolicy):
    """Prompt once for an unknown SSH key, then pin it in a private file."""

    def __init__(self, known_hosts_path: Path):
        self.known_hosts_path = known_hosts_path

    def missing_host_key(self, client, hostname, key):
        fingerprint = base64.b64encode(
            hashlib.sha256(key.asbytes()).digest()
        ).decode("ascii").rstrip("=")
        print(f"\nFirst SSH connection to {hostname}.")
        print(f"Server key: {key.get_name()} SHA256:{fingerprint}")
        answer = input(
            "Verify this fingerprint with the server administrator, then type yes: "
        ).strip().lower()
        if answer != "yes":
            raise paramiko.SSHException("new SSH host key was not trusted")

        self.known_hosts_path.parent.mkdir(parents=True, exist_ok=True)
        self.known_hosts_path.touch(mode=0o600, exist_ok=True)
        client.get_host_keys().add(hostname, key.get_name(), key)
        client.save_host_keys(str(self.known_hosts_path))
        self.known_hosts_path.chmod(0o600)


def require_normal_local_user():
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        raise SystemExit("Do not run this deployment helper with sudo or as root.")


def require_private_file(path: Path, label: str):
    if path.is_symlink():
        raise SystemExit(f"{label} must not be a symbolic link: {path}")
    if not path.is_file():
        raise SystemExit(f"{label} does not exist: {path}")
    if hasattr(os, "getuid"):
        metadata = path.stat()
        if metadata.st_uid != os.getuid():
            raise SystemExit(f"{label} must be owned by the current user: {path}")
        if stat.S_IMODE(metadata.st_mode) & 0o077:
            raise SystemExit(f"{label} must have mode 600: {path}")


def remote_command(client, command: str, timeout: int = 60):
    _stdin, stdout, stderr = client.exec_command(command, timeout=timeout)
    stdout.channel.settimeout(timeout)
    output = stdout.read().decode("utf-8", errors="replace")
    error = stderr.read().decode("utf-8", errors="replace")
    return stdout.channel.recv_exit_status(), output, error


def verify_remote_account(
    client,
    username: str,
    expected_hostname: str,
    expected_login_home: str | None,
    install_parent: str,
):
    code, output, error = remote_command(client, "hostname", timeout=15)
    actual_hostname = output.strip()
    if code or actual_hostname != expected_hostname:
        raise RuntimeError(
            f"remote hostname is {actual_hostname or '<unknown>'}, "
            f"expected {expected_hostname}"
        )
    command = "id -u; id -un; printf '%s\\n' \"$HOME\"; id -nG"
    code, output, error = remote_command(client, command, timeout=15)
    if code:
        raise RuntimeError((error or output).strip() or "cannot inspect remote account")
    lines = output.splitlines()
    if len(lines) < 4 or lines[0].strip() == "0" or lines[1].strip() != username:
        raise RuntimeError("SSH session is not the configured non-root account")
    if expected_login_home and lines[2].strip() != expected_login_home:
        raise RuntimeError(
            f"remote login HOME is {lines[2].strip() or '<empty>'}, "
            f"expected {expected_login_home}"
        )
    privileged_groups = {
        "sudo", "wheel", "admin", "docker", "lxd", "lxc"
    }.intersection(lines[3].split())
    if privileged_groups:
        raise RuntimeError(
            "remote account belongs to privileged group(s): "
            + ", ".join(sorted(privileged_groups))
        )

    quoted_parent = shlex.quote(install_parent)
    code, output, error = remote_command(
        client, f"test -d {quoted_parent}", timeout=15
    )
    if code:
        raise RuntimeError(
            (error or output).strip()
            or f"remote install directory does not exist: {install_parent}"
        )

    code, output, error = remote_command(
        client, f"test -w {quoted_parent} && test -x {quoted_parent}", timeout=15
    )
    if code:
        raise RuntimeError(
            (error or output).strip()
            or f"remote install directory is not writable by {username}: {install_parent}"
        )

    required_commands = (
        "python3", "flock", "crontab", "install", "mktemp",
        "grep", "pgrep", "nohup", "sleep",
    )
    missing_commands = []
    for command_name in required_commands:
        code, _output, _error = remote_command(
            client,
            f"command -v {shlex.quote(command_name)} >/dev/null 2>&1",
            timeout=15,
        )
        if code:
            missing_commands.append(command_name)
    if missing_commands:
        raise RuntimeError(
            "required command(s) missing on remote server: "
            + ", ".join(missing_commands)
        )
    return int(lines[0].strip())


def verify_remote_parent(sftp, path: str, expected_uid: int):
    metadata = sftp.lstat(path)
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
        raise RuntimeError(f"remote install parent must be a real directory: {path}")
    if metadata.st_uid != expected_uid:
        raise RuntimeError(f"remote install parent is not owned by the SSH user: {path}")
    if stat.S_IMODE(metadata.st_mode) & 0o022:
        raise RuntimeError(
            f"remote install parent must not be group/world writable: {path}"
        )


def ensure_remote_directory(sftp, path: str, mode: int):
    try:
        metadata = sftp.lstat(path)
        if stat.S_ISLNK(metadata.st_mode):
            raise RuntimeError(f"refusing symbolic-link directory: {path}")
        if not stat.S_ISDIR(metadata.st_mode):
            raise RuntimeError(f"remote path is not a directory: {path}")
    except OSError as exc:
        if getattr(exc, "errno", None) != errno.ENOENT:
            raise
        sftp.mkdir(path, mode=mode)
    sftp.chmod(path, mode)


def upload_file(sftp, local_path: Path, remote_path: str, mode: int):
    sftp.put(str(local_path), remote_path, confirm=True)
    sftp.chmod(remote_path, mode)


def connect_remote(item, known_hosts_path: Path):
    client = paramiko.SSHClient()
    client.load_system_host_keys()
    if known_hosts_path.exists():
        client.load_host_keys(str(known_hosts_path))
    client.set_missing_host_key_policy(ConfirmNewHostKey(known_hosts_path))
    client.connect(
        hostname=item["host"],
        port=item["port"],
        username=item["username"],
        password=item.get("password"),
        key_filename=item.get("key"),
        look_for_keys=True,
        allow_agent=True,
        timeout=12,
        banner_timeout=12,
        auth_timeout=12,
    )
    return client


def run_remote_install(
    server_id: str,
    item: dict,
    known_hosts_path: Path,
    installer: Path,
    agent: Path,
    config: Path,
):
    require_private_file(config, f"Agent config for {server_id}")
    username = item["username"]
    install_parent = item["install_parent"]
    install_root = f"{install_parent}/gpu-observer"
    setup_dir = f"{install_parent}/.gpu-observer-setup-{secrets.token_hex(8)}"
    remote_files = {
        f"{setup_dir}/install_user_agent.sh": (installer, 0o700),
        f"{setup_dir}/gpu_observer_agent.py": (agent, 0o700),
        f"{setup_dir}/agent.json": (config, 0o600),
    }

    client = connect_remote(item, known_hosts_path)
    try:
        remote_uid = verify_remote_account(
            client,
            username,
            item["ssh_hostname"],
            item["login_home"],
            install_parent,
        )
        sftp = client.open_sftp()
        try:
            verify_remote_parent(sftp, install_parent, remote_uid)
            ensure_remote_directory(sftp, setup_dir, 0o700)
            for remote_path, (local_path, mode) in remote_files.items():
                upload_file(sftp, local_path, remote_path, mode)

            command = "GPU_OBSERVER_HOME={} sh {} {} {}".format(
                shlex.quote(install_root),
                shlex.quote(f"{setup_dir}/install_user_agent.sh"),
                shlex.quote(f"{setup_dir}/gpu_observer_agent.py"),
                shlex.quote(f"{setup_dir}/agent.json"),
            )
            code, output, error = remote_command(client, command)
            if output:
                print(output.rstrip())
            if error:
                print(error.rstrip(), file=sys.stderr)
            if code:
                raise RuntimeError(f"remote installer exited with {code}")
        finally:
            for remote_path in remote_files:
                try:
                    sftp.remove(remote_path)
                except OSError:
                    pass
            try:
                sftp.rmdir(setup_dir)
            except OSError:
                pass
            sftp.close()
    finally:
        client.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--server', required=True, help='ID present in runtime/servers.json')
    address = parser.add_mutually_exclusive_group(required=True)
    address.add_argument('--host', help='SSH address or hostname')
    address.add_argument('--ip-report-url', help='Optional trusted IP-report URL')
    parser.add_argument('--allowed-networks', default=None, help='Comma-separated CIDRs for reported addresses')
    parser.add_argument('--max-report-age', type=int, default=900)
    parser.add_argument('--user', required=True, help='Unprivileged remote Linux username')
    parser.add_argument('--hostname', required=True, help='Expected output of remote hostname')
    parser.add_argument('--parent', required=True, help='Existing user-owned installation parent directory')
    parser.add_argument('--port', type=int, default=22)
    parser.add_argument('--key', type=Path, help='Local private key path; never uploaded')
    parser.add_argument('--password', action='store_true', help='Prompt for SSH password instead of persisting it')
    args = parser.parse_args()
    require_normal_local_user()
    if args.user == 'root' or not re.fullmatch(r'[a-z_][a-z0-9_-]{0,31}', args.user):
        parser.error('A non-root Linux username is required')
    if not re.fullmatch(r'/[A-Za-z0-9_./-]+', args.parent) or '..' in Path(args.parent).parts:
        parser.error('Use a safe absolute installation parent path')
    if not 1 <= args.port <= 65535 or not args.hostname.strip():
        parser.error('Invalid port or expected hostname')
    import json
    inventory = json.loads((PROJECT_DIR / 'runtime/servers.json').read_text(encoding='utf-8'))
    nodes = {node['id']: node for node in inventory['servers']}
    if args.server not in nodes:
        parser.error('Unknown server ID; update the local inventory first')
    host = args.host
    if args.ip_report_url:
        report_name = nodes[args.server].get('ip_report_hostname')
        if not report_name:
            parser.error('This node needs ip_report_hostname in the local inventory')
        reports = fetch_ip_report(args.ip_report_url, allowed_hostnames={report_name},
                                  allowed_networks=args.allowed_networks)
        report = reports.get(report_name)
        if not report or is_stale(report, max(30, args.max_report_age)):
            raise SystemExit('IP report is missing, stale or from the future; no deployment attempted')
        host = report['address']
    private_dir = PROJECT_DIR / 'runtime'
    known_hosts = private_dir / 'ssh_known_hosts'
    if not known_hosts.exists():
        known_hosts.touch(mode=0o600)
    require_private_file(known_hosts, 'SSH known-hosts file')
    item = dict(host=host, port=args.port, username=args.user,
                ssh_hostname=args.hostname, login_home=None, install_parent=args.parent.rstrip('/'),
                key=str(args.key.expanduser().resolve()) if args.key else None,
                password=getpass.getpass('SSH password: ') if args.password else None)
    run_remote_install(args.server, item, known_hosts,
                       OBSERVER_DIR / 'agent/install_user_agent.sh',
                       OBSERVER_DIR / 'agent/gpu_observer_agent.py',
                       private_dir / 'agents' / (args.server + '.json'))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())


