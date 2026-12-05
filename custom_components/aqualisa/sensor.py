"""Sensor platform for Aqualisa shower."""

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTemperature, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    FLOW_NAMES,
    KEY_LIVE_AT_TEMPERATURE,
    KEY_LIVE_FLOW,
    KEY_LIVE_TEMPERATURE,
    KEY_LIVE_TIME_RUN,
    KEY_REQUEST_TEMPERATURE,
)
from .coordinator import AqualisaCoordinator
from .entity import AqualisaEntity, parse_float


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up sensor entities."""
    coordinator: AqualisaCoordinator = entry.runtime_data

    entities: list[SensorEntity] = []
    for shower_id in coordinator.showers:
        entities.extend([
            AqualisaTemperatureSensor(coordinator, shower_id),
            AqualisaTargetTemperatureSensor(coordinator, shower_id),
            AqualisaFlowSensor(coordinator, shower_id),
            AqualisaRunTimeSensor(coordinator, shower_id),
            AqualisaTemperatureStateSensor(coordinator, shower_id),
        ])

    async_add_entities(entities)


class AqualisaTemperatureSensor(AqualisaEntity, SensorEntity):
    """Live water temperature sensor."""

    _attr_name = "Live Temperature"
    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS

    def __init__(self, coordinator: AqualisaCoordinator, shower_id: int):
        super().__init__(coordinator, shower_id, "live_temp")

    @property
    def native_value(self) -> float | None:
        return parse_float(self.live, KEY_LIVE_TEMPERATURE)


class AqualisaTargetTemperatureSensor(AqualisaEntity, SensorEntity):
    """Temperature the shower reports it was asked for."""

    _attr_name = "Target Temperature"
    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS

    def __init__(self, coordinator: AqualisaCoordinator, shower_id: int):
        super().__init__(coordinator, shower_id, "target_temp")

    @property
    def native_value(self) -> float | None:
        return parse_float(self.live, KEY_REQUEST_TEMPERATURE)


class AqualisaFlowSensor(AqualisaEntity, SensorEntity):
    """Flow rate sensor."""

    _attr_name = "Flow Rate"

    def __init__(self, coordinator: AqualisaCoordinator, shower_id: int):
        super().__init__(coordinator, shower_id, "flow")

    @property
    def native_value(self) -> str | None:
        flow = parse_float(self.live, KEY_LIVE_FLOW)
        if flow is None:
            return None
        return FLOW_NAMES.get(int(flow), str(int(flow)))


class AqualisaRunTimeSensor(AqualisaEntity, SensorEntity):
    """Running time sensor."""

    _attr_name = "Running Time"
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:timer"

    def __init__(self, coordinator: AqualisaCoordinator, shower_id: int):
        super().__init__(coordinator, shower_id, "run_time")

    @property
    def native_value(self) -> int | None:
        run_time = parse_float(self.live, KEY_LIVE_TIME_RUN)
        return None if run_time is None else int(run_time)


class AqualisaTemperatureStateSensor(AqualisaEntity, SensorEntity):
    """Temperature state (warming/cooling/at temperature)."""

    _attr_name = "Temperature State"
    _attr_icon = "mdi:thermometer-check"

    def __init__(self, coordinator: AqualisaCoordinator, shower_id: int):
        super().__init__(coordinator, shower_id, "temp_state")

    @property
    def native_value(self) -> str | None:
        live = self.live
        if live.get(KEY_LIVE_AT_TEMPERATURE) == "1":
            return "At Temperature"
        live_temperature = parse_float(live, KEY_LIVE_TEMPERATURE)
        requested_temperature = parse_float(live, KEY_REQUEST_TEMPERATURE)
        if live_temperature is None or requested_temperature is None:
            return None
        if live_temperature < requested_temperature:
            return "Warming"
        if live_temperature > requested_temperature:
            return "Cooling"
        return "At Temperature"
