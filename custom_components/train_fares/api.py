"""Client for the fares published by OUIGO España.

This module has no Home Assistant imports on purpose, so it can be moved to
its own PyPI package later.

Endpoints (the same ones www.ouigo.com uses when you search a trip):

* ``GET  /api/Data/GetStations`` -> JSON list of stations (no token needed).
* ``POST /api/Token/login`` -> anonymous bearer token. The website logs in with
  a web-client user and password that ship inside its public ``main.js``; we
  read them from there on every login instead of copying them into the code.
* ``POST /api/Sale/journeysearch`` -> every train of one day with its price.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import date, datetime
import json
import re
from typing import Any

import aiohttp

API_URL = "https://mdw01.api-es.ouigo.com"
MAIN_JS_URL = "https://falbala-cdn-sse-prod.ouigo.com/main.js"
STATIONS_PATH = "/api/Data/GetStations"
LOGIN_PATH = "/api/Token/login"
SEARCH_PATH = "/api/Sale/journeysearch"

# Security trade-off chosen by the owner: a regular Firefox User-Agent, so the
# tests are not blocked. Requests stay few (one search per day watched, twice a
# day) and the client stops as soon as OUIGO answers 403 or 429.
USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 14.7; rv:134.0) Gecko/20100101 Firefox/134.0"
DEFAULT_TIMEOUT = 30
# Pause between searches so a refresh never bursts against the API.
REQUEST_PAUSE = 2.0
MAX_RESPONSE_BYTES = 2 * 1024 * 1024

OPERATOR_OUIGO = "OUIGO"

_USERNAME_RE = re.compile(r'VITE__API_USERNAME:"([^"]+)"')
_PASSWORD_RE = re.compile(r'VITE__API_PASSWORD:"([^"]+)"')


class OuigoError(Exception):
    """Base error for this client."""


class OuigoConnectionError(OuigoError):
    """OUIGO could not be reached or answered with an HTTP error."""


class OuigoBlockedError(OuigoConnectionError):
    """OUIGO refused the request (403/429): stop until the next refresh."""


class OuigoAuthError(OuigoConnectionError):
    """OUIGO rejected the token (401): log in again."""


class OuigoResponseError(OuigoError):
    """OUIGO answered with something we could not understand."""


@dataclass(frozen=True, slots=True)
class Station:
    """A station (or a group of stations such as "Madrid - all")."""

    code: str
    name: str
    short_name: str
    """City name ("Murcia"), used for the route title."""
    connected: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Journey:
    """One train on one day with its cheapest fare."""

    operator: str
    """Who runs it: "OUIGO" (later "AVE", "AVLO" for Renfe)."""

    service_date: date
    train: str
    departure: datetime
    arrival: datetime
    origin_name: str
    destination_name: str
    direct: bool
    """False when the trip needs a change of train."""
    price: float | None
    """Fare in euros, ``None`` when the train is full."""

    @property
    def minutes(self) -> int:
        return int((self.arrival - self.departure).total_seconds() // 60)


def parse_stations(payload: str) -> list[Station]:
    """Parse the ``GetStations`` response, skipping hidden stations."""
    data = _json(payload, "Station list")
    if not isinstance(data, list):
        raise OuigoResponseError("Station list has an unexpected format")
    stations = [
        Station(
            code=str(item["_u_i_c_station_code"]),
            name=str(item["name"]).strip(),
            short_name=str((item.get("synonyms") or [item["name"]])[0]).strip(),
            connected=tuple(str(c) for c in item.get("connected_stations") or ()),
        )
        for item in data
        if isinstance(item, dict)
        and item.get("_u_i_c_station_code")
        and item.get("name")
        and not item.get("hidden")
    ]
    if not stations:
        raise OuigoResponseError("Station list is empty")
    return sorted(stations, key=lambda s: s.name)


def parse_credentials(main_js: str) -> tuple[str, str]:
    """Return the web-client user and password published in ``main.js``."""
    user = _USERNAME_RE.search(main_js)
    password = _PASSWORD_RE.search(main_js)
    if not user or not password:
        raise OuigoResponseError("Web client credentials not found in main.js")
    return user.group(1), password.group(1)


def parse_journeys(payload: str) -> list[Journey]:
    """Parse the ``journeysearch`` response (outbound trains only)."""
    data = _json(payload, "Journey search")
    if not isinstance(data, dict) or not isinstance(data.get("outbound"), list):
        raise OuigoResponseError("Journey search has an unexpected format")
    journeys: list[Journey] = []
    for item in data["outbound"]:
        try:
            segments = item["segments"]
            departure = datetime.fromisoformat(item["departure_station"]["departure_timestamp"])
            arrival = datetime.fromisoformat(item["arrival_station"]["arrival_timestamp"])
            journeys.append(
                Journey(
                    operator=OPERATOR_OUIGO,
                    service_date=date.fromisoformat(item["service_date"]),
                    train="+".join(str(s["service_name"]) for s in segments),
                    departure=departure,
                    arrival=arrival,
                    origin_name=str(item["departure_station"]["name"]),
                    destination_name=str(item["arrival_station"]["name"]),
                    direct=len(segments) == 1,
                    price=None if item.get("full") else float(item["price"]),
                )
            )
        except (KeyError, TypeError, ValueError) as err:
            raise OuigoResponseError(f"Unexpected journey: {err}") from err
    return sorted(journeys, key=lambda j: j.departure)


def _json(payload: str, what: str) -> Any:
    try:
        return json.loads(payload)
    except ValueError as err:
        raise OuigoResponseError(f"{what} is not valid JSON") from err


class OuigoClient:
    """Async client for the OUIGO España sales API."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        pause: float | None = None,
    ) -> None:
        self._session = session
        self._timeout = aiohttp.ClientTimeout(total=timeout)
        self._pause = pause
        self._token: str | None = None

    async def _request(
        self, method: str, url: str, *, auth: bool = False, json_body: Any = None
    ) -> str:
        headers = {
            "User-Agent": USER_AGENT,
            "Origin": "https://www.ouigo.com",
            "Referer": "https://www.ouigo.com/",
        }
        if auth and self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        try:
            async with self._session.request(
                method, url, headers=headers, json=json_body, timeout=self._timeout
            ) as response:
                if response.status in (403, 429):
                    raise OuigoBlockedError(f"OUIGO refused the request (HTTP {response.status})")
                if response.status == 401:
                    raise OuigoAuthError("OUIGO rejected the token (HTTP 401)")
                if response.status != 200:
                    raise OuigoConnectionError(f"HTTP {response.status} from OUIGO")
                # read(n) returns only what has arrived so far: read every
                # chunk until the end, stopping if the response is too large.
                body = bytearray()
                async for chunk in response.content.iter_chunked(64 * 1024):
                    body.extend(chunk)
                    if len(body) > MAX_RESPONSE_BYTES:
                        raise OuigoResponseError("Response from OUIGO is too large")
        except (TimeoutError, aiohttp.ClientError) as err:
            raise OuigoConnectionError(f"Error calling OUIGO: {err}") from err
        return body.decode("utf-8", errors="replace")

    async def async_login(self) -> None:
        """Get a fresh anonymous token (the token itself is never logged)."""
        user, password = parse_credentials(await self._request("GET", MAIN_JS_URL))
        data = _json(
            await self._request(
                "POST", API_URL + LOGIN_PATH, json_body={"username": user, "password": password}
            ),
            "Login",
        )
        if not isinstance(data, dict) or not data.get("token"):
            raise OuigoResponseError("Login answered without a token")
        self._token = str(data["token"])

    async def async_get_stations(self) -> list[Station]:
        """Return every visible station."""
        return parse_stations(await self._request("GET", API_URL + STATIONS_PATH))

    async def async_search(self, origin: str, destination: str, day: date) -> list[Journey]:
        """Return every train between two stations on one day."""
        body = {
            "origin": origin,
            "destination": destination,
            "outbound_date": day.isoformat(),
            "passengers": [{"type": "A", "disability_type": "NH", "discount_cards": []}],
        }
        if self._token is None:
            await self.async_login()
        try:
            payload = await self._request("POST", API_URL + SEARCH_PATH, auth=True, json_body=body)
        except OuigoAuthError:
            # The token expired: log in again once and retry.
            await self.async_login()
            payload = await self._request("POST", API_URL + SEARCH_PATH, auth=True, json_body=body)
        return parse_journeys(payload)

    async def async_search_days(
        self, origin: str, destination: str, days: list[date]
    ) -> dict[date, list[Journey]]:
        """Search several days in a row, pausing between requests."""
        await self.async_login()
        result: dict[date, list[Journey]] = {}
        for index, day in enumerate(days):
            pause = REQUEST_PAUSE if self._pause is None else self._pause
            if index and pause:
                await asyncio.sleep(pause)
            result[day] = await self.async_search(origin, destination, day)
        return result
