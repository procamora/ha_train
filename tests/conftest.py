"""Shared fixtures."""

from __future__ import annotations

from pathlib import Path

import pytest
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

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


def load_fixture(name: str) -> str:
    """Return a fixture file as text."""
    return (FIXTURES / name).read_text(encoding="utf-8")


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Load custom_components/ in every test."""
    return


def mock_login(aioclient_mock: AiohttpClientMocker) -> None:
    """Register the two requests of an anonymous login."""
    aioclient_mock.get(MAIN_JS_URL, text=load_fixture("main.js"))
    aioclient_mock.post(LOGIN_URL, text=load_fixture("login.json"))


@pytest.fixture
def stations_payload() -> str:
    return load_fixture("stations.json")


@pytest.fixture
def journeys_payload() -> str:
    return load_fixture("journeys.json")


@pytest.fixture
def cheaper_payload() -> str:
    return load_fixture("journeys_cheaper.json")
