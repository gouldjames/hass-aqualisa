"""Number platform for Aqualisa shower."""

from homeassistant.components.number import NumberMode, RestoreNumber
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DURATION_MAX, DURATION_MIN, SETTING_DURATION
from .coordinator import AqualisaCoordinator
from .entity import AqualisaEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up number entities."""
    coordinator: AqualisaCoordinator = entry.runtime_data
    async_add_entities(
        AqualisaDurationNumber(coordinator, shower_id) for shower_id in coordinator.showers
    )


class AqualisaDurationNumber(AqualisaEntity, RestoreNumber):
    """Max shower duration setting, kept across restarts."""

    _attr_name = "Max Duration"
    _attr_icon = "mdi:timer-outline"
    _attr_native_min_value = DURATION_MIN
    _attr_native_max_value = DURATION_MAX
    _attr_native_step = 60
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS
    _attr_mode = NumberMode.BOX

    def __init__(self, coordinator: AqualisaCoordinator, shower_id: int):
        super().__init__(coordinator, shower_id, "duration")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_number_data()
        if last is not None and last.native_value is not None:
            duration = int(last.native_value)
            if DURATION_MIN <= duration <= DURATION_MAX:
                self.settings[SETTING_DURATION] = duration

    @property
    def native_value(self) -> int:
        return self.settings[SETTING_DURATION]

    async def async_set_native_value(self, value: float) -> None:
        """Set duration."""
        await self.coordinator.async_change_settings(
            self.shower_id, {SETTING_DURATION: int(value)}
        )
