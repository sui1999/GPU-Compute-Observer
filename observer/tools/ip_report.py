"""Read and validate an optional IP-report service without third-party packages."""

from __future__ import annotations

import ipaddress
import json
from datetime import datetime, timezone
from typing import Any, Iterable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


DEFAULT_ALLOWED_NETWORKS = (
    "10.0.0.0/8",
    "172.16.0.0/12",
    "192.168.0.0/16",
    "100.64.0.0/10",
    "fc00::/7",
)
MAX_RESPONSE_BYTES = 1024 * 1024


class IPReportError(RuntimeError):
    """The IP-report response is unavailable or unsafe to use."""


def parse_timestamp(value: Any) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise IPReportError("IP report contains an empty lastEchoTime")
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise IPReportError(f"invalid lastEchoTime: {value}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def parse_networks(values: str | Iterable[str] | None):
    if values is None:
        items = DEFAULT_ALLOWED_NETWORKS
    elif isinstance(values, str):
        items = [item.strip() for item in values.split(",") if item.strip()]
    else:
        items = list(values)
    try:
        return tuple(ipaddress.ip_network(item, strict=False) for item in items)
    except ValueError as exc:
        raise IPReportError(f"invalid allowed IP network: {exc}") from exc


def normalize_address(value: Any, allowed_networks) -> str:
    if not isinstance(value, str) or not value.strip():
        raise IPReportError("empty address")
    try:
        address = ipaddress.ip_address(value.strip())
    except ValueError as exc:
        raise IPReportError(f"invalid address: {value}") from exc
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    if address.is_unspecified or address.is_loopback or address.is_multicast:
        raise IPReportError(f"unsafe address from IP report: {address}")
    if not any(address in network for network in allowed_networks):
        raise IPReportError(f"address is outside allowed internal networks: {address}")
    return str(address)


def parse_ip_report(
    payload: Any,
    *,
    allowed_hostnames: Iterable[str],
    allowed_networks: str | Iterable[str] | None = None,
) -> dict[str, dict[str, Any]]:
    if not isinstance(payload, list):
        raise IPReportError("IP report must be a JSON array")
    expected = set(allowed_hostnames)
    networks = parse_networks(allowed_networks)
    result: dict[str, dict[str, Any]] = {}
    for item in payload:
        if not isinstance(item, dict):
            continue
        hostname = item.get("hostName")
        if hostname not in expected:
            continue
        if hostname in result:
            raise IPReportError(f"duplicate hostName in IP report: {hostname}")
        address = None
        errors = []
        for field in ("iPv4", "iPv6"):
            value = item.get(field)
            if value is None or value == "":
                continue
            try:
                address = normalize_address(value, networks)
                break
            except IPReportError as exc:
                errors.append(str(exc))
        if address is None:
            detail = "; ".join(errors) if errors else "no IPv4 or IPv6 address"
            raise IPReportError(f"{hostname}: {detail}")
        result[hostname] = {
            "address": address,
            "last_echo_time": parse_timestamp(item.get("lastEchoTime")),
        }
    return result


def fetch_ip_report(
    url: str,
    *,
    allowed_hostnames: Iterable[str],
    allowed_networks: str | Iterable[str] | None = None,
    timeout_seconds: float = 3.0,
) -> dict[str, dict[str, Any]]:
    request = Request(url, headers={"Accept": "application/json"})
    try:
        with urlopen(request, timeout=timeout_seconds) as response:
            data = response.read(MAX_RESPONSE_BYTES + 1)
    except (HTTPError, URLError, TimeoutError, OSError) as exc:
        raise IPReportError(f"cannot read {url}: {exc}") from exc
    if len(data) > MAX_RESPONSE_BYTES:
        raise IPReportError("IP report response is larger than 1 MiB")
    try:
        payload = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise IPReportError(f"IP report is not valid UTF-8 JSON: {exc}") from exc
    return parse_ip_report(
        payload,
        allowed_hostnames=allowed_hostnames,
        allowed_networks=allowed_networks,
    )


def is_stale(entry: dict[str, Any], max_age_seconds: int, now=None) -> bool:
    current = now or datetime.now(timezone.utc)
    age = (current - entry["last_echo_time"]).total_seconds()
    return age < -300 or age > max_age_seconds
