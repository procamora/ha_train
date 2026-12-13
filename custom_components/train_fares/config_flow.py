"""Config flow for Train Fares: one entry per route (origin -> destination)."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)
import voluptuous as vol

from .api import OuigoClient, OuigoConnectionError, OuigoError, Station
from .const import (
    CONF_DESTINATION,
    CONF_DESTINATION_NAME,
    CONF_FAST_MINUTES,
    CONF_ORIGIN,
    CONF_ORIGIN_NAME,
    CONF_WEEKDAYS,
    CONF_WEEKS,
    DEFAULT_FAST_MINUTES,
    DEFAULT_WEEKDAYS,
    DEFAULT_WEEKS,
    DOMAIN,
    MAX_WEEKS,
    WEEKDAYS,
)

_LOGGER = logging.getLogger(__name__)


def _watch_schema(defaults: dict[str, Any], *, with_fast: bool) -> dict[Any, Any]:
    """Fields shared by the config and the options flow."""
    schema: dict[Any, Any] = {
        vol.Required(
            CONF_WEEKDAYS, default=defaults.get(CONF_WEEKDAYS, DEFAULT_WEEKDAYS)
        ): SelectSelector(
            SelectSelectorConfig(
                options=WEEKDAYS,
                multiple=True,
                mode=SelectSelectorMode.LIST,
                translation_key=CONF_WEEKDAYS,
            )
        ),
        vol.Required(CONF_WEEKS, default=defaults.get(CONF_WEEKS, DEFAULT_WEEKS)): NumberSelector(
            NumberSelectorConfig(min=1, max=MAX_WEEKS, step=1, mode=NumberSelectorMode.BOX)
        ),
    }
    if with_fast:
        schema[
            vol.Required(
                CONF_FAST_MINUTES, default=defaults.get(CONF_FAST_MINUTES, DEFAULT_FAST_MINUTES)
            )
        ] = NumberSelector(
            NumberSelectorConfig(
                min=30, max=600, step=5, unit_of_measurement="min", mode=NumberSelectorMode.BOX
            )
        )
    return schema


def _clean(user_input: dict[str, Any]) -> dict[str, Any]:
    """Store numbers as int and weekdays sorted."""
    options = {
        CONF_WEEKDAYS: sorted(user_input[CONF_WEEKDAYS]),
        CONF_WEEKS: int(user_input[CONF_WEEKS]),
    }
    if CONF_FAST_MINUTES in user_input:
        options[CONF_FAST_MINUTES] = int(user_input[CONF_FAST_MINUTES])
    return options


class TrainFaresConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Train Fares."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the flow."""
        self._stations: list[Station] | None = None

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> TrainFaresOptionsFlow:
        """Return the options flow."""
        return TrainFaresOptionsFlow()

    def _client(self) -> OuigoClient:
        return OuigoClient(async_get_clientsession(self.hass))

    def _schema(self, stations: list[Station], user_input: dict[str, Any]) -> vol.Schema:
        options = [SelectOptionDict(value=s.code, label=s.name) for s in stations]
        station = SelectSelector(
            SelectSelectorConfig(options=options, mode=SelectSelectorMode.DROPDOWN)
        )
        return vol.Schema(
            {
                vol.Required(CONF_ORIGIN, default=user_input.get(CONF_ORIGIN, vol.UNDEFINED)): (
                    station
                ),
                vol.Required(
                    CONF_DESTINATION, default=user_input.get(CONF_DESTINATION, vol.UNDEFINED)
                ): station,
                **_watch_schema(user_input, with_fast=False),
            }
        )

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Pick origin, destination and the weekdays to watch."""
        errors: dict[str, str] = {}

        if self._stations is None:
            try:
                self._stations = await self._client().async_get_stations()
            except OuigoConnectionError:
                errors["base"] = "cannot_connect"
            except OuigoError:
                errors["base"] = "invalid_response"
            except Exception:
                _LOGGER.exception("Unexpected error loading the station list")
                errors["base"] = "unknown"
            if errors:
                # Empty form: submitting it retries the download.
                return self.async_show_form(
                    step_id="user", data_schema=vol.Schema({}), errors=errors
                )
            user_input = None

        if user_input is not None:
            by_code = {s.code: s for s in self._stations}
            origin = by_code.get(user_input[CONF_ORIGIN])
            destination = by_code.get(user_input[CONF_DESTINATION])
            if origin is None or destination is None:
                errors["base"] = "unknown_station"
            elif origin.code == destination.code or (
                origin.connected and destination.code not in origin.connected
            ):
                errors["base"] = "not_connected"
            elif not user_input[CONF_WEEKDAYS]:
                errors["base"] = "no_weekdays"
            else:
                await self.async_set_unique_id(f"{origin.code}_{destination.code}")
                self._abort_if_unique_id_configured()
                try:
                    # Check that the anonymous login still works before saving.
                    await self._client().async_login()
                except OuigoConnectionError:
                    errors["base"] = "cannot_connect"
                except OuigoError:
                    errors["base"] = "invalid_response"
                except Exception:
                    _LOGGER.exception("Unexpected error logging in")
                    errors["base"] = "unknown"
                else:
                    return self.async_create_entry(
                        title=f"{origin.short_name} → {destination.short_name}",
                        data={
                            CONF_ORIGIN: origin.code,
                            CONF_ORIGIN_NAME: origin.name,
                            CONF_DESTINATION: destination.code,
                            CONF_DESTINATION_NAME: destination.name,
                        },
                        options={**_clean(user_input), CONF_FAST_MINUTES: DEFAULT_FAST_MINUTES},
                    )

        return self.async_show_form(
            step_id="user",
            data_schema=self._schema(self._stations, user_input or {}),
            errors=errors,
        )


class TrainFaresOptionsFlow(OptionsFlowWithReload):
    """Change the weekdays, weeks and what counts as a fast train."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Show and save the options."""
        errors: dict[str, str] = {}
        if user_input is not None:
            if not user_input[CONF_WEEKDAYS]:
                errors["base"] = "no_weekdays"
            else:
                return self.async_create_entry(data=_clean(user_input))
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(_watch_schema(dict(self.config_entry.options), with_fast=True)),
            errors=errors,
        )
