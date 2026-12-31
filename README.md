# mitsubishi_remote

A Home Assistant integration for the Mitsubishi Electric MSZ-FD25VA and MSZ-FD35VA air conditioners. It adds one device per AC, with a `climate` entity and three switches. It sends IR commands through a transmitter that Home Assistant already controls:

- An `infrared` entity. Broadlink, ESPHome, MQTT, SMLIGHT, ZHA and LocalTuyaIR (`localtuya_rc`, since v2.1) provide these entities.

[IR_PROTOCOL.md](IR_PROTOCOL.md) describes the IR frame byte by byte, with the sources and an evidence level for each value. The encoder in `mitsubishi_protocol.py` follows that document.

## Install

The integration needs Home Assistant 2026.11 or later. Integration versions before 0.9.0 run on Home Assistant 2026.10 as well.

### With the Marketplace

1. Go to Settings → Marketplace.
2. Search for **Mitsubishi MSZ-FD AC (IR remote)**.
3. Install the integration, then restart Home Assistant.

### Manually

Copy `custom_components/mitsubishi_remote` into the `config/custom_components/` directory of Home Assistant, then restart Home Assistant.

## Configure

Add one entry for each AC:

1. Go to Settings → Devices & services → **Add integration**, and select **Mitsubishi MSZ-FD AC (IR remote)**.
2. Fill in the form:

| Field | Meaning |
| --- | --- |
| Name | The name of the AC device, for example `Bedroom AC`. The entity names start with it. |
| IR transmitter | An `infrared` entity. The list shows only these. One transmitter drives one AC. |
| Install position | Where the indoor unit hangs on the wall: left, center or right. Use the position of the slide switch in the battery compartment of the original remote. |

The integration stores the transmitter by its entity registry ID, so it still finds the transmitter after you rename the entity.

To change a setting later, open the entry in Settings → Devices & services:

- **Configure** changes the install position, the sends per command and the gap between the sends. Each frame goes out once by default, with a 0.35 s gap when you set more sends (useful with a transmitter that sometimes drops a frame). The entry reloads and keeps the state of the AC.
- **Reconfigure** changes the IR transmitter. The entities keep their IDs and history.

## Entities

Each AC is one device with a climate entity and three switches. The climate entity has the name of the device, for example `climate.bedroom_ac`.

### Climate

| Attribute | Controls | Values |
| --- | --- | --- |
| `hvac_mode` | Power and mode | `off`, `auto`, `cool`, `heat`, `dry` |
| `temperature` | Set temperature | 16 to 31 °C in steps of 1 °C, 18 to 31 °C with `eco`. The unit ignores it in `dry`. |
| `fan_mode` | Fan speed | `auto`, `low`, `medium`, `high`, `super_high` |
| `swing_mode` | Up/down airflow (VANE button) | `auto`, `pos1` (highest) to `pos5` (lowest), `swing` |
| `swing_horizontal_mode` | Left/right airflow (AREA and WIDE VANE buttons) | `area_auto`, `area_left`, `area_right`, `far_left`, `left`, `center`, `right`, `far_right`, `swing` |
| `preset_mode` | ECONO COOL (ECONO COOL button) | `none`, `eco` (COOL only) |

The `area_*` values let the i-see sensor aim the airflow, like the AREA button of the remote. The other values are the positions of the WIDE VANE button. The unit accepts only one of the two at a time, so one list holds both. AREA needs i-see, so the list has the `area_*` values only while the I-See switch is on. When you turn I-See off, the `area_*` values leave the list, and the left/right airflow returns to the last WIDE VANE value (`center` by default). Home Assistant rejects an `area_*` value in an action while I-See is off.

The preset `eco` is ECONO COOL. The preset list has `eco` only while COOL is the mode. The list keeps `eco` while the unit is off after COOL, because the manuals do not name power-off as an end of ECONO COOL.

With `eco`, the entity shows and sends what the remote display shows: `swing_mode` is `swing`, and the set temperature is 2 °C higher (31 °C at most). The entity keeps the values from before `eco`, and they come back when `eco` ends. A change of the mode or of `swing_mode` ends `eco`, as on the remote. A set temperature that you send during `eco` is the raised value, so 16 °C and 17 °C become 18 °C.

The integration has its own icon and label for each value (`icons.json` and `translations/en.json`).

When you turn the entity off, it sends the full state with the power bit cleared, as the original remote does.

A `climate.set_temperature` action can also set `hvac_mode`. The entity then sends one frame with both changes.

### Switches

The integration adds three switches: I-See, Clean and Plasma. Their names start with the device name, for example `Bedroom AC Clean` (`switch.bedroom_ac_clean`). All three are on by default. The unit uses i-see only in COOL and HEAT. In AUTO and DRY, the integration keeps and sends the I-See value, but the unit ignores it.

A switch change goes out at once when the unit is on. When the unit is off, the integration keeps the change and sends it with the next frame. The unit starts the clean cycle when it stops after COOL or DRY, so turn Clean on before you turn the unit off.

## Debug action

`mitsubishi_remote.force_send` sends one frame to each AC in its target and does not change the entity state. Use it to test a setting before you rely on the UI. In Home Assistant it is under Developer tools → Actions.

```yaml
action: mitsubishi_remote.force_send
target:
  entity_id: climate.bedroom_ac      # or "all" for every AC
data:
  hvac_mode: cool
  temperature: 24
  fan_mode: auto                     # auto | low | medium | high | super_high
  power: true
```

The action needs a target. The frame has VANE set to `auto` and ECONO COOL off. All other settings come from the current state of the entity.

## After a restart

The climate entity restores its mode, set temperature, fan and airflow settings, and the preset. It also stores the mode that power-on returns to, so an `off` entity still knows that it was in `heat`. The switches restore their own state. The same restore runs when the entry reloads after a change in Configure or Reconfigure.

A restore sends no IR. The link is one-way, and a frame at startup could undo a change made with the handheld remote while Home Assistant was down. Press any control to send the state again. The log shows a line like this after a restore:

```
climate.bedroom_ac restored: mode=heat temp=23 fan=high swing=auto swing_h=area_auto preset=none (no IR sent)
```

## Limitations

- The IR link is one-way. The entity shows the state that Home Assistant sent, and it does not see changes made with the handheld remote.
- The integration does not expose the timers. Section 6 of IR_PROTOCOL.md lists what is still unknown about the protocol, for example the exact ECONO COOL frame.

## Development

| File | Role |
| --- | --- |
| `__init__.py` | Sets up a config entry. It creates the climate entity, keeps it in `entry.runtime_data` and sets up the climate and switch platforms. It also registers `force_send`. |
| `config_flow.py` | The setup form, the reconfigure form and the options form. |
| `climate.py` | The climate entity. It owns the frame state, builds the frames and sends them through the transmitter. |
| `switch.py` | The I-See, Clean and Plasma switches. |
| `mitsubishi_protocol.py` | Builds the 18-byte frame and the raw timing list. |

[tests/README.md](tests/README.md) explains how to run the tests.

## Acknowledgements

- [r45635/HVAC-IR-Control](https://github.com/r45635/HVAC-IR-Control) for the IR dumps and protocol specification.
- Mitsubishi Electric's [service manual](https://library.mitsubishielectric.co.uk/pdf/download_full/1641) and [operating instructions](http://www.mitsubishitech.co.uk/Data/M-Series/MSZ-F/2012/MSZ-FD-VA/MSZ-FD25-35VA/MSZ-FD25-35VA_OM_%28SG79F181H03%29.pdf).

## License

MIT, see [LICENSE](LICENSE).
