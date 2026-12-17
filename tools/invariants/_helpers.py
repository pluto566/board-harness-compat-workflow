"""Shared helpers for invariant proofs and counterexample reproducers.

Respects PYTHONPATH (via sys.path.append rather than insert(0)) so an auditor
can run every script directly against another worktree (e.g. baseline 15806bc).
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]


def ensure_repo_on_path() -> Path:
    """Append this repository root to sys.path without overriding PYTHONPATH."""
    root_str = str(ROOT)
    if root_str not in sys.path:
        sys.path.append(root_str)
    return ROOT


ensure_repo_on_path()

from harness.contracts import (  # noqa: E402
    BoardArtifactV2,
    BoardConnectorV2,
    BoardPinV2,
    ElectricalAttr,
    HarnessTopologyV2,
    SolveResultV2,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from harness.solver.common import _make_solution, build_moves_and_cycles  # noqa: E402
from harness.solver.electrical import evaluate_wiring_hazards  # noqa: E402
from harness.solver.order_matrix import _build_order_matrix  # noqa: E402


@dataclass(frozen=True)
class CheckOutcome:
    """Uniform structured result for one formal proof or counterexample check."""

    inv_id: str
    kind: str  # "PROVED" | "PROVED_UNDER_ASSUMPTIONS" | "BOUNDED_VERIFIED" | "COUNTEREXAMPLE"
    ok: bool
    summary: str
    details: dict[str, Any]


def mk_pin(
    board_id: str,
    cavity: str,
    net: str,
    protocol: str,
    role: str,
    *,
    vnom: int | None = 3300,
    vmin: int | None = None,
    vmax: int | None = None,
    tol: int | None = 3600,
    curr: int | None = None,
    bus: str | None = None,
    direction: str = "",
    pull: str | None = None,
    iso: str = "ISO0",
    active_low: bool | None = None,
    diff_pair: str | None = None,
    pinmux: str | None = None,
    conn_ref: str = "J1",
) -> BoardPinV2:
    """Build a concise BoardPinV2 with explicit electrical attributes."""
    eff_min = vnom if vmin is None else vmin
    eff_max = vnom if vmax is None else vmax
    eff_bus = bus or (protocol if protocol in ("PWR", "GND", "NC", "SHIELD") else "UART0")
    return BoardPinV2(
        board_id=board_id,
        connector_ref=conn_ref,
        cavity_id=cavity,
        pad_id=cavity,
        net_name=net,
        electrical=ElectricalAttr(
            bus_group=eff_bus,
            protocol=protocol,
            role=role,
            voltage_nom_mv=vnom,
            voltage_min_mv=eff_min,
            voltage_max_mv=eff_max,
            max_tolerant_mv=tol,
            current_ma=curr,
            isolation_domain=iso,
            diff_pair_id=diff_pair,
            active_low=active_low,
            pull_type=pull,
            pinmux_group=pinmux,
            direction=direction,
        ),
    )


def mk_board(
    board_id: str,
    part_number: str,
    pins: tuple[BoardPinV2, ...],
    *,
    role: str = "daughter",
    conn_ref: str = "J1",
) -> BoardArtifactV2:
    """Build a single-connector BoardArtifactV2 for minimal reproducers."""
    return BoardArtifactV2(
        artifact_id=f"art-{board_id}",
        board_id=board_id,
        family=board_id,
        revision="1",
        role=role,
        source_adapter="table_only",
        evidence_tier="table_only",
        connectors=(
            BoardConnectorV2(
                board_id=board_id,
                connector_ref=conn_ref,
                part_number=part_number,
                footprint_name=part_number,
                pins=pins,
            ),
        ),
    )


def build_manual_solve_result(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    stock: HarnessTopologyV2,
    new_topo: HarnessTopologyV2,
    *,
    solver_level: str,
    optimality_proven: bool,
    backend: str = "manual_witness",
) -> SolveResultV2:
    """Construct a well-formed SolveResultV2 from an explicit witness topology."""
    req = tuple(t for t in order.targets if t.requirement == "required")
    moves, cyc, cost = build_moves_and_cycles(stock, new_topo, order)
    sol = _make_solution(
        workspace=workspace,
        order=order,
        stock=stock,
        new_topo=new_topo,
        moves=moves,
        cycle_complexity=cyc,
        total_cost=cost,
        required_targets=req,
        is_primary_requested=True,
    )
    mat = _build_order_matrix(workspace, order, stock, new_topo, sol)
    compat = tuple(dict.fromkeys(c.target_board_id for c in mat if c.after_compatible))
    incompat = tuple(dict.fromkeys(c.target_board_id for c in mat if c.after_compatible is False))
    sol = replace(sol, compatible_boards=compat, incompatible_boards=incompat)
    return SolveResultV2(
        verdict=sol.verdict,
        snapshot_id=workspace.snapshot_id,
        order_id=order.order_id,
        solver_backend=backend,
        solver_level=solver_level,
        solutions=(sol,),
        unsat_certificate=None,
        before_hazards=evaluate_wiring_hazards(workspace, order, stock, state="before"),
        after_hazards=evaluate_wiring_hazards(workspace, order, new_topo, state="after"),
        matrix=mat,
        optimality_proven=optimality_proven,
    )
