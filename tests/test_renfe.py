"""Tests for Renfe: parsers, client and how its fares mix with OUIGO's."""

from __future__ import annotations

from datetime import date, timedelta

from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.train_fares import renfe
from custom_components.train_fares.const import (
    CONF_DESTINATION,
    CONF_DESTINATION_NAME,
    CONF_FAST_MINUTES,
    CONF_ORIGIN,
    CONF_ORIGIN_NAME,
    CONF_WEEKDAYS,
    CONF_WEEKS,
    DOMAIN,
)
from custom_components.train_fares.renfe import (
    RenfeClient,
    RenfeResponseError,
    RenfeStation,
    parse_calendar,
    parse_home,
    parse_legacy_trains,
    renfe_station,
)

from .conftest import SEARCH_URL, load_fixture, mock_login

MURCIA = RenfeStation("61200", "MURCIA")


@pytest.fixture(autouse=True)
def _frozen(freezer: FrozenDateTimeFactory) -> None:
    # Friday, before Home Assistant starts: the next Sundays are 17, 24 and 31.
    freezer.move_to("2027-01-15 10:00:00+01:00")


MADRID = RenfeStation("MADRI", "MADRID (TODAS)")


def test_renfe_station() -> None:
    assert renfe_station("7161200", "Murcia - Murcia Del Carmen") == MURCIA
    assert renfe_station("MT1", "Madrid - Todas las estaciones") == MADRID
    assert renfe_station("XYZ", "Unknown") is None


def test_parse_legacy_trains_javascript_answer() -> None:
    trains = parse_legacy_trains(load_fixture("renfe_trains.js"), date(2027, 1, 17))
    assert [(t.operator, t.train, t.direct, t.price) for t in trains] == [
        ("AVANT+AVE", "09087+05093", False, 31.8),
        ("AVLO", "05817", True, None),  # full
        ("AVE", "05843", True, 23.3),
    ]
    ave = trains[2]
    assert ave.departure.isoformat() == "2027-01-17T13:52:00+01:00"
    assert ave.minutes == 166


def test_parse_home_and_calendar() -> None:
    settings = parse_home(load_fixture("renfe_home.html"))
    assert settings["threshold"] == date(2027, 1, 25)
    assert settings["api_key"] == "fake-api-key"
    assert parse_calendar(load_fixture("renfe_calendar.json")) == {
        date(2027, 1, 31): 15.0,
        date(2027, 2, 7): 19.0,
    }
    # Once the old system is gone the date disappears: everything is calendar.
    html = load_fixture("renfe_home.html").replace('data-threshold-date="2027-01-25"', "")
    assert parse_home(html)["threshold"] == date.min


@pytest.mark.parametrize(
    "payload", ["<html>error</html>", 'r.handleCallback("3","0",{listadoTrenes:[{bad: });']
)
def test_parse_legacy_rejects_unexpected(payload: str) -> None:
    with pytest.raises(RenfeResponseError):
        parse_legacy_trains(payload, date(2027, 1, 17))


async def test_client_uses_each_system_by_date(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    mock_login(aioclient_mock, renfe_up=True)
    client = RenfeClient(async_get_clientsession(hass))

    fares = await client.async_fetch(
        MURCIA, MADRID, [date(2027, 1, 17), date(2027, 1, 31), date(2027, 2, 14)]
    )

    assert list(fares.journeys) == [date(2027, 1, 17)]
    assert fares.from_price == {date(2027, 1, 31): 15.0}
    calls = {str(c[1]) for c in aioclient_mock.mock_calls}
    assert renfe.TRAIN_LIST in calls
    # The session cookie from the search page and the DWR token go back to Renfe.
    train_list = next(c for c in aioclient_mock.mock_calls if str(c[1]) == renfe.TRAIN_LIST)
    assert "JSESSIONID=s1" in train_list[3]["Cookie"]
    assert "DWRSESSIONID=FAKEDWRTOKEN" in train_list[3]["Cookie"]
    calendar = next(c for c in aioclient_mock.mock_calls if "calendar" in str(c[1]))
    assert calendar[3]["Authorization"] == "Bearer fake.renfe.token"


def _entry() -> MockConfigEntry:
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
        # Three Sundays: 17 and 24 (old system) and 31 (calendar only).
        options={CONF_WEEKDAYS: ["6"], CONF_WEEKS: 3, CONF_FAST_MINUTES: 180},
    )


def _state(hass: HomeAssistant, entry: MockConfigEntry, key: str):
    registry = er.async_get(hass)
    return hass.states.get(
        registry.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_{key}")
    )


async def test_renfe_and_ouigo_together(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    journeys_payload: str,
) -> None:
    mock_login(aioclient_mock, renfe_up=True)
    aioclient_mock.post(SEARCH_URL, text=journeys_payload)
    entry = _entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # The 13:52 AVE (2h46, 23.30 €) beats OUIGO's fast train (25 €).
    fast = _state(hass, entry, "cheapest_fast")
    assert float(fast.state) == 23.3
    assert fast.attributes["operator"] == "AVE"
    assert fast.attributes["train"] == "05843"

    sunday = _state(hass, entry, "next_sunday")
    trains = [(t["operator"], t["departure"]) for t in sunday.attributes["trains"]]
    # Only direct trains: the Avant + AVE trip with a change is gone.
    assert ("AVANT+AVE", "08:15") not in trains
    assert ("AVE", "13:52") in trains
    assert ("OUIGO", "21:00") in trains
    assert sunday.attributes["renfe_from_price"] is None

    cheapest = _state(hass, entry, "cheapest")
    assert cheapest.attributes["renfe_from"] == {"2027-01-31": 15.0}

    # Renfe fails on the next refresh: its trains are kept, OUIGO still updates.
    aioclient_mock.clear_requests()
    mock_login(aioclient_mock)
    aioclient_mock.post(SEARCH_URL, text=journeys_payload)
    freezer.tick(timedelta(hours=12, seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    coordinator = entry.runtime_data

    assert coordinator.last_update_success
    assert coordinator.last_errors[0].startswith("Renfe:")
    assert float(_state(hass, entry, "cheapest_fast").state) == 23.3

    # Restart: Renfe's calendar comes back from storage too.
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert _state(hass, entry, "cheapest").attributes["renfe_from"] == {"2027-01-31": 15.0}
