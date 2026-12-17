"""Built-in industrial connector specifications for ConnectorCatalog."""

from __future__ import annotations

from ..contracts import CavitySpec, ConnectorSpec, KeyingSpec, ViewTransform


def _cavity(
    cid: str,
    row: int,
    col: int,
    x_um: int,
    y_um: int,
    *,
    rated_current_ma: int,
    min_awg: int,
    max_awg: int,
) -> CavitySpec:
    return CavitySpec(
        cavity_id=cid,
        default_pad=cid,
        row=row,
        col=col,
        x_um=x_um,
        y_um=y_um,
        rated_current_ma=rated_current_ma,
        min_awg=min_awg,
        max_awg=max_awg,
        max_crimps=1,
    )


def _single_row_cavities(
    circuits: int,
    pitch_um: int,
    *,
    pin1_on_right: bool,
    rated_current_ma: int,
    min_awg: int,
    max_awg: int,
) -> tuple[CavitySpec, ...]:
    half_span_2 = (circuits - 1) * pitch_um
    result: list[CavitySpec] = []
    for idx in range(circuits):
        offset_2 = half_span_2 - 2 * idx * pitch_um if pin1_on_right else -half_span_2 + 2 * idx * pitch_um
        result.append(
            _cavity(
                str(idx + 1), 1, idx + 1, offset_2 // 2, 0,
                rated_current_ma=rated_current_ma, min_awg=min_awg, max_awg=max_awg,
            )
        )
    return tuple(result)


def _dual_row_sequential_cavities(
    cols: int,
    pitch_um: int,
    row_pitch_um: int,
    *,
    rated_current_ma: int,
    min_awg: int,
    max_awg: int,
) -> tuple[CavitySpec, ...]:
    """Molex Micro-Fit 3.0 style: bottom row 1..N (left->right), top row N+1..2N (left->right)."""
    half_x_2 = (cols - 1) * pitch_um
    y_half = row_pitch_um // 2
    cavities: list[CavitySpec] = []
    for c in range(cols):
        x_um = (-half_x_2 + 2 * c * pitch_um) // 2
        cavities.append(
            _cavity(
                str(c + 1), 2, c + 1, x_um, -y_half,
                rated_current_ma=rated_current_ma, min_awg=min_awg, max_awg=max_awg,
            )
        )
    for c in range(cols):
        x_um = (-half_x_2 + 2 * c * pitch_um) // 2
        cavities.append(
            _cavity(
                str(cols + c + 1), 1, c + 1, x_um, y_half,
                rated_current_ma=rated_current_ma, min_awg=min_awg, max_awg=max_awg,
            )
        )
    return tuple(cavities)


def _dual_row_idc_cavities(
    cols: int,
    pitch_um: int,
    *,
    rated_current_ma: int,
    min_awg: int,
    max_awg: int,
) -> tuple[CavitySpec, ...]:
    """Standard IDC 2.54mm numbering: odd pins (1,3,..) on bottom row, even pins (2,4,..) on top row near notch."""
    half_x_2 = (cols - 1) * pitch_um
    y_half = pitch_um // 2
    cavities: list[CavitySpec] = []
    for c in range(cols):
        x_um = (-half_x_2 + 2 * c * pitch_um) // 2
        cavities.append(
            _cavity(
                str(2 * c + 1), 2, c + 1, x_um, -y_half,
                rated_current_ma=rated_current_ma, min_awg=min_awg, max_awg=max_awg,
            )
        )
        cavities.append(
            _cavity(
                str(2 * c + 2), 1, c + 1, x_um, y_half,
                rated_current_ma=rated_current_ma, min_awg=min_awg, max_awg=max_awg,
            )
        )
    cavities.sort(key=lambda item: int(item.cavity_id))
    return tuple(cavities)


def _mating_pair(
    *,
    header_pn: str,
    housing_pn: str,
    manufacturer: str,
    series: str,
    pitch_um: int,
    rows: int,
    circuits: int,
    cavities: tuple[CavitySpec, ...],
    keying: KeyingSpec,
    terminal_parts: tuple[str, ...],
    header_aliases: tuple[str, ...],
    housing_aliases: tuple[str, ...],
    rated_voltage_mv: int,
    rated_current_ma: int,
    header_citations: tuple[str, ...],
    housing_citations: tuple[str, ...],
    lcsc_part: str | None = None,
    header_views: tuple[ViewTransform, ...] = (),
) -> tuple[ConnectorSpec, ConnectorSpec]:
    header = ConnectorSpec(
        part_number=header_pn, manufacturer=manufacturer, series=series,
        gender="header", mounting="tht_vertical", pitch_um=pitch_um, rows=rows,
        circuits=circuits, cavities=cavities, keying=keying,
        mating_parts=(housing_pn,), terminal_parts=terminal_parts,
        footprint_aliases=header_aliases, lcsc_part=lcsc_part,
        rated_voltage_mv=rated_voltage_mv, rated_current_ma=rated_current_ma,
        views=header_views, evidence_tier="datasheet_verified", citations=header_citations,
    )
    housing = ConnectorSpec(
        part_number=housing_pn, manufacturer=manufacturer, series=series,
        gender="housing", mounting="cable_free", pitch_um=pitch_um, rows=rows,
        circuits=circuits, cavities=cavities, keying=keying,
        mating_parts=(header_pn,), terminal_parts=terminal_parts,
        footprint_aliases=housing_aliases,
        rated_voltage_mv=rated_voltage_mv, rated_current_ma=rated_current_ma,
        evidence_tier="datasheet_verified", citations=housing_citations,
    )
    return header, housing


def _sh_cavities(circuits: int) -> tuple[CavitySpec, ...]:
    """JST SH 1.00 mm SMD header cavities: 1..N electrical + 2 mechanical mounting tabs."""
    elec = _single_row_cavities(
        circuits, 1000, pin1_on_right=False, rated_current_ma=1000, min_awg=28, max_awg=32
    )
    tab_x = ((circuits - 1) * 1000) // 2 + 1300
    tabs = (
        CavitySpec(
            cavity_id=str(circuits + 1), default_pad=str(circuits + 1),
            row=1, col=circuits + 1, x_um=tab_x, y_um=-3875,
            rated_current_ma=0, min_awg=28, max_awg=32, max_crimps=0, mechanical_only=True,
        ),
        CavitySpec(
            cavity_id=str(circuits + 2), default_pad=str(circuits + 2),
            row=1, col=circuits + 2, x_um=-tab_x, y_um=-3875,
            rated_current_ma=0, min_awg=28, max_awg=32, max_crimps=0, mechanical_only=True,
        ),
    )
    return elec + tabs


_BUILTIN_SPECS_CACHE: tuple[ConnectorSpec, ...] | None = None


def build_builtin_specs() -> list[ConnectorSpec]:
    """Build built-in connector specifications (JST XH/PH/SH, Molex Micro-Fit 3.0, IDC, unkeyed headers)."""
    global _BUILTIN_SPECS_CACHE
    if _BUILTIN_SPECS_CACHE is not None:
        return list(_BUILTIN_SPECS_CACHE)
    specs: list[ConnectorSpec] = []

    # 1. JST XH Series (2..10 circuits, 2.50 mm pitch, pin 1 on right at boss_right)
    for n in range(2, 11):
        header_pn, housing_pn = f"B{n}B-XH-A", f"XHP-{n}"
        views: tuple[ViewTransform, ...] = ()
        if n == 4:
            views = (
                ViewTransform(
                    part_number=header_pn, face="mounting_surface", key_orientation="boss_right",
                    cavity_order=("4", "3", "2", "1"), reference_edge="left", row_count=1,
                    mirrored=False, rotation_deg=0, source="docs/img/jst-xh-p2-pcb-layout.png (JST XH p.2)",
                ),
            )
        specs.extend(_mating_pair(
            header_pn=header_pn, housing_pn=housing_pn, manufacturer="JST", series="XH",
            pitch_um=2500, rows=1, circuits=n,
            cavities=_single_row_cavities(n, 2500, pin1_on_right=True, rated_current_ma=3000, min_awg=22, max_awg=30),
            keying=KeyingSpec(f"XH-{n}", "boss_right", True, True, False, ("XH",)),
            terminal_parts=("SXH-001T-P0.6",),
            header_aliases=(
                f"JST_XH_{header_pn}", f"CONN-TH_{header_pn}", f"XH-{n}A", f"XH-{n}AW",
                f"S{n}B-XH-A", f"CONN-TH_{n}P-P2.50_{header_pn}",
                f"B{n}B-XH-A-G", f"B{n}B-XH-A-BK", f"B{n}B-XH-A(LF)(SN)",
                f"CONN-TH_{n}P-P2.50_{header_pn}-G",
            ),
            housing_aliases=(f"JST_XH_{housing_pn}",),
            rated_voltage_mv=250000, rated_current_ma=3000,
            header_citations=("https://www.jst-mfg.com/product/pdf/eng/eXH.pdf p.2 + p.5",),
            housing_citations=("https://www.jst-mfg.com/product/pdf/eng/eXH.pdf p.4",),
            lcsc_part="C158012" if n == 4 else None, header_views=views,
        ))

    # 2. JST PH Series (2..10 circuits, 2.00 mm pitch, pin 1 on right at latch_top)
    for n in range(2, 11):
        header_pn, housing_pn = f"B{n}B-PH-K-S", f"PHR-{n}"
        specs.extend(_mating_pair(
            header_pn=header_pn, housing_pn=housing_pn, manufacturer="JST", series="PH",
            pitch_um=2000, rows=1, circuits=n,
            cavities=_single_row_cavities(n, 2000, pin1_on_right=True, rated_current_ma=2000, min_awg=24, max_awg=30),
            keying=KeyingSpec(f"PH-{n}", "latch_top", True, True, False, ("PH",)),
            terminal_parts=("SPH-002T-P0.5S",),
            header_aliases=(
                f"JST_PH_{header_pn}", f"PH-{n}A", f"PH-{n}AW", f"B{n}B-PH-KL",
                f"B{n}B-PH-K", f"S{n}B-PH-K-S", f"CONN-TH_{n}P-P2.00_{header_pn}",
            ),
            housing_aliases=(f"JST_PH_{housing_pn}",),
            rated_voltage_mv=100000, rated_current_ma=2000,
            header_citations=("https://www.jst-mfg.com/product/pdf/eng/ePH.pdf",),
            housing_citations=("https://www.jst-mfg.com/product/pdf/eng/ePH.pdf",),
        ))

    # 2b. JST SH Series (2..10 circuits, 1.00 mm pitch, pin 1 on left at latch_top; SM*B-SRSS-TB + SHR-*V-S-B)
    _sh_lcsc = {
        2: ("C160402", ("C7430444",)),
        3: ("C160403", ("C7430445",)),
        4: ("C28867426", ("C160404", "C7430446")),
        5: ("C160406", ("C7430447",)),
        6: ("C160405", ("C7430448",)),
        8: ("C7430450", ()),
    }
    for n in range(2, 11):
        code = f"{n:02d}"
        header_pn, housing_pn = f"SM{code}B-SRSS-TB", f"SHR-{code}V-S-B"
        lcsc_primary, lcsc_extra = _sh_lcsc.get(n, (None, ()))
        specs.extend(_mating_pair(
            header_pn=header_pn, housing_pn=housing_pn, manufacturer="JST", series="SH",
            pitch_um=1000, rows=1, circuits=n,
            cavities=_sh_cavities(n),
            keying=KeyingSpec(f"SH-{n}", "latch_top", True, True, False, ("SH",)),
            terminal_parts=("SSH-003T-P0.2-H",),
            header_aliases=(
                f"SM{n}B-SRSS-TB", f"BM{code}B-SRSS-TB", f"BM{n}B-SRSS-TB",
                f"ZX-SH1.0-{n}PWT", f"ZX-SH1.0-{n}PLT", f"SH1.0-{n}P", f"SH1.0-{n}AW",
                f"CONN-SMD_{n}P-P1.00_{header_pn}-LF-SN", f"CONN-SMD_{header_pn}-LF-SN",
                f"CONN-SMD_{n}P-P1.00_MEGASTAR_ZX-SH1.0-{n}PWT",
                f"CONN-SMD_{n}P-P1.00_HX-1.0-{n}P-WT",
                f"WAFER-SH1.0-{n}PWB", f"WAFER-SH1.0-{n}PWZ", f"CONN-SMD_{n}P-P1.00_SH",
                f"JST_SH_{header_pn}_1x{code}-1MP_P1.00mm_Horizontal",
                *lcsc_extra,
            ),
            housing_aliases=(
                f"SHR-{n}V-S-B", f"SHR-{code}V-S", f"SHR-{n}V-S",
                f"JST_SH_{housing_pn}", f"SH-1.0-{n}P",
            ),
            rated_voltage_mv=50000, rated_current_ma=1000,
            header_citations=("https://www.jst-mfg.com/product/pdf/eng/eSH.pdf p.1-2 (SM*B-SRSS-TB)",),
            housing_citations=("https://www.jst-mfg.com/product/pdf/eng/eSH.pdf p.1 (SHR-*V-S-B)",),
            lcsc_part=lcsc_primary,
        ))

    # 3. Molex Micro-Fit 3.0 Dual-Row (2x2 .. 2x8, 3.00 mm pitch, 5 A)
    for cols in range(2, 9):
        circuits = 2 * cols
        code = f"{circuits:02d}"
        specs.extend(_mating_pair(
            header_pn=f"43045-{code}00", housing_pn=f"43025-{code}00",
            manufacturer="Molex", series="MICROFIT-3.0", pitch_um=3000, rows=2, circuits=circuits,
            cavities=_dual_row_sequential_cavities(cols, 3000, 3000, rated_current_ma=5000, min_awg=20, max_awg=30),
            keying=KeyingSpec(f"MICROFIT3-2X{cols}", "latch_top", True, True, False, ("MICROFIT-3.0",)),
            terminal_parts=("43030-0007",),
            header_aliases=(f"Molex_MicroFit3_2x{cols}", f"MicroFit-2x{cols}"),
            housing_aliases=(f"MicroFit-Housing-2x{cols}",),
            rated_voltage_mv=600000, rated_current_ma=5000,
            header_citations=("Molex Micro-Fit 3.0 Product Spec PS-43045",),
            housing_citations=("Molex Micro-Fit 3.0 Receptacle 43025",),
        ))

    # 3b. KF128 5.0 mm screw terminal blocks (2P/3P board side, unkeyed)
    for n in (2, 3):
        kf128_pn = f"KF128-5.0-{n}P"
        specs.append(
            ConnectorSpec(
                part_number=kf128_pn, manufacturer="Generic", series="KF128",
                gender="header", mounting="tht_vertical", pitch_um=5000, rows=1, circuits=n,
                cavities=_single_row_cavities(n, 5000, pin1_on_right=False, rated_current_ma=10000, min_awg=14, max_awg=22),
                keying=KeyingSpec(f"KF128-{n}", "symmetric_unkeyed", False, False, True, ()),
                mating_parts=(kf128_pn,),  # 螺钉端子直接压线，无独立线端胶壳
                footprint_aliases=(
                    f"KF128-{n}P", f"KF128-5.0-{n}P", f"WJ128-5.0-{n}P",
                    f"CONN-TH_{n}P-P5.00_{kf128_pn}",
                    f"TerminalBlock_KF128-5.0-{n}P",
                ),
                rated_voltage_mv=300000, rated_current_ma=10000,
                evidence_tier="datasheet_verified",
                citations=("KF128 5.0mm PCB Screw Terminal Block Spec (300V/10A, 5.0mm pitch)",),
            )
        )

    # 4. IDC Shrouded Box Headers & Sockets (2x5, 2x10, 2x20, 2.54 mm pitch)
    for cols in (5, 10, 20):
        circuits = 2 * cols
        specs.extend(_mating_pair(
            header_pn=f"DC3-{circuits}P", housing_pn=f"FC-{circuits}P",
            manufacturer="Generic-IDC", series="IDC-2.54", pitch_um=2540, rows=2, circuits=circuits,
            cavities=_dual_row_idc_cavities(cols, 2540, rated_current_ma=3000, min_awg=26, max_awg=28),
            keying=KeyingSpec(f"IDC-2X{cols}", "notch_top", True, True, False, ("IDC-2.54",)),
            terminal_parts=(),
            header_aliases=(f"IDC-Header_2x{cols:02d}_P2.54mm_Vertical", f"IDC_2X{cols}"),
            housing_aliases=(f"IDC_SOCKET_2X{cols}",),
            rated_voltage_mv=250000, rated_current_ma=3000,
            header_citations=("DIN 41651 / IEC 60603-13 Shrouded IDC 2.54mm",),
            housing_citations=("DIN 41651 / IEC 60603-13 IDC Socket 2.54mm",),
        ))

    # 5. Generic Unshrouded Pin Headers 1xN & 2xN (2.54mm, symmetric/unkeyed -> forces orientation confirmation!)
    for n in range(2, 21):
        aliases_1 = (
            f"PinHeader_1x{n:02d}_P2.54mm_Vertical",
            f"HDR-M-2.54_1x{n}",
            f"HDR-TH_{n}P-P2.54-V-M",
            f"HDR-{n}X1/2.54",
            f"DIP-1X{n}P-2.54MM-M",
            f"HDR2.54-LI-{n}P",
            f"2.54-1*{n}P",
            f"2.54-1x{n}P",
        )
        aliases_2 = (
            f"PinHeader_2x{n:02d}_P2.54mm_Vertical",
            f"HDR-M-2.54_2x{n}",
            f"HDR-TH_{2 * n}P-P2.54-V-M-R2-C{n}-S2.54",
        )
        for rows, circuits, cavs, tag, fp_aliases in (
            (1, n, _single_row_cavities(n, 2540, pin1_on_right=False, rated_current_ma=3000, min_awg=22, max_awg=28), "1", aliases_1),
            (2, 2 * n, _dual_row_idc_cavities(n, 2540, rated_current_ma=3000, min_awg=22, max_awg=28), "2", aliases_2),
        ):
            specs.append(
                ConnectorSpec(
                    part_number=f"HDR-{tag}X{n}", manufacturer="Generic", series="DUPONT-2.54",
                    gender="header", mounting="tht_vertical", pitch_um=2540, rows=rows, circuits=circuits,
                    cavities=cavs,
                    keying=KeyingSpec(f"PINHDR-{tag}X{n}", "symmetric_unkeyed", False, False, True, ("DUPONT-2.54",)),
                    mating_parts=(f"DUPONT-{tag}X{n}", f"FHDR-{tag}X{n}"),
                    footprint_aliases=fp_aliases,
                    rated_voltage_mv=250000, rated_current_ma=3000,
                    evidence_tier="datasheet_verified",
                    citations=(f"Generic 2.54mm {tag}xN Pin Header (unkeyed)",),
                )
            )
    from .builtins_ext import build_builtin_ext_specs

    specs.extend(build_builtin_ext_specs())
    _BUILTIN_SPECS_CACHE = tuple(specs)
    return list(_BUILTIN_SPECS_CACHE)
