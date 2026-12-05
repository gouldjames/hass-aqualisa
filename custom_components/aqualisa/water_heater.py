"""Water heater platform for Aqualisa shower."""

from typing import Any

from homeassistant.components.water_heater import (
    WaterHeaterEntity,
    WaterHeaterEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import KEY_LIVE_TEMPERATURE, SETTING_TEMPERATURE, TEMP_MAX, TEMP_MIN
from .coordinator import AqualisaCoordinator
from .entity import AqualisaEntity, parse_float

STATE_OFF = "off"
STATE_ON = "on"
OPERATION_LIST = [STATE_OFF, STATE_ON]


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up water heater entities."""
    coordinator: AqualisaCoordinator = entry.runtime_data
    async_add_entities(
        AqualisaWaterHeater(coordinator, shower_id) for shower_id in coordinator.showers
    )


class AqualisaWaterHeater(AqualisaEntity, WaterHeaterEntity):
    """Aqualisa shower as a water heater entity."""

    _attr_name = None
    _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_min_temp = TEMP_MIN
    _attr_max_temp = TEMP_MAX
    _attr_supported_features = (
        WaterHeaterEntityFeature.TARGET_TEMPERATURE
        | WaterHeaterEntityFeature.OPERATION_MODE
        | WaterHeaterEntityFeature.ON_OFF
    )
    _attr_operation_list = OPERATION_LIST

    def __init__(self, coordinator: AqualisaCoordinator, shower_id: int):
        super().__init__(coordinator, shower_id, None)

    @property
    def current_operation(self) -> str:
        return STATE_ON if self.coordinator.is_running(self.shower_id) else STATE_OFF

    @property
    def target_temperature(self) -> float:
        return self.settings[SETTING_TEMPERATURE]

    @property
    def current_temperature(self) -> float | None:
        return parse_float(self.live, KEY_LIVE_TEMPERATURE)

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set target temperature, and send it to the shower if it is running."""
        temperature = kwargs.get(ATTR_TEMPERATURE)
        if temperature is None:
            return
        # Home Assistant does not check a water heater's range itself, so an
        # automation could otherwise ask the shower for any temperature.
        if not TEMP_MIN <= temperature <= TEMP_MAX:
            raise ServiceValidationError(
                f"{temperature} °C is outside the shower's range of {TEMP_MIN}–{TEMP_MAX} °C"
            )
        await self.coordinator.async_change_settings(
            self.shower_id, {SETTING_TEMPERATURE: float(temperature)}
        )

    async def async_set_operation_mode(self, operation_mode: str) -> None:
        """Set operation mode (on/off)."""
        if operation_mode == STATE_ON:
            await self.async_turn_on()
        else:
            await self.async_turn_off()

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on the shower."""
        await self.coordinator.async_start(self.shower_id)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off the shower."""
        await self.coordinator.async_stop(self.shower_id)
