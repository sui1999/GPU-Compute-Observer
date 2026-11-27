#!/usr/bin/env python3
"""Scan Git-indexed files (or a source export) without printing matched secrets."""
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN = re.compile(
    r'(^|/)(runtime|backups|data|\.venv|venv|__pycache__|\.ssh)(/|$)'
    r'|(^|/)(\.env|agent\.json|agent_tokens\.json|remote_hosts\.json|ssh_known_hosts)$'
    r'|\.(log|dump|sql|tar|gz|zip|pem|key|enc|pyc)$|(^|/)id_(rsa|ed25519)'
)
SECRETS = [
    re.compile(r'-----BEGIN (?:OPENSSH |RSA |EC )?PRIVATE KEY-----'),
    re.compile(r'\bgh[pousr]_[A-Za-z0-9]{20,}\b'),
    re.compile(r'\bgithub_pat_[A-Za-z0-9_]{30,}\b'),
    re.compile(r'\bAKIA[A-Z0-9]{16}\b'),
]


def scan(root=ROOT):
    git = subprocess.run(['git', '-C', str(root), 'ls-files', '-z'], capture_output=True)
    if git.returncode == 0:
        paths = [root / p for p in git.stdout.decode().split('\0') if p]
    else:
        paths = [p for p in root.rglob('*') if p.is_file() and '.git' not in p.relative_to(root).parts]
    failures = []
    count = 0
    for path in paths:
        relative = path.relative_to(root).as_posix()
        if FORBIDDEN.search(relative):
            failures.append((relative, 'private/generated file included'))
            continue
        if not path.exists():
            failures.append((relative, 'tracked file missing'))
            continue
        count += 1
        raw = path.read_bytes()
        if b'\0' in raw:
            failures.append((relative, 'unexpected binary'))
            continue
        text = raw.decode('utf-8')
        if any(pattern.search(text) for pattern in SECRETS):
            failures.append((relative, 'possible credential pattern'))
    for relative, reason in failures:
        print(f'FAIL {relative}: {reason}')
    print(f'Checked {count} publication files; {len(failures)} issues')
    return bool(failures)


if __name__ == '__main__':
    raise SystemExit(scan())
