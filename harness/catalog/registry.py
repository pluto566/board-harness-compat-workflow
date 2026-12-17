"""Connector catalog (`connector-catalog/1`) with industrial built-in specs and JSON merging."""

from __future__ import annotations

import re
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
    manifest_id,
    require,
    strict_json_object,
)
from .builtins import build_builtin_specs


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


_PKG_SUFFIX_RE = re.compile(r"(?:\((?:LF|SN|P|R|H|T|E|TR|BK)\))+$", re.IGNORECASE)
_JLC_DUP_SUFFIX_RE = re.compile(r"-\d+$")
_JLC_CONN_PREFIX_RE = re.compile(r"^CONN-(?:SMD|TH)_(?:\d+P-P[\d.]+_)?(?:MEGASTAR_)?", re.IGNORECASE)
_ROHS_HYPHEN_RE = re.compile(r"(?:-LF-SN|-LF|-SN|-TR)$", re.IGNORECASE)
_CN_PINHDR_TAIL_RE = re.compile(r"(?:直针|弯针|直母|弯母|排针|排母|针)$")


def _norm_key(text: str) -> str:
    return text.strip().upper()


def _candidate_keys(raw: str) -> tuple[str, ...]:
    """Generate deterministic normalized lookup candidates without altering pin counts."""
    base = _norm_key(raw)
    out: list[str] = [base]
    if ":" in base:
        out.append(base.split(":", 1)[1].strip())
    expanded: list[str] = []
    for item in out:
        expanded.append(item)
        no_pkg = _PKG_SUFFIX_RE.sub("", item).strip()
        if no_pkg and no_pkg not in expanded:
            expanded.append(no_pkg)
        no_dup = _JLC_DUP_SUFFIX_RE.sub("", no_pkg).strip()
        if no_dup and no_dup not in expanded:
            expanded.append(no_dup)
        no_cn = _CN_PINHDR_TAIL_RE.sub("", no_pkg).strip()
        if no_cn and no_cn not in expanded:
            expanded.append(no_cn)
        no_pref = _JLC_CONN_PREFIX_RE.sub("", no_dup).strip()
        if no_pref and no_pref not in expanded:
            expanded.append(no_pref)
            no_rohs = _ROHS_HYPHEN_RE.sub("", no_pref).strip()
            if no_rohs and no_rohs not in expanded:
                expanded.append(no_rohs)
    return tuple(dict.fromkeys(expanded))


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
                    rated_current_ma=row.get("rated_current_ma"),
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
            rated_voltage_mv=item.get("rated_voltage_mv"),
            rated_current_ma=item.get("rated_current_ma"),
            views=tuple(views),
            evidence_tier=str(item.get("evidence_tier", "user_declared")),
            citations=tuple(str(c) for c in item.get("citations", ())),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ConfirmationRequiredV2("CATALOG_SCHEMA", source, str(exc)) from exc


class ConnectorCatalog:
    """Immutable-style connector catalog supporting MPN/LCSC/footprint lookup and mating checks."""

    _builtin_instance: "ConnectorCatalog | None" = None

    def __init__(self, specs: tuple[ConnectorSpec, ...] | list[ConnectorSpec]) -> None:
        self._by_part: dict[str, ConnectorSpec] = {}
        self._by_lcsc: dict[str, ConnectorSpec] = {}
        self._by_alias: dict[str, ConnectorSpec] = {}
        self._digest_cache: str | None = None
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
        if cls._builtin_instance is None:
            cls._builtin_instance = cls(build_builtin_specs())
        return cls._builtin_instance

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
        base = query.strip().upper()
        hit = self._by_part.get(base) or self._by_lcsc.get(base) or self._by_alias.get(base)
        if hit is not None:
            return hit
        for key in _candidate_keys(query):
            hit = self._by_part.get(key) or self._by_lcsc.get(key) or self._by_alias.get(key)
            if hit is not None:
                return hit
        return None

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
        if self._digest_cache is None:
            self._digest_cache = manifest_id([spec.to_dict() for spec in self.list_parts()])
        return self._digest_cache
