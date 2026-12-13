"""Fare sensors: cheapest of the period and cheapest of each watched weekday."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .api import Journey
from .const import ATTRIBUTION, DOMAIN, MANUFACTURER, WEBSITE
from .coordinator import TrainFaresConfigEntry, TrainFaresCoordinator

PARALLEL_UPDATES = 0

WEEKDAY_KEYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]

# Trains that already left drop out of the sensors without waiting for the
# next search (every 12 h): the state is recalculated this often.
RECALCULATE_INTERVAL = timedelta(minutes=15)


def _train_attrs(coordinator: TrainFaresCoordinator, journey: Journey) -> dict[str, Any]:
    return {
        "date": journey.service_date.isoformat(),
        "operator": journey.operator,
        "departure": journey.departure.strftime("%H:%M"),
        "arrival": journey.arrival.strftime("%H:%M"),
        "duration": f"{journey.minutes // 60}h{journey.minutes % 60:02d}",
        "minutes": journey.minutes,
        "train": journey.train,
        "price": journey.price,
        "fast": coordinator.is_fast(journey),
    }


def _cheapest(journeys: list[Journey]) -> Journey | None:
    """Cheapest train with seats; the earliest one wins a tie."""
    priced = [j for j in journeys if j.price is not None]
    return min(priced, key=lambda j: (j.price, j.departure), default=None)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TrainFaresConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create the sensors and drop the ones of weekdays no longer watched."""
    coordinator = entry.runtime_data
    entities: list[TrainFaresSensor] = [
        CheapestSensor(coordinator, fast_only=False),
        CheapestSensor(coordinator, fast_only=True),
        *(WeekdaySensor(coordinator, weekday) for weekday in coordinator.weekdays),
    ]

    registry = er.async_get(hass)
    wanted = {entity.unique_id for entity in entities}
    for reg_entry in er.async_entries_for_config_entry(registry, entry.entry_id):
        if reg_entry.unique_id not in wanted:
            registry.async_remove(reg_entry.entity_id)

    async_add_entities(entities)


class TrainFaresSensor(CoordinatorEntity[TrainFaresCoordinator], SensorEntity):
    """Base class: one fare in euros for one route."""

    _attr_has_entity_name = True
    _attr_attribution = ATTRIBUTION
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_native_unit_of_measurement = "EUR"
    _attr_suggested_display_precision = 2
    _attr_icon = "mdi:train"

    def __init__(self, coordinator: TrainFaresCoordinator, key: str) -> None:
        super().__init__(coordinator)
        entry = coordinator.config_entry
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer=MANUFACTURER,
            model="Ruta",
            entry_type=DeviceEntryType.SERVICE,
            configuration_url=WEBSITE,
        )

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            async_track_time_interval(self.hass, self._async_recalculate, RECALCULATE_INTERVAL)
        )

    async def _async_recalculate(self, _now: datetime) -> None:
        self.async_write_ha_state()

    @property
    def _fares(self) -> dict[date, list[Journey]]:
        """Fares of the trains that have not left yet, by day (days without any skipped)."""
        now = dt_util.now()
        fares = {
            day: [j for j in journeys if j.departure > now]
            for day, journeys in (self.coordinator.data or {}).items()
        }
        return {day: journeys for day, journeys in sorted(fares.items()) if journeys}

    @property
    def _journey(self) -> Journey | None:
        raise NotImplementedError

    @property
    def available(self) -> bool:
        # Keep showing the last fares known when a refresh fails: they are
        # still useful, and ``updated_at`` tells how old they are.
        return self.coordinator.data is not None and self._journey is not None

    @property
    def native_value(self) -> float | None:
        journey = self._journey
        return journey.price if journey else None


class CheapestSensor(TrainFaresSensor):
    """Cheapest fare of every watched day (optionally only fast trains)."""

    # The full table is useful for cards, not worth keeping in the history.
    _unrecorded_attributes = frozenset({"journeys", "renfe_from"})

    def __init__(self, coordinator: TrainFaresCoordinator, *, fast_only: bool) -> None:
        super().__init__(coordinator, "cheapest_fast" if fast_only else "cheapest")
        self._fast_only = fast_only

    @property
    def _journey(self) -> Journey | None:
        journeys = [j for day in self._fares.values() for j in day]
        if self._fast_only:
            journeys = [j for j in journeys if self.coordinator.is_fast(j)]
        return _cheapest(journeys)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        journey = self._journey
        if journey is None:
            return None
        attrs = _train_attrs(self.coordinator, journey)
        updated = self.coordinator.updated_at
        attrs["updated_at"] = updated.isoformat() if updated else None
        if not self._fast_only:
            today = dt_util.now().date()
            attrs["renfe_from"] = {
                d.isoformat(): p
                for d, p in sorted(self.coordinator.renfe_from.items())
                if d >= today
            }
            attrs["journeys"] = [
                _train_attrs(self.coordinator, j) for day in self._fares.values() for j in day
            ]
        return attrs


class WeekdaySensor(TrainFaresSensor):
    """Cheapest fare on the next date of one weekday, with every train listed."""

    def __init__(self, coordinator: TrainFaresCoordinator, weekday: int) -> None:
        super().__init__(coordinator, f"next_{WEEKDAY_KEYS[weekday]}")
        self._weekday = weekday

    @property
    def _day(self) -> date | None:
        return next((d for d in self._fares if d.weekday() == self._weekday), None)

    @property
    def _journey(self) -> Journey | None:
        day = self._day
        return _cheapest(self._fares[day]) if day else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        day, journey = self._day, self._journey
        if day is None or journey is None:
            return None
        journeys = self._fares[day]
        fast = _cheapest([j for j in journeys if self.coordinator.is_fast(j)])
        return {
            # The cheapest train of the day, then the cheapest fast one.
            **_train_attrs(self.coordinator, journey),
            "cheapest_fast_price": fast.price if fast else None,
            "cheapest_fast_departure": fast.departure.strftime("%H:%M") if fast else None,
            # Renfe's new sales system only gives the cheapest fare of the day.
            "renfe_from_price": self.coordinator.renfe_from.get(day),
            "trains": [_train_attrs(self.coordinator, j) for j in journeys],
        }
