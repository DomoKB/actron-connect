"""End-to-end Home Assistant tests for Actron Connect config flow, entities, and services."""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from aiohttp import web
from aiohttp.resolver import ThreadedResolver
from aiohttp.test_utils import TestServer
from homeassistant import bootstrap, config_entries, loader
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er

from custom_components.actron_connect.const import (
    CONF_CONNECTION_MODE,
    CONF_LOCAL_HOST,
    CONF_SCAN_INTERVAL,
    CONF_ZONE_COUNT,
    CONF_ZONE_NAMES,
    DOMAIN,
    MODE_LOCAL,
)


class TestActronHomeAssistant(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.state6 = {
            "isOn": False,
            "mode": 2,
            "fanSpeed": 0,
            "setPoint": 25.0,
            "roomTemp_oC": 26.4,
            "isInESP_Mode": False,
            "fanIsCont": 0,
            "compressorActivity": 2,
            "errorCode": "",
            "enabledZones": [1, 1, 1, 0, 0, 0, 0, 0],
            "liveTimer": None,
        }
        self.writes: list[tuple[str, object]] = []

        app = web.Application()
        app.router.add_get("/1.json", self._handle_info)
        app.router.add_get("/identify.json", self._handle_info)
        app.router.add_get("/4.json", self._handle_settings)
        app.router.add_get("/5.json", self._handle_zones)
        app.router.add_get("/6.json", self._handle_state)

        self.server = TestServer(app, host="127.0.0.1")
        await self.server.start_server()
        self.addAsyncCleanup(self.server.close)
        self.host = f"{self.server.host}:{self.server.port}"

        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        (Path(temp.name) / "custom_components").symlink_to(
            Path(__file__).resolve().parents[1] / "custom_components",
            target_is_directory=True,
        )

        self.hass = HomeAssistant(temp.name)
        self.hass.config.skip_pip = True
        loader.async_setup(self.hass)
        self.hass.config_entries = config_entries.ConfigEntries(self.hass, {})
        await bootstrap.async_load_base_functionality(self.hass)

        resolver = patch(
            "homeassistant.helpers.aiohttp_client._async_get_or_create_resolver",
            return_value=ThreadedResolver(),
        )
        resolver.start()
        self.addCleanup(resolver.stop)

        await self.hass.async_start()
        self.addAsyncCleanup(self.hass.async_stop)

    async def _handle_info(self, request: web.Request) -> web.Response:
        return web.json_response(
            {
                "BlockID": "ACONNECTTEST000001",
                "Firmware": "V0.18G",
                "DeviceID": "TEST-1",
            }
        )

    async def _handle_settings(self, request: web.Request) -> web.Response:
        da = request.query.get("da")
        if da is not None:
            payload = json.loads(da)
            self.writes.append(("4.json", payload))
            if "Action-Start-Timer-Minutes" in payload:
                mins = payload["Action-Start-Timer-Minutes"]
                self.state6["liveTimer"] = (
                    None if mins is None else {"willTurnOn": not self.state6["isOn"], "inMinutes": int(mins)}
                )
            else:
                if "amOn" in payload:
                    self.state6["isOn"] = bool(payload["amOn"])
                if "tempTarget" in payload:
                    self.state6["setPoint"] = float(payload["tempTarget"])
                if "mode" in payload:
                    self.state6["mode"] = int(payload["mode"])
                if "fanSpeed" in payload:
                    self.state6["fanSpeed"] = int(payload["fanSpeed"])
            return web.json_response({"error": False, "result": None})
        return web.json_response(
            {
                "amOn": self.state6["isOn"],
                "tempTarget": self.state6["setPoint"],
                "mode": self.state6["mode"],
                "fanSpeed": self.state6["fanSpeed"],
            }
        )

    async def _handle_zones(self, request: web.Request) -> web.Response:
        da = request.query.get("da")
        if da is not None:
            payload = json.loads(da)
            self.writes.append(("5.json", payload))
            self.state6["enabledZones"] = list(payload)
            return web.json_response({"error": False, "result": None})
        return web.json_response(self.state6["enabledZones"])

    async def _handle_state(self, request: web.Request) -> web.Response:
        return web.json_response(self.state6)

    async def test_local_config_flow_entities_control_and_options(self) -> None:
        # Step 1: Choose Local LAN
        flow = await self.hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        self.assertEqual(flow["type"], FlowResultType.FORM)
        self.assertEqual(flow["step_id"], "user")

        step_local = await self.hass.config_entries.flow.async_configure(
            flow["flow_id"], {CONF_CONNECTION_MODE: MODE_LOCAL}
        )
        self.assertEqual(step_local["type"], FlowResultType.FORM)
        self.assertEqual(step_local["step_id"], "local")

        # Step 2: Configure host and 4 named zones
        created = await self.hass.config_entries.flow.async_configure(
            step_local["flow_id"],
            {
                CONF_LOCAL_HOST: self.host,
                CONF_SCAN_INTERVAL: 10,
                CONF_ZONE_COUNT: 4,
                CONF_ZONE_NAMES: "Living, Bedrooms, Kitchen, Study",
            },
        )
        self.assertEqual(created["type"], FlowResultType.CREATE_ENTRY)
        await self.hass.async_block_till_done()

        # Verify entities exist with expected states and attributes
        climate = self.hass.states.get("climate.actron_connect_main")
        self.assertIsNotNone(climate)
        self.assertEqual(climate.state, "off")
        self.assertEqual(climate.attributes["hvac_action"], "off")
        self.assertEqual(climate.attributes["control_mode"], "local")
        self.assertEqual(climate.attributes["zones_open"], 3)
        self.assertEqual(climate.attributes["zones_total"], 4)

        room = self.hass.states.get("sensor.actron_connect_room_temperature")
        self.assertIsNotNone(room)
        self.assertEqual(room.state, "26.4")

        zone4 = self.hass.states.get("switch.actron_connect_zone_4_study")
        self.assertIsNotNone(zone4)
        self.assertEqual(zone4.state, "off")
        self.assertEqual(zone4.attributes["zone_number"], 4)
        self.assertEqual(zone4.attributes["zone_name"], "Study")

        # No phantom zone 5 switch created when zone_count=4
        self.assertIsNone(self.hass.states.get("switch.actron_connect_zone_5"))

        # Test atomic climate.set_temperature with hvac_mode + temperature
        await self.hass.services.async_call(
            "climate",
            "set_temperature",
            {"entity_id": "climate.actron_connect_main", "hvac_mode": "cool", "temperature": 22.0},
            blocking=True,
        )
        await self.hass.async_block_till_done()
        climate = self.hass.states.get("climate.actron_connect_main")
        self.assertEqual(climate.state, "cool")
        self.assertEqual(climate.attributes["temperature"], 22.0)
        self.assertEqual(climate.attributes["hvac_action"], "idle")

        # Simulate compressor kicking into cooling (1) and refresh
        self.state6["compressorActivity"] = 1
        await self.hass.services.async_call(DOMAIN, "refresh", {}, blocking=True)
        await self.hass.async_block_till_done()
        self.assertEqual(
            self.hass.states.get("climate.actron_connect_main").attributes["hvac_action"],
            "cooling",
        )

        # Test zone switch toggle
        await self.hass.services.async_call(
            "switch",
            "turn_on",
            {"entity_id": "switch.actron_connect_zone_4_study"},
            blocking=True,
        )
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get("switch.actron_connect_zone_4_study").state, "on")

        # Test timer set + cancel services
        await self.hass.services.async_call(
            DOMAIN, "set_timer", {"minutes": 30}, blocking=True
        )
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get("sensor.actron_connect_timer_minutes").state, "30")

        await self.hass.services.async_call(DOMAIN, "cancel_timer", {}, blocking=True)
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get("sensor.actron_connect_timer_minutes").state, "0")

        # Test options flow updates zone count cleanly
        entry = created["result"]
        opt_init = await self.hass.config_entries.options.async_init(entry.entry_id)
        self.assertEqual(opt_init["type"], FlowResultType.FORM)
        opt_done = await self.hass.config_entries.options.async_configure(
            opt_init["flow_id"],
            {
                CONF_LOCAL_HOST: self.host,
                CONF_SCAN_INTERVAL: 15,
                CONF_ZONE_COUNT: 5,
                CONF_ZONE_NAMES: "Living, Bedrooms, Kitchen, Study, Garage",
            },
        )
        self.assertEqual(opt_done["type"], FlowResultType.CREATE_ENTRY)
        await self.hass.async_block_till_done()
        self.assertIsNotNone(self.hass.states.get("switch.actron_connect_zone_5_garage"))

        # Test lowering zone_count in options flow removes orphaned zone switches from entity_registry
        opt_reduce = await self.hass.config_entries.options.async_init(entry.entry_id)
        opt_reduced = await self.hass.config_entries.options.async_configure(
            opt_reduce["flow_id"],
            {
                CONF_LOCAL_HOST: f"http://{self.host}/6.json",
                CONF_SCAN_INTERVAL: 15,
                CONF_ZONE_COUNT: 3,
                CONF_ZONE_NAMES: "Living, Bedrooms, Kitchen",
            },
        )
        self.assertEqual(opt_reduced["type"], FlowResultType.CREATE_ENTRY)
        await self.hass.async_block_till_done()
        ent_reg = er.async_get(self.hass)
        reg_switches = [
            e.entity_id
            for e in er.async_entries_for_config_entry(ent_reg, entry.entry_id)
            if e.domain == "switch"
        ]
        self.assertEqual(len(reg_switches), 3)
        self.assertIsNone(self.hass.states.get("switch.actron_connect_zone_5_garage"))
        self.assertIsNone(self.hass.states.get("switch.actron_connect_zone_4_study"))

        # Clean unload
        self.assertTrue(await self.hass.config_entries.async_unload(entry.entry_id))


if __name__ == "__main__":
    unittest.main()
