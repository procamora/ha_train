"""Shared fixtures."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.train_fares import renfe
from custom_components.train_fares.api import (
    API_URL,
    LOGIN_PATH,
    MAIN_JS_URL,
    SEARCH_PATH,
    STATIONS_PATH,
)

FIXTURES = Path(__file__).parent / "fixtures"
STATIONS_URL = f"{API_URL}{STATIONS_PATH}"
LOGIN_URL = f"{API_URL}{LOGIN_PATH}"
SEARCH_URL = f"{API_URL}{SEARCH_PATH}"
RENFE_TOKEN_URL = "https://api.rsv.renfe.com/token"
RENFE_CALENDAR_URL = "https://api.rsv.renfe.com/calendar"


def load_fixture(name: str) -> str:
    """Return a fixture file as text."""
    return (FIXTURES / name).read_text(encoding="utf-8")


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Load custom_components/ in every test."""
    return


@pytest.fixture(autouse=True)
def no_pauses():
    """No pause between requests in tests."""
    with (
        patch("custom_components.train_fares.api.REQUEST_PAUSE", 0),
        patch("custom_components.train_fares.renfe.REQUEST_PAUSE", 0),
    ):
        yield


def mock_login(aioclient_mock: AiohttpClientMocker, *, renfe_up: bool = False) -> None:
    """Register the two requests of an anonymous OUIGO login.

    Renfe is down unless ``renfe_up``: the OUIGO tests must not depend on it,
    and it checks that a Renfe failure does not break OUIGO.
    """
    aioclient_mock.get(MAIN_JS_URL, text=load_fixture("main.js"))
    aioclient_mock.post(LOGIN_URL, text=load_fixture("login.json"))
    if renfe_up:
        mock_renfe(aioclient_mock)
    else:
        aioclient_mock.get(renfe.HOME_URL, status=503)


def mock_renfe(aioclient_mock: AiohttpClientMocker) -> None:
    """Register every Renfe request (old system search and new calendar)."""
    aioclient_mock.get(renfe.HOME_URL, text=load_fixture("renfe_home.html"))
    aioclient_mock.post(renfe.SEARCH_PAGE, text="<html>search</html>", cookies={"JSESSIONID": "s1"})
    aioclient_mock.post(renfe.GENERATE_ID, text=load_fixture("renfe_dwr_token.js"))
    aioclient_mock.post(renfe.UPDATE_SESSION, text="//#DWR-REPLY")
    aioclient_mock.post(renfe.TRAIN_LIST, text=load_fixture("renfe_trains.js"))
    aioclient_mock.get(RENFE_TOKEN_URL, text=load_fixture("renfe_token.json"))
    aioclient_mock.get(RENFE_CALENDAR_URL, text=load_fixture("renfe_calendar.json"))


@pytest.fixture
def stations_payload() -> str:
    return load_fixture("stations.json")


@pytest.fixture
def journeys_payload() -> str:
    return load_fixture("journeys.json")


@pytest.fixture
def cheaper_payload() -> str:
    return load_fixture("journeys_cheaper.json")
