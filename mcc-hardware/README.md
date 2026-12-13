# MyCyclingCity Hardware

Open hardware for the MCC-Box, the field tachometer that runs the
MyCyclingCity ESP32 firmware. This directory holds the design sources:
the KiCad 9 working copy, fabrication outputs for each released revision,
the enclosure, and build documentation.

Purchased modules are Available Components. Heltec WiFi LoRa 32 V2 and V3
pin maps stay in the firmware documentation.

## Related projects

- Firmware: [mcc-esp32](../mcc-esp32/) (GPL-3.0). GPIO values for the code
  are the build flags in
  [mcc-esp32/platformio.ini](../mcc-esp32/platformio.ini).
- Web application: [mcc-web](../mcc-web/) (AGPL-3.0).

## Layout

| Path | Role |
|------|------|
| `kicad/` | Working KiCad 9 project (`mcc-counter.kicad_pro` and siblings) |
| `kicad/libs/` | Project-local symbols and footprints, including the Apache-2.0 ESP32 mini library |
| `production/<revision>/` | Frozen fabrication data for one ordered revision |
| `production/<revision>/gerber/` | Gerber and drill files |
| `production/<revision>/bom/` | Bill of materials (CSV or ODS) |
| `production/<revision>/assembly/` | Assembly drawing and pick-and-place data |
| `enclosure/` | Enclosure and mounts |
| `docs/` | Build notes, wiring, photos and tests |
| `docs/de/` | German operator and assembly texts |

`kicad/libs/` holds libraries that are not part of a normal KiCad install.
The KiCad standard libraries stay with the KiCad 9 installation. Third-party
files keep the licence named in [NOTICE](NOTICE).

## Revisions

Editable design files live in `kicad/` and `enclosure/`. When a revision
is released for manufacture, copy the fabrication outputs into
`production/<revision>/` (for example `production/v1.0/`). A published
revision stays unchanged. The next change is a new revision directory.

The working design is [kicad/mcc-counter.kicad_pro](kicad/mcc-counter.kicad_pro)
(KiCad 9, title-block revision 0, dated 2026-12-10). Open that project in
KiCad 9. Schematic and PCB embed the symbols and footprints already placed.
Updating them from the library uses `sym-lib-table` and `fp-lib-table` in
`kicad/`, which point at `kicad/libs/ESP32_mini/`.

The fabrication export from 2026-12-13 (title-block revision 0) is in
`production/v0/`: Gerber, drill and the job file under `gerber/`, the
bill of materials under `bom/`. Leave `production/v0/` unchanged. The
next ordered change is a new revision directory. KiCad still plots into
`kicad/` (`plot` is `./`); move that output into the new revision folder
instead of writing over `v0`. No pick-and-place file was part of this
export.

Commit Gerber and drill files as individual text files so they can be
reviewed. Pack a manufacturer archive locally; zip files are gitignored:

```bash
cd production/<revision>
zip -r mcc-box-<revision>-gerber.zip gerber
```

## Enclosure

Prefer a FreeCAD (`.FCStd`) or OpenSCAD (`.scad`) file as the editable
source. Commit STEP as the interchange format and STL as the print
export. When the enclosure is authored in another CAD tool, commit the
STEP file as the source that others can modify.

## Wiring (MCC-Box, Wemos D1 Mini32)

The source of truth for firmware GPIO is the `wemos_d1_mini32` environment
in [mcc-esp32/platformio.ini](../mcc-esp32/platformio.ini). Update that
file and this section together. RFID chip-select and reset are compile-time
constants in [mcc-esp32/src/main.cpp](../mcc-esp32/src/main.cpp), active
when `ENABLE_RFID` is set.

| Signal | Where it is defined | GPIO on the Wemos MCC-Box |
|--------|---------------------|---------------------------|
| Pulse input | `PulseMeasurePin` | 4 |
| LED | `LED_PIN` | 2 |
| Active buzzer | `BUZZER_PIN` | 14 |
| OLED SDA | `OLED_SDA_PIN` | 21 |
| OLED SCL | `OLED_SCL_PIN` | 22 |
| OLED reset | `OLED_RST_PIN` | unused (`-1`) |
| RFID SS (SPI) | `SS_PIN` in `main.cpp` | 5 |
| RFID reset | `RST_PIN` in `main.cpp` | 26 |

The pulse input needs an external 10 kΩ pull-up to 3.3 V and a 100 nF
capacitor between ground and 3.3 V. The firmware README explains why the
internal pull-up is not enough (Hardware Requirements).

Heltec WiFi LoRa 32 V2 and V3 wiring is documented only in
[mcc-esp32/README.md](../mcc-esp32/README.md).

## Safety

The MCC-Box runs at USB 5 V and 3.3 V logic. Treat the board as
ESD-sensitive. The design and any product made from it are provided
without warranty; the disclaimer is section 6 of [LICENSE](LICENSE).

## License

Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin

This hardware design is licensed under the CERN Open Hardware Licence
Version 2 - Weakly Reciprocal (SPDX: `CERN-OHL-W-2.0`). See
[LICENSE](LICENSE) and third-party notes in [NOTICE](NOTICE).

Source Location: https://github.com/codeforberlin/mycyclingcity/tree/main/mcc-hardware
