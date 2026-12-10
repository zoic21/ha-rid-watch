"""Configure the ESPHome receivers used by Rid Watch."""

from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.const import UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.selector import (
    DeviceSelector,
    DeviceSelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
)

from .const import (
    CONF_RECEIVERS,
    CONF_TIMEOUT,
    DEFAULT_TIMEOUT,
    DOMAIN,
    MAX_TIMEOUT,
    MIN_TIMEOUT,
)
from .coordinator import RidWatchConfigEntry

_ESPHOME_DOMAIN = "esphome"
_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_RECEIVERS): DeviceSelector(
            DeviceSelectorConfig(filter={"integration": _ESPHOME_DOMAIN}, multiple=True)
        ),
        vol.Required(CONF_TIMEOUT, default=DEFAULT_TIMEOUT): NumberSelector(
            NumberSelectorConfig(
                min=MIN_TIMEOUT,
                max=MAX_TIMEOUT,
                step=1,
                mode=NumberSelectorMode.BOX,
                unit_of_measurement=UnitOfTime.SECONDS,
            )
        ),
    }
)


@callback
def _receiver_errors(hass: HomeAssistant, device_ids: list[str]) -> dict[str, str]:
    """Validate device selection against the actual device registry."""
    registry = dr.async_get(hass)
    if not device_ids or any(
        (device := registry.async_get(device_id)) is None
        or not any(kind == dr.CONNECTION_NETWORK_MAC for kind, _ in device.connections)
        or not any(
            (entry := hass.config_entries.async_get_entry(entry_id)) is not None
            and entry.domain == _ESPHOME_DOMAIN
            for entry_id in device.config_entries
        )
        for device_id in device_ids
    ):
        return {CONF_RECEIVERS: "invalid_receivers"}
    return {}


def _entry_data(user_input: dict[str, Any]) -> dict[str, Any]:
    """Normalize selector values for config entry storage."""
    return {
        CONF_RECEIVERS: sorted(set(user_input[CONF_RECEIVERS])),
        CONF_TIMEOUT: int(user_input[CONF_TIMEOUT]),
    }


class RidWatchConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Set up a single Rid Watch installation from the UI."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Ask for one or more ESPHome receivers and the expiry delay."""
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _receiver_errors(self.hass, user_input[CONF_RECEIVERS])
            if not errors:
                return self.async_create_entry(
                    title="Rid Watch", data=_entry_data(user_input)
                )
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(_SCHEMA, user_input),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: RidWatchConfigEntry,
    ) -> config_entries.OptionsFlow:
        """Edit receivers and expiry without setting up a new integration."""
        return RidWatchOptionsFlow()


class RidWatchOptionsFlow(config_entries.OptionsFlowWithReload):
    """Configure an existing Rid Watch installation."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Show the current options and reload after changes."""
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _receiver_errors(self.hass, user_input[CONF_RECEIVERS])
            if not errors:
                return self.async_create_entry(data=_entry_data(user_input))
        current = self.config_entry.data | self.config_entry.options
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                _SCHEMA, current if user_input is None else user_input
            ),
            errors=errors,
        )
