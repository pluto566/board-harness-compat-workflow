"""Independent physical cavity span distance verification for recheck (zero solver imports)."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from ..contracts import BoardConnectorV2, ConductorV2, ConnectorSpec, HarnessTopologyV2, WorkOrderV2
from .rules import RecheckErrorV2

_RC_ALPHA_NUM_RE = re.compile(r"^([A-Za-z])(\d+)$")


def rc_effective_span_limit(cond: ConductorV2, order: WorkOrderV2) -> int | None:
    """Return the tightest non-None max_cavity_span across conductor and order."""
    limits = [v for v in (cond.max_cavity_span, order.max_cavity_span) if v is not None]
    return min(limits) if limits else None


def rc_cavity_span_distance(
    orig_cav: str, dest_cav: str, conn_spec: ConnectorSpec | None, ordered_cavs: Sequence[str] = ()
) -> int:
    """Independently compute physical cavity span distance between two cavities."""
    if orig_cav == dest_cav:
        return 0
    if conn_spec is not None:
        c1 = conn_spec.cavity_by_id(orig_cav)
        c2 = conn_spec.cavity_by_id(dest_cav)
        if c1 is not None and c2 is not None:
            return abs(c1.row - c2.row) + abs(c1.col - c2.col)
    if orig_cav.isdigit() and dest_cav.isdigit():
        return abs(int(orig_cav) - int(dest_cav))
    m1, m2 = _RC_ALPHA_NUM_RE.fullmatch(orig_cav), _RC_ALPHA_NUM_RE.fullmatch(dest_cav)
    if m1 and m2:
        return abs(ord(m1.group(1).upper()) - ord(m2.group(1).upper())) + abs(int(m1.group(2)) - int(m2.group(2)))
    if orig_cav in ordered_cavs and dest_cav in ordered_cavs:
        # Without physical coordinates, pin declaration order varies across boards.
        labels = sorted(set(ordered_cavs))
        return abs(labels.index(orig_cav) - labels.index(dest_cav))
    return 1


def _rc_connector_cavities(conn: BoardConnectorV2, catalog: Mapping[str, ConnectorSpec]) -> tuple[str, ...]:
    spec = catalog.get(conn.part_number)
    if spec is not None and spec.cavities:
        base: tuple[str, ...] = spec._non_mech_cavity_ids  # type: ignore[attr-defined]
        bset = set(base)
        extras = [p.cavity_id for p in conn.pins if p.cavity_id not in bset]
        return base if not extras else base + tuple(dict.fromkeys(extras))
    return tuple(p.cavity_id for p in conn.pins)


def _span_exceeds(
    orig_cav: str, dest_cav: str, specs: Sequence[ConnectorSpec | None], ordered_cavs: Sequence[str], eff_limit: int
) -> int | None:
    worst = -1
    for sp in specs:
        if sp is not None:
            c1 = sp.cavity_by_id(orig_cav)
            c2 = sp.cavity_by_id(dest_cav)
            if c1 is not None and c2 is not None:
                d = abs(c1.row - c2.row) + abs(c1.col - c2.col)
                if d > worst:
                    worst = d
    if worst < 0:
        worst = rc_cavity_span_distance(orig_cav, dest_cav, None, ordered_cavs)
    return worst if worst > eff_limit else None


def _rc_check_move_span(
    order: WorkOrderV2, cond: ConductorV2, eid: str, orig_cav: str, dest_cav: str,
    host_conn: BoardConnectorV2, by_end_conns: Mapping[str, Sequence[BoardConnectorV2]],
    stock: HarnessTopologyV2, catalog: Mapping[str, ConnectorSpec],
) -> None:
    eff_limit = rc_effective_span_limit(cond, order)
    if eff_limit is None or orig_cav == dest_cav:
        return
    conns = [host_conn] if eid == order.host_end_id else list(by_end_conns.get(eid, ()))
    if conns:
        specs: list[ConnectorSpec | None] = [catalog.get(c.part_number) for c in conns]
        cav_sets = [_rc_connector_cavities(c, catalog) for c in conns]
        common = set.intersection(*(set(cs) for cs in cav_sets))
        ordered_cavs = tuple(c for c in cav_sets[0] if c in common)
    else:
        end_obj = stock.end_map().get(eid)
        sp = catalog.get(end_obj.housing_part) if end_obj else None
        specs = [sp]
        ordered_cavs = tuple(c.cavity_id for c in sp.cavities if not c.mechanical_only) if sp else ()
    bad = _span_exceeds(orig_cav, dest_cav, specs, ordered_cavs, eff_limit)
    if bad is not None:
        raise RecheckErrorV2(
            f"导线 {cond.conductor_id} 在 {eid} 端跨孔距离 {bad} 超过上限 {eff_limit} ({orig_cav}->{dest_cav})"
        )


def _rc_span_ok(
    cond: ConductorV2, order: WorkOrderV2, orig_cav: str, cand_cav: str, is_host_movable: bool,
    host_spec: ConnectorSpec | None, target_conns: Sequence[BoardConnectorV2],
    parsed_right: Sequence[tuple[str, str]], catalog: Mapping[str, ConnectorSpec],
) -> bool:
    eff_limit = rc_effective_span_limit(cond, order)
    if eff_limit is None or cand_cav == orig_cav:
        return True
    ordered_cavs = tuple(v for k, v in parsed_right if k == "CAV")
    specs: Sequence[ConnectorSpec | None] = (
        (host_spec,) if is_host_movable else tuple(catalog.get(tc.part_number) for tc in target_conns)
    )
    return _span_exceeds(orig_cav, cand_cav, specs, ordered_cavs, eff_limit) is None
