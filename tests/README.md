# Tests

The tests are plain Python scripts and need no pytest. They import the component and run against a real `homeassistant` package, so they use the real `ClimateEntity`, `RestoreEntity` and `RestoredExtraData` classes. `verify_integration.py` also starts a real Home Assistant core.

Run one script:

```sh
uv run --python 3.14 --with 'homeassistant==2026.11.0' --with 'infrared-protocols==10.5.0' python tests/verify_protocol.py
```

Run all of them, as CI does:

```sh
for t in tests/verify_*.py; do uv run --python 3.14 --with 'homeassistant==2026.11.0' --with 'infrared-protocols==10.5.0' python "$t"; done
```

Home Assistant 2026.11.0 is the minimum version of the integration, and it needs Python 3.14. The climate entity uses the `native_` temperature names of Home Assistant (`_attr_native_temperature_unit`, `native_target_temperature`), which exist from 2026.11. The `homeassistant` package does not install the requirements of its integrations. The command therefore adds `infrared-protocols`, the library of the `infrared` component, at the version that Home Assistant 2026.11.0 pins. Change both versions together.

Each script prints PASS or FAIL for each check and exits with a non-zero code when a check fails.

| Script | What it checks |
| --- | --- |
| `verify_protocol.py` | The encoder against IR_PROTOCOL.md. It rebuilds the real captures A, B and C and the examples E1 and E2 byte for byte, checks every field value, rejects frames that break rules R3, R4 and R6, and checks the raw timing list. It also checks the left/right airflow of the climate entity (AREA and WIDE VANE), ECONO COOL (the preset `eco`), `set_temperature` with `hvac_mode`, and the install position. |
| `verify_features.py` | The I-See, Clean and Plasma switches: their bits, names and icons, the device that they share with the climate entity, when they transmit, restore without IR, and that I-See off cancels an AREA choice. It also checks that CLEAN clears after the power-off frame that still carries it, and that a restored I-See value reaches the left/right list of the climate entity. |
| `verify_fan_swing.py` | Every fan, swing and preset value has an icon and a label, and each value gives the right frame. It also checks the schema of the `force_send` action. |
| `verify_restore.py` | Restore after a restart: defaults, a full restore, an `off` entity that keeps its mode, bad stored values, a storage round trip, ECONO COOL, and the power-off frame. |
| `verify_integration.py` | The integration in a real Home Assistant core, found by the loader of Home Assistant. It runs the config flow (setup, reconfigure, options) and checks the device, the entity names, the temperature attributes of the state, the frames through an `infrared` test emitter and through a fake LocalTuyaIR remote, the `force_send` action, the Clean switch turning off after a power-off frame, a rename of the transmitter entity, the unload, and that Home Assistant reports no deprecated name for the integration. |

`verify_fan_swing.py` reads `tests/climate_icons.json`, an excerpt of `homeassistant/components/climate/icons.json` from Home Assistant 2026.11.0, so the icon checks need no network. Copy the excerpt again when you change the Home Assistant version of the tests. The icon check follows the rule of the frontend: the integration's own `icons.json` first, then the map of Home Assistant, else a blank default dot.
