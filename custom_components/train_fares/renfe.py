"""Client for the fares published by Renfe.

No Home Assistant imports, like ``api.py``. Renfe is moving to a new sales
system: trips up to the day before ``data-threshold-date`` (published on
renfe.com, 2027-01-25) are sold by the old one, later trips by the new one.

* Old system (``venta.renfe.com``): the same search the website makes, with
  every train of the day, its fare and whether it is direct. Five requests per
  day searched (DWR protocol). No token needed.
* New system (``api.rsv.renfe.com``): only the price calendar is reachable with
  the public token that renfe.com uses (its API key is published in the page,
  read at run time and never logged). It gives the cheapest fare of each day,
  not the trains. The per-train search needs the booking site's own token,
  behind a waiting room and reCAPTCHA, so it is deliberately not used.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
import json
import random
import re
import string
from typing import Any
from urllib.parse import quote, quote_plus, urljoin, urlparse
from zoneinfo import ZoneInfo

import aiohttp

from .api import USER_AGENT, Journey

HOME_URL = "https://www.renfe.com/es/es"
LEGACY_URL = "https://venta.renfe.com/vol/"
DWR_URL = LEGACY_URL + "dwr/call/plaincall/"
SEARCH_PAGE = LEGACY_URL + "buscarTren.do?Idioma=es&Pais=ES"
GENERATE_ID = DWR_URL + "__System.generateId.dwr"
UPDATE_SESSION = DWR_URL + "buyEnlacesManager.actualizaObjetosSesion.dwr"
TRAIN_LIST = DWR_URL + "trainEnlacesManager.getTrainsList.dwr"

DEFAULT_TIMEOUT = 30
REQUEST_PAUSE = 2.0
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_REDIRECTS = 3
ALLOWED_HOSTS = {"www.renfe.com", "venta.renfe.com", "api.rsv.renfe.com"}
TZ = ZoneInfo("Europe/Madrid")
_DWR_CHARS = "1234567890abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ*$"
_TOKEN_RE = re.compile(r'r\.handleCallback\("[^"]+","[^"]+","([^"]+)"\)')
_TRAINS_RE = re.compile(r"r\.handleCallback\([^,]+,\s*[^,]+,\s*(\{.*\})\);", re.DOTALL)
# DWR answers JavaScript, not JSON: unquoted keys and single quotes.
_JS_KEY_RE = re.compile(r"([{,]\s*)([A-Za-z_$][\w$]*)\s*:")


class RenfeError(Exception):
    """Base error for this client."""


class RenfeConnectionError(RenfeError):
    """Renfe could not be reached or answered with an HTTP error."""


class RenfeBlockedError(RenfeConnectionError):
    """Renfe refused the request (403/429): stop until the next refresh."""


class RenfeResponseError(RenfeError):
    """Renfe answered with something we could not understand."""


@dataclass(frozen=True, slots=True)
class RenfeStation:
    """A station as both Renfe systems name it."""

    code: str
    name: str


@dataclass(slots=True)
class RenfeFares:
    """Trains of the days sold by the old system and cheapest fare of the rest."""

    journeys: dict[date, list[Journey]] = field(default_factory=dict)
    from_price: dict[date, float] = field(default_factory=dict)


def renfe_station(ouigo_code: str, name: str) -> RenfeStation | None:
    """Translate an OUIGO station into Renfe's code (UIC without the 71 prefix)."""
    if ouigo_code == "MT1":
        return RenfeStation("MADRI", "MADRID (TODAS)")
    if len(ouigo_code) == 7 and ouigo_code.startswith("71"):
        return RenfeStation(ouigo_code[2:], name.split(" - ")[0].strip().upper())
    return None


def _tokenify(number: int) -> str:
    out = []
    while number > 0:
        out.append(_DWR_CHARS[number & 0x3F])
        number //= 64
    return "".join(out)


def _dwr_payload(
    batch: int, search_id: str | None, method: tuple[str, str], extra: str = "", session: str = ""
) -> str:
    page = "page=%2Fvol%2FbuscarTrenEnlaces.do"
    if search_id:
        page += f"%3Fc%3D{search_id}"
    return (
        f"callCount=1\nwindowName=\nc0-scriptName={method[0]}\nc0-methodName={method[1]}\n"
        f"c0-id=0\n{extra}batchId={batch}\ninstanceId=0\n{page}\nscriptSessionId={session}\n"
    )


def _train_list_extra(day: date) -> str:
    keys = [
        "atendo", "sinEnlace", "plazaH", "tipoFranjaI", "tipoFranjaV", "horaFranjaIda",
        "horaFranjaVuelta", "fechaSalida", "fechaVuelta", "adultos", "ninos", "ninosMenores",
        "trayecto", "idaVuelta",
    ]  # fmt: skip
    values = ["false", "false", "false", "", "", "", "", quote_plus(day.strftime("%d/%m/%Y")),
              "", "1", "0", "0", "I", ""]  # fmt: skip
    extra = "".join(f"c0-e{i}=string:{v}\n" for i, v in enumerate(values, 1))
    refs = ", ".join(f"{k}:reference:c0-e{i}" for i, k in enumerate(keys, 1))
    return extra + "c0-param0=Object_Object:{" + refs + "}\n"


def parse_dwr_token(payload: str) -> str:
    match = _TOKEN_RE.search(payload)
    if not match:
        raise RenfeResponseError("No DWR token in the response")
    return match.group(1)


def parse_legacy_trains(payload: str, day: date) -> list[Journey]:
    """Parse the ``getTrainsList`` answer (outbound trains of one day)."""
    match = _TRAINS_RE.search(payload)
    if not match:
        raise RenfeResponseError("No train list in the response")
    raw = match.group(1).replace("\uff5c", "|")
    try:
        data = json.loads(raw)
    except ValueError:
        try:
            data = json.loads(_JS_KEY_RE.sub(r'\1"\2":', raw).replace("'", '"'))
        except ValueError as err:
            raise RenfeResponseError("Train list is not readable") from err
    directions = data.get("listadoTrenes") or []
    journeys: list[Journey] = []
    for item in directions[0].get("listviajeViewEnlaceBean", []) if directions else []:
        try:
            departure = datetime.combine(day, time.fromisoformat(item["horaSalida"]), TZ)
            arrival = datetime.combine(day, time.fromisoformat(item["horaLlegada"]), TZ)
            if arrival < departure:
                arrival += timedelta(days=1)
            legs = item.get("trayectos") or []
            products = [p for p in (item.get("tipoTrenUno"), item.get("tipoTrenDos")) if p]
            available = (
                not item.get("completo")
                and str(item.get("razonNoDisponible") or "") in ("", "8")
                and item.get("tarifaMinima") not in (None, "")
                and not item.get("soloPlazaH")
            )
            journeys.append(
                Journey(
                    operator="+".join(dict.fromkeys(products)) or "RENFE",
                    service_date=day,
                    train="+".join(str(leg.get("cdgoTren", "")) for leg in legs) or "?",
                    departure=departure,
                    arrival=arrival,
                    origin_name=str(item.get("descripcionEstacionOrigen") or ""),
                    destination_name=str(item.get("descripcionEstacionDestino") or ""),
                    direct=bool(item.get("directo")) and len(legs) <= 1,
                    price=float(str(item["tarifaMinima"]).replace(",", ".")) if available else None,
                )
            )
        except (KeyError, TypeError, ValueError) as err:
            raise RenfeResponseError(f"Unexpected train: {err}") from err
    return sorted(journeys, key=lambda j: j.departure)


def parse_home(html: str) -> dict[str, Any]:
    """Read the price-calendar settings published in renfe.com's home page."""

    def attr(name: str) -> str | None:
        match = re.search(rf'data-{name}="([^"]*)"', html)
        return match.group(1) if match and match.group(1) else None

    settings = {
        "api_key": attr("prices-api-key"),
        "token_url": attr("prices-access-token-endpoint"),
        "calendar_url": attr("prices-endpoint-nsv"),
    }
    if not all(settings.values()):
        raise RenfeResponseError("Price calendar settings not found in renfe.com")
    threshold = attr("threshold-date")
    # Without the date the old system is gone: every day uses the calendar.
    settings["threshold"] = date.fromisoformat(threshold) if threshold else date.min
    return settings


def parse_calendar(payload: str) -> dict[date, float]:
    try:
        calendars = json.loads(payload)["data"]["calendars"]
    except (ValueError, KeyError, TypeError) as err:
        raise RenfeResponseError("Price calendar has an unexpected format") from err
    prices: dict[date, float] = {}
    for calendar in calendars.values() if isinstance(calendars, dict) else calendars:
        for raw_day, item in (calendar or {}).items():
            amount = (item or {}).get("amount")
            if amount not in (None, ""):
                prices[date.fromisoformat(raw_day[:10])] = float(amount)
    return prices


class RenfeClient:
    """Async client for both Renfe sales systems."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        pause: float | None = None,
    ) -> None:
        # The session must not keep cookies (DummyCookieJar): each search
        # carries its own, so searches never mix.
        self._session = session
        self._timeout = aiohttp.ClientTimeout(total=timeout)
        self._pause = pause

    @property
    def pause(self) -> float:
        return REQUEST_PAUSE if self._pause is None else self._pause

    async def _request(
        self,
        method: str,
        url: str,
        *,
        cookies: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        **kwargs: Any,
    ) -> str:
        # Redirects are followed here, not by aiohttp, so the session cookie
        # that comes with the redirect is kept and sent on the next hop.
        for _hop in range(MAX_REDIRECTS + 1):
            all_headers = {"User-Agent": USER_AGENT, "Accept-Language": "es-ES,es;q=0.9"}
            all_headers.update(headers or {})
            if cookies:
                all_headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())
            try:
                async with self._session.request(
                    method,
                    url,
                    headers=all_headers,
                    timeout=self._timeout,
                    allow_redirects=False,
                    **kwargs,
                ) as response:
                    if cookies is not None:
                        cookies.update({k: m.value for k, m in response.cookies.items()})
                    if response.status in (301, 302, 303, 307, 308):
                        target = urljoin(url, response.headers.get("Location", ""))
                        if urlparse(target).hostname not in ALLOWED_HOSTS:
                            raise RenfeResponseError("Renfe redirected outside renfe.com")
                        url = target
                        if response.status in (301, 302, 303):
                            method, kwargs = "GET", {}
                        continue
                    if response.status in (403, 429):
                        raise RenfeBlockedError(
                            f"Renfe refused the request (HTTP {response.status})"
                        )
                    if response.status != 200:
                        raise RenfeConnectionError(f"HTTP {response.status} from Renfe")
                    body = bytearray()
                    async for chunk in response.content.iter_chunked(64 * 1024):
                        body.extend(chunk)
                        if len(body) > MAX_RESPONSE_BYTES:
                            raise RenfeResponseError("Response from Renfe is too large")
            except (TimeoutError, aiohttp.ClientError) as err:
                raise RenfeConnectionError(f"Error calling Renfe: {err}") from err
            return body.decode("utf-8", errors="replace")
        raise RenfeConnectionError("Too many redirects from Renfe")

    async def async_search_legacy(
        self, origin: RenfeStation, destination: RenfeStation, day: date
    ) -> list[Journey]:
        """Every train of one day in the old sales system (five requests)."""
        sid = "_" + "".join(random.choices(string.ascii_letters + string.digits, k=4))
        search = {"origen": {"code": origin.code, "name": origin.name},
                  "destino": {"code": destination.code, "name": destination.name},
                  "pasajerosAdultos": 1, "pasajerosNinos": 0, "pasajerosSpChild": 0}  # fmt: skip
        cookies = {"Search": quote(json.dumps(search, ensure_ascii=False), safe="")}
        when = day.strftime("%d/%m/%Y")
        await self._request("POST", SEARCH_PAGE, cookies=cookies, data={
            "tipoBusqueda": "autocomplete", "currenLocation": "menuBusqueda",
            "vengoderenfecom": "SI", "desOrigen": origin.name, "desDestino": destination.name,
            "cdgoOrigen": origin.code, "cdgoDestino": destination.code, "idiomaBusqueda": "ES",
            "FechaIdaSel": when, "FechaVueltaSel": "", "_fechaIdaVisual": when,
            "_fechaVueltaVisual": "", "adultos_": "1", "ninos_": "0", "ninosMenores": "0",
            "codPromocional": "", "plazaH": "false", "sinEnlace": "false", "asistencia": "false",
            "franjaHoraI": "", "franjaHoraV": "", "Idioma": "es", "Pais": "ES",
        })  # fmt: skip
        generate = ("__System", "generateId")
        await self._request(
            "POST", GENERATE_ID, cookies=cookies, data=_dwr_payload(0, None, generate)
        )
        token = parse_dwr_token(
            await self._request(
                "POST", GENERATE_ID, cookies=cookies, data=_dwr_payload(1, sid, generate)
            )
        )
        cookies["DWRSESSIONID"] = token
        now_ms = int(datetime.now().timestamp() * 1000)
        session = f"{token}/{_tokenify(now_ms)}-{_tokenify(int(random.random() * 1e16))}"
        await self._request("POST", UPDATE_SESSION, cookies=cookies, data=_dwr_payload(
            2, sid, ("buyEnlacesManager", "actualizaObjetosSesion"),
            f"c0-e1=string:{sid}\nc0-e2=string:\n"
            "c0-param0=array:[reference:c0-e1,reference:c0-e2]\n",
            session,
        ))  # fmt: skip
        payload = await self._request("POST", TRAIN_LIST, cookies=cookies, data=_dwr_payload(
            3, sid, ("trainEnlacesManager", "getTrainsList"), _train_list_extra(day), session
        ))  # fmt: skip
        return parse_legacy_trains(payload, day)

    async def async_fetch(
        self, origin: RenfeStation, destination: RenfeStation, days: list[date]
    ) -> RenfeFares:
        """Trains of the old-system days and the cheapest fare of the others."""
        settings = parse_home(await self._request("GET", HOME_URL))
        result = RenfeFares()
        for day in (d for d in days if d < settings["threshold"]):
            if self.pause:
                await asyncio.sleep(self.pause)
            result.journeys[day] = await self.async_search_legacy(origin, destination, day)

        later = [d for d in days if d >= settings["threshold"]]
        if not later:
            return result
        headers = {"Channel": "VLP", "x-api-key": settings["api_key"], "Accept": "application/json"}
        token_body = await self._request("GET", settings["token_url"], headers=headers)
        try:
            token = json.loads(token_body)["accessToken"]
        except (ValueError, KeyError, TypeError) as err:
            raise RenfeResponseError("Price calendar token not found") from err
        headers["Authorization"] = f"Bearer {token}"
        prices: dict[date, float] = {}
        for year, month in sorted({(d.year, d.month) for d in later}):
            if self.pause:
                await asyncio.sleep(self.pause)
            query = {"year": str(year), "month": str(month), "origin": origin.code,
                     "destination": destination.code, "product_types": "ST"}  # fmt: skip
            prices.update(
                parse_calendar(
                    await self._request(
                        "GET", settings["calendar_url"], headers=headers, params=query
                    )
                )
            )
        result.from_price = {d: prices[d] for d in later if d in prices}
        return result
