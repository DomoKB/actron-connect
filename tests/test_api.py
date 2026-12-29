"""Unit tests for ActronApi local LAN mode."""

from __future__ import annotations

import json
import unittest
from urllib.parse import unquote

from custom_components.actron_connect.api import (
    ActronApi,
    ActronConnectionError,
    normalize_host,
    parse_zone_names,
    redact_sensitive,
)


class _FakeResponse:
    def __init__(self, status: int, payload) -> None:
        self.status = status
        self._payload = payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def text(self) -> str:
        return json.dumps(self._payload)


class _FakeSession:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.state6 = {
            "isOn": False,
            "mode": 2,
            "fanSpeed": 0,
            "setPoint": 24.0,
            "roomTemp_oC": 25.2,
            "isInESP_Mode": False,
            "fanIsCont": 0,
            "compressorActivity": 2,
            "errorCode": "",
            "enabledZones": [1, 1, 0, 0, 0, 0, 0, 0],
            "liveTimer": None,
        }
        self.fail_next = False

    def get(self, url: str, headers=None, timeout=None):
        self.calls.append(url)
        if self.fail_next:
            self.fail_next = False
            return _FakeResponse(500, {"error": True})
        if "/1.json" in url:
            return _FakeResponse(
                200,
                {"BlockID": "ACONNECT000000000001", "Firmware": "V0.18G"},
            )
        if "/6.json" in url:
            return _FakeResponse(200, dict(self.state6))
        if "?da=" in url:
            return _FakeResponse(200, {"error": False, "result": None})
        return _FakeResponse(404, {})


class TestActronApiLocal(unittest.IsolatedAsyncioTestCase):
    def test_helpers(self) -> None:
        self.assertEqual(normalize_host("http://192.168.1.50/"), "192.168.1.50")
        self.assertEqual(normalize_host("http://192.168.1.50/6.json"), "192.168.1.50")
        self.assertEqual(normalize_host("192.168.1.50/identify.json?foo=1"), "192.168.1.50")
        self.assertEqual(normalize_host("HTTPS://actron.local:8080/6.json"), "actron.local:8080")
        self.assertEqual(normalize_host("bad host with spaces"), "")
        self.assertEqual(parse_zone_names("Living, Bedrooms, , Kitchen"), ["Living", "Bedrooms", "Kitchen"])
        self.assertEqual(parse_zone_names(["Zone A", " Zone B "]), ["Zone A", "Zone B"])
        self.assertEqual(parse_zone_names(None), [])

        redacted = redact_sensitive(
            {
                "status": 401,
                "value": {"userAccessToken": "secret-token", "nested": [{"Passphrase": "wifi-pw"}]},
                "ApiToken": "abc",
                "safe": "visible",
            }
        )
        self.assertEqual(redacted["value"]["userAccessToken"], "***REDACTED***")
        self.assertEqual(redacted["value"]["nested"][0]["Passphrase"], "***REDACTED***")
        self.assertEqual(redacted["ApiToken"], "***REDACTED***")
        self.assertEqual(redacted["safe"], "visible")

    async def test_local_snapshot_and_rapid_settings_coalescing(self) -> None:
        session = _FakeSession()
        api = ActronApi(
            session=session,
            local_host="http://192.168.1.50/",
            zone_names=["Living", "Bedrooms", "Kitchen", "Study"],
            zone_count=4,
        )
        self.assertTrue(api.is_local)
        self.assertEqual(api.local_host, "192.168.1.50")

        snap = await api.get_snapshot()
        self.assertEqual(snap["control_mode"], "local")
        self.assertEqual(snap["settings"], {"amOn": False, "tempTarget": 24.0, "fanSpeed": 0, "mode": 2})
        self.assertEqual(snap["zones"], [1, 1, 0, 0, 0, 0, 0, 0])
        self.assertEqual(snap["user"]["airconBlockId"], "ACONNECT000000000001")
        self.assertEqual(snap["user"]["airconZoneNumber"], 4)

        # Rapid sequential writes while /6.json lags behind the indoor wall controller
        await api.set_aircon_settings(am_on=True, mode=2)
        await api.set_aircon_settings(temp_target=22.0)

        last_write = session.calls[-1]
        self.assertIn("4.json?da=", last_write)
        sent = json.loads(unquote(last_write.split("?da=")[1]))
        self.assertEqual(sent, {"amOn": True, "tempTarget": 22.0, "fanSpeed": 0, "mode": 2})

        # Immediate poll reflects pending state without snap-back
        snap_pending = await api.get_snapshot()
        self.assertEqual(
            snap_pending["settings"],
            {"amOn": True, "tempTarget": 22.0, "fanSpeed": 0, "mode": 2},
        )

        # Once /6.json converges, pending overlay clears
        session.state6.update({"isOn": True, "setPoint": 22.0})
        snap_converged = await api.get_snapshot()
        self.assertIsNone(api._pending_settings)
        self.assertEqual(snap_converged["settings"]["tempTarget"], 22.0)

        # Never touch /2.json (contains Wi-Fi PSK and tokens)
        self.assertTrue(all("/2.json" not in url for url in session.calls))

    async def test_rapid_zone_toggles_and_timers(self) -> None:
        session = _FakeSession()
        api = ActronApi(session=session, local_host="192.168.1.50", zone_count=4)
        await api.get_snapshot()

        # Two rapid zone writes must coalesce without clobbering
        await api.set_zone_enabled(0, False)
        await api.set_zone_enabled(3, True)
        sent_zones = json.loads(unquote(session.calls[-1].split("?da=")[1]))
        self.assertEqual(sent_zones, [0, 1, 0, 1, 0, 0, 0, 0])

        snap_z = await api.get_snapshot()
        self.assertEqual(snap_z["zones"], [0, 1, 0, 1, 0, 0, 0, 0])

        # Timer set + cancel
        await api.set_timer(30)
        sent_timer = json.loads(unquote(session.calls[-1].split("?da=")[1]))
        self.assertEqual(sent_timer, {"Action-Start-Timer-Minutes": 30})
        snap_t = await api.get_snapshot()
        self.assertEqual(snap_t["state"]["liveTimer"], {"willTurnOn": True, "inMinutes": 30})

        await api.cancel_timer()
        sent_cancel = json.loads(unquote(session.calls[-1].split("?da=")[1]))
        self.assertEqual(sent_cancel, {"Action-Start-Timer-Minutes": None})
        snap_c = await api.get_snapshot()
        self.assertIsNone(snap_c["state"]["liveTimer"])

    async def test_local_retry_and_protected_did(self) -> None:
        session = _FakeSession()
        api = ActronApi(session=session, local_host="192.168.1.50")
        session.fail_next = True
        # First call fails on 1.json (optional) or retries cleanly on 6.json
        snap = await api.get_snapshot()
        self.assertIn("state", snap)

        with self.assertRaises(ActronConnectionError):
            await api.emit_did(2, {"should": "fail"})


if __name__ == "__main__":
    unittest.main()
