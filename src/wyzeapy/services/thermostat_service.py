#  Copyright (c) 2021. Mulliken, LLC - All Rights Reserved
#  You may use, distribute and modify this code under the terms
#  of the attached license. You should have received a copy of
#  the license with this file. If not, please write to:
#  katie@mulliken.net to receive a copy
import logging
from enum import Enum
from typing import Any, Dict, List, Optional

from .base_service import BaseService
from ..types import Device, ThermostatProps, DeviceTypes

_LOGGER = logging.getLogger(__name__)


class HVACMode(Enum):
    AUTO = "auto"
    HEAT = "heat"
    COOL = "cool"
    OFF = "off"


class FanMode(Enum):  # auto, on
    AUTO = "auto"
    ON = "on"


class TemperatureUnit(Enum):
    FAHRENHEIT = "F"
    CELSIUS = "C"


class Preset(Enum):
    HOME = "home"
    AWAY = "away"
    SLEEP = "sleep"


class HVACState(Enum):
    COOLING = "cooling"
    HEATING = "heating"
    IDLE = "idle"


class RoomSensorBattery(Enum):
    """Battery level ladder reported by Wyze room sensors.

    Field map reverse-engineered by shauntarves/wyze-sdk
    (https://github.com/shauntarves/wyze-sdk).
    """

    UNKNOWN = 0
    EMPTY = 1
    LOW = 2
    HALF = 3
    FULL = 4

    @classmethod
    def parse(cls, value: Optional[Any]) -> "RoomSensorBattery":
        try:
            return cls(int(value))
        except (TypeError, ValueError):
            return cls.UNKNOWN


class RoomSensor:
    """A Wyze room/climate sensor paired with a thermostat.

    The full picture for a single sensor is assembled from three Wyze API
    calls (see ThermostatService.get_room_sensors), merged into a single
    dict:
      raw                      — fields from /plugin/earth/get_sub_device
      raw['device_setting']    — fields from /plugin/earth/device_info/batch
                                 e.g. {'device_name': 'Office Sensor'}
      raw['device_params']     — fields from /plugin/earth/get_iot_prop/batch
                                 e.g. {'temperature': '7854', 'humidity': '24',
                                       'battery': '4', 'iot_state': '...'}

    Endpoint shapes reverse-engineered by shauntarves/wyze-sdk
    (https://github.com/shauntarves/wyze-sdk).
    """

    def __init__(self, raw: Dict[str, Any]):
        self.raw = raw
        self.mac: str = raw.get("device_id") or raw.get("mac") or ""
        self.parent_mac: str = raw.get("parent_device_id", "")

        # Live readings live under device_params (from get_iot_prop/batch).
        params = raw.get("device_params") or {}
        # Nickname lives under device_setting (from device_info/batch).
        settings = raw.get("device_setting") or {}

        # Temperature is reported as an int string in hundredths of °F.
        raw_temp = params.get("temperature")
        self.temperature: Optional[float] = (
            float(raw_temp) / 100.0 if raw_temp not in (None, "") else None
        )

        raw_hum = params.get("humidity")
        self.humidity: Optional[int] = (
            int(raw_hum) if raw_hum not in (None, "") else None
        )

        self.battery: RoomSensorBattery = RoomSensorBattery.parse(params.get("battery"))
        self.temperature_unit: str = params.get("temperature_unit", "F")

        self.nickname: str = (
            settings.get("device_name")
            or raw.get("nickname")
            or raw.get("device_name")
            or self.mac
        )

        # iot_state in props is the sensor's connectivity ('connected'/'disconnected')
        iot_state = params.get("iot_state")
        if iot_state is not None:
            self.online: bool = iot_state == "connected"
        else:
            # Fall back to top-level 'connect' / 'state' if present
            connect = raw.get("connect")
            state = str(raw.get("state", "")).lower()
            self.online = (connect == "connect") or (state == "online")

        # auto_up / manual_up / manual_down — comfort control inclusion.
        # Stored on the thermostat (sensor_using/sensor_state); we don't
        # fetch that yet, so just expose 'unknown' for now.
        self.comfort_control: str = raw.get("up") or "unknown"

    def __repr__(self) -> str:
        return (
            f"<RoomSensor {self.nickname!r} mac={self.mac} "
            f"temp={self.temperature} hum={self.humidity} "
            f"battery={self.battery.name} online={self.online}>"
        )


class Thermostat(Device):
    def __init__(self, dictionary: Dict[Any, Any]):
        super().__init__(dictionary)

        self.temp_unit: TemperatureUnit = TemperatureUnit.FAHRENHEIT
        self.cool_set_point: int = 74
        self.heat_set_point: int = 64
        self.fan_mode: FanMode = FanMode.AUTO
        self.hvac_mode: HVACMode = HVACMode.AUTO
        self.preset: Preset = Preset.HOME
        self.temperature: float = 71
        self.available: bool = True
        self.humidity: int = 50
        self.hvac_state: HVACState = HVACState.IDLE


class ThermostatService(BaseService):
    async def update(self, thermostat: Thermostat) -> Thermostat:
        properties = (await self._thermostat_get_iot_prop(thermostat))["data"]["props"]

        device_props = []
        for property in properties:
            try:
                prop = ThermostatProps(property)
                device_props.append((prop, properties[property]))
            except ValueError as e:
                _LOGGER.debug(f"{e} with value {properties[property]}")

        thermostat_props = device_props
        for prop, value in thermostat_props:
            if prop == ThermostatProps.TEMP_UNIT:
                thermostat.temp_unit = TemperatureUnit(value)
            elif prop == ThermostatProps.COOL_SP:
                thermostat.cool_set_point = int(value)
            elif prop == ThermostatProps.HEAT_SP:
                thermostat.heat_set_point = int(value)
            elif prop == ThermostatProps.FAN_MODE:
                thermostat.fan_mode = FanMode(value)
            elif prop == ThermostatProps.MODE_SYS:
                thermostat.hvac_mode = HVACMode(value)
            elif prop == ThermostatProps.CURRENT_SCENARIO:
                thermostat.preset = Preset(value)
            elif prop == ThermostatProps.TEMPERATURE:
                thermostat.temperature = float(value)
            elif prop == ThermostatProps.IOT_STATE:
                thermostat.available = value == "connected"
            elif prop == ThermostatProps.HUMIDITY:
                thermostat.humidity = int(value)
            elif prop == ThermostatProps.WORKING_STATE:
                thermostat.hvac_state = HVACState(value)

        return thermostat

    async def get_thermostats(self) -> List[Thermostat]:
        if self._devices is None:
            self._devices = await self.get_object_list()

        thermostats = [
            device for device in self._devices if device.type is DeviceTypes.THERMOSTAT
        ]

        return [Thermostat(thermostat.raw_dict) for thermostat in thermostats]

    async def set_cool_point(self, thermostat: Device, temp: int):
        await self._thermostat_set_iot_prop(thermostat, ThermostatProps.COOL_SP, temp)

    async def set_heat_point(self, thermostat: Device, temp: int):
        await self._thermostat_set_iot_prop(thermostat, ThermostatProps.HEAT_SP, temp)

    async def set_hvac_mode(self, thermostat: Device, hvac_mode: HVACMode):
        await self._thermostat_set_iot_prop(
            thermostat, ThermostatProps.MODE_SYS, hvac_mode.value
        )

    async def set_fan_mode(self, thermostat: Device, fan_mode: FanMode):
        await self._thermostat_set_iot_prop(
            thermostat, ThermostatProps.FAN_MODE, fan_mode.value
        )

    async def set_preset(self, thermostat: Thermostat, preset: Preset):
        await self._thermostat_set_iot_prop(
            thermostat, ThermostatProps.CURRENT_SCENARIO, preset.value
        )

    async def _thermostat_get_iot_prop(self, device: Device) -> Dict[Any, Any]:
        url = "https://wyze-earth-service.wyzecam.com/plugin/earth/get_iot_prop"
        keys = (
            "trigger_off_val,emheat,temperature,humidity,time2temp_val,protect_time,mode_sys,heat_sp,cool_sp,"
            "current_scenario,config_scenario,temp_unit,fan_mode,iot_state,w_city_id,w_lat,w_lon,working_state,"
            "dev_hold,dev_holdtime,asw_hold,app_version,setup_state,wiring_logic_id,save_comfort_balance,"
            "kid_lock,calibrate_humidity,calibrate_temperature,fancirc_time,query_schedule"
        )
        return await self._get_iot_prop(url, device, keys)

    async def _thermostat_set_iot_prop(
        self, device: Device, prop: ThermostatProps, value: Any
    ) -> None:
        url = (
            "https://wyze-earth-service.wyzecam.com/plugin/earth/set_iot_prop_by_topic"
        )
        return await self._set_iot_prop(url, device, prop.value, value)

    async def get_room_sensors(self, thermostat: Thermostat) -> List[RoomSensor]:
        """Fetch Wyze room sensors paired with the given thermostat, merged
        with their live readings.

        Sequence (reverse-engineered by shauntarves/wyze-sdk):
          1. /plugin/earth/get_sub_device — discover paired sensor MACs
          2. /plugin/earth/device_info/batch — fetch nicknames
          3. /plugin/earth/get_iot_prop/batch — fetch live temp/humidity/battery
        """
        # Step 1: discover
        discover = await self._thermostat_get_sub_device(thermostat)
        data = discover.get("data")
        if isinstance(data, dict):
            data = data.get("device_list") or data.get("sub_device_list") or []
        sensors_raw = list(data or [])
        if not sensors_raw:
            return []

        sensor_macs = [s["device_id"] for s in sensors_raw if s.get("device_id")]
        # The sub-devices we saw in testing report product_model "CO_TH1" and
        # parent_device_id pointing at the CO_EA1 thermostat. Use the
        # thermostat's product_model for the batch calls.
        parent_model = thermostat.product_model

        # Step 2: device info (nicknames/settings)
        try:
            info_response = await self._thermostat_get_device_info_batch(
                thermostat, sensor_macs, parent_model, keys="device_name"
            )
            info_data = info_response.get("data") or []
            if isinstance(info_data, dict):
                info_data = info_data.get("device_list") or []
            info_by_did = {
                row.get("deviceId") or row.get("device_id"): row
                for row in info_data
                if row.get("deviceId") or row.get("device_id")
            }
        except Exception as e:
            _LOGGER.debug(f"get_room_sensors: device_info/batch failed: {e}")
            info_by_did = {}

        # Step 3: live readings
        try:
            prop_response = await self._thermostat_get_iot_prop_batch(
                thermostat,
                sensor_macs,
                parent_model,
                keys="temperature,humidity,temperature_unit,battery,iot_state",
            )
            prop_data = prop_response.get("data") or []
            if isinstance(prop_data, dict):
                prop_data = prop_data.get("device_list") or []
            prop_by_did = {
                row.get("did") or row.get("device_id"): row
                for row in prop_data
                if row.get("did") or row.get("device_id")
            }
        except Exception as e:
            _LOGGER.debug(f"get_room_sensors: get_iot_prop/batch failed: {e}")
            prop_by_did = {}

        # Merge: enrich each sub-device dict with device_setting (from info)
        # and device_params (from props), matching shauntarves's merge layout.
        for s in sensors_raw:
            did = s.get("device_id")
            if did in info_by_did:
                info_row = info_by_did[did]
                s["device_setting"] = info_row.get("settings") or info_row
            if did in prop_by_did:
                prop_row = prop_by_did[did]
                # Wyze sometimes nests props under 'props', sometimes flat.
                s["device_params"] = prop_row.get("props") or prop_row

        return [RoomSensor(s) for s in sensors_raw if s]

    async def _thermostat_get_sub_device(self, device: Device) -> Dict[Any, Any]:
        """GET /plugin/earth/get_sub_device — list paired room sensors.

        Endpoint reverse-engineered by shauntarves/wyze-sdk
        (https://github.com/shauntarves/wyze-sdk). Auth/signing pattern
        mirrors _thermostat_get_iot_prop above.
        """
        url = "https://wyze-earth-service.wyzecam.com/plugin/earth/get_sub_device"
        return await self._get_iot_prop_subdevice(url, device)

    async def _thermostat_get_device_info_batch(
        self,
        thermostat: Thermostat,
        sensor_macs: List[str],
        parent_model: str,
        keys: str,
    ) -> Dict[Any, Any]:
        """GET /plugin/earth/device_info/batch — sub-device metadata."""
        url = "https://wyze-earth-service.wyzecam.com/plugin/earth/device_info/batch"
        return await self._get_device_info_batch(
            url, thermostat, sensor_macs, parent_model, keys
        )

    async def _thermostat_get_iot_prop_batch(
        self,
        thermostat: Thermostat,
        sensor_macs: List[str],
        parent_model: str,
        keys: str,
    ) -> Dict[Any, Any]:
        """GET /plugin/earth/get_iot_prop/batch — sub-device live properties."""
        url = "https://wyze-earth-service.wyzecam.com/plugin/earth/get_iot_prop/batch"
        return await self._get_iot_prop_batch(
            url, thermostat, sensor_macs, parent_model, keys
        )
