"""Select platform for Aqualisa shower."""

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import FLOW_NAME_TO_VALUE, FLOW_NAMES, SETTING_FLOW, SETTING_OUTLET
from .coordinator import AqualisaCoordinator
from .entity import AqualisaEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up select entities."""
    coordinator: AqualisaCoordinator = entry.runtime_data

    entities: list[SelectEntity] = []
    for shower_id in coordinator.showers:
        entities.append(AqualisaFlowSelect(coordinator, shower_id))
        if len(coordinator.outlets(shower_id)) > 1:
            entities.append(AqualisaOutletSelect(coordinator, shower_id))

    async_add_entities(entities)


class AqualisaFlowSelect(AqualisaEntity, SelectEntity):
    """Flow rate the shower runs at, or will start with.

    It follows the shower: after someone showers at Min from the panel it shows
    Min, and the next start from HA uses Min. Picking an option changes the
    running shower straight away.
    """

    _attr_name = "Flow Rate"
    _attr_icon = "mdi:water"
    _attr_options = list(FLOW_NAMES.values())

    def __init__(self, coordinator: AqualisaCoordinator, shower_id: int):
        super().__init__(coordinator, shower_id, "flow_select")

    @property
    def current_option(self) -> str | None:
        return FLOW_NAMES.get(self.settings[SETTING_FLOW])

    async def async_select_option(self, option: str) -> None:
        """Change flow rate."""
        await self.coordinator.async_change_settings(
            self.shower_id, {SETTING_FLOW: FLOW_NAME_TO_VALUE[option]}
        )


def outlet_name(outlet: dict) -> str:
    """The name to show for an outlet."""
    return (
        outlet.get("name")
        or outlet.get("outletType")
        or f"Outlet {outlet.get('orderNumber', '?')}"
    )


class AqualisaOutletSelect(AqualisaEntity, SelectEntity):
    """Outlet (drencher/handset/bath) the shower runs on, or will start with."""

    _attr_name = "Outlet"
    _attr_icon = "mdi:shower-head"

    def __init__(self, coordinator: AqualisaCoordinator, shower_id: int):
        super().__init__(coordinator, shower_id, "outlet_select")
        self._outlet_ids: dict[str, int] = {}
        for outlet in coordinator.outlets(shower_id):
            name = outlet_name(outlet)
            if name in self._outlet_ids:
                name = f"{name} {outlet.get('orderNumber', len(self._outlet_ids) + 1)}"
            self._outlet_ids[name] = outlet.get("outletsId")
        self._attr_options = list(self._outlet_ids)

    @property
    def current_option(self) -> str | None:
        outlet_id = self.settings[SETTING_OUTLET]
        for name, candidate in self._outlet_ids.items():
            if candidate == outlet_id:
                return name
        return None

    async def async_select_option(self, option: str) -> None:
        """Change outlet."""
        await self.coordinator.async_change_settings(
            self.shower_id, {SETTING_OUTLET: self._outlet_ids[option]}
        )
