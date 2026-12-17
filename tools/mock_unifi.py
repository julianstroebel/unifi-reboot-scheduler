"""Minimal mock of the UniFi Network Integration API for local development.

    MOCK_API_KEY=test uvicorn tools.mock_unifi:app --port 9443

Add it in the web UI as console URL http://127.0.0.1:9443 with API key "test".
A restarted device goes OFFLINE after ~3 s and is ONLINE again after ~15 s.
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
for i, (name, model, ip) in enumerate([
    ("Gateway", "UCG-Ultra", "192.168.1.1"),
    ("Core Switch", "USW-24-PoE", "192.168.1.2"),
    ("Switch Büro", "USW-Lite-8-PoE", "192.168.1.3"),
    ("AP Wohnzimmer", "U6-Pro", "192.168.1.10"),
    ("AP Obergeschoss", "U6-Lite", "192.168.1.11"),
    ("AP Garten", "U6-Mesh", "192.168.1.12"),
]):
    did = str(uuid.uuid5(uuid.NAMESPACE_DNS, name))
    DEVICES[did] = {
        "id": did, "name": name, "model": model, "ipAddress": ip,
        "macAddress": f"aa:bb:cc:00:00:{i:02x}", "state": "ONLINE", "firmwareVersion": "7.1.66",
        "features": ["switching"] if "USW" in model else ["accessPoint"] if "U6" in model else [],
        "_restart_at": None, "_boot": BOOT,
    }

app = FastAPI()


def auth(key: str | None) -> None:
    if key != API_KEY:
        raise HTTPException(401, "unauthorized")


def state(dev: dict) -> str:
    t = dev["_restart_at"]
    if t is None:
        return "ONLINE"
    elapsed = time.time() - t
    if elapsed < 3:
        return "ONLINE"
    if elapsed < 15:
        return "OFFLINE"
    dev["_restart_at"] = None
    dev["_boot"] = t + 15
    return "ONLINE"


def public(dev: dict) -> dict:
    return {**{k: v for k, v in dev.items() if not k.startswith("_")}, "state": state(dev)}


def page(items: list) -> dict:
    return {"offset": 0, "limit": 200, "count": len(items), "totalCount": len(items), "data": items}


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
    return page([public(d) for d in DEVICES.values()])


@app.get(PREFIX + "/sites/{site_id}/devices/{device_id}")
def device(site_id: str, device_id: str, x_api_key: str | None = Header(None)):
    auth(x_api_key)
    if device_id not in DEVICES:
        raise HTTPException(404, "not found")
    return public(DEVICES[device_id])


@app.get(PREFIX + "/sites/{site_id}/devices/{device_id}/statistics/latest")
def stats(site_id: str, device_id: str, x_api_key: str | None = Header(None)):
    auth(x_api_key)
    dev = DEVICES[device_id]
    if state(dev) != "ONLINE":
        raise HTTPException(404, "offline")
    return {"uptimeSec": int(time.time() - dev["_boot"])}


@app.post(PREFIX + "/sites/{site_id}/devices/{device_id}/actions")
async def action(site_id: str, device_id: str, request: Request, x_api_key: str | None = Header(None)):
    auth(x_api_key)
    body = await request.json()
    if body.get("action") != "RESTART":
        raise HTTPException(400, "unsupported action")
    if device_id not in DEVICES:
        raise HTTPException(404, "not found")
    DEVICES[device_id]["_restart_at"] = time.time()
    return {}
