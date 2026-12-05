"""Binary sensor platform for Aqualisa shower."""

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import KEY_LIVE_ON_OFF
from .coordinator import AqualisaCoordinator
from .entity import AqualisaEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up binary sensor entities."""
    coordinator: AqualisaCoordinator = entry.runtime_data

    entities: list[BinarySensorEntity] = []
    for shower_id in coordinator.showers:
        entities.append(AqualisaOnlineSensor(coordinator, shower_id))
        entities.append(AqualisaRunningSensor(coordinator, shower_id))

    async_add_entities(entities)


class AqualisaOnlineSensor(AqualisaEntity, BinarySensorEntity):
    """Shower online/connectivity status.

    On when a push arrived recently or lastSeen is recent. The coordinator reads
    lastSeen as UK time, whatever time zone Home Assistant's machine is set to.
    """

    _attr_name = "Online"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY

    def __init__(self, coordinator: AqualisaCoordinator, shower_id: int):
        super().__init__(coordinator, shower_id, "online")

    @property
    def is_on(self) -> bool | None:
        return self.coordinator.is_online(self.shower_id)


class AqualisaRunningSensor(AqualisaEntity, BinarySensorEntity):
    """Whether water is running, as the shower reports it."""

    _attr_name = "Running"
    _attr_device_class = BinarySensorDeviceClass.RUNNING

    def __init__(self, coordinator: AqualisaCoordinator, shower_id: int):
        super().__init__(coordinator, shower_id, "running")

    @property
    def is_on(self) -> bool | None:
        live_on = self.live.get(KEY_LIVE_ON_OFF)
        return None if live_on is None else live_on == "1"
