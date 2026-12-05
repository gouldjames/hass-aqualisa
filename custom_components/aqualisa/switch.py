"""Switch platform for Aqualisa shower."""

from typing import Any

from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import AqualisaCoordinator
from .entity import AqualisaEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up switch entities."""
    coordinator: AqualisaCoordinator = entry.runtime_data
    async_add_entities(
        AqualisaShowerSwitch(coordinator, shower_id) for shower_id in coordinator.showers
    )


class AqualisaShowerSwitch(AqualisaEntity, SwitchEntity):
    """Simple on/off switch for the Aqualisa shower.

    It starts the shower with the same flow, outlet, temperature and duration as
    the water heater: the ones the selects, the number and the water heater show.
    """

    _attr_name = "Shower"
    _attr_icon = "mdi:shower-head"
    _attr_device_class = SwitchDeviceClass.SWITCH

    def __init__(self, coordinator: AqualisaCoordinator, shower_id: int):
        super().__init__(coordinator, shower_id, "switch")

    @property
    def is_on(self) -> bool:
        return self.coordinator.is_running(self.shower_id)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on the shower."""
        await self.coordinator.async_start(self.shower_id)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off the shower."""
        await self.coordinator.async_stop(self.shower_id)
