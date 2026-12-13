"""The Train Fares integration."""

from __future__ import annotations

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import OuigoClient
from .coordinator import TrainFaresConfigEntry, TrainFaresCoordinator

PLATFORMS: list[Platform] = [Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: TrainFaresConfigEntry) -> bool:
    """Set up a route from a config entry.

    The last fares are restored from storage so the sensors have values right
    after a restart. A full refresh takes a while (one search per day watched,
    with a pause between them), so it runs in the background instead of
    delaying Home Assistant's start-up.
    """
    coordinator = TrainFaresCoordinator(hass, entry, OuigoClient(async_get_clientsession(hass)))
    entry.runtime_data = coordinator
    if not await coordinator.async_restore():
        entry.async_create_background_task(
            hass, coordinator.async_refresh(), f"train_fares refresh {entry.title}"
        )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: TrainFaresConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
