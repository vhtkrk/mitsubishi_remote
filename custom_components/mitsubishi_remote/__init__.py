"""Mitsubishi MSZ-FD AC control through an IR transmitter in Home Assistant.

Add the integration in Settings → Devices & services. Each config entry is one
AC. The entry `data` holds the IR transmitter: an infrared entity. The flow
stores its entity registry ID, so the integration keeps working when someone
renames the transmitter entity. The entry `options` hold the install position,
the retries and the repeat gap.

Each entry gets one device with a climate entity and three switches (I-See,
Clean, Plasma). The climate entity owns the frame state and the transport, so
this module creates it and keeps it in `entry.runtime_data`. Both platforms
read it from there. IR_PROTOCOL.md in the repository root describes the frame.
"""

from __future__ import annotations

import probatio

from homeassistant.const import ATTR_TEMPERATURE, Platform
from homeassistant.core import HomeAssistant, split_entity_id
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import config_validation as cv, entity_registry as er, service
from homeassistant.helpers.typing import ConfigType

from .climate import (
    FAN_MODES,
    HVAC_MODES,
    MitsubishiConfigEntry,
    MitsubishiRemoteClimate,
)
from .const import (
    CONF_INSTALL_POSITION,
    CONF_REPEAT_GAP,
    CONF_RETRIES,
    CONF_TRANSMITTER,
    DEFAULT_MAX_TEMP,
    DEFAULT_MIN_TEMP,
    DOMAIN,
    SERVICE_FORCE_SEND,
)

PLATFORMS = [Platform.CLIMATE, Platform.SWITCH]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

FORCE_SEND_SCHEMA = {
    probatio.Required("hvac_mode"): probatio.In(HVAC_MODES),
    probatio.Optional(ATTR_TEMPERATURE, default=24): probatio.All(
        probatio.Coerce(int), probatio.Range(min=DEFAULT_MIN_TEMP, max=DEFAULT_MAX_TEMP)
    ),
    probatio.Optional("fan_mode", default="auto"): probatio.In(FAN_MODES),
    probatio.Optional("power", default=True): cv.boolean,
}


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the debug action `mitsubishi_remote.force_send`.

    It sends one frame to each climate entity in its target and changes no
    entity state.
    """
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        SERVICE_FORCE_SEND,
        entity_domain=Platform.CLIMATE,
        schema=FORCE_SEND_SCHEMA,
        func="async_send_command",
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: MitsubishiConfigEntry) -> bool:
    """Set up one AC: its climate entity and its three switches."""
    transmitter = er.async_resolve_entity_id(
        er.async_get(hass), entry.data[CONF_TRANSMITTER]
    )
    if transmitter is None or split_entity_id(transmitter)[0] != Platform.INFRARED:
        raise ConfigEntryError(
            "The IR transmitter must be an infrared entity. "
            "Reconfigure the integration and select an infrared entity."
        )
    entry.runtime_data = MitsubishiRemoteClimate(
        unique_id=entry.entry_id,
        name=entry.title,
        transmitter=entry.data[CONF_TRANSMITTER],
        retries=entry.options[CONF_RETRIES],
        repeat_gap=entry.options[CONF_REPEAT_GAP],
        install_position=entry.options[CONF_INSTALL_POSITION],
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: MitsubishiConfigEntry) -> bool:
    """Unload one AC."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
