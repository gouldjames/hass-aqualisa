"""Base entity for Aqualisa showers."""

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity

from .const import DOMAIN
from .coordinator import AqualisaCoordinator


def parse_float(live: dict, key: str) -> float | None:
    """A live value as a float, or None if it is missing or unreadable."""
    try:
        return float(live[key])
    except (KeyError, TypeError, ValueError):
        return None


class AqualisaEntity(Entity):
    """An entity of one shower, kept up to date by the coordinator.

    Every entity reads its state from the coordinator, so they all agree: the
    coordinator signals the shower's entities whenever its state may have changed.
    """

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, coordinator: AqualisaCoordinator, shower_id: int, key: str | None):
        self.coordinator = coordinator
        self.shower_id = shower_id
        self._attr_unique_id = f"aqualisa_{shower_id}_{key}" if key else f"aqualisa_{shower_id}"
        shower = coordinator.showers.get(shower_id) or {}
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, str(shower_id))},
            name=f"Aqualisa {shower.get('location', 'Shower')}",
            manufacturer="Aqualisa",
            model=shower.get("controllerPartNumber", "Smart Shower"),
            sw_version=shower.get("firmwareVersion"),
            serial_number=shower.get("serialNumber", "unknown"),
        )

    @property
    def available(self) -> bool:
        return self.coordinator.available and self.shower_id in self.coordinator.showers

    @property
    def live(self) -> dict:
        """The shower's last known live state, in push message form."""
        return self.coordinator.live_state(self.shower_id) or {}

    @property
    def settings(self) -> dict:
        """The settings HA starts this shower with."""
        return self.coordinator.settings(self.shower_id)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                self.coordinator.signal(self.shower_id),
                self._handle_coordinator_update,
            )
        )

    @callback
    def _handle_coordinator_update(self) -> None:
        self.async_write_ha_state()
