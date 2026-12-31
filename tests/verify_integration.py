"""End-to-end checks of the integration in a real Home Assistant core.

The script starts a core with the infrared component and test emitters. The
loader of Home Assistant finds the integration in the repository root. The
script checks the config flow (user, reconfigure, options), the device and the
entities, rejection of remote entities, the infrared transport, legacy-entry
repair, the force_send action, a rename of the transmitter entity, the unload,
and that Home Assistant reports no deprecated name for the integration.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))  # the loader imports `custom_components` from here


class DeprecationReports(logging.Handler):
    """Collect the deprecation reports of Home Assistant that name this integration.

    Home Assistant reports a deprecated name when the integration provides it
    and when it reads or writes the name. A report is a warning in the log, so
    without this handler only the log of a real installation shows it. The
    other warnings go to stderr, where Python prints them without a handler.
    """

    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        self.reports: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        message = record.getMessage()
        if "deprecat" in message.lower() and "mitsubishi_remote" in message:
            self.reports.append(message)
            return
        print(f"{record.levelname}:{record.name}:{message}", file=sys.stderr)


# The handler goes on the root logger before the import below. A report of a
# name that the entity class provides comes when Home Assistant creates the
# class, and the first import from the integration package loads that class.
REPORTS = DeprecationReports()
logging.getLogger().addHandler(REPORTS)

from homeassistant import config_entries, loader  # noqa: E402
from homeassistant.components import infrared  # noqa: E402
from homeassistant.config_entries import ConfigEntryState  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.data_entry_flow import FlowResultType  # noqa: E402
from homeassistant.exceptions import HomeAssistantError  # noqa: E402
from homeassistant.helpers import (  # noqa: E402
    device_registry as dr,
    entity_registry as er,
    frame as frame_helper,
    restore_state as rs,
)
from homeassistant.setup import async_setup_component  # noqa: E402

from custom_components.mitsubishi_remote.const import DOMAIN  # noqa: E402
from custom_components.mitsubishi_remote.mitsubishi_protocol import modulate  # noqa: E402

RESULTS: list[tuple[bool, str]] = []


def check(name: str, condition: bool, detail: object = "") -> None:
    RESULTS.append((bool(condition), name))
    mark = "PASS" if condition else "FAIL"
    print(f"[{mark}] {name}" + (f"  -- {detail}" if detail and not condition else ""))


class TestEmitter(infrared.InfraredEmitterEntity):
    """An emitter that records each command instead of sending IR."""

    def __init__(self, unique_id: str) -> None:
        self._attr_unique_id = unique_id
        self._attr_name = f"Emitter {unique_id}"
        self.commands: list = []
        self.fail = False

    async def async_send_command(self, command) -> None:
        if self.fail:
            raise HomeAssistantError("emitter unavailable")
        self.commands.append(command)


def first_frame(timings: list[int]) -> bytes:
    """Decode the first frame of a timing list (marks first, any sign)."""
    bits = [abs(t) for t in timings][2:]  # skip HDR_MARK and HDR_SPACE
    return bytes(
        sum((bits[(i * 8 + b) * 2 + 1] > 800) << b for b in range(8)) for i in range(18)
    )


async def run(hass: HomeAssistant) -> None:
    hass.config.skip_pip = True
    frame_helper.async_setup(hass)
    loader.async_setup(hass)
    # The config entry manager has to be ready before the registries load. From
    # Home Assistant 2026.12, the entity registry waits for it.
    hass.config_entries = config_entries.ConfigEntries(hass, {})
    await hass.config_entries.async_initialize()
    dr.async_setup(hass)
    await dr.async_load(hass)
    await er.async_load(hass)
    await rs.async_load(hass)
    await async_setup_component(hass, "infrared", {})
    emitters = [TestEmitter("one"), TestEmitter("two")]
    await hass.data[infrared.DATA_COMPONENT].async_add_entities(emitters)

    # Remote entities only test rejection now: a LocalTuyaIR remote and a
    # Broadlink remote.
    registry = er.async_get(hass)
    blaster = registry.async_get_or_create("remote", "localtuya_rc", "b1", suggested_object_id="blaster")
    registry.async_get_or_create("remote", "broadlink", "rm4", suggested_object_id="rm4")
    flows = hass.config_entries.flow

    # --- user step ---
    user = {"name": "Bedroom AC", "install_position": "left"}
    result = await flows.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    check("user step shows a form", result["type"] is FlowResultType.FORM, result)
    flow_id = result["flow_id"]
    for bad in ("remote.rm4", "remote.blaster", "light.kitchen", "f" * 32):
        result = await flows.async_configure(flow_id, {**user, "transmitter": bad})
        check(f"transmitter {bad} is rejected",
              result.get("errors") == {"transmitter": "invalid_transmitter"}, result)
    result = await flows.async_configure(flow_id, {**user, "transmitter": emitters[0].entity_id})
    check("entry created", result["type"] is FlowResultType.CREATE_ENTRY, result)
    entry = result["result"]
    await hass.async_block_till_done()
    check("entry stores the registry ID of the transmitter",
          entry.data == {"transmitter": registry.async_get(emitters[0].entity_id).id}, entry.data)
    check("entry options", entry.options
          == {"install_position": "left", "retries": 1, "repeat_gap": 0.35}, entry.options)
    check("entry loaded", entry.state is ConfigEntryState.LOADED, entry.state)

    # --- device and entities ---
    entities = er.async_entries_for_config_entry(registry, entry.entry_id)
    device = dr.async_get(hass).async_get(entities[0].device_id) if entities else None
    check("one device for the AC", device is not None and device.name == "Bedroom AC"
          and device.manufacturer == "Mitsubishi Electric"
          and device.identifiers == {(DOMAIN, entry.entry_id)}, device)
    entity_ids = sorted(e.entity_id for e in entities)
    check("climate entity and three switches", entity_ids == [
        "climate.bedroom_ac", "switch.bedroom_ac_clean",
        "switch.bedroom_ac_i_see", "switch.bedroom_ac_plasma"], entity_ids)
    check("all entities on the device", all(e.device_id == device.id for e in entities))
    names = [hass.states.get(e).attributes.get("friendly_name") for e in entity_ids]
    check("names come from the device name and the translations", names == [
        "Bedroom AC", "Bedroom AC Clean", "Bedroom AC I-See", "Bedroom AC Plasma"], names)

    # --- infrared transport ---
    async def climate(service: str, **data) -> None:
        await hass.services.async_call(
            "climate", service, {"entity_id": "climate.bedroom_ac", **data}, blocking=True
        )

    await climate("set_hvac_mode", hvac_mode="cool")
    commands = emitters[0].commands
    check("one action sends `retries` (1) command", len(commands) == 1, len(commands))
    timings = commands[-1].get_raw_timings()
    check("carrier 38 kHz, no repeat",
          commands[-1].modulation == 38_000 and commands[-1].repeat_count == 0)
    frame = first_frame(timings)
    check("timings are modulate() with marks positive and spaces negative",
          [abs(t) for t in timings] == modulate(frame)
          and all((t > 0) == (i % 2 == 0) for i, t in enumerate(timings)))
    check("frame: power on, COOL, INSTALL_POS left",
          frame[5] == 0x20 and frame[6] & 0x38 == 0x18 and frame[14] & 0x18 == 0x08,
          frame.hex(" "))
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": "switch.bedroom_ac_plasma"}, blocking=True
    )
    check("the plasma switch sends a frame without PLASMA",
          first_frame(emitters[0].commands[-1].get_raw_timings())[15] == 0)

    await climate("set_hvac_mode", hvac_mode="off")
    check("power-off frame carries CLEAN (R8)",
          first_frame(emitters[0].commands[-1].get_raw_timings())[14] & 0x04 == 0x04)
    check("CLEAN switch stays on after the power-off frame",
          hass.states.get("switch.bedroom_ac_clean").state == "on")
    await climate("set_hvac_mode", hvac_mode="cool")

    # --- force_send ---
    sent = len(emitters[0].commands)
    await hass.services.async_call(
        DOMAIN, "force_send",
        {"entity_id": "climate.bedroom_ac", "hvac_mode": "heat", "temperature": 22},
        blocking=True,
    )
    frame = first_frame(emitters[0].commands[-1].get_raw_timings())
    check("force_send: HEAT 22 °C, VANE AUTO",
          len(emitters[0].commands) == sent + 1 and frame[6] & 0x38 == 0x08
          and frame[7] == 22 - 16 and frame[9] & 0x38 == 0, frame.hex(" "))
    check("force_send changes no state", hass.states.get("climate.bedroom_ac").state == "cool")
    for bad in ({"entity_id": "climate.bedroom_ac", "hvac_mode": "heat", "temperature": 40},
                {"hvac_mode": "heat"}):
        try:
            await hass.services.async_call(DOMAIN, "force_send", bad, blocking=True)
            check(f"force_send rejects {bad}", False, "no error")
        except Exception:  # noqa: BLE001 - the schema raises its own error type
            check(f"force_send rejects {bad}", len(emitters[0].commands) == sent + 1)

    # --- options flow: reload, keep the state ---
    result = await hass.config_entries.options.async_init(entry.entry_id)
    check("options form", result["type"] is FlowResultType.FORM and result["step_id"] == "init")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"install_position": "right", "retries": 1, "repeat_gap": 0}
    )
    await hass.async_block_till_done()
    check("options saved, entry loaded again", entry.state is ConfigEntryState.LOADED
          and entry.options == {"install_position": "right", "retries": 1, "repeat_gap": 0},
          entry.options)
    check("the reload keeps the state", hass.states.get("climate.bedroom_ac").state == "cool")
    sent = len(emitters[0].commands)
    await climate("set_temperature", temperature=23)
    frame = first_frame(emitters[0].commands[-1].get_raw_timings())
    check("new options: one command, INSTALL_POS right, still no PLASMA",
          len(emitters[0].commands) == sent + 1 and frame[14] & 0x18 == 0x18
          and frame[15] == 0 and frame[7] == 23 - 16, frame.hex(" "))
    # --- a failed transmission reaches the caller and does not update state ---
    emitters[0].fail = True
    try:
        await climate("set_temperature", temperature=25)
        check("failed transmission raises HomeAssistantError", False, "no error")
    except HomeAssistantError:
        check("failed transmission raises HomeAssistantError", True)
    check("failed transmission leaves the state unchanged",
          hass.states.get("climate.bedroom_ac").attributes.get("temperature") == 23,
          hass.states.get("climate.bedroom_ac").attributes.get("temperature"))
    emitters[0].fail = False
    await climate("set_temperature", temperature=23)
    # The entity works in °C, its native unit. Home Assistant shows the
    # temperatures in the unit of the system.
    attributes = hass.states.get("climate.bedroom_ac").attributes
    check("state: set temperature 23 °C, range 16 to 31 °C",
          attributes.get("temperature") == 23 and attributes.get("min_temp") == 16
          and attributes.get("max_temp") == 31
          and attributes.get("temperature_unit") == "°C", attributes)

    # --- reconfigure to the second infrared emitter ---
    result = await flows.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
    )
    check("reconfigure form", result["type"] is FlowResultType.FORM, result)
    result = await flows.async_configure(result["flow_id"], {"transmitter": emitters[1].entity_id})
    await hass.async_block_till_done()
    check("reconfigure done", result["type"] is FlowResultType.ABORT
          and result["reason"] == "reconfigure_successful", result)
    check("entry stores the second emitter's registry ID",
          entry.data == {"transmitter": registry.async_get(emitters[1].entity_id).id}, entry.data)
    check("the entity IDs stay the same", sorted(
        e.entity_id for e in er.async_entries_for_config_entry(registry, entry.entry_id)
    ) == entity_ids)
    sent = len(emitters[1].commands)
    await climate("set_hvac_mode", hvac_mode="heat")
    frame = first_frame(emitters[1].commands[-1].get_raw_timings())
    check("frames reach the reconfigured emitter",
          len(emitters[1].commands) == sent + 1
          and frame[:1] == b"\x23" and frame[6] & 0x38 == 0x08, frame.hex(" "))

    # --- a second AC: one transmitter per AC ---
    result = await flows.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await flows.async_configure(
        result["flow_id"], {**user, "name": "Living AC", "transmitter": emitters[1].entity_id}
    )
    check("a used transmitter is rejected",
          result.get("errors") == {"transmitter": "transmitter_in_use"}, result)
    result = await flows.async_configure(
        result["flow_id"], {**user, "name": "Living AC", "transmitter": emitters[0].entity_id}
    )
    await hass.async_block_till_done()
    check("the freed emitter works for a second AC",
          result["type"] is FlowResultType.CREATE_ENTRY
          and hass.states.get("climate.living_ac") is not None, result)

    # --- a renamed transmitter entity ---
    registry.async_update_entity(emitters[0].entity_id, new_entity_id="infrared.renamed")
    await hass.async_block_till_done()
    sent = len(emitters[0].commands)
    await hass.services.async_call(
        "climate", "set_hvac_mode", {"entity_id": "climate.living_ac", "hvac_mode": "dry"},
        blocking=True,
    )
    check("frames reach the renamed transmitter",
          emitters[0].entity_id == "infrared.renamed" and len(emitters[0].commands) > sent,
          emitters[0].entity_id)

    # --- a legacy LocalTuyaIR remote entry fails clearly and Reconfigure repairs it ---
    legacy_emitter = TestEmitter("three")
    await hass.data[infrared.DATA_COMPONENT].async_add_entities([legacy_emitter])
    result = await flows.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await flows.async_configure(
        result["flow_id"],
        {"name": "Legacy AC", "transmitter": legacy_emitter.entity_id,
         "install_position": "center"},
    )
    await hass.async_block_till_done()
    legacy = result["result"]
    legacy_entities = sorted(
        e.entity_id for e in er.async_entries_for_config_entry(registry, legacy.entry_id)
    )
    hass.config_entries.async_update_entry(legacy, data={"transmitter": blaster.id})
    await hass.config_entries.async_reload(legacy.entry_id)
    await hass.async_block_till_done()
    check("legacy remote entry fails setup",
          legacy.state is ConfigEntryState.SETUP_ERROR, legacy.state)
    check("legacy setup error tells the user to Reconfigure",
          "Reconfigure" in (legacy.reason or ""), legacy.reason)
    result = await flows.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_RECONFIGURE, "entry_id": legacy.entry_id}
    )
    result = await flows.async_configure(
        result["flow_id"], {"transmitter": legacy_emitter.entity_id}
    )
    await hass.async_block_till_done()
    check("Reconfigure repairs the legacy entry",
          result["type"] is FlowResultType.ABORT
          and result["reason"] == "reconfigure_successful"
          and legacy.state is ConfigEntryState.LOADED, (result, legacy.state))
    check("repair keeps the legacy entity IDs", sorted(
        e.entity_id for e in er.async_entries_for_config_entry(registry, legacy.entry_id)
    ) == legacy_entities, legacy_entities)

    registry.async_remove(legacy_emitter.entity_id)
    await hass.config_entries.async_reload(legacy.entry_id)
    await hass.async_block_till_done()
    check("entry with a missing transmitter fails setup with Reconfigure guidance",
          legacy.state is ConfigEntryState.SETUP_ERROR
          and "Reconfigure" in (legacy.reason or ""), (legacy.state, legacy.reason))

    # --- unload ---
    check("unload", await hass.config_entries.async_unload(entry.entry_id)
          and entry.state is ConfigEntryState.NOT_LOADED)
    await hass.async_block_till_done()
    check("unloaded entities are unavailable",
          hass.states.get("climate.bedroom_ac").state == "unavailable")


async def main() -> int:
    with tempfile.TemporaryDirectory() as config_dir:
        hass = HomeAssistant(config_dir)
        try:
            await run(hass)
        finally:
            await hass.async_stop(force=True)

    check("no deprecation report names this integration", not REPORTS.reports,
          "\n".join(REPORTS.reports))
    failed = [name for ok, name in RESULTS if not ok]
    print()
    print(f"{len(RESULTS) - len(failed)}/{len(RESULTS)} passed")
    if failed:
        print("FAILED:")
        for name in failed:
            print("  -", name)
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
