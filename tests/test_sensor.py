"""Tests for the fare sensors, the price-drop event and the stored fares."""

from __future__ import annotations

from datetime import timedelta

import aiohttp
from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.train_fares.const import (
    CONF_DESTINATION,
    CONF_DESTINATION_NAME,
    CONF_FAST_MINUTES,
    CONF_ORIGIN,
    CONF_ORIGIN_NAME,
    CONF_WEEKDAYS,
    CONF_WEEKS,
    DOMAIN,
    EVENT_PRICE_DROP,
)

from .conftest import SEARCH_URL, mock_login

# Friday: with one week watched, the only Sunday is 2027-01-17.
NOW = "2027-01-15 10:00:00+01:00"


@pytest.fixture(autouse=True)
def _frozen(freezer: FrozenDateTimeFactory) -> None:
    freezer.move_to(NOW)


def _entry(weekdays: list[str] | None = None) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title="Murcia → Madrid",
        unique_id="7161200_MT1",
        data={
            CONF_ORIGIN: "7161200",
            CONF_ORIGIN_NAME: "Murcia - Murcia Del Carmen",
            CONF_DESTINATION: "MT1",
            CONF_DESTINATION_NAME: "Madrid - Todas las estaciones",
        },
        options={CONF_WEEKDAYS: weekdays or ["6"], CONF_WEEKS: 1, CONF_FAST_MINUTES: 180},
    )


def _entity_id(hass: HomeAssistant, entry: MockConfigEntry, key: str) -> str:
    unique_id = f"{entry.entry_id}_{key}"
    entity_id = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, unique_id)
    assert entity_id, f"no entity for {unique_id}"
    return entity_id


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def _searches(aioclient_mock: AiohttpClientMocker) -> int:
    return len([c for c in aioclient_mock.mock_calls if str(c[1]) == SEARCH_URL])


async def test_sensors_from_search(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, journeys_payload: str
) -> None:
    mock_login(aioclient_mock)
    aioclient_mock.post(SEARCH_URL, text=journeys_payload)
    entry = _entry()
    await _setup(hass, entry)

    cheapest = hass.states.get(_entity_id(hass, entry, "cheapest"))
    assert float(cheapest.state) == 17.0
    assert cheapest.attributes["unit_of_measurement"] == "EUR"
    assert cheapest.attributes["departure"] == "06:35"
    assert cheapest.attributes["operator"] == "OUIGO"
    assert cheapest.attributes["fast"] is False
    assert len(cheapest.attributes["journeys"]) == 3
    assert cheapest.name == "Murcia → Madrid Cheapest"

    fast = hass.states.get(_entity_id(hass, entry, "cheapest_fast"))
    assert float(fast.state) == 25.0
    assert fast.attributes["train"] == "06615"
    assert fast.attributes["minutes"] == 168
    assert fast.attributes["duration"] == "2h48"

    sunday = hass.states.get(_entity_id(hass, entry, "next_sunday"))
    assert float(sunday.state) == 17.0
    assert sunday.attributes["date"] == "2027-01-17"
    assert sunday.attributes["departure"] == "06:35"
    assert sunday.attributes["arrival"] == "10:23"
    assert sunday.attributes["duration"] == "3h48"
    assert sunday.attributes["cheapest_fast_price"] == 25.0
    assert sunday.attributes["cheapest_fast_departure"] == "21:00"
    assert [t["departure"] for t in sunday.attributes["trains"]] == ["06:35", "12:35", "21:00"]


async def test_spanish_entity_ids(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, journeys_payload: str
) -> None:
    await hass.config.async_update(language="es")
    mock_login(aioclient_mock)
    aioclient_mock.post(SEARCH_URL, text=journeys_payload)
    entry = _entry()
    await _setup(hass, entry)

    assert _entity_id(hass, entry, "next_sunday") == "sensor.murcia_madrid_proximo_domingo"
    assert _entity_id(hass, entry, "cheapest_fast") == "sensor.murcia_madrid_mas_barato_rapido"


async def test_price_drop_event_and_restore(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    journeys_payload: str,
    cheaper_payload: str,
) -> None:
    mock_login(aioclient_mock)
    aioclient_mock.post(SEARCH_URL, text=journeys_payload)
    entry = _entry()
    await _setup(hass, entry)
    events = async_capture_events(hass, EVENT_PRICE_DROP)

    # Next refresh: the fast train is cheaper, one train is full, one is new.
    aioclient_mock.clear_requests()
    mock_login(aioclient_mock)
    aioclient_mock.post(SEARCH_URL, text=cheaper_payload)
    freezer.tick(timedelta(hours=12, seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert len(events) == 1
    assert events[0].data == {
        "entry_id": entry.entry_id,
        "route": "Murcia → Madrid",
        "date": "2027-01-17",
        "operator": "OUIGO",
        "train": "06615",
        "departure": "21:00",
        "arrival": "23:48",
        "minutes": 168,
        "fast": True,
        "old_price": 25.0,
        "new_price": 15.0,
    }
    # The 9 € trip has a change of train: it is dropped, so 15 € is the cheapest.
    cheapest = hass.states.get(_entity_id(hass, entry, "cheapest"))
    assert float(cheapest.state) == 15.0
    assert "06111+09999" not in [t["train"] for t in cheapest.attributes["journeys"]]
    assert float(hass.states.get(_entity_id(hass, entry, "cheapest_fast")).state) == 15.0

    # Restart: the fares come from storage, without searching again.
    calls = _searches(aioclient_mock)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert _searches(aioclient_mock) == calls
    assert float(hass.states.get(_entity_id(hass, entry, "cheapest_fast")).state) == 15.0


async def test_update_error_keeps_last_fares(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    journeys_payload: str,
) -> None:
    mock_login(aioclient_mock)
    aioclient_mock.post(SEARCH_URL, text=journeys_payload)
    entry = _entry()
    await _setup(hass, entry)
    eid = _entity_id(hass, entry, "cheapest")

    aioclient_mock.clear_requests()
    mock_login(aioclient_mock)
    aioclient_mock.post(SEARCH_URL, exc=aiohttp.ClientError())
    freezer.tick(timedelta(hours=12, seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert entry.runtime_data.last_update_success is False
    assert float(hass.states.get(eid).state) == 17.0


async def test_first_refresh_fails(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    mock_login(aioclient_mock)
    aioclient_mock.post(SEARCH_URL, status=429)
    entry = _entry()
    await _setup(hass, entry)
    assert hass.states.get(_entity_id(hass, entry, "cheapest")).state == STATE_UNAVAILABLE


async def test_weekday_sensors_follow_options(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, journeys_payload: str
) -> None:
    mock_login(aioclient_mock)
    aioclient_mock.post(SEARCH_URL, text=journeys_payload)
    entry = _entry(["0", "6"])
    await _setup(hass, entry)
    registry = er.async_get(hass)
    assert len(er.async_entries_for_config_entry(registry, entry.entry_id)) == 4

    hass.config_entries.async_update_entry(entry, options={**entry.options, CONF_WEEKDAYS: ["6"]})
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    unique_ids = {e.unique_id for e in er.async_entries_for_config_entry(registry, entry.entry_id)}
    assert f"{entry.entry_id}_next_monday" not in unique_ids
    assert len(unique_ids) == 3


async def test_diagnostics_and_unload(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, journeys_payload: str
) -> None:
    from custom_components.train_fares.diagnostics import async_get_config_entry_diagnostics

    mock_login(aioclient_mock)
    aioclient_mock.post(SEARCH_URL, text=journeys_payload)
    entry = _entry()
    await _setup(hass, entry)

    diag = await async_get_config_entry_diagnostics(hass, entry)
    assert diag["fares"]["2027-01-17"][0]["price"] == 17.0
    assert "token" not in str(diag)

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_departed_trains_drop_out(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    journeys_payload: str,
) -> None:
    mock_login(aioclient_mock)
    aioclient_mock.post(SEARCH_URL, text=journeys_payload)
    entry = _entry()
    await _setup(hass, entry)
    sunday = _entity_id(hass, entry, "next_sunday")
    cheapest = _entity_id(hass, entry, "cheapest")
    assert float(hass.states.get(sunday).state) == 17.0

    # Sunday at noon: the 06:35 train has left, without any new search.
    freezer.move_to("2027-01-17 12:00:00+01:00")
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert float(hass.states.get(sunday).state) == 22.0
    assert [t["departure"] for t in hass.states.get(sunday).attributes["trains"]] == [
        "12:35",
        "21:00",
    ]
    assert len(hass.states.get(cheapest).attributes["journeys"]) == 2

    # Sunday night: every train has left, the day is gone.
    freezer.move_to("2027-01-17 22:00:00+01:00")
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(sunday).state == STATE_UNAVAILABLE
