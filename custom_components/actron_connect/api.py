"""Actron Connect API client (Local LAN HTTP + legacy Cloud fallback)."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import time
from typing import Any, Dict, List, Optional
from urllib.parse import quote, urlsplit

import aiohttp

from .const import (
    DID_AIRCON_SETTINGS,
    DID_AIRCON_STATE,
    DID_IDENTITY,
    DID_NETWORK,
    DID_ZONE_SETTINGS,
    LOCAL_WRITE_SETTLE_SECONDS,
    MAX_ZONES,
)

_LOGGER = logging.getLogger(__name__)
_UNSET = object()


class ActronAuthError(Exception):
    """Raised when cloud authentication fails."""


class ActronConnectionError(Exception):
    """Raised when connecting to the Actron unit or cloud fails."""


_SENSITIVE_KEYS = {
    "useraccesstoken",
    "apitoken",
    "passphrase",
    "password",
    "authorization",
    "psk",
}


def redact_sensitive(value: Any) -> Any:
    """Return a copy of value with tokens and credentials redacted for safe logging."""
    if isinstance(value, dict):
        return {
            k: ("***REDACTED***" if str(k).lower() in _SENSITIVE_KEYS else redact_sensitive(v))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [redact_sensitive(item) for item in value]
    return value


def normalize_host(host: Optional[str]) -> str:
    """Normalize a user-provided hostname, IP, or pasted URL into host[:port]."""
    if not host:
        return ""
    cleaned = host.strip()
    if not cleaned:
        return ""
    if re.match(r"^https?://", cleaned, flags=re.IGNORECASE):
        parsed = urlsplit(cleaned)
        cleaned = parsed.netloc
    else:
        cleaned = cleaned.split("/", 1)[0].split("?", 1)[0]
    cleaned = cleaned.strip().rstrip("/")
    if any(ch.isspace() for ch in cleaned):
        return ""
    return cleaned


def parse_zone_names(raw: Any) -> List[str]:
    """Parse zone names from a list or comma-separated string."""
    if raw is None:
        return []
    if isinstance(raw, list):
        return [str(item).strip() for item in raw if str(item).strip()][:MAX_ZONES]
    if isinstance(raw, str):
        return [part.strip() for part in raw.split(",") if part.strip()][:MAX_ZONES]
    return []


class ActronApi:
    """HTTP client for Actron Connect local LAN HTTP and Ninja cloud endpoints."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        base_url: str = "",
        ninja_host: str = "",
        email: str = "",
        password: str = "",
        adhoc_host: str = "",
        local_host: Optional[str] = None,
        zone_names: Optional[List[str]] = None,
        zone_count: Optional[int] = None,
    ) -> None:
        self._session = session
        self.base_url = base_url.rstrip("/")
        self.ninja_host = ninja_host.strip()
        self.email = email
        self.password = password
        self.adhoc_host = normalize_host(adhoc_host)
        self.local_host = normalize_host(local_host)

        # Local LAN mode state
        self._local_lock = asyncio.Lock()
        self._local_identity: Optional[Dict[str, Any]] = None
        self._last_local_state: Dict[str, Any] = {}
        self._zone_names: List[str] = parse_zone_names(zone_names)
        self._zone_count: Optional[int] = int(zone_count) if zone_count is not None else None

        # Short-lived optimistic overlays for the ~4-6s MCU -> wall-controller serial bus sync
        self._pending_settings: Optional[Dict[str, Any]] = None
        self._pending_settings_until: float = 0.0
        self._pending_zones: Optional[List[int]] = None
        self._pending_zones_until: float = 0.0
        self._pending_timer: Any = _UNSET
        self._pending_timer_until: float = 0.0

        # Cloud mode state
        self.user_access_token: Optional[str] = None
        self.last_user: Dict[str, Any] = {}
        self.last_devices_payload: Dict[str, Any] = {}

    @property
    def is_local(self) -> bool:
        """Return True when operating directly against the local LAN module."""
        return bool(self.local_host)

    # ------------------------------------------------------------------
    # Local LAN HTTP helpers (direct http://<local_host>/*.json)
    # ------------------------------------------------------------------

    async def _local_request_json(
        self,
        path: str,
        *,
        timeout: float = 6.0,
        retries: int = 1,
    ) -> Any:
        url = f"http://{self.local_host}/{path.lstrip('/')}"
        headers = {"Accept": "application/json", "Connection": "close"}
        client_timeout = aiohttp.ClientTimeout(total=timeout)

        last_err: Optional[Exception] = None
        for attempt in range(retries + 1):
            try:
                async with self._session.get(url, headers=headers, timeout=client_timeout) as response:
                    text = await response.text()
                    if response.status != 200:
                        raise ActronConnectionError(f"HTTP {response.status} from {url}: {text[:200]}")
                    if not text.strip():
                        raise ActronConnectionError(f"Empty response from {url}")
                    return json.loads(text)
            except (
                aiohttp.ClientError,
                asyncio.TimeoutError,
                json.JSONDecodeError,
                ActronConnectionError,
            ) as err:
                last_err = err
                if attempt < retries:
                    _LOGGER.debug("Local Actron request retry (%s) after error: %s", path, err)
                    await asyncio.sleep(0.35)
                else:
                    raise ActronConnectionError(f"Local Actron request failed ({path}): {err}") from err
        raise ActronConnectionError(f"Local Actron request failed ({path}): {last_err}")

    async def _local_write_da(self, endpoint: str, data: Any) -> Dict[str, Any]:
        raw = json.dumps(data, separators=(",", ":"))
        encoded = quote(raw, safe="")
        resp = await self._local_request_json(f"{endpoint}?da={encoded}", timeout=8.0, retries=1)
        if not isinstance(resp, dict):
            raise ActronConnectionError(f"Unexpected local write response on {endpoint}: {resp}")
        if resp.get("error"):
            raise ActronConnectionError(f"Local Actron write rejected on {endpoint}: {resp}")
        _LOGGER.debug("Local Actron write OK: %s payload=%s", endpoint, raw)
        return resp

    async def _ensure_local_identity_locked(self) -> Dict[str, Any]:
        if self._local_identity is not None:
            return self._local_identity
        try:
            payload = await self._local_request_json("1.json", timeout=5.0, retries=1)
            if isinstance(payload, dict):
                self._local_identity = payload
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Optional local /1.json identity fetch skipped: %s", err)
        return self._local_identity or {}

    async def test_local_connection(self) -> Dict[str, Any]:
        """Verify local module reachability and return device metadata + live state."""
        if not self.local_host:
            raise ActronConnectionError("Local host is required")
        snapshot = await self._local_get_snapshot()
        return {
            "identity": snapshot.get("identity") or {},
            "state": snapshot.get("state") or {},
            "block_id": (snapshot.get("user") or {}).get("airconBlockId") or self.local_host,
        }

    @staticmethod
    def _extract_settings_from_state(state: Dict[str, Any]) -> Dict[str, Any]:
        set_point = state.get("setPoint")
        fan_speed = state.get("fanSpeed")
        mode = state.get("mode")
        return {
            "amOn": bool(state.get("isOn", False)),
            "tempTarget": float(set_point) if set_point is not None else 22.0,
            "fanSpeed": int(fan_speed) if fan_speed is not None else 0,
            "mode": int(mode) if mode is not None else 0,
        }

    @staticmethod
    def _extract_zones_from_state(state: Dict[str, Any]) -> List[int]:
        raw_zones = state.get("enabledZones")
        if not isinstance(raw_zones, list):
            return []
        return [1 if z else 0 for z in raw_zones]

    @staticmethod
    def _settings_converged(live: Dict[str, Any], pending: Dict[str, Any]) -> bool:
        for key, expected in pending.items():
            actual = live.get(key)
            if key == "tempTarget":
                try:
                    if actual is None or abs(float(actual) - float(expected)) >= 0.05:
                        return False
                except (TypeError, ValueError):
                    return False
            elif actual != expected:
                return False
        return True

    async def _local_get_snapshot(self) -> Dict[str, Any]:
        async with self._local_lock:
            identity = await self._ensure_local_identity_locked()
            raw_state = await self._local_request_json("6.json", timeout=6.0, retries=1)
            if not isinstance(raw_state, dict) or (
                "isOn" not in raw_state and "roomTemp_oC" not in raw_state
            ):
                raise ActronConnectionError(f"Unexpected local /6.json payload: {raw_state}")
            self._last_local_state = dict(raw_state)

            state = dict(raw_state)
            settings = self._extract_settings_from_state(state)
            zones = self._extract_zones_from_state(state)

            now = time.monotonic()

            if self._pending_settings is not None:
                if now >= self._pending_settings_until or self._settings_converged(
                    settings, self._pending_settings
                ):
                    self._pending_settings = None
                else:
                    settings.update(self._pending_settings)

            if self._pending_zones is not None:
                if now >= self._pending_zones_until or (
                    zones and zones[: len(self._pending_zones)] == self._pending_zones[: len(zones)]
                ):
                    self._pending_zones = None
                else:
                    zones = list(self._pending_zones)

            if self._pending_timer is not _UNSET:
                if now >= self._pending_timer_until:
                    self._pending_timer = _UNSET
                else:
                    live_timer = state.get("liveTimer")
                    if self._pending_timer is None:
                        if live_timer is None:
                            self._pending_timer = _UNSET
                        else:
                            state["liveTimer"] = None
                    else:
                        target_mins = int(self._pending_timer.get("inMinutes", 0))
                        if (
                            isinstance(live_timer, dict)
                            and abs(int(live_timer.get("inMinutes", -999)) - target_mins) <= 1
                        ):
                            self._pending_timer = _UNSET
                        else:
                            state["liveTimer"] = dict(self._pending_timer)

            block_id = identity.get("BlockID") or identity.get("DeviceID") or self.local_host
            if self._zone_count is not None:
                effective_zone_count = self._zone_count
            elif self._zone_names:
                effective_zone_count = len(self._zone_names)
            elif zones:
                effective_zone_count = len(zones)
            else:
                effective_zone_count = MAX_ZONES

            user = {
                "airconBlockId": block_id,
                "zones": list(self._zone_names),
                "airconZoneNumber": effective_zone_count,
                "controlMode": "local",
                "localHost": self.local_host,
            }

            return {
                "user": user,
                "devices_payload": {},
                "devices_data": {},
                "devices_by_did": {},
                "settings": settings,
                "state": state,
                "zones": zones,
                "identity": identity,
                "network": None,
                "settings_guid": f"{block_id}_0_2_{DID_AIRCON_SETTINGS}",
                "zones_guid": f"{block_id}_0_2_{DID_ZONE_SETTINGS}",
                "state_guid": f"{block_id}_0_2_{DID_AIRCON_STATE}",
                "control_mode": "local",
            }

    # ------------------------------------------------------------------
    # Legacy Cloud HTTP helpers (optional fallback)
    # ------------------------------------------------------------------

    def _basic_auth_header(self) -> Dict[str, str]:
        raw = f"{self.email}:{self.password}".encode("utf-8")
        token = base64.b64encode(raw).decode("ascii")
        return {"Authorization": f"Basic {token}"}

    async def _request_json(
        self,
        method: str,
        url: str,
        *,
        headers: Optional[Dict[str, str]] = None,
        body: Optional[Dict[str, Any]] = None,
        timeout: int = 20,
    ) -> Dict[str, Any]:
        request_headers = {"Accept": "application/json"}
        if headers:
            request_headers.update(headers)

        kwargs: Dict[str, Any] = {"headers": request_headers}
        if body is not None:
            kwargs["json"] = body
            request_headers["Content-Type"] = "application/json"

        try:
            async with self._session.request(
                method.upper(),
                url,
                timeout=aiohttp.ClientTimeout(total=timeout),
                **kwargs,
            ) as response:
                text = await response.text()
                if not text.strip():
                    return {"status_code": response.status, "raw": ""}
                try:
                    payload = json.loads(text)
                except json.JSONDecodeError:
                    payload = {"raw": text}
                if not isinstance(payload, dict):
                    payload = {"data": payload}
                payload.setdefault("status_code", response.status)
                return payload
        except Exception as err:  # noqa: BLE001
            return {"error": "client_error", "message": str(err)}

    async def login(self, force: bool = False) -> Dict[str, Any]:
        """Authenticate against /signin and cache userAccessToken."""
        if self.user_access_token and not force:
            return {"status": 200, "cached": True, "value": self.last_user}

        url = f"{self.base_url}/signin"
        response = await self._request_json("POST", url, headers=self._basic_auth_header())
        status = int(response.get("status", response.get("status_code", 0)))
        value = response.get("value")

        if status == 200 and isinstance(value, dict):
            self.last_user = value
            self.user_access_token = value.get("userAccessToken")
        else:
            _LOGGER.warning("Actron cloud login failed (status=%s): %s", status, redact_sensitive(response))
        return response

    async def test_cloud_connection(self) -> Dict[str, Any]:
        """Validate cloud credentials and return user/device info."""
        resp = await self.login(force=True)
        if resp.get("error") == "client_error":
            raise ActronConnectionError(resp.get("message", "Could not reach Actron cloud"))
        status = int(resp.get("status", resp.get("status_code", 0)))
        if status in (401, 403) or not self.user_access_token:
            raise ActronAuthError("Invalid Actron cloud credentials")
        snapshot = await self.get_snapshot()
        user = snapshot.get("user") or {}
        return {
            "user": user,
            "block_id": user.get("airconBlockId") or self.email,
        }

    async def get_app_config(self) -> Dict[str, Any]:
        return await self._request_json("GET", f"{self.base_url}/app-config")

    async def get_user(self) -> Dict[str, Any]:
        return await self._request_json("GET", f"{self.base_url}/user", headers=self._basic_auth_header())

    async def update_user_partial(self, user_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        return await self._request_json(
            "PUT",
            f"{self.base_url}/user/{user_id}",
            headers=self._basic_auth_header(),
            body=payload,
        )

    async def _ensure_token(self) -> str:
        if self.user_access_token:
            return self.user_access_token
        login_response = await self.login()
        token = (login_response.get("value") or {}).get("userAccessToken")
        if not token:
            raise ActronAuthError(f"Unable to obtain userAccessToken: {redact_sensitive(login_response)}")
        self.user_access_token = token
        return token

    async def ninja_url(self, path: str, include_token: bool = True) -> str:
        base = f"https://{self.ninja_host}/rest/v0{path}"
        if not include_token:
            return base
        token = await self._ensure_token()
        separator = "&" if "?" in base else "?"
        return f"{base}{separator}user_access_token={quote(token, safe='')}"

    async def ninja_get(self, path: str) -> Dict[str, Any]:
        return await self._request_json("GET", await self.ninja_url(path))

    async def ninja_put(self, path: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        return await self._request_json("PUT", await self.ninja_url(path), body=payload)

    async def get_devices(self) -> Dict[str, Any]:
        payload = await self.ninja_get("/devices")
        self.last_devices_payload = payload
        return payload

    @staticmethod
    def _parse_last_da(device_payload: Dict[str, Any]) -> Any:
        last_data = device_payload.get("last_data")
        if not isinstance(last_data, dict):
            return None
        da = last_data.get("DA")
        if isinstance(da, str):
            try:
                return json.loads(da)
            except json.JSONDecodeError:
                return da
        return da

    @staticmethod
    def _devices_by_did(devices_data: Dict[str, Any]) -> Dict[int, Dict[str, Any]]:
        by_did: Dict[int, Dict[str, Any]] = {}
        for guid, payload in devices_data.items():
            if not isinstance(payload, dict):
                continue
            did = payload.get("did")
            if did is None:
                continue
            try:
                did_int = int(did)
            except (TypeError, ValueError):
                continue
            payload = dict(payload)
            payload["_guid"] = guid
            by_did[did_int] = payload
        return by_did

    # ------------------------------------------------------------------
    # Public unified control API (Local LAN or Cloud)
    # ------------------------------------------------------------------

    async def get_snapshot(self) -> Dict[str, Any]:
        """Fetch a full control snapshot used by entities."""
        if self.is_local:
            return await self._local_get_snapshot()

        await self.login()

        user_resp = await self.get_user()
        if int(user_resp.get("status", user_resp.get("status_code", 0))) == 200 and isinstance(
            user_resp.get("value"), dict
        ):
            self.last_user = user_resp["value"]

        devices_resp = await self.get_devices()
        if devices_resp.get("error"):
            raise ActronConnectionError(devices_resp.get("message", str(devices_resp)))
        devices_data = devices_resp.get("data") if isinstance(devices_resp.get("data"), dict) else {}
        by_did = self._devices_by_did(devices_data)

        settings = self._parse_last_da(by_did.get(DID_AIRCON_SETTINGS, {}))
        state = self._parse_last_da(by_did.get(DID_AIRCON_STATE, {}))
        zones = self._parse_last_da(by_did.get(DID_ZONE_SETTINGS, {}))
        identity = self._parse_last_da(by_did.get(DID_IDENTITY, {}))
        network = self._parse_last_da(by_did.get(DID_NETWORK, {}))

        if not isinstance(zones, list) and isinstance(state, dict):
            maybe = state.get("enabledZones")
            if isinstance(maybe, list):
                zones = maybe

        return {
            "user": self.last_user,
            "devices_payload": devices_resp,
            "devices_data": devices_data,
            "devices_by_did": by_did,
            "settings": settings if isinstance(settings, dict) else {},
            "state": state if isinstance(state, dict) else {},
            "zones": zones if isinstance(zones, list) else [],
            "identity": identity,
            "network": network,
            "settings_guid": by_did.get(DID_AIRCON_SETTINGS, {}).get("_guid"),
            "zones_guid": by_did.get(DID_ZONE_SETTINGS, {}).get("_guid"),
            "state_guid": by_did.get(DID_AIRCON_STATE, {}).get("_guid"),
            "control_mode": "cloud",
        }

    async def emit_guid(self, guid: str, data: Any) -> Dict[str, Any]:
        if self.is_local:
            cleaned = guid.strip().removesuffix(".json")
            did_str = cleaned.rsplit("_", 1)[-1]
            try:
                did = int(did_str)
            except ValueError as err:
                raise ActronConnectionError(f"Cannot map guid '{guid}' to local endpoint DID") from err
            return await self.emit_did(did, data)
        return await self.ninja_put(f"/device/{guid}", {"DA": data})

    async def emit_did(self, did: int, data: Any) -> Dict[str, Any]:
        if self.is_local:
            if did not in (DID_AIRCON_SETTINGS, DID_ZONE_SETTINGS, DID_AIRCON_STATE, 7):
                raise ActronConnectionError(f"Local raw emit refused for protected/unsupported DID {did}")
            async with self._local_lock:
                return await self._local_write_da(f"{did}.json", data)

        snapshot = await self.get_snapshot()
        by_did = snapshot.get("devices_by_did", {})
        guid = by_did.get(did, {}).get("_guid")
        if not guid:
            return {"error": "missing_device", "message": f"Device with did={did} not found"}
        return await self.emit_guid(guid, data)

    async def set_aircon_settings(
        self,
        *,
        am_on: Optional[bool] = None,
        temp_target: Optional[float] = None,
        fan_speed: Optional[int] = None,
        mode: Optional[int] = None,
    ) -> Dict[str, Any]:
        if self.is_local:
            async with self._local_lock:
                try:
                    live_state = await self._local_request_json("6.json", timeout=6.0, retries=1)
                    if isinstance(live_state, dict):
                        self._last_local_state = dict(live_state)
                except Exception:  # noqa: BLE001
                    if not self._last_local_state:
                        raise
                payload = self._extract_settings_from_state(self._last_local_state)
                if self._pending_settings is not None and time.monotonic() < self._pending_settings_until:
                    payload.update(self._pending_settings)

                if am_on is not None:
                    payload["amOn"] = bool(am_on)
                if temp_target is not None:
                    payload["tempTarget"] = float(temp_target)
                if fan_speed is not None:
                    payload["fanSpeed"] = int(fan_speed)
                if mode is not None:
                    payload["mode"] = int(mode)

                resp = await self._local_write_da("4.json", payload)
                self._pending_settings = dict(payload)
                self._pending_settings_until = time.monotonic() + LOCAL_WRITE_SETTLE_SECONDS
                return resp

        snapshot = await self.get_snapshot()
        current = dict(snapshot.get("settings") or {})

        payload = {
            "amOn": current.get("amOn", True),
            "tempTarget": current.get("tempTarget", 22.0),
            "fanSpeed": current.get("fanSpeed", 0),
            "mode": current.get("mode", 0),
        }
        if am_on is not None:
            payload["amOn"] = bool(am_on)
        if temp_target is not None:
            payload["tempTarget"] = float(temp_target)
        if fan_speed is not None:
            payload["fanSpeed"] = int(fan_speed)
        if mode is not None:
            payload["mode"] = int(mode)

        return await self.emit_did(DID_AIRCON_SETTINGS, payload)

    async def set_zone_enabled(self, zone_index: int, enabled: bool) -> Dict[str, Any]:
        if zone_index < 0 or zone_index >= MAX_ZONES:
            return {"error": "invalid_zone", "message": f"zone index must be between 0 and {MAX_ZONES - 1}"}

        if self.is_local:
            async with self._local_lock:
                try:
                    live_state = await self._local_request_json("6.json", timeout=6.0, retries=1)
                    if isinstance(live_state, dict):
                        self._last_local_state = dict(live_state)
                except Exception:  # noqa: BLE001
                    if not self._last_local_state:
                        raise
                zones = self._extract_zones_from_state(self._last_local_state)
                if self._pending_zones is not None and time.monotonic() < self._pending_zones_until:
                    zones = list(self._pending_zones)
                if len(zones) < MAX_ZONES:
                    zones.extend([0] * (MAX_ZONES - len(zones)))
                else:
                    zones = zones[:MAX_ZONES]

                zones[zone_index] = 1 if enabled else 0
                resp = await self._local_write_da("5.json", zones)
                self._pending_zones = list(zones)
                self._pending_zones_until = time.monotonic() + LOCAL_WRITE_SETTLE_SECONDS
                return resp

        snapshot = await self.get_snapshot()
        zones = list(snapshot.get("zones") or [])
        if len(zones) <= zone_index:
            zones.extend([0] * (zone_index + 1 - len(zones)))
        zones[zone_index] = 1 if enabled else 0
        return await self.emit_did(DID_ZONE_SETTINGS, zones)

    async def set_timer(self, minutes: int) -> Dict[str, Any]:
        minutes_int = int(minutes)
        if self.is_local:
            async with self._local_lock:
                current_on = bool(self._last_local_state.get("isOn", False))
                if self._pending_settings is not None and time.monotonic() < self._pending_settings_until:
                    current_on = bool(self._pending_settings.get("amOn", current_on))
                resp = await self._local_write_da("4.json", {"Action-Start-Timer-Minutes": minutes_int})
                self._pending_timer = {"willTurnOn": not current_on, "inMinutes": minutes_int}
                self._pending_timer_until = time.monotonic() + LOCAL_WRITE_SETTLE_SECONDS
                return resp

        payload = {"Action-Start-Timer-Minutes": minutes_int}
        return await self.emit_did(DID_AIRCON_SETTINGS, payload)

    async def cancel_timer(self) -> Dict[str, Any]:
        if self.is_local:
            async with self._local_lock:
                resp = await self._local_write_da("4.json", {"Action-Start-Timer-Minutes": None})
                self._pending_timer = None
                self._pending_timer_until = time.monotonic() + LOCAL_WRITE_SETTLE_SECONDS
                return resp

        payload = {"Action-Start-Timer-Minutes": None}
        return await self.emit_did(DID_AIRCON_SETTINGS, payload)

    async def rename_zone(self, zone_index: int, name: str) -> Dict[str, Any]:
        if self.is_local:
            if zone_index < 0 or zone_index >= MAX_ZONES:
                return {"error": "invalid_zone", "message": f"zone index must be between 0 and {MAX_ZONES - 1}"}
            if len(self._zone_names) <= zone_index:
                self._zone_names.extend([""] * (zone_index + 1 - len(self._zone_names)))
            self._zone_names[zone_index] = name
            _LOGGER.info(
                "Updated local zone %d name to '%s' in memory (update integration options or YAML to persist)",
                zone_index + 1,
                name,
            )
            return {"status": "ok", "mode": "local", "zones": list(self._zone_names)}

        user_resp = await self.get_user()
        user = user_resp.get("value") if isinstance(user_resp.get("value"), dict) else {}
        user_id = user.get("_id")
        if not user_id:
            return {"error": "missing_user", "message": "Unable to load user profile"}

        zones = list(user.get("zones") or [])
        if len(zones) <= zone_index:
            zones.extend([""] * (zone_index + 1 - len(zones)))
        zones[zone_index] = name
        payload = {"_id": user_id, "zones": zones}
        return await self.update_user_partial(user_id, payload)

    async def set_zone_count(self, zone_count: int) -> Dict[str, Any]:
        if self.is_local:
            clamped = max(0, min(MAX_ZONES, int(zone_count)))
            self._zone_count = clamped
            _LOGGER.info(
                "Updated local zone_count to %d in memory (update integration options or YAML to persist)",
                clamped,
            )
            return {"status": "ok", "mode": "local", "zone_count": clamped}

        user_resp = await self.get_user()
        user = user_resp.get("value") if isinstance(user_resp.get("value"), dict) else {}
        user_id = user.get("_id")
        if not user_id:
            return {"error": "missing_user", "message": "Unable to load user profile"}
        payload = {"_id": user_id, "airconZoneNumber": int(zone_count)}
        return await self.update_user_partial(user_id, payload)

    async def adhoc_identify(self, host: Optional[str] = None) -> Dict[str, Any]:
        target = normalize_host(host) or self.local_host or self.adhoc_host
        return await self._request_json(
            "GET",
            f"http://{target}/identify.json",
            headers={"Connection": "close"},
            timeout=8,
        )

    async def adhoc_scan_wifi(self, host: Optional[str] = None) -> Dict[str, Any]:
        target = normalize_host(host) or self.local_host or self.adhoc_host
        payload = {"da": "{\"Action-Wifi-Scan\":true}"}
        query = "&".join(f"{k}={quote(v, safe='')}" for k, v in payload.items())
        return await self._request_json(
            "GET",
            f"http://{target}/3.json?{query}",
            headers={"Connection": "close"},
            timeout=10,
        )

    async def adhoc_configure_wifi(
        self,
        *,
        ssid: str,
        passphrase: str,
        proxy_ip: str = "0.0.0.0",
        proxy_port: int = 8080,
        host: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Replicates the legacy advanced setup flow against local /2.json endpoints."""
        target = normalize_host(host) or self.adhoc_host

        async def send_da(data: Dict[str, Any]) -> Dict[str, Any]:
            encoded = quote(json.dumps(data), safe="")
            return await self._request_json(
                "GET",
                f"http://{target}/2.json?da={encoded}",
                headers={"Connection": "close"},
                timeout=10,
            )

        if self.email and self.password:
            await self.login()
            token_payload = {"UserAccessToken": self.user_access_token or "", "ApiToken": ""}
            token_query = quote(json.dumps(token_payload), safe="")
            await self._request_json(
                "GET",
                f"http://{target}/identify.json?da={token_query}",
                headers={"Connection": "close"},
                timeout=10,
            )

        responses = {
            "clear": await send_da({"Action-Clear-Setting": "NULL"}),
            "ssid": await send_da({"Action-Add-Setting": {"SSID": ssid, "Passphrase": passphrase}}),
            "proxy": await send_da({"Action-Add-Setting": {"IP address": proxy_ip, "Port": int(proxy_port)}}),
            "apiUrl": await send_da({"Action-Add-Setting": {"apiUrl": self.ninja_host}}),
            "connect": await send_da({"Action-Wifi-Connect": "Connect"}),
        }
        return {"status": "ok", "responses": responses}
