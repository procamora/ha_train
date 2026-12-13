"""Tests for the config and options flows."""

from __future__ import annotations

from unittest.mock import patch

import aiohttp
from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry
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
)

from .conftest import LOGIN_URL, STATIONS_URL, load_fixture, mock_login

ROUTE = {CONF_ORIGIN: "7161200", CONF_DESTINATION: "MT1", CONF_WEEKDAYS: ["6"], CONF_WEEKS: 8}


async def _start(hass: HomeAssistant):
    return await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})


async def test_user_flow_creates_entry(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, stations_payload: str
) -> None:
    aioclient_mock.get(STATIONS_URL, text=stations_payload)
    mock_login(aioclient_mock)

    result = await _start(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    with patch("custom_components.train_fares.async_setup_entry", return_value=True) as setup:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {**ROUTE, CONF_WEEKDAYS: ["2", "0"], CONF_WEEKS: 6.0}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Murcia → Madrid"
    assert result["data"] == {
        CONF_ORIGIN: "7161200",
        CONF_ORIGIN_NAME: "Murcia - Murcia Del Carmen",
        CONF_DESTINATION: "MT1",
        CONF_DESTINATION_NAME: "Madrid - Todas las estaciones",
    }
    assert result["options"] == {CONF_WEEKDAYS: ["0", "2"], CONF_WEEKS: 6, CONF_FAST_MINUTES: 180}
    assert result["result"].unique_id == "7161200_MT1"
    assert len(setup.mock_calls) == 1


async def test_user_flow_already_configured(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, stations_payload: str
) -> None:
    MockConfigEntry(domain=DOMAIN, unique_id="7161200_MT1").add_to_hass(hass)
    aioclient_mock.get(STATIONS_URL, text=stations_payload)

    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], ROUTE)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_user_flow_validation_errors(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, stations_payload: str
) -> None:
    aioclient_mock.get(STATIONS_URL, text=stations_payload)
    result = await _start(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**ROUTE, CONF_DESTINATION: "7161200"}
    )
    assert result["errors"] == {"base": "not_connected"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**ROUTE, CONF_WEEKDAYS: []}
    )
    assert result["errors"] == {"base": "no_weekdays"}


async def test_user_flow_cannot_connect_then_recovers(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, stations_payload: str
) -> None:
    aioclient_mock.get(STATIONS_URL, exc=aiohttp.ClientError())
    result = await _start(hass)
    assert result["errors"] == {"base": "cannot_connect"}

    aioclient_mock.clear_requests()
    aioclient_mock.get(STATIONS_URL, text=stations_payload)
    mock_login(aioclient_mock)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}

    with patch("custom_components.train_fares.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], ROUTE)
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_flow_invalid_station_list(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(STATIONS_URL, text="<html>Just a moment...</html>")
    result = await _start(hass)
    assert result["errors"] == {"base": "invalid_response"}


async def test_user_flow_login_blocked(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, stations_payload: str
) -> None:
    from custom_components.train_fares.api import MAIN_JS_URL

    aioclient_mock.get(STATIONS_URL, text=stations_payload)
    aioclient_mock.get(MAIN_JS_URL, text="const x=1;")
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], ROUTE)
    assert result["errors"] == {"base": "invalid_response"}

    aioclient_mock.clear_requests()
    aioclient_mock.get(STATIONS_URL, text=stations_payload)
    aioclient_mock.get(MAIN_JS_URL, text=load_fixture("main.js"))
    aioclient_mock.post(LOGIN_URL, status=403)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], ROUTE)
    assert result["errors"] == {"base": "cannot_connect"}


async def test_options_flow(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="MT1_7161200",
        data={CONF_ORIGIN: "MT1", CONF_DESTINATION: "7161200"},
        options={CONF_WEEKDAYS: ["6"], CONF_WEEKS: 8, CONF_FAST_MINUTES: 180},
    )
    entry.add_to_hass(hass)

    with patch("custom_components.train_fares.async_setup_entry", return_value=True):
        result = await hass.config_entries.options.async_init(entry.entry_id)
        assert result["type"] is FlowResultType.FORM

        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {CONF_WEEKDAYS: [], CONF_WEEKS: 4, CONF_FAST_MINUTES: 170}
        )
        assert result["errors"] == {"base": "no_weekdays"}

        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {CONF_WEEKDAYS: ["2", "1", "0"], CONF_WEEKS: 4, CONF_FAST_MINUTES: 170},
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {CONF_WEEKDAYS: ["0", "1", "2"], CONF_WEEKS: 4, CONF_FAST_MINUTES: 170}
