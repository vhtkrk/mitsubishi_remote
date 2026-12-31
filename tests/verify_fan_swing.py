"""Verify the climate option values: icons, labels, frames, and the force_send schema."""

import json
from pathlib import Path
import sys

import probatio

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from homeassistant.components.climate import HVACMode  # noqa: E402

from custom_components.mitsubishi_remote import FORCE_SEND_SCHEMA  # noqa: E402
from custom_components.mitsubishi_remote import climate as C  # noqa: E402

COMPONENT = ROOT / "custom_components" / "mitsubishi_remote"
# The class attribute is a property object, so read the key from an instance.
KEY = C.MitsubishiRemoteClimate(unique_id="k", name="k", transmitter="infrared.k").translation_key
# HA core's icon map for climate state attributes (an excerpt from 2026.11.0).
HA_ICONS = json.loads((Path(__file__).with_name("climate_icons.json")).read_text())[
    "entity_component"]["_"]["state_attributes"]
# This integration's own icons and labels, found through the translation_key.
OWN_ICONS = json.loads((COMPONENT / "icons.json").read_text())["entity"]["climate"][
    KEY]["state_attributes"]
OWN_LABELS = json.loads((COMPONENT / "translations" / "en.json").read_text())["entity"][
    "climate"][KEY]["state_attributes"]

ok = True


def check(label, cond, detail=""):
    global ok
    ok = ok and bool(cond)
    print(f"{'PASS' if cond else 'FAIL'}  {label}{'  ' + str(detail) if detail and not cond else ''}")


def icon_for(attribute: str, value: str) -> str | None:
    """Replicate the frontend: integration icon first, then HA's map, else None."""
    own = OWN_ICONS.get(attribute, {}).get("state", {}).get(value)
    return own or HA_ICONS[attribute]["state"].get(value)


def main() -> int:
    entity = C.MitsubishiRemoteClimate(unique_id="ac", name="Bedroom AC", transmitter="infrared.tuya")

    # --- 1. every value has an icon and a label ---
    print("-- icons and labels --")
    for attribute, values in (
        ("fan_mode", C.FAN_MODES),
        ("swing_mode", C.SWING_MODES),
        ("swing_horizontal_mode", C.SWING_HORIZONTAL_MODES),
        ("preset_mode", [C.PRESET_NONE, C.PRESET_ECO]),
    ):
        for value in values:
            icon = icon_for(attribute, value)
            check(f"{attribute} {value!r} -> {icon}", icon is not None, "fallback dot")
            check(f"{attribute} {value!r} has a label",
                  bool(OWN_LABELS[attribute]["state"].get(value)))

    # --- 2. frames: FAN in byte 9 bits 2-0, VANE in bits 5-3, bit 6 = 1 ---
    print("-- frames --")
    expected_fan = {"auto": 0x40, "low": 0x41, "medium": 0x42, "high": 0x43, "super_high": 0x44}
    for label, value in expected_fan.items():
        entity._attr_fan_mode = label
        b9 = entity._current_code()[9]
        check(f"fan {label} -> byte 9 {value:#04x}", b9 == value, hex(b9))

    entity._attr_fan_mode = "auto"
    expected_vane = {
        "auto": 0x40, "pos1": 0x48, "pos2": 0x50, "pos3": 0x58,
        "pos4": 0x60, "pos5": 0x68, "swing": 0x78,
    }
    for label, value in expected_vane.items():
        entity._attr_swing_mode = label
        b9 = entity._current_code()[9]
        check(f"swing {label} -> byte 9 {value:#04x}", b9 == value, hex(b9))

    # --- 3. the force_send action schema (Home Assistant adds the target fields) ---
    print("-- force_send schema --")
    schema = probatio.Schema(FORCE_SEND_SCHEMA)
    data = schema({"hvac_mode": "heat"})
    check("defaults: 24 °C, fan auto, power on",
          data == {"hvac_mode": HVACMode.HEAT, "temperature": 24, "fan_mode": "auto", "power": True},
          data)
    check("temperature 22.0 becomes 22", schema({"hvac_mode": "cool", "temperature": 22.0})[
        "temperature"] == 22)
    for bad in ({"hvac_mode": "fan_only"}, {"hvac_mode": "cool", "temperature": 32},
                {"hvac_mode": "cool", "fan_mode": "turbo"}, {}):
        try:
            schema(bad)
            check(f"rejects {bad}", False, "no error")
        except probatio.Invalid:
            check(f"rejects {bad}", True)

    print()
    print("ALL PASS" if ok else "FAILURES PRESENT")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
