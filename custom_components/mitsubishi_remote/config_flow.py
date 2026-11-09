"""Config flow for the Mitsubishi MSZ-FD AC (IR remote).

The user step adds one AC. The reconfigure step changes its IR transmitter.
The options flow changes the install position, the retries and the repeat
gap, and then reloads the entry.
"""

from __future__ import annotations

from typing import Any

import probatio

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_NAME, Platform
from homeassistant.core import HomeAssistant, callback, split_entity_id
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.selector import (
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    TextSelector,
)

from .const import (
    CONF_INSTALL_POSITION,
    CONF_REPEAT_GAP,
    CONF_RETRIES,
    CONF_TRANSMITTER,
    DEFAULT_INSTALL_POSITION,
    DEFAULT_NAME,
    DEFAULT_REPEAT_GAP,
    DEFAULT_RETRIES,
    DOMAIN,
    INSTALL_POSITIONS,
    LOCALTUYA_RC,
)

# Infrared entities, and the remote entities of LocalTuyaIR. Other remote
# integrations expect their own command formats.
TRANSMITTER_SELECTOR = EntitySelector(
    EntitySelectorConfig(
        filter=[
            {"domain": Platform.INFRARED},
            {"domain": Platform.REMOTE, "integration": LOCALTUYA_RC},
        ]
    )
)
INSTALL_POSITION_SELECTOR = SelectSelector(
    SelectSelectorConfig(options=INSTALL_POSITIONS, translation_key=CONF_INSTALL_POSITION)
)

USER_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_NAME, default=DEFAULT_NAME): TextSelector(),
        probatio.Required(CONF_TRANSMITTER): TRANSMITTER_SELECTOR,
        probatio.Required(
            CONF_INSTALL_POSITION, default=DEFAULT_INSTALL_POSITION
        ): INSTALL_POSITION_SELECTOR,
    }
)
RECONFIGURE_SCHEMA = probatio.Schema({probatio.Required(CONF_TRANSMITTER): TRANSMITTER_SELECTOR})
OPTIONS_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_INSTALL_POSITION): INSTALL_POSITION_SELECTOR,
        probatio.Required(CONF_RETRIES): NumberSelector(
            NumberSelectorConfig(min=1, max=5, step=1, mode=NumberSelectorMode.BOX)
        ),
        probatio.Required(CONF_REPEAT_GAP): NumberSelector(
            NumberSelectorConfig(
                min=0, max=2, step=0.05, unit_of_measurement="s", mode=NumberSelectorMode.BOX
            )
        ),
    }
)


def _transmitter_ref(hass: HomeAssistant, value: str) -> str | None:
    """Return what the entry stores for a transmitter, or None if it cannot send.

    The selector filters the choices in the UI, but a flow can also come from
    the API, so this function checks the entity again. The entry stores the
    entity registry ID, which stays the same when someone renames the entity.
    An entity without a registry entry is stored by its entity ID.
    """
    registry = er.async_get(hass)
    if (entity_id := er.async_resolve_entity_id(registry, value)) is None:
        return None
    entry = registry.async_get(entity_id)
    domain = split_entity_id(entity_id)[0]
    if domain == Platform.INFRARED or (
        domain == Platform.REMOTE and entry is not None and entry.platform == LOCALTUYA_RC
    ):
        return entry.id if entry is not None else entity_id
    return None


class MitsubishiRemoteConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add one Mitsubishi AC, or change its IR transmitter."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> MitsubishiRemoteOptionsFlow:
        """Return the options flow."""
        return MitsubishiRemoteOptionsFlow()

    def _transmitter_error(self, ref: str | None, entry_id: str | None = None) -> str | None:
        """Return the error key for the transmitter field, or None if it is usable.

        One transmitter drives one AC. `entry_id` is the entry that may keep it.
        """
        if ref is None:
            return "invalid_transmitter"
        if any(
            entry.data[CONF_TRANSMITTER] == ref and entry.entry_id != entry_id
            for entry in self._async_current_entries(include_ignore=False)
        ):
            return "transmitter_in_use"
        return None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the name, the IR transmitter and the install position."""
        errors: dict[str, str] = {}
        if user_input is not None:
            ref = _transmitter_ref(self.hass, user_input[CONF_TRANSMITTER])
            if (error := self._transmitter_error(ref)) is None:
                return self.async_create_entry(
                    title=user_input[CONF_NAME],
                    data={CONF_TRANSMITTER: ref},
                    options={
                        CONF_INSTALL_POSITION: user_input[CONF_INSTALL_POSITION],
                        CONF_RETRIES: DEFAULT_RETRIES,
                        CONF_REPEAT_GAP: DEFAULT_REPEAT_GAP,
                    },
                )
            errors[CONF_TRANSMITTER] = error
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(USER_SCHEMA, user_input),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the IR transmitter. The entities keep their IDs and state."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            ref = _transmitter_ref(self.hass, user_input[CONF_TRANSMITTER])
            if (error := self._transmitter_error(ref, entry.entry_id)) is None:
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_TRANSMITTER: ref}
                )
            errors[CONF_TRANSMITTER] = error
        current = er.async_resolve_entity_id(
            er.async_get(self.hass), entry.data[CONF_TRANSMITTER]
        )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                RECONFIGURE_SCHEMA, user_input or {CONF_TRANSMITTER: current}
            ),
            errors=errors,
        )


class MitsubishiRemoteOptionsFlow(OptionsFlowWithReload):
    """Change the install position, the retries and the repeat gap."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the options. The entry reloads when they change."""
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                OPTIONS_SCHEMA, self.config_entry.options
            ),
        )
