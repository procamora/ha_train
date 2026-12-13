"""Data update coordinator for Train Fares."""

from __future__ import annotations

from datetime import date, datetime, timedelta
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import OPERATOR_OUIGO, Journey, OuigoClient, OuigoError
from .const import (
    CONF_DESTINATION,
    CONF_DESTINATION_NAME,
    CONF_FAST_MINUTES,
    CONF_ORIGIN,
    CONF_ORIGIN_NAME,
    CONF_WEEKDAYS,
    CONF_WEEKS,
    DATA_VERSION,
    DEFAULT_FAST_MINUTES,
    DEFAULT_WEEKDAYS,
    DEFAULT_WEEKS,
    DOMAIN,
    EVENT_PRICE_DROP,
    STORAGE_VERSION,
    UPDATE_INTERVAL,
)
from .renfe import RenfeClient, RenfeError, renfe_station

_LOGGER = logging.getLogger(__name__)

type TrainFaresConfigEntry = ConfigEntry[TrainFaresCoordinator]

type FaresByDay = dict[date, list[Journey]]


def journey_as_dict(journey: Journey) -> dict[str, Any]:
    """Serialize a journey for storage and diagnostics."""
    return {
        "operator": journey.operator,
        "service_date": journey.service_date.isoformat(),
        "train": journey.train,
        "departure": journey.departure.isoformat(),
        "arrival": journey.arrival.isoformat(),
        "origin_name": journey.origin_name,
        "destination_name": journey.destination_name,
        "direct": journey.direct,
        "price": journey.price,
    }


def journey_from_dict(data: dict[str, Any]) -> Journey:
    """Rebuild a journey saved with :func:`journey_as_dict`."""
    return Journey(
        # Fares saved before the operator was added are all OUIGO.
        operator=data.get("operator", OPERATOR_OUIGO),
        service_date=date.fromisoformat(data["service_date"]),
        train=data["train"],
        departure=datetime.fromisoformat(data["departure"]),
        arrival=datetime.fromisoformat(data["arrival"]),
        origin_name=data["origin_name"],
        destination_name=data["destination_name"],
        direct=data["direct"],
        price=data["price"],
    )


class TrainFaresCoordinator(DataUpdateCoordinator[FaresByDay]):
    """Fetch the fares of every watched day of one route."""

    config_entry: TrainFaresConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: TrainFaresConfigEntry,
        client: OuigoClient,
        renfe_client: RenfeClient | None = None,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN}_{config_entry.entry_id}",
            update_interval=UPDATE_INTERVAL,
        )
        self.client = client
        self.renfe_client = renfe_client
        route = config_entry.data
        self._renfe_route = (
            renfe_station(route[CONF_ORIGIN], route.get(CONF_ORIGIN_NAME, "")),
            renfe_station(route[CONF_DESTINATION], route.get(CONF_DESTINATION_NAME, "")),
        )
        self.renfe_from: dict[date, float] = {}
        """Cheapest Renfe fare of the days its new system sells (no trains)."""
        self.last_errors: list[str] = []
        self.updated_at: datetime | None = None
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{config_entry.entry_id}"
        )

    @property
    def weekdays(self) -> list[int]:
        return sorted(
            int(d) for d in self.config_entry.options.get(CONF_WEEKDAYS, DEFAULT_WEEKDAYS)
        )

    @property
    def fast_minutes(self) -> int:
        return int(self.config_entry.options.get(CONF_FAST_MINUTES, DEFAULT_FAST_MINUTES))

    @property
    def _signature(self) -> dict[str, Any]:
        """What the saved fares depend on: data version and search options."""
        options = self.config_entry.options
        return {
            "version": DATA_VERSION,
            "weekdays": sorted(options.get(CONF_WEEKDAYS, DEFAULT_WEEKDAYS)),
            "weeks": int(options.get(CONF_WEEKS, DEFAULT_WEEKS)),
        }

    def is_fast(self, journey: Journey) -> bool:
        """Train that takes the configured limit or less (all trains are direct)."""
        return journey.minutes <= self.fast_minutes

    def watched_days(self) -> list[date]:
        """Days of the chosen weekdays from today on, for the chosen weeks."""
        today = dt_util.now().date()
        weeks = int(self.config_entry.options.get(CONF_WEEKS, DEFAULT_WEEKS))
        wanted = set(self.weekdays)
        days = (today + timedelta(days=n) for n in range(weeks * 7))
        return [day for day in days if day.weekday() in wanted]

    async def async_restore(self) -> bool:
        """Load the last fares saved; return True if they are recent enough."""
        stored = await self._store.async_load()
        if not stored:
            return False
        today = dt_util.now().date()
        data: FaresByDay = {}
        for raw_day, journeys in stored.get("fares", {}).items():
            day = date.fromisoformat(raw_day)
            if day >= today:
                data[day] = [journey_from_dict(j) for j in journeys]
        self.renfe_from = {
            date.fromisoformat(d): price
            for d, price in stored.get("renfe_from", {}).items()
            if date.fromisoformat(d) >= today
        }
        self.updated_at = dt_util.parse_datetime(stored.get("updated_at", ""))
        self.async_set_updated_data(data)
        if stored.get("signature") != self._signature:
            # Saved with another version or other options: refresh now.
            return False
        return self.updated_at is not None and dt_util.utcnow() - self.updated_at < UPDATE_INTERVAL

    async def _async_update_data(self) -> FaresByDay:
        """Search OUIGO and Renfe; if one fails, keep its last fares."""
        route, days, old = self.config_entry.data, self.watched_days(), self.data or {}
        errors: list[str] = []

        ouigo: FaresByDay | None = None
        try:
            ouigo = await self.client.async_search_days(
                route[CONF_ORIGIN], route[CONF_DESTINATION], days
            )
        except OuigoError as err:
            errors.append(f"OUIGO: {err}")

        renfe = None
        origin, destination = self._renfe_route
        if self.renfe_client and origin and destination:
            try:
                renfe = await self.renfe_client.async_fetch(origin, destination, days)
            except RenfeError as err:
                errors.append(f"Renfe: {err}")
            else:
                self.renfe_from = renfe.from_price

        self.last_errors = errors
        if ouigo is None and renfe is None:
            raise UpdateFailed("; ".join(errors))
        for error in errors:
            _LOGGER.warning("%s: %s (keeping its last fares)", self.config_entry.title, error)

        fares: FaresByDay = {}
        for day in days:
            if ouigo is not None:
                own = ouigo.get(day, [])
            else:
                own = [j for j in old.get(day, []) if j.operator == OPERATOR_OUIGO]
            if renfe is not None:
                others = renfe.journeys.get(day, [])
            else:
                others = [j for j in old.get(day, []) if j.operator != OPERATOR_OUIGO]
            # Only direct trains: a trip with a change of train is never wanted.
            fares[day] = sorted((j for j in own + others if j.direct), key=lambda j: j.departure)

        self._fire_price_drops(old, fares)
        self.updated_at = dt_util.utcnow()
        await self._store.async_save(
            {
                "updated_at": self.updated_at.isoformat(),
                "signature": self._signature,
                "fares": {
                    day.isoformat(): [journey_as_dict(j) for j in journeys]
                    for day, journeys in fares.items()
                },
                "renfe_from": {d.isoformat(): p for d, p in self.renfe_from.items()},
            }
        )
        return fares

    def _fire_price_drops(self, old: FaresByDay, new: FaresByDay) -> None:
        """Fire an event for every train that is cheaper than last time."""
        for day, journeys in new.items():
            before = {j.train: j.price for j in old.get(day, [])}
            for journey in journeys:
                old_price = before.get(journey.train)
                if old_price is None or journey.price is None or journey.price >= old_price:
                    continue
                self.hass.bus.async_fire(
                    EVENT_PRICE_DROP,
                    {
                        "entry_id": self.config_entry.entry_id,
                        "route": self.config_entry.title,
                        "date": day.isoformat(),
                        "operator": journey.operator,
                        "train": journey.train,
                        "departure": journey.departure.strftime("%H:%M"),
                        "arrival": journey.arrival.strftime("%H:%M"),
                        "minutes": journey.minutes,
                        "fast": self.is_fast(journey),
                        "old_price": old_price,
                        "new_price": journey.price,
                    },
                )
