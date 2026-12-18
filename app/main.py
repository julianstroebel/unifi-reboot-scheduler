"""FastAPI application: authentication, REST API and static web UI."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import time
import zoneinfo
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.sessions import SessionMiddleware

from . import __version__, config, crypto, db
from .runner import AlreadyRunning, Runner, console_client, notify
from .scheduler import Scheduler
from .unifi import UnifiClient, UnifiError, device_summary, normalize_url

log = logging.getLogger("urs")
STATIC = Path(__file__).parent / "static"

runner = Runner()
scheduler = Scheduler(runner)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init()
    Runner.mark_interrupted_runs()
    scheduler.start()
    log.info("UniFi Reboot Scheduler %s läuft auf Port %s", __version__, config.WEB_PORT)
    yield
    scheduler.shutdown()


app = FastAPI(title="UniFi Reboot Scheduler", version=__version__, lifespan=lifespan,
              docs_url=None, redoc_url=None, openapi_url=None)


# ====================================================================== auth
def _fingerprint() -> str:
    """Changes whenever the credentials in docker-compose change -> invalidates sessions."""
    raw = f"{config.ADMIN_USERNAME}\0{config.ADMIN_PASSWORD}\0{config.secret_key()}"
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


def _logged_in(request: Request) -> bool:
    return request.session.get("fp") == _fingerprint()


_failed_logins: dict[str, list[float]] = {}
LOGIN_WINDOW, LOGIN_MAX = 300, 5
PUBLIC_API = {"/api/login", "/api/health"}


@app.middleware("http")
async def guard(request: Request, call_next):
    path = request.url.path
    if path.startswith("/api/"):
        if path not in PUBLIC_API and not _logged_in(request):
            return JSONResponse({"detail": "Nicht angemeldet"}, status_code=401)
        # CSRF protection: browsers cannot send this header cross-site without CORS.
        if request.method not in ("GET", "HEAD", "OPTIONS") and \
                request.headers.get("x-requested-with") != "fetch":
            return JSONResponse({"detail": "CSRF-Prüfung fehlgeschlagen"}, status_code=403)
    response = await call_next(request)
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    return response


app.add_middleware(
    SessionMiddleware,
    secret_key=config.secret_key(),
    session_cookie="urs_session",
    max_age=config.SESSION_HOURS * 3600,
    same_site="lax",
    https_only=config.COOKIE_SECURE,
)


class LoginIn(BaseModel):
    username: str
    password: str


@app.post("/api/login")
async def login(body: LoginIn, request: Request):
    ip = request.client.host if request.client else "?"
    now = time.time()
    attempts = [t for t in _failed_logins.get(ip, []) if now - t < LOGIN_WINDOW]
    if len(attempts) >= LOGIN_MAX:
        raise HTTPException(429, "Zu viele Fehlversuche – bitte einige Minuten warten")
    ok_user = hmac.compare_digest(body.username.encode(), config.ADMIN_USERNAME.encode())
    ok_pass = hmac.compare_digest(body.password.encode(), config.ADMIN_PASSWORD.encode())
    if not (ok_user and ok_pass):
        attempts.append(now)
        _failed_logins[ip] = attempts
        await asyncio.sleep(1)
        raise HTTPException(401, "Benutzername oder Passwort falsch")
    _failed_logins.pop(ip, None)
    request.session.clear()
    request.session.update({"fp": _fingerprint(), "user": config.ADMIN_USERNAME})
    return {"ok": True}


@app.post("/api/logout")
async def logout(request: Request):
    request.session.clear()
    return {"ok": True}


@app.get("/api/health")
async def health():
    return {"ok": True, "version": __version__}


@app.get("/api/me")
async def me(request: Request):
    return {"user": request.session.get("user"), "version": __version__}


# ====================================================================== pages
@app.get("/login", include_in_schema=False)
async def login_page(request: Request):
    if _logged_in(request):
        return RedirectResponse("/", status_code=303)
    return FileResponse(STATIC / "login.html")


@app.get("/", include_in_schema=False)
async def index(request: Request):
    if not _logged_in(request):
        return RedirectResponse("/login", status_code=303)
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-store"})


app.mount("/static", StaticFiles(directory=STATIC), name="static")


# ====================================================================== consoles
class ConsoleIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    url: str = Field(min_length=3, max_length=300)
    api_key: str = Field("", max_length=500)
    verify_ssl: bool = False


class ConsoleTestIn(BaseModel):
    url: str = Field(min_length=3, max_length=300)
    api_key: str = Field("", max_length=500)
    verify_ssl: bool = False
    console_id: int | None = None


def _console_out(row: dict) -> dict:
    hint, key_error = None, None
    try:
        key = crypto.decrypt(row["api_key"])
        hint = "…" + key[-4:] if len(key) > 8 else "gespeichert"
    except crypto.DecryptError as exc:
        key_error = str(exc)
    return {
        "id": row["id"], "name": row["name"], "url": row["url"], "verify_ssl": bool(row["verify_ssl"]),
        "api_prefix": row["api_prefix"], "key_hint": hint, "key_error": key_error,
        "created_at": row["created_at"],
    }


def _get_console(console_id: int) -> dict:
    row = db.one("SELECT * FROM consoles WHERE id = ?", (console_id,))
    if not row:
        raise HTTPException(404, "Konsole nicht gefunden")
    return row


async def _test_connection(url: str, api_key: str, verify_ssl: bool) -> dict:
    async with UnifiClient(url, api_key, verify_ssl) as client:
        try:
            info = await client.detect()
            sites = await client.sites()
            device_count = 0
            for site in sites:
                device_count += len(await client.devices(site["id"]))
        except UnifiError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {
            "ok": True,
            "version": info.get("applicationVersion") or "",
            "prefix": client.prefix,
            "sites": len(sites),
            "devices": device_count,
        }


@app.get("/api/consoles")
async def list_consoles():
    return [_console_out(r) for r in db.query("SELECT * FROM consoles ORDER BY name COLLATE NOCASE")]


@app.post("/api/consoles/test")
async def test_console(body: ConsoleTestIn):
    key = body.api_key.strip()
    if not key and body.console_id:
        try:
            key = crypto.decrypt(_get_console(body.console_id)["api_key"])
        except crypto.DecryptError as exc:
            raise HTTPException(400, str(exc)) from exc
    if not key:
        raise HTTPException(400, "API-Key fehlt")
    return await _test_connection(body.url, key, body.verify_ssl)


@app.post("/api/consoles")
async def create_console(body: ConsoleIn, force: bool = False):
    key = body.api_key.strip()
    if not key:
        raise HTTPException(400, "API-Key fehlt")
    prefix = None
    if not force:
        prefix = (await _test_connection(body.url, key, body.verify_ssl))["prefix"]
    console_id = db.execute(
        "INSERT INTO consoles(name, url, api_key, verify_ssl, api_prefix, created_at) VALUES (?,?,?,?,?,?)",
        (body.name.strip(), normalize_url(body.url), crypto.encrypt(key), int(body.verify_ssl), prefix, db.now()),
    )
    _device_cache.clear()
    return _console_out(_get_console(console_id))


@app.put("/api/consoles/{console_id}")
async def update_console(console_id: int, body: ConsoleIn, force: bool = False):
    row = _get_console(console_id)
    key = body.api_key.strip()
    if key:
        enc = crypto.encrypt(key)
    else:
        enc = row["api_key"]
        try:
            key = crypto.decrypt(enc)
        except crypto.DecryptError as exc:
            raise HTTPException(400, str(exc)) from exc
    prefix = None
    if not force:
        prefix = (await _test_connection(body.url, key, body.verify_ssl))["prefix"]
    db.execute("UPDATE consoles SET name=?, url=?, api_key=?, verify_ssl=?, api_prefix=? WHERE id=?",
               (body.name.strip(), normalize_url(body.url), enc, int(body.verify_ssl), prefix, console_id))
    _device_cache.clear()
    return _console_out(_get_console(console_id))


@app.delete("/api/consoles/{console_id}")
async def delete_console(console_id: int):
    _get_console(console_id)
    db.execute("DELETE FROM consoles WHERE id = ?", (console_id,))
    _device_cache.clear()
    return {"ok": True}


# ====================================================================== devices
_device_cache: dict[str, tuple[float, list]] = {}
DEVICE_CACHE_SECONDS = 20


async def _fill_update_status(client: UnifiClient, site_id: str, raw: list[dict], devices: list[dict]) -> None:
    """The device list may omit firmware details; fetch them per device if needed."""
    missing = [i for i, d in enumerate(devices) if d["update_available"] is None or not d["firmware"]]
    if not missing:
        return
    sem = asyncio.Semaphore(8)

    async def detail(i: int) -> None:
        async with sem:
            try:
                full = await client.device(site_id, devices[i]["device_id"])
            except UnifiError:
                return
        merged = device_summary({**raw[i], **full})
        for key in ("firmware", "update_available", "update_to"):
            if devices[i][key] in (None, "") and merged[key] not in (None, ""):
                devices[i][key] = merged[key]

    await asyncio.gather(*(detail(i) for i in missing))


async def _console_inventory(console: dict) -> dict:
    out = {"console_id": console["id"], "console_name": console["name"], "error": None, "sites": []}
    try:
        async with console_client(console) as client:
            sites = await client.sites()
            for site in sites:
                site_ref = site.get("internalReference") or ""
                raw = await client.devices(site["id"])
                legacy = await client.legacy_devices(site_ref) or {}
                devices = [device_summary(d, legacy.get(str(d.get("macAddress", "")).lower())) for d in raw]
                await _fill_update_status(client, site["id"], raw, devices)
                out["sites"].append({
                    "site_id": site["id"],
                    "site_ref": site_ref,
                    "site_name": site.get("name") or site_ref or site["id"],
                    "devices": sorted(devices, key=lambda d: d["name"].lower()),
                })
            if client.prefix and client.prefix != console["api_prefix"]:
                db.execute("UPDATE consoles SET api_prefix = ? WHERE id = ?", (client.prefix, console["id"]))
    except (UnifiError, crypto.DecryptError) as exc:
        out["error"] = str(exc)
    return out


@app.get("/api/devices")
async def list_devices(refresh: bool = False):
    cached = _device_cache.get("all")
    if cached and not refresh and time.time() - cached[0] < DEVICE_CACHE_SECONDS:
        return cached[1]
    consoles = db.query("SELECT * FROM consoles ORDER BY name COLLATE NOCASE")
    data = list(await asyncio.gather(*(_console_inventory(c) for c in consoles)))
    _device_cache["all"] = (time.time(), data)
    return data


class DeviceRef(BaseModel):
    console_id: int
    site_id: str = Field(min_length=1, max_length=100)
    site_ref: str = Field("", max_length=100)
    device_id: str = Field(min_length=1, max_length=100)
    name: str = Field("", max_length=200)
    mac: str = Field("", max_length=50)
    model: str = Field("", max_length=100)


class RebootIn(BaseModel):
    device: DeviceRef
    wait_online: bool = True


def _single_device_run(body: RebootIn, kind: str) -> dict:
    _get_console(body.device.console_id)
    settings = db.get_settings()
    label = "Manuelles Update" if kind == "update" else "Manueller Neustart"
    job = {
        "id": None,
        "kind": kind,
        "name": f"{label}: {body.device.name or body.device.device_id}",
        "steps": [{
            "devices": [body.device.model_dump()],
            "wait_online": body.wait_online,
            "timeout": settings["default_update_timeout" if kind == "update" else "default_timeout"],
            "delay": 0,
            "on_error": "stop",
        }],
    }
    _device_cache.clear()
    return {"run_id": runner.start(job, "manual")}


@app.post("/api/devices/reboot")
async def reboot_device(body: RebootIn):
    return _single_device_run(body, "reboot")


@app.post("/api/devices/update")
async def update_device(body: RebootIn):
    return _single_device_run(body, "update")


# ====================================================================== jobs
class Step(BaseModel):
    devices: list[DeviceRef] = Field(default_factory=list, max_length=100)
    wait_online: bool = True
    timeout: int = Field(600, ge=30, le=7200)
    delay: int = Field(0, ge=0, le=7200)
    on_error: Literal["stop", "continue"] = "stop"


class JobIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    kind: Literal["reboot", "update"] = "reboot"
    enabled: bool = True
    schedule: dict
    steps: list[Step] = Field(min_length=1, max_length=50)


def _validate_job(body: JobIn) -> None:
    if not any(step.devices for step in body.steps):
        raise HTTPException(400, "Mindestens ein Schritt braucht ein Gerät")
    try:
        scheduler.validate(body.schedule)
    except ValueError as exc:
        raise HTTPException(400, f"Zeitplan: {exc}") from exc


def _job_out(job: dict, last_runs: dict[int, dict] | None = None) -> dict:
    if last_runs is None:
        last_runs = {r["job_id"]: r for r in db.query(
            "SELECT job_id, id, status, started_at FROM runs WHERE job_id = ? ORDER BY id DESC LIMIT 1",
            (job["id"],))}
    return {
        **job,
        "next_run": scheduler.next_run(job["id"]),
        "running_run_id": runner.running_run_for_job(job["id"]),
        "last_run": last_runs.get(job["id"]),
    }


def _get_job(job_id: int) -> dict:
    job = db.get_job(job_id)
    if not job:
        raise HTTPException(404, "Zeitplan nicht gefunden")
    return job


@app.get("/api/jobs")
async def list_jobs():
    last_runs = {r["job_id"]: r for r in db.query(
        "SELECT job_id, id, status, started_at FROM runs "
        "WHERE id IN (SELECT MAX(id) FROM runs WHERE job_id IS NOT NULL GROUP BY job_id)")}
    return [_job_out(j, last_runs) for j in db.list_jobs()]


@app.get("/api/jobs/{job_id}")
async def get_job(job_id: int):
    return _job_out(_get_job(job_id))


@app.post("/api/jobs")
async def create_job(body: JobIn):
    _validate_job(body)
    ts = db.now()
    job_id = db.execute(
        "INSERT INTO jobs(name, kind, enabled, schedule, steps, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
        (body.name.strip(), body.kind, int(body.enabled), json.dumps(body.schedule),
         json.dumps([s.model_dump() for s in body.steps]), ts, ts),
    )
    job = _get_job(job_id)
    scheduler.sync(job)
    return _job_out(job)


@app.put("/api/jobs/{job_id}")
async def update_job(job_id: int, body: JobIn):
    _get_job(job_id)
    _validate_job(body)
    db.execute(
        "UPDATE jobs SET name=?, kind=?, enabled=?, schedule=?, steps=?, updated_at=? WHERE id=?",
        (body.name.strip(), body.kind, int(body.enabled), json.dumps(body.schedule),
         json.dumps([s.model_dump() for s in body.steps]), db.now(), job_id),
    )
    job = _get_job(job_id)
    scheduler.sync(job)
    return _job_out(job)


class EnabledIn(BaseModel):
    enabled: bool


@app.post("/api/jobs/{job_id}/enabled")
async def set_job_enabled(job_id: int, body: EnabledIn):
    _get_job(job_id)
    db.execute("UPDATE jobs SET enabled=?, updated_at=? WHERE id=?", (int(body.enabled), db.now(), job_id))
    job = _get_job(job_id)
    scheduler.sync(job)
    return _job_out(job)


@app.delete("/api/jobs/{job_id}")
async def delete_job(job_id: int):
    _get_job(job_id)
    scheduler.remove(job_id)
    db.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
    return {"ok": True}


@app.post("/api/jobs/{job_id}/run")
async def run_job(job_id: int):
    job = _get_job(job_id)
    try:
        return {"run_id": runner.start(job, "manual")}
    except AlreadyRunning as exc:
        raise HTTPException(409, str(exc)) from exc


# ====================================================================== runs
@app.get("/api/runs")
async def list_runs(limit: int = 100, job_id: int | None = None):
    limit = max(1, min(limit, 1000))
    cols = "id, job_id, job_name, kind, trigger, status, started_at, finished_at"
    if job_id is not None:
        return db.query(f"SELECT {cols} FROM runs WHERE job_id = ? ORDER BY id DESC LIMIT ?", (job_id, limit))
    return db.query(f"SELECT {cols} FROM runs ORDER BY id DESC LIMIT ?", (limit,))


@app.get("/api/runs/{run_id}")
async def get_run(run_id: int):
    row = db.one("SELECT * FROM runs WHERE id = ?", (run_id,))
    if not row:
        raise HTTPException(404, "Lauf nicht gefunden")
    row["log"] = json.loads(row["log"] or "[]")
    return row


@app.post("/api/runs/{run_id}/cancel")
async def cancel_run(run_id: int):
    if not runner.cancel(run_id):
        raise HTTPException(409, "Lauf ist nicht aktiv")
    return {"ok": True}


@app.delete("/api/runs")
async def clear_runs():
    db.execute("DELETE FROM runs WHERE status != 'running'")
    return {"ok": True}


# ====================================================================== settings
class SettingsIn(BaseModel):
    timezone: str = Field(min_length=1, max_length=64)
    poll_interval: int = Field(ge=3, le=120)
    default_timeout: int = Field(ge=30, le=7200)
    default_update_timeout: int = Field(1800, ge=60, le=7200)
    default_delay: int = Field(ge=0, le=7200)
    offline_window: int = Field(ge=10, le=1800)
    history_days: int = Field(ge=1, le=3650)
    webhook_url: str = Field("", max_length=500)
    webhook_mode: Literal["never", "failure", "always"] = "failure"


@app.get("/api/settings")
async def get_settings():
    return {**db.get_settings(), "env": {
        "web_port": config.WEB_PORT,
        "admin_username": config.ADMIN_USERNAME,
        "container_tz": config.DEFAULT_TZ,
        "version": __version__,
    }}


@app.put("/api/settings")
async def put_settings(body: SettingsIn):
    try:
        zoneinfo.ZoneInfo(body.timezone)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError) as exc:
        raise HTTPException(400, "Unbekannte Zeitzone") from exc
    url = body.webhook_url.strip()
    if url and not url.startswith(("http://", "https://")):
        raise HTTPException(400, "Webhook-URL muss mit http:// oder https:// beginnen")
    old_tz = db.get_settings()["timezone"]
    db.save_settings({**body.model_dump(), "webhook_url": url})
    if body.timezone != old_tz:
        scheduler.set_timezone(body.timezone)
    return await get_settings()


@app.post("/api/settings/test-webhook")
async def test_webhook():
    if not db.get_settings()["webhook_url"]:
        raise HTTPException(400, "Keine Webhook-URL gespeichert")
    try:
        await notify("Test-Benachrichtigung", 0, "success",
                     [{"level": "info", "msg": "Webhook funktioniert"}], force=True)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, f"Webhook fehlgeschlagen: {exc}") from exc
    return {"ok": True}


@app.get("/api/timezones")
async def timezones():
    return sorted(zoneinfo.available_timezones())
