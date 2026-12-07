"""Extended built-in industrial connector specifications (JST GH/ZH/VH, PicoBlade, KF2510, 5.08mm blocks, XT30/60, FHDR)."""

from __future__ import annotations

from ..contracts import ConnectorSpec, KeyingSpec


def build_builtin_ext_specs() -> list[ConnectorSpec]:
    """Build extended high-frequency built-in connector specifications."""
    from .builtins import _dual_row_idc_cavities, _mating_pair, _single_row_cavities

    specs: list[ConnectorSpec] = []

    # 1. JST GH 1.25 mm (2..10P, latch_top, 50V/1A)
    for n in range(2, 11):
        code = f"{n:02d}"
        h_pn, s_pn = f"BM{code}B-GHS-TBT", f"GHR-{code}V-S"
        specs.extend(_mating_pair(
            header_pn=h_pn, housing_pn=s_pn, manufacturer="JST", series="GH",
            pitch_um=1250, rows=1, circuits=n,
            cavities=_single_row_cavities(n, 1250, pin1_on_right=False, rated_current_ma=1000, min_awg=26, max_awg=30),
            keying=KeyingSpec(f"GH-{n}", "latch_top", True, True, False, ("GH",)),
            terminal_parts=("SSHL-002T-P0.2",),
            header_aliases=(
                f"BM{n}B-GHS-TBT", f"SM{code}B-GHS-TB", f"SM{n}B-GHS-TB",
                f"JST_GH_{h_pn}", f"JST_GH_{h_pn}_1x{code}-1MP_P1.25mm_Vertical",
                f"CONN-SMD_{n}P-P1.25_{h_pn}", f"GH1.25-{n}P", f"GH-{n}A",
            ),
            housing_aliases=(f"GHR-{n}V-S", f"JST_GH_{s_pn}", f"GH-1.25-{n}P"),
            rated_voltage_mv=50000, rated_current_ma=1000,
            header_citations=("https://www.jst-mfg.com/product/pdf/eng/eGH.pdf",),
            housing_citations=("https://www.jst-mfg.com/product/pdf/eng/eGH.pdf",),
        ))

    # 2. JST ZH 1.50 mm (2..10P, latch_top, 50V/1A)
    for n in range(2, 11):
        h_pn, s_pn = f"B{n}B-ZR", f"ZHR-{n}"
        specs.extend(_mating_pair(
            header_pn=h_pn, housing_pn=s_pn, manufacturer="JST", series="ZH",
            pitch_um=1500, rows=1, circuits=n,
            cavities=_single_row_cavities(n, 1500, pin1_on_right=False, rated_current_ma=1000, min_awg=26, max_awg=32),
            keying=KeyingSpec(f"ZH-{n}", "latch_top", True, True, False, ("ZH",)),
            terminal_parts=("SZH-002T-P0.5",),
            header_aliases=(
                f"JST_ZH_{h_pn}", f"S{n}B-ZR", f"B{n}B-ZR-SM4-TF",
                f"JST_ZH_{h_pn}_1x{n:02d}_P1.50mm_Vertical",
                f"CONN-TH_{n}P-P1.50_{h_pn}", f"ZH-{n}A", f"ZH1.5-{n}P",
            ),
            housing_aliases=(f"JST_ZH_{s_pn}", f"ZH-1.5-{n}P"),
            rated_voltage_mv=50000, rated_current_ma=1000,
            header_citations=("https://www.jst-mfg.com/product/pdf/eng/eZH.pdf",),
            housing_citations=("https://www.jst-mfg.com/product/pdf/eng/eZH.pdf",),
        ))

    # 3. JST VH 3.96 mm (2..6P, latch_top, 250V/10A)
    for n in range(2, 7):
        h_pn, s_pn = f"B{n}P-VH", f"VHR-{n}N"
        specs.extend(_mating_pair(
            header_pn=h_pn, housing_pn=s_pn, manufacturer="JST", series="VH",
            pitch_um=3960, rows=1, circuits=n,
            cavities=_single_row_cavities(n, 3960, pin1_on_right=False, rated_current_ma=10000, min_awg=16, max_awg=22),
            keying=KeyingSpec(f"VH-{n}", "latch_top", True, True, False, ("VH",)),
            terminal_parts=("SVH-21T-P1.1",),
            header_aliases=(
                f"JST_VH_{h_pn}", f"B{n}P-VH-B", f"B{n}PS-VH",
                f"JST_VH_{h_pn}_1x{n:02d}_P3.96mm_Vertical",
                f"CONN-TH_{n}P-P3.96_{h_pn}", f"VH3.96-{n}P",
            ),
            housing_aliases=(f"JST_VH_{s_pn}", f"VHR-{n}", f"VH-3.96-{n}P"),
            rated_voltage_mv=250000, rated_current_ma=10000,
            header_citations=("https://www.jst-mfg.com/product/pdf/eng/eVH.pdf",),
            housing_citations=("https://www.jst-mfg.com/product/pdf/eng/eVH.pdf",),
        ))

    # 4. Molex PicoBlade 1.25 mm (2..10P, slot_top, 125V/1A)
    for n in range(2, 11):
        code = f"{n:02d}"
        h_pn, s_pn = f"53047-{code}10", f"51021-{code}00"
        specs.extend(_mating_pair(
            header_pn=h_pn, housing_pn=s_pn, manufacturer="Molex", series="PICOBLADE-1.25",
            pitch_um=1250, rows=1, circuits=n,
            cavities=_single_row_cavities(n, 1250, pin1_on_right=False, rated_current_ma=1000, min_awg=26, max_awg=32),
            keying=KeyingSpec(f"PICOBLADE-{n}", "slot_top", True, True, False, ("PICOBLADE-1.25",)),
            terminal_parts=("50079-8000", "50058-8000"),
            header_aliases=(
                f"Molex_PicoBlade_{h_pn}_1x{code}_P1.25mm_Vertical",
                f"53048-{code}10", f"53261-{code}71",
                f"CONN-TH_{n}P-P1.25_{h_pn}", f"PicoBlade-1x{n}", f"MX1.25-{n}P",
            ),
            housing_aliases=(f"Molex_PicoBlade_{s_pn}", f"PicoBlade-Housing-1x{n}"),
            rated_voltage_mv=125000, rated_current_ma=1000,
            header_citations=("Molex PicoBlade 1.25mm Product Spec PS-51021-024",),
            housing_citations=("Molex PicoBlade 1.25mm Crimp Housing 51021",),
        ))

    # 5. KF2510 / 2510 2.54 mm (2..8P, latch_top, 250V/3A)
    for n in range(2, 9):
        h_pn, s_pn = f"KF2510-{n}A", f"KF2510-{n}Y"
        specs.extend(_mating_pair(
            header_pn=h_pn, housing_pn=s_pn, manufacturer="Generic", series="KF2510-2.54",
            pitch_um=2540, rows=1, circuits=n,
            cavities=_single_row_cavities(n, 2540, pin1_on_right=False, rated_current_ma=3000, min_awg=22, max_awg=28),
            keying=KeyingSpec(f"KF2510-{n}", "latch_top", True, True, False, ("KF2510-2.54",)),
            terminal_parts=("KF2510-T",),
            header_aliases=(
                f"KF2510-{n}AW", f"KF2510-{n}P", f"2510-{n}A", f"2510-{n}P",
                f"CONN-TH_{n}P-P2.54_{h_pn}",
                f"Molex_KK_254_AE-6410-{n}A_1x{n:02d}_P2.54mm_Vertical",
            ),
            housing_aliases=(f"KF2510-{n}P-H", f"2510-{n}Y"),
            rated_voltage_mv=250000, rated_current_ma=3000,
            header_citations=("KF2510 2.54mm Polarized Wafer Connector Spec (250V/3A)",),
            housing_citations=("KF2510 2.54mm Crimp Housing Spec (250V/3A)",),
        ))

    # 6. 5.08 mm Terminal Blocks (2..8P): unkeyed screw block KF301 + keyed pluggable 2EDGR/2EDGK
    for n in range(2, 9):
        kf_pn = f"KF301-5.08-{n}P"
        specs.append(
            ConnectorSpec(
                part_number=kf_pn, manufacturer="Generic", series="KF301-5.08",
                gender="header", mounting="tht_vertical", pitch_um=5080, rows=1, circuits=n,
                cavities=_single_row_cavities(n, 5080, pin1_on_right=False, rated_current_ma=10000, min_awg=14, max_awg=22),
                keying=KeyingSpec(f"KF301-5.08-{n}", "symmetric_unkeyed", False, False, True, ()),
                mating_parts=(),
                footprint_aliases=(
                    f"KF301-{n}P", f"WJ301V-5.08-{n}P", f"CONN-TH_{n}P-P5.08_{kf_pn}",
                    f"TerminalBlock_Phoenix_MKDS-1,5-{n}-5.08_1x{n:02d}_P5.08mm_Horizontal",
                ),
                rated_voltage_mv=300000, rated_current_ma=10000,
                evidence_tier="datasheet_verified",
                citations=("KF301 5.08mm PCB Screw Terminal Block Spec (300V/10A, unkeyed)",),
            )
        )
        edg_h, edg_s = f"2EDGR-5.08-{n}P", f"2EDGK-5.08-{n}P"
        specs.extend(_mating_pair(
            header_pn=edg_h, housing_pn=edg_s, manufacturer="Generic", series="2EDG-5.08",
            pitch_um=5080, rows=1, circuits=n,
            cavities=_single_row_cavities(n, 5080, pin1_on_right=False, rated_current_ma=15000, min_awg=12, max_awg=24),
            keying=KeyingSpec(f"2EDG-5.08-{n}", "slot_top", True, True, False, ("2EDG-5.08",)),
            terminal_parts=(),
            header_aliases=(
                f"2EDGRC-5.08-{n}P", f"2EDG-5.08-{n}P", f"15EDGRC-5.08-{n}P",
                f"CONN-TH_{n}P-P5.08_{edg_h}",
                f"TerminalBlock_Phoenix_MCV-1,5-{n}-G-5.08_1x{n:02d}_P5.08mm_Vertical",
            ),
            housing_aliases=(f"2EDGKM-5.08-{n}P", f"15EDGK-5.08-{n}P", f"2EDGK-{n}P"),
            rated_voltage_mv=300000, rated_current_ma=15000,
            header_citations=("2EDG 5.08mm Pluggable Terminal Block Spec (300V/15A)",),
            housing_citations=("2EDG 5.08mm Pluggable Terminal Plug Spec (300V/15A)",),
        ))

    # 7. XT30 / XT60 Polarized DC Power Connectors (2P, chamfer_right, 500V / 15A & 30A)
    for series, pitch_um, current_ma, min_awg, max_awg, kicad_suffix in (
        ("XT30", 5000, 15000, 16, 18, "AMASS_XT30U-M_1x02_P5.00mm_Vertical"),
        ("XT60", 7200, 30000, 12, 14, "AMASS_XT60H-M_1x02_P7.20mm_Vertical"),
    ):
        plug_pn, rec_pn = f"{series}-M", f"{series}-F"
        cavs = _single_row_cavities(
            2, pitch_um, pin1_on_right=False, rated_current_ma=current_ma, min_awg=min_awg, max_awg=max_awg,
        )
        keying = KeyingSpec(series, "chamfer_right", True, True, False, (series,))
        cite = (f"AMASS {series} Polarized DC Power Connector Datasheet (500V/{current_ma // 1000}A)",)
        specs.append(
            ConnectorSpec(
                part_number=plug_pn, manufacturer="AMASS", series=series, gender="plug",
                mounting="tht_vertical", pitch_um=pitch_um, rows=1, circuits=2, cavities=cavs,
                keying=keying, mating_parts=(rec_pn,),
                footprint_aliases=(
                    f"{series}U-M", f"{series}H-M", f"{series}PW-M", f"{series}-M-PCB",
                    f"AMASS_{plug_pn}", kicad_suffix, f"CONN-TH_{plug_pn}",
                ),
                rated_voltage_mv=500000, rated_current_ma=current_ma,
                evidence_tier="datasheet_verified", citations=cite,
            )
        )
        specs.append(
            ConnectorSpec(
                part_number=rec_pn, manufacturer="AMASS", series=series, gender="receptacle",
                mounting="cable_free", pitch_um=pitch_um, rows=1, circuits=2, cavities=cavs,
                keying=keying, mating_parts=(plug_pn,),
                footprint_aliases=(f"{series}U-F", f"{series}H-F", f"{series}PW-F", f"AMASS_{rec_pn}", f"CONN-TH_{rec_pn}"),
                rated_voltage_mv=500000, rated_current_ma=current_ma,
                evidence_tier="datasheet_verified", citations=cite,
            )
        )

    # 8. Generic 2.54 mm Female Pin Sockets FHDR-1XN / 2XN (2..20P, symmetric_ambiguous=True)
    for n in range(2, 21):
        aliases_1 = (
            f"PinSocket_1x{n:02d}_P2.54mm_Vertical",
            f"HDR-F-2.54_1x{n}",
            f"HDR-TH_{n}P-P2.54-V-F",
            f"FHDR-{n}X1/2.54",
            f"DIP-1X{n}P-2.54MM-F",
        )
        aliases_2 = (
            f"PinSocket_2x{n:02d}_P2.54mm_Vertical",
            f"HDR-F-2.54_2x{n}",
            f"HDR-TH_{2 * n}P-P2.54-V-F-R2-C{n}-S2.54",
        )
        for rows, circuits, cavs, tag, fp_aliases in (
            (1, n, _single_row_cavities(n, 2540, pin1_on_right=False, rated_current_ma=3000, min_awg=22, max_awg=28), "1", aliases_1),
            (2, 2 * n, _dual_row_idc_cavities(n, 2540, rated_current_ma=3000, min_awg=22, max_awg=28), "2", aliases_2),
        ):
            specs.append(
                ConnectorSpec(
                    part_number=f"FHDR-{tag}X{n}", manufacturer="Generic", series="DUPONT-2.54",
                    gender="receptacle", mounting="tht_vertical", pitch_um=2540, rows=rows, circuits=circuits,
                    cavities=cavs,
                    keying=KeyingSpec(f"PINHDR-{tag}X{n}", "symmetric_unkeyed", False, False, True, ("DUPONT-2.54",)),
                    mating_parts=(f"HDR-{tag}X{n}",),
                    footprint_aliases=fp_aliases,
                    rated_voltage_mv=250000, rated_current_ma=3000,
                    evidence_tier="datasheet_verified",
                    citations=(f"Generic 2.54mm {tag}xN Female Socket Header (unkeyed)",),
                )
            )

    return specs
