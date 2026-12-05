"""Incremental CAS evidence engine, board net pass-through tracer and continuity receipts."""

from __future__ import annotations

import re
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..adapters import ParsedBoardGraph, get_adapter
from ..adapters.base import _GND_NET_RE, _RAIL_VOLTAGE_RE, parse_role_table
from ..catalog.registry import ConnectorCatalog
from ..contracts import (
    SCHEMA_HARNESS_INVENTORY_V2,
    SCHEMA_WORKSPACE_V2,
    BoardArtifactV2,
    BoardConnectorV2,
    BoardPinV2,
    ConductorV2,
    ContinuityMeasurement,
    ElectricalAttr,
    HarnessEndV2,
    HarnessTopologyV2,
    TerminalRef,
    WorkspaceEvidenceV2,
    to_plain_data,
)
from ..io_utils import (
    ConfirmationRequiredV2,
    ReadOnceStore,
    atomic_write_bytes,
    atomic_write_json,
    is_exact_int,
    manifest_id,
    require,
    sha256_bytes,
    strict_json_object,
)

SCHEMA_CONTINUITY_RECEIPT = "continuity-receipt/1"
_ADAPTER_CACHE_VERSION = "2"

_BYPASS_PREFIX_RE = re.compile(r"^(?:C|TP|TVS|ESD|ZD|LED|FID|MH)(?:\d+[A-Z0-9_]*|_[A-Z0-9_]+)$", re.IGNORECASE)
_SERIES_PREFIX_RE = re.compile(r"^(?:R|RN|FB|L|F|PTC|RT|JP|SJ|SB)(?:\d+[A-Z0-9_]*|_[A-Z0-9_]+)$", re.IGNORECASE)
_DIODE_PREFIX_RE = re.compile(r"^D(?:\d+[A-Z0-9_]*|_[A-Z0-9_]+)$", re.IGNORECASE)
_ESD_KEYWORD_RE = re.compile(r"(?:TVS|ESD|PESD|SMBJ|SMAJ|USBLC|ZENER|CLAMP)", re.IGNORECASE)
_POWER_RAIL_RE = re.compile(r"^(?:VCC|VDD|VBUS|VIN|VOUT|VBAT|VSYS|PWR|AVDD|DVDD|IOVDD)(?:[_-].*)?$", re.IGNORECASE)


@dataclass(frozen=True)
class NetTraceResult:
    """Result of tracing a connector pin across board series passives to terminal ICs."""

    connector_ref: str
    pin_number: str
    start_net: str
    visited_nets: tuple[str, ...]
    device_pins: tuple[str, ...]
    series_components: tuple[str, ...]
    bypassed_components: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return to_plain_data(self)


@dataclass(frozen=True)
class WorkspaceLoadResult:
    """Loaded WorkspaceEvidenceV2 together with CAS incremental cache telemetry."""

    workspace: WorkspaceEvidenceV2
    cache_hits: tuple[str, ...]
    cache_misses: tuple[str, ...]
    artifact_ids: Mapping[str, str]


def _is_power_or_ground_net(net_name: str) -> bool:
    return bool(
        _GND_NET_RE.match(net_name)
        or _RAIL_VOLTAGE_RE.match(net_name)
        or _POWER_RAIL_RE.match(net_name)
    )


def trace_connector_pin(
    graph: ParsedBoardGraph,
    connector_ref: str,
    pin_number: str,
    *,
    max_hops: int = 8,
) -> NetTraceResult:
    """Trace from a connector pin across series passives (R/FB/L/F/JP) to terminal device pins.

    - Shunt decoupling capacitors (C*), test points (TP*), ESD/TVS diodes, and pull-up/pull-down
      resistors connected to power/ground rails are recorded as bypassed and NOT crossed.
    - Unpopulated (DNP) series components are treated as open circuits and NOT crossed.
    """
    start_net = graph.net_by_pin.get((connector_ref, pin_number), "")
    if not start_net:
        return NetTraceResult(
            connector_ref=connector_ref,
            pin_number=pin_number,
            start_net="",
            visited_nets=(),
            device_pins=(),
            series_components=(),
            bypassed_components=(),
        )

    visited_nets: set[str] = {start_net}
    queue: deque[tuple[str, int]] = deque([(start_net, 0)])
    device_pins: set[str] = set()
    series_comps: list[str] = []
    series_seen: set[str] = set()
    bypassed_comps: set[str] = set()

    while queue:
        current_net, depth = queue.popleft()
        current_is_rail = _is_power_or_ground_net(current_net)
        for des, pnum in graph.nets.get(current_net, ()):
            if des == connector_ref and pnum == pin_number:
                continue
            comp = graph.components.get(des)
            if comp is not None and comp.dnp:
                bypassed_comps.add(f"{des}(DNP)")
                continue

            # Decoupling caps, test points, TVS/ESD/LED -> always shunt/bypass
            if _BYPASS_PREFIX_RE.match(des):
                bypassed_comps.add(des)
                continue

            # Diodes: treat TVS/ESD or rail-connected diodes as shunt
            if _DIODE_PREFIX_RE.match(des):
                desc = f"{comp.name} {comp.value} {comp.mpn}" if comp else ""
                if _ESD_KEYWORD_RE.search(desc):
                    bypassed_comps.add(des)
                    continue
                if comp and len(comp.pins) == 2:
                    other_pins = [p for p in comp.pins if p.pin_number != pnum]
                    other_net = graph.net_by_pin.get((des, other_pins[0].pin_number), "") if other_pins else ""
                    if other_net and not current_is_rail and _is_power_or_ground_net(other_net):
                        bypassed_comps.add(des)
                        continue

            # 2-pin series passive candidates (R, FB, L, F, JP)
            if _SERIES_PREFIX_RE.match(des) and comp is not None:
                connected_pins = [p for p in comp.pins if graph.net_by_pin.get((des, p.pin_number))]
                if len(connected_pins) == 2:
                    other = next((p for p in connected_pins if p.pin_number != pnum), None)
                    other_net = graph.net_by_pin.get((des, other.pin_number), "") if other else ""
                    other_is_rail = _is_power_or_ground_net(other_net) if other_net else False
                    is_resistor = bool(re.match(r"^R(?:N|_|\d)", des, re.IGNORECASE))
                    is_zero_ohm = bool(re.fullmatch(r"0(?:\.0+)?\s*(?:R|Ω|OHM)?", comp.value.strip(), re.IGNORECASE))
                    # Guard against crossing pull-up/pull-down resistors between a signal net and a power/ground rail
                    if other_net and is_resistor and not is_zero_ohm and (current_is_rail != other_is_rail):
                        bypassed_comps.add(des)
                        continue
                    if other_net and other_net not in visited_nets and depth < max_hops:
                        visited_nets.add(other_net)
                        queue.append((other_net, depth + 1))
                        if des not in series_seen:
                            series_seen.add(des)
                            series_comps.append(des)
                    elif other_net in visited_nets and des not in series_seen:
                        series_seen.add(des)
                        series_comps.append(des)
                    continue

            # Otherwise terminal active IC / device / peer connector pin
            device_pins.add(f"{des}.{pnum}")

    return NetTraceResult(
        connector_ref=connector_ref,
        pin_number=pin_number,
        start_net=start_net,
        visited_nets=tuple(sorted(visited_nets)),
        device_pins=tuple(sorted(device_pins)),
        series_components=tuple(series_comps),
        bypassed_components=tuple(sorted(bypassed_comps)),
    )


def trace_pin_for_artifact(
    graph: ParsedBoardGraph,
    connector_ref: str,
    pin_number: str,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Adapter callback returning (device_pins, series_components) for build_board_artifact."""
    traced = trace_connector_pin(graph, connector_ref, pin_number)
    return traced.device_pins, traced.series_components


def verify_board_against_pintable(
    artifact: BoardArtifactV2,
    pin_table: Path | Mapping[str, Any],
) -> None:
    """Perform 3-way conflict verification between a BoardArtifactV2 and an external pin table."""
    roles = parse_role_table(pin_table)
    for conn in artifact.connectors:
        for pin in conn.pins:
            override = roles["by_pin"].get(f"{conn.connector_ref}.{pin.cavity_id}")
            if not override:
                continue
            loc = f"{artifact.board_id}.{conn.connector_ref}.{pin.cavity_id}"
            exp_net = override.get("expected_net") or override.get("net")
            if exp_net and exp_net != pin.net_name:
                raise ConfirmationRequiredV2(
                    "ENDPOINT_NET",
                    loc,
                    f"针表声明网络 {exp_net!r} 与板卡导出网络 {pin.net_name!r} 冲突",
                )
            exp_dev = override.get("expected_device_pin")
            if exp_dev and exp_dev not in pin.device_pins:
                raise ConfirmationRequiredV2(
                    "TOPOLOGY_CONFLICT",
                    loc,
                    f"针表预期终端引脚 {exp_dev!r}，但板内链路追踪结果为 {list(pin.device_pins)}（串联件 {list(pin.series_components)}）",
                )


def board_artifact_from_dict(data: dict[str, Any], source: str = "cas") -> BoardArtifactV2:
    """Reconstruct an immutable BoardArtifactV2 from canonical dict representation."""
    connectors: list[BoardConnectorV2] = []
    for c_raw in data.get("connectors", ()):
        pins: list[BoardPinV2] = []
        for p_raw in c_raw.get("pins", ()):
            e_raw = p_raw["electrical"]
            elec = ElectricalAttr(
                bus_group=e_raw["bus_group"],
                protocol=e_raw["protocol"],
                role=e_raw["role"],
                voltage_nom_mv=e_raw.get("voltage_nom_mv"),
                voltage_min_mv=e_raw.get("voltage_min_mv"),
                voltage_max_mv=e_raw.get("voltage_max_mv"),
                max_tolerant_mv=e_raw.get("max_tolerant_mv"),
                current_ma=e_raw.get("current_ma"),
                isolation_domain=e_raw.get("isolation_domain", "ISO0"),
                diff_pair_id=e_raw.get("diff_pair_id"),
                active_low=e_raw.get("active_low"),
                pull_type=e_raw.get("pull_type"),
                pinmux_group=e_raw.get("pinmux_group"),
                signal_name=e_raw.get("signal_name", ""),
                direction=e_raw.get("direction", ""),
            )
            pins.append(
                BoardPinV2(
                    board_id=p_raw["board_id"],
                    connector_ref=p_raw["connector_ref"],
                    cavity_id=p_raw["cavity_id"],
                    pad_id=p_raw["pad_id"],
                    net_name=p_raw["net_name"],
                    electrical=elec,
                    device_pins=tuple(p_raw.get("device_pins", ())),
                    pin_names=tuple(p_raw.get("pin_names", ())),
                    series_components=tuple(p_raw.get("series_components", ())),
                    x_um=p_raw.get("x_um"),
                    y_um=p_raw.get("y_um"),
                    sources=tuple((str(k), str(v)) for k, v in p_raw.get("sources", ())),
                )
            )
        connectors.append(
            BoardConnectorV2(
                board_id=c_raw["board_id"],
                connector_ref=c_raw["connector_ref"],
                part_number=c_raw["part_number"],
                footprint_name=c_raw.get("footprint_name", ""),
                pins=tuple(pins),
                layer=c_raw.get("layer", "top"),
                rotation_deg=c_raw.get("rotation_deg", 0),
                x_um=c_raw.get("x_um", 0),
                y_um=c_raw.get("y_um", 0),
                geometry_verified=bool(c_raw.get("geometry_verified", False)),
                evidence_tier=c_raw.get("evidence_tier", "eda_verified"),
                source=c_raw.get("source", ""),
            )
        )

    nets = tuple((str(net), tuple(str(m) for m in members)) for net, members in data.get("nets", ()))
    digests = tuple((str(k), str(v)) for k, v in data.get("digests", ()))
    identity = tuple((str(k), str(v)) for k, v in data.get("project_identity", ()))
    return BoardArtifactV2(
        artifact_id=data["artifact_id"],
        board_id=data["board_id"],
        family=data["family"],
        revision=data["revision"],
        role=data["role"],
        source_adapter=data["source_adapter"],
        evidence_tier=data["evidence_tier"],
        connectors=tuple(connectors),
        nets=nets,
        digests=digests,
        editor_version=data.get("editor_version"),
        project_identity=identity,
    )


class ArtifactCacheStore:
    """Content-addressed incremental cache for BoardArtifactV2 sealed by local trust anchors."""

    def __init__(self, cache_dir: Path, trust_root: Path) -> None:
        self.cache_dir = Path(cache_dir)
        self.trust_root = Path(trust_root)
        self.artifacts_dir = self.cache_dir / "artifacts"
        self.index_path = self.cache_dir / "index.json"
        self.trust_artifacts_dir = self.trust_root / "artifacts"

    def _load_index(self) -> dict[str, str]:
        if not self.index_path.is_file():
            return {}
        data = strict_json_object(self.index_path.read_bytes(), str(self.index_path))
        return {str(k): str(v) for k, v in data.items()}

    def _save_index(self, index: dict[str, str]) -> None:
        atomic_write_json(self.index_path, dict(sorted(index.items())))

    def _artifact_path(self, artifact_id: str) -> Path:
        return self.artifacts_dir / f"{artifact_id}.json"

    def _trust_path(self, artifact_id: str) -> Path:
        return self.trust_artifacts_dir / f"{artifact_id}.sha256"

    def get(self, cache_key: str) -> BoardArtifactV2 | None:
        index = self._load_index()
        artifact_id = index.get(cache_key)
        if not artifact_id:
            return None
        art_path = self._artifact_path(artifact_id)
        trust_path = self._trust_path(artifact_id)
        if not art_path.is_file() or not trust_path.is_file():
            raise ConfirmationRequiredV2(
                "UNAPPROVED_ARTIFACT",
                str(art_path),
                f"增量缓存构件 {artifact_id} 缺少本地信任锚点或缓存文件",
            )
        raw = art_path.read_bytes()
        actual_sha = sha256_bytes(raw)
        approved = trust_path.read_bytes().decode("ascii", "replace").strip()
        require(
            actual_sha == approved,
            "UNAPPROVED_ARTIFACT",
            str(art_path),
            f"缓存构件 {artifact_id} 摘要 {actual_sha} 与本地信任锚点 {approved} 不一致",
        )
        obj = strict_json_object(raw, str(art_path))
        require(
            obj.get("artifact_id") == artifact_id,
            "UNAPPROVED_ARTIFACT",
            str(art_path),
            "缓存构件内部 artifact_id 与索引不一致",
        )
        return board_artifact_from_dict(obj, str(art_path))

    def put(self, cache_key: str, artifact: BoardArtifactV2) -> str:
        art_path = self._artifact_path(artifact.artifact_id)
        digest = atomic_write_json(art_path, artifact.to_dict(), sort_keys=True)
        trust_path = self._trust_path(artifact.artifact_id)
        atomic_write_bytes(trust_path, (digest + "\n").encode("ascii"))
        index = self._load_index()
        index[cache_key] = artifact.artifact_id
        self._save_index(index)
        return digest


def parse_harness_topology(data: dict[str, Any], source: str) -> HarnessTopologyV2:
    """Parse either `harness-inventory/2` or legacy `harness-inventory/1` into HarnessTopologyV2."""
    schema = data.get("schema")
    if schema == "harness-inventory/1":
        hid = str(data.get("harness_id") or "")
        housing = str(data.get("housing") or "")
        a_board = str(data.get("a_board") or "mainA")
        wires = data.get("wires")
        require(bool(hid) and bool(housing) and isinstance(wires, list) and bool(wires),
                "INVENTORY_SCHEMA", source, "V1 库存线束字段不完整")
        ends = (
            HarnessEndV2(end_id="A", housing_part=housing, board_slot=a_board, connector_ref="J1", circuits=len(wires)),
            HarnessEndV2(end_id="B", housing_part=housing, board_slot="target", connector_ref="J1", circuits=len(wires)),
        )
        conductors = tuple(
            ConductorV2(
                conductor_id=str(w["wire_id"]),
                terminals=(
                    TerminalRef(end_id="A", cavity_id=str(w["a_cavity"]), connector_ref="J1"),
                    TerminalRef(end_id="B", cavity_id=str(w["b_cavity"]), connector_ref="J1"),
                ),
            )
            for w in wires
        )
        return HarnessTopologyV2(
            harness_id=hid,
            ends=ends,
            conductors=conductors,
            source=str(data.get("source") or source),
            continuity_tier="unmeasured",
        )

    require(schema == SCHEMA_HARNESS_INVENTORY_V2, "INVENTORY_SCHEMA", f"{source}#schema", f"不支持的线束格式 {schema!r}")
    hid = str(data.get("harness_id") or "")
    ends_raw = data.get("ends")
    conds_raw = data.get("conductors")
    require(bool(hid) and isinstance(ends_raw, list) and isinstance(conds_raw, list),
            "INVENTORY_SCHEMA", source, "V2 库存线束需要 harness_id、ends 与 conductors")
    ends = tuple(
        HarnessEndV2(
            end_id=str(e["end_id"]),
            housing_part=str(e["housing_part"]),
            keying_code=str(e.get("keying_code", "")),
            board_slot=str(e.get("board_slot", "")),
            connector_ref=str(e.get("connector_ref", "J1")),
            circuits=e.get("circuits", 0),
            notes=str(e.get("notes", "")),
        )
        for e in ends_raw
    )
    conductors = tuple(
        ConductorV2(
            conductor_id=str(c["conductor_id"]),
            terminals=tuple(
                TerminalRef(
                    end_id=str(t["end_id"]),
                    cavity_id=str(t["cavity_id"]),
                    connector_ref=str(t.get("connector_ref", "")),
                    crimp_part=str(t.get("crimp_part", "")),
                    parked=bool(t.get("parked", False)),
                )
                for t in c["terminals"]
            ),
            awg=c.get("awg", 22),
            rated_current_ma=c.get("rated_current_ma", 3000),
            length_mm=c.get("length_mm", 200),
            twisted_pair_group=c.get("twisted_pair_group"),
            shield_of=c.get("shield_of"),
            repin_cost_weight=c.get("repin_cost_weight", 100),
            wire_color=str(c.get("wire_color", "")),
            signal_hint=str(c.get("signal_hint", "")),
        )
        for c in conds_raw
    )
    return HarnessTopologyV2(
        harness_id=hid,
        ends=ends,
        conductors=conductors,
        source=str(data.get("source") or source),
        continuity_tier=str(data.get("continuity_tier", "unmeasured")),
        stock_qty=data.get("stock_qty"),
        unit_cost_cents=data.get("unit_cost_cents"),
    )


def _conductor_declared_links(harness: HarnessTopologyV2) -> dict[frozenset[tuple[str, str]], str]:
    """Map every unordered pair of active terminals on the same conductor to its conductor_id."""
    links: dict[frozenset[tuple[str, str]], str] = {}
    for cond in harness.conductors:
        active = [(t.end_id, t.cavity_id) for t in cond.terminals if not t.parked]
        for i in range(len(active)):
            for j in range(i + 1, len(active)):
                links[frozenset((active[i], active[j]))] = cond.conductor_id
    return links


def import_continuity_receipt(
    workspace: WorkspaceEvidenceV2,
    receipt: Mapping[str, Any] | Path,
    *,
    source: str = "continuity_receipt",
) -> WorkspaceEvidenceV2:
    """Validate and apply a bench continuity receipt, upgrading continuity_tier honestly."""
    if isinstance(receipt, Path):
        source = str(receipt)
        data = strict_json_object(receipt.read_bytes(), source)
    else:
        data = dict(receipt)

    require(
        data.get("schema") == SCHEMA_CONTINUITY_RECEIPT,
        "RECEIPT_SCHEMA",
        f"{source}#schema",
        f"需要 {SCHEMA_CONTINUITY_RECEIPT}",
    )
    harness_id = str(data.get("harness_id") or "")
    inv_map = workspace.inventory_map()
    require(harness_id in inv_map, "UNKNOWN_INVENTORY", f"{source}#harness_id", f"工作区不存在线束 {harness_id!r}")
    harness = inv_map[harness_id]

    measurement_id = str(data.get("measurement_id") or "")
    measured_at = str(data.get("measured_at") or "")
    operator = str(data.get("operator") or "")
    instrument = str(data.get("instrument") or "")
    max_res = data.get("max_resistance_mohm", 2000)
    require(bool(measurement_id) and bool(measured_at) and bool(operator) and bool(instrument),
            "RECEIPT_SCHEMA", source, "缺少 measurement_id / measured_at / operator / instrument")
    require(is_exact_int(max_res) and max_res >= 0, "RECEIPT_SCHEMA", f"{source}#max_resistance_mohm", "最大阻值需为非负整数 mOhm")

    raw_pairs = data.get("pairs")
    require(isinstance(raw_pairs, list) and bool(raw_pairs), "RECEIPT_SCHEMA", f"{source}#pairs", "需要非空 pairs 实测列表")

    declared_links = _conductor_declared_links(harness)
    measured_pairs: list[tuple[str, str, str, str, int | None]] = []
    verified_links: set[frozenset[tuple[str, str]]] = set()
    open_faults: list[str] = []
    short_faults: list[str] = []

    for idx, entry in enumerate(raw_pairs):
        loc = f"{source}#pairs[{idx}]"
        require(isinstance(entry, dict), "RECEIPT_SCHEMA", loc, "实测项需为对象")
        end_a = str(entry.get("end_a") or "")
        cav_a = str(entry.get("cavity_a") or "")
        end_b = str(entry.get("end_b") or "")
        cav_b = str(entry.get("cavity_b") or "")
        passed_raw = entry.get("passed")
        res_mohm = entry.get("resistance_mohm")
        require(bool(end_a) and bool(cav_a) and bool(end_b) and bool(cav_b) and isinstance(passed_raw, bool),
                "RECEIPT_SCHEMA", loc, "缺少端别/孔号或布尔 passed 判定")
        if res_mohm is not None:
            require(is_exact_int(res_mohm) and res_mohm >= 0, "RECEIPT_SCHEMA", f"{loc}.resistance_mohm", "阻值需为非负整数 mOhm")

        link_key = frozenset(((end_a, cav_a), (end_b, cav_b)))
        label = f"{end_a}.{cav_a}↔{end_b}.{cav_b}"
        is_declared = link_key in declared_links
        if is_declared:
            if not passed_raw:
                open_faults.append(f"{label}（实测断路）")
            elif res_mohm is not None and res_mohm > max_res:
                open_faults.append(f"{label}（接触电阻 {res_mohm} mΩ > 阈值 {max_res} mΩ）")
            else:
                verified_links.add(link_key)
        else:
            if passed_raw:
                short_faults.append(f"{label}（未声明短路导通）")
        measured_pairs.append((end_a, cav_a, end_b, cav_b, res_mohm))

    all_passed = not open_faults and not short_faults
    if not all_passed:
        new_tier = "failed"
    elif declared_links and verified_links == set(declared_links):
        new_tier = "measured"
    elif verified_links:
        new_tier = "partial"
    else:
        new_tier = harness.continuity_tier

    measurement = ContinuityMeasurement(
        measurement_id=measurement_id,
        harness_id=harness_id,
        measured_at=measured_at,
        operator=operator,
        instrument=instrument,
        pairs=tuple(measured_pairs),
        all_passed=all_passed,
        open_faults=tuple(open_faults),
        short_faults=tuple(short_faults),
        source=source,
    )
    updated_inventory = tuple(
        HarnessTopologyV2(
            harness_id=h.harness_id,
            ends=h.ends,
            conductors=h.conductors,
            source=h.source,
            continuity_tier=new_tier if h.harness_id == harness_id else h.continuity_tier,
            stock_qty=h.stock_qty,
            unit_cost_cents=h.unit_cost_cents,
        )
        for h in workspace.inventory
    )
    return WorkspaceEvidenceV2(
        snapshot_id=workspace.snapshot_id,
        source=workspace.source,
        boards=workspace.boards,
        connectors=workspace.connectors,
        inventory=updated_inventory,
        protected_signals=workspace.protected_signals,
        scope=workspace.scope,
        continuity_measurements=(*workspace.continuity_measurements, measurement),
        evidence_tier=workspace.evidence_tier,
        trust_verified=workspace.trust_verified,
    )


def workspace_continuity_status(workspace: WorkspaceEvidenceV2, harness_id: str | None = None) -> str:
    """Return aggregate continuity tier: 'failed' | 'measured' | 'partial' | 'unmeasured'."""
    targets = [workspace.get_harness(harness_id)] if harness_id else list(workspace.inventory)
    if not targets:
        return "unmeasured"
    tiers = {h.continuity_tier for h in targets}
    if "failed" in tiers:
        return "failed"
    if tiers == {"measured"} or tiers == {"lab_measured"}:
        return "measured"
    if tiers & {"measured", "lab_measured", "partial"}:
        return "partial"
    return "unmeasured"


def _collect_board_rel_files(root: Path, entry: dict[str, Any]) -> list[str]:
    paths: list[str] = []
    for key in ("source", "netlist", "bom", "role_table"):
        val = entry.get(key)
        if not val:
            continue
        p = root / val
        if p.is_dir():
            for child in sorted(p.rglob("*")):
                if child.is_file():
                    paths.append(child.relative_to(root).as_posix())
        else:
            paths.append(Path(val).as_posix())
    return sorted(set(paths))


def load_workspace_manifest(
    manifest_path: Path,
    *,
    cache_dir: Path | None = None,
    trust_root: Path | None = None,
    base_catalog: ConnectorCatalog | None = None,
) -> WorkspaceLoadResult:
    """Load a `harness-workspace/2` manifest with incremental per-board CAS caching."""
    mpath = Path(manifest_path).resolve()
    ws_root = mpath.parent
    manifest = strict_json_object(mpath.read_bytes(), str(mpath))
    require(
        manifest.get("schema") == SCHEMA_WORKSPACE_V2,
        "WORKSPACE_SCHEMA",
        f"{mpath}#schema",
        f"需要 {SCHEMA_WORKSPACE_V2}",
    )

    catalog = base_catalog or ConnectorCatalog.builtin()
    for rel_cat in manifest.get("catalogs", ()):
        catalog = catalog.merge_json_file(ws_root / rel_cat)
    catalog_digest = catalog.digest()

    cache = (
        ArtifactCacheStore(
            cache_dir=Path(cache_dir),
            trust_root=Path(trust_root) if trust_root is not None else Path(cache_dir) / ".trust",
        )
        if cache_dir is not None
        else None
    )

    boards_raw = manifest.get("boards")
    require(isinstance(boards_raw, list) and bool(boards_raw), "WORKSPACE_SCHEMA", f"{mpath}#boards", "需要非空 boards 数组")

    artifacts: list[BoardArtifactV2] = []
    cache_hits: list[str] = []
    cache_misses: list[str] = []
    artifact_ids: dict[str, str] = {}

    for idx, bentry in enumerate(boards_raw):
        loc = f"{mpath}#boards[{idx}]"
        require(isinstance(bentry, dict), "WORKSPACE_SCHEMA", loc, "板卡条目需为对象")
        board_id = str(bentry.get("board_id") or "")
        adapter_name = str(bentry.get("adapter") or "")
        source_rel = str(bentry.get("source") or "")
        require(bool(board_id) and bool(adapter_name) and bool(source_rel),
                "WORKSPACE_SCHEMA", loc, "缺少 board_id / adapter / source")

        rel_files = _collect_board_rel_files(ws_root, bentry)
        store = ReadOnceStore.load(ws_root, rel_files)
        selected = set(bentry["selected_connectors"]) if bentry.get("selected_connectors") else None
        cache_key = manifest_id(
            {
                "board_id": board_id,
                "family": bentry.get("family", board_id),
                "revision": bentry.get("revision", "rev1"),
                "role": bentry.get("role", "daughter"),
                "adapter": adapter_name,
                "adapter_version": _ADAPTER_CACHE_VERSION,
                "catalog_digest": catalog_digest,
                "selected_connectors": sorted(selected) if selected is not None else None,
                "pcb_name": bentry.get("pcb_name"),
                "pcb_uuid": bentry.get("pcb_uuid"),
                "files": store.file_entries(),
            }
        )

        cached = cache.get(cache_key) if cache is not None else None
        if cached is not None:
            artifact = cached
            cache_hits.append(board_id)
        else:
            adapter = get_adapter(adapter_name)
            options: dict[str, Any] = {}
            if bentry.get("netlist"):
                options["netlist_path"] = ws_root / bentry["netlist"]
            if bentry.get("bom"):
                options["bom_path"] = ws_root / bentry["bom"]
            if bentry.get("pcb_name"):
                options["pcb_name"] = bentry["pcb_name"]
            if bentry.get("pcb_uuid"):
                options["pcb_uuid"] = bentry["pcb_uuid"]
            role_path = ws_root / bentry["role_table"] if bentry.get("role_table") else None
            artifact = adapter.load_board(
                ws_root / source_rel,
                board_id=board_id,
                catalog=catalog,
                role_table=role_path,
                family=str(bentry.get("family") or board_id),
                revision=str(bentry.get("revision") or "rev1"),
                role=str(bentry.get("role") or "daughter"),
                selected_connectors=selected,
                trace_fn=trace_pin_for_artifact,
                **options,
            )
            if cache is not None:
                cache.put(cache_key, artifact)
            cache_misses.append(board_id)

        artifacts.append(artifact)
        artifact_ids[board_id] = artifact.artifact_id

    harnesses: list[HarnessTopologyV2] = []
    for rel_h in manifest.get("harnesses", ()):
        hpath = ws_root / rel_h
        hdata = strict_json_object(hpath.read_bytes(), str(hpath))
        harnesses.append(parse_harness_topology(hdata, str(hpath)))

    # Collect referenced connector specs from catalog
    referenced_parts: set[str] = set()
    for art in artifacts:
        for conn in art.connectors:
            referenced_parts.add(conn.part_number)
    for harness in harnesses:
        for end in harness.ends:
            referenced_parts.add(end.housing_part)
    conn_specs = tuple(
        spec
        for part in sorted(referenced_parts)
        if (spec := catalog.lookup(part)) is not None
    )

    protected = frozenset(str(s) for s in manifest.get("protected_signals", ("PWR", "GND")))
    scope = str(manifest.get("scope") or "design_connectivity")
    tiers = {art.evidence_tier for art in artifacts}
    overall_tier = "table_only" if tiers == {"table_only"} else ("mixed" if len(tiers) > 1 else next(iter(tiers)))

    snapshot_id = manifest_id(
        {
            "schema": SCHEMA_WORKSPACE_V2,
            "boards": {b: artifact_ids[b] for b in sorted(artifact_ids)},
            "catalog_digest": catalog_digest,
            "harnesses": [h.to_dict() for h in harnesses],
            "protected_signals": sorted(protected),
            "scope": scope,
        }
    )

    workspace = WorkspaceEvidenceV2(
        snapshot_id=snapshot_id,
        source=SCHEMA_WORKSPACE_V2,
        boards=tuple(artifacts),
        connectors=conn_specs,
        inventory=tuple(harnesses),
        protected_signals=protected,
        scope=scope,
        continuity_measurements=(),
        evidence_tier=overall_tier,
        trust_verified=True,
    )

    for rel_receipt in manifest.get("continuity_receipts", ()):
        workspace = import_continuity_receipt(workspace, ws_root / rel_receipt)

    return WorkspaceLoadResult(
        workspace=workspace,
        cache_hits=tuple(cache_hits),
        cache_misses=tuple(cache_misses),
        artifact_ids=artifact_ids,
    )
