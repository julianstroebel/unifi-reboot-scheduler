"""Client for the official UniFi Network Integration API (API key authentication).

API keys are created on the console under
  UniFi Network -> Settings -> Control Plane -> Integrations.

Endpoints used (relative to the detected prefix):
  GET  /info
  GET  /sites
  GET  /sites/{siteId}/devices
  GET  /sites/{siteId}/devices/{deviceId}
  GET  /sites/{siteId}/devices/{deviceId}/statistics/latest
  POST /sites/{siteId}/devices/{deviceId}/actions   {"action": "RESTART" | "UPGRADE"}

If an action is not available, the legacy endpoint
  POST /api/s/{site}/cmd/devmgr {"cmd": "restart" | "upgrade", "mac": ...}
is tried as a fallback with the same API key.

Pending firmware updates are read from the device field "firmwareUpdatable" and, where
the console accepts the API key there, from the legacy GET /api/s/{site}/stat/device
("upgradable", "upgrade_to_firmware").
"""
from __future__ import annotations

from typing import Any

import httpx

# UniFi OS consoles (UDM, UCG, UX, CloudKey Gen2+, UNVR ...) serve the Network app behind
# /proxy/network, a self-hosted Network Application serves it at the root.
PREFIXES = ("/proxy/network/integration/v1", "/integration/v1")


class UnifiError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def normalize_url(url: str) -> str:
    url = url.strip().rstrip("/")
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    return url


class UnifiClient:
    def __init__(self, url: str, api_key: str, verify_ssl: bool = False,
                 prefix: str | None = None, timeout: float = 15.0):
        self.base = normalize_url(url)
        self.prefix = prefix
        self._client = httpx.AsyncClient(
            base_url=self.base,
            verify=verify_ssl,
            timeout=timeout,
            follow_redirects=False,
            headers={"X-API-KEY": api_key, "Accept": "application/json"},
        )

    async def __aenter__(self) -> "UnifiClient":
        return self

    async def __aexit__(self, *exc) -> None:
        await self._client.aclose()

    # ------------------------------------------------------------ low level
    async def _request(self, method: str, path: str, **kwargs) -> Any:
        try:
            resp = await self._client.request(method, path, **kwargs)
        except httpx.TimeoutException as exc:
            raise UnifiError("Zeitüberschreitung bei der Verbindung zur Konsole") from exc
        except httpx.ConnectError as exc:
            msg = str(exc)
            if "CERTIFICATE_VERIFY_FAILED" in msg:
                raise UnifiError("SSL-Zertifikat ungültig – 'Zertifikat prüfen' deaktivieren "
                                 "oder ein gültiges Zertifikat verwenden") from exc
            raise UnifiError(f"Verbindung fehlgeschlagen: {msg or type(exc).__name__}") from exc
        except httpx.HTTPError as exc:
            raise UnifiError(f"HTTP-Fehler: {exc or type(exc).__name__}") from exc

        if resp.status_code in (401, 403):
            raise UnifiError(f"API-Key ungültig oder ohne Berechtigung (HTTP {resp.status_code})",
                             resp.status_code)
        if resp.status_code >= 400:
            detail = resp.text.strip().replace("\n", " ")[:200]
            raise UnifiError(f"HTTP {resp.status_code}: {detail}", resp.status_code)
        if not resp.content:
            return None
        try:
            return resp.json()
        except ValueError as exc:
            raise UnifiError("Unerwartete Antwort (kein JSON) – stimmt die URL?", resp.status_code) from exc

    async def detect(self) -> dict:
        """Find the API prefix and return the /info payload."""
        last: UnifiError | None = None
        for prefix in PREFIXES:
            try:
                info = await self._request("GET", prefix + "/info")
            except UnifiError as exc:
                if exc.status in (401, 403):
                    raise
                last = exc
                continue
            if isinstance(info, dict):
                self.prefix = prefix
                return info
        raise last or UnifiError("UniFi Network Integration API nicht gefunden")

    async def _p(self) -> str:
        if not self.prefix:
            await self.detect()
        assert self.prefix
        return self.prefix

    async def _list(self, path: str) -> list[dict]:
        items: list[dict] = []
        offset = 0
        prefix = await self._p()
        while True:
            data = await self._request("GET", prefix + path, params={"offset": offset, "limit": 200})
            if isinstance(data, list):
                return data
            page = (data or {}).get("data") or []
            items.extend(page)
            offset += len(page)
            total = (data or {}).get("totalCount", offset)
            if not page or offset >= total:
                return items

    # ------------------------------------------------------------ API
    async def sites(self) -> list[dict]:
        return await self._list("/sites")

    async def devices(self, site_id: str) -> list[dict]:
        return await self._list(f"/sites/{site_id}/devices")

    async def device(self, site_id: str, device_id: str) -> dict:
        prefix = await self._p()
        return await self._request("GET", f"{prefix}/sites/{site_id}/devices/{device_id}") or {}

    async def device_uptime(self, site_id: str, device_id: str) -> int | None:
        prefix = await self._p()
        try:
            stats = await self._request(
                "GET", f"{prefix}/sites/{site_id}/devices/{device_id}/statistics/latest")
        except UnifiError:
            return None
        value = (stats or {}).get("uptimeSec")
        return int(value) if isinstance(value, (int, float)) else None

    async def restart(self, site_id: str, device_id: str,
                      mac: str | None = None, site_ref: str | None = None) -> str:
        return await self._device_action(site_id, device_id, "RESTART", "restart", mac, site_ref)

    async def upgrade(self, site_id: str, device_id: str,
                      mac: str | None = None, site_ref: str | None = None) -> str:
        """Start the firmware update to the version the controller offers."""
        return await self._device_action(site_id, device_id, "UPGRADE", "upgrade", mac, site_ref)

    async def _legacy_base(self) -> str:
        prefix = await self._p()
        return "/proxy/network/api" if prefix.startswith("/proxy") else "/api"

    async def _device_action(self, site_id: str, device_id: str, action: str, legacy_cmd: str,
                             mac: str | None, site_ref: str | None) -> str:
        prefix = await self._p()
        try:
            await self._request("POST", f"{prefix}/sites/{site_id}/devices/{device_id}/actions",
                                json={"action": action})
            return "integration"
        except UnifiError as exc:
            if exc.status not in (400, 404, 405, 422) or not mac or not site_ref:
                raise
            first = exc
        try:
            await self._request("POST", f"{await self._legacy_base()}/s/{site_ref}/cmd/devmgr",
                                json={"cmd": legacy_cmd, "mac": mac.lower()})
        except UnifiError as exc:
            raise UnifiError(f"Aktion {action} nicht unterstützt (Integration-API: {first}; "
                             f"Legacy-API: {exc})", exc.status) from exc
        return "legacy"

    async def legacy_devices(self, site_ref: str) -> dict[str, dict] | None:
        """Legacy device records keyed by lower-case MAC, or None if not accessible."""
        if not site_ref:
            return None
        try:
            data = await self._request("GET", f"{await self._legacy_base()}/s/{site_ref}/stat/device")
        except UnifiError:
            return None
        items = data.get("data") if isinstance(data, dict) else None
        if not isinstance(items, list):
            return None
        return {str(d.get("mac", "")).lower(): d for d in items if isinstance(d, dict)}

    async def firmware_status(self, site_id: str, device_id: str, mac: str = "",
                              site_ref: str = "") -> dict:
        """Current state, firmware and whether an update is pending (True/False/None = unknown)."""
        dev = await self.device(site_id, device_id)
        status = {
            "state": dev.get("state") or "UNKNOWN",
            "current": dev.get("firmwareVersion") or "",
            "available": dev.get("firmwareUpdatable") if isinstance(dev.get("firmwareUpdatable"), bool) else None,
            "target": "",
        }
        legacy = await self.legacy_devices(site_ref) if mac else None
        merge_legacy(status, (legacy or {}).get(mac.lower()))
        return status


def merge_legacy(status: dict, legacy: dict | None) -> None:
    """Complete update information from a legacy device record."""
    if not legacy:
        return
    if status.get("available") is None and isinstance(legacy.get("upgradable"), bool):
        status["available"] = legacy["upgradable"]
    if status.get("available") and legacy.get("upgrade_to_firmware"):
        status["target"] = str(legacy["upgrade_to_firmware"])
    if not status.get("current") and legacy.get("version"):
        status["current"] = str(legacy["version"])


def device_summary(dev: dict, legacy: dict | None = None) -> dict:
    """Normalise a device record from the integration API."""
    updatable = dev.get("firmwareUpdatable")
    fw = {
        "current": dev.get("firmwareVersion") or "",
        "available": updatable if isinstance(updatable, bool) else None,
        "target": "",
    }
    merge_legacy(fw, legacy)
    return {
        "device_id": dev.get("id"),
        "name": dev.get("name") or dev.get("macAddress") or dev.get("id"),
        "model": dev.get("model") or "",
        "mac": dev.get("macAddress") or "",
        "ip": dev.get("ipAddress") or "",
        "state": dev.get("state") or "UNKNOWN",
        "firmware": fw["current"],
        "update_available": fw["available"],
        "update_to": fw["target"],
        "features": dev.get("features") or [],
    }
