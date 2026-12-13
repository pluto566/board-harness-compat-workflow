"""Pure-Python S-expression KiCad `.kicad_net` netlist adapter (zero third-party deps)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from ..catalog.registry import ConnectorCatalog
from ..contracts import BoardArtifactV2
from ..io_utils import ConfirmationRequiredV2, ReadOnceStore, require, sha256_bytes
from .base import (
    ParsedBoardGraph,
    ParsedComponent,
    ParsedPin,
    build_board_artifact,
)
from .inputs import input_bytes
from .kicad_pcb import KiCadPcbFootprint, parse_kicad_pcb


def parse_sexpr(text: str, source: str = "kicad_net") -> list[Any]:
    """Parse KiCad S-expression syntax into nested Python lists and strings."""
    tokens: list[tuple[str, str]] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in " \t\r\n":
            i += 1
            continue
        if ch == ";":
            while i < n and text[i] != "\n":
                i += 1
            continue
        if ch in ("(", ")"):
            tokens.append((ch, ch))
            i += 1
            continue
        if ch == '"':
            i += 1
            buf: list[str] = []
            closed = False
            while i < n:
                c = text[i]
                if c == "\\" and i + 1 < n:
                    nxt = text[i + 1]
                    buf.append({'"': '"', "\\": "\\", "n": "\n", "t": "\t"}.get(nxt, nxt))
                    i += 2
                elif c == '"':
                    closed = True
                    i += 1
                    break
                else:
                    buf.append(c)
                    i += 1
            require(closed, "KICAD_SYNTAX", source, "未闭合的双引号字符串")
            tokens.append(("STR", "".join(buf)))
            continue
        start = i
        while i < n and text[i] not in ' \t\r\n()"':
            i += 1
        tokens.append(("ATOM", text[start:i]))

    stack: list[list[Any]] = [[]]
    for kind, val in tokens:
        if kind == "(":
            node: list[Any] = []
            stack[-1].append(node)
            stack.append(node)
        elif kind == ")":
            require(len(stack) > 1, "KICAD_SYNTAX", source, "多余的右括号 ')'")
            stack.pop()
        else:
            stack[-1].append(val)
    require(len(stack) == 1, "KICAD_SYNTAX", source, "存在未闭合的左括号 '('")
    return stack[0]


def _find_children(expr: list[Any], tag: str) -> list[list[Any]]:
    return [item for item in expr[1:] if isinstance(item, list) and item and item[0] == tag]


def _find_first_atom(expr: list[Any], tag: str) -> str:
    for item in expr[1:]:
        if isinstance(item, list) and len(item) >= 2 and item[0] == tag and isinstance(item[1], str):
            return item[1]
    return ""


class KiCadNetAdapter:
    """Adapter for KiCad `.kicad_net` exports paired with optional CSV/JSON electrical roles."""

    adapter_name = "kicad"

    def parse_graph(
        self,
        source_path: Path,
        *,
        board_id: str,
        pcb_path: Path | None = None,
        store: ReadOnceStore | None = None,
        **_: Any,
    ) -> ParsedBoardGraph:
        net_path = Path(source_path)
        raw = input_bytes(net_path, store, "KiCad 网表文件")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ConfirmationRequiredV2("KICAD_SYNTAX", str(net_path), f"需要 UTF-8 编码: {exc}") from exc

        trees = parse_sexpr(text, str(net_path))
        require(
            len(trees) == 1 and isinstance(trees[0], list) and trees[0] and trees[0][0] == "export",
            "KICAD_SCHEMA",
            str(net_path),
            "根元素必须为 (export ...)",
        )
        root_expr = trees[0]
        version = _find_first_atom(root_expr, "version")

        # 1. Components section
        comp_meta: dict[str, dict[str, Any]] = {}
        for comp_block in _find_children(root_expr, "components"):
            for comp in _find_children(comp_block, "comp"):
                ref = _find_first_atom(comp, "ref")
                require(bool(ref), "KICAD_SCHEMA", str(net_path), "comp 缺少 (ref ...)")
                require(ref not in comp_meta, "DUPLICATE_COMPONENT", str(net_path), f"重复位号 {ref}")
                value = _find_first_atom(comp, "value")
                footprint_raw = _find_first_atom(comp, "footprint")
                # KiCad footprints often look like "Connector_JST:JST_XH_B4B-XH-A_1x04_P2.50mm_Vertical"
                footprint = footprint_raw.split(":", 1)[1] if ":" in footprint_raw else footprint_raw
                props: dict[str, str] = {}
                for prop in _find_children(comp, "property"):
                    pname = _find_first_atom(prop, "name")
                    pval = _find_first_atom(prop, "value")
                    if pname:
                        props[pname.lower()] = pval
                for fields_blk in _find_children(comp, "fields"):
                    for fld in _find_children(fields_blk, "field"):
                        fname = _find_first_atom(fld, "name")
                        fval = fld[2] if len(fld) >= 3 and isinstance(fld[2], str) else _find_first_atom(fld, "value")
                        if fname:
                            props[fname.lower()] = fval

                dnp_flag = (
                    bool(_find_children(comp, "dnp"))
                    or props.get("dnp", "").lower() in ("true", "yes", "1", "dnp")
                    or props.get("do not populate", "").lower() in ("true", "yes", "1")
                )
                mpn = props.get("mpn") or props.get("manufacturer part") or props.get("part_number") or ""
                lcsc = props.get("lcsc") or props.get("lcsc part") or props.get("supplier part") or ""
                comp_meta[ref] = {
                    "value": value,
                    "footprint": footprint,
                    "footprint_raw": footprint_raw,
                    "mpn": mpn,
                    "lcsc": lcsc,
                    "manufacturer": props.get("manufacturer", ""),
                    "dnp": dnp_flag,
                }

        # 2. Nets section
        nets_mut: dict[str, list[tuple[str, str]]] = {}
        net_by_pin: dict[tuple[str, str], str] = {}
        pins_by_comp: dict[str, list[ParsedPin]] = {ref: [] for ref in comp_meta}

        for nets_block in _find_children(root_expr, "nets"):
            for net in _find_children(nets_block, "net"):
                raw_name = _find_first_atom(net, "name")
                require(bool(raw_name), "KICAD_SCHEMA", str(net_path), "net 缺少 (name ...)")
                # Strip leading "/" from KiCad hierarchical root net names (e.g., "/MAIN_TX" -> "MAIN_TX")
                net_name = raw_name.lstrip("/") if raw_name != "/" else raw_name
                is_unconnected = net_name.lower().startswith("unconnected-(")
                members: list[tuple[str, str]] = []
                for node in _find_children(net, "node"):
                    ref = _find_first_atom(node, "ref")
                    pin_num = _find_first_atom(node, "pin")
                    pin_func = _find_first_atom(node, "pinfunction")
                    pin_type = _find_first_atom(node, "pintype")
                    require(bool(ref) and bool(pin_num), "KICAD_SCHEMA", str(net_path), f"网络 {net_name} 节点缺少 ref/pin")
                    no_conn = is_unconnected or pin_type.lower() == "no_connect"
                    effective_net = "" if no_conn else net_name
                    key = (ref, pin_num)
                    if effective_net:
                        require(
                            key not in net_by_pin,
                            "DUPLICATE_NET_PIN",
                            str(net_path),
                            f"{ref}.{pin_num} 重复出现在 {net_by_pin.get(key)} 与 {effective_net}",
                        )
                        net_by_pin[key] = effective_net
                        members.append(key)
                    pins_by_comp.setdefault(ref, []).append(
                        ParsedPin(
                            pin_number=pin_num,
                            pin_name=pin_func,
                            net=effective_net,
                            no_connected=no_conn,
                            pin_type=pin_type,
                        )
                    )
                if members:
                    require(net_name not in nets_mut, "DUPLICATE_NET", str(net_path), f"重复网络 {net_name}")
                    nets_mut[net_name] = members

        digests: dict[str, str] = {"kicad_net": sha256_bytes(raw)}
        pcb_footprints: dict[str, KiCadPcbFootprint] = {}
        resolved_pcb = Path(pcb_path) if pcb_path is not None else net_path.with_suffix(".kicad_pcb")
        if pcb_path is not None or (store is None and resolved_pcb.is_file()):
            pcb_footprints, pcb_sha = parse_kicad_pcb(resolved_pcb, store=store)
            digests["kicad_pcb"] = pcb_sha

        components: dict[str, ParsedComponent] = {}
        for ref in sorted(set(comp_meta) | set(pins_by_comp)):
            meta = comp_meta.get(ref, {})
            fp = pcb_footprints.get(ref)
            merged_pins: list[ParsedPin] = []
            seen_pin_nums: set[str] = set()
            for pin in pins_by_comp.get(ref, ()):
                seen_pin_nums.add(pin.pin_number)
                if fp is not None and pin.pin_number in fp.pads:
                    px, py = fp.pads[pin.pin_number]
                    merged_pins.append(ParsedPin(
                        pin_number=pin.pin_number, pin_name=pin.pin_name, net=pin.net,
                        no_connected=pin.no_connected, pin_type=pin.pin_type, x_um=px, y_um=py,
                    ))
                else:
                    merged_pins.append(pin)
            if fp is not None:
                for pad_num, (px, py) in fp.pads.items():
                    if pad_num not in seen_pin_nums:
                        merged_pins.append(ParsedPin(pin_number=pad_num, no_connected=True, x_um=px, y_um=py))
            pins = sorted(
                merged_pins,
                key=lambda p: (0, int(p.pin_number)) if p.pin_number.isdigit() else (1, p.pin_number),
            )
            components[ref] = ParsedComponent(
                designator=ref,
                name=meta.get("value", ""),
                value=meta.get("value", ""),
                footprint=meta.get("footprint", "") or (fp.footprint if fp else ""),
                mpn=meta.get("mpn", ""),
                lcsc=meta.get("lcsc", ""),
                manufacturer=meta.get("manufacturer", ""),
                dnp=bool(meta.get("dnp", False)),
                add_into_bom=not bool(meta.get("dnp", False)),
                layer=fp.layer if fp else "top",
                rotation_deg=fp.rotation_deg if fp else 0,
                x_um=fp.x_um if fp else 0,
                y_um=fp.y_um if fp else 0,
                pins=tuple(pins),
            )

        return ParsedBoardGraph(
            board_id=board_id,
            source_adapter=self.adapter_name,
            evidence_tier="eda_verified",
            components=components,
            nets={k: tuple(sorted(v)) for k, v in sorted(nets_mut.items())},
            net_by_pin=net_by_pin,
            digests=digests,
            editor_version=f"KiCad-netlist-{version}" if version else "KiCad",
            project_identity={"kicad_net_version": version},
        )

    def load_board(
        self,
        source_path: Path,
        *,
        board_id: str,
        catalog: ConnectorCatalog,
        role_table: Mapping[str, Any] | None = None,
        family: str = "",
        revision: str = "rev1",
        role: str = "daughter",
        selected_connectors: set[str] | None = None,
        trace_fn: Callable[[ParsedBoardGraph, str, str], tuple[tuple[str, ...], tuple[str, ...]]] | None = None,
        **options: Any,
    ) -> BoardArtifactV2:
        graph = self.parse_graph(source_path, board_id=board_id, **options)
        return build_board_artifact(
            graph,
            catalog=catalog,
            family=family,
            revision=revision,
            role=role,
            role_table=role_table,
            selected_connectors=selected_connectors,
            trace_fn=trace_fn,
        )
