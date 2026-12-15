"""Climate entity that drives a Mitsubishi MSZ-FD AC through an IR transmitter.

The transmitter is an infrared entity or a LocalTuyaIR remote entity.
IR_PROTOCOL.md in the repository root specifies the frame. The rules R1-R13
that this module follows are in §4 of that document.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from functools import partial
import logging
from typing import Any

from infrared_protocols.commands import Command

from homeassistant.components import infrared
from homeassistant.components.climate import (
    ATTR_HVAC_MODE,
    PRESET_ECO,
    PRESET_NONE,
    ClimateEntity,
    ClimateEntityFeature,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, Platform, UnitOfTemperature
from homeassistant.core import HomeAssistant, split_entity_id
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoredExtraData, RestoreEntity

from .const import (
    DEFAULT_INSTALL_POSITION,
    DEFAULT_MAX_TEMP,
    DEFAULT_MIN_TEMP,
    DEFAULT_REPEAT_GAP,
    DEFAULT_RETRIES,
    DOMAIN,
    FEATURE_DEFAULTS,
)
from .mitsubishi_protocol import (
    CARRIER_HZ,
    Area,
    Fan,
    InstallPos,
    Mode,
    Vane,
    WideVane,
    build_frame,
    modulate,
)

_LOGGER = logging.getLogger(__name__)

HVAC_TO_MODE = {
    HVACMode.AUTO: Mode.AUTO,
    HVACMode.COOL: Mode.COOL,
    HVACMode.DRY: Mode.DRY,
    HVACMode.HEAT: Mode.HEAT,
}
HVAC_MODES = [HVACMode.OFF, HVACMode.AUTO, HVACMode.COOL, HVACMode.HEAT, HVACMode.DRY]

# Option values. The frontend finds an icon and a label for each value through
# the entity's translation_key in icons.json and translations/en.json. Fan
# values reuse Home Assistant's own words where they exist.
FAN_TO_CODE = {
    "auto": Fan.AUTO,
    "low": Fan.LOW,
    "medium": Fan.MED,
    "high": Fan.HIGH,
    "super_high": Fan.SUPER_HIGH,
}
FAN_MODES = list(FAN_TO_CODE)

# swing_mode is VANE: the up/down airflow.
SWING_TO_VANE = {
    "auto": Vane.AUTO,
    "pos1": Vane.POS1,
    "pos2": Vane.POS2,
    "pos3": Vane.POS3,
    "pos4": Vane.POS4,
    "pos5": Vane.POS5,
    "swing": Vane.SWING,
}
SWING_MODES = list(SWING_TO_VANE)

# swing_horizontal_mode is the left/right airflow. The remote controls it with
# two buttons, AREA and WIDE VANE, but only one of them is active at a time
# (rule R3). One option list therefore holds both.
SWING_HORIZONTAL_TO_CODE: dict[str, tuple[Area, WideVane]] = {
    "area_auto": (Area.AUTO, WideVane.NONE),
    "area_left": (Area.LEFT, WideVane.NONE),
    "area_right": (Area.RIGHT, WideVane.NONE),
    "far_left": (Area.OFF, WideVane.FAR_LEFT),
    "left": (Area.OFF, WideVane.LEFT),
    "center": (Area.OFF, WideVane.CENTER),
    "right": (Area.OFF, WideVane.RIGHT),
    "far_right": (Area.OFF, WideVane.FAR_RIGHT),
    "swing": (Area.OFF, WideVane.SWING),
}
SWING_HORIZONTAL_MODES = list(SWING_HORIZONTAL_TO_CODE)
AREA_CHOICES = ("area_auto", "area_left", "area_right")
WIDE_VANE_MODES = [m for m in SWING_HORIZONTAL_MODES if m not in AREA_CHOICES]
DEFAULT_WIDE_VANE = "center"

# ECONO COOL is the preset eco. The remote display then shows VANE = SWING and
# the set temperature 2 °C higher, and the frame carries the same values
# (IR_PROTOCOL.md §3.10, rule R6).
ECONO_TEMP_RAISE = 2

INSTALL_TO_CODE = {
    "left": InstallPos.LEFT,
    "center": InstallPos.CENTER,
    "right": InstallPos.RIGHT,
}

type MitsubishiConfigEntry = ConfigEntry[MitsubishiRemoteClimate]


class MitsubishiCommand(Command):
    """One transmission from modulate(), as a command for the infrared platform."""

    def __init__(self, timings: list[int]) -> None:
        super().__init__(modulation=CARRIER_HZ)
        self._timings = timings

    def get_raw_timings(self) -> list[int]:
        # The platform wants each mark as a positive value and each space as a
        # negative value. modulate() alternates them, mark first.
        return [-t if i % 2 else t for i, t in enumerate(self._timings)]


class MitsubishiRemoteClimate(ClimateEntity, RestoreEntity):
    """A climate entity that encodes Mitsubishi frames and sends them as IR."""

    _attr_has_entity_name = True
    _attr_name = None  # the entity is the main feature of its device
    _attr_hvac_modes = HVAC_MODES
    _attr_fan_modes = FAN_MODES
    _attr_swing_modes = SWING_MODES
    _attr_min_temp = DEFAULT_MIN_TEMP
    _attr_max_temp = DEFAULT_MAX_TEMP
    _attr_target_temperature_step = 1
    # The unit of the temperatures that this entity works with: min_temp,
    # max_temp, the set temperature and the value that async_set_temperature
    # receives. The remote and the unit work in °C. Home Assistant shows the
    # temperatures in the unit of the system, and it converts a set temperature
    # to °C before this entity gets it.
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_translation_key = "mitsubishi_ac"
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.FAN_MODE
        | ClimateEntityFeature.SWING_MODE
        | ClimateEntityFeature.SWING_HORIZONTAL_MODE
        | ClimateEntityFeature.PRESET_MODE
    )

    def __init__(
        self,
        *,
        unique_id: str,
        name: str,
        transmitter: str,
        retries: float = DEFAULT_RETRIES,
        repeat_gap: float = DEFAULT_REPEAT_GAP,
        install_position: str = DEFAULT_INSTALL_POSITION,
    ) -> None:
        """Create the entity for one AC.

        `transmitter` is the entity registry ID of an infrared entity or of a
        LocalTuyaIR remote entity. An entity ID also works.
        """
        self._transmitter = transmitter
        self._retries = max(1, int(retries))
        self._repeat_gap = max(0.0, float(repeat_gap))
        self._install_pos = INSTALL_TO_CODE[install_position]
        self._attr_unique_id = unique_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, unique_id)},
            name=name,
            manufacturer="Mitsubishi Electric",
            model="MSZ-FD25VA / MSZ-FD35VA",
        )

        self._attr_hvac_mode = HVACMode.OFF
        self._attr_native_target_temperature = 24
        self._attr_fan_mode = "auto"
        self._attr_swing_mode = "auto"
        self._attr_swing_horizontal_mode = "area_auto"
        # The WIDE_VANE position to use when no AREA choice is active (rule R5).
        self._last_wide_vane = DEFAULT_WIDE_VANE
        self._power = False
        # The mode that power-on returns to. It is stored across restarts.
        self._active_mode: HVACMode = HVACMode.COOL
        # ECONO COOL (preset eco). Only True while COOL is the mode (rule R6).
        self._econo = False

        # i-see / clean / plasma. This entity owns them because it owns the
        # frame and the transport. The switches in switch.py call
        # `async_set_feature`.
        self.feature_states: dict[str, bool] = dict(FEATURE_DEFAULTS)
        # The switch entities register here so a feature change made by the
        # climate entity itself reaches their Home Assistant state too.
        self._feature_state_writers: dict[str, Callable[[bool], None]] = {}

    # -- helpers ----------------------------------------------------------

    @property
    def swing_horizontal_mode(self) -> str:
        """Return the left/right airflow choice.

        Rule R4: AREA needs i-see. Without i-see, the stored WIDE_VANE
        position applies instead of an AREA choice.
        """
        choice = self._attr_swing_horizontal_mode
        if choice in AREA_CHOICES and not self.feature_states["isee"]:
            return self._last_wide_vane
        return choice

    @property
    def swing_horizontal_modes(self) -> list[str]:
        """Return the left/right airflow values that the unit accepts now.

        Rule R4: AREA needs i-see, so the AREA choices are in the list only
        while i-see is on. Home Assistant rejects a value that is not in the
        list before it calls async_set_swing_horizontal_mode.
        """
        return SWING_HORIZONTAL_MODES if self.feature_states["isee"] else WIDE_VANE_MODES

    @property
    def native_target_temperature(self) -> int:
        """Return the set temperature that the remote shows and sends, in °C.

        ECONO COOL shows it 2 °C higher. The entity stores the value without
        the raise, so the value comes back when ECONO COOL ends.
        """
        if self._econo:
            return min(
                self._attr_native_target_temperature + ECONO_TEMP_RAISE,
                DEFAULT_MAX_TEMP,
            )
        return self._attr_native_target_temperature

    @property
    def swing_mode(self) -> str:
        """Return the up/down airflow. ECONO COOL shows and sends swing."""
        return "swing" if self._econo else self._attr_swing_mode

    @property
    def preset_mode(self) -> str:
        """Return eco while ECONO COOL is on."""
        return PRESET_ECO if self._econo else PRESET_NONE

    @property
    def preset_modes(self) -> list[str]:
        """Return the presets that the unit accepts now.

        Rule R6: ECONO COOL works only in COOL. The manuals do not name
        power-off as an end of ECONO COOL, so eco stays in the list while the
        unit is off with COOL as its mode.
        """
        if self._active_mode == HVACMode.COOL:
            return [PRESET_NONE, PRESET_ECO]
        return [PRESET_NONE]

    def _current_code(self, **overrides: Any) -> bytes:
        """Encode the current state. `overrides` replace build_frame fields."""
        area, wide_vane = SWING_HORIZONTAL_TO_CODE[self.swing_horizontal_mode]
        fields: dict[str, Any] = {
            "power": self._power,
            "mode": HVAC_TO_MODE[self._active_mode],
            "temperature": self.native_target_temperature,
            "fan": FAN_TO_CODE[self.fan_mode],
            "vane": SWING_TO_VANE[self.swing_mode],
            "wide_vane": wide_vane,
            "area": area,
            "isee": self.feature_states["isee"],
            "install_pos": self._install_pos,
            "clean": self.feature_states["clean"],
            "plasma": self.feature_states["plasma"],
            "econo_cool": self._econo,
        }
        fields.update(overrides)
        return build_frame(**fields)

    async def async_set_feature(self, key: str, value: bool) -> None:
        """Set i-see, clean or plasma, then transmit if the unit is on.

        Rules R4 and R5: when i-see turns off, an AREA choice changes to the
        stored WIDE_VANE position.
        """
        self.feature_states[key] = value
        if (
            key == "isee"
            and not value
            and self._attr_swing_horizontal_mode in AREA_CHOICES
        ):
            self._attr_swing_horizontal_mode = self._last_wide_vane
        await self.async_send_current_state()

    def register_feature_state_writer(
        self, feature: str, write_state: Callable[[bool], None]
    ) -> None:
        """Let a feature switch keep its HA state in sync with this entity."""
        self._feature_state_writers[feature] = write_state

    def _consume_clean_after_power_off(self) -> None:
        """Clear CLEAN after the power-off frame that carries it.

        Deliberate divergence from the remote, whose ON/OFF button does not
        clear CLEAN. The frame above still carries CLEAN = 1 so the unit runs
        the clean cycle; only after it goes out does the switch turn off.
        """
        if self._power or not self.feature_states["clean"]:
            return
        self.feature_states["clean"] = False
        if write_state := self._feature_state_writers.get("clean"):
            write_state(False)

    async def async_send_current_state(self) -> None:
        """Transmit the current state if the unit is on, then update the UI.

        The frame carries the power bit, so a transmission while the unit is
        off would turn it on.
        """
        if self._power:
            await self._send(self._current_code())
        self.async_write_ha_state()

    async def async_send_command(
        self,
        *,
        hvac_mode: str,
        temperature: int,
        fan_mode: str,
        power: bool = True,
    ) -> None:
        """Encode and send one frame for the force_send action. Change no state.

        VANE is AUTO and ECONO COOL is off. The other fields keep the entity's
        current state.
        """
        frame = self._current_code(
            power=power and hvac_mode != HVACMode.OFF,
            mode=HVAC_TO_MODE.get(hvac_mode, HVAC_TO_MODE[self._active_mode]),
            temperature=temperature,
            fan=FAN_TO_CODE[fan_mode],
            vane=Vane.AUTO,
            econo_cool=False,
        )
        await self._send(frame)

    async def _send(self, frame: bytes) -> None:
        """Send one frame through the transmitter, `retries` times."""
        # The stored registry ID follows a rename of the transmitter entity.
        entity_id = er.async_resolve_entity_id(er.async_get(self.hass), self._transmitter)
        if entity_id is None:
            raise HomeAssistantError(
                "The IR transmitter entity no longer exists. Reconfigure the integration."
            )
        timings = modulate(frame)
        if split_entity_id(entity_id)[0] == Platform.INFRARED:
            send = partial(
                infrared.async_send_command,
                self.hass,
                entity_id,
                MitsubishiCommand(timings),
                context=self._context,
            )
        else:
            # LocalTuyaIR's `remote.send_command` has no built-in Mitsubishi
            # protocol, so the frame goes out as a raw timing list.
            send = partial(
                self.hass.services.async_call,
                Platform.REMOTE,
                "send_command",
                {"entity_id": entity_id, "command": "raw:" + ",".join(map(str, timings))},
                blocking=True,
            )

        # Tuya IR blasters sometimes drop a transmission, so send it again
        # after a short gap.
        sent = False
        last_error: HomeAssistantError | None = None
        for attempt in range(self._retries):
            try:
                await send()
                sent = True
            except HomeAssistantError as err:
                last_error = err
                _LOGGER.exception(
                    "Failed to send IR command (attempt %d/%d)",
                    attempt + 1,
                    self._retries,
                )
            if attempt < self._retries - 1:
                await asyncio.sleep(self._repeat_gap)
        if not sent:
            raise last_error or HomeAssistantError("Failed to send IR command")

    # -- climate callbacks --------------------------------------------------

    def _set_mode(self, hvac_mode: str) -> None:
        """Set the power and the mode. Send nothing.

        Rule R6: a change to a mode other than COOL ends ECONO COOL.
        Power-off keeps the mode, so it keeps ECONO COOL.
        """
        self._attr_hvac_mode = HVACMode(hvac_mode)
        self._power = self._attr_hvac_mode != HVACMode.OFF
        if self._power:
            self._active_mode = self._attr_hvac_mode
        if self._active_mode != HVACMode.COOL:
            self._econo = False

    async def async_set_hvac_mode(self, hvac_mode: str) -> None:
        # Rule R1: the power-off frame is the full state with POWER = 0. It
        # also carries CLEAN, which the unit reads when it stops (R8). CLEAN
        # then turns off in Home Assistant, after the frame has gone out.
        self._set_mode(hvac_mode)
        await self._send(self._current_code())
        self._consume_clean_after_power_off()
        self.async_write_ha_state()

    async def async_set_temperature(self, **kwargs) -> None:
        """Set the temperature, and the mode if the action has `hvac_mode`.

        Home Assistant passes `hvac_mode` on without a check against
        hvac_modes, so this method checks it. One frame carries both changes.
        """
        mode = kwargs.get(ATTR_HVAC_MODE)
        if mode is not None:
            if mode not in self.hvac_modes:
                raise ServiceValidationError(
                    translation_domain="climate",
                    translation_key="not_valid_hvac_mode",
                    translation_placeholders={
                        "mode": mode,
                        "modes": ", ".join(self.hvac_modes),
                    },
                )
            self._set_mode(mode)
        if ATTR_TEMPERATURE in kwargs:
            temp = int(round(kwargs[ATTR_TEMPERATURE]))
            if self._econo:
                # The entity shows the raised value, but it stores the value
                # without the raise. 16 or 17 °C therefore shows as 18 °C.
                temp = max(DEFAULT_MIN_TEMP, temp - ECONO_TEMP_RAISE)
            self._attr_native_target_temperature = temp
        # A mode change always sends, as async_set_hvac_mode does.
        if self._power or mode is not None:
            await self._send(self._current_code())
            self._consume_clean_after_power_off()
        self.async_write_ha_state()

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        self._attr_fan_mode = fan_mode
        await self.async_send_current_state()

    async def async_set_swing_mode(self, swing_mode: str) -> None:
        """Set VANE (up/down airflow). Rule R6: a VANE change ends ECONO COOL."""
        self._attr_swing_mode = swing_mode
        self._econo = False
        await self.async_send_current_state()

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Turn ECONO COOL on (eco) or off (none).

        Home Assistant has already checked the value against preset_modes,
        so eco arrives only while COOL is the mode (rule R6).
        """
        self._econo = preset_mode == PRESET_ECO
        await self.async_send_current_state()

    async def async_set_swing_horizontal_mode(self, swing_horizontal_mode: str) -> None:
        """Set AREA or WIDE_VANE (left/right airflow)."""
        if swing_horizontal_mode not in AREA_CHOICES:
            self._last_wide_vane = swing_horizontal_mode
        self._attr_swing_horizontal_mode = swing_horizontal_mode
        await self.async_send_current_state()

    # -- state restoration -------------------------------------------------

    @property
    def extra_restore_state_data(self) -> RestoredExtraData:
        """Return the state that the climate attributes cannot express.

        Home Assistant stores only the shown values. An `off` entity would
        forget the mode that it returns to, ECONO COOL would hide the set
        temperature and VANE from before, and an AREA choice would hide the
        last WIDE_VANE position.
        """
        return RestoredExtraData(
            {
                "active_mode": str(self._active_mode),
                "hvac_mode": str(self._attr_hvac_mode),
                # The key keeps the name that earlier versions stored, so a set
                # temperature that they saved still restores.
                "target_temperature": self._attr_native_target_temperature,
                "fan_mode": self._attr_fan_mode,
                "swing_mode": self._attr_swing_mode,
                "swing_horizontal_mode": self._attr_swing_horizontal_mode,
                "last_wide_vane": self._last_wide_vane,
                "econo": self._econo,
            }
        )

    async def async_added_to_hass(self) -> None:
        """Restore the last known state after a restart or a reload. Send no IR.

        Each stored value must be valid. A bad value keeps the default.
        """
        await super().async_added_to_hass()
        if (extra := await self.async_get_last_extra_data()) is None:
            return
        stored = extra.as_dict()

        if (active := stored.get("active_mode")) in HVAC_TO_MODE:
            self._active_mode = HVACMode(active)
        if (mode := stored.get("hvac_mode")) in HVAC_MODES:
            self._attr_hvac_mode = HVACMode(mode)
            self._power = self._attr_hvac_mode != HVACMode.OFF
        temp = stored.get("target_temperature")
        if type(temp) is int and DEFAULT_MIN_TEMP <= temp <= DEFAULT_MAX_TEMP:
            self._attr_native_target_temperature = temp
        if (fan := stored.get("fan_mode")) in FAN_TO_CODE:
            self._attr_fan_mode = fan
        if (swing := stored.get("swing_mode")) in SWING_TO_VANE:
            self._attr_swing_mode = swing
        if (swing_h := stored.get("swing_horizontal_mode")) in SWING_HORIZONTAL_TO_CODE:
            self._attr_swing_horizontal_mode = swing_h
        if (last_wide := stored.get("last_wide_vane")) in WIDE_VANE_MODES:
            self._last_wide_vane = last_wide
        # Rule R6: ECONO COOL only with COOL as the mode.
        self._econo = stored.get("econo") is True and self._active_mode == HVACMode.COOL

        # No IR here. The link is one-way, so a transmission at startup would
        # undo any change made with the handheld remote while HA was down.
        _LOGGER.info(
            "%s restored: mode=%s temp=%s fan=%s swing=%s swing_h=%s preset=%s"
            " (no IR sent)",
            self.entity_id,
            self._attr_hvac_mode,
            self._attr_native_target_temperature,
            self._attr_fan_mode,
            self._attr_swing_mode,
            self._attr_swing_horizontal_mode,
            self.preset_mode,
        )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MitsubishiConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the climate entity that __init__.py created for the config entry."""
    async_add_entities([entry.runtime_data])
