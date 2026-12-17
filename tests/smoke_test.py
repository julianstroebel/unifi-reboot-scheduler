"""End-to-end smoke test: starts the mock console and the app, then drives the REST API.

    pip install -r requirements.txt
    python tests/smoke_test.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
APP_PORT = 8099
MOCK_PORT = 9443
BASE = f"http://127.0.0.1:{APP_PORT}"
H = {"X-Requested-With": "fetch"}


def wait_for(url: str, timeout: float = 30) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            httpx.get(url, timeout=2)
            return
        except httpx.HTTPError:
            time.sleep(0.3)
    raise RuntimeError(f"{url} did not come up")


def check(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)
    print(f"  ✓ {msg}")


def unit_tests() -> None:
    from app.scheduler import convert_cron_dow

    print("Unit tests")
    check(convert_cron_dow("1-5") == "mon,tue,wed,thu,fri", "cron 1-5 = Mo-Fr")
    check(convert_cron_dow("0") == "sun" and convert_cron_dow("7") == "sun", "cron 0/7 = Sonntag")
    check(convert_cron_dow("sat,sun") == "sat,sun", "cron Namen")
    check(convert_cron_dow("*/2") == "tue,thu,sat,sun", "cron */2 (So, Di, Do, Sa)")
    check(convert_cron_dow("5-7") == "fri,sat,sun", "cron 5-7 = Fr-So")


def api_tests() -> None:
    data = tempfile.mkdtemp()
    env = {**os.environ, "DATA_DIR": data, "ADMIN_USERNAME": "admin", "ADMIN_PASSWORD": "ci-pass",
           "WEB_PORT": str(APP_PORT), "TZ": "Europe/Berlin", "MOCK_API_KEY": "test"}
    mock = subprocess.Popen([sys.executable, "-m", "uvicorn", "tools.mock_unifi:app", "--port", str(MOCK_PORT),
                             "--log-level", "warning"], cwd=ROOT, env=env)
    app = subprocess.Popen([sys.executable, "-m", "app"], cwd=ROOT, env=env)
    try:
        wait_for(f"http://127.0.0.1:{MOCK_PORT}/docs")
        wait_for(f"{BASE}/api/health")
        print("API tests")
        c = httpx.Client(base_url=BASE, timeout=30)

        check(c.get("/api/jobs").status_code == 401, "ohne Login -> 401")
        check(c.get("/", follow_redirects=False).status_code == 303, "/ leitet ohne Login auf /login")
        check(c.post("/api/login", json={"username": "admin", "password": "x"}, headers=H).status_code == 401,
              "falsches Passwort -> 401")
        check(c.post("/api/login", json={"username": "admin", "password": "ci-pass"}).status_code == 403,
              "ohne CSRF-Header -> 403")
        check(c.post("/api/login", json={"username": "admin", "password": "ci-pass"}, headers=H).status_code == 200,
              "Login ok")
        check(c.get("/").status_code == 200, "Index nach Login erreichbar")

        r = c.post("/api/consoles", json={"name": "Mock", "url": f"http://127.0.0.1:{MOCK_PORT}", "api_key": "wrong"},
                   headers=H)
        check(r.status_code == 400 and "API-Key" in r.json()["detail"], "falscher API-Key wird erkannt")
        r = c.post("/api/consoles", json={"name": "Mock", "url": f"http://127.0.0.1:{MOCK_PORT}", "api_key": "test"},
                   headers=H)
        check(r.status_code == 200, f"Konsole angelegt ({r.text[:80]})")
        console = r.json()
        check(console["api_prefix"] == "/proxy/network/integration/v1", "API-Präfix erkannt")
        check(console["key_hint"] in ("gespeichert", "…test"), "API-Key nicht im Klartext ausgegeben")

        inv = c.get("/api/devices").json()
        check(inv[0]["error"] is None and len(inv[0]["sites"][0]["devices"]) == 6, "6 Geräte gefunden")
        site = inv[0]["sites"][0]
        devs = {d["name"]: d for d in site["devices"]}

        def ref(name: str) -> dict:
            d = devs[name]
            return {"console_id": console["id"], "site_id": site["site_id"], "site_ref": site["site_ref"],
                    "device_id": d["device_id"], "name": d["name"], "mac": d["mac"], "model": d["model"]}

        s = c.get("/api/settings").json()
        s.pop("env")
        s.update(poll_interval=3, offline_window=20)
        check(c.put("/api/settings", json=s, headers=H).status_code == 200, "Einstellungen gespeichert")

        bad = c.post("/api/jobs", headers=H, json={"name": "x", "schedule": {"type": "cron", "expr": "1 2 3"},
                                                    "steps": [{"devices": [ref("AP Garten")]}]})
        check(bad.status_code == 400, "ungültiger Cron wird abgelehnt")

        job = c.post("/api/jobs", headers=H, json={
            "name": "Kette", "enabled": True,
            "schedule": {"type": "cron", "expr": "30 3 * * 1-5"},
            "steps": [
                {"devices": [ref("Core Switch")], "wait_online": True, "timeout": 90, "delay": 1},
                {"devices": [ref("AP Wohnzimmer"), ref("AP Garten")], "wait_online": True, "timeout": 90, "delay": 0},
            ],
        }).json()
        check(job.get("next_run") is not None, f"nächster Lauf berechnet: {job.get('next_run')}")
        check(job["next_run"].startswith(tuple(f"{y}-" for y in range(2024, 2100))) and "T03:30" in job["next_run"],
              "Lauf um 03:30 Ortszeit")

        weekly = c.post("/api/jobs", headers=H, json={
            "name": "Wöchentlich", "schedule": {"type": "weekly", "days": [6], "time": "04:00"},
            "steps": [{"devices": [ref("Switch Büro")]}]}).json()
        check(weekly["next_run"] is not None, "wöchentlicher Zeitplan geplant")
        r = c.post(f"/api/jobs/{weekly['id']}/enabled", json={"enabled": False}, headers=H).json()
        check(r["next_run"] is None, "deaktivierter Zeitplan hat keinen nächsten Lauf")

        run_id = c.post(f"/api/jobs/{job['id']}/run", headers=H).json()["run_id"]
        check(c.post(f"/api/jobs/{job['id']}/run", headers=H).status_code == 409, "Doppelstart verhindert")
        deadline = time.time() + 180
        while time.time() < deadline:
            run = c.get(f"/api/runs/{run_id}").json()
            if run["status"] != "running":
                break
            time.sleep(2)
        for line in run["log"]:
            print(f"      [{line['level']}] {line['msg']}")
        check(run["status"] == "success", f"Kette erfolgreich (Status {run['status']})")
        msgs = [l["msg"] for l in run["log"]]
        order = [i for i, m in enumerate(msgs) if "wieder online" in m]
        check(len(order) == 3, "alle 3 Geräte wieder online")
        check(msgs.index(next(m for m in msgs if m.startswith("Core Switch: wieder online"))) <
              msgs.index(next(m for m in msgs if m.startswith("AP Wohnzimmer: Neustart ausgelöst"))),
              "Reihenfolge eingehalten (Switch vor APs)")

        manual = c.post("/api/devices/reboot", headers=H, json={"device": ref("Gateway"), "wait_online": False}).json()
        time.sleep(2)
        run = c.get(f"/api/runs/{manual['run_id']}").json()
        check(run["status"] == "success", "manueller Einzel-Neustart")

        r = c.post("/api/jobs", headers=H, json={
            "name": "Abbruch", "schedule": {"type": "manual"},
            "steps": [{"devices": [ref("AP Obergeschoss")], "timeout": 60}]}).json()
        rid = c.post(f"/api/jobs/{r['id']}/run", headers=H).json()["run_id"]
        time.sleep(1)
        check(c.post(f"/api/runs/{rid}/cancel", headers=H).status_code == 200, "Lauf abbrechbar")
        time.sleep(1)
        check(c.get(f"/api/runs/{rid}").json()["status"] == "cancelled", "Status 'abgebrochen'")

        check(c.post("/api/logout", headers=H).status_code == 200 and c.get("/api/jobs").status_code == 401,
              "Logout beendet Session")
        print("\nAlle Tests bestanden.")
    finally:
        app.terminate()
        mock.terminate()
        app.wait(10)
        mock.wait(10)


if __name__ == "__main__":
    unit_tests()
    api_tests()
