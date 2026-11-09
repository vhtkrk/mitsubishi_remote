"""Regression: state restoration after a restart, and the power-off frame."""

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from homeassistant.components.climate import HVACMode  # noqa: E402
from homeassistant.helpers.restore_state import RestoredExtraData  # noqa: E402

from custom_components.mitsubishi_remote import climate as C  # noqa: E402

MODE_FIELD = 0x38  # byte 6 bits 5-3 (IR_PROTOCOL.md §3.3)
HEAT = 0x08

ok = True


def check(label, cond, detail=""):
    global ok
    ok = ok and bool(cond)
    print(f"{'PASS' if cond else 'FAIL'}  {label}{'  ' + str(detail) if detail else ''}")


class Extra:
    def __init__(self, d):
        self._d = d

    def as_dict(self):
        return self._d


class State:
    def __init__(self, state, attrs):
        self.state = state
        self.attributes = attrs


def make(**kw):
    e = C.MitsubishiRemoteClimate(
        remote_entity="remote.tuya", name="AC", retries=1, repeat_gap=0.0,
    )
    e.hass = type("H", (), {"data": {}})()
    e.entity_id = "climate.ac"
    e.async_write_ha_state = lambda *a, **k: None  # type: ignore[assignment]
    e.sent = []

    async def send(frame):
        e.sent.append(frame)

    e._send = send  # type: ignore[assignment]
    for k, v in kw.items():
        setattr(e, k, v)
    return e


async def restore(entity, extra=None, state=None):
    async def g_extra():
        return extra

    async def g_state():
        return state

    entity.async_get_last_extra_data = g_extra  # type: ignore[assignment]
    entity.async_get_last_state = g_state  # type: ignore[assignment]
    await entity.async_added_to_hass()


async def main():
    # 1. defaults when nothing stored, and no IR
    print("-- first run / no stored state --")
    e = make()
    await restore(e)
    check("default mode off", e._attr_hvac_mode == HVACMode.OFF)
    check("default temp 24", e._attr_target_temperature == 24)
    check("default fan auto", e._attr_fan_mode == "auto", e._attr_fan_mode)
    check("default swing auto", e._attr_swing_mode == "auto")
    check("default swing_horizontal area_auto", e._attr_swing_horizontal_mode == "area_auto")
    check("no IR on first run", e.sent == [])

    # 2. full restore from extra data, no IR
    print("-- full restore --")
    e = make()
    await restore(e, extra=Extra({
        "active_mode": "heat", "hvac_mode": "heat", "target_temperature": 23,
        "fan_mode": "high", "swing_mode": "pos4", "swing_horizontal_mode": "left",
    }))
    check("mode restored", e._attr_hvac_mode == HVACMode.HEAT, e._attr_hvac_mode)
    check("active_mode restored", e._active_mode == HVACMode.HEAT)
    check("temp restored", e._attr_target_temperature == 23)
    check("fan restored", e._attr_fan_mode == "high")
    check("swing restored", e._attr_swing_mode == "pos4")
    check("swing_horizontal restored", e._attr_swing_horizontal_mode == "left")
    check("last WIDE_VANE follows a non-AREA choice", e._last_wide_vane == "left")
    check("power restored to on", e._power is True)
    check("restore sent no IR", e.sent == [])

    # 3. off state keeps the underlying mode so power-on returns to it
    print("-- off restores active mode --")
    e = make()
    await restore(e, extra=Extra({
        "active_mode": "heat", "hvac_mode": "off", "target_temperature": 22,
        "fan_mode": "low", "swing_mode": "off",
    }))
    check("shown as off", e._attr_hvac_mode == HVACMode.OFF)
    check("power flag off", e._power is False)
    check("active mode still heat", e._active_mode == HVACMode.HEAT)
    await e.async_set_hvac_mode(HVACMode.HEAT)
    check("power-on frame is heat", e.sent and e.sent[-1][6] & MODE_FIELD == HEAT,
          hex(e.sent[-1][6]) if e.sent else "no frame")

    # 4. fallback to old-style last_state attributes only
    print("-- legacy last_state only --")
    e = make()
    await restore(e, state=State("cool", {
        "temperature": 20, "fan_mode": "low", "swing_mode": "off",
    }))
    check("mode from state", e._attr_hvac_mode == HVACMode.COOL, e._attr_hvac_mode)
    check("temp from attrs", e._attr_target_temperature == 20)
    check("fan from attrs", e._attr_fan_mode == "low")
    check("no IR", e.sent == [])

    # 5. garbage is sanitised, not fatal
    print("-- garbage sanitised --")
    e = make()
    await restore(e, extra=Extra({
        "active_mode": "banana", "hvac_mode": "banana",
        "target_temperature": 999, "fan_mode": "turbo", "swing_mode": "sideways",
    }))
    check("bad mode ignored", e._attr_hvac_mode == HVACMode.OFF)
    check("bad active ignored", e._active_mode == HVACMode.COOL)
    check("temp clamped to max", e._attr_target_temperature == 31,
          e._attr_target_temperature)
    check("bad fan -> default", e._attr_fan_mode == "auto")
    check("bad swing -> default", e._attr_swing_mode == "auto")
    check("no IR", e.sent == [])

    # 6. non-numeric temp does not raise
    e = make()
    await restore(e, extra=Extra({
        "active_mode": "cool", "hvac_mode": "cool", "target_temperature": "warm",
        "fan_mode": "auto", "swing_mode": "auto",
    }))
    check("bad temp text survives", e._attr_target_temperature == 24,
          e._attr_target_temperature)

    # 7. extra data round-trips through HA's real storage class + JSON
    print("-- storage round-trip --")
    e = make()
    e._active_mode = HVACMode.HEAT
    e._attr_hvac_mode = HVACMode.HEAT
    e._attr_target_temperature = 23
    e._attr_fan_mode = "high"
    e._attr_swing_mode = "swing"
    e._attr_swing_horizontal_mode = "area_right"
    e._last_wide_vane = "far_left"
    blob = json.loads(json.dumps(e.extra_restore_state_data.as_dict()))
    check("as_dict is JSON-clean", blob["active_mode"] == "heat", blob)
    restored = RestoredExtraData(blob)
    check("RestoredExtraData round-trip", restored.as_dict() == blob)
    check("all keys present", set(blob) == {
        "active_mode", "hvac_mode", "target_temperature", "fan_mode", "swing_mode",
        "swing_horizontal_mode", "last_wide_vane", "econo",
    }, sorted(blob))
    e2 = make()
    await restore(e2, extra=Extra(blob))
    check("AREA choice and hidden WIDE_VANE survive a restart",
          e2._attr_swing_horizontal_mode == "area_right" and e2._last_wide_vane == "far_left",
          f"{e2._attr_swing_horizontal_mode} {e2._last_wide_vane}")

    # 7b. ECONO COOL survives a restart, but only with COOL as the mode (R6)
    print("-- ECONO COOL restore --")
    e = make()
    e._active_mode = e._attr_hvac_mode = HVACMode.COOL
    e._attr_target_temperature = 24
    e._attr_swing_mode = "pos3"
    e._econo = True
    blob = json.loads(json.dumps(e.extra_restore_state_data.as_dict()))
    check("stored temperature and VANE are the values without eco",
          blob["target_temperature"] == 24 and blob["swing_mode"] == "pos3", blob)
    e2 = make()
    await restore(e2, extra=Extra(blob))
    check("eco restored: shows 26 °C and swing",
          e2.preset_mode == "eco" and e2.target_temperature == 26 and e2.swing_mode == "swing",
          f"{e2.preset_mode} {e2.target_temperature} {e2.swing_mode}")
    e3 = make()
    await restore(e3, extra=Extra({**blob, "active_mode": "heat", "hvac_mode": "heat"}))
    check("eco with HEAT as the mode is not restored", e3.preset_mode == "none")
    e4 = make()
    await restore(e4, extra=Extra({**blob, "econo": "yes"}))
    check("eco value that is not True is not restored", e4.preset_mode == "none")
    check("eco restore sent no IR", e2.sent == [] and e3.sent == [] and e4.sent == [])

    # 8. power-off preserves mode/temp/fan bytes (byte 5 only)
    print("-- power-off frame --")
    e = make()
    e._power = True
    e._active_mode = HVACMode.HEAT
    e._attr_hvac_mode = HVACMode.HEAT
    e._attr_target_temperature = 22
    e._attr_fan_mode = "low"
    on_frame = e._current_code()
    await e.async_set_hvac_mode(HVACMode.OFF)
    off_frame = e.sent[-1]
    check("byte 5 power bit cleared", on_frame[5] == 0x20 and off_frame[5] == 0x00)
    check("all other bytes preserved (rule R1)",
          on_frame[:5] + on_frame[6:17] == off_frame[:5] + off_frame[6:17],
          f"{on_frame.hex()} vs {off_frame.hex()}")
    check("OFF frame carries CLEAN (rule R8)", off_frame[14] & 0x04 == 0x04,
          hex(off_frame[14]))

    # 9. cool -> heat retags the mode byte
    print("-- mode switch ordering --")
    e = make()
    e._power = True
    e._active_mode = HVACMode.COOL
    e._attr_hvac_mode = HVACMode.COOL
    await e.async_set_hvac_mode(HVACMode.HEAT)
    check("switching to heat emits heat", e.sent[-1][6] & MODE_FIELD == HEAT,
          hex(e.sent[-1][6]))

    print()
    print("ALL PASS" if ok else "FAILURES PRESENT")
    return 0 if ok else 1


sys.exit(asyncio.run(main()))
