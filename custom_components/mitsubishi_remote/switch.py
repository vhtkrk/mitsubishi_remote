"""Switch entities for the Mitsubishi AC's independent on/off features.

i-see, clean and plasma are independent of each other and of the climate
mode, so they are switches and not `preset_mode` values (a preset list would
make them exclude each other). Their bits (IR_PROTOCOL.md):

    i-see     byte 6,  bit 6  (0x40)  §3.3
    clean     byte 14, bit 2  (0x04)  §3.10
    plasma    byte 15, bit 6  (0x40)  §3.11

The climate entity owns the frame. A switch only changes a feature and asks
the climate entity to transmit. Each switch restores its own state after a
restart and never transmits on startup, because the IR link is one-way. The
names and icons come from translations/en.json and icons.json.
"""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .climate import MitsubishiConfigEntry, MitsubishiRemoteClimate
from .const import DOMAIN, FEATURE_DEFAULTS

_LOGGER = logging.getLogger(__name__)


class MitsubishiFeatureSwitch(SwitchEntity, RestoreEntity):
    """One independent on/off feature of the Mitsubishi IR frame."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, climate: MitsubishiRemoteClimate, feature: str) -> None:
        """Attach a feature switch to the climate entity that owns the frame."""
        self._climate = climate
        self._feature = feature
        self._attr_translation_key = feature
        self._attr_unique_id = f"{climate.unique_id}_{feature}"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, climate.unique_id)})
        self._attr_is_on = climate.feature_states[feature]
        climate.register_feature_state_writer(feature, self._write_state_from_climate)

    def _write_state_from_climate(self, value: bool) -> None:
        """Reflect a feature change that the climate entity made itself.

        CLEAN is one-shot: the climate entity clears it after the power-off
        frame, which must still carry CLEAN = 1 (rule R8).
        """
        self._attr_is_on = value
        self.async_write_ha_state()

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the feature on and transmit the resulting frame."""
        await self._async_set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the feature off and transmit the resulting frame."""
        await self._async_set(False)

    async def _async_set(self, value: bool) -> None:
        if self._attr_is_on == value:
            self.async_write_ha_state()
            return
        self._attr_is_on = value
        await self._climate.async_set_feature(self._feature, value)
        self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        """Restore the last known switch position without transmitting."""
        await super().async_added_to_hass()

        if (last_state := await self.async_get_last_state()) is None:
            return  # no history: the climate entity's default applies

        restored = last_state.state == "on"
        self._attr_is_on = restored
        self._climate.feature_states[self._feature] = restored
        # The climate state depends on the features: its left/right list has
        # the AREA choices only while i-see is on (rule R4). If the climate
        # entity is already in Home Assistant, write its state again. If not,
        # its first state write includes the restored value.
        if self._climate.hass is not None:
            self._climate.async_write_ha_state()
        _LOGGER.debug(
            "%s restored: %s (no IR sent)",
            self.entity_id,
            "on" if restored else "off",
        )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MitsubishiConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add one switch per feature for the AC of the config entry."""
    async_add_entities(
        MitsubishiFeatureSwitch(entry.runtime_data, feature) for feature in FEATURE_DEFAULTS
    )
