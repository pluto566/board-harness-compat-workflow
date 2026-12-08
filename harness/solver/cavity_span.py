"""Physical cavity span distance and effective span limit helpers for solver."""

from __future__ import annotations

import re
from collections.abc import Sequence

from ..contracts import ConductorV2, ConnectorSpec, WorkOrderV2

_ALPHA_NUM_RE = re.compile(r"^([A-Za-z])(\d+)$")


def effective_cavity_span_limit(conductor: ConductorV2, order: WorkOrderV2) -> int | None:
    """Return the tightest non-None max_cavity_span across conductor and order."""
    limits = [v for v in (conductor.max_cavity_span, order.max_cavity_span) if v is not None]
    return min(limits) if limits else None


def cavity_span_distance(
    orig_cav: str,
    dest_cav: str,
    conn_spec: ConnectorSpec | None,
    ordered_cavs: Sequence[str] = (),
) -> int:
    """Deterministic physical cavity span distance between two cavities on one connector."""
    if orig_cav == dest_cav:
        return 0
    if conn_spec is not None:
        cmap = conn_spec.cavity_map()
        if orig_cav in cmap and dest_cav in cmap:
            c1, c2 = cmap[orig_cav], cmap[dest_cav]
            return abs(c1.row - c2.row) + abs(c1.col - c2.col)
    if orig_cav.isdigit() and dest_cav.isdigit():
        return abs(int(orig_cav) - int(dest_cav))
    m1 = _ALPHA_NUM_RE.fullmatch(orig_cav)
    m2 = _ALPHA_NUM_RE.fullmatch(dest_cav)
    if m1 and m2:
        return abs(ord(m1.group(1).upper()) - ord(m2.group(1).upper())) + abs(
            int(m1.group(2)) - int(m2.group(2))
        )
    if orig_cav in ordered_cavs and dest_cav in ordered_cavs:
        return abs(ordered_cavs.index(orig_cav) - ordered_cavs.index(dest_cav))
    return 1


def cavity_within_span(
    orig_cav: str,
    dest_cav: str,
    conn_specs: Sequence[ConnectorSpec | None],
    ordered_cavs: Sequence[str],
    eff_limit: int | None,
) -> bool:
    """Return True iff moving orig_cav -> dest_cav satisfies eff_limit across connector specs."""
    if eff_limit is None or orig_cav == dest_cav:
        return True
    matched_specs = [
        sp for sp in conn_specs
        if sp is not None and (cmap := sp.cavity_map()) is not None and orig_cav in cmap and dest_cav in cmap
    ]
    if matched_specs:
        return all(
            cavity_span_distance(orig_cav, dest_cav, sp, ordered_cavs) <= eff_limit
            for sp in matched_specs
        )
    return cavity_span_distance(orig_cav, dest_cav, None, ordered_cavs) <= eff_limit
