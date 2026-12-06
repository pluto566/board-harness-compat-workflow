# SimpleFOCShield v4 Minimal Reproducible Evidence Notice

- **Upstream Project**: [simplefoc/Arduino-SimpleFOCShield](https://github.com/simplefoc/Arduino-SimpleFOCShield) (v4.1)
- **Original EasyEDA Pro Project**: [SimpleFOCShield v4 on OSHWLab](https://oshwlab.com/the.skuric/project_mzcekczw)
- **License**: MIT License (see `LICENSE` in this directory; `Copyright (c) 2020 SimpleFOCproject`)
- **Source Design Archive**: `EasyEDA/ProPrj_SimpleFOCShield v4_2026-11-17.epro2` (imported to `.eprj3` and exported via `tools/export_board_v2.js` with JLCEDA Pro `4.1.126.e878aa07`)

## Included Artifacts & Provenance

1. `export/export.json` (`SHA-256: FA48FC8DDB935F41F52B7DD356A0377D6E9165184ED3CAB877D35F107B2DCADD`) and `export/simplefoc_shield_v4.net` (`SHA-256: 1019700B205C40BBE2C8FC466DA98DD33EDD46C5A5FFFFF526297ADCC80234FD`)
   - **Evidence Tier**: `eda_verified` (real JLCEDA Pro `4.1.126` export of `SimpleFOCShield v4`).
   - Verified connectors: `CN2` (`SM04B-SRSS-TB`, 4-pin Qwiic/STEMMA I2C, `geometry_verified=True`), `CN1` (`SM06B-SRSS-TB`, 6-pin SPI, `geometry_verified=True`).
2. `roles.csv`
   - Explicit electrical role declarations for `CN2` (3.3 V Qwiic I2C mode) and `CN1` (3.3 V SPI mode) derived from `SimpleFOCShield v4` schematic nets (`GND`, `VDD`, `SDA`, `SCL`, `PIN11`, `PIN12`, `PIN13`, `PIN4`).
3. `qwiic_sensors.csv`, `H_QWIIC_4P.json`, `workspace.json`, `case_qwiic_reuse.json`, `case_qwiic_repin.json`
   - End-to-end harness compatibility case pairing the real `eda_verified` `SimpleFOCShield v4` (`CN2`) host board against two `table_only` companion Qwiic I2C sensor daughter boards (`qwiic_std_revA` for `PASS` reuse; `qwiic_swapped_revB` for `REPIN` moving 2 terminals on end `B`).
   - Resulting workspace `evidence_tier` is honestly marked `mixed` (`simplefoc_v4` = `eda_verified`, companion sensor pinouts = `table_only`), and harness `continuity_tier` is `unmeasured`.
