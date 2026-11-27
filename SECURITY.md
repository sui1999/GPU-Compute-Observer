# Security and data handling

Please report vulnerabilities through the repository's private security reporting
feature when available, or contact the maintainer through their GitHub profile.
Do not post credentials, node inventories, or request Authorization headers in issues.

## Deployment boundaries

- Agents run as an ordinary Linux user and submit metrics with a per-node Bearer token.
- Remote installation verifies the SSH host key, hostname, account, group membership,
  directory ownership and permissions. It never executes remote sudo.
- The app runs without root, capabilities, or a writable root filesystem. PostgreSQL
  is not published to host ports. Docker access itself remains privileged.
- The dashboard uses one shared HTTP Basic account. It does not implement RBAC,
  mandatory password rotation, password history or first-login password changes.
- Use HTTPS or an approved encrypted tunnel for credentials. IP allowlists do not
  encrypt traffic. Only trust forwarded IP headers from a configured trusted proxy;
  the example Nginx allowlist uses its own connection source, not arbitrary headers.
- Keep Docker bound to loopback when using a proxy, and check for IPv6 bypasses.
- The optional IP receiver is external and not included. Its registration,
  authorization, persistence and backups must be managed separately.

## Collected information

Metrics may contain hostnames, GPU UUIDs, process IDs, process owners, mount paths,
and optionally network-login usernames. The UI is Chinese. Optional `lgn -s`
collection is disabled in generated configs. Enable only with authorization.
The agent never performs network-login actions or network reconnection.

## Local secrets

`runtime/` and `observer/.env` are local state and excluded from Git. Raw tokens
are mode 600 in a mode 700 directory. The app reads only SHA256 token digests.
The generated password hash is a fast SHA256 digest, so use a unique strong
password (12+ characters, at least three character classes) and protect the file.
Linux permissions should be checked after copying backups. On Windows use NTFS
ACLs; POSIX modes are not a substitute for them.

Do not publish generated configs, database dumps, SSH keys, logs, image archives,
or private deployment handover notes. Repository ignore rules are only one layer;
run the publication scanner and inspect staged files before pushing. Runtime
credentials generated after publication must never be copied into examples.
