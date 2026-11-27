import asyncio
import base64
import binascii
import hashlib
import hmac
import json
import logging
import os
import re
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Lock
from typing import Any
from zoneinfo import ZoneInfo

import psycopg
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from psycopg.rows import dict_row

from ip_report import IPReportError, fetch_ip_report, is_stale


DATABASE_URL = os.environ["DATABASE_URL"]
TOKENS_FILE = Path(os.environ["AGENT_TOKENS_FILE"])
SERVERS_FILE = Path(os.environ["SERVERS_FILE"])
SAMPLE_INTERVAL_SECONDS = max(1, int(os.getenv("SAMPLE_INTERVAL_SECONDS", "5")))
RETENTION_DAYS = max(1, int(os.getenv("RETENTION_DAYS", "30")))
OFFLINE_AFTER_SECONDS = max(
    SAMPLE_INTERVAL_SECONDS * 3,
    int(os.getenv("OFFLINE_AFTER_SECONDS", "45")),
)
IDLE_MEMORY_THRESHOLD_MB = max(0, int(os.getenv("IDLE_MEMORY_THRESHOLD_MB", "50")))
REPORT_TIMEZONE = ZoneInfo(os.getenv("REPORT_TIMEZONE", "Asia/Shanghai"))
FRONTEND = Path(os.getenv("FRONTEND_DIR", "/app/frontend"))
VIEWER_USERNAME = os.getenv("VIEWER_USERNAME", "gpu-viewer")
VIEWER_PASSWORD_SHA256 = os.getenv("VIEWER_PASSWORD_SHA256", "").lower()
ALLOW_UNAUTHENTICATED_VIEWER = os.getenv("ALLOW_UNAUTHENTICATED_VIEWER", "false").lower() == "true"
IP_REPORT_URL = os.getenv("IP_REPORT_URL", "").strip()
IP_REPORT_TIMEOUT_SECONDS = max(0.2, float(os.getenv("IP_REPORT_TIMEOUT_SECONDS", "3")))
IP_REPORT_CACHE_SECONDS = max(1, int(os.getenv("IP_REPORT_CACHE_SECONDS", "10")))
IP_REPORT_MAX_AGE_SECONDS = max(30, int(os.getenv("IP_REPORT_MAX_AGE_SECONDS", "900")))
IP_REPORT_ALLOWED_NETWORKS = os.getenv(
    "IP_REPORT_ALLOWED_NETWORKS",
    "10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,100.64.0.0/10,fc00::/7",
)

_ip_report_lock = Lock()
_ip_report_cache: dict[str, dict[str, Any]] = {}
_ip_report_cache_time = 0.0
_dashboard_condition = asyncio.Condition()
_dashboard_revision = 0

if not VIEWER_PASSWORD_SHA256 and not ALLOW_UNAUTHENTICATED_VIEWER:
    raise RuntimeError("VIEWER_PASSWORD_SHA256 is required unless ALLOW_UNAUTHENTICATED_VIEWER=true")
if VIEWER_PASSWORD_SHA256 and not re.fullmatch(r"[0-9a-f]{64}", VIEWER_PASSWORD_SHA256):
    raise RuntimeError("VIEWER_PASSWORD_SHA256 must be a lowercase or uppercase SHA-256 hex digest")


SCHEMA = """
CREATE TABLE IF NOT EXISTS servers (
    id text PRIMARY KEY,
    hostname text,
    agent_version text,
    last_seen timestamptz,
    last_remote_addr inet
);

CREATE TABLE IF NOT EXISTS gpu_current (
    server_id text NOT NULL REFERENCES servers(id) ON DELETE CASCADE,
    gpu_uuid text NOT NULL,
    gpu_index integer NOT NULL,
    gpu_name text NOT NULL,
    observed_at timestamptz NOT NULL,
    status text NOT NULL,
    state_since timestamptz NOT NULL,
    util_raw smallint NOT NULL,
    util_real smallint NOT NULL,
    memory_used_mb integer NOT NULL,
    memory_total_mb integer NOT NULL,
    temperature_c smallint,
    power_w real,
    processes jsonb NOT NULL DEFAULT '[]'::jsonb,
    PRIMARY KEY (server_id, gpu_uuid)
);

CREATE TABLE IF NOT EXISTS gpu_samples (
    observed_at timestamptz NOT NULL,
    server_id text NOT NULL,
    gpu_uuid text NOT NULL,
    gpu_index integer NOT NULL,
    status text NOT NULL,
    util_raw smallint NOT NULL,
    util_real smallint NOT NULL,
    memory_used_mb integer NOT NULL,
    temperature_c smallint,
    power_w real,
    processes jsonb NOT NULL DEFAULT '[]'::jsonb
);

CREATE TABLE IF NOT EXISTS system_current (
    server_id text PRIMARY KEY REFERENCES servers(id) ON DELETE CASCADE,
    observed_at timestamptz NOT NULL,
    cpu_percent real NOT NULL,
    memory_used_bytes bigint NOT NULL,
    memory_total_bytes bigint NOT NULL,
    disk_used_bytes bigint NOT NULL,
    disk_total_bytes bigint NOT NULL,
    disk_mount text NOT NULL,
    disks jsonb NOT NULL DEFAULT '[]'::jsonb,
    network_login jsonb NOT NULL DEFAULT '{}'::jsonb
);

CREATE TABLE IF NOT EXISTS system_samples (
    observed_at timestamptz NOT NULL,
    server_id text NOT NULL,
    cpu_percent real NOT NULL,
    memory_used_bytes bigint NOT NULL,
    memory_total_bytes bigint NOT NULL,
    disk_used_bytes bigint NOT NULL,
    disk_total_bytes bigint NOT NULL
);

ALTER TABLE system_current
ADD COLUMN IF NOT EXISTS disks jsonb NOT NULL DEFAULT '[]'::jsonb;

ALTER TABLE system_current
ADD COLUMN IF NOT EXISTS network_login jsonb NOT NULL DEFAULT '{}'::jsonb;

CREATE INDEX IF NOT EXISTS gpu_samples_lookup_idx
ON gpu_samples (server_id, gpu_uuid, observed_at DESC);
CREATE INDEX IF NOT EXISTS gpu_samples_retention_idx
ON gpu_samples (observed_at);
CREATE INDEX IF NOT EXISTS system_samples_lookup_idx
ON system_samples (server_id, observed_at DESC);
CREATE INDEX IF NOT EXISTS system_samples_retention_idx
ON system_samples (observed_at);
"""


class ProcessInfo(BaseModel):
    pid: int
    user: str = Field(default="unknown", max_length=64)
    name: str = Field(max_length=256)
    used_memory_mb: int = Field(default=0, ge=0)
    started_at: datetime | None = None


class GPUInfo(BaseModel):
    index: int = Field(ge=0)
    uuid: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=128)
    utilization_gpu: int = Field(ge=0, le=100)
    memory_used_mb: int = Field(ge=0)
    memory_total_mb: int = Field(gt=0)
    temperature_c: int | None = Field(default=None, ge=-50, le=200)
    power_w: float | None = Field(default=None, ge=0)
    status: str = "idle"
    processes: list[ProcessInfo] = Field(default_factory=list, max_length=256)


class DiskInfo(BaseModel):
    mount: str = Field(min_length=1, max_length=1024)
    source: str = Field(default="unknown", max_length=1024)
    filesystem: str = Field(default="unknown", max_length=64)
    read_only: bool = False
    used_bytes: int = Field(ge=0)
    total_bytes: int = Field(gt=0)


class NetworkLoginInfo(BaseModel):
    status: str = Field(pattern=r"^(ok|unavailable|error)$")
    ipv4_user: str | None = Field(default=None, max_length=128)
    ipv6_user: str | None = Field(default=None, max_length=128)
    checked_at: datetime


class SystemInfo(BaseModel):
    cpu_percent: float = Field(ge=0, le=100)
    memory_used_bytes: int = Field(ge=0)
    memory_total_bytes: int = Field(gt=0)
    disk_used_bytes: int = Field(ge=0)
    disk_total_bytes: int = Field(gt=0)
    disk_mount: str = Field(min_length=1, max_length=512)
    disks: list[DiskInfo] = Field(default_factory=list, max_length=128)
    network_login: NetworkLoginInfo | None = None


class AgentPayload(BaseModel):
    server_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    hostname: str = Field(max_length=255)
    agent_version: str = Field(max_length=32)
    observed_at: datetime
    system: SystemInfo | None = None
    gpus: list[GPUInfo] = Field(max_length=32)


def connect():
    return psycopg.connect(DATABASE_URL, row_factory=dict_row)


def load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def configured_servers() -> dict[str, Any]:
    items = load_json(SERVERS_FILE).get("servers", [])
    result = {item["id"]: item for item in items}
    if len(result) != len(items):
        raise RuntimeError("SERVERS_FILE contains duplicate server ids")
    return result


def reported_hosts(config: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Return a short-lived, last-known-good cache of validated IP reports."""
    global _ip_report_cache, _ip_report_cache_time
    if not IP_REPORT_URL:
        return {}
    hostnames = {
        item.get("ip_report_hostname")
        for item in config.values()
        if item.get("ip_report_hostname")
    }
    now_monotonic = time.monotonic()
    if now_monotonic - _ip_report_cache_time < IP_REPORT_CACHE_SECONDS:
        return _ip_report_cache
    with _ip_report_lock:
        now_monotonic = time.monotonic()
        if now_monotonic - _ip_report_cache_time < IP_REPORT_CACHE_SECONDS:
            return _ip_report_cache
        try:
            fresh = fetch_ip_report(
                IP_REPORT_URL,
                allowed_hostnames=hostnames,
                allowed_networks=IP_REPORT_ALLOWED_NETWORKS,
                timeout_seconds=IP_REPORT_TIMEOUT_SECONDS,
            )
        except IPReportError:
            logging.exception("IP report refresh failed; retaining last-known-good addresses")
        else:
            _ip_report_cache = fresh
        _ip_report_cache_time = now_monotonic
        return _ip_report_cache


def authenticate_agent(authorization: str | None = Header(default=None)) -> str:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="missing agent token")
    supplied_hash = hashlib.sha256(authorization[7:].encode()).hexdigest()
    for server_id, expected_hash in load_json(TOKENS_FILE).items():
        if hmac.compare_digest(supplied_hash, expected_hash):
            return server_id
    raise HTTPException(status_code=403, detail="invalid agent token")


def normalize_time(value: datetime) -> datetime:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    now = datetime.now(timezone.utc)
    value = value.astimezone(timezone.utc)
    return now if abs((value - now).total_seconds()) > 300 else value


def normalized_gpu(gpu: GPUInfo) -> tuple[str, int, list[dict[str, Any]]]:
    processes = [item.model_dump(mode="json") for item in gpu.processes]
    busy = gpu.memory_used_mb > IDLE_MEMORY_THRESHOLD_MB
    return ("busy" if busy else "idle"), gpu.utilization_gpu, processes


def normalized_disks(system: SystemInfo) -> list[dict[str, Any]]:
    if system.disks:
        disks = [disk.model_dump(mode="json") for disk in system.disks]
    else:
        disks = [{
            "mount": system.disk_mount,
            "source": "legacy",
            "filesystem": "unknown",
            "read_only": False,
            "used_bytes": system.disk_used_bytes,
            "total_bytes": system.disk_total_bytes,
        }]
    return sorted(disks, key=lambda disk: (disk["mount"] != "/", disk["mount"]))


async def cleanup_loop():
    while True:
        await asyncio.sleep(6 * 60 * 60)
        cutoff = datetime.now(timezone.utc) - timedelta(days=RETENTION_DAYS)
        try:
            with connect() as conn:
                conn.execute("DELETE FROM gpu_samples WHERE observed_at < %s", (cutoff,))
                conn.execute("DELETE FROM system_samples WHERE observed_at < %s", (cutoff,))
        except Exception:
            logging.exception("sample retention cleanup failed")


async def notify_dashboard_clients():
    global _dashboard_revision
    async with _dashboard_condition:
        _dashboard_revision += 1
        _dashboard_condition.notify_all()


def schedule_dashboard_notification():
    loop = getattr(app.state, "event_loop", None)
    if loop and loop.is_running():
        asyncio.run_coroutine_threadsafe(notify_dashboard_clients(), loop)


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.event_loop = asyncio.get_running_loop()
    configured_servers()
    with connect() as conn:
        conn.execute(SCHEMA)
    task = asyncio.create_task(cleanup_loop())
    yield
    task.cancel()


app = FastAPI(
    title="GPU Compute Observer",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=lifespan,
)


def valid_viewer_credentials(authorization: str | None) -> bool:
    if not authorization or not authorization.startswith("Basic "):
        return False
    try:
        decoded = base64.b64decode(authorization[6:], validate=True).decode("utf-8")
        username, password = decoded.split(":", 1)
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return False
    username_matches = hmac.compare_digest(
        username.encode("utf-8"), VIEWER_USERNAME.encode("utf-8")
    )
    password_hash = hashlib.sha256(password.encode("utf-8")).hexdigest()
    password_matches = hmac.compare_digest(password_hash, VIEWER_PASSWORD_SHA256)
    return username_matches and password_matches


@app.middleware("http")
async def protect_viewer(request: Request, call_next):
    if request.url.path in {"/healthz", "/api/v1/ingest"}:
        return await call_next(request)
    if ALLOW_UNAUTHENTICATED_VIEWER or valid_viewer_credentials(
        request.headers.get("Authorization")
    ):
        response = await call_next(request)
        if request.url.path == "/" or request.url.path.startswith("/assets/"):
            response.headers["Cache-Control"] = "no-store, max-age=0"
        return response
    return Response(
        status_code=401,
        content="Authentication required",
        media_type="text/plain",
        headers={"WWW-Authenticate": 'Basic realm="GPU Compute Observer", charset="UTF-8"'},
    )


@app.get("/healthz")
def healthz():
    with connect() as conn:
        conn.execute("SELECT 1")
    return {"status": "ok"}


@app.post("/api/v1/ingest", status_code=202)
def ingest(
    payload: AgentPayload,
    request: Request,
    authenticated_server: str = Depends(authenticate_agent),
):
    servers = configured_servers()
    if payload.server_id not in servers:
        raise HTTPException(status_code=403, detail="unknown server")
    if payload.server_id != authenticated_server:
        raise HTTPException(status_code=403, detail="token does not match server")
    gpu_uuids = [gpu.uuid for gpu in payload.gpus]
    if len(gpu_uuids) != len(set(gpu_uuids)):
        raise HTTPException(status_code=422, detail="duplicate GPU uuid")
    observed_at = normalize_time(payload.observed_at)
    remote = request.client.host if request.client else None

    with connect() as conn:
        conn.execute(
            """
            INSERT INTO servers (id, hostname, agent_version, last_seen, last_remote_addr)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (id) DO UPDATE SET
                hostname = EXCLUDED.hostname,
                agent_version = EXCLUDED.agent_version,
                last_seen = EXCLUDED.last_seen,
                last_remote_addr = EXCLUDED.last_remote_addr
            """,
            (payload.server_id, payload.hostname, payload.agent_version, observed_at, remote),
        )
        if payload.system:
            system = payload.system
            disks = json.dumps(normalized_disks(system), ensure_ascii=False)
            network_login = json.dumps(
                system.network_login.model_dump(mode="json")
                if system.network_login else {},
                ensure_ascii=False,
            )
            conn.execute(
                """
                INSERT INTO system_samples (
                    observed_at, server_id, cpu_percent, memory_used_bytes,
                    memory_total_bytes, disk_used_bytes, disk_total_bytes
                ) VALUES (%s,%s,%s,%s,%s,%s,%s)
                """,
                (
                    observed_at, payload.server_id, system.cpu_percent,
                    system.memory_used_bytes, system.memory_total_bytes,
                    system.disk_used_bytes, system.disk_total_bytes,
                ),
            )
            conn.execute(
                """
                INSERT INTO system_current (
                    server_id, observed_at, cpu_percent, memory_used_bytes,
                    memory_total_bytes, disk_used_bytes, disk_total_bytes,
                    disk_mount, disks, network_login
                ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb)
                ON CONFLICT (server_id) DO UPDATE SET
                    observed_at = EXCLUDED.observed_at,
                    cpu_percent = EXCLUDED.cpu_percent,
                    memory_used_bytes = EXCLUDED.memory_used_bytes,
                    memory_total_bytes = EXCLUDED.memory_total_bytes,
                    disk_used_bytes = EXCLUDED.disk_used_bytes,
                    disk_total_bytes = EXCLUDED.disk_total_bytes,
                    disk_mount = EXCLUDED.disk_mount,
                    disks = EXCLUDED.disks,
                    network_login = EXCLUDED.network_login
                """,
                (
                    payload.server_id, observed_at, system.cpu_percent,
                    system.memory_used_bytes, system.memory_total_bytes,
                    system.disk_used_bytes, system.disk_total_bytes,
                    system.disk_mount, disks, network_login,
                ),
            )

        if gpu_uuids:
            conn.execute(
                "DELETE FROM gpu_current WHERE server_id = %s AND NOT (gpu_uuid = ANY(%s))",
                (payload.server_id, gpu_uuids),
            )
        else:
            conn.execute(
                "DELETE FROM gpu_current WHERE server_id = %s",
                (payload.server_id,),
            )

        for gpu in payload.gpus:
            status, utilization, process_items = normalized_gpu(gpu)
            processes = json.dumps(process_items, ensure_ascii=False)
            conn.execute(
                """
                INSERT INTO gpu_samples (
                    observed_at, server_id, gpu_uuid, gpu_index, status,
                    util_raw, util_real, memory_used_mb, temperature_c,
                    power_w, processes
                ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)
                """,
                (
                    observed_at, payload.server_id, gpu.uuid, gpu.index, status,
                    utilization, utilization, gpu.memory_used_mb,
                    gpu.temperature_c, gpu.power_w, processes,
                ),
            )
            conn.execute(
                """
                INSERT INTO gpu_current (
                    server_id, gpu_uuid, gpu_index, gpu_name, observed_at,
                    status, state_since, util_raw, util_real, memory_used_mb,
                    memory_total_mb, temperature_c, power_w, processes
                ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)
                ON CONFLICT (server_id, gpu_uuid) DO UPDATE SET
                    gpu_index = EXCLUDED.gpu_index,
                    gpu_name = EXCLUDED.gpu_name,
                    observed_at = EXCLUDED.observed_at,
                    status = EXCLUDED.status,
                    state_since = CASE
                        WHEN gpu_current.status = EXCLUDED.status THEN gpu_current.state_since
                        ELSE EXCLUDED.observed_at
                    END,
                    util_raw = EXCLUDED.util_raw,
                    util_real = EXCLUDED.util_real,
                    memory_used_mb = EXCLUDED.memory_used_mb,
                    memory_total_mb = EXCLUDED.memory_total_mb,
                    temperature_c = EXCLUDED.temperature_c,
                    power_w = EXCLUDED.power_w,
                    processes = EXCLUDED.processes
                """,
                (
                    payload.server_id, gpu.uuid, gpu.index, gpu.name, observed_at,
                    status, observed_at, utilization, utilization,
                    gpu.memory_used_mb, gpu.memory_total_mb, gpu.temperature_c,
                    gpu.power_w, processes,
                ),
            )
    schedule_dashboard_notification()
    return {
        "accepted": True,
        "next_interval_seconds": SAMPLE_INTERVAL_SECONDS,
    }


def period_start(period: str) -> datetime:
    days = {"today": 1, "7d": 7, "30d": 30}.get(period)
    if days is None:
        raise HTTPException(status_code=400, detail="invalid period")
    now = datetime.now(timezone.utc)
    if period == "today":
        local_midnight = now.astimezone(REPORT_TIMEZONE).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        return local_midnight.astimezone(timezone.utc)
    return now - timedelta(days=days)


@app.get("/api/v1/dashboard")
def dashboard(period: str = Query(default="7d")):
    start = period_start(period)
    config = configured_servers()
    addresses = reported_hosts(config)
    with connect() as conn:
        current_rows = conn.execute(
            "SELECT * FROM gpu_current ORDER BY server_id, gpu_index"
        ).fetchall()
        system_rows = {
            row["server_id"]: row
            for row in conn.execute("SELECT * FROM system_current").fetchall()
        }
        server_rows = {
            row["id"]: row for row in conn.execute("SELECT * FROM servers").fetchall()
        }
        stat_rows = conn.execute(
            """
            SELECT server_id, gpu_uuid,
                   COUNT(*) AS samples,
                   COUNT(*) FILTER (WHERE status <> 'idle') AS busy_samples,
                   ROUND(AVG(util_raw)::numeric, 1) AS avg_utilization,
                   MAX(observed_at) FILTER (WHERE status <> 'idle') AS last_busy
            FROM gpu_samples
            WHERE observed_at >= %s
            GROUP BY server_id, gpu_uuid
            """,
            (start,),
        ).fetchall()

    current = {(row["server_id"], row["gpu_uuid"]): row for row in current_rows}
    stats = {(row["server_id"], row["gpu_uuid"]): row for row in stat_rows}
    now = datetime.now(timezone.utc)
    result = []
    for server_id, item in config.items():
        report_hostname = item.get("ip_report_hostname")
        address_report = addresses.get(report_hostname) if report_hostname else None
        seen = server_rows.get(server_id)
        system = system_rows.get(server_id)
        online = bool(
            seen and (now - seen["last_seen"]).total_seconds() <= OFFLINE_AFTER_SECONDS
        )
        gpus = []
        for key, row in current.items():
            if key[0] != server_id:
                continue
            stat = stats.get(key, {})
            sample_count = int(stat.get("samples") or 0)
            busy_count = int(stat.get("busy_samples") or 0)
            avg_utilization = float(stat.get("avg_utilization") or 0)
            gpus.append({
                "uuid": row["gpu_uuid"],
                "index": row["gpu_index"],
                "name": row["gpu_name"],
                "observed_at": row["observed_at"],
                "status": row["status"] if online else "offline",
                "state_since": row["state_since"],
                "utilization": row["util_raw"] if online else 0,
                "memory_used_mb": row["memory_used_mb"],
                "memory_total_mb": row["memory_total_mb"],
                "temperature_c": row["temperature_c"],
                "power_w": row["power_w"],
                "processes": row["processes"],
                "stats": {
                    "busy_percent": round(busy_count * 100 / sample_count, 1)
                    if sample_count else 0,
                    "avg_utilization": avg_utilization,
                    "effective_gpu_hours": round(
                        avg_utilization / 100
                        * sample_count * SAMPLE_INTERVAL_SECONDS / 3600,
                        2,
                    ),
                    "last_busy": stat.get("last_busy"),
                },
            })
        system_payload = None
        if system:
            system_payload = {
                "observed_at": system["observed_at"],
                "cpu_percent": system["cpu_percent"],
                "memory_used_bytes": system["memory_used_bytes"],
                "memory_total_bytes": system["memory_total_bytes"],
                "disk_used_bytes": system["disk_used_bytes"],
                "disk_total_bytes": system["disk_total_bytes"],
                "disk_mount": system["disk_mount"],
                "disks": system["disks"] or [{
                    "mount": system["disk_mount"],
                    "source": "legacy",
                    "filesystem": "unknown",
                    "read_only": False,
                    "used_bytes": system["disk_used_bytes"],
                    "total_bytes": system["disk_total_bytes"],
                }],
                "network_login": system["network_login"] or None,
            }
        server_payload = {**item}
        if report_hostname:
            server_payload["lan_ip"] = (
                address_report["address"] if address_report else None
            )
            server_payload["ip_report_last_echo"] = (
                address_report["last_echo_time"] if address_report else None
            )
            server_payload["ip_report_stale"] = (
                is_stale(address_report, IP_REPORT_MAX_AGE_SECONDS)
                if address_report else True
            )
        result.append({
            **server_payload,
            "hostname": seen["hostname"] if seen else None,
            "agent_version": seen["agent_version"] if seen else None,
            "last_seen": seen["last_seen"] if seen else None,
            "online": online,
            "system": system_payload,
            "gpus": sorted(gpus, key=lambda gpu: gpu["index"]),
        })
    return {"generated_at": now, "period": period, "servers": result}


@app.get("/api/v1/history/{server_id}/{gpu_uuid}")
def history(server_id: str, gpu_uuid: str, hours: int = Query(default=24, ge=1, le=720)):
    start = datetime.now(timezone.utc) - timedelta(hours=hours)
    bucket_seconds = 300 if hours <= 48 else 3600
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT to_timestamp(floor(extract(epoch FROM observed_at) / %s) * %s) AS time,
                   ROUND(AVG(util_raw)::numeric, 1) AS utilization,
                   ROUND(AVG(memory_used_mb)::numeric, 0) AS memory_used_mb,
                   ROUND(AVG(temperature_c)::numeric, 1) AS temperature_c
            FROM gpu_samples
            WHERE server_id = %s AND gpu_uuid = %s AND observed_at >= %s
            GROUP BY 1 ORDER BY 1
            """,
            (bucket_seconds, bucket_seconds, server_id, gpu_uuid, start),
        ).fetchall()
    return {"points": rows}


@app.get("/api/v1/events", include_in_schema=False)
async def dashboard_events(request: Request):
    async def event_stream():
        revision = _dashboard_revision
        yield "event: ready\ndata: connected\n\n"
        while not await request.is_disconnected():
            try:
                async with _dashboard_condition:
                    await asyncio.wait_for(
                        _dashboard_condition.wait_for(
                            lambda: _dashboard_revision != revision
                        ),
                        timeout=25,
                    )
                    revision = _dashboard_revision
                yield f"event: dashboard\ndata: {revision}\n\n"
            except TimeoutError:
                yield ": keepalive\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@app.exception_handler(Exception)
async def unhandled_exception(request: Request, exc: Exception):
    del request
    logging.exception("unhandled request error", exc_info=exc)
    return JSONResponse(status_code=500, content={"detail": "internal server error"})


app.mount("/assets", StaticFiles(directory=FRONTEND / "assets"), name="assets")


@app.get("/{path:path}", include_in_schema=False)
def frontend(path: str):
    del path
    return FileResponse(FRONTEND / "index.html")
