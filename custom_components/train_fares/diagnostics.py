"""Diagnostics for Train Fares."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant

from .coordinator import TrainFaresConfigEntry, journey_as_dict


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: TrainFaresConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry (no personal data or tokens are stored)."""
    coordinator = entry.runtime_data
    return {
        "entry": {"title": entry.title, "data": dict(entry.data), "options": dict(entry.options)},
        "last_update_success": coordinator.last_update_success,
        "updated_at": coordinator.updated_at.isoformat() if coordinator.updated_at else None,
        "last_errors": coordinator.last_errors,
        "renfe_from": {d.isoformat(): p for d, p in coordinator.renfe_from.items()},
        "fares": {
            day.isoformat(): [journey_as_dict(j) for j in journeys]
            for day, journeys in (coordinator.data or {}).items()
        },
    }
