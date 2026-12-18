"""Executes reboot chains: steps run in order, devices inside a step in parallel."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime, timedelta, timezone

import httpx

from . import crypto, db
from .unifi import UnifiClient, UnifiError

log = logging.getLogger("urs.runner")

STATUS_LABELS = {
    "running": "läuft",
    "success": "erfolgreich",
    "partial": "mit Fehlern abgeschlossen",
    "failed": "fehlgeschlagen",
    "cancelled": "abgebrochen",
    "aborted": "unterbrochen (Neustart des Containers)",
}
_PY_LEVEL = {"info": logging.INFO, "ok": logging.INFO, "warn": logging.WARNING, "error": logging.ERROR}


class AlreadyRunning(Exception):
    pass


def console_client(console: dict) -> UnifiClient:
    return UnifiClient(
        console["url"],
        crypto.decrypt(console["api_key"]),
        verify_ssl=bool(console["verify_ssl"]),
        prefix=console.get("api_prefix") or None,
    )


class RunLog:
    def __init__(self, run_id: int):
        self.run_id = run_id
        self.entries: list[dict] = []

    def add(self, level: str, msg: str) -> None:
        self.entries.append({"ts": db.now(), "level": level, "msg": msg})
        db.execute("UPDATE runs SET log = ? WHERE id = ?",
                   (json.dumps(self.entries, ensure_ascii=False), self.run_id))
        log.log(_PY_LEVEL.get(level, logging.INFO), "[Lauf %s] %s", self.run_id, msg)

    def info(self, msg: str) -> None:
        self.add("info", msg)

    def ok(self, msg: str) -> None:
        self.add("ok", msg)

    def warn(self, msg: str) -> None:
        self.add("warn", msg)

    def error(self, msg: str) -> None:
        self.add("error", msg)


class Runner:
    def __init__(self) -> None:
        self.tasks: dict[int, asyncio.Task] = {}
        self.job_runs: dict[int, int] = {}

    # ------------------------------------------------------------ lifecycle
    @staticmethod
    def mark_interrupted_runs() -> None:
        db.execute("UPDATE runs SET status = 'aborted', finished_at = ? WHERE status = 'running'",
                   (db.now(),))

    @staticmethod
    def cleanup_history() -> None:
        days = db.get_settings()["history_days"]
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
        db.execute("DELETE FROM runs WHERE started_at < ? AND status != 'running'", (cutoff,))

    def running_run_for_job(self, job_id: int) -> int | None:
        return self.job_runs.get(job_id)

    def start(self, job: dict, trigger: str) -> int:
        job_id = job.get("id")
        if job_id is not None and job_id in self.job_runs:
            raise AlreadyRunning(f"„{job['name']}“ läuft bereits (Lauf #{self.job_runs[job_id]})")
        run_id = db.execute(
            "INSERT INTO runs(job_id, job_name, kind, trigger, status, started_at) "
            "VALUES (?, ?, ?, ?, 'running', ?)",
            (job_id, job["name"], job.get("kind", "reboot"), trigger, db.now()),
        )
        task = asyncio.create_task(self._run(run_id, job))
        self.tasks[run_id] = task
        if job_id is not None:
            self.job_runs[job_id] = run_id

        def _done(_t: asyncio.Task) -> None:
            self.tasks.pop(run_id, None)
            if job_id is not None and self.job_runs.get(job_id) == run_id:
                self.job_runs.pop(job_id, None)

        task.add_done_callback(_done)
        return run_id

    def cancel(self, run_id: int) -> bool:
        task = self.tasks.get(run_id)
        if not task:
            return False
        task.cancel()
        return True

    # ------------------------------------------------------------ execution
    async def _run(self, run_id: int, job: dict) -> None:
        rl = RunLog(run_id)
        status = "failed"
        try:
            status = await self._execute(rl, job)
        except asyncio.CancelledError:
            rl.warn("Lauf wurde manuell abgebrochen")
            status = "cancelled"
        except Exception as exc:  # noqa: BLE001 - never let a run die silently
            log.exception("Run %s crashed", run_id)
            rl.error(f"Unerwarteter Fehler: {exc}")
            status = "failed"
        db.execute("UPDATE runs SET status = ?, finished_at = ? WHERE id = ?", (status, db.now(), run_id))
        try:
            await notify(job["name"], run_id, status, rl.entries)
        except Exception:  # noqa: BLE001
            log.exception("Webhook notification failed")

    async def _execute(self, rl: RunLog, job: dict) -> str:
        settings = db.get_settings()
        steps = job.get("steps") or []
        consoles = {c["id"]: c for c in db.query("SELECT * FROM consoles")}
        kind = job.get("kind", "reboot")
        what = "Firmware-Update" if kind == "update" else "Neustart"
        rl.info(f"Starte {what} „{job['name']}“ mit {len(steps)} Schritt(en)")
        had_errors = False
        for idx, step in enumerate(steps, 1):
            devices = step.get("devices") or []
            names = ", ".join(d.get("name") or d.get("device_id", "?") for d in devices)
            rl.info(f"Schritt {idx}/{len(steps)}: {names or '(keine Geräte)'}")
            if devices:
                results = await asyncio.gather(
                    *(self._device(kind, rl, consoles, dev, step, settings) for dev in devices))
                if all(results):
                    rl.ok(f"Schritt {idx} abgeschlossen")
                else:
                    had_errors = True
                    if step.get("on_error", "stop") == "stop":
                        rl.error(f"Schritt {idx} fehlgeschlagen – Kette wird abgebrochen")
                        return "failed"
                    rl.warn(f"Schritt {idx} hatte Fehler – Kette wird fortgesetzt")
            delay = int(step.get("delay") or 0)
            if delay > 0 and idx < len(steps):
                rl.info(f"Pause {delay} s vor dem nächsten Schritt")
                await asyncio.sleep(delay)
        if had_errors:
            rl.warn("Kette mit Fehlern beendet")
            return "partial"
        rl.ok("Kette erfolgreich abgeschlossen")
        return "success"

    @staticmethod
    async def _probe(client: UnifiClient, site_id: str, device_id: str,
                     want_uptime: bool) -> tuple[str, int | None]:
        try:
            dev = await client.device(site_id, device_id)
            state = dev.get("state") or "UNKNOWN"
        except UnifiError:
            return "UNREACHABLE", None
        uptime = await client.device_uptime(site_id, device_id) if want_uptime else None
        return state, uptime

    async def _device(self, kind: str, rl: RunLog, consoles: dict, dev: dict, step: dict,
                      settings: dict) -> bool:
        name = dev.get("name") or dev.get("device_id", "?")
        console = consoles.get(dev.get("console_id"))
        if not console:
            rl.error(f"{name}: die zugehörige Konsole existiert nicht mehr")
            return False
        try:
            client = console_client(console)
        except crypto.DecryptError as exc:
            rl.error(f"{name}: {exc}")
            return False
        try:
            async with client:
                if kind == "update":
                    return await self._update_inner(client, rl, dev, step, settings, name)
                return await self._reboot_inner(client, rl, dev, step, settings, name)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.exception("%s of %s crashed", kind, name)
            rl.error(f"{name}: unerwarteter Fehler – {exc}")
            return False

    async def _update_inner(self, client: UnifiClient, rl: RunLog, dev: dict, step: dict,
                            settings: dict, name: str) -> bool:
        site_id, device_id = dev["site_id"], dev["device_id"]
        mac, site_ref = dev.get("mac") or "", dev.get("site_ref") or ""
        poll = max(3, settings["poll_interval"])
        try:
            before = await client.firmware_status(site_id, device_id, mac, site_ref)
        except UnifiError as exc:
            rl.error(f"{name}: Gerät nicht abrufbar – {exc}")
            return False
        current = before["current"] or "?"
        if before["available"] is False:
            rl.ok(f"{name}: Firmware {current} ist aktuell – kein Update nötig")
            return True
        if before["available"] is None:
            rl.warn(f"{name}: Update-Status nicht ermittelbar (Firmware {current}) – Update wird trotzdem angestoßen")
        else:
            rl.info(f"{name}: Update verfügbar {current} → {before['target'] or 'neue Version'}")
        if before["state"] != "ONLINE":
            rl.warn(f"{name}: aktueller Status {before['state']} – Update wird trotzdem angestoßen")

        try:
            method = await client.upgrade(site_id, device_id, mac, site_ref)
        except UnifiError as exc:
            rl.error(f"{name}: Update konnte nicht gestartet werden – {exc}")
            return False
        rl.info(f"{name}: Update gestartet" + (" (über Legacy-API)" if method == "legacy" else ""))

        if not step.get("wait_online", True):
            return True

        timeout = int(step.get("timeout") or settings["default_update_timeout"])
        started = time.monotonic()
        seen_busy = False
        while True:
            await asyncio.sleep(poll)
            elapsed = int(time.monotonic() - started)
            try:
                now = await client.firmware_status(site_id, device_id, mac, site_ref)
            except UnifiError:
                now = {"state": "UNREACHABLE", "current": "", "available": None, "target": ""}
            if now["state"] != "ONLINE":
                if not seen_busy:
                    rl.info(f"{name}: Update läuft ({now['state']})")
                seen_busy = True
            else:
                changed = bool(now["current"]) and now["current"] != before["current"]
                if changed or (seen_busy and now["available"] is False):
                    rl.ok(f"{name}: Update abgeschlossen nach {elapsed} s – Firmware {now['current'] or '?'}")
                    return True
            if elapsed >= timeout:
                rl.error(f"{name}: Update nach {timeout} s nicht abgeschlossen "
                         f"(Status {now['state']}, Firmware {now['current'] or '?'})")
                return False

    async def _reboot_inner(self, client: UnifiClient, rl: RunLog, dev: dict, step: dict,
                            settings: dict, name: str) -> bool:
        site_id, device_id = dev["site_id"], dev["device_id"]
        poll = max(3, settings["poll_interval"])
        try:
            before = await client.device(site_id, device_id)
        except UnifiError as exc:
            rl.error(f"{name}: Gerät nicht abrufbar – {exc}")
            return False
        uptime_before = await client.device_uptime(site_id, device_id)
        state = before.get("state")
        if state and state != "ONLINE":
            rl.warn(f"{name}: aktueller Status {state} – Neustart wird trotzdem ausgelöst")

        try:
            method = await client.restart(site_id, device_id, dev.get("mac"), dev.get("site_ref"))
        except UnifiError as exc:
            rl.error(f"{name}: Neustart fehlgeschlagen – {exc}")
            return False
        rl.info(f"{name}: Neustart ausgelöst" + (" (über Legacy-API)" if method == "legacy" else ""))

        if not step.get("wait_online", True):
            return True

        timeout = int(step.get("timeout") or settings["default_timeout"])
        started = time.monotonic()
        window = min(settings["offline_window"], timeout)

        # Phase 1: make sure the device actually went down (or its uptime reset).
        went_down = False
        while time.monotonic() - started < window:
            await asyncio.sleep(poll)
            state, uptime = await self._probe(client, site_id, device_id, uptime_before is not None)
            if state != "ONLINE":
                went_down = True
                rl.info(f"{name}: offline ({state})")
                break
            if uptime_before is not None and uptime is not None and uptime < uptime_before:
                went_down = True
                rl.info(f"{name}: Neustart erkannt (Uptime zurückgesetzt)")
                break
        if not went_down:
            rl.warn(f"{name}: innerhalb von {window} s keinen Offline-Zustand beobachtet")

        # Phase 2: wait until it is back online.
        while True:
            state, _ = await self._probe(client, site_id, device_id, False)
            elapsed = int(time.monotonic() - started)
            if state == "ONLINE":
                rl.ok(f"{name}: wieder online nach {elapsed} s")
                return True
            if elapsed >= timeout:
                rl.error(f"{name}: nach {timeout} s nicht wieder online (Status {state})")
                return False
            await asyncio.sleep(poll)


async def notify(job_name: str, run_id: int, status: str, entries: list[dict], *, force: bool = False) -> None:
    settings = db.get_settings()
    url = (settings.get("webhook_url") or "").strip()
    mode = settings.get("webhook_mode", "failure")
    if not url:
        return
    if not force and (mode == "never" or (mode == "failure" and status == "success")):
        return
    text = f"UniFi Reboot Scheduler: „{job_name}“ – {STATUS_LABELS.get(status, status)} (Lauf #{run_id})"
    problems = [e["msg"] for e in entries if e.get("level") in ("error", "warn")][-5:]
    if problems:
        text += "\n" + "\n".join(f"• {p}" for p in problems)
    payload = {
        "title": "UniFi Reboot Scheduler",
        "message": text,
        "text": text,              # Slack / Mattermost / Rocket.Chat
        "content": text[:1900],    # Discord
        "status": status,
        "job": job_name,
        "run_id": run_id,
    }
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.post(url, json=payload)
        resp.raise_for_status()
