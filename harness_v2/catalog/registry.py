"""Connector catalog (`connector-catalog/1`) with industrial built-in specs and JSON merging."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..contracts import (
    SCHEMA_CONNECTOR_CATALOG,
    CavitySpec,
    ConnectorSpec,
    KeyingSpec,
    ViewTransform,
    to_plain_data,
)
from ..io_utils import (
    ConfirmationRequiredV2,
    is_exact_int,
    manifest_id,
    require,
    strict_json_object,
)


@dataclass(frozen=True)
class MatingCheckResult:
    """Result of checking mechanical and keying compatibility between two connectors."""

    compatible: bool
    header_part: str
    housing_part: str
    reason: str
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return to_plain_data(self)


def _norm_key(text: str) -> str:
    return text.strip().upper()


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
        x_um = offset_2 // 2
        cid = str(idx + 1)
        result.append(
            CavitySpec(
                cavity_id=cid,
                default_pad=cid,
                row=1,
                col=idx + 1,
                x_um=x_um,
                y_um=0,
                rated_current_ma=rated_current_ma,
                min_awg=min_awg,
                max_awg=max_awg,
                max_crimps=1,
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
    # Bottom row (row=2 visually, y=-y_half): circuits 1..cols
    for c in range(cols):
        x_um = (-half_x_2 + 2 * c * pitch_um) // 2
        cid = str(c + 1)
        cavities.append(
            CavitySpec(
                cavity_id=cid,
                default_pad=cid,
                row=2,
                col=c + 1,
                x_um=x_um,
                y_um=-y_half,
                rated_current_ma=rated_current_ma,
                min_awg=min_awg,
                max_awg=max_awg,
                max_crimps=1,
            )
        )
    # Top row near latch (row=1 visually, y=+y_half): circuits cols+1..2*cols
    for c in range(cols):
        x_um = (-half_x_2 + 2 * c * pitch_um) // 2
        cid = str(cols + c + 1)
        cavities.append(
            CavitySpec(
                cavity_id=cid,
                default_pad=cid,
                row=1,
                col=c + 1,
                x_um=x_um,
                y_um=y_half,
                rated_current_ma=rated_current_ma,
                min_awg=min_awg,
                max_awg=max_awg,
                max_crimps=1,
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
        odd_id = str(2 * c + 1)
        even_id = str(2 * c + 2)
        cavities.append(
            CavitySpec(
                cavity_id=odd_id,
                default_pad=odd_id,
                row=2,
                col=c + 1,
                x_um=x_um,
                y_um=-y_half,
                rated_current_ma=rated_current_ma,
                min_awg=min_awg,
                max_awg=max_awg,
                max_crimps=1,
            )
        )
        cavities.append(
            CavitySpec(
                cavity_id=even_id,
                default_pad=even_id,
                row=1,
                col=c + 1,
                x_um=x_um,
                y_um=y_half,
                rated_current_ma=rated_current_ma,
                min_awg=min_awg,
                max_awg=max_awg,
                max_crimps=1,
            )
        )
    cavities.sort(key=lambda item: int(item.cavity_id))
    return tuple(cavities)


def _build_builtin_specs() -> list[ConnectorSpec]:
    specs: list[ConnectorSpec] = []

    # 1. JST XH Series (2..10 circuits, 2.50 mm pitch, pin 1 on right at boss_right)
    for n in range(2, 11):
        cavities = _single_row_cavities(
            n, 2500, pin1_on_right=True, rated_current_ma=3000, min_awg=22, max_awg=30
        )
        keying = KeyingSpec(
            keying_code=f"XH-{n}",
            key_feature="boss_right",
            polarized=True,
            anti_reverse=True,
            symmetric_ambiguous=False,
            mating_series=("XH",),
        )
        header_pn = f"B{n}B-XH-A"
        housing_pn = f"XHP-{n}"
        aliases = [f"JST_XH_{header_pn}", f"CONN-TH_{header_pn}", f"XH-{n}A"]
        views: tuple[ViewTransform, ...] = ()
        if n == 4:
            views = (
                ViewTransform(
                    part_number=header_pn,
                    face="mounting_surface",
                    key_orientation="boss_right",
                    cavity_order=("4", "3", "2", "1"),
                    reference_edge="left",
                    row_count=1,
                    mirrored=False,
                    rotation_deg=0,
                    source="docs/img/jst-xh-p2-pcb-layout.png (JST XH p.2)",
                ),
            )
        specs.append(
            ConnectorSpec(
                part_number=header_pn,
                manufacturer="JST",
                series="XH",
                gender="header",
                mounting="tht_vertical",
                pitch_um=2500,
                rows=1,
                circuits=n,
                cavities=cavities,
                keying=keying,
                mating_parts=(housing_pn,),
                terminal_parts=("SXH-001T-P0.6",),
                footprint_aliases=tuple(aliases),
                lcsc_part="C158012" if n == 4 else None,
                rated_voltage_mv=250000,
                rated_current_ma=3000,
                views=views,
                evidence_tier="datasheet_verified",
                citations=("https://www.jst-mfg.com/product/pdf/eng/eXH.pdf p.2 + p.5",),
            )
        )
        specs.append(
            ConnectorSpec(
                part_number=housing_pn,
                manufacturer="JST",
                series="XH",
                gender="housing",
                mounting="cable_free",
                pitch_um=2500,
                rows=1,
                circuits=n,
                cavities=cavities,
                keying=keying,
                mating_parts=(header_pn,),
                terminal_parts=("SXH-001T-P0.6",),
                footprint_aliases=(f"JST_XH_{housing_pn}",),
                rated_voltage_mv=250000,
                rated_current_ma=3000,
                evidence_tier="datasheet_verified",
                citations=("https://www.jst-mfg.com/product/pdf/eng/eXH.pdf p.4",),
            )
        )

    # 2. JST PH Series (2..10 circuits, 2.00 mm pitch, pin 1 on right at boss_right)
    for n in range(2, 11):
        cavities = _single_row_cavities(
            n, 2000, pin1_on_right=True, rated_current_ma=2000, min_awg=24, max_awg=30
        )
        keying = KeyingSpec(
            keying_code=f"PH-{n}",
            key_feature="latch_top",
            polarized=True,
            anti_reverse=True,
            symmetric_ambiguous=False,
            mating_series=("PH",),
        )
        header_pn = f"B{n}B-PH-K-S"
        housing_pn = f"PHR-{n}"
        specs.append(
            ConnectorSpec(
                part_number=header_pn,
                manufacturer="JST",
                series="PH",
                gender="header",
                mounting="tht_vertical",
                pitch_um=2000,
                rows=1,
                circuits=n,
                cavities=cavities,
                keying=keying,
                mating_parts=(housing_pn,),
                terminal_parts=("SPH-002T-P0.5S",),
                footprint_aliases=(f"JST_PH_{header_pn}", f"PH-{n}A"),
                rated_voltage_mv=100000,
                rated_current_ma=2000,
                evidence_tier="datasheet_verified",
                citations=("https://www.jst-mfg.com/product/pdf/eng/ePH.pdf",),
            )
        )
        specs.append(
            ConnectorSpec(
                part_number=housing_pn,
                manufacturer="JST",
                series="PH",
                gender="housing",
                mounting="cable_free",
                pitch_um=2000,
                rows=1,
                circuits=n,
                cavities=cavities,
                keying=keying,
                mating_parts=(header_pn,),
                terminal_parts=("SPH-002T-P0.5S",),
                footprint_aliases=(f"JST_PH_{housing_pn}",),
                rated_voltage_mv=100000,
                rated_current_ma=2000,
                evidence_tier="datasheet_verified",
                citations=("https://www.jst-mfg.com/product/pdf/eng/ePH.pdf",),
            )
        )

    # 3. Molex Micro-Fit 3.0 Dual-Row (2x2 .. 2x8, 3.00 mm pitch, 5 A)
    for cols in range(2, 9):
        circuits = 2 * cols
        code = f"{circuits:02d}"
        cavities = _dual_row_sequential_cavities(
            cols, 3000, 3000, rated_current_ma=5000, min_awg=20, max_awg=30
        )
        keying = KeyingSpec(
            keying_code=f"MICROFIT3-2X{cols}",
            key_feature="latch_top",
            polarized=True,
            anti_reverse=True,
            symmetric_ambiguous=False,
            mating_series=("MICROFIT-3.0",),
        )
        header_pn = f"43045-{code}00"
        housing_pn = f"43025-{code}00"
        specs.append(
            ConnectorSpec(
                part_number=header_pn,
                manufacturer="Molex",
                series="MICROFIT-3.0",
                gender="header",
                mounting="tht_vertical",
                pitch_um=3000,
                rows=2,
                circuits=circuits,
                cavities=cavities,
                keying=keying,
                mating_parts=(housing_pn,),
                terminal_parts=("43030-0007",),
                footprint_aliases=(f"Molex_MicroFit3_2x{cols}", f"MicroFit-2x{cols}"),
                rated_voltage_mv=600000,
                rated_current_ma=5000,
                evidence_tier="datasheet_verified",
                citations=("Molex Micro-Fit 3.0 Product Spec PS-43045",),
            )
        )
        specs.append(
            ConnectorSpec(
                part_number=housing_pn,
                manufacturer="Molex",
                series="MICROFIT-3.0",
                gender="housing",
                mounting="cable_free",
                pitch_um=3000,
                rows=2,
                circuits=circuits,
                cavities=cavities,
                keying=keying,
                mating_parts=(header_pn,),
                terminal_parts=("43030-0007",),
                footprint_aliases=(f"MicroFit-Housing-2x{cols}",),
                rated_voltage_mv=600000,
                rated_current_ma=5000,
                evidence_tier="datasheet_verified",
                citations=("Molex Micro-Fit 3.0 Receptacle 43025",),
            )
        )

    # 4. IDC Shrouded Box Headers & Sockets (2x5, 2x10, 2x20, 2.54 mm pitch)
    for cols in (5, 10, 20):
        circuits = 2 * cols
        cavities = _dual_row_idc_cavities(
            cols, 2540, rated_current_ma=3000, min_awg=26, max_awg=28
        )
        keying = KeyingSpec(
            keying_code=f"IDC-2X{cols}",
            key_feature="notch_top",
            polarized=True,
            anti_reverse=True,
            symmetric_ambiguous=False,
            mating_series=("IDC-2.54",),
        )
        header_pn = f"DC3-{circuits}P"
        housing_pn = f"FC-{circuits}P"
        specs.append(
            ConnectorSpec(
                part_number=header_pn,
                manufacturer="Generic-IDC",
                series="IDC-2.54",
                gender="header",
                mounting="tht_vertical",
                pitch_um=2540,
                rows=2,
                circuits=circuits,
                cavities=cavities,
                keying=keying,
                mating_parts=(housing_pn,),
                footprint_aliases=(f"IDC-Header_2x{cols:02d}_P2.54mm_Vertical", f"IDC_2X{cols}"),
                rated_voltage_mv=250000,
                rated_current_ma=3000,
                evidence_tier="datasheet_verified",
                citations=("DIN 41651 / IEC 60603-13 Shrouded IDC 2.54mm",),
            )
        )
        specs.append(
            ConnectorSpec(
                part_number=housing_pn,
                manufacturer="Generic-IDC",
                series="IDC-2.54",
                gender="housing",
                mounting="cable_free",
                pitch_um=2540,
                rows=2,
                circuits=circuits,
                cavities=cavities,
                keying=keying,
                mating_parts=(header_pn,),
                footprint_aliases=(f"IDC_SOCKET_2X{cols}",),
                rated_voltage_mv=250000,
                rated_current_ma=3000,
                evidence_tier="datasheet_verified",
                citations=("DIN 41651 / IEC 60603-13 IDC Socket 2.54mm",),
            )
        )

    # 5. Generic Unshrouded Pin Headers 1xN & 2xN (2.54mm, symmetric/unkeyed -> forces orientation confirmation!)
    for n in range(2, 21):
        cav1 = _single_row_cavities(
            n, 2540, pin1_on_right=False, rated_current_ma=3000, min_awg=22, max_awg=28
        )
        unkeyed_1 = KeyingSpec(
            keying_code=f"PINHDR-1X{n}",
            key_feature="symmetric_unkeyed",
            polarized=False,
            anti_reverse=False,
            symmetric_ambiguous=True,
            mating_series=("DUPONT-2.54",),
        )
        specs.append(
            ConnectorSpec(
                part_number=f"HDR-1X{n}",
                manufacturer="Generic",
                series="DUPONT-2.54",
                gender="header",
                mounting="tht_vertical",
                pitch_um=2540,
                rows=1,
                circuits=n,
                cavities=cav1,
                keying=unkeyed_1,
                mating_parts=(f"DUPONT-1X{n}",),
                footprint_aliases=(f"PinHeader_1x{n:02d}_P2.54mm_Vertical", f"HDR-M-2.54_1x{n}"),
                rated_voltage_mv=250000,
                rated_current_ma=3000,
                evidence_tier="datasheet_verified",
                citations=("Generic 2.54mm 1xN Pin Header (unkeyed)",),
            )
        )

        cav2 = _dual_row_idc_cavities(n, 2540, rated_current_ma=3000, min_awg=22, max_awg=28)
        unkeyed_2 = KeyingSpec(
            keying_code=f"PINHDR-2X{n}",
            key_feature="symmetric_unkeyed",
            polarized=False,
            anti_reverse=False,
            symmetric_ambiguous=True,
            mating_series=("DUPONT-2.54",),
        )
        specs.append(
            ConnectorSpec(
                part_number=f"HDR-2X{n}",
                manufacturer="Generic",
                series="DUPONT-2.54",
                gender="header",
                mounting="tht_vertical",
                pitch_um=2540,
                rows=2,
                circuits=2 * n,
                cavities=cav2,
                keying=unkeyed_2,
                mating_parts=(f"DUPONT-2X{n}",),
                footprint_aliases=(f"PinHeader_2x{n:02d}_P2.54mm_Vertical", f"HDR-M-2.54_2x{n}"),
                rated_voltage_mv=250000,
                rated_current_ma=3000,
                evidence_tier="datasheet_verified",
                citations=("Generic 2.54mm 2xN Pin Header (unkeyed)",),
            )
        )

    return specs


def _parse_catalog_spec(item: dict[str, Any], source: str) -> ConnectorSpec:
    require(isinstance(item, dict), "CATALOG_SCHEMA", source, "连接器条目需为 JSON 对象")
    cav_raw = item.get("cavities")
    require(isinstance(cav_raw, list) and bool(cav_raw), "CATALOG_SCHEMA", f"{source}.cavities", "需要非空 cavities 数组")
    cavities = []
    for idx, row in enumerate(cav_raw):
        loc = f"{source}.cavities[{idx}]"
        require(isinstance(row, dict), "CATALOG_SCHEMA", loc, "孔位条目需为对象")
        try:
            cavities.append(
                CavitySpec(
                    cavity_id=str(row["cavity_id"]),
                    default_pad=str(row.get("default_pad", row["cavity_id"])),
                    row=row.get("row", 1),
                    col=row.get("col", idx + 1),
                    x_um=row.get("x_um", 0),
                    y_um=row.get("y_um", 0),
                    rated_current_ma=row.get("rated_current_ma", 3000),
                    min_awg=row.get("min_awg", 22),
                    max_awg=row.get("max_awg", 30),
                    max_crimps=row.get("max_crimps", 1),
                    mechanical_only=bool(row.get("mechanical_only", False)),
                )
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ConfirmationRequiredV2("CATALOG_SCHEMA", loc, str(exc)) from exc

    key_raw = item.get("keying")
    require(isinstance(key_raw, dict), "CATALOG_SCHEMA", f"{source}.keying", "缺少 keying 对象")
    try:
        keying = KeyingSpec(
            keying_code=str(key_raw["keying_code"]),
            key_feature=str(key_raw["key_feature"]),
            polarized=bool(key_raw.get("polarized", True)),
            anti_reverse=bool(key_raw.get("anti_reverse", True)),
            symmetric_ambiguous=bool(key_raw.get("symmetric_ambiguous", False)),
            mating_series=tuple(str(s) for s in key_raw.get("mating_series", ())),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ConfirmationRequiredV2("CATALOG_SCHEMA", f"{source}.keying", str(exc)) from exc

    views = []
    for vidx, vrow in enumerate(item.get("views", [])):
        vloc = f"{source}.views[{vidx}]"
        require(isinstance(vrow, dict), "CATALOG_SCHEMA", vloc, "视图条目需为对象")
        try:
            views.append(
                ViewTransform(
                    part_number=str(vrow.get("part_number", item["part_number"])),
                    face=str(vrow["face"]),
                    key_orientation=str(vrow["key_orientation"]),
                    cavity_order=tuple(str(c) for c in vrow["cavity_order"]),
                    reference_edge=str(vrow.get("reference_edge", "left")),
                    row_count=vrow.get("row_count", 1),
                    mirrored=bool(vrow.get("mirrored", False)),
                    rotation_deg=vrow.get("rotation_deg", 0),
                    source=str(vrow.get("source", source)),
                )
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ConfirmationRequiredV2("CATALOG_SCHEMA", vloc, str(exc)) from exc

    try:
        return ConnectorSpec(
            part_number=str(item["part_number"]),
            manufacturer=str(item.get("manufacturer", "Unknown")),
            series=str(item["series"]),
            gender=str(item["gender"]),
            mounting=str(item.get("mounting", "tht_vertical")),
            pitch_um=item["pitch_um"],
            rows=item.get("rows", 1),
            circuits=item.get("circuits", len(cavities)),
            cavities=tuple(cavities),
            keying=keying,
            mating_parts=tuple(str(p) for p in item.get("mating_parts", ())),
            terminal_parts=tuple(str(p) for p in item.get("terminal_parts", ())),
            footprint_aliases=tuple(str(a) for a in item.get("footprint_aliases", ())),
            lcsc_part=str(item["lcsc_part"]) if item.get("lcsc_part") else None,
            rated_voltage_mv=item.get("rated_voltage_mv", 250000),
            rated_current_ma=item.get("rated_current_ma", 3000),
            views=tuple(views),
            evidence_tier=str(item.get("evidence_tier", "user_declared")),
            citations=tuple(str(c) for c in item.get("citations", ())),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ConfirmationRequiredV2("CATALOG_SCHEMA", source, str(exc)) from exc


class ConnectorCatalog:
    """Immutable-style connector catalog supporting MPN/LCSC/footprint lookup and mating checks."""

    def __init__(self, specs: tuple[ConnectorSpec, ...] | list[ConnectorSpec]) -> None:
        self._by_part: dict[str, ConnectorSpec] = {}
        self._by_lcsc: dict[str, ConnectorSpec] = {}
        self._by_alias: dict[str, ConnectorSpec] = {}
        for spec in specs:
            self._register(spec)

    def _register(self, spec: ConnectorSpec) -> None:
        self._by_part[_norm_key(spec.part_number)] = spec
        if spec.lcsc_part:
            self._by_lcsc[_norm_key(spec.lcsc_part)] = spec
        for alias in spec.footprint_aliases:
            if alias.strip():
                self._by_alias[_norm_key(alias)] = spec

    @classmethod
    def builtin(cls) -> "ConnectorCatalog":
        return cls(_build_builtin_specs())

    def with_specs(self, extra_specs: list[ConnectorSpec] | tuple[ConnectorSpec, ...]) -> "ConnectorCatalog":
        merged = dict(self._by_part)
        for spec in extra_specs:
            merged[_norm_key(spec.part_number)] = spec
        return ConnectorCatalog(list(merged.values()))

    def merge_json_dict(self, data: dict[str, Any], source: str = "catalog") -> "ConnectorCatalog":
        require(
            data.get("schema") == SCHEMA_CONNECTOR_CATALOG,
            "CATALOG_SCHEMA",
            f"{source}#schema",
            f"需要 {SCHEMA_CONNECTOR_CATALOG}",
        )
        entries = data.get("connectors")
        require(isinstance(entries, list), "CATALOG_SCHEMA", f"{source}#connectors", "需要 connectors 数组")
        parsed = [_parse_catalog_spec(item, f"{source}#connectors[{i}]") for i, item in enumerate(entries)]
        return self.with_specs(parsed)

    def merge_json_file(self, path: Path) -> "ConnectorCatalog":
        raw = Path(path).read_bytes()
        data = strict_json_object(raw, str(path))
        return self.merge_json_dict(data, source=str(path))

    def lookup(self, query: str | None) -> ConnectorSpec | None:
        if not query or not isinstance(query, str):
            return None
        key = _norm_key(query)
        return self._by_part.get(key) or self._by_lcsc.get(key) or self._by_alias.get(key)

    def match_component(
        self,
        *,
        mpn: str | None = None,
        lcsc: str | None = None,
        footprint: str | None = None,
        name: str | None = None,
    ) -> ConnectorSpec | None:
        for candidate in (mpn, lcsc, footprint, name):
            found = self.lookup(candidate)
            if found is not None:
                return found
        return None

    def list_parts(self, *, series: str | None = None) -> tuple[ConnectorSpec, ...]:
        items = list(self._by_part.values())
        if series is not None:
            target = _norm_key(series)
            items = [s for s in items if _norm_key(s.series) == target]
        items.sort(key=lambda s: s.part_number)
        return tuple(items)

    def check_mating(self, header_part: str, housing_part: str) -> MatingCheckResult:
        header = self.lookup(header_part)
        housing = self.lookup(housing_part)
        if header is None or housing is None:
            missing = [p for p, obj in ((header_part, header), (housing_part, housing)) if obj is None]
            return MatingCheckResult(
                compatible=False,
                header_part=header_part,
                housing_part=housing_part,
                reason=f"知识库未登记料号 {missing}",
            )
        complementary_genders = {
            ("header", "housing"),
            ("housing", "header"),
            ("plug", "receptacle"),
            ("receptacle", "plug"),
            ("header", "receptacle"),
            ("receptacle", "header"),
        }
        if (header.gender, housing.gender) not in complementary_genders:
            return MatingCheckResult(
                compatible=False,
                header_part=header.part_number,
                housing_part=housing.part_number,
                reason=f"公母类型不互补：{header.part_number}({header.gender}) vs {housing.part_number}({housing.gender})",
            )
        if header.circuits != housing.circuits or header.rows != housing.rows:
            return MatingCheckResult(
                compatible=False,
                header_part=header.part_number,
                housing_part=housing.part_number,
                reason=f"孔数/排数不匹配：{header.rows}x{header.circuits // header.rows} vs {housing.rows}x{housing.circuits // housing.rows}",
            )
        if header.pitch_um != housing.pitch_um:
            return MatingCheckResult(
                compatible=False,
                header_part=header.part_number,
                housing_part=housing.part_number,
                reason=f"节距不匹配：{header.pitch_um} um vs {housing.pitch_um} um",
            )
        explicit_match = (
            _norm_key(housing.part_number) in {_norm_key(p) for p in header.mating_parts}
            or _norm_key(header.part_number) in {_norm_key(p) for p in housing.mating_parts}
        )
        series_match = (
            _norm_key(housing.series) in {_norm_key(s) for s in header.keying.mating_series}
            or _norm_key(header.series) in {_norm_key(s) for s in housing.keying.mating_series}
            or _norm_key(header.series) == _norm_key(housing.series)
        )
        key_match = header.keying.keying_code == housing.keying.keying_code or explicit_match
        if not (explicit_match or (series_match and key_match)):
            return MatingCheckResult(
                compatible=False,
                header_part=header.part_number,
                housing_part=housing.part_number,
                reason=f"系列或防呆键位不匹配：{header.series}/{header.keying.keying_code} vs {housing.series}/{housing.keying.keying_code}",
            )
        warnings: list[str] = []
        if header.keying.symmetric_ambiguous or not header.keying.anti_reverse:
            warnings.append(f"{header.part_number} 无防反接防呆结构，存在反插风险")
        if housing.keying.symmetric_ambiguous or not housing.keying.anti_reverse:
            warnings.append(f"{housing.part_number} 无防反接防呆结构，存在反插风险")
        return MatingCheckResult(
            compatible=True,
            header_part=header.part_number,
            housing_part=housing.part_number,
            reason=f"{header.part_number} ↔ {housing.part_number} 机械与防呆键位兼容（{header.series}, {header.circuits}P）",
            warnings=tuple(warnings),
        )

    def digest(self) -> str:
        return manifest_id([spec.to_dict() for spec in self.list_parts()])
