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


def build_builtin_specs() -> list[ConnectorSpec]:
    """Build built-in connector specifications (JST XH/PH, Molex Micro-Fit 3.0, IDC, unkeyed headers)."""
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
            header_aliases=(f"JST_XH_{header_pn}", f"CONN-TH_{header_pn}", f"XH-{n}A"),
            housing_aliases=(f"JST_XH_{housing_pn}",),
            rated_voltage_mv=250000, rated_current_ma=3000,
            header_citations=("https://www.jst-mfg.com/product/pdf/eng/eXH.pdf p.2 + p.5",),
            housing_citations=("https://www.jst-mfg.com/product/pdf/eng/eXH.pdf p.4",),
            lcsc_part="C158012" if n == 4 else None, header_views=views,
        ))

    # 2. JST PH Series (2..10 circuits, 2.00 mm pitch, pin 1 on right at boss_right)
    for n in range(2, 11):
        header_pn, housing_pn = f"B{n}B-PH-K-S", f"PHR-{n}"
        specs.extend(_mating_pair(
            header_pn=header_pn, housing_pn=housing_pn, manufacturer="JST", series="PH",
            pitch_um=2000, rows=1, circuits=n,
            cavities=_single_row_cavities(n, 2000, pin1_on_right=True, rated_current_ma=2000, min_awg=24, max_awg=30),
            keying=KeyingSpec(f"PH-{n}", "latch_top", True, True, False, ("PH",)),
            terminal_parts=("SPH-002T-P0.5S",),
            header_aliases=(f"JST_PH_{header_pn}", f"PH-{n}A"),
            housing_aliases=(f"JST_PH_{housing_pn}",),
            rated_voltage_mv=100000, rated_current_ma=2000,
            header_citations=("https://www.jst-mfg.com/product/pdf/eng/ePH.pdf",),
            housing_citations=("https://www.jst-mfg.com/product/pdf/eng/ePH.pdf",),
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
        for rows, circuits, cavs, tag in (
            (1, n, _single_row_cavities(n, 2540, pin1_on_right=False, rated_current_ma=3000, min_awg=22, max_awg=28), "1"),
            (2, 2 * n, _dual_row_idc_cavities(n, 2540, rated_current_ma=3000, min_awg=22, max_awg=28), "2"),
        ):
            specs.append(
                ConnectorSpec(
                    part_number=f"HDR-{tag}X{n}", manufacturer="Generic", series="DUPONT-2.54",
                    gender="header", mounting="tht_vertical", pitch_um=2540, rows=rows, circuits=circuits,
                    cavities=cavs,
                    keying=KeyingSpec(f"PINHDR-{tag}X{n}", "symmetric_unkeyed", False, False, True, ("DUPONT-2.54",)),
                    mating_parts=(f"DUPONT-{tag}X{n}",),
                    footprint_aliases=(f"PinHeader_{tag}x{n:02d}_P2.54mm_Vertical", f"HDR-M-2.54_{tag}x{n}"),
                    rated_voltage_mv=250000, rated_current_ma=3000,
                    evidence_tier="datasheet_verified",
                    citations=(f"Generic 2.54mm {tag}xN Pin Header (unkeyed)",),
                )
            )
    return specs
