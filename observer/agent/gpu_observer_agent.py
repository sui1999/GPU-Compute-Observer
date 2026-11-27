#!/usr/bin/env python3
import argparse
import json
import os
import pwd
import re
import shutil
import socket
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path


VERSION = "2.4.0"
GPU_QUERY = "index,name,uuid,utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw"
PROCESS_QUERY = "gpu_uuid,pid,process_name,used_memory"
IGNORED_DISK_FILESYSTEMS = {
    "autofs", "binfmt_misc", "bpf", "cgroup", "cgroup2", "configfs",
    "debugfs", "devpts", "devtmpfs", "efivarfs", "fusectl", "hugetlbfs",
    "iso9660", "mqueue", "nsfs", "overlay", "proc", "pstore", "ramfs",
    "rpc_pipefs", "securityfs", "selinuxfs", "squashfs", "sysfs", "tmpfs",
    "tracefs",
}
_network_login_cache = None
_network_login_cache_time = 0.0


def run_nvidia_smi(args):
    result = subprocess.run(["nvidia-smi", *args], text=True, capture_output=True, timeout=8)
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout).strip() or "nvidia-smi failed")
    return result.stdout


def csv_rows(text, expected):
    rows = []
    for line in text.splitlines():
        parts = [part.strip() for part in line.split(",")]
        if len(parts) >= expected:
            rows.append(parts)
    return rows


def parse_lgn_status(output):
    users = {}
    for protocol in ("IPv4", "IPv6"):
        match = re.search(
            rf"^\s*{protocol}\s+user:\s*([^\r\n]*)$",
            output,
            flags=re.IGNORECASE | re.MULTILINE,
        )
        if not match or not match.group(1).strip():
            raise ValueError(f"lgn output has no {protocol} user status")
        value = match.group(1).strip()
        users[f"{protocol.lower()}_user"] = (
            None if value.casefold() == "no user" else value[:128]
        )
    return users


def find_lgn_command():
    discovered = shutil.which("lgn")
    if discovered:
        return discovered
    for candidate in ("/usr/local/bin/lgn", "/usr/bin/lgn"):
        if Path(candidate).is_file() and os.access(candidate, os.X_OK):
            return candidate
    return None


def collect_network_login(config):
    global _network_login_cache, _network_login_cache_time
    if not config.get("network_login_enabled", False):
        return {"status": "unavailable", "ipv4_user": None, "ipv6_user": None,
                "checked_at": datetime.now(timezone.utc).isoformat()}
    cache_seconds = max(
        5,
        min(300, int_value(config.get("network_login_interval_seconds"), 30)),
    )
    now_monotonic = time.monotonic()
    if (
        _network_login_cache is not None
        and now_monotonic - _network_login_cache_time < cache_seconds
    ):
        return _network_login_cache

    checked_at = datetime.now(timezone.utc).isoformat()
    command = find_lgn_command()
    if not command:
        result = {
            "status": "unavailable",
            "ipv4_user": None,
            "ipv6_user": None,
            "checked_at": checked_at,
        }
    else:
        try:
            completed = subprocess.run(
                [command, "-s"],
                text=True,
                encoding="utf-8",
                errors="replace",
                capture_output=True,
                timeout=5,
            )
            if completed.returncode != 0:
                raise RuntimeError("lgn -s returned a non-zero exit status")
            result = {
                "status": "ok",
                **parse_lgn_status(completed.stdout),
                "checked_at": checked_at,
            }
        except (OSError, subprocess.TimeoutExpired, RuntimeError, ValueError):
            result = {
                "status": "error",
                "ipv4_user": None,
                "ipv6_user": None,
                "checked_at": checked_at,
            }

    _network_login_cache = result
    _network_login_cache_time = now_monotonic
    return result


def int_value(value, default=0):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def float_value(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def process_user(pid):
    try:
        for line in Path(f"/proc/{pid}/status").read_text(encoding="utf-8").splitlines():
            if line.startswith("Uid:"):
                return pwd.getpwuid(int(line.split()[1])).pw_name
    except (FileNotFoundError, KeyError, PermissionError, ValueError):
        pass
    return "unknown"


def process_started_at(pid):
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        close_paren = stat.rfind(")")
        fields = stat[close_paren + 2:].split()
        start_ticks = int(fields[19])
        boot_seconds = float(Path("/proc/uptime").read_text().split()[0])
        elapsed = boot_seconds - start_ticks / os.sysconf(os.sysconf_names["SC_CLK_TCK"])
        return datetime.now(timezone.utc) - timedelta(seconds=max(0, elapsed))
    except (FileNotFoundError, PermissionError, ValueError, IndexError):
        return None


def process_display_name(pid, fallback):
    try:
        with Path(f"/proc/{pid}/cmdline").open("rb") as stream:
            parts = [
                item.decode("utf-8", errors="replace")
                for item in stream.read(8192).split(b"\0") if item
            ]
        if not parts:
            return Path(fallback).name
        executable = Path(parts[0]).name[:80]
        if executable.startswith("python"):
            for index, argument in enumerate(parts[1:], start=1):
                if argument == "-m" and index + 1 < len(parts):
                    return f"{executable} -m {parts[index + 1][:80]}"
                if argument.endswith((".py", ".pyw")):
                    return Path(argument).name[:120]
            return executable
        return executable or Path(fallback).name
    except (FileNotFoundError, PermissionError, OSError):
        return Path(fallback).name


def cpu_snapshot():
    fields = Path("/proc/stat").read_text(encoding="utf-8").splitlines()[0].split()[1:]
    values = [int(value) for value in fields]
    idle = values[3] + (values[4] if len(values) > 4 else 0)
    return sum(values), idle


def decode_mountinfo_field(value):
    return re.sub(
        r"\\([0-7]{3})",
        lambda match: chr(int(match.group(1), 8)),
        value,
    )


def disk_usage(mount_point):
    disk_stat = os.statvfs(mount_point)
    total = disk_stat.f_blocks * disk_stat.f_frsize
    free = disk_stat.f_bfree * disk_stat.f_frsize
    return max(0, total - free), total


def collect_disks():
    disks_by_mount = {}
    try:
        mountinfo = Path("/proc/self/mountinfo").read_text(encoding="utf-8")
    except (FileNotFoundError, PermissionError, OSError):
        mountinfo = ""

    for line in mountinfo.splitlines():
        if " - " not in line:
            continue
        mount_fields, filesystem_fields = line.split(" - ", 1)
        mount_parts = mount_fields.split()
        filesystem_parts = filesystem_fields.split()
        if len(mount_parts) < 6 or len(filesystem_parts) < 2:
            continue

        device = mount_parts[2]
        filesystem = filesystem_parts[0]
        if filesystem in IGNORED_DISK_FILESYSTEMS:
            continue
        source = decode_mountinfo_field(filesystem_parts[1])
        try:
            device_major = int(device.split(":", 1)[0])
        except (ValueError, IndexError):
            continue
        # Kernel pseudo filesystems and network mounts normally use major 0.
        # The observer intentionally reports local block-backed storage only.
        if (
            device_major == 0
            and filesystem != "zfs"
            and not source.startswith("/dev/")
        ):
            continue

        mount_point = decode_mountinfo_field(mount_parts[4])
        try:
            used, total = disk_usage(mount_point)
        except (FileNotFoundError, PermissionError, OSError):
            continue
        if total <= 0:
            continue
        disks_by_mount[mount_point] = {
            "mount": mount_point,
            "source": source,
            "filesystem": filesystem,
            "read_only": "ro" in mount_parts[5].split(","),
            "used_bytes": used,
            "total_bytes": total,
        }

    if not disks_by_mount:
        try:
            used, total = disk_usage("/")
            disks_by_mount["/"] = {
                "mount": "/",
                "source": "unknown",
                "filesystem": "unknown",
                "read_only": False,
                "used_bytes": used,
                "total_bytes": total,
            }
        except (FileNotFoundError, PermissionError, OSError):
            pass
    return sorted(
        disks_by_mount.values(),
        key=lambda disk: (disk["mount"] != "/", disk["mount"]),
    )


def collect_system(config):
    before_total, before_idle = cpu_snapshot()
    time.sleep(0.1)
    after_total, after_idle = cpu_snapshot()
    elapsed = max(1, after_total - before_total)
    cpu_percent = round(max(0.0, min(100.0, 100 * (1 - (after_idle - before_idle) / elapsed))), 1)

    memory = {}
    for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
        key, value = line.split(":", 1)
        memory[key] = int(value.strip().split()[0]) * 1024
    memory_total = memory["MemTotal"]
    memory_used = max(0, memory_total - memory.get("MemAvailable", memory.get("MemFree", 0)))

    disks = collect_disks()
    preferred_mount = str(config.get("disk_mount") or "/")
    primary_disk = next(
        (disk for disk in disks if disk["mount"] == preferred_mount),
        next((disk for disk in disks if disk["mount"] == "/"), None),
    )
    if primary_disk is None:
        primary_disk = {
            "mount": preferred_mount,
            "used_bytes": 0,
            "total_bytes": 1,
        }
    return {
        "cpu_percent": cpu_percent,
        "memory_used_bytes": memory_used,
        "memory_total_bytes": memory_total,
        # Keep the original fields while old backends/agents are upgraded.
        "disk_used_bytes": primary_disk["used_bytes"],
        "disk_total_bytes": primary_disk["total_bytes"],
        "disk_mount": primary_disk["mount"],
        "disks": disks,
        "network_login": collect_network_login(config),
    }


def collect(config):
    gpu_output = run_nvidia_smi([f"--query-gpu={GPU_QUERY}", "--format=csv,noheader,nounits"])
    process_output = run_nvidia_smi([f"--query-compute-apps={PROCESS_QUERY}", "--format=csv,noheader,nounits"])
    processes = {}
    for row in csv_rows(process_output, 4):
        pid = int_value(row[1], -1)
        if pid < 0:
            continue
        name = row[2]
        started_at = process_started_at(pid)
        processes.setdefault(row[0], []).append({
            "pid": pid,
            "user": process_user(pid),
            "name": process_display_name(pid, name),
            "used_memory_mb": int_value(row[3]),
            "started_at": started_at.isoformat() if started_at else None,
        })

    gpus = []
    for row in csv_rows(gpu_output, 8):
        gpu_processes = processes.get(row[2], [])
        raw_util = int_value(row[3])
        memory_used = int_value(row[4])
        idle_memory_threshold = max(0, int(config.get("idle_memory_threshold_mb", 50)))
        busy = memory_used > idle_memory_threshold
        gpus.append({
            "index": int_value(row[0]),
            "name": row[1],
            "uuid": row[2],
            "utilization_gpu": raw_util,
            "memory_used_mb": memory_used,
            "memory_total_mb": int_value(row[5]),
            "temperature_c": int_value(row[6]),
            "power_w": float_value(row[7]),
            "status": "busy" if busy else "idle",
            "processes": gpu_processes,
        })
    return {
        "server_id": config["server_id"],
        "hostname": socket.gethostname(),
        "agent_version": VERSION,
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "system": collect_system(config),
        "gpus": gpus,
    }


def post(config, payload):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        config["endpoint"],
        data=data,
        method="POST",
        headers={
            "Authorization": f"Bearer {config['token']}",
            "Content-Type": "application/json",
            "User-Agent": f"gpu-observer-agent/{VERSION}",
        },
    )
    context = ssl.create_default_context()
    with urllib.request.urlopen(request, timeout=12, context=context) as response:
        if response.status != 202:
            raise RuntimeError(f"ingest returned HTTP {response.status}")
        body = response.read()
    return json.loads(body.decode("utf-8")) if body else {}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default=os.getenv("GPU_OBSERVER_CONFIG", "agent.json"))
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    config = json.loads(Path(args.config).read_text(encoding="utf-8"))
    interval = max(1, int(config.get("interval_seconds", 5)))
    failures = 0
    while True:
        started = time.monotonic()
        try:
            response = post(config, collect(config))
            requested_interval = response.get("next_interval_seconds")
            if isinstance(requested_interval, int):
                interval = max(1, min(300, requested_interval))
            failures = 0
        except Exception as exc:
            failures += 1
            print(f"{datetime.now().astimezone().isoformat()} collection failed: {exc}", file=sys.stderr, flush=True)
        if args.once:
            return 0 if failures == 0 else 1
        delay = max(1, interval - (time.monotonic() - started))
        if failures:
            delay = min(300, max(delay, 2 ** min(failures, 8)))
        time.sleep(delay)


if __name__ == "__main__":
    raise SystemExit(main())
