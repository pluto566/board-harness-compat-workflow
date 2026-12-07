"""Workspace-driven end-id, connector-part, and cavity resolvers (no A/B hardcoding)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

from ..contracts import HarnessTopologyV2, TargetSpec, WorkspaceEvidenceV2

HOST_END_CN_ALIASES = frozenset({
    "主板端", "主机端", "主板侧", "主机侧", "主板头", "主机头", "主控端", "母板端", "主板", "主机",
})
TARGET_END_CN_ALIASES = frozenset({
    "子板端", "从板端", "目标端", "子板侧", "目标侧", "子板头", "子板", "从板",
})


def _norm_end(raw: Any) -> str | None:
    return raw.strip().upper() if isinstance(raw, str) and raw.strip() else None


def scope_harnesses(
    workspace: WorkspaceEvidenceV2,
    candidate_harnesses: Sequence[str] | None = None,
) -> tuple[HarnessTopologyV2, ...]:
    """Return candidate harnesses registered in workspace, falling back to all inventory."""
    imap = workspace.inventory_map()
    if candidate_harnesses:
        selected: list[HarnessTopologyV2] = []
        seen: set[str] = set()
        for hid in candidate_harnesses:
            if hid in imap and hid not in seen:
                selected.append(imap[hid])
                seen.add(hid)
        if selected:
            return tuple(selected)
    return workspace.inventory


def workspace_end_ids(
    workspace: WorkspaceEvidenceV2,
    *,
    candidate_harnesses: Sequence[str] | None = None,
) -> tuple[str, ...]:
    """Return ordered unique uppercase end IDs from scoped harnesses (fallback A/B only if empty)."""
    ordered: list[str] = []
    seen: set[str] = set()
    for harness in scope_harnesses(workspace, candidate_harnesses):
        for end in harness.ends:
            eid = end.end_id.strip().upper()
            if eid and eid not in seen:
                ordered.append(eid)
                seen.add(eid)
    return tuple(ordered) if ordered else ("A", "B")


def infer_host_end_id(
    workspace: WorkspaceEvidenceV2,
    *,
    state: dict[str, Any] | None = None,
    host_board_id: str | None = None,
    host_connector_ref: str | None = None,
    candidate_harnesses: Sequence[str] | None = None,
    target_end_hints: Sequence[str] = (),
) -> str:
    """Infer actual host_end_id from explicit state or workspace harness topology."""
    if isinstance(state, dict):
        explicit = _norm_end(state.get("host_end_id"))
        if explicit:
            return explicit

    harnesses = scope_harnesses(workspace, candidate_harnesses)
    if not harnesses:
        return "A"

    host_boards = {b.board_id for b in workspace.boards if b.role == "host"}
    if host_board_id:
        host_boards.add(host_board_id)
    target_hints = {e.strip().upper() for e in target_end_hints if isinstance(e, str) and e.strip()}

    # 1. Explicit board_slot match against host board or "host"/"main"
    slot_matches: list[str] = []
    for h in harnesses:
        for end in h.ends:
            slot = end.board_slot.strip()
            if slot and (slot in host_boards or slot.casefold() in ("host", "main")):
                eid = end.end_id.strip().upper()
                if eid not in slot_matches:
                    slot_matches.append(eid)
    if len(slot_matches) == 1:
        return slot_matches[0]

    # 2. Unique connector_ref match against host_connector_ref
    if host_connector_ref:
        conn_matches: list[str] = []
        for h in harnesses:
            h_matches = [e.end_id.strip().upper() for e in h.ends if e.connector_ref == host_connector_ref]
            if len(h_matches) == 1 and h_matches[0] not in conn_matches:
                conn_matches.append(h_matches[0])
        if len(conn_matches) == 1:
            return conn_matches[0]

    # 3. Elimination when target ends are explicitly known
    if target_hints:
        remaining = [e for e in workspace_end_ids(workspace, candidate_harnesses=candidate_harnesses) if e not in target_hints]
        if len(remaining) == 1:
            return remaining[0]

    # 4. Canonical first declared end of scoped harnesses (consistent with cli/common.py)
    first_ends = [h.ends[0].end_id.strip().upper() for h in harnesses if h.ends]
    for eid in first_ends:
        if eid not in target_hints:
            return eid
    return first_ends[0] if first_ends else "A"


def infer_default_target_ends(
    workspace: WorkspaceEvidenceV2,
    *,
    host_end_id: str | None = None,
    candidate_harnesses: Sequence[str] | None = None,
) -> tuple[str, ...]:
    """Return all non-host end IDs in declaration order."""
    eff_host = (host_end_id or infer_host_end_id(workspace, candidate_harnesses=candidate_harnesses)).upper()
    non_host = [e for e in workspace_end_ids(workspace, candidate_harnesses=candidate_harnesses) if e != eff_host]
    return tuple(non_host) if non_host else ("B",)


def infer_target_end_id(
    workspace: WorkspaceEvidenceV2,
    *,
    board_id: str | None = None,
    connector_ref: str | None = None,
    host_end_id: str | None = None,
    candidate_harnesses: Sequence[str] | None = None,
) -> str:
    """Infer target end_id for a given target board/connector without hardcoding 'B'."""
    eff_host = (host_end_id or infer_host_end_id(workspace, candidate_harnesses=candidate_harnesses)).upper()
    harnesses = scope_harnesses(workspace, candidate_harnesses)

    if board_id:
        slot_matches: list[str] = []
        for h in harnesses:
            for end in h.ends:
                eid = end.end_id.strip().upper()
                if eid != eff_host and end.board_slot.strip() == board_id and eid not in slot_matches:
                    slot_matches.append(eid)
        if len(slot_matches) == 1:
            return slot_matches[0]

    if connector_ref:
        conn_matches: list[str] = []
        for h in harnesses:
            cands = [e.end_id.strip().upper() for e in h.ends if e.end_id.strip().upper() != eff_host and e.connector_ref == connector_ref]
            if len(cands) == 1 and cands[0] not in conn_matches:
                conn_matches.append(cands[0])
        if len(conn_matches) == 1:
            return conn_matches[0]

    return infer_default_target_ends(workspace, host_end_id=eff_host, candidate_harnesses=candidate_harnesses)[0]


def resolve_end_alias(
    token: str,
    *,
    host_end_id: str,
    valid_ends: Sequence[str],
    target_ends: Sequence[str],
) -> str | None:
    """Map an explicit end token or Chinese role alias ('主板端'/'子板端') to a canonical end_id."""
    cleaned = token.strip()
    if not cleaned:
        return None
    if cleaned in HOST_END_CN_ALIASES:
        return host_end_id.upper()
    if cleaned in TARGET_END_CN_ALIASES:
        uniq_targets = tuple(dict.fromkeys(e.upper() for e in target_ends if e))
        return uniq_targets[0] if len(uniq_targets) == 1 else None
    stripped_end = cleaned[:-1].strip() if cleaned.endswith(("端", "侧", "头")) and len(cleaned) > 1 else cleaned
    upper = stripped_end.upper()
    if upper in {e.upper() for e in valid_ends}:
        return upper
    return upper if stripped_end.isascii() and stripped_end[0].isalpha() else None


def infer_cavities_for_end(
    workspace: WorkspaceEvidenceV2,
    end_id: str,
    *,
    host_end_id: str,
    host_board_id: str | None,
    host_connector_ref: str,
    targets: Sequence[TargetSpec] = (),
    connector_ref: str | None = None,
    candidate_harnesses: Sequence[str] | None = None,
) -> set[str]:
    """Collect valid physical cavity IDs for end_id using actual host_end_id and target end IDs."""
    eff_end, eff_host = end_id.strip().upper(), host_end_id.strip().upper()
    cavities: set[str] = set()
    bmap = workspace.board_map()

    if eff_end == eff_host and host_board_id and host_board_id in bmap:
        conn = bmap[host_board_id].connector_map().get(connector_ref or host_connector_ref)
        if conn is not None:
            cavities.update(p.cavity_id for p in conn.pins)
    else:
        for tgt in targets:
            if tgt.end_id.strip().upper() != eff_end or tgt.board_id not in bmap:
                continue
            if connector_ref and tgt.connector_ref != connector_ref:
                continue
            conn = bmap[tgt.board_id].connector_map().get(tgt.connector_ref)
            if conn is not None:
                cavities.update(p.cavity_id for p in conn.pins)

    if not cavities:
        catalog = workspace.connector_catalog_map()
        for h in scope_harnesses(workspace, candidate_harnesses):
            for end in h.ends:
                if end.end_id.strip().upper() != eff_end:
                    continue
                if end.board_slot and end.board_slot in bmap:
                    conn = bmap[end.board_slot].connector_map().get(connector_ref or end.connector_ref)
                    if conn is not None:
                        cavities.update(p.cavity_id for p in conn.pins)
                if not cavities and end.housing_part in catalog:
                    cavities.update(catalog[end.housing_part].cavity_ids())

    if not cavities:
        for spec in workspace.connectors:
            cavities.update(spec.cavity_ids())
    return cavities


def infer_part_for_end(
    workspace: WorkspaceEvidenceV2,
    end_id: str,
    *,
    host_end_id: str | None = None,
    host_board_id: str | None = None,
    host_connector_ref: str | None = None,
    target_boards: Sequence[str] = (),
    targets: Sequence[TargetSpec] = (),
    connector_ref: str | None = None,
    candidate_harnesses: Sequence[str] | None = None,
) -> str | None:
    """Infer unique board connector part_number for end_id without hardcoding 'A'/'B'."""
    eff_end = end_id.strip().upper()
    eff_host = (
        host_end_id.strip().upper()
        if host_end_id
        else infer_host_end_id(
            workspace, host_board_id=host_board_id, host_connector_ref=host_connector_ref,
            candidate_harnesses=candidate_harnesses, target_end_hints=tuple(t.end_id for t in targets),
        )
    )
    bmap = workspace.board_map()
    candidates: set[str] = set()

    def _collect(board_id: str, want_ref: str | None) -> None:
        board = bmap.get(board_id)
        if board is None:
            return
        for conn in board.connectors:
            if want_ref is None or conn.connector_ref == want_ref:
                candidates.add(conn.part_number)

    if eff_end == eff_host and host_board_id and host_board_id in bmap:
        _collect(host_board_id, connector_ref or host_connector_ref)
    elif targets:
        for tgt in targets:
            if tgt.end_id.strip().upper() == eff_end:
                _collect(tgt.board_id, connector_ref or tgt.connector_ref)
    else:
        for h in scope_harnesses(workspace, candidate_harnesses):
            for end in h.ends:
                if end.end_id.strip().upper() == eff_end and end.board_slot in bmap:
                    _collect(end.board_slot, connector_ref or end.connector_ref or None)
        if not candidates:
            for bid in target_boards:
                _collect(bid, connector_ref)

    return next(iter(candidates)) if len(candidates) == 1 else None


@dataclass(frozen=True)
class DraftEndContext:
    """Resolved workspace end-id and host/target context for auditing a draft."""

    host_board_id: str | None
    host_connector_ref: str | None
    host_end_id: str
    valid_ends: tuple[str, ...]
    target_ends: tuple[str, ...]
    candidate_harnesses: tuple[str, ...]


def resolve_draft_end_context(draft: dict[str, Any], workspace: WorkspaceEvidenceV2, vocab: Any) -> DraftEndContext:
    """Derive actual host/target end IDs from a raw draft and workspace evidence."""
    raw_cand = draft.get("candidate_harnesses")
    cands = (
        tuple(str(h) for h in raw_cand["value"] if isinstance(h, str))
        if isinstance(raw_cand, dict) and isinstance(raw_cand.get("value"), list)
        else ()
    )
    raw_host = draft.get("host_board")
    host_id = (
        vocab.resolve_board(raw_host["value"])
        if isinstance(raw_host, dict) and isinstance(raw_host.get("value"), str)
        else vocab.default_host_board()
    )
    raw_hconn = draft.get("host_connector")
    host_conn = (
        raw_hconn["value"]
        if isinstance(raw_hconn, dict) and isinstance(raw_hconn.get("value"), str)
        else (vocab.default_connector_for(host_id) if host_id else None)
    )
    raw_tgt = draft.get("targets")
    tgt_hints = (
        tuple(
            str(t["end_id"]).strip().upper()
            for t in raw_tgt["value"]
            if isinstance(t, dict) and isinstance(t.get("end_id"), str) and t["end_id"].strip()
        )
        if isinstance(raw_tgt, dict) and isinstance(raw_tgt.get("value"), list)
        else ()
    )
    host_end_id = infer_host_end_id(
        workspace, host_board_id=host_id, host_connector_ref=host_conn,
        candidate_harnesses=cands, target_end_hints=tgt_hints,
    )
    return DraftEndContext(
        host_board_id=host_id,
        host_connector_ref=host_conn,
        host_end_id=host_end_id,
        valid_ends=workspace_end_ids(workspace, candidate_harnesses=cands),
        target_ends=infer_default_target_ends(workspace, host_end_id=host_end_id, candidate_harnesses=cands),
        candidate_harnesses=cands,
    )


def build_target_specs_from_extracted(
    raw_targets: Any,
    workspace: WorkspaceEvidenceV2,
    vocab: Any,
    *,
    host_end_id: str,
    candidate_harnesses: Sequence[str] = (),
) -> tuple[TargetSpec, ...]:
    """Convert extracted draft targets into TargetSpec objects using inferred end IDs."""
    specs: list[TargetSpec] = []
    for item in raw_targets or ():
        if not isinstance(item, dict) or "board_id" not in item:
            continue
        rbid = vocab.resolve_board(item["board_id"]) or item["board_id"]
        if not rbid:
            continue
        cref = item.get("connector_ref") or vocab.default_connector_for(rbid) or "J1"
        raw_end = item.get("end_id")
        tend = (
            raw_end.strip().upper()
            if isinstance(raw_end, str) and raw_end.strip()
            else infer_target_end_id(
                workspace, board_id=rbid, connector_ref=cref,
                host_end_id=host_end_id, candidate_harnesses=candidate_harnesses,
            )
        )
        specs.append(TargetSpec(board_id=rbid, connector_ref=cref, end_id=tend))
    return tuple(specs)
