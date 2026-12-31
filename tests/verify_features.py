"""Regression tests for the i-see / clean / plasma switch entities.

Covers the three feature bits, the climate entity's ownership of them, the
switch platform setup, the names and icons, restoration (which must never
transmit), and rule R4: i-see off cancels an AREA choice.

The climate entity here records its frames instead of sending them.
verify_integration.py checks the real transport.
"""

from __future__ import annotations

import asyncio
from datetime import time
import json
from pathlib import Path
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from custom_components.mitsubishi_remote import switch as switch_mod  # noqa: E402
from custom_components.mitsubishi_remote.climate import (  # noqa: E402
    MitsubishiRemoteClimate,
)
from custom_components.mitsubishi_remote.const import (  # noqa: E402
    DOMAIN,
    FEATURE_DEFAULTS,
)
from custom_components.mitsubishi_remote.mitsubishi_protocol import (  # noqa: E402
    Area,
    InstallPos,
    Mode,
    WideVane,
    build_frame,
)
from custom_components.mitsubishi_remote.switch import (  # noqa: E402
    MitsubishiFeatureSwitch,
)

COMPONENT = ROOT / "custom_components" / "mitsubishi_remote"
RESULTS: list[tuple[bool, str]] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    RESULTS.append((bool(condition), name))
    mark = "PASS" if condition else "FAIL"
    print(f"[{mark}] {name}" + (f"  -- {detail}" if detail and not condition else ""))


def checksum_ok(frame: bytes) -> bool:
    return frame[17] == sum(frame[:17]) % 256


def build(**kw) -> bytes:
    """COOL 24 with all three features on and WIDE_VANE = CENTER, with `kw` changed.

    WIDE_VANE (not AREA) is active, so i-see can turn off without breaking
    rule R4 (IR_PROTOCOL.md §4).
    """
    fields: dict = {
        "power": True, "mode": Mode.COOL, "temperature": 24, "clock": time(0, 0),
        "area": Area.OFF, "wide_vane": WideVane.CENTER,
        "isee": True, "clean": True, "plasma": True,
    }
    fields.update(kw)
    return build_frame(**fields)


# --- fakes -----------------------------------------------------------------

class FakeState:
    def __init__(self, state: str) -> None:
        self.state = state
        self.attributes: dict = {}


def make_climate(**kw) -> MitsubishiRemoteClimate:
    """A climate entity that is "in Home Assistant" and records frames in `sent`."""
    entity = MitsubishiRemoteClimate(
        unique_id="study", name="Study AC", transmitter="infrared.blaster", **kw
    )
    entity.hass = SimpleNamespace()  # the switches only check it for None
    entity.async_write_ha_state = lambda *a, **k: None  # type: ignore[assignment]
    entity.entity_id = "climate.study_ac"
    entity.sent = []

    async def fake_send(frame: bytes) -> None:
        entity.sent.append(frame)

    entity._send = fake_send  # type: ignore[assignment]
    return entity


def make_switch(climate, key, last_state=None) -> MitsubishiFeatureSwitch:
    sw = MitsubishiFeatureSwitch(climate, key)
    sw.hass = SimpleNamespace()
    sw.async_write_ha_state = lambda *a, **k: None  # type: ignore[assignment]
    sw.entity_id = f"switch.study_ac_{key}"

    # `async_get_last_state` is the seam HA provides, and the same one the other
    # suites override. Stubbing it here avoids standing up HA's real Store
    # machinery just to test restoration logic.
    async def _last_state():
        return last_state

    sw.async_get_last_state = _last_state  # type: ignore[assignment]
    return sw


# --- tests -----------------------------------------------------------------

def test_bit_values() -> None:
    on = build()
    off = build(isee=False, clean=False, plasma=False)
    check("i-see on sets b6 bit6", on[6] & 0x40 == 0x40, f"b6 {on[6]:#04x}")
    check("i-see off clears b6 bit6", off[6] & 0x40 == 0, f"b6 {off[6]:#04x}")
    check("clean on sets b14 bit2", on[14] & 0x04 == 0x04, f"b14 {on[14]:#04x}")
    check("clean off clears b14 bit2", off[14] & 0x04 == 0, f"b14 {off[14]:#04x}")
    check("plasma on sets b15 bit6", on[15] & 0x40 == 0x40, f"b15 {on[15]:#04x}")
    check("plasma off clears b15 bit6", off[15] & 0x40 == 0, f"b15 {off[15]:#04x}")
    check("byte 14 keeps INSTALL_POS = CENTER (0x10) under CLEAN",
          off[14] == 0x10 and on[14] == 0x14, f"{off[14]:#04x} {on[14]:#04x}")
    check("checksums valid", checksum_ok(on) and checksum_ok(off))


def test_each_bit_independent() -> None:
    """Toggling one feature must change exactly one byte."""
    base = build()
    combos = {
        "isee": build(isee=False),
        "clean": build(clean=False),
        "plasma": build(plasma=False),
    }
    for key, frame in combos.items():
        changed = [i for i in range(17) if frame[i] != base[i]]
        # byte 17 is the checksum and legitimately changes too
        expected = {"isee": 6, "clean": 14, "plasma": 15}[key]
        check(f"{key} off changes only byte {expected}", changed == [expected],
              f"changed {changed}")
        check(f"{key} off keeps checksum valid", checksum_ok(frame))


def test_byte15_only_plasma() -> None:
    for pos in InstallPos:
        f = build(install_pos=pos)
        check(f"INSTALL_POS {pos.name} leaves byte 15 = PLASMA only", f[15] == 0x40,
              f"b15 {f[15]:#04x}")


def test_climate_owns_features() -> None:
    climate = make_climate()
    check("climate starts with default feature states",
          climate.feature_states == FEATURE_DEFAULTS,
          str(climate.feature_states))

    frame = climate._current_code()
    check("default frame carries all three bits on",
          bool((frame[6] & 0x40) and (frame[14] & 0x04) and (frame[15] & 0x40)),
          frame.hex())

    climate.feature_states["clean"] = False
    frame = climate._current_code()
    check("clearing clean drops b14 bit2", frame[14] & 0x04 == 0)
    check("clearing clean leaves i-see/plasma", bool((frame[6] & 0x40) and (frame[15] & 0x40)))


def test_switch_entities() -> None:
    climate = make_climate()
    switches = [MitsubishiFeatureSwitch(climate, key) for key in FEATURE_DEFAULTS]
    check("switch keys", [s._feature for s in switches] == ["isee", "clean", "plasma"])
    check("names come from the translation keys",
          all(s.has_entity_name and s.translation_key == s._feature for s in switches))
    check("unique ids come from the climate unique id",
          [s.unique_id for s in switches] == ["study_isee", "study_clean", "study_plasma"],
          str([s.unique_id for s in switches]))
    check("climate entity and switches share one device",
          climate.device_info.identifiers == {(DOMAIN, "study")}
          and all(s.device_info.identifiers == {(DOMAIN, "study")} for s in switches))
    check("climate entity: the device name is its name",
          climate.has_entity_name and climate.name is None
          and climate.device_info.name == "Study AC")
    check("switch inherits current state",
          all(s.is_on == FEATURE_DEFAULTS[s._feature] for s in switches))

    # Every switch needs a name and an icon, or the card shows a blank dot.
    names = json.loads((COMPONENT / "translations" / "en.json").read_text())["entity"]["switch"]
    icons = json.loads((COMPONENT / "icons.json").read_text())["entity"]["switch"]
    for key in FEATURE_DEFAULTS:
        check(f"{key} has a name and an icon",
              bool(names[key]["name"]) and icons[key]["default"].startswith("mdi:"))


def test_switch_setup_entry() -> None:
    """The switch platform adds one switch per feature for the entry's climate entity."""
    climate = make_climate()
    added: list = []
    asyncio.run(switch_mod.async_setup_entry(
        None, SimpleNamespace(runtime_data=climate), lambda entities: added.extend(entities)
    ))
    check("switch platform adds three switches for the climate entity",
          len(added) == 3 and all(s._climate is climate for s in added), str(added))


def test_switch_transmits() -> None:
    asyncio.run(_switch_transmits())


async def _switch_transmits() -> None:
    climate = make_climate()
    climate._power = True  # unit running, so setters transmit
    sw = make_switch(climate, "clean")
    await sw.async_added_to_hass()

    await sw.async_turn_off()
    check("turn_off transmits one frame", len(climate.sent) == 1, str(len(climate.sent)))
    check("switch reports off", sw.is_on is False)
    check("climate feature state updated", climate.feature_states["clean"] is False)

    # No-op toggles must not spam the blaster.
    await sw.async_turn_off()
    check("repeated turn_off sends nothing", len(climate.sent) == 1, str(len(climate.sent)))

    await sw.async_turn_on()
    check("turn_on transmits again", len(climate.sent) == 2)

    # While the unit is off, a switch must not transmit (it would power it on).
    climate._power = False
    await sw.async_turn_off()
    check("no transmission while unit is off", len(climate.sent) == 2, str(len(climate.sent)))
    check("state still updates while off", sw.is_on is False)


def test_clean_stays_on_through_power_off() -> None:
    asyncio.run(_clean_stays_on_through_power_off())


async def _clean_stays_on_through_power_off() -> None:
    climate = make_climate()
    climate._power = True
    sw = make_switch(climate, "clean")
    await sw.async_added_to_hass()

    await climate.async_set_hvac_mode("off")
    check("power-off frame carries CLEAN = 1 (R8)",
          climate.sent[-1][14] & 0x04 == 0x04, climate.sent[-1].hex(" "))
    check("CLEAN switch stays on after that frame", sw.is_on is True)
    check("climate CLEAN state stays on after that frame",
          climate.feature_states["clean"] is True)

    await climate.async_set_hvac_mode("off")
    check("the next power-off frame still has CLEAN = 1",
          climate.sent[-1][14] & 0x04 == 0x04, climate.sent[-1].hex(" "))

    await sw.async_turn_off()
    check("CLEAN off while unit is off sends no IR",
          len(climate.sent) == 2 and sw.is_on is False)
    await sw.async_turn_on()
    check("CLEAN on while unit is off sends no IR and stays on",
          len(climate.sent) == 2 and sw.is_on is True)
    await climate.async_set_hvac_mode("cool")
    check("power-on keeps CLEAN on", sw.is_on is True
          and climate.sent[-1][14] & 0x04 == 0x04)
    await climate.async_set_hvac_mode("off")
    check("a later power-off keeps CLEAN on", sw.is_on is True
          and climate.sent[-1][14] & 0x04 == 0x04)


def test_clean_stays_on_through_temperature_power_off() -> None:
    asyncio.run(_clean_stays_on_through_temperature_power_off())


async def _clean_stays_on_through_temperature_power_off() -> None:
    climate = make_climate()
    climate._power = True
    sw = make_switch(climate, "clean")
    await sw.async_added_to_hass()

    await climate.async_set_temperature(hvac_mode="off", temperature=23)
    check("set_temperature OFF frame carries CLEAN = 1",
          climate.sent[-1][14] & 0x04 == 0x04)
    check("set_temperature OFF keeps the CLEAN switch on", sw.is_on is True)
    check("set_temperature OFF keeps the climate CLEAN state on",
          climate.feature_states["clean"] is True)
    check("set_temperature OFF set the mode off", climate.hvac_mode == "off")


def test_switch_restore() -> None:
    asyncio.run(_switch_restore())


async def _switch_restore() -> None:
    climate = make_climate()
    climate._power = True
    sw = make_switch(climate, "plasma", last_state=FakeState("off"))
    await sw.async_added_to_hass()

    check("restored switch reports off", sw.is_on is False)
    check("restore writes through to climate", climate.feature_states["plasma"] is False)
    check("restore transmits nothing", climate.sent == [], str(climate.sent))

    sw2 = make_switch(climate, "isee", last_state=None)
    await sw2.async_added_to_hass()
    check("no history falls back to climate default", sw2.is_on is True)
    check("no-history restore transmits nothing", climate.sent == [], str(climate.sent))


def test_force_send_includes_features() -> None:
    asyncio.run(_force_send())


async def _force_send() -> None:
    climate = make_climate()
    climate.feature_states["plasma"] = False
    await climate.async_send_command(
        hvac_mode="cool", temperature=24, fan_mode="auto", power=True
    )
    check("force_send transmitted", len(climate.sent) == 1, str(len(climate.sent)))
    frame = climate.sent[0]
    check("force_send byte15 has plasma cleared", frame[15] & 0x40 == 0,
          f"b15 {frame[15]:#04x} frame {frame.hex()}")
    check("force_send still carries i-see and clean",
          bool((frame[6] & 0x40) and (frame[14] & 0x04)),
          f"b6 {frame[6]:#04x} b14 {frame[14]:#04x}")


def test_isee_off_cancels_area() -> None:
    asyncio.run(_isee_off_cancels_area())


async def _isee_off_cancels_area() -> None:
    climate = make_climate()
    climate._power = True
    check("default left/right airflow is area_auto",
          climate.swing_horizontal_mode == "area_auto")
    sw = make_switch(climate, "isee")
    await sw.async_added_to_hass()
    await sw.async_turn_off()
    check("i-see switch off -> climate falls back to WIDE_VANE center (R4, R5)",
          climate.swing_horizontal_mode == "center", climate.swing_horizontal_mode)
    frame = climate.sent[-1]
    check("frame: ISEE 0, AREA OFF, WIDE_VANE CENTER",
          frame[6] & 0x40 == 0 and frame[13] & 0xC0 == 0 and frame[8] & 0xF0 == 0x30,
          frame.hex(" "))
    await sw.async_turn_on()
    check("i-see back on keeps the WIDE_VANE choice",
          climate.swing_horizontal_mode == "center", climate.swing_horizontal_mode)


def test_isee_restore_updates_climate() -> None:
    asyncio.run(_isee_restore_updates_climate())


async def _isee_restore_updates_climate() -> None:
    """A restored i-see off must reach the left/right list of the climate state."""
    climate = make_climate()
    written: list = []
    climate.async_write_ha_state = lambda: written.append(climate.swing_horizontal_modes)
    await make_switch(climate, "isee", last_state=FakeState("off")).async_added_to_hass()
    check("restored i-see off: climate state written again", len(written) == 1, str(written))
    check("restored i-see off: the written list has no AREA choice",
          bool(written) and "area_auto" not in written[-1], str(written))
    check("restored i-see off: no IR", climate.sent == [])

    # A climate entity that Home Assistant has not added yet has hass = None.
    # Its own first state write includes the restored value.
    early = make_climate()
    early.hass = None
    early_writes: list = []
    early.async_write_ha_state = lambda: early_writes.append(1)
    await make_switch(early, "isee", last_state=FakeState("off")).async_added_to_hass()
    check("climate not added yet: no state write", early_writes == [], str(early_writes))
    check("climate not added yet: the list follows the restored i-see",
          "area_auto" not in early.swing_horizontal_modes)


def main() -> int:
    test_bit_values()
    test_each_bit_independent()
    test_byte15_only_plasma()
    test_climate_owns_features()
    test_switch_entities()
    test_switch_setup_entry()
    test_switch_transmits()
    test_clean_stays_on_through_power_off()
    test_clean_stays_on_through_temperature_power_off()
    test_switch_restore()
    test_force_send_includes_features()
    test_isee_off_cancels_area()
    test_isee_restore_updates_climate()

    failed = [name for ok, name in RESULTS if not ok]
    print()
    if failed:
        print(f"{len(failed)} FAILED:")
        for name in failed:
            print(f"  - {name}")
        return 1
    print(f"ALL PASS ({len(RESULTS)} checks)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
