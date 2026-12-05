"""Independent certifying verifier for harness_v2 (zero shared solver logic).

Uses a self-contained Union-Find circuit connectivity simulator, independent S0..S3
safety redline auditor, O(|E|) dual-potential complementary slackness verifier, and
independent Hall-witness checker to eliminate false PASS and false UNSAT results.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ..contracts import (
    SCHEMA_CANDIDATE_WIRING_V2,
    BoardConnectorV2,
    BoardPinV2,
    CandidateWiringV2,
    CavitySpec,
    CompatibilityFinding,
    ConductorV2,
    ConnectorSpec,
    DualCertificate,
    HallWitness,
    HarnessEndV2,
    HarnessTopologyV2,
    HazardAssessment,
    MoveOperation,
    RecheckProofV2,
    SolveResultV2,
    TargetSpec,
    TerminalRef,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from ..io_utils import (
    ConfirmationRequiredV2,
    json_bytes,
    sha256_bytes,
    strict_json_object,
    write_new_bytes,
)


class RecheckErrorV2(RuntimeError):
    """Raised when candidate wiring, solver verdict, or certificate fails independent verification."""


class _UnionFind:
    """Self-contained disjoint-set structure for physical netlist merging."""

    def __init__(self) -> None:
        self._parent: dict[Any, Any] = {}

    def add(self, item: Any) -> None:
        if item not in self._parent:
            self._parent[item] = item

    def find(self, item: Any) -> Any:
        self.add(item)
        root = item
        while self._parent[root] != root:
            root = self._parent[root]
        cur = item
        while self._parent[cur] != root:
            nxt = self._parent[cur]
            self._parent[cur] = root
            cur = nxt
        return root

    def union(self, a: Any, b: Any) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self._parent[rb] = ra

    def components(self) -> dict[Any, list[Any]]:
        groups: dict[Any, list[Any]] = defaultdict(list)
        for item in self._parent:
            groups[self.find(item)].append(item)
        return groups


def write_candidate_v2(path: Path, candidate: CandidateWiringV2) -> str:
    """Write a CandidateWiringV2 JSON file exclusively with fsync and return its SHA-256 digest."""
    payload = json_bytes(candidate.to_dict())
    return write_new_bytes(path, payload)


def _parse_candidate_dict(data: dict[str, Any], source: str) -> CandidateWiringV2:
    if data.get("schema") != SCHEMA_CANDIDATE_WIRING_V2:
        raise RecheckErrorV2(f"{source}: 候选线序 schema 不符: {data.get('schema')!r}")
    topo_raw = data.get("topology")
    if not isinstance(topo_raw, dict):
        raise RecheckErrorV2(f"{source}: 缺少 topology 对象")

    try:
        ends = tuple(
            HarnessEndV2(
                end_id=e["end_id"],
                housing_part=e["housing_part"],
                keying_code=e.get("keying_code", ""),
                board_slot=e.get("board_slot", ""),
                connector_ref=e.get("connector_ref", "J1"),
                circuits=e.get("circuits", 0),
                notes=e.get("notes", ""),
            )
            for e in topo_raw["ends"]
        )
        conductors = tuple(
            ConductorV2(
                conductor_id=c["conductor_id"],
                terminals=tuple(
                    TerminalRef(
                        end_id=t["end_id"],
                        cavity_id=t["cavity_id"],
                        connector_ref=t.get("connector_ref", ""),
                        crimp_part=t.get("crimp_part", ""),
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
                wire_color=c.get("wire_color", ""),
                signal_hint=c.get("signal_hint", ""),
            )
            for c in topo_raw["conductors"]
        )
        topo = HarnessTopologyV2(
            harness_id=topo_raw["harness_id"],
            ends=ends,
            conductors=conductors,
            source=topo_raw.get("source", ""),
            continuity_tier=topo_raw.get("continuity_tier", "unmeasured"),
            stock_qty=topo_raw.get("stock_qty"),
            unit_cost_cents=topo_raw.get("unit_cost_cents"),
        )
        moves = tuple(
            MoveOperation(
                conductor_id=m["conductor_id"],
                end_id=m["end_id"],
                action=m["action"],
                from_cavity=m.get("from_cavity"),
                to_cavity=m.get("to_cavity"),
                cost=m.get("cost", 0),
                step_order=m.get("step_order", 0),
                note=m.get("note", ""),
            )
            for m in data.get("moves", ())
        )
        return CandidateWiringV2(
            snapshot_id=data["snapshot_id"],
            harness_id=data["harness_id"],
            topology=topo,
            moves=moves,
            source_order_id=data.get("source_order_id", ""),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise RecheckErrorV2(f"{source}: 候选线序字段非法 ({exc})") from exc


def _load_candidate(
    candidate_path_or_obj: Path | str | CandidateWiringV2 | None,
    *,
    written_digest: str | None,
) -> tuple[CandidateWiringV2 | None, str | None, int | None]:
    if candidate_path_or_obj is None:
        return None, None, None
    if isinstance(candidate_path_or_obj, CandidateWiringV2):
        raw = json_bytes(candidate_path_or_obj.to_dict())
        digest = sha256_bytes(raw)
        if written_digest is not None and digest != written_digest:
            raise RecheckErrorV2("候选线序对象摘要与预期 written_digest 不符")
        return candidate_path_or_obj, digest, len(raw)

    path = Path(candidate_path_or_obj)
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise RecheckErrorV2(f"{path}: 无法重读候选线序文件 ({exc})") from exc
    digest = sha256_bytes(raw)
    if written_digest is not None and digest != written_digest:
        raise RecheckErrorV2(f"{path}: 候选线序文件字节在写出后被篡改")
    try:
        parsed = strict_json_object(raw, str(path))
    except ConfirmationRequiredV2 as exc:
        raise RecheckErrorV2(f"{path}: 候选线序 JSON 解析失败 ({exc})") from exc
    return _parse_candidate_dict(parsed, str(path)), digest, len(raw)


# --- Independent Electrical & Mechanical Audit (zero code shared with engine.py / electrical.py) ---

_RC_SEV_ORDER = {"SAFE": 0, "S3": 1, "S2": 2, "S1": 3, "S0": 4}
_RC_DIFF_PROTOS = frozenset({"CAN", "RS485", "USB", "LVDS", "ETHERNET"})
_RC_DIFF_P = frozenset({"diff_p", "can_h", "canh", "d_p", "dp", "rs485_a", "a", "tx_p", "rx_p", "lvds_p"})
_RC_DIFF_N = frozenset({"diff_n", "can_l", "canl", "d_n", "dn", "rs485_b", "b", "tx_n", "rx_n", "lvds_n"})
_RC_PP_ROLES = frozenset({"tx", "out", "rts", "dtr", "mosi_out", "miso_out", "sclk_out", "cs_out", "pwm_out", "bidir_pp"})
_RC_SPI_BASE = frozenset({"mosi", "miso", "sclk", "cs"})
_RC_UART_PAIRS = frozenset({frozenset(("tx", "rx")), frozenset(("rts", "cts")), frozenset(("dtr", "dsr"))})
_RC_SHIELD = frozenset({"shield", "chassis_shield", "drain", "frame_gnd"})


def _rc_is_nc(pin: BoardPinV2) -> bool:
    return pin.electrical.protocol.strip().upper() == "NC" or pin.electrical.role.strip().lower() == "nc"


def _rc_is_pp_driver(pin: BoardPinV2) -> bool:
    proto = pin.electrical.protocol.strip().upper()
    if proto in ("PWR", "GND", "SHIELD", "NC", "I2C") or proto in _RC_DIFF_PROTOS:
        return False
    role = pin.electrical.role.strip().lower()
    direction = pin.electrical.direction.strip().lower()
    pull = (pin.electrical.pull_type or "").strip().lower()
    if pull == "open_drain" or role == "bidir_od":
        return False
    if role in _RC_PP_ROLES:
        return True
    if role in _RC_SPI_BASE and direction == "out":
        return True
    return direction == "out" and role not in ("rx", "in", "cts", "dsr", "mosi_in", "miso_in", "sclk_in", "cs_in", "pwm_in", "adc_in")


def _rc_is_driver(pin: BoardPinV2) -> bool:
    proto = pin.electrical.protocol.strip().upper()
    role = pin.electrical.role.strip().lower()
    if proto == "PWR":
        return role in ("source", "bidir_pwr")
    if proto in ("GND", "SHIELD", "NC"):
        return False
    if proto == "I2C" or proto in _RC_DIFF_PROTOS:
        return True
    return _rc_is_pp_driver(pin) or role in ("bidir_od", "bidir_pp") or pin.electrical.direction.strip().lower() in ("out", "bidir")


def _rc_audit_merged_net(
    pins: Sequence[BoardPinV2],
    conds: Sequence[ConductorV2],
    *,
    board_id: str | None = None,
) -> list[CompatibilityFinding]:
    """Independently audit one Union-Find merged electrical component for S0..S2 violations."""
    if not pins:
        return []
    cavs = tuple(dict.fromkeys(p.cavity_id for p in pins))
    cids = tuple(dict.fromkeys(c.conductor_id for c in conds))
    nets = tuple(dict.fromkeys(p.net_name for p in pins))
    active = [p for p in pins if not _rc_is_nc(p)]
    ncs = [p for p in pins if _rc_is_nc(p)]
    if not active:
        return []
    out: list[CompatibilityFinding] = []
    if ncs:
        out.append(CompatibilityFinding("S2", "ACTIVE_TO_NC_MISMATCH", f"复核检出有源引脚误接 NC: {list(nets)}",
                                        board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))
        return out
    if len(active) < 2:
        return []

    # S0 checks
    if len({p.electrical.isolation_domain for p in active}) > 1:
        out.append(CompatibilityFinding("S0", "ISOLATION_DOMAIN_SHORT", "复核检出跨隔离域短接",
                                        board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))
    protos = {p.electrical.protocol.strip().upper() for p in active}
    if "PWR" in protos and "GND" in protos:
        out.append(CompatibilityFinding("S0", "PWR_GND_SHORT", f"复核检出电源-地短路: {list(nets)}",
                                        board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))
    if "PWR" in protos and "SHIELD" in protos:
        out.append(CompatibilityFinding("S0", "PWR_SHIELD_SHORT", "复核检出电源-屏蔽短路",
                                        board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))
    if "PWR" in protos and any(p.electrical.protocol.strip().upper() not in ("PWR", "GND", "SHIELD") for p in active):
        out.append(CompatibilityFinding("S0", "POWER_TO_SIGNAL_SHORT", f"复核检出电源短接信号脚: {list(nets)}",
                                        board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))
    noms = [p.electrical.voltage_nom_mv for p in active if p.electrical.voltage_nom_mv is not None]
    if any(v < 0 for v in noms) and any(v > 0 for v in noms):
        out.append(CompatibilityFinding("S0", "REVERSE_POLARITY", "复核检出正负电压反极性直连",
                                        board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))
    sources = [p for p in active if p.electrical.protocol.strip().upper() == "PWR" and p.electrical.role.strip().lower() == "source"]
    if len({(p.board_id, p.net_name) for p in sources}) > 1:
        out.append(CompatibilityFinding("S0", "POWER_SOURCE_CONTENTION", "复核检出多供电端直连对抗",
                                        board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))

    drv_max = [
        (p.electrical.voltage_max_mv if p.electrical.voltage_max_mv is not None else p.electrical.voltage_nom_mv)
        for p in active if _rc_is_driver(p)
    ]
    drv_max_clean = [v for v in drv_max if v is not None]
    tols = [p.electrical.max_tolerant_mv for p in active if p.electrical.max_tolerant_mv is not None and p.electrical.protocol.strip().upper() != "GND"]
    if drv_max_clean and tols and max(drv_max_clean) > min(tols):
        out.append(CompatibilityFinding("S0", "OVERVOLTAGE_INJECTION",
                                        f"复核检出超耐压注入: {max(drv_max_clean)} mV > {min(tols)} mV",
                                        board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))

    if protos == {"PWR"}:
        mins = [p.electrical.voltage_min_mv if p.electrical.voltage_min_mv is not None else p.electrical.voltage_nom_mv for p in active]
        maxs = [p.electrical.voltage_max_mv if p.electrical.voltage_max_mv is not None else p.electrical.voltage_nom_mv for p in active]
        mins_c = [v for v in mins if v is not None]
        maxs_c = [v for v in maxs if v is not None]
        if mins_c and maxs_c and max(mins_c) > min(maxs_c):
            out.append(CompatibilityFinding("S0", "VOLTAGE_DOMAIN_MISMATCH", "复核检出电源电压域错配",
                                            board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))
        else:
            for sp in [p for p in active if p.electrical.role.strip().lower() in ("source", "bidir_pwr")]:
                smin = sp.electrical.voltage_min_mv if sp.electrical.voltage_min_mv is not None else sp.electrical.voltage_nom_mv
                smax = sp.electrical.voltage_max_mv if sp.electrical.voltage_max_mv is not None else sp.electrical.voltage_nom_mv
                for kp in [p for p in active if p.electrical.role.strip().lower() == "sink"]:
                    kmin = kp.electrical.voltage_min_mv if kp.electrical.voltage_min_mv is not None else kp.electrical.voltage_nom_mv
                    kmax = kp.electrical.voltage_max_mv if kp.electrical.voltage_max_mv is not None else kp.electrical.voltage_nom_mv
                    if (smin is not None and kmin is not None and smin < kmin) or (smax is not None and kmax is not None and smax > kmax):
                        out.append(CompatibilityFinding("S0", "VOLTAGE_DOMAIN_MISMATCH", "复核检出供电范围超出受电窗口",
                                                        board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))
                        break

    # S1 checks
    pp = [p for p in active if _rc_is_pp_driver(p)]
    if ("GND" in protos or "SHIELD" in protos) and pp:
        out.append(CompatibilityFinding("S1", "OUTPUT_TO_GND_SHORT", "复核检出推挽输出接地",
                                        board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))
    if len({(p.board_id, p.net_name) for p in pp}) > 1:
        out.append(CompatibilityFinding("S1", "PUSH_PULL_CONTENTION", "复核检出推挽输出互顶",
                                        board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))
    if len(protos) == 1 and not (protos & {"PWR", "GND", "SHIELD"}):
        dn = [p.electrical.voltage_nom_mv for p in active if _rc_is_driver(p) and p.electrical.voltage_nom_mv is not None]
        rn = [p.electrical.voltage_nom_mv for p in active if not _rc_is_driver(p) and p.electrical.voltage_nom_mv is not None]
        if dn and rn and max(dn) < min(rn):
            out.append(CompatibilityFinding("S1", "LOGIC_LEVEL_MISMATCH", "复核检出逻辑驱动电平不足",
                                            board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))

    # S2 protocol checks
    if len(protos) > 1:
        pms = [p.electrical.pinmux_group for p in active]
        if not (all(pm is not None for pm in pms) and len(set(pms)) == 1):
            out.append(CompatibilityFinding("S2", "PROTOCOL_MISMATCH", f"复核检出协议错配: {sorted(protos)}",
                                            board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))
        return out

    proto = next(iter(protos))
    if proto not in ("PWR", "GND", "SHIELD"):
        groups = {p.electrical.bus_group for p in active}
        pms = [p.electrical.pinmux_group for p in active]
        if len(groups) > 1 and not (all(pm is not None for pm in pms) and len(set(pms)) == 1):
            out.append(CompatibilityFinding("S2", "BUS_GROUP_MISMATCH", f"复核检出总线分组错位: {sorted(groups)}",
                                            board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))

    roles = [p.electrical.role.strip().lower() for p in active]
    if proto == "PWR":
        if not any(r in ("source", "bidir_pwr", "pass_through") for r in roles) and roles.count("sink") >= 2:
            out.append(CompatibilityFinding("S2", "POWER_NO_SOURCE", "复核检出电源缺少供电端",
                                            board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))
    elif proto == "GND":
        if any(r != "gnd" for r in roles):
            out.append(CompatibilityFinding("S2", "PROTOCOL_ROLE_MISMATCH", f"复核检出 GND 角色不符: {roles}",
                                            board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))
    elif proto == "SHIELD":
        if any(r not in _RC_SHIELD for r in roles):
            out.append(CompatibilityFinding("S2", "PROTOCOL_ROLE_MISMATCH", f"复核检出 SHIELD 角色不符: {roles}",
                                            board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))
    elif proto == "UART":
        if frozenset(roles) not in _RC_UART_PAIRS:
            out.append(CompatibilityFinding("S2", "PROTOCOL_ROLE_MISMATCH", f"复核检出 UART 角色不互补: {roles}",
                                            board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))
    elif proto == "SPI":
        parsed: list[tuple[str, str]] = []
        for p in active:
            r, d = p.electrical.role.strip().lower(), p.electrical.direction.strip().lower()
            fn = r
            for base in _RC_SPI_BASE:
                if r == base:
                    fn = base
                    break
                if r in (f"{base}_out", f"{base}_master"):
                    fn, d = base, "out"
                    break
                if r in (f"{base}_in", f"{base}_slave"):
                    fn, d = base, "in"
                    break
            parsed.append((fn, d))
        funcs = {fn for fn, _ in parsed}
        dirs = [d for _, d in parsed]
        if len(funcs) != 1 or not funcs.issubset(_RC_SPI_BASE) or (all(d in ("out", "in") for d in dirs) and ("out" not in dirs or "in" not in dirs)):
            out.append(CompatibilityFinding("S2", "PROTOCOL_ROLE_MISMATCH", f"复核检出 SPI 错配: {parsed}",
                                            board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))
    elif proto == "I2C":
        if len(set(roles)) != 1 or any(r not in ("sda", "scl", "bidir_od") for r in roles):
            out.append(CompatibilityFinding("S2", "PROTOCOL_ROLE_MISMATCH", f"复核检出 I2C 错配: {roles}",
                                            board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))
    elif proto in _RC_DIFF_PROTOS:
        normed = ["diff_p" if r in _RC_DIFF_P else ("diff_n" if r in _RC_DIFF_N else r) for r in roles]
        if set(normed) == {"diff_p", "diff_n"}:
            out.append(CompatibilityFinding("S2", "DIFF_POLARITY_REVERSED", f"复核检出差分极性反接: {roles}",
                                            board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))
        elif len(set(normed)) != 1 or normed[0] not in ("diff_p", "diff_n"):
            out.append(CompatibilityFinding("S2", "PROTOCOL_ROLE_MISMATCH", f"复核检出差分角色不符: {roles}",
                                            board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))
    else:
        al = {p.electrical.active_low for p in active if p.electrical.active_low is not None}
        if len(al) > 1:
            out.append(CompatibilityFinding("S2", "ACTIVE_POLARITY_MISMATCH", "复核检出有效电平极性冲突",
                                            board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))
        if not any(_rc_is_driver(p) for p in active):
            out.append(CompatibilityFinding("S2", "UNDRIVEN_INPUT_PAIR", f"复核检出无驱动输入对: {roles}",
                                            board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))
    return out


def _rc_check_mechanical(
    harness_end: HarnessEndV2,
    board_conn: BoardConnectorV2,
    catalog: dict[str, ConnectorSpec],
) -> list[CompatibilityFinding]:
    out: list[CompatibilityFinding] = []
    hspec = catalog.get(harness_end.housing_part)
    bspec = catalog.get(board_conn.part_number)
    if hspec is not None and bspec is not None:
        mated = (
            hspec.part_number in bspec.mating_parts
            or bspec.part_number in hspec.mating_parts
            or (hspec.series == bspec.series and hspec.circuits == bspec.circuits and hspec.gender != bspec.gender)
        )
        if not mated:
            out.append(CompatibilityFinding("S3", "CONNECTOR_SERIES_MISMATCH",
                                            f"复核检出胶壳 {hspec.part_number} 与板端 {bspec.part_number} 不配对",
                                            board_id=board_conn.board_id, connector_ref=board_conn.connector_ref))
        if hspec.circuits != bspec.circuits:
            out.append(CompatibilityFinding("S3", "CIRCUIT_COUNT_MISMATCH",
                                            f"复核检出孔数不匹配: {hspec.circuits} vs {bspec.circuits}",
                                            board_id=board_conn.board_id, connector_ref=board_conn.connector_ref))
        hk = harness_end.keying_code or hspec.keying.keying_code
        bk = bspec.keying.keying_code
        if hk and bk and hk != bk:
            out.append(CompatibilityFinding("S3", "KEYING_MISMATCH",
                                            f"复核检出键位不匹配: {hk} vs {bk}",
                                            board_id=board_conn.board_id, connector_ref=board_conn.connector_ref))
    elif harness_end.circuits > 0:
        expected_c = bspec.circuits if bspec is not None else len(board_conn.pins)
        if expected_c and harness_end.circuits != expected_c:
            out.append(CompatibilityFinding("S3", "CIRCUIT_COUNT_MISMATCH",
                                            f"复核检出孔数不匹配: {harness_end.circuits} vs {expected_c}",
                                            board_id=board_conn.board_id, connector_ref=board_conn.connector_ref))
    return out


def _rc_simulate_assembly(
    workspace: WorkspaceEvidenceV2,
    host_board_id: str,
    host_connector_ref: str,
    host_end_id: str,
    target_conns_by_end: dict[str, BoardConnectorV2],
    harness: HarnessTopologyV2,
    *,
    report_board_id: str | None = None,
) -> tuple[int, list[CompatibilityFinding]]:
    """Build G = G_host U G_harness U G_targets via Union-Find and audit all S0..S3 rules."""
    catalog = workspace.connector_catalog_map()
    host_conn = workspace.get_board(host_board_id).get_connector(host_connector_ref)
    ends = harness.end_map()
    findings: list[CompatibilityFinding] = []

    if host_end_id not in ends:
        findings.append(CompatibilityFinding("S3", "MISSING_HARNESS_END", f"缺少主机端 {host_end_id}", board_id=host_board_id))
        return 0, findings
    findings.extend(_rc_check_mechanical(ends[host_end_id], host_conn, catalog))
    for end_id, t_conn in target_conns_by_end.items():
        if end_id not in ends:
            findings.append(CompatibilityFinding("S3", "MISSING_HARNESS_END", f"缺少目标端 {end_id}", board_id=t_conn.board_id))
            return 0, findings
        findings.extend(_rc_check_mechanical(ends[end_id], t_conn, catalog))

    # Build cavity specs lookup and crimp counters.
    end_to_conn: dict[str, BoardConnectorV2] = {host_end_id: host_conn, **target_conns_by_end}
    cav_specs_by_end: dict[str, dict[str, CavitySpec]] = {}
    for eid, bconn in end_to_conn.items():
        spec = catalog.get(bconn.part_number)
        cav_specs_by_end[eid] = spec.cavity_map() if spec is not None else {}

    crimp_counts: dict[tuple[str, str], int] = defaultdict(int)
    for cond in harness.conductors:
        for term in cond.terminals:
            if not term.parked and term.end_id in end_to_conn:
                crimp_counts[(term.end_id, term.cavity_id)] += 1

    uf = _UnionFind()
    pin_by_node: dict[tuple[str, str, str, str], BoardPinV2] = {}
    cond_by_node: dict[tuple[str, str], ConductorV2] = {}
    net_rep: dict[tuple[str, str], tuple[str, str, str, str]] = {}

    # Register board pins and merge board-internal non-NC nets.
    all_conns: list[BoardConnectorV2] = [host_conn, *target_conns_by_end.values()]
    for bconn in all_conns:
        for pin in bconn.pins:
            node = ("PIN", pin.board_id, pin.connector_ref, pin.cavity_id)
            uf.add(node)
            pin_by_node[node] = pin
            if not _rc_is_nc(pin):
                nkey = (pin.board_id, pin.net_name)
                if nkey in net_rep:
                    uf.union(net_rep[nkey], node)
                else:
                    net_rep[nkey] = node

    # Register harness conductors, validate per-cavity mechanical limits, and union terminals.
    connected_target_cavs: dict[str, set[str]] = defaultdict(set)
    diff_pair_wires: dict[tuple[str, str, str], list[tuple[str, str | None]]] = defaultdict(list)
    has_twisted = any(c.twisted_pair_group is not None for c in harness.conductors)

    for cond in harness.conductors:
        cnode = ("COND", cond.conductor_id)
        uf.add(cnode)
        cond_by_node[cnode] = cond
        for term in cond.terminals:
            if term.parked or term.end_id not in end_to_conn:
                continue
            bconn = end_to_conn[term.end_id]
            cspec = cav_specs_by_end[term.end_id].get(term.cavity_id)
            if cspec is not None:
                if crimp_counts[(term.end_id, term.cavity_id)] > cspec.max_crimps:
                    findings.append(CompatibilityFinding("S3", "MAX_CRIMPS_EXCEEDED",
                                                         f"复核检出孔位 {term.cavity_id} 超最大压接数",
                                                         board_id=bconn.board_id, cavity_ids=(term.cavity_id,),
                                                         conductor_ids=(cond.conductor_id,)))
                if cspec.min_awg <= cspec.max_awg and not (cspec.min_awg <= cond.awg <= cspec.max_awg):
                    findings.append(CompatibilityFinding("S3", "AWG_OUT_OF_RANGE",
                                                         f"复核检出导线 {cond.conductor_id} AWG{cond.awg} 超范围",
                                                         board_id=bconn.board_id, cavity_ids=(term.cavity_id,),
                                                         conductor_ids=(cond.conductor_id,)))
            elif cav_specs_by_end[term.end_id]:
                findings.append(CompatibilityFinding("S3", "UNKNOWN_CAVITY",
                                                     f"复核检出未知物理孔号 {term.cavity_id}",
                                                     board_id=bconn.board_id, cavity_ids=(term.cavity_id,),
                                                     conductor_ids=(cond.conductor_id,)))
            pin = bconn.pin_by_cavity(term.cavity_id)
            if pin is not None:
                pnode = ("PIN", pin.board_id, pin.connector_ref, pin.cavity_id)
                uf.union(cnode, pnode)
                if term.end_id in target_conns_by_end:
                    connected_target_cavs[term.end_id].add(term.cavity_id)
                if pin.electrical.diff_pair_id:
                    diff_pair_wires[(pin.board_id, pin.connector_ref, pin.electrical.diff_pair_id)].append(
                        (cond.conductor_id, cond.twisted_pair_group)
                    )

    # Audit every merged component containing at least one conductor.
    merged_count = 0
    active_sig_domains: set[str] = set()
    connected_gnd_domains: set[str] = set()
    rail_carry: dict[tuple[str, int], int] = defaultdict(int)
    rail_src: dict[tuple[str, int], int] = defaultdict(int)
    rail_src_known: dict[tuple[str, int], bool] = defaultdict(bool)
    rail_sink: dict[tuple[str, int], int] = defaultdict(int)
    rail_wired: set[tuple[str, int]] = set()

    for members in uf.components().values():
        comp_conds = [cond_by_node[m] for m in members if m in cond_by_node]
        if not comp_conds:
            continue
        merged_count += 1
        comp_pins = [pin_by_node[m] for m in members if m in pin_by_node]
        # Distinct boards present in this merged electrical net.
        boards_here = {p.board_id for p in comp_pins}
        if len(boards_here) >= 2:
            net_findings = _rc_audit_merged_net(comp_pins, comp_conds, board_id=report_board_id)
            findings.extend(net_findings)
            if not net_findings:
                active_here = [p for p in comp_pins if not _rc_is_nc(p)]
                if active_here:
                    proto0 = active_here[0].electrical.protocol.strip().upper()
                    dom0 = active_here[0].electrical.isolation_domain
                    if proto0 == "GND":
                        connected_gnd_domains.add(dom0)
                    elif proto0 == "PWR":
                        v_nom = active_here[0].electrical.voltage_nom_mv or 0
                        rkey = (dom0, v_nom)
                        rail_wired.add(rkey)
                        for cond in comp_conds:
                            caps = [cond.rated_current_ma]
                            for term in cond.terminals:
                                if not term.parked and term.end_id in cav_specs_by_end:
                                    cs = cav_specs_by_end[term.end_id].get(term.cavity_id)
                                    if cs is not None:
                                        caps.append(cs.rated_current_ma)
                            rail_carry[rkey] += min(caps)
                        for p in active_here:
                            r = p.electrical.role.strip().lower()
                            if r in ("source", "bidir_pwr") and p.electrical.current_ma is not None:
                                rail_src[rkey] += p.electrical.current_ma
                                rail_src_known[rkey] = True
                            elif r == "sink" and p.electrical.current_ma is not None:
                                rail_sink[rkey] += p.electrical.current_ma
                    elif proto0 not in ("SHIELD", "NC"):
                        active_sig_domains.add(dom0)

    # Account for any unconnected target power sink pins of the same rail.
    for eid, t_conn in target_conns_by_end.items():
        for tp in t_conn.pins:
            if tp.electrical.protocol.strip().upper() == "PWR" and tp.electrical.role.strip().lower() == "sink":
                if tp.electrical.current_ma is not None and tp.cavity_id not in connected_target_cavs[eid]:
                    # Only add if not already pulled into a merged component via board-internal net.
                    pnode = ("PIN", tp.board_id, tp.connector_ref, tp.cavity_id)
                    comp = uf.components()[uf.find(pnode)]
                    if not any(m in cond_by_node for m in comp):
                        rkey = (tp.electrical.isolation_domain, tp.electrical.voltage_nom_mv or 0)
                        rail_sink[rkey] += tp.electrical.current_ma

    # Assembly-wide current, common-ground, diff-pair, and unwired-signal checks.
    for rkey, sink_ma in sorted(rail_sink.items()):
        if sink_ma <= 0:
            continue
        if rail_carry.get(rkey, 0) < sink_ma:
            findings.append(CompatibilityFinding("S1", "CURRENT_CAPACITY_EXCEEDED",
                                                 f"复核检出电源轨 {rkey} 载流不足: {rail_carry.get(rkey, 0)} < {sink_ma} mA",
                                                 board_id=report_board_id))
        if rail_src_known.get(rkey, False) and rail_src[rkey] < sink_ma:
            findings.append(CompatibilityFinding("S1", "POWER_SOURCE_CURRENT_INSUFFICIENT",
                                                 f"复核检出电源轨 {rkey} 源端能力不足: {rail_src[rkey]} < {sink_ma} mA",
                                                 board_id=report_board_id))

    host_gnd_doms = {p.electrical.isolation_domain for p in host_conn.pins if p.electrical.protocol.strip().upper() == "GND"}
    tgt_gnd_doms = {
        p.electrical.isolation_domain for tc in target_conns_by_end.values()
        for p in tc.pins if p.electrical.protocol.strip().upper() == "GND"
    }
    for dom in sorted(active_sig_domains):
        if dom in host_gnd_doms and dom in tgt_gnd_doms and dom not in connected_gnd_domains:
            findings.append(CompatibilityFinding("S1", "MISSING_COMMON_GROUND",
                                                 f"复核检出隔离域 {dom} 缺少共地回路", board_id=report_board_id))

    for (b_id, c_ref, dp_id), items in sorted(diff_pair_wires.items()):
        if len(items) < 2:
            continue
        grps = {g for _, g in items}
        if (has_twisted or any(g is not None for g in grps)) and (None in grps or len(grps) > 1):
            findings.append(CompatibilityFinding("S2", "DIFF_PAIR_TWISTED_MISMATCH",
                                                 f"复核检出差分对 {dp_id} 未同组双绞",
                                                 board_id=b_id, connector_ref=c_ref))

    for eid, t_conn in target_conns_by_end.items():
        wired = connected_target_cavs[eid]
        for tp in t_conn.pins:
            if _rc_is_nc(tp) or tp.cavity_id in wired:
                continue
            proto = tp.electrical.protocol.strip().upper()
            if proto in ("GND", "SHIELD"):
                continue
            if proto == "PWR":
                rkey = (tp.electrical.isolation_domain, tp.electrical.voltage_nom_mv or 0)
                if rkey not in rail_wired and any(not _rc_audit_merged_net((hp, tp), ()) for hp in host_conn.pins):
                    findings.append(CompatibilityFinding("S2", "UNWIRED_POWER_RAIL",
                                                         f"复核检出电源轨 {tp.net_name} 未连通",
                                                         board_id=t_conn.board_id, cavity_ids=(tp.cavity_id,)))
                continue
            if any(not _rc_audit_merged_net((hp, tp), ()) for hp in host_conn.pins):
                findings.append(CompatibilityFinding("S2", "UNWIRED_SIGNAL_PIN",
                                                     f"复核检出有效信号脚 {tp.cavity_id} ({tp.net_name}) 未连接",
                                                     board_id=t_conn.board_id, cavity_ids=(tp.cavity_id,)))

    return merged_count, findings


def _rc_max_sev(findings: Sequence[CompatibilityFinding]) -> str:
    best = "SAFE"
    best_r = 0
    for f in findings:
        r = _RC_SEV_ORDER.get(f.severity, 0)
        if r > best_r:
            best, best_r = f.severity, r
    return best


def _rc_hazard_class(sev: str) -> str:
    return {
        "SAFE": "SAFE_COMPAT",
        "S0": "CRITICAL_POWER_HAZARD",
        "S1": "SIGNAL_CONTENTION",
        "S2": "NO_COMM",
        "S3": "MECHANICAL_INCOMPATIBLE",
    }[sev]


def _rc_move_cost(order: WorkOrderV2, cond: ConductorV2, end_id: str) -> int:
    base = order.cost_model.weight_for_end(end_id)
    w = cond.repin_cost_weight
    if base == 0 or w == 0:
        return 0
    return base if w == 100 else max(1, (base * w + 50) // 100)


def _rc_pin_matches_signals(pin: BoardPinV2, signals: frozenset[str]) -> bool:
    if not signals:
        return False
    up = {s.upper() for s in signals}
    return (
        pin.electrical.protocol.upper() in up
        or (bool(pin.electrical.signal_name) and pin.electrical.signal_name.upper() in up)
        or pin.electrical.bus_group.upper() in up
    )


def _rc_pair_ok(
    hp: BoardPinV2,
    target_conns: Sequence[BoardConnectorV2],
    target_cav: str,
    cond: ConductorV2,
    host_spec: ConnectorSpec | None,
    catalog: dict[str, ConnectorSpec],
) -> bool:
    h_cs = host_spec.cavity_map().get(hp.cavity_id) if host_spec is not None else None
    if h_cs is not None and h_cs.min_awg <= h_cs.max_awg and not (h_cs.min_awg <= cond.awg <= h_cs.max_awg):
        return False
    he = hp.electrical
    h_proto = he.protocol.strip().upper()
    h_nc = _rc_is_nc(hp)
    for tc in target_conns:
        tp = tc.pin_by_cavity(target_cav)
        if tp is None:
            if not h_nc:
                return False
            continue
        te = tp.electrical
        t_proto = te.protocol.strip().upper()
        t_nc = _rc_is_nc(tp)
        if h_nc != t_nc:
            return False
        if not h_nc:
            if he.isolation_domain != te.isolation_domain:
                return False
            mux = he.pinmux_group is not None and he.pinmux_group == te.pinmux_group
            if h_proto != t_proto and not mux:
                return False
            if h_proto not in ("PWR", "GND", "SHIELD") and he.bus_group != te.bus_group and not mux:
                return False
        t_spec = catalog.get(tc.part_number)
        t_cs = t_spec.cavity_map().get(target_cav) if t_spec is not None else None
        if t_cs is not None and t_cs.min_awg <= t_cs.max_awg and not (t_cs.min_awg <= cond.awg <= t_cs.max_awg):
            return False
        if _rc_audit_merged_net((hp, tp), (cond,), board_id=tc.board_id):
            return False
    return True


def _rc_end_locks(
    order: WorkOrderV2,
    stock: HarnessTopologyV2,
    host_conn: BoardConnectorV2,
    target_conns: Sequence[BoardConnectorV2],
    end_id: str,
    *,
    is_host_end: bool,
    catalog: dict[str, ConnectorSpec],
) -> tuple[set[str], set[str]]:
    locked_c: set[str] = set()
    forb_dest: set[str] = set()
    occ: dict[str, list[ConductorV2]] = defaultdict(list)
    h_cav: dict[str, str] = {}
    e_cav: dict[str, str] = {}
    for cond in stock.conductors:
        for t in cond.terminals:
            if t.parked:
                continue
            if t.end_id == end_id:
                occ[t.cavity_id].append(cond)
                e_cav[cond.conductor_id] = t.cavity_id
            if t.end_id == order.host_end_id:
                h_cav[cond.conductor_id] = t.cavity_id

    for cav in order.physical_locks_for_end(end_id):
        forb_dest.add(cav)
        for c in occ.get(cav, ()):
            locked_c.add(c.conductor_id)
    for cav in order.empty_locks_for_end(end_id):
        forb_dest.add(cav)

    for lk in order.locks:
        if lk.kind != "signal":
            continue
        for c in stock.conductors:
            hp = host_conn.pin_by_cavity(h_cav[c.conductor_id]) if c.conductor_id in h_cav else None
            hit = False
            if hp is not None and (hp.net_name in lk.nets or _rc_pin_matches_signals(hp, frozenset(lk.signals))):
                hit = True
            elif not is_host_end and c.conductor_id in e_cav:
                for tc in target_conns:
                    tp = tc.pin_by_cavity(e_cav[c.conductor_id])
                    if tp is not None and (tp.net_name in lk.nets or _rc_pin_matches_signals(tp, frozenset(lk.signals))):
                        hit = True
                        break
            if hit:
                locked_c.add(c.conductor_id)
                if c.conductor_id in e_cav:
                    forb_dest.add(e_cav[c.conductor_id])

    if order.protected_signals:
        h_spec = catalog.get(host_conn.part_number)

        def _ok_now(c: ConductorV2) -> bool:
            if c.conductor_id not in h_cav or c.conductor_id not in e_cav:
                return False
            hp = host_conn.pin_by_cavity(h_cav[c.conductor_id])
            if hp is None:
                return False
            if is_host_end:
                ts = [t for t in c.terminals if t.end_id != order.host_end_id and not t.parked]
                return bool(ts) and all(_rc_pair_ok(hp, target_conns, t.cavity_id, c, h_spec, catalog) for t in ts)
            return _rc_pair_ok(hp, target_conns, e_cav[c.conductor_id], c, h_spec, catalog)

        for c in stock.conductors:
            hp = host_conn.pin_by_cavity(h_cav[c.conductor_id]) if c.conductor_id in h_cav else None
            if hp is not None and _rc_pin_matches_signals(hp, order.protected_signals):
                if not order.allow_fix_miswired_protected or _ok_now(c):
                    locked_c.add(c.conductor_id)
                    if c.conductor_id in e_cav:
                        forb_dest.add(e_cav[c.conductor_id])

        check_conns = (host_conn,) if is_host_end else tuple(target_conns)
        for conn in check_conns:
            for p in conn.pins:
                if not _rc_pin_matches_signals(p, order.protected_signals):
                    continue
                here = occ.get(p.cavity_id, [])
                if not order.allow_fix_miswired_protected or (here and all(_ok_now(c) for c in here)):
                    forb_dest.add(p.cavity_id)
                    for c in here:
                        locked_c.add(c.conductor_id)

    return locked_c, forb_dest


def _rc_verify_moves_locks_cost(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    stock: HarnessTopologyV2,
    candidate_topo: HarnessTopologyV2,
    required_targets: Sequence[TargetSpec],
    claimed_moved: int,
    claimed_cost: int,
    claimed_verdict: str,
) -> tuple[int, int]:
    """Independently recompute moved_terminals, locks/permissions compliance, and total_cost."""
    catalog = workspace.connector_catalog_map()
    host_conn = workspace.get_board(order.host_board_id).get_connector(order.host_connector_ref)
    old_map = stock.conductor_map()
    new_map = candidate_topo.conductor_map()

    if set(old_map) - set(new_map):
        raise RecheckErrorV2(f"候选线序擅自丢失原导线: {sorted(set(old_map) - set(new_map))}")
    added_ids = sorted(set(new_map) - set(old_map))
    if added_ids and not order.allow_add_wire:
        raise RecheckErrorV2(f"工单禁止增补导线，但候选线序新增了 {added_ids}")

    # Precompute independent locks per end.
    by_end_conns: dict[str, list[BoardConnectorV2]] = defaultdict(list)
    for t in required_targets:
        by_end_conns[t.end_id].append(workspace.get_board(t.board_id).get_connector(t.connector_ref))
    all_target_conns = [c for lst in by_end_conns.values() for c in lst]

    locks_by_end: dict[str, tuple[set[str], set[str]]] = {}
    for eid in {e.end_id for e in stock.ends}:
        is_host = (eid == order.host_end_id)
        tconns = all_target_conns if is_host else by_end_conns.get(eid, [])
        locks_by_end[eid] = _rc_end_locks(
            order, stock, host_conn, tconns, eid, is_host_end=is_host, catalog=catalog
        )

    moved = 0
    moves_by_end: dict[str, int] = defaultdict(int)
    recomputed_cost = 0
    non_move_actions = 0

    for cid in added_ids:
        non_move_actions += 1
        recomputed_cost += order.cost_model.add_wire_cost
        for term in new_map[cid].terminals:
            if term.cavity_id in order.empty_locks_for_end(term.end_id):
                raise RecheckErrorV2(f"新增导线 {cid} 违规插入已锁定的空孔 {term.end_id}:{term.cavity_id}")

    for cid, old_c in old_map.items():
        new_c = new_map[cid]
        o_terms = {t.end_id: t for t in old_c.terminals}
        n_terms = {t.end_id: t for t in new_c.terminals}
        if set(o_terms) != set(n_terms):
            raise RecheckErrorV2(f"导线 {cid} 端别集合发生变化")
        for eid, ot in o_terms.items():
            nt = n_terms[eid]
            locked_c, forb_dest = locks_by_end[eid]
            if nt.parked and not ot.parked:
                if not order.allow_park_wire:
                    raise RecheckErrorV2(f"工单禁止停靠备用线，但 {cid} 在 {eid} 端被停靠")
                if eid not in order.movable_ends or cid in locked_c:
                    raise RecheckErrorV2(f"锁定位/不可动端 {eid} 的导线 {cid} 被违规停靠")
                non_move_actions += 1
                recomputed_cost += order.cost_model.park_wire_cost
            elif nt.cavity_id != ot.cavity_id:
                if eid not in order.movable_ends:
                    raise RecheckErrorV2(f"导线 {cid} 在禁止改针端 {eid} 从 {ot.cavity_id} 移至 {nt.cavity_id}")
                if cid in locked_c:
                    raise RecheckErrorV2(f"锁定/受保护导线 {cid} 在 {eid} 端违规移动 ({ot.cavity_id}->{nt.cavity_id})")
                if nt.cavity_id in forb_dest:
                    raise RecheckErrorV2(f"导线 {cid} 违规移入锁定/受保护/空锁孔位 {eid}:{nt.cavity_id}")
                moved += 1
                moves_by_end[eid] += 1
                recomputed_cost += _rc_move_cost(order, old_c, eid)

    if order.max_moved is not None and moved > order.max_moved:
        raise RecheckErrorV2(f"实际改针数 {moved} 超过上限 {order.max_moved}")
    for eid, lim in order.max_moved_by_end:
        if moves_by_end.get(eid, 0) > lim:
            raise RecheckErrorV2(f"{eid} 端实际改针数 {moves_by_end[eid]} 超过上限 {lim}")

    if moved != claimed_moved:
        raise RecheckErrorV2(f"独立重算端子移动数 {moved} 与求解器宣称 {claimed_moved} 不一致")
    if recomputed_cost != claimed_cost:
        raise RecheckErrorV2(f"独立重算总代价 {recomputed_cost} 与求解器宣称 {claimed_cost} 不一致")
    expected_verdict = "REPIN" if (moved > 0 or non_move_actions > 0) else "PASS"
    if claimed_verdict != expected_verdict:
        raise RecheckErrorV2(f"独立重算结论 {expected_verdict} 与求解器宣称 {claimed_verdict} 不一致")
    return moved, recomputed_cost


def _rc_verify_dual_certificate(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    stock: HarnessTopologyV2,
    candidate_topo: HarnessTopologyV2,
    required_targets: Sequence[TargetSpec],
    cert: DualCertificate,
) -> bool:
    """Independently verify O(|E|) complementary slackness of DualCertificate."""
    catalog = workspace.connector_catalog_map()
    host_conn = workspace.get_board(order.host_board_id).get_connector(order.host_connector_ref)
    host_spec = catalog.get(host_conn.part_number)

    if not cert.left_keys:
        if cert.objective_value != 0 or any(v != 0 for v in cert.dual_v):
            raise RecheckErrorV2("空匹配对偶证书目标值或势能非法")
        return True

    # Parse end_id from left_keys "<conductor_id>@<end_id>".
    parsed_left: list[tuple[str, str]] = []
    for lk in cert.left_keys:
        if "@" not in lk:
            raise RecheckErrorV2(f"对偶证书 left_key 格式非法: {lk!r}")
        cid, eid = lk.rsplit("@", 1)
        parsed_left.append((cid, eid))
    movable_ends = {eid for _, eid in parsed_left}
    if len(movable_ends) != 1:
        raise RecheckErrorV2(f"L1 对偶证书必须对应单一端别，收到 {movable_ends}")
    movable_end = next(iter(movable_ends))
    is_host_movable = (movable_end == order.host_end_id)

    target_conns = [
        workspace.get_board(t.board_id).get_connector(t.connector_ref)
        for t in required_targets
        if is_host_movable or t.end_id == movable_end
    ]
    end_allowed = movable_end in order.movable_ends
    locked_c, forb_dest = _rc_end_locks(
        order, stock, host_conn, target_conns, movable_end, is_host_end=is_host_movable, catalog=catalog
    )

    # Parse right_keys "<end_id>:<cav>" or "<end_id>:PARK:<cid>".
    parsed_right: list[tuple[str, str]] = []
    right_index_by_key: dict[tuple[str, str], int] = {}
    for j, rk in enumerate(cert.right_keys):
        prefix = f"{movable_end}:"
        if not rk.startswith(prefix):
            raise RecheckErrorV2(f"对偶证书 right_key 端别不匹配: {rk!r}")
        rest = rk[len(prefix):]
        if rest.startswith("PARK:"):
            item = ("PARK", rest[5:])
        else:
            item = ("CAV", rest)
        parsed_right.append(item)
        right_index_by_key[item] = j

    # Check dual_v <= 0 and unmatched right keys have dual_v == 0.
    stock_map = stock.conductor_map()
    cand_map = candidate_topo.conductor_map()
    matched_right_indices: set[int] = set()
    assigned_j_for_i: dict[int, int] = {}

    for i, (cid, _) in enumerate(parsed_left):
        c_new = cand_map.get(cid)
        if c_new is None:
            raise RecheckErrorV2(f"对偶证书导线 {cid} 不存在于候选线序")
        term = next((t for t in c_new.terminals if t.end_id == movable_end), None)
        if term is None:
            raise RecheckErrorV2(f"导线 {cid} 缺少 {movable_end} 端头")
        rkey = ("PARK", cid) if term.parked else ("CAV", term.cavity_id)
        if rkey not in right_index_by_key:
            raise RecheckErrorV2(f"候选线序落位 {rkey} 未包含在对偶证书 right_keys 中")
        j = right_index_by_key[rkey]
        if j in matched_right_indices:
            raise RecheckErrorV2(f"候选线序在 {movable_end} 端出现孔位冲突 {rkey}")
        matched_right_indices.add(j)
        assigned_j_for_i[i] = j

    for j, dv in enumerate(cert.dual_v):
        if dv > 0:
            raise RecheckErrorV2(f"对偶证书非法: dual_v[{j}]={dv} > 0")
        if j not in matched_right_indices and dv != 0:
            raise RecheckErrorV2(f"对偶证书违反互补松弛: 未匹配孔位 {cert.right_keys[j]} 的 dual_v={dv} != 0")

    # Verify dual_u[i] + dual_v[j] <= cost(i, j) on ALL legal edges, and == on assigned edges!
    primal_sum = 0
    for i, (cid, _) in enumerate(parsed_left):
        cond = stock_map[cid]
        orig_term = next(t for t in cond.terminals if t.end_id == movable_end and not t.parked)
        orig_cav = orig_term.cavity_id
        other_term = next(t for t in cond.terminals if t.end_id != movable_end and not t.parked)
        other_cav = other_term.cavity_id
        wire_locked = (not end_allowed) or (cid in locked_c)
        unit_cost = _rc_move_cost(order, cond, movable_end)
        du = cert.dual_u[i]

        for j, (rkind, rval) in enumerate(parsed_right):
            if rkind == "PARK":
                if not (order.allow_park_wire and not wire_locked and rval == cid):
                    continue
                hp_fixed = host_conn.pin_by_cavity(other_cav) if not is_host_movable else None
                if hp_fixed is not None and not _rc_is_nc(hp_fixed) and hp_fixed.electrical.protocol.strip().upper() not in ("GND", "PWR", "SHIELD"):
                    continue
                edge_cost = order.cost_model.park_wire_cost
            else:
                cand_cav = rval
                if wire_locked and cand_cav != orig_cav:
                    continue
                if cand_cav != orig_cav and cand_cav in forb_dest:
                    continue
                if is_host_movable:
                    hp = host_conn.pin_by_cavity(cand_cav)
                    if hp is None or not _rc_pair_ok(hp, target_conns, other_cav, cond, host_spec, catalog):
                        continue
                else:
                    hp = host_conn.pin_by_cavity(other_cav)
                    if hp is None or not _rc_pair_ok(hp, target_conns, cand_cav, cond, host_spec, catalog):
                        continue
                edge_cost = 0 if cand_cav == orig_cav else unit_cost

            dv = cert.dual_v[j]
            if du + dv > edge_cost:
                raise RecheckErrorV2(
                    f"对偶证书违反对偶可行性: ({cert.left_keys[i]}, {cert.right_keys[j]}) "
                    f"dual_u+dual_v={du + dv} > cost={edge_cost}"
                )
            if assigned_j_for_i[i] == j:
                if du + dv != edge_cost:
                    raise RecheckErrorV2(
                        f"对偶证书违反互补松弛: 选中边 ({cert.left_keys[i]}, {cert.right_keys[j]}) "
                        f"dual_u+dual_v={du + dv} != cost={edge_cost}"
                    )
                primal_sum += edge_cost

    dual_sum = sum(cert.dual_u) + sum(cert.dual_v)
    if primal_sum != cert.objective_value or dual_sum != cert.objective_value:
        raise RecheckErrorV2(
            f"对偶证书强对偶失败: primal={primal_sum}, dual={dual_sum}, claimed={cert.objective_value}"
        )
    return True


def _rc_verify_hall_witness(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    stock: HarnessTopologyV2,
    witness: HallWitness,
) -> bool:
    """Independently verify that |N(left_set)| < |left_set| under true physical rules."""
    catalog = workspace.connector_catalog_map()
    host_conn = workspace.get_board(order.host_board_id).get_connector(order.host_connector_ref)
    host_spec = catalog.get(host_conn.part_number)
    cond_map = stock.conductor_map()

    if len(set(witness.right_neighbors)) >= len(set(witness.left_set)):
        raise RecheckErrorV2("Hall 见证集不满足 |N(S)| < |S|")

    ts_by_board = {t.board_id: t for t in order.targets}
    t_conns: list[BoardConnectorV2] = []
    for b_id in witness.target_boards:
        cref = ts_by_board[b_id].connector_ref if b_id in ts_by_board else "J1"
        t_conns.append(workspace.get_board(b_id).get_connector(cref))
    if not t_conns:
        raise RecheckErrorV2("Hall 见证集缺少 target_boards")

    # Collect common physical cavities across target boards.
    all_cav_sets = []
    for tc in t_conns:
        spec = catalog.get(tc.part_number)
        if spec is not None and spec.cavities:
            all_cav_sets.append({c.cavity_id for c in spec.cavities if not c.mechanical_only} | {p.cavity_id for p in tc.pins})
        else:
            all_cav_sets.append({p.cavity_id for p in tc.pins})
    common_cavs = set.intersection(*all_cav_sets) if all_cav_sets else set()
    claimed_neighbors = set(witness.right_neighbors)

    for cid in witness.left_set:
        if cid not in cond_map:
            raise RecheckErrorV2(f"Hall 见证集引用未知导线 {cid}")
        cond = cond_map[cid]
        h_term = next((t for t in cond.terminals if t.end_id == order.host_end_id and not t.parked), None)
        if h_term is None:
            raise RecheckErrorV2(f"Hall 见证集导线 {cid} 缺少主机端头")
        hp = host_conn.pin_by_cavity(h_term.cavity_id)
        if hp is None:
            continue
        for cav in sorted(common_cavs):
            if _rc_pair_ok(hp, t_conns, cav, cond, host_spec, catalog):
                if cav not in claimed_neighbors:
                    raise RecheckErrorV2(
                        f"伪造 Hall 见证集被拦截: 导线 {cid} 存在合法目标孔位 {cav} 未列于 right_neighbors={sorted(claimed_neighbors)}"
                    )
    return True


def recheck_v2(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    candidate_path_or_obj: Path | str | CandidateWiringV2 | None,
    solve_result: SolveResultV2,
    *,
    written_digest: str | None = None,
    raise_on_fail: bool = True,
) -> RecheckProofV2:
    """Certifying independent verifier for SolveResultV2 (PASS/REPIN/UNSAT)."""

    def _fail(msg: str, **kwargs: Any) -> RecheckProofV2:
        if raise_on_fail:
            raise RecheckErrorV2(msg)
        return RecheckProofV2(
            passed=False,
            snapshot_id=workspace.snapshot_id,
            verdict=solve_result.verdict,
            detail=msg,
            **kwargs,
        )

    try:
        if solve_result.snapshot_id != workspace.snapshot_id:
            raise RecheckErrorV2("求解结果 snapshot_id 与当前工作区快照不符")

        required_targets = tuple(t for t in order.targets if t.requirement == "required")
        if solve_result.verdict == "NEEDS_CONFIRMATION":
            if candidate_path_or_obj is not None or solve_result.solutions:
                raise RecheckErrorV2("NEEDS_CONFIRMATION 结论不得携带候选线序")
            return RecheckProofV2(
                passed=True,
                snapshot_id=workspace.snapshot_id,
                verdict="NEEDS_CONFIRMATION",
                detail="待确认工单无候选线序，阻断状态复核通过",
            )

        if solve_result.verdict == "UNSAT":
            if candidate_path_or_obj is not None or solve_result.solutions:
                raise RecheckErrorV2("UNSAT 结论不得输出候选线序或可行解")
            stock_id = order.candidate_harnesses[0] if order.candidate_harnesses else workspace.inventory[0].harness_id
            stock = workspace.get_harness(stock_id)
            before_hazards: list[HazardAssessment] = []
            for t in order.targets:
                tc = workspace.get_board(t.board_id).get_connector(t.connector_ref)
                _, fds = _rc_simulate_assembly(
                    workspace, order.host_board_id, order.host_connector_ref, order.host_end_id,
                    {t.end_id: tc}, stock, report_board_id=t.board_id,
                )
                sev = _rc_max_sev(fds)
                before_hazards.append(HazardAssessment(t.board_id, t.connector_ref, stock.harness_id, "before",
                                                       len(fds) == 0, sev, _rc_hazard_class(sev), tuple(fds)))

            hall_verified: bool | None = None
            cert = solve_result.unsat_certificate
            if cert is not None and cert.hall_witnesses:
                for hw in cert.hall_witnesses:
                    _rc_verify_hall_witness(workspace, order, stock, hw)
                hall_verified = True
            elif cert is not None and cert.stage == "SOFT_POLICY":
                # Verify fixed stock does NOT already pass all required targets (prevents false UNSAT on PASS!).
                all_before_ok = all(h.compatible for h in before_hazards if h.board_id in {t.board_id for t in required_targets})
                if all_before_ok:
                    raise RecheckErrorV2("虚假 UNSAT 被拦截: 原库存线束经独立并查集仿真已直接兼容全部必选目标")

            # Verify matrix before_compatible entries if reported.
            mat_ok = True
            for cell in solve_result.matrix:
                h_cell = workspace.get_harness(cell.harness_id)
                t_conn = workspace.get_board(cell.target_board_id).get_connector(
                    next((t.connector_ref for t in order.targets if t.board_id == cell.target_board_id), "J1")
                )
                t_end = next((t.end_id for t in order.targets if t.board_id == cell.target_board_id), "B")
                _, fds = _rc_simulate_assembly(
                    workspace, cell.host_board_id, order.host_connector_ref, order.host_end_id,
                    {t_end: t_conn}, h_cell, report_board_id=cell.target_board_id,
                )
                if (len(fds) == 0) != cell.before_compatible:
                    raise RecheckErrorV2(f"矩阵复核失败: {cell.target_board_id} before_compatible 不一致")

            return RecheckProofV2(
                passed=True,
                snapshot_id=workspace.snapshot_id,
                verdict="UNSAT",
                hall_verified=hall_verified,
                matrix_verified=mat_ok,
                before_hazards=tuple(before_hazards),
                detail="UNSAT 结论与不可行证书独立复核通过",
            )

        # --- PASS / REPIN independent certification ---
        primary = solve_result.primary_solution
        if primary is None:
            raise RecheckErrorV2(f"{solve_result.verdict} 结论缺少 primary_solution")
        candidate, cand_sha, cand_bytes = _load_candidate(candidate_path_or_obj, written_digest=written_digest)
        if candidate is None:
            raise RecheckErrorV2(f"{solve_result.verdict} 结论缺少待复核的候选线序文件/对象")
        if candidate.snapshot_id != workspace.snapshot_id or candidate.harness_id != primary.harness_id:
            raise RecheckErrorV2("候选线序 snapshot_id 或 harness_id 与工作区/求解结论不符")
        if candidate.topology != primary.candidate.topology:
            raise RecheckErrorV2("落盘候选线序拓扑与求解器宣称方案不一致")

        stock = workspace.get_harness(primary.harness_id)
        moves_verified, cost_verified = _rc_verify_moves_locks_cost(
            workspace, order, stock, candidate.topology, required_targets,
            primary.moved_terminals, primary.total_cost, primary.verdict,
        )

        # Independent Union-Find circuit simulation on all required targets (supports Y-branch!).
        by_end_req: dict[str, list[TargetSpec]] = defaultdict(list)
        for t in required_targets:
            by_end_req[t.end_id].append(t)

        all_findings: list[CompatibilityFinding] = []
        total_merged = 0
        if len(by_end_req) == 1:
            for t in required_targets:
                tc = workspace.get_board(t.board_id).get_connector(t.connector_ref)
                mc, fds = _rc_simulate_assembly(
                    workspace, order.host_board_id, order.host_connector_ref, order.host_end_id,
                    {t.end_id: tc}, candidate.topology, report_board_id=t.board_id,
                )
                total_merged += mc
                all_findings.extend(fds)
        else:
            first_combo = {
                eid: workspace.get_board(tl[0].board_id).get_connector(tl[0].connector_ref)
                for eid, tl in by_end_req.items()
            }
            mc, fds = _rc_simulate_assembly(
                workspace, order.host_board_id, order.host_connector_ref, order.host_end_id,
                first_combo, candidate.topology,
            )
            total_merged += mc
            all_findings.extend(fds)
            for eid, tl in by_end_req.items():
                for t in tl[1:]:
                    combo = dict(first_combo)
                    combo[eid] = workspace.get_board(t.board_id).get_connector(t.connector_ref)
                    mc2, fds2 = _rc_simulate_assembly(
                        workspace, order.host_board_id, order.host_connector_ref, order.host_end_id,
                        combo, candidate.topology, report_board_id=t.board_id,
                    )
                    total_merged += mc2
                    all_findings.extend(fds2)

        s0 = sum(1 for f in all_findings if f.severity == "S0")
        s1 = sum(1 for f in all_findings if f.severity == "S1")
        s2 = sum(1 for f in all_findings if f.severity == "S2")
        s3 = sum(1 for f in all_findings if f.severity == "S3")
        if all_findings:
            raise RecheckErrorV2(
                f"独立并查集安全审计拦截非法放行 (S0={s0}, S1={s1}, S2={s2}, S3={s3}): "
                + "；".join(f"{f.severity}/{f.code}: {f.message}" for f in all_findings[:3])
            )

        dual_verified: bool | None = None
        if primary.dual_certificate is not None:
            dual_verified = _rc_verify_dual_certificate(
                workspace, order, stock, candidate.topology, required_targets, primary.dual_certificate
            )

        # Compute independent before/after hazards & verify compatibility matrix.
        before_hazards = []
        after_hazards = []
        for t in order.targets:
            tc = workspace.get_board(t.board_id).get_connector(t.connector_ref)
            _, f_b = _rc_simulate_assembly(
                workspace, order.host_board_id, order.host_connector_ref, order.host_end_id,
                {t.end_id: tc}, stock, report_board_id=t.board_id,
            )
            sb = _rc_max_sev(f_b)
            before_hazards.append(HazardAssessment(t.board_id, t.connector_ref, stock.harness_id, "before",
                                                   len(f_b) == 0, sb, _rc_hazard_class(sb), tuple(f_b)))
            _, f_a = _rc_simulate_assembly(
                workspace, order.host_board_id, order.host_connector_ref, order.host_end_id,
                {t.end_id: tc}, candidate.topology, report_board_id=t.board_id,
            )
            sa = _rc_max_sev(f_a)
            after_hazards.append(HazardAssessment(t.board_id, t.connector_ref, stock.harness_id, "after",
                                                  len(f_a) == 0, sa, _rc_hazard_class(sa), tuple(f_a)))

        for cell in solve_result.matrix:
            t_ref = next((t.connector_ref for t in order.targets if t.board_id == cell.target_board_id), "J1")
            t_end = next((t.end_id for t in order.targets if t.board_id == cell.target_board_id), "B")
            tc = workspace.get_board(cell.target_board_id).get_connector(t_ref)
            _, fb = _rc_simulate_assembly(
                workspace, cell.host_board_id, order.host_connector_ref, order.host_end_id,
                {t_end: tc}, stock, report_board_id=cell.target_board_id,
            )
            _, fa = _rc_simulate_assembly(
                workspace, cell.host_board_id, order.host_connector_ref, order.host_end_id,
                {t_end: tc}, candidate.topology, report_board_id=cell.target_board_id,
            )
            if (len(fb) == 0) != cell.before_compatible or (len(fa) == 0) != cell.after_compatible:
                raise RecheckErrorV2(f"矩阵复核失败: {cell.target_board_id} 兼容状态与独立仿真不符")

        return RecheckProofV2(
            passed=True,
            snapshot_id=workspace.snapshot_id,
            verdict=primary.verdict,
            candidate_sha256=cand_sha,
            candidate_bytes=cand_bytes,
            merged_net_count=total_merged,
            s0_findings_count=s0,
            s1_findings_count=s1,
            s2_findings_count=s2,
            s3_findings_count=s3,
            findings=(),
            dual_verified=dual_verified,
            hall_verified=None,
            moves_verified=moves_verified,
            cost_verified=cost_verified,
            matrix_verified=True,
            before_hazards=tuple(before_hazards),
            after_hazards=tuple(after_hazards),
            detail="候选线序重读、并查集安全红线仿真、锁孔代价重算与对偶证书独立复核全部通过",
        )
    except RecheckErrorV2 as exc:
        return _fail(str(exc))
