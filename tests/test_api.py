"""Tests for the parsers and the client (no network)."""

from __future__ import annotations

from datetime import date

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
import pytest
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)

from custom_components.train_fares.api import (
    OuigoBlockedError,
    OuigoClient,
    OuigoResponseError,
    parse_credentials,
    parse_journeys,
    parse_stations,
)

from .conftest import LOGIN_URL, SEARCH_URL, load_fixture, mock_login


def test_parse_stations(stations_payload: str) -> None:
    stations = parse_stations(stations_payload)
    assert [s.short_name for s in stations] == ["Albacete", "Madrid", "Murcia"]
    murcia = next(s for s in stations if s.code == "7161200")
    assert murcia.name == "Murcia - Murcia Del Carmen"
    assert "MT1" in murcia.connected


def test_parse_credentials() -> None:
    assert parse_credentials(load_fixture("main.js")) == ("test.user", "test-pass")
    with pytest.raises(OuigoResponseError):
        parse_credentials("const nothing = 1;")


def test_parse_journeys(journeys_payload: str, cheaper_payload: str) -> None:
    journeys = parse_journeys(journeys_payload)
    assert [(j.train, j.price, j.minutes, j.direct) for j in journeys] == [
        ("06775", 17.0, 228, True),
        ("06535", 22.0, 213, True),
        ("06615", 25.0, 168, True),
    ]
    assert journeys[0].service_date == date(2027, 1, 17)
    assert journeys[0].operator == "OUIGO"
    assert journeys[0].departure.strftime("%H:%M") == "06:35"

    cheaper = {j.train: j for j in parse_journeys(cheaper_payload)}
    assert cheaper["06775"].price is None  # full
    assert cheaper["06111+09999"].direct is False


@pytest.mark.parametrize(
    "payload",
    ["<html>Just a moment...</html>", "[]", '{"outbound": [{"segments": []}]}'],
)
def test_parse_journeys_rejects_unexpected(payload: str) -> None:
    with pytest.raises(OuigoResponseError):
        parse_journeys(payload)


@pytest.mark.parametrize("payload", ["<html></html>", "{}", "[]"])
def test_parse_stations_rejects_unexpected(payload: str) -> None:
    with pytest.raises(OuigoResponseError):
        parse_stations(payload)


async def test_search_days_logs_in_and_sends_token(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, journeys_payload: str
) -> None:
    mock_login(aioclient_mock)
    aioclient_mock.post(SEARCH_URL, text=journeys_payload)
    client = OuigoClient(async_get_clientsession(hass), pause=0)

    result = await client.async_search_days(
        "7161200", "MT1", [date(2027, 1, 17), date(2027, 1, 24)]
    )

    assert list(result) == [date(2027, 1, 17), date(2027, 1, 24)]
    searches = [c for c in aioclient_mock.mock_calls if str(c[1]) == SEARCH_URL]
    assert len(searches) == 2
    assert searches[0][2]["outbound_date"] == "2027-01-17"
    assert searches[0][3]["Authorization"] == "Bearer fake-test-token"


async def test_expired_token_logs_in_again(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, journeys_payload: str
) -> None:
    mock_login(aioclient_mock)
    responses = iter([401, 200])

    async def search(method, url, data):
        status = next(responses)
        return AiohttpClientMockResponse(method, url, status=status, text=journeys_payload)

    aioclient_mock.post(SEARCH_URL, side_effect=search)
    client = OuigoClient(async_get_clientsession(hass), pause=0)
    await client.async_login()

    journeys = await client.async_search("7161200", "MT1", date(2027, 1, 17))

    assert len(journeys) == 3
    assert len([c for c in aioclient_mock.mock_calls if str(c[1]) == LOGIN_URL]) == 2


@pytest.mark.parametrize("status", [403, 429])
async def test_blocked_stops(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, status: int
) -> None:
    mock_login(aioclient_mock)
    aioclient_mock.post(SEARCH_URL, status=status, text="blocked")
    client = OuigoClient(async_get_clientsession(hass), pause=0)
    with pytest.raises(OuigoBlockedError):
        await client.async_search_days("7161200", "MT1", [date(2027, 1, 17), date(2027, 1, 24)])
    assert len([c for c in aioclient_mock.mock_calls if str(c[1]) == SEARCH_URL]) == 1
