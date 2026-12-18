"""Minimal mock of the UniFi Network Integration API for local development.

    MOCK_API_KEY=test uvicorn tools.mock_unifi:app --port 9443

Add it in the web UI as console URL http://127.0.0.1:9443 with API key "test".
A restarted device goes OFFLINE after ~3 s and is ONLINE again after ~15 s.
Some devices have a pending firmware update: UPGRADE shows UPDATING for ~6 s,
then OFFLINE until ~18 s, then the device is ONLINE with the new firmware.
The legacy API (stat/device) answers 401 to exercise the integration-only path.
"""
from __future__ import annotations

import os
import time
import uuid

from fastapi import FastAPI, Header, HTTPException, Request

API_KEY = os.environ.get("MOCK_API_KEY", "test")
PREFIX = "/proxy/network/integration/v1"
SITE = {"id": str(uuid.uuid5(uuid.NAMESPACE_DNS, "site-default")), "internalReference": "default", "name": "Default"}
BOOT = time.time() - 86400 * 12

DEVICES = {}
for i, (name, model, ip, fw, target) in enumerate([
    ("Gateway", "UCG-Ultra", "192.168.1.1", "4.1.13", None),
    ("Core Switch", "USW-24-PoE", "192.168.1.2", "7.1.66", None),
    ("Switch Büro", "USW-Lite-8-PoE", "192.168.1.3", "7.1.26", "7.1.66"),
    ("AP Wohnzimmer", "U6-Pro", "192.168.1.10", "6.6.77", "7.0.83"),
    ("AP Obergeschoss", "U6-Lite", "192.168.1.11", "7.0.83", None),
    ("AP Garten", "U6-Mesh", "192.168.1.12", "6.6.77", "7.0.83"),
]):
    did = str(uuid.uuid5(uuid.NAMESPACE_DNS, name))
    DEVICES[did] = {
        "id": did, "name": name, "model": model, "ipAddress": ip,
        "macAddress": f"aa:bb:cc:00:00:{i:02x}", "features": ["switching"] if "USW" in model else
        ["accessPoint"] if "U6" in model else [],
        "_fw": fw, "_target": target, "_restart_at": None, "_upgrade_at": None, "_boot": BOOT,
    }

app = FastAPI()


def auth(key: str | None) -> None:
    if key != API_KEY:
        raise HTTPException(401, "unauthorized")


def state(dev: dict) -> str:
    now = time.time()
    if dev["_upgrade_at"] is not None:
        elapsed = now - dev["_upgrade_at"]
        if elapsed < 6:
            return "UPDATING"
        if elapsed < 18:
            return "OFFLINE"
        dev["_upgrade_at"] = None
        dev["_fw"], dev["_target"] = dev["_target"], None
        dev["_boot"] = now
        return "ONLINE"
    if dev["_restart_at"] is not None:
        elapsed = now - dev["_restart_at"]
        if elapsed < 3:
            return "ONLINE"
        if elapsed < 15:
            return "OFFLINE"
        dev["_restart_at"] = None
        dev["_boot"] = now
    return "ONLINE"


def public(dev: dict) -> dict:
    st = state(dev)
    out = {k: v for k, v in dev.items() if not k.startswith("_")}
    out.update(state=st, firmwareVersion=dev["_fw"], firmwareUpdatable=bool(dev["_target"]))
    return out


def page(items: list) -> dict:
    return {"offset": 0, "limit": 200, "count": len(items), "totalCount": len(items), "data": items}


def get_dev(device_id: str) -> dict:
    if device_id not in DEVICES:
        raise HTTPException(404, "not found")
    return DEVICES[device_id]


@app.get(PREFIX + "/info")
def info(x_api_key: str | None = Header(None)):
    auth(x_api_key)
    return {"applicationVersion": "9.9.9-mock"}


@app.get(PREFIX + "/sites")
def sites(x_api_key: str | None = Header(None)):
    auth(x_api_key)
    return page([SITE])


@app.get(PREFIX + "/sites/{site_id}/devices")
def devices(site_id: str, x_api_key: str | None = Header(None)):
    auth(x_api_key)
    # Like some controller versions, the list omits firmware details.
    return page([{k: v for k, v in public(d).items() if k not in ("firmwareVersion", "firmwareUpdatable")}
                 for d in DEVICES.values()])


@app.get(PREFIX + "/sites/{site_id}/devices/{device_id}")
def device(site_id: str, device_id: str, x_api_key: str | None = Header(None)):
    auth(x_api_key)
    return public(get_dev(device_id))


@app.get(PREFIX + "/sites/{site_id}/devices/{device_id}/statistics/latest")
def stats(site_id: str, device_id: str, x_api_key: str | None = Header(None)):
    auth(x_api_key)
    dev = get_dev(device_id)
    if state(dev) != "ONLINE":
        raise HTTPException(404, "offline")
    return {"uptimeSec": int(time.time() - dev["_boot"])}


@app.post(PREFIX + "/sites/{site_id}/devices/{device_id}/actions")
async def action(site_id: str, device_id: str, request: Request, x_api_key: str | None = Header(None)):
    auth(x_api_key)
    body = await request.json()
    dev = get_dev(device_id)
    if body.get("action") == "RESTART":
        dev["_restart_at"] = time.time()
        return {}
    if body.get("action") == "UPGRADE":
        if not dev["_target"]:
            raise HTTPException(400, "no firmware update available")
        dev["_upgrade_at"] = time.time()
        return {}
    raise HTTPException(400, "unsupported action")


@app.get("/proxy/network/api/s/{site}/stat/device")
def legacy_devices(site: str):
    raise HTTPException(401, "legacy API requires a session")
