import unittest
from unittest.mock import MagicMock

from wyzeapy.crypto import olive_create_signature
from wyzeapy.exceptions import AccessTokenError
from wyzeapy.services.thermostat_service import (
    RoomSensor,
    RoomSensorBattery,
    Thermostat,
    ThermostatService,
)
from wyzeapy.types import DeviceTypes
from wyzeapy.wyze_auth_lib import Token, WyzeAuthLib

EARTH = "https://wyze-earth-service.wyzecam.com/plugin/earth"
SUB_DEVICE_URL = f"{EARTH}/get_sub_device"
INFO_BATCH_URL = f"{EARTH}/device_info/batch"
PROP_BATCH_URL = f"{EARTH}/get_iot_prop/batch"


class TestRoomSensorParsing(unittest.TestCase):
    def test_full_record(self):
        sensor = RoomSensor(
            {
                "device_id": "SENSOR1",
                "parent_device_id": "THERM123",
                "device_setting": {"device_name": "Office"},
                "device_params": {
                    "temperature": "7854",
                    "humidity": "24",
                    "battery": "4",
                    "iot_state": "connected",
                },
            }
        )
        self.assertEqual(sensor.mac, "SENSOR1")
        self.assertEqual(sensor.parent_mac, "THERM123")
        self.assertEqual(sensor.nickname, "Office")
        self.assertAlmostEqual(sensor.temperature, 78.54)
        self.assertEqual(sensor.humidity, 24)
        self.assertEqual(sensor.battery, RoomSensorBattery.FULL)
        self.assertEqual(sensor.temperature_unit, "F")
        self.assertTrue(sensor.online)

    def test_missing_readings(self):
        sensor = RoomSensor(
            {"device_id": "SENSOR2", "device_params": {"temperature": ""}}
        )
        self.assertIsNone(sensor.temperature)
        self.assertIsNone(sensor.humidity)
        self.assertEqual(sensor.battery, RoomSensorBattery.UNKNOWN)
        self.assertEqual(sensor.nickname, "SENSOR2")
        self.assertFalse(sensor.online)

    def test_battery_parse(self):
        self.assertEqual(RoomSensorBattery.parse("2"), RoomSensorBattery.LOW)
        self.assertEqual(RoomSensorBattery.parse(None), RoomSensorBattery.UNKNOWN)
        self.assertEqual(RoomSensorBattery.parse("x"), RoomSensorBattery.UNKNOWN)
        self.assertEqual(RoomSensorBattery.parse("9"), RoomSensorBattery.UNKNOWN)

    def test_online_fallback_to_connect(self):
        sensor = RoomSensor({"device_id": "S", "connect": "connect"})
        self.assertTrue(sensor.online)


class TestGetRoomSensors(unittest.IsolatedAsyncioTestCase):
    """Exercise real payload construction and signing; mock only transport."""

    async def asyncSetUp(self):
        self.auth_lib = MagicMock(spec=WyzeAuthLib)
        token = Token("test_access_token", "test_refresh_token")
        self.auth_lib.token = token
        self.auth_lib.require_token.return_value = token
        self.service = ThermostatService(auth_lib=self.auth_lib)
        self.thermostat = Thermostat(
            {
                "device_type": DeviceTypes.THERMOSTAT.value,
                "product_model": "CO_EA1",
                "mac": "THERM123",
                "nickname": "Hall Thermostat",
            }
        )
        self.responses = {
            SUB_DEVICE_URL: {
                "code": 1,
                "data": [
                    {"device_id": "S1", "parent_device_id": "THERM123"},
                    {"device_id": "S2", "parent_device_id": "THERM123"},
                ],
            },
            INFO_BATCH_URL: {
                "code": 1,
                "data": [
                    {"deviceId": "S1", "settings": {"device_name": "Office"}},
                    {"deviceId": "S2", "settings": {"device_name": "Bedroom"}},
                ],
            },
            PROP_BATCH_URL: {
                "code": 1,
                "data": [
                    {
                        "did": "S1",
                        "props": {
                            "temperature": "7012",
                            "humidity": "41",
                            "battery": "3",
                            "iot_state": "connected",
                        },
                    },
                    {
                        "did": "S2",
                        "props": {
                            "temperature": "6650",
                            "humidity": "38",
                            "battery": "1",
                            "iot_state": "disconnected",
                        },
                    },
                ],
            },
        }

        async def fake_get(url, headers=None, params=None):
            response = self.responses[url]
            if isinstance(response, Exception):
                raise response
            return response

        self.auth_lib.get.side_effect = fake_get

    async def test_merges_three_calls(self):
        sensors = await self.service.get_room_sensors(self.thermostat)

        by_mac = {s.mac: s for s in sensors}
        self.assertEqual(set(by_mac), {"S1", "S2"})
        self.assertEqual(by_mac["S1"].nickname, "Office")
        self.assertAlmostEqual(by_mac["S1"].temperature, 70.12)
        self.assertEqual(by_mac["S1"].humidity, 41)
        self.assertEqual(by_mac["S1"].battery, RoomSensorBattery.HALF)
        self.assertTrue(by_mac["S1"].online)
        self.assertEqual(by_mac["S2"].nickname, "Bedroom")
        self.assertEqual(by_mac["S2"].battery, RoomSensorBattery.EMPTY)
        self.assertFalse(by_mac["S2"].online)

    async def test_request_payloads_and_signatures(self):
        await self.service.get_room_sensors(self.thermostat)

        calls = {c.args[0]: c.kwargs for c in self.auth_lib.get.call_args_list}
        self.assertEqual(set(calls), {SUB_DEVICE_URL, INFO_BATCH_URL, PROP_BATCH_URL})

        sub = calls[SUB_DEVICE_URL]["params"]
        self.assertEqual(sub["device_id"], "THERM123")
        self.assertNotIn("keys", sub)

        info = calls[INFO_BATCH_URL]["params"]
        self.assertEqual(info["device_id"], "S1,S2")
        self.assertEqual(info["parent_device_id"], "THERM123")
        self.assertEqual(info["model"], "CO_EA1")
        self.assertEqual(info["keys"], "device_name")

        prop = calls[PROP_BATCH_URL]["params"]
        self.assertEqual(prop["did"], "S1,S2")
        self.assertEqual(prop["parent_did"], "THERM123")
        self.assertEqual(prop["model"], "CO_EA1")

        for kwargs in calls.values():
            self.assertEqual(kwargs["headers"]["access_token"], "test_access_token")
            self.assertEqual(
                kwargs["headers"]["signature2"],
                olive_create_signature(kwargs["params"], "test_access_token"),
            )

    async def test_no_sensors(self):
        self.responses[SUB_DEVICE_URL] = {"code": 1, "data": []}
        self.assertEqual(await self.service.get_room_sensors(self.thermostat), [])
        self.assertEqual(self.auth_lib.get.await_count, 1)

    async def test_dict_shaped_data(self):
        self.responses[SUB_DEVICE_URL] = {
            "code": 1,
            "data": {"device_list": [{"device_id": "S1"}]},
        }
        self.responses[PROP_BATCH_URL] = {
            "code": 1,
            "data": {"device_list": [{"did": "S1", "temperature": "7100"}]},
        }
        sensors = await self.service.get_room_sensors(self.thermostat)
        self.assertEqual(len(sensors), 1)
        self.assertAlmostEqual(sensors[0].temperature, 71.0)

    async def test_enrichment_api_error_degrades(self):
        self.responses[INFO_BATCH_URL] = {"code": 9999, "msg": "nope"}
        self.responses[PROP_BATCH_URL] = {"code": 9999, "msg": "nope"}
        sensors = await self.service.get_room_sensors(self.thermostat)
        self.assertEqual([s.mac for s in sensors], ["S1", "S2"])
        self.assertEqual(sensors[0].nickname, "S1")
        self.assertIsNone(sensors[0].temperature)

    async def test_access_token_error_propagates(self):
        self.responses[PROP_BATCH_URL] = {"code": 2001, "msg": "token expired"}
        with self.assertRaises(AccessTokenError):
            await self.service.get_room_sensors(self.thermostat)


if __name__ == "__main__":
    unittest.main()
